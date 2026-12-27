import os
import hashlib
import hmac
import errno
import logging
import re
import sqlite3
import secrets
import subprocess
import asyncio
import threading
import json
import time
from contextvars import ContextVar
from datetime import datetime, timezone
import jwt
import httpx
from html import escape
from pathlib import Path
from urllib.parse import quote, urlsplit, urlencode

from fastapi import FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse, Response, StreamingResponse
from pwdlib import PasswordHash
from starlette.middleware.sessions import SessionMiddleware
from PIL import Image, UnidentifiedImageError
from modules.channel_visibility import CHANNEL_VISIBILITY, require_channel_visibility
from modules import live_private_chat
from modules.direct_messages import ensure_direct_messages, install_direct_messages, unread_messages
from modules.co_stream import ensure_co_stream_table, install_co_stream, public_co_stream
from modules.live_control import ensure_live_control_table, install_live_control
from watermark import watermark_assets, watermark_markup

PREFIX = '/SALVideos'
DATA = Path('/data')
DATA.mkdir(parents=True, exist_ok=True)
INFO_DIR = DATA / 'info'
SECRET = hashlib.sha256(('sal-videos-session:' + os.environ['SAL_VIDEO_SESSION_SECRET']).encode()).hexdigest()
app = FastAPI(title='SAL Videos')
app.add_middleware(SessionMiddleware, secret_key=SECRET, session_cookie='sal_video_session',
                   path="/", same_site='lax', https_only=True)
passwords = PasswordHash.recommended()
admin_context = ContextVar('admin_context', default=False)
impersonation_context = ContextVar('impersonation_context', default=False)
artist_context = ContextVar('artist_context', default=False)
active_channel_context = ContextVar('active_channel_context', default=None)
logger = logging.getLogger(__name__)
membership_last_check = {}
membership_check_lock = threading.Lock()
live_label_cache = {}

def database():
    from modules.db_compat import is_postgres_url, open_postgres_connection
    db_url = os.environ.get('DATABASE_URL', '').strip()
    if is_postgres_url(db_url):
        return open_postgres_connection(db_url)
    db = sqlite3.connect(DATA / 'videos.sqlite3', timeout=15)
    db.row_factory = sqlite3.Row
    db.execute('PRAGMA busy_timeout=15000')
    db.execute('PRAGMA cache_size=-16000')
    db.execute('PRAGMA temp_store=MEMORY')
    return db


def music_public_url():
    with database() as db:
        row = db.execute("SELECT value FROM video_settings WHERE key='music_public_url'").fetchone()
    return (row['value'] if row else 'https://music.sal-sys.de').rstrip('/')


def weekly_coin_batch():
    from modules.packages import credit_weekly_coins, current_week_key

    now = datetime.now(timezone.utc)
    db = database()
    try:
        with db:
            users = db.execute(
                """SELECT u.id FROM users u WHERE u.status='active' AND NOT EXISTS (
                       SELECT 1 FROM sal_coin_wallet_ledger w
                       WHERE w.reference_key=? || CAST(u.id AS TEXT)
                   ) ORDER BY u.id LIMIT 100""",
                (f"weekly-membership:{current_week_key(now)}:",),
            ).fetchall()
            for user in users:
                credit_weekly_coins(db, int(user["id"]), now_dt=now)
            return len(users)
    finally:
        db.close()


@app.on_event('startup')
async def start_weekly_coin_worker():
    async def run():
        while True:
            try:
                count = await asyncio.to_thread(weekly_coin_batch)
                await asyncio.sleep(1 if count == 100 else 60)
            except Exception:
                logger.exception('Wöchentliche SAL-Coin-Gutschriften konnten nicht verbucht werden.')
                await asyncio.sleep(60)

    app.state.weekly_coin_worker = asyncio.create_task(run())


@app.on_event('shutdown')
async def stop_weekly_coin_worker():
    worker = getattr(app.state, 'weekly_coin_worker', None)
    if worker:
        worker.cancel()
        try:
            await worker
        except asyncio.CancelledError:
            pass


def refresh_shared_membership(user_id, force=False):
    base = os.environ.get('SAL_MUSIC_API_URL', '').strip().rstrip('/')
    key = os.environ.get('SAL_MUSIC_API_KEY', '').strip()
    if not base or not key:
        return
    now = time.monotonic()
    with membership_check_lock:
        if not force and now - membership_last_check.get(user_id, 0) < 30:
            return
        membership_last_check[user_id] = now
    with database() as db:
        link = db.execute('SELECT agency_user_id FROM agency_accounts WHERE video_user_id=?', (user_id,)).fetchone()
    if not link:
        return
    try:
        response = httpx.get(base + '/api/platform/video/memberships/' + str(link['agency_user_id']),
                             headers={'Authorization': 'Bearer ' + key}, timeout=2.0)
        if response.status_code == 404:
            return
        response.raise_for_status()
        data = response.json()
        if type(data.get('is_premium')) is not bool or type(data.get('is_vip')) is not bool:
            raise ValueError('Ungültige Mitgliedschaftsantwort')
        with database() as db:
            db.execute('UPDATE users SET is_premium=?,is_vip=? WHERE id=?', (int(data['is_premium']), int(data['is_vip']), user_id))
    except (httpx.HTTPError, ValueError, TypeError):
        logger.warning('Mitgliedschaft für Video-Konto %s konnte nicht synchronisiert werden', user_id)


def channel_link_icon(title: str, url: str) -> str:
    """Small, dependency-free platform icon with a favicon fallback for websites."""
    parts = urlsplit(url)
    host = (parts.hostname or '').casefold()
    icons = (
        (('youtube.com', 'youtu.be'), '▶', '#ff0033'),
        (('instagram.com',), '◎', '#c13584'),
        (('tiktok.com',), '♪', '#111'),
        (('facebook.com', 'fb.com', 'fb.me'), 'f', '#0866ff'),
        (('twitter.com', 'x.com'), '𝕏', '#111'),
        (('spotify.com',), '◉', '#168b40'),
        (('soundcloud.com',), '☁', '#ff5500'),
        (('twitch.tv',), '◈', '#9146ff'),
        (('discord.com', 'discord.gg'), '◌', '#5865f2'),
    )
    for domains, icon, color in icons:
        if any(host == domain or host.endswith('.' + domain) for domain in domains):
            return f'<span class="channel-link-icon" aria-hidden="true" style="display:grid;place-items:center;width:30px;height:30px;border-radius:50%;background:{color};color:white;font:bold 22px Arial,sans-serif">{icon}</span>'
    favicon = f'{parts.scheme}://{parts.netloc}/favicon.ico' if host and parts.scheme in {'http', 'https'} else ''
    return (f'<img class="channel-link-favicon" src="{escape(favicon, quote=True)}" alt="" referrerpolicy="no-referrer" style="width:30px;height:30px;border-radius:4px" onerror="this.hidden=true;this.nextElementSibling.hidden=false"><span class="channel-link-icon" hidden aria-hidden="true">↗</span>'
            if favicon else '<span class="channel-link-icon" aria-hidden="true">↗</span>')

@app.on_event('startup')
def init_database():
    with database() as db:
        db.execute('PRAGMA journal_mode=WAL')
        db.execute('PRAGMA synchronous=NORMAL')
        db.execute('CREATE TABLE IF NOT EXISTS users (id INTEGER PRIMARY KEY, username TEXT NOT NULL UNIQUE COLLATE NOCASE, password_hash TEXT NOT NULL)')
        db.execute('CREATE TABLE IF NOT EXISTS channels (id INTEGER PRIMARY KEY, user_id INTEGER NOT NULL, name TEXT NOT NULL UNIQUE COLLATE NOCASE, title TEXT NOT NULL, description TEXT NOT NULL DEFAULT "")')
        db.execute('CREATE TABLE IF NOT EXISTS agency_accounts (agency_user_id INTEGER PRIMARY KEY, video_user_id INTEGER NOT NULL UNIQUE REFERENCES users(id))')
        db.execute('CREATE TABLE IF NOT EXISTS agency_artist_channels (artist_id INTEGER PRIMARY KEY, channel_id INTEGER NOT NULL UNIQUE)')
        db.execute("CREATE TABLE IF NOT EXISTS studio_music_tracks (track_key TEXT PRIMARY KEY, channel_id INTEGER NOT NULL REFERENCES channels(id) ON DELETE CASCADE, title TEXT NOT NULL, extension TEXT NOT NULL, created BIGINT NOT NULL)")
        db.execute("CREATE TABLE IF NOT EXISTS live_player_domains (channel_id INTEGER NOT NULL REFERENCES channels(id) ON DELETE CASCADE, domain TEXT NOT NULL, PRIMARY KEY(channel_id,domain))")
        # Direct SAL-Music <-> SAL-Videos assignments.  Agency artist mappings
        # remain separate because their ids originate from the Agency database.
        db.execute('CREATE TABLE IF NOT EXISTS music_artist_channels (artist_id INTEGER PRIMARY KEY, channel_id INTEGER NOT NULL UNIQUE)')
        db.execute("CREATE TABLE IF NOT EXISTS channel_members (channel_id INTEGER NOT NULL, user_id INTEGER NOT NULL, role TEXT NOT NULL CHECK(role IN ('admin','manager','moderator','uploader')), PRIMARY KEY(channel_id,user_id))")
        if hasattr(db, '_conn') and db.__class__.__name__ == 'PgConnectionWrapper':
            with db._conn.cursor() as pg_cur:
                pg_cur.execute(
                    "SELECT conname, pg_get_constraintdef(oid) FROM pg_constraint "
                    "WHERE conrelid = 'channel_members'::regclass AND contype = 'c'"
                )
                pg_checks = pg_cur.fetchall()
                if any('manager' not in (cdef or '') for _, cdef in pg_checks):
                    for cname, _ in pg_checks:
                        safe_cname = str(cname).replace('"', '""')
                        pg_cur.execute(f'ALTER TABLE channel_members DROP CONSTRAINT "{safe_cname}"')
                    pg_cur.execute(
                        "ALTER TABLE channel_members ADD CONSTRAINT channel_members_role_check "
                        "CHECK (role IN ('admin','manager','moderator','uploader'))"
                    )
        else:
            cm_sql_row = db.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name='channel_members'").fetchone()
            cm_sql = (cm_sql_row['sql'] or '') if cm_sql_row else ''
            if cm_sql and 'manager' not in cm_sql:
                db.execute("CREATE TABLE channel_members_new (channel_id INTEGER NOT NULL, user_id INTEGER NOT NULL, role TEXT NOT NULL CHECK(role IN ('admin','manager','moderator','uploader')), PRIMARY KEY(channel_id,user_id))")
                db.execute("INSERT INTO channel_members_new(channel_id,user_id,role) SELECT channel_id,user_id,role FROM channel_members")
                db.execute("DROP TABLE channel_members")
                db.execute("ALTER TABLE channel_members_new RENAME TO channel_members")
        db.execute(
            "CREATE TABLE IF NOT EXISTS channel_team_invites ("
            "id TEXT PRIMARY KEY, "
            "channel_id INTEGER NOT NULL, "
            "email TEXT NOT NULL, "
            "role TEXT NOT NULL, "
            "invited_by INTEGER NOT NULL, "
            "expires_at INTEGER NOT NULL, "
            "created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP)"
        )
        db.execute("CREATE INDEX IF NOT EXISTS idx_channel_team_invites_channel ON channel_team_invites(channel_id)")
        db.execute("CREATE INDEX IF NOT EXISTS idx_channel_team_invites_email ON channel_team_invites(email)")
        indexes = db.execute('PRAGMA index_list(channels)').fetchall()
        if any(row['unique'] and [c['name'] for c in db.execute('PRAGMA index_info("' + row['name'] + '")')] == ['user_id'] for row in indexes):
            db.execute('CREATE TABLE channels_new (id INTEGER PRIMARY KEY, user_id INTEGER NOT NULL, name TEXT NOT NULL UNIQUE COLLATE NOCASE, title TEXT NOT NULL, description TEXT NOT NULL DEFAULT "")')
            db.execute('INSERT INTO channels_new SELECT id,user_id,name,title,description FROM channels')
            db.execute('DROP TABLE channels')
            db.execute('ALTER TABLE channels_new RENAME TO channels')
        db.execute('CREATE INDEX IF NOT EXISTS channels_user_idx ON channels(user_id)')
        if 'channel_visibility' not in {row['name'] for row in db.execute('PRAGMA table_info(channels)')}:
            db.execute("ALTER TABLE channels ADD COLUMN channel_visibility TEXT NOT NULL DEFAULT 'public'")
        db.execute('CREATE TABLE IF NOT EXISTS videos (id TEXT PRIMARY KEY, channel_id INTEGER NOT NULL, filename TEXT NOT NULL, title TEXT NOT NULL, description TEXT NOT NULL DEFAULT "", visibility TEXT NOT NULL DEFAULT "private", created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP)')
        if 'published_at' not in {row['name'] for row in db.execute('PRAGMA table_info(videos)')}:
            db.execute('ALTER TABLE videos ADD COLUMN published_at TEXT')
            db.execute("UPDATE videos SET published_at=created_at WHERE visibility='public'")
        if 'is_short' not in {row['name'] for row in db.execute('PRAGMA table_info(videos)')}:
            db.execute('ALTER TABLE videos ADD COLUMN is_short INTEGER NOT NULL DEFAULT 0')
        if 'is_livestream_recording' not in {row['name'] for row in db.execute('PRAGMA table_info(videos)')}:
            db.execute('ALTER TABLE videos ADD COLUMN is_livestream_recording INTEGER NOT NULL DEFAULT 0')
        if 'related_video_id' not in {row['name'] for row in db.execute('PRAGMA table_info(videos)')}:
            db.execute("ALTER TABLE videos ADD COLUMN related_video_id TEXT NOT NULL DEFAULT ''")
        for name in ('youtube_id', 'tags', 'song_title', 'song_artist'):
            if name not in {row['name'] for row in db.execute('PRAGMA table_info(videos)')}:
                db.execute(f'ALTER TABLE videos ADD COLUMN {name} TEXT NOT NULL DEFAULT ""')
        db.execute("CREATE UNIQUE INDEX IF NOT EXISTS youtube_channel_video_idx ON videos(channel_id,youtube_id) WHERE youtube_id <> ''")
        db.execute("CREATE TABLE IF NOT EXISTS youtube_import_jobs (id TEXT PRIMARY KEY, user_id INTEGER NOT NULL, channel_id INTEGER NOT NULL, status TEXT NOT NULL, message TEXT NOT NULL DEFAULT '', imported INTEGER NOT NULL DEFAULT 0, skipped INTEGER NOT NULL DEFAULT 0, failed INTEGER NOT NULL DEFAULT 0)")
        db.execute("UPDATE youtube_import_jobs SET status='failed',message='Import durch Serverneustart unterbrochen. Bitte erneut starten.' WHERE status IN ('queued','running')")
        from modules.storage_compression import ensure_compression_tables
        ensure_compression_tables(db)
        from modules.channel_home import ensure_channel_home_tables
        ensure_channel_home_tables(db)
        for table, column in (('channels', 'avatar'), ('channels', 'banner'), ('videos', 'thumbnail')):
            if column not in {row['name'] for row in db.execute('PRAGMA table_info(' + table + ')')}:
                db.execute(f'ALTER TABLE {table} ADD COLUMN {column} TEXT NOT NULL DEFAULT ""')
        for table, column in (('channels', 'subscriber_boost'), ('channels', 'view_boost'), ('videos', 'view_boost'), ('videos', 'like_boost')):
            if column not in {row['name'] for row in db.execute('PRAGMA table_info(' + table + ')')}:
                db.execute(f'ALTER TABLE {table} ADD COLUMN {column} INTEGER NOT NULL DEFAULT 0')
        for column in ('about', 'trailer_video_id', 'paypal_donate_url', 'paypal_donate_label'):
            if column not in {row['name'] for row in db.execute('PRAGMA table_info(channels)')}:
                db.execute(f'ALTER TABLE channels ADD COLUMN {column} TEXT NOT NULL DEFAULT ""')
        for column, definition in (('watermark', 'TEXT NOT NULL DEFAULT ""'),
                                   ('watermark_mode', 'TEXT NOT NULL DEFAULT "entire"'),
                                   ('watermark_start', 'INTEGER NOT NULL DEFAULT 0')):
            if column not in {row['name'] for row in db.execute('PRAGMA table_info(channels)')}:
                db.execute(f'ALTER TABLE channels ADD COLUMN {column} {definition}')
        db.execute('CREATE TABLE IF NOT EXISTS channel_posts (id INTEGER PRIMARY KEY, channel_id INTEGER NOT NULL, body TEXT NOT NULL, created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP)')
        db.execute('CREATE TABLE IF NOT EXISTS podcasts (id INTEGER PRIMARY KEY, channel_id INTEGER NOT NULL, title TEXT NOT NULL, description TEXT NOT NULL DEFAULT "", visibility TEXT NOT NULL DEFAULT "private", created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP)')
        if 'cover' not in {row['name'] for row in db.execute('PRAGMA table_info(podcasts)')}:
            db.execute('ALTER TABLE podcasts ADD COLUMN cover TEXT NOT NULL DEFAULT ""')
        if 'add_position' not in {row['name'] for row in db.execute('PRAGMA table_info(podcasts)')}:
            db.execute("ALTER TABLE podcasts ADD COLUMN add_position TEXT NOT NULL DEFAULT 'bottom'")
        db.execute('CREATE TABLE IF NOT EXISTS podcast_episodes (podcast_id INTEGER NOT NULL, video_id TEXT NOT NULL, position INTEGER NOT NULL DEFAULT 0, PRIMARY KEY(podcast_id,video_id))')
        db.execute('CREATE TABLE IF NOT EXISTS channel_links (id INTEGER PRIMARY KEY, channel_id INTEGER NOT NULL, title TEXT NOT NULL, url TEXT NOT NULL)')
        if 'show_title' not in {row['name'] for row in db.execute('PRAGMA table_info(channel_links)')}:
            db.execute('ALTER TABLE channel_links ADD COLUMN show_title INTEGER NOT NULL DEFAULT 0')
        if 'cloud_item_id' not in {row['name'] for row in db.execute('PRAGMA table_info(videos)')}:
            db.execute('ALTER TABLE videos ADD COLUMN cloud_item_id INTEGER')
        for name, default in (('email', ''), ('status', 'active')):
            if name not in {row['name'] for row in db.execute('PRAGMA table_info(users)')}:
                db.execute(f'ALTER TABLE users ADD COLUMN {name} TEXT NOT NULL DEFAULT "{default}"')
        if 'profile_channel_id' not in {row['name'] for row in db.execute('PRAGMA table_info(users)')}:
            db.execute('ALTER TABLE users ADD COLUMN profile_channel_id INTEGER')
        db.execute('CREATE TABLE IF NOT EXISTS video_settings (key TEXT PRIMARY KEY, value TEXT NOT NULL)')
        db.execute('CREATE TABLE IF NOT EXISTS roadmap_items (id INTEGER PRIMARY KEY, version TEXT NOT NULL, title TEXT NOT NULL, description TEXT NOT NULL DEFAULT "", progress INTEGER NOT NULL DEFAULT 0 CHECK(progress BETWEEN 0 AND 100))')
        db.execute("CREATE TABLE IF NOT EXISTS bank_orders (id TEXT PRIMARY KEY, user_id INTEGER NOT NULL, plan TEXT NOT NULL CHECK(plan IN ('premium','vip')), status TEXT NOT NULL DEFAULT 'pending', created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP, approved_at TEXT, approved_by INTEGER)")
        if 'amount_cents' not in {row['name'] for row in db.execute('PRAGMA table_info(bank_orders)')}:
            db.execute('ALTER TABLE bank_orders ADD COLUMN amount_cents INTEGER')
            db.execute("UPDATE bank_orders SET amount_cents=CASE plan WHEN 'premium' THEN 999 ELSE 1999 END")
        db.execute('CREATE TABLE IF NOT EXISTS youtube_channel_connections (channel_id INTEGER PRIMARY KEY, youtube_channel_id TEXT NOT NULL, youtube_title TEXT NOT NULL, refresh_token TEXT NOT NULL)')
        db.execute("CREATE TABLE IF NOT EXISTS youtube_export_jobs (id TEXT PRIMARY KEY, channel_id INTEGER NOT NULL, user_id INTEGER NOT NULL, video_id TEXT NOT NULL, status TEXT NOT NULL, message TEXT NOT NULL DEFAULT '', youtube_id TEXT NOT NULL DEFAULT '')")
        db.execute("UPDATE youtube_export_jobs SET status='uncertain',message='Upload unterbrochen. Bitte YouTube Studio pruefen.' WHERE status IN ('running','queued')")
        db.execute('CREATE TABLE IF NOT EXISTS video_groups (id INTEGER PRIMARY KEY, name TEXT NOT NULL UNIQUE COLLATE NOCASE, description TEXT NOT NULL DEFAULT "")')
        for column in ('is_admin', 'is_premium', 'is_vip'):
            if column not in {row['name'] for row in db.execute('PRAGMA table_info(users)')}:
                db.execute(f'ALTER TABLE users ADD COLUMN {column} INTEGER NOT NULL DEFAULT 0')
        db.execute('CREATE TABLE IF NOT EXISTS playlists (id INTEGER PRIMARY KEY, channel_id INTEGER NOT NULL, title TEXT NOT NULL, description TEXT NOT NULL DEFAULT "", position INTEGER NOT NULL DEFAULT 0)')
        if 'add_position' not in {row['name'] for row in db.execute('PRAGMA table_info(playlists)')}:
            db.execute("ALTER TABLE playlists ADD COLUMN add_position TEXT NOT NULL DEFAULT 'bottom'")
        if 'show_on_home' not in {row['name'] for row in db.execute('PRAGMA table_info(playlists)')}:
            db.execute('ALTER TABLE playlists ADD COLUMN show_on_home INTEGER NOT NULL DEFAULT 1')
        if 'share_token' not in {row['name'] for row in db.execute('PRAGMA table_info(playlists)')}:
            db.execute('ALTER TABLE playlists ADD COLUMN share_token TEXT')
        db.execute('CREATE UNIQUE INDEX IF NOT EXISTS playlist_share_token_idx ON playlists(share_token)')
        from modules.playlists import ensure_playlist_public_codes
        ensure_playlist_public_codes(db)
        db.execute('CREATE TABLE IF NOT EXISTS playlist_videos (playlist_id INTEGER NOT NULL, video_id TEXT NOT NULL, position INTEGER NOT NULL DEFAULT 0, PRIMARY KEY(playlist_id,video_id))')
        db.execute('CREATE TABLE IF NOT EXISTS video_comments (id INTEGER PRIMARY KEY, video_id TEXT NOT NULL, user_id INTEGER NOT NULL, body TEXT NOT NULL, created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP)')
        if 'parent_id' not in {row['name'] for row in db.execute('PRAGMA table_info(video_comments)')}:
            db.execute('ALTER TABLE video_comments ADD COLUMN parent_id INTEGER')
        if 'channel_id' not in {row['name'] for row in db.execute('PRAGMA table_info(video_comments)')}:
            db.execute('ALTER TABLE video_comments ADD COLUMN channel_id INTEGER')
        db.execute('CREATE TABLE IF NOT EXISTS music_release_reactions (artist_id INTEGER NOT NULL, release_key TEXT NOT NULL, user_id INTEGER NOT NULL, value INTEGER NOT NULL CHECK(value IN (-1,1)), PRIMARY KEY(artist_id,release_key,user_id))')
        db.execute('CREATE TABLE IF NOT EXISTS music_release_comments (id INTEGER PRIMARY KEY, artist_id INTEGER NOT NULL, release_key TEXT NOT NULL, user_id INTEGER NOT NULL, body TEXT NOT NULL, created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP)')
        db.execute('CREATE TABLE IF NOT EXISTS video_reactions (video_id TEXT NOT NULL, user_id INTEGER NOT NULL, value INTEGER NOT NULL, PRIMARY KEY(video_id,user_id))')
        db.execute('CREATE TABLE IF NOT EXISTS comment_reactions (comment_id INTEGER NOT NULL, user_id INTEGER NOT NULL, value INTEGER NOT NULL, PRIMARY KEY(comment_id,user_id))')
        db.execute('CREATE TABLE IF NOT EXISTS channel_subscriptions (channel_id INTEGER NOT NULL, user_id INTEGER NOT NULL, PRIMARY KEY(channel_id,user_id))')
        db.execute('CREATE TABLE IF NOT EXISTS channel_followers (channel_id INTEGER NOT NULL, user_id INTEGER NOT NULL, created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP, PRIMARY KEY(channel_id,user_id))')
        db.execute('CREATE INDEX IF NOT EXISTS idx_channel_followers_channel ON channel_followers(channel_id)')
        ch_cols_extra = {row['name'] for row in db.execute('PRAGMA table_info(channels)')}
        if 'follower_boost' not in ch_cols_extra:
            db.execute('ALTER TABLE channels ADD COLUMN follower_boost INTEGER NOT NULL DEFAULT 0')
        if 'linkstack_url' not in ch_cols_extra:
            db.execute("ALTER TABLE channels ADD COLUMN linkstack_url TEXT NOT NULL DEFAULT ''")
        db.execute('''CREATE TABLE IF NOT EXISTS channel_live_settings (
            channel_id INTEGER PRIMARY KEY REFERENCES channels(id) ON DELETE CASCADE,
            title TEXT NOT NULL DEFAULT '', description TEXT NOT NULL DEFAULT '',
            stream_key_hash TEXT NOT NULL DEFAULT '', enabled INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        )''')
        if 'live_public' not in {row['name'] for row in db.execute('PRAGMA table_info(channel_live_settings)')}:
            db.execute('ALTER TABLE channel_live_settings ADD COLUMN live_public INTEGER NOT NULL DEFAULT 0')
        live_set_cols = {row['name'] for row in db.execute('PRAGMA table_info(channel_live_settings)')}
        if 'chat_overlay_enabled' not in live_set_cols:
            db.execute('ALTER TABLE channel_live_settings ADD COLUMN chat_overlay_enabled INTEGER NOT NULL DEFAULT 1')
        if 'chat_burned_in' not in live_set_cols:
            db.execute('ALTER TABLE channel_live_settings ADD COLUMN chat_burned_in INTEGER NOT NULL DEFAULT 0')
        if 'live_session_id' not in live_set_cols:
            db.execute("ALTER TABLE channel_live_settings ADD COLUMN live_session_id TEXT NOT NULL DEFAULT ''")
        if 'live_views_count' not in live_set_cols:
            db.execute('ALTER TABLE channel_live_settings ADD COLUMN live_views_count INTEGER NOT NULL DEFAULT 0')
        if 'live_likes_count' not in live_set_cols:
            db.execute('ALTER TABLE channel_live_settings ADD COLUMN live_likes_count INTEGER NOT NULL DEFAULT 0')
        if 'live_started_at' not in live_set_cols:
            db.execute('ALTER TABLE channel_live_settings ADD COLUMN live_started_at INTEGER NOT NULL DEFAULT 0')
        db.execute('''CREATE TABLE IF NOT EXISTS live_stream_session_views (
            channel_id INTEGER NOT NULL,
            session_id TEXT NOT NULL,
            viewer_key TEXT NOT NULL,
            created_at INTEGER NOT NULL DEFAULT 0,
            PRIMARY KEY(channel_id, session_id, viewer_key)
        )''')
        db.execute('''CREATE TABLE IF NOT EXISTS channel_live_chat (id INTEGER PRIMARY KEY AUTOINCREMENT, channel_id INTEGER NOT NULL, user_id INTEGER NOT NULL, body TEXT NOT NULL, created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP)''')
        db.execute('''CREATE TABLE IF NOT EXISTS live_chat_guests (id TEXT PRIMARY KEY, display_name TEXT NOT NULL, updated_at INTEGER NOT NULL DEFAULT 0)''')
        db.execute('''CREATE TABLE IF NOT EXISTS live_stream_viewers (channel_id INTEGER NOT NULL, viewer_key TEXT NOT NULL, user_id INTEGER NOT NULL DEFAULT 0, guest_id TEXT NOT NULL DEFAULT '', display_name TEXT NOT NULL DEFAULT 'Gast', role TEXT NOT NULL DEFAULT 'viewer', last_seen INTEGER NOT NULL DEFAULT 0, PRIMARY KEY(channel_id, viewer_key))''')
        db.execute('CREATE INDEX IF NOT EXISTS idx_live_stream_viewers_seen ON live_stream_viewers(channel_id, last_seen)')
        db.execute('''CREATE TABLE IF NOT EXISTS channel_restream_targets (id TEXT PRIMARY KEY, channel_id INTEGER NOT NULL, name TEXT NOT NULL)''')
        db.execute('CREATE TABLE IF NOT EXISTS channel_guest_domains (channel_id INTEGER PRIMARY KEY, domain TEXT NOT NULL)')
        db.execute('''CREATE TABLE IF NOT EXISTS channel_guest_rooms (channel_id INTEGER PRIMARY KEY, room_id TEXT NOT NULL, room_password TEXT NOT NULL, director_password TEXT NOT NULL, invite_hash TEXT NOT NULL, expires INTEGER NOT NULL)''')
        db.execute('''CREATE TABLE IF NOT EXISTS channel_guest_invites (id TEXT PRIMARY KEY, channel_id INTEGER NOT NULL, room_id TEXT NOT NULL, user_id INTEGER NOT NULL, expires INTEGER NOT NULL)''')
        ensure_co_stream_table(db)
        ensure_live_control_table(db)
        db.execute('''CREATE TABLE IF NOT EXISTS channel_live_moderation (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            channel_id INTEGER NOT NULL,
            target_user_id INTEGER NOT NULL DEFAULT 0,
            target_guest_id TEXT NOT NULL DEFAULT '',
            target_name TEXT NOT NULL DEFAULT '',
            action TEXT NOT NULL CHECK(action IN ('chat_mute', 'stream_ban')),
            expires_at INTEGER NOT NULL DEFAULT 0,
            reason TEXT NOT NULL DEFAULT '',
            created_by INTEGER NOT NULL DEFAULT 0,
            created_at INTEGER NOT NULL DEFAULT 0
        )''')
        db.execute('CREATE INDEX IF NOT EXISTS idx_channel_live_mod_lookup ON channel_live_moderation(channel_id, target_user_id, target_guest_id)')
        if 'author_channel_id' not in {row['name'] for row in db.execute('PRAGMA table_info(channel_live_chat)')}:
            db.execute('ALTER TABLE channel_live_chat ADD COLUMN author_channel_id INTEGER')
        for column in ('media_name', 'media_kind', 'guest_id', 'guest_name'):
            if column not in {row['name'] for row in db.execute('PRAGMA table_info(channel_live_chat)')}:
                db.execute(f"ALTER TABLE channel_live_chat ADD COLUMN {column} TEXT NOT NULL DEFAULT ''")
        if 'guest_id' not in {row['name'] for row in db.execute('PRAGMA table_info(channel_guest_invites)')}:
            db.execute("ALTER TABLE channel_guest_invites ADD COLUMN guest_id TEXT NOT NULL DEFAULT ''")
        if 'target_channel_id' not in {row['name'] for row in db.execute('PRAGMA table_info(channel_guest_invites)')}:
            db.execute('ALTER TABLE channel_guest_invites ADD COLUMN target_channel_id INTEGER NOT NULL DEFAULT 0')
        db.execute('CREATE TABLE IF NOT EXISTS channel_profile_subscriptions (channel_id INTEGER NOT NULL, subscriber_channel_id INTEGER NOT NULL, PRIMARY KEY(channel_id,subscriber_channel_id), CHECK(channel_id<>subscriber_channel_id))')
        db.execute('CREATE TABLE IF NOT EXISTS video_views (video_id TEXT NOT NULL, viewer TEXT NOT NULL, day TEXT NOT NULL, PRIMARY KEY(video_id,viewer,day))')
        db.execute('CREATE INDEX IF NOT EXISTS idx_videos_public_feed ON videos(visibility, is_short, created_at DESC, id DESC)')
        db.execute('CREATE INDEX IF NOT EXISTS idx_videos_channel_vis ON videos(channel_id, visibility, created_at DESC)')
        db.execute('CREATE INDEX IF NOT EXISTS idx_video_views_video ON video_views(video_id)')
        from modules.account_dashboard import setup_metrics
        setup_metrics(db)
        db.execute('CREATE INDEX IF NOT EXISTS idx_video_reactions_video ON video_reactions(video_id, value)')
        db.execute('CREATE INDEX IF NOT EXISTS idx_video_comments_video ON video_comments(video_id)')
        db.execute('CREATE TABLE IF NOT EXISTS content_reports (id INTEGER PRIMARY KEY, video_id TEXT NOT NULL, comment_id INTEGER, user_id INTEGER NOT NULL, reason TEXT NOT NULL, status TEXT NOT NULL DEFAULT "open", created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP)')
        for column, definition in (('channel_id', 'INTEGER'), ('moderator_note', 'TEXT NOT NULL DEFAULT ""')):
            if column not in {row['name'] for row in db.execute('PRAGMA table_info(content_reports)')}:
                db.execute(f'ALTER TABLE content_reports ADD COLUMN {column} {definition}')
        db.execute('CREATE TABLE IF NOT EXISTS notifications (id INTEGER PRIMARY KEY, user_id INTEGER NOT NULL, message TEXT NOT NULL, created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP, is_read INTEGER NOT NULL DEFAULT 0)')
        ensure_direct_messages(db)
        live_private_chat.ensure_tables(db)
        if 'target_url' not in {row['name'] for row in db.execute('PRAGMA table_info(notifications)')}:
            db.execute("ALTER TABLE notifications ADD COLUMN target_url TEXT NOT NULL DEFAULT ''")
        from ads import ensure_ad_tables
        ensure_ad_tables(db)
        from modules.subscriptions import ensure_subscription_tables
        ensure_subscription_tables(db)
        from modules.channel_club import ensure_club_tables
        ensure_club_tables(db)
        from modules.monetization import ensure_monetization_tables
        ensure_monetization_tables(db)
        from modules.live_gifts import ensure_live_gifts_tables
        ensure_live_gifts_tables(db)
        from modules.live_stage import ensure_live_stage_tables
        ensure_live_stage_tables(db, force=True)
        from modules.live_chat_bridge import ensure_live_chat_bridge_tables
        ensure_live_chat_bridge_tables(db)
        from modules.packages import ensure_package_tables
        ensure_package_tables(db)
        from modules.karaoke import setup as setup_karaoke
        setup_karaoke(db)
        from modules.sing_live import setup_sing_live
        setup_sing_live(db)
        from modules.artist_music_studio import setup_music_studio
        setup_music_studio(db)
        from modules.social_login import ensure_social_login_tables
        ensure_social_login_tables(db)
        from modules.account_security import ensure_account_security_tables
        ensure_account_security_tables(db)
        from modules.mail_service import ensure_mail_tables
        ensure_mail_tables(db)
        from modules.user_mail import ensure_user_mail_tables, backfill_user_mail_addresses
        ensure_user_mail_tables(db)
        backfill_user_mail_addresses(db)
        from modules.storage_compression import ensure_compression_tables
        ensure_compression_tables(db)
        db.execute('CREATE TABLE IF NOT EXISTS youtube_channel_connections (channel_id INTEGER PRIMARY KEY, youtube_channel_id TEXT NOT NULL, youtube_title TEXT NOT NULL, refresh_token TEXT NOT NULL)')
        db.execute('CREATE UNIQUE INDEX IF NOT EXISTS idx_users_username_lower ON users (LOWER(username))')
        db.execute('CREATE UNIQUE INDEX IF NOT EXISTS idx_channels_name_lower ON channels (LOWER(name))')
        INFO_DIR.mkdir(parents=True, exist_ok=True)
        for key, filename in (('roadmap', 'ROADMAP.md'), ('changelog', 'CHANGELOG.md')):
            destination = INFO_DIR / filename
            if not destination.exists():
                initial = Path(__file__).with_name(filename).read_text(encoding='utf-8')
                previous = db.execute('SELECT value FROM video_settings WHERE key=?', (key,)).fetchone()
                if previous and previous['value'].strip():
                    initial += '\n\n## Bisheriger Inhalt aus der Verwaltung\n\n' + previous['value'].strip() + '\n'
                destination.write_text(initial, encoding='utf-8')
    from modules.db_compat import is_postgres_url, migrate_sqlite_to_postgres, repair_channels_unique_and_resync
    if is_postgres_url(os.environ.get('DATABASE_URL', '')):
        migrate_sqlite_to_postgres(database, DATA / 'videos.sqlite3', DATA / '.pg_migrated')
        repair_channels_unique_and_resync(database, DATA / 'videos.sqlite3', DATA / '.pg_channels_repaired_v2')
    from modules.storage_compression import resume_pending_compression_jobs
    resume_pending_compression_jobs(database, lambda: DATA)
    from modules.user_mail import start_user_mail_workers
    start_user_mail_workers(database)

def video_profile_origin(value):
    if not value or '\\' in value or any(ord(c) < 32 for c in value):
        return False
    p = urlsplit(value)
    with database() as db:
        row = db.execute("SELECT value FROM video_settings WHERE key='social_public_url'").fetchone()
    allowed = [music_public_url(), row['value'] if row else 'https://social.sal-sys.de']
    return p.scheme == 'https' and not p.username and not p.password and any((q := urlsplit(v)).scheme == p.scheme and q.netloc == p.netloc for v in allowed)


@app.middleware('http')
async def video_profile_cors(request, call_next):
    origin = request.headers.get('origin', '')
    path = request.url.path
    eligible = path in {'/api/channels', '/account/select-profile'} or bool(re.fullmatch(r'/channels/[0-9]+/select', path))
    if not eligible or not origin or not video_profile_origin(origin):
        return await call_next(request)
    if request.method == 'OPTIONS':
        from starlette.responses import Response
        response = Response(status_code=204)
    else:
        response = await call_next(request)
    response.headers['Access-Control-Allow-Origin'] = origin
    response.headers['Access-Control-Allow-Credentials'] = 'true'
    response.headers['Access-Control-Allow-Methods'] = 'GET, POST, OPTIONS'
    response.headers['Access-Control-Allow-Headers'] = 'Content-Type, X-Requested-With'
    response.headers.add_vary_header('Origin')
    response.headers['Cache-Control'] = 'no-store'
    return response


@app.middleware('http')
async def protect_forms(request, call_next):
    if request.method not in {'GET', 'HEAD', 'OPTIONS'}:
        internal = request.method == 'POST' and (
            request.url.path in {
                '/internal/agency/artist-channel',
                '/internal/agency/artist-channel/disconnect',
                '/internal/agency/artist-channel/delete',
                '/internal/agency/demo/reset',
                '/internal/agency/demo/upload-video',
                '/internal/music/admin/channel-link',
                '/internal/music/admin/channel-unlink',
                '/internal/live/authorize',
                '/internal/seo/brand-sync',
            } or re.fullmatch(r'/internal/agency/users/[0-9]+|/internal/agency/channels/[0-9]+|/internal/agency/videos/[A-Za-z0-9_-]+|/internal/sso/channels/[0-9]+|/internal/sso/profile-sync|/internal/agency/artists/[0-9]+/(?:videos/[a-f0-9]{32}|podcasts(?:/[0-9]+)?|playlists(?:/[0-9]+)?)|/internal/music/admin/statistics/(?:channels|videos)/[A-Za-z0-9_-]+|/api/live/[0-9]+/chat/bridge/[A-Za-z0-9_-]{16,128}', request.url.path)
        )
        if internal:
            return await call_next(request)
        origin = request.headers.get('origin', '')
        origin_host = urlsplit(origin).netloc.lower() if origin else ''
        origin_hostname = (urlsplit(origin).hostname or '').lower() if origin else ''
        allowed_hosts = {
            request.headers.get('host', '').lower(),
            request.headers.get('x-forwarded-host', '').split(',')[0].strip().lower(),
        }
        base_domains = set()
        for env_key in ('SAL_SUITE_URL', 'SAL_PUBLIC_URL', 'SAL_MUSIC_PUBLIC_URL', 'SAL_VIDEO_URL'):
            raw_u = os.environ.get(env_key, '').strip()
            if raw_u:
                pu = urlsplit(raw_u)
                if pu.netloc:
                    allowed_hosts.add(pu.netloc.lower())
                if pu.hostname and '.' in pu.hostname:
                    base_domains.add(pu.hostname.lower())
        allowed_hosts.discard('')
        same_suite_sub = bool(origin_hostname and any(origin_hostname == d or origin_hostname.endswith('.' + d) for d in base_domains))
        if not origin_host or (origin_host not in allowed_hosts and not same_suite_sub and not (re.fullmatch(r'/channels/[0-9]+/select|/account/select-profile', request.url.path) and video_profile_origin(origin))):
            return HTMLResponse('Ungültige Anfrage.', status_code=403)
    return await call_next(request)

@app.middleware('http')
async def video_shell_overrides(request, call_next):
    """Keep the video product light and add shared discovery navigation.

    The existing page shell is used by all legacy views.  Applying these small
    substitutions here keeps the views consistent without duplicating them.
    """
    response = await call_next(request)
    if getattr(request.state, 'private_live_chat', False) or getattr(request.state, 'private_share_player', False) or getattr(request.state, 'sip_panel', False):
        return response
    content_type = response.headers.get('content-type', '')
    path = request.url.path
    if path == '/karaoke' or path.startswith('/karaoke/') or path == '/sing-live' or path.startswith('/sing-live/'):
        return response
    if 'text/html' not in content_type or '/live/guest' in path or path.endswith('/embed'):
        return response
    payload = b''.join([chunk async for chunk in response.body_iterator])
    html = payload.decode('utf-8')
    if request.method == 'GET' and response.status_code == 200:
        html = render_features(html, request, database, PREFIX)
    html = re.sub(r'<script>try\{document\.documentElement\.dataset\.theme=.*?</script>', '', html)
    html = re.sub(r'<button type="button" id="theme-toggle".*?</button>\s*', '', html)
    html = re.sub(r'<script>document\.getElementById\(\'theme-toggle\'\).*?</script>', '', html)
    search_value = escape(request.query_params.get('q', '')[:100], quote=True) if request.url.path.rstrip('/').endswith('/search') else ''
    search = (f'<form class="video-global-search" action="{PREFIX}/search" method="get">'
              f'<input name="q" value="{search_value}" maxlength="100" autocomplete="off" placeholder="Videos und Kanäle suchen" aria-label="Videos und Kanäle suchen" aria-expanded="false" aria-controls="video-search-suggestions">'
              '<button type="submit">Suchen</button><div id="video-search-suggestions" class="video-search-suggestions" aria-label="Suchvorschläge" aria-live="polite" hidden></div></form>')
    html = html.replace('<div class="search">Videos entdecken</div>', search)
    html = html.replace('</body>', f'<script src="{PREFIX}/search.js" defer></script></body>')
    html = html.replace('</body>', '''<script>(()=>{let domains={};fetch('/api/platform-domains',{credentials:'same-origin'}).then(r=>r.ok?r.json():{}).then(d=>{domains=d}).catch(()=>{});document.addEventListener('click',e=>{const a=e.target.closest('a[href]');if(!a||e.defaultPrevented)return;let u;try{u=new URL(a.href,location.href)}catch(_){return}if(u.origin!==location.origin)return;const m=u.pathname.match(/^\\/(SALMUSIC|SALMusic|SALSocial)(?:\\/(.*))?$/i);if(!m)return;const service=m[1].toLowerCase()==='salsocial'?'social':'music';if(!domains[service])return;let target;try{target=new URL(domains[service]);if(target.protocol!=='https:')return;target.pathname='/'+(m[2]||'');target.search=u.search;target.hash=u.hash}catch(_){return}a.href=target.href},true)})();</script></body>''')
    with database() as db:
        social_row = db.execute("SELECT value FROM video_settings WHERE key='social_public_url'").fetchone()
    social_base = escape(social_row['value'] if social_row else 'https://social.sal-sys.de', quote=True)
    html = re.sub(r'(href|src)="/SALSocial(?=/|")', lambda m: m.group(1) + '="' + social_base, html, flags=re.I)
    music_base = escape(music_public_url(), quote=True)
    html = html.replace("</head>", f'<meta name="sal-music-base" content="{music_base}"></head>', 1)
    html = html.replace('data-music-base="/SALMUSIC/"', f'data-music-base="/SALMUSIC/" data-platform="video" data-music-public="{music_base}/" data-social-public="{social_base}/" data-video-public="{escape(str(request.base_url), quote=True)}"')
    html = re.sub(r'(href|src)="/SALMusic(?=/|")', lambda m: m.group(1) + '="' + music_base, html, flags=re.I)
    html = html.replace('<small>DEIN BEREICH</small>',
                        f'<a href="{PREFIX}/explore/channels">◉ <span class="label">Alle Kanäle</span></a><small>DEIN BEREICH</small>')
    html = html.replace('<small>DEIN BEREICH</small>',
                        f'<a href="{PREFIX}/labels">◈ <span class="label">Labels</span></a><small>DEIN BEREICH</small>')
    html = html.replace('<small>DEIN BEREICH</small>',
                        f'<a href="{PREFIX}/feed/subscriptions">▣ <span class="label">Abos</span></a><small>DEIN BEREICH</small>')
    html = html.replace('<small>DEIN BEREICH</small>',
                        f'<a href="{PREFIX}/account">⚙ <span class="label">Konto</span></a><small>DEIN BEREICH</small>')
    light_css = '''<style>
html,html[data-theme=light]{{background:#fff!important}}html body,html[data-theme=light] body,html header,html[data-theme=light] header{{background:#fff!important;color:#171717!important}}html .card,html .dropdown,html dialog{{background:#fff!important;color:#171717!important;border-color:#ddd!important}}html input,html textarea,html select{{background:#fff!important;color:#171717!important;border-color:#aaa!important}}html button,html .button,html .menu summary{{background:#f1f1f1!important;color:#171717!important}}html .menu summary.avatar{{background:#7555c4!important;color:#fff!important}}html aside a:hover,html .selected{{background:#eee!important}}html footer{{color:#555!important;border-color:#ddd!important}}.video-global-search{{display:flex;width:min(48vw,580px)}}.video-global-search input{{width:100%;padding:10px 16px;border:1px solid #bbb;border-right:0;border-radius:24px 0 0 24px;background:#fff;color:#171717}}.video-global-search button{{border:1px solid #bbb;border-radius:0 24px 24px 0;padding:10px 16px}}@media(max-width:700px){{.video-global-search{{display:none}}}}</style>'''
    if 'karaoke' not in getattr(request.state, 'disabled_video_modules', set()):
        html = html.replace('<small>DEIN BEREICH</small>',
                            f'<small>DEIN BEREICH</small><a data-no-spa href="{PREFIX}/karaoke" title="Karaoke starten oder verwalten">🎤 <span class="label">Karaoke</span></a>', 1)
    if 'sing_live' not in getattr(request.state, 'disabled_video_modules', set()):
        html = html.replace('<small>DEIN BEREICH</small>',
                            f'<small>DEIN BEREICH</small><a data-no-spa href="{PREFIX}/sing-live" title="Karaoke-Livestream &amp; Live-Spiel">🎙️ <span class="label">Sing einen Song</span></a>', 1)
    light_css = light_css.replace('{{', '{').replace('}}', '}')
    youtube_css = '''<style>
      :root{--video-red:#ff0033;--video-ink:#0f172a;--video-muted:#64748b;--video-line:#e5e7eb;--video-surface:#fff}
      html body{font:16px/1.5 Inter,ui-sans-serif,system-ui,-apple-system,"Segoe UI",sans-serif!important;background:#f8fafc!important;color:var(--video-ink)!important}
      header{height:78px!important;padding:0 32px!important;background:linear-gradient(100deg,#fff 0%,#fff8fa 55%,#f8fafc 100%)!important;border-top:4px solid var(--video-red);border-bottom:1px solid var(--video-line);box-shadow:0 3px 16px #0f172a12}
      .brand{font-size:22px!important;letter-spacing:-.5px}.brand span{color:var(--video-red)!important}
      .layout{min-height:calc(100vh - 74px)!important}.layout aside{width:264px!important;padding:22px 13px!important;background:#fff;border-right:1px solid var(--video-line)!important}
      aside a{padding:13px 16px!important;margin:3px 0;font-size:15px;border-radius:12px!important}aside a:first-child{font-weight:800}.selected,aside a:hover{background:#ffe8ee!important;color:#be123c!important}
      aside small{font-size:11px!important;letter-spacing:.08em;font-weight:800;color:#94a3b8!important;padding:25px 16px 7px!important}
      main{max-width:none!important;padding:34px 42px 52px!important}main>h1{font-size:30px;letter-spacing:-.8px;margin:0 0 25px}.card{border:1px solid var(--video-line)!important;border-radius:18px!important;box-shadow:0 8px 22px #0f172a0a!important;padding:26px!important;background:#fff!important}
      button,.button{font-weight:750!important;border-radius:10px!important;padding:11px 17px!important;background:#111827!important;color:#fff!important}.button:hover,button:hover{background:#334155!important}
      .channel-list{display:grid;grid-template-columns:repeat(auto-fill,minmax(310px,1fr));gap:22px}.channel-card{display:block;min-height:215px;padding:20px;border:1px solid var(--video-line);background:#fff;border-radius:18px;box-shadow:0 5px 16px #0f172a0a;transition:transform .18s,box-shadow .18s}.channel-card:hover{transform:translateY(-3px);box-shadow:0 13px 24px #0f172a18}.channel-card h2{font-size:19px;margin:14px 0 5px}.channel-card p{margin:5px 0;color:var(--video-muted)}
      .label-artist-card{position:relative;overflow:hidden;display:flex;gap:12px;align-items:center}.label-artist-card .artist-card-banner{position:absolute;inset:0;width:100%;height:100%;object-fit:cover}.label-artist-card.has-banner:after{content:"";position:absolute;inset:0;background:linear-gradient(90deg,rgba(0,0,0,.8),rgba(0,0,0,.35))}.label-artist-card.has-banner{color:#fff}.label-artist-card .artist-card-identity{position:relative;z-index:1;display:flex;gap:12px;align-items:center}.label-artist-card img.artist-card-avatar{width:64px;height:64px;border-radius:50%;object-fit:cover}
      .home-meta .video-metrics,.short-tile .video-metrics,.recommended-meta .video-metrics{display:flex;flex-wrap:wrap;gap:5px;margin-top:8px;color:#334155;font-size:12px;line-height:1.3}
      .video-metrics .video-metric,.recommended-meta .video-metrics .video-metric{display:inline-flex;align-items:center;gap:3px;margin:0;padding:4px 6px;border-radius:6px;background:#f1f5f9;color:#334155;font-size:12px;white-space:nowrap}
      .video-metrics .video-metric strong,.recommended-meta .video-metrics .video-metric strong{display:inline;font-size:12px;line-height:inherit;color:#111827}
      .video-metrics .video-metric span,.recommended-meta .video-metrics .video-metric span{display:inline;margin:0;color:inherit;font-size:inherit}
      .music-release-row{grid-column:1/-1;padding:4px 0 14px}.music-release-row h2{font-size:21px;margin:12px 0}.music-release-row .channel-list{display:flex;overflow-x:auto;grid-template-columns:none;padding:5px 2px 14px}.music-release-row .channel-card{min-width:250px;min-height:102px}.music-release-row .channel-card img{width:64px!important;height:64px!important}
      .music-release-section{margin:34px 0;padding:24px;border:1px solid var(--video-line);border-radius:18px;background:#fff}.music-release-section>h2{font-size:25px;margin:0 0 8px}.music-release-art{display:grid;place-items:center;width:64px;height:64px;border-radius:10px;background:#f1f5f9;font-size:28px}.artist-label-badge{display:inline-block;padding:5px 10px;border-radius:999px;background:#ede9fe;color:#5b21b6;font-size:11px;font-weight:850;letter-spacing:.08em}
      .video-global-search{max-width:680px!important}.video-global-search input{font-size:15px!important;height:43px}.video-global-search button{background:#f1f5f9!important;color:#0f172a!important;border-radius:0 24px 24px 0!important}
      .video-global-search{position:relative}.video-search-suggestions{position:absolute;z-index:10;top:calc(100% + 5px);left:0;right:0;max-height:min(65vh,480px);overflow-y:auto;background:#fff;border:1px solid #e2e8f0;border-radius:14px;box-shadow:0 12px 30px #0002;padding:6px}.video-search-suggestions a{display:flex;align-items:center;gap:12px;padding:8px;border-radius:8px;color:#0f172a}.video-search-suggestions a:hover,.video-search-suggestions a:focus{background:#f1f5f9}.video-search-suggestions img,.video-search-placeholder{width:64px;height:36px;object-fit:cover;border-radius:5px;flex:none}.video-search-placeholder{display:grid;place-items:center;background:#e2e8f0;color:#475569}.video-search-suggestions .channel-suggestion img,.video-search-suggestions .channel-suggestion .video-search-placeholder{width:36px;height:36px;border-radius:50%}.video-search-suggestions small{display:block;color:#64748b}.video-search-message{margin:8px;color:#64748b}
      .guest-actions{display:flex;gap:10px;align-items:center}.guest-actions a{padding:10px 15px;border-radius:10px;font-weight:800;color:#334155}.guest-actions .guest-register{background:#e11d48;color:#fff;box-shadow:0 5px 13px #e11d4836}.guest-actions a:hover{background:#f1f5f9}.guest-actions .guest-register:hover{background:#be123c}
      .subscription-form{display:inline-block;margin:0}html .subscription-button{background:#be123c!important;color:#fff!important}html .subscription-button:hover{background:#9f1239!important}html .subscription-button.subscribed{background:#e2e8f0!important;color:#1e293b!important}.subscription-owner{color:#64748b;font-size:14px}
      .share-control{display:inline-flex;align-items:center;gap:8px;flex-wrap:wrap}.share-control [data-share-status]{overflow-wrap:anywhere}
      .top-actions{gap:14px!important}.menu summary{font-weight:750!important}.channel-header{max-width:1420px!important}.channel-banner{border-radius:20px!important}.channel-ident{padding:28px 10px!important}.channel-ident h2{font-size:33px!important}.channel-tabs{gap:28px!important;font-weight:750;overflow-x:auto;white-space:nowrap}
      .watch-main>div:first-child{position:relative;overflow:hidden;border:8px solid #111827;border-radius:20px;background:#000;box-shadow:0 22px 52px #0f172a38}.watch-main>div:first-child:before{content:"SAL VIDEOS  |  CINEMA PLAYER";position:absolute;z-index:1;top:0;left:0;right:0;padding:9px 14px;background:linear-gradient(#000a,transparent);color:#fff;font-size:11px;font-weight:800;letter-spacing:.12em;pointer-events:none}.watch-main video{border-radius:0!important;background:#000;box-shadow:none!important}.watch-main h2{font-size:24px}.recommended-video{padding:7px;border-radius:12px}.recommended-video:hover{background:#f1f5f9}
      .studio-tabs{display:grid!important;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));gap:10px!important;padding:16px!important;background:linear-gradient(135deg,#111827,#273449)!important;border:0!important;border-radius:18px!important}.studio-tab{background:#ffffff14!important;border:1px solid #ffffff21!important;color:#e2e8f0!important;border-radius:11px!important;padding:13px 16px!important;font-weight:750}.studio-tab.active,.studio-tab:hover{background:#fff!important;color:#111827!important}
      .studio-intro{display:flex;justify-content:space-between;gap:28px;align-items:center;padding:30px 34px;margin:0 0 18px;border-radius:19px;background:radial-gradient(circle at right top,#fb7185,#1e293b 48%,#111827);color:#fff;box-shadow:0 18px 34px #0f172a20}.studio-intro h2{font-size:30px;margin:5px 0}.studio-intro p{margin:0;color:#e2e8f0;max-width:680px}.studio-kicker{font-size:12px;font-weight:850;letter-spacing:.12em;color:#fda4af}.studio-intro-actions{display:flex;gap:10px;flex-wrap:wrap}.studio-intro-actions .button,.studio-intro-actions button{background:#fff!important;color:#111827!important}
      .admin-content table{border:1px solid #e2e8f0!important;border-radius:12px;overflow:hidden}.admin-content th{background:#f8fafc!important;font-size:12px;text-transform:uppercase;letter-spacing:.06em}.admin-content td{padding:15px 12px!important}.admin-content td small{display:block;color:#64748b}.admin-content form{display:flex;gap:7px;align-items:center;flex-wrap:wrap}.admin-content .danger{background:#b91c1c!important}.status{display:inline-block;padding:4px 9px;border-radius:999px;font-weight:800;font-size:12px}.status-active{background:#dcfce7;color:#166534}.status-inactive{background:#fef3c7;color:#92400e}.status-blocked{background:#fee2e2;color:#b91c1c}
      #upload-dialog{width:min(960px,94vw)!important;border:0!important;border-radius:20px!important;box-shadow:0 26px 80px #0f172a55}#upload-dialog .dialog-head{padding:20px 28px!important;font-size:20px;background:#111827;color:#fff}#upload-dialog .dialog-content{padding:28px!important;background:#fff;color:#0f172a}#drop-zone{border:2px dashed #cbd5e1;border-radius:18px;background:#f8fafc;padding:60px 16px!important}#drop-zone:hover{border-color:#f43f5e;background:#fff1f2}.upload-icon{background:#ffe4e6!important;color:#e11d48;width:82px!important;height:82px!important;padding-top:13px;font-size:48px!important}.dialog-content label{font-weight:700}.dialog-content input,.dialog-content textarea,.dialog-content select{margin-top:7px;border-color:#cbd5e1!important;background:#fff!important;color:#0f172a!important}
      @media(max-width:900px){.layout aside{width:76px!important}.layout aside .label,.layout aside small{display:none}main{padding:24px 20px!important}.channel-list{grid-template-columns:1fr}}@media(max-width:650px){header{padding:0 14px!important}.brand{font-size:18px!important}main{padding:18px 14px!important}.layout aside{display:none}.top-actions .menu:first-child{display:none}.channel-list{gap:14px}}
    </style>'''
    html = html.replace('</head>', youtube_css + '</head>')
    html = html.replace('</head>', light_css + '</head>')
    mobile_css = '''<style>
      .video-mobile-menu-toggle{display:inline-grid!important;place-items:center;flex:none;width:42px;height:42px;padding:0!important;border-radius:50%!important;font-size:23px!important;line-height:1}
      .video-mobile-menu-backdrop{display:none}
      @media(min-width:701px){
        body.video-sidebar-collapsed #video-mobile-sidebar{display:none!important}
      }
      @media(max-width:700px){
        body:has(.sal-app-menu-toggle) .video-mobile-menu-toggle,body:has(.sal-app-menu-toggle) .video-mobile-menu-backdrop{display:none!important}
        header{height:auto!important;min-height:64px;padding:10px 14px!important;gap:8px;flex-wrap:wrap}
        header .brand{font-size:17px!important}
        header>nav{margin-left:auto}
        .video-global-search{display:flex!important;order:3;flex:0 0 100%;width:100%;max-width:none!important}
        .video-global-search input{min-width:0}
        .layout{display:block;min-height:0!important}
        .layout > aside{display:none!important;position:fixed;z-index:101;top:0;bottom:0;left:0;width:min(280px,85vw)!important;height:100dvh;padding:56px 10px 24px!important;overflow-y:auto;border-right:0!important;background:#fff;box-shadow:8px 0 30px #0005}
        body.video-menu-open .layout > aside{display:block!important}
        .video-mobile-menu-backdrop{position:fixed;inset:0;z-index:100;background:#0008}
        body.video-menu-open .video-mobile-menu-backdrop{display:block}
        .layout aside a{display:block;margin:0;padding:12px!important;white-space:normal}
        .layout aside .label{display:inline!important}
        .layout aside small{display:block}
        .layout aside .sal-link{border-top:0;margin-top:0}
        .top-actions .menu:first-child{display:block!important}
        .top-actions{gap:6px!important}
        .top-actions .menu:first-child summary{padding:8px!important;font-size:13px}
        .guest-actions{gap:3px}
        .guest-actions a{padding:8px;font-size:13px}
      }
    </style>'''
    html = html.replace('</head>', mobile_css + '</head>')
    html = html.replace('</head>', '''<style>
      .sal-app-settings-entry[hidden],.sal-app-bottom-nav[hidden]{display:none!important}
      .sal-site-offline[hidden]{display:none!important}
      .sal-site-offline{position:sticky;top:0;z-index:199;background:#a20d33;color:#fff;text-align:center;padding:4px 10px;font-size:12px;line-height:1.35}
      .sal-site-offline a{color:inherit;text-decoration:underline}
      html[data-site-disconnected] body>header{top:24px}
      #sal-app-settings{width:min(390px,calc(100vw - 28px));padding:20px;border:1px solid #aebbc4;border-radius:20px}
      #sal-app-settings h2{margin:0 0 14px}
      #sal-app-settings label{display:flex;gap:12px;align-items:center;padding:11px 0}
      #sal-app-settings input[type=radio]{width:auto;margin:0}
      @media(max-width:900px){
        html[data-sal-app-design="vertical"]{color-scheme:dark;--sal-app-bg:#10171e;--sal-app-panel:#192631;--sal-app-line:#314452;--sal-app-ink:#eff8fa;--sal-app-accent:#83e0d0}
        html[data-sal-app-design="vertical"] body,
        html[data-sal-app-design="vertical"] body>header,
        html[data-sal-app-design="vertical"] footer{background:var(--sal-app-bg)!important;color:var(--sal-app-ink)!important}
        html[data-sal-app-design="vertical"] body>header{border-top:0!important;border-bottom:1px solid var(--sal-app-line)!important}
        html[data-sal-app-design="vertical"] .layout>main{padding-bottom:calc(76px + env(safe-area-inset-bottom))!important}
        html[data-sal-app-design="vertical"] :is(.channel-header,.live-watch-layout) :is(.card,.channel-stat-item,.channel-tabs){background:var(--sal-app-panel)!important;border-color:var(--sal-app-line)!important;color:var(--sal-app-ink)!important}
        html[data-sal-app-design="vertical"] :is(.channel-header,.live-watch-layout) :is(.channel-tabs a,.channel-handle-line,.channel-stat-item span,.channel-desc,.channel-video-meta,.channel-video-heading strong,.live-watch-meta a){color:var(--sal-app-ink)!important}
        html[data-sal-app-design="vertical"] .channel-tabs a[aria-current=page]{color:var(--sal-app-accent)!important;border-color:var(--sal-app-accent)}
        html[data-sal-app-design="vertical"] .channel-header .channel-banner{height:clamp(100px,28vw,175px)}
        html[data-sal-app-design="vertical"] #videos .channel-grid,
        html[data-sal-app-design="vertical"] #shorts .channel-grid{grid-template-columns:repeat(2,minmax(0,1fr));gap:10px}
        html[data-sal-app-design="vertical"] #shorts .channel-grid .channel-video{min-width:0}
        html[data-sal-app-design="vertical"] main:has(.short-feed){padding:0!important}
        html[data-sal-app-design="vertical"] .short-feed{height:calc(100dvh - 174px);min-height:240px;background:#080e13}
        html[data-sal-app-design="vertical"] .short-feed-item{height:100%;min-height:0;padding:0;align-items:end;justify-content:stretch;isolation:isolate}
        html[data-sal-app-design="vertical"] .short-frame{position:absolute;inset:0;height:100%;width:100%;max-width:none;aspect-ratio:auto;z-index:-1}
        html[data-sal-app-design="vertical"] .short-frame video{object-fit:contain;border-radius:0}
        html[data-sal-app-design="vertical"] .short-caption{bottom:42px;left:12px;right:80px;text-shadow:0 1px 5px #000;background:#10171ec9;border-left:3px solid var(--sal-app-accent);padding:8px 10px;border-radius:0 12px 12px 0}
        html[data-sal-app-design="vertical"] .short-actions{margin-left:auto;margin-right:8px;margin-bottom:42px}
        html[data-sal-app-design="vertical"] .short-comment-panel:not([hidden]){z-index:2}
        html[data-sal-app-design="vertical"] .live-watch-layout{gap:8px}
        html[data-sal-app-design="vertical"] .live-watch-main video{border-radius:8px}
        html[data-sal-app-design="vertical"] .live-watch-btns button,
        html[data-sal-app-design="vertical"] .live-studio .live-detail-tabs button{min-height:44px}
        html[data-sal-app-design="vertical"] .live-watch-layout .live-chat{min-height:0;max-height:48dvh}
        html[data-sal-app-design="vertical"] .live-watch-layout [data-live-chat-list]{min-height:0}
        html[data-sal-app-design="vertical"] .sal-app-bottom-nav{display:flex;position:fixed;inset:auto 0 0;z-index:20;justify-content:space-around;gap:6px;padding:8px 8px calc(8px + env(safe-area-inset-bottom));background:#10171ef5;color:var(--sal-app-ink);border-top:1px solid var(--sal-app-line)}
        html[data-sal-app-design="vertical"] .sal-app-bottom-nav a{min-height:44px;min-width:64px;display:grid;place-content:center;justify-items:center;gap:1px;font-size:12px;border-radius:10px}
        html[data-sal-app-design="vertical"] .sal-app-bottom-nav a[aria-current=page]{background:var(--sal-app-panel);color:var(--sal-app-accent)}
        html[data-sal-app-design="vertical"] :is(.sal-mini-player,.watch-player[data-mini-docked]){bottom:calc(72px + env(safe-area-inset-bottom))}
        html.sal-video-app[data-sal-app-design="vertical"] .sal-app-bottom-nav{display:none!important}
        html.sal-video-app[data-sal-app-design="vertical"] .layout>main{padding-bottom:12px!important}
        html.sal-video-app[data-sal-app-design="vertical"] :is(.sal-mini-player,.watch-player[data-mini-docked]){bottom:12px}
      }
      @media(min-width:901px){.sal-app-bottom-nav{display:none!important}}
    </style></head>''')
    html = html.replace('<body><header>', '<body><div class="video-mobile-menu-backdrop" hidden></div><header><button type="button" class="video-mobile-menu-toggle" aria-label="Menü öffnen" aria-controls="video-mobile-sidebar" aria-expanded="false">☰</button>', 1)
    html = html.replace('<header>', f'<div class="sal-site-offline" data-site-offline role="status" hidden>Offline · Lokaler Cache aktiv · <a href="{PREFIX}/offline-shell">Offline-Bibliothek</a></div><header>', 1)
    html = html.replace('<div class="layout"><aside>', '<div class="layout"><aside id="video-mobile-sidebar">', 1)
    html = html.replace('</body>', '''<script>
      (() => {
        if (!window.SalVideoApp) return;
        const key = 'sal-video-app-design';
        const prefix = location.pathname.startsWith('/SALVideos/') ? '/SALVideos' : '';
        const path = location.pathname.slice(prefix.length);
        const entry = document.createElement('button');
        entry.className = 'sal-app-settings-entry';
        entry.type = 'button';
        entry.textContent = 'App-Einstellungen';
        (document.querySelector('.dropdown.profile') || document.querySelector('.layout > aside'))?.prepend(entry);
        const nav = document.createElement('nav');
        nav.className = 'sal-app-bottom-nav';
        nav.setAttribute('aria-label', 'App-Navigation');
        const links = [['/', '⌂', 'Start'], ['/shorts', '▷', 'Shorts'], ['/my', '◉', 'Profil']];
        const studioLink = document.querySelector('a[href$="/studio/live"]');
        if (studioLink) links.splice(2, 0, ['/studio/live', '◌', 'Live-Studio']);
        for (const [url, icon, name] of links) {
          const link = document.createElement('a');
          link.href = prefix + url;
          if (path === url || (url !== '/' && path.startsWith(url + '/'))) link.setAttribute('aria-current', 'page');
          const symbol = document.createElement('span');
          symbol.setAttribute('aria-hidden', 'true');
          symbol.textContent = icon;
          link.append(symbol, name);
          nav.append(link);
        }
        nav.hidden = true;
        document.body.append(nav);
        let design = 'standard';
        try { if (localStorage.getItem(key) === 'vertical') design = 'vertical'; } catch (_) {}
        function applyDesign(value) {
          design = value;
          document.documentElement.dataset.salAppDesign = value;
          nav.hidden = value !== 'vertical';
        }
        applyDesign(design);
        const dialog = document.createElement('dialog');
        dialog.id = 'sal-app-settings';
        dialog.setAttribute('aria-labelledby', 'sal-app-settings-title');
        dialog.innerHTML = `<form method="dialog">
          <h2 id="sal-app-settings-title">App-Einstellungen</h2>
          <fieldset><legend>Design</legend>
            <label><input type="radio" name="app-design" value="standard"> Standard</label>
            <label><input type="radio" name="app-design" value="vertical"> Vertikal · Kurzvideo-Design</label>
          </fieldset><button type="submit">Fertig</button>
        </form>`;
        const appVersion = window.SalVideoApp.appVersion?.();
        if (appVersion) {
          const version = document.createElement('p');
          version.id = 'sal-app-version';
          version.textContent = 'App-Version: ' + appVersion;
          dialog.querySelector('fieldset').after(version);
        }
        dialog.addEventListener('change', event => {
          if (event.target.name !== 'app-design') return;
          applyDesign(event.target.value);
          try { localStorage.setItem(key, design); } catch (_) {}
        });
        entry.addEventListener('click', () => {
          dialog.querySelector('input[value="' + design + '"]').checked = true;
          dialog.showModal();
        });
        document.body.append(dialog);
      })();
    </script></body>''')
    html = html.replace('</body>', '''<script>
      (() => {
        const toggle = document.querySelector('.video-mobile-menu-toggle');
        const sidebar = document.getElementById('video-mobile-sidebar');
        const backdrop = document.querySelector('.video-mobile-menu-backdrop');
        if (!toggle || !sidebar || !backdrop) return;

        const mobile = matchMedia('(max-width: 700px)');
        const storageKey = 'sal-video-sidebar-collapsed';
        let desktopCollapsed = false;
        let mobileOpen = false;
        try { desktopCollapsed = localStorage.getItem(storageKey) === '1'; } catch (_) {}

        function renderMenu() {
          const drawerOpen = mobile.matches && mobileOpen;
          const expanded = mobile.matches ? drawerOpen : !desktopCollapsed;
          document.body.classList.toggle('video-sidebar-collapsed', desktopCollapsed);
          document.body.classList.toggle('video-menu-open', drawerOpen);
          backdrop.hidden = !drawerOpen;
          toggle.setAttribute('aria-expanded', String(expanded));
          toggle.setAttribute('aria-label', expanded ? 'Menü einklappen' : 'Menü öffnen');
          toggle.title = toggle.getAttribute('aria-label');
        }

        function closeDrawer() {
          mobileOpen = false;
          renderMenu();
          toggle.focus();
        }

        toggle.addEventListener('click', () => {
          if (mobile.matches) {
            if (mobileOpen) { closeDrawer(); return; }
            mobileOpen = true;
            renderMenu();
            sidebar.querySelector('a')?.focus();
          } else {
            desktopCollapsed = !desktopCollapsed;
            try { localStorage.setItem(storageKey, desktopCollapsed ? '1' : '0'); } catch (_) {}
            renderMenu();
          }
        });
        backdrop.addEventListener('click', closeDrawer);
        document.addEventListener('keydown', event => {
          if (event.key === 'Escape' && mobileOpen) closeDrawer();
        });
        mobile.addEventListener('change', () => { mobileOpen = false; renderMenu(); });
        renderMenu();
      })();
    </script></body>''')
    headers = dict(response.headers)
    headers.pop('content-length', None)
    if request.method == 'GET' and not request.headers.get('cookie') and not request.headers.get('authorization'):
        headers['X-SAL-Offline-Public'] = '1'
    return HTMLResponse(html, status_code=response.status_code, headers=headers)

def _fmt_site_date(raw_val, include_time: bool = False) -> str:
    from modules.site_formatting import format_date_value, get_configured_date_format
    return format_date_value(raw_val, get_configured_date_format(database), include_time=include_time)


def page(title, body, user=None, social=None):
    app_url = os.environ.get('SAL_VIDEO_ANDROID_URL', '').strip()
    if app_url.startswith('https://'):
        body = ('<style>.android-app-offer{display:none}@media(max-width:700px){.android-app-offer{display:block;padding:10px 14px;margin-bottom:12px;border-radius:8px;background:#be123c;color:#fff!important;text-align:center;font-weight:700}}</style>'
                f'<a class="android-app-offer" href="{escape(app_url, quote=True)}" rel="noopener">SAL Video für Android herunterladen ↓</a>' + body)
    from modules.cache_layer import settings_cache
    def _load_video_settings():
        with database() as db:
            return {row['key']: row['value'] for row in db.execute('SELECT key,value FROM video_settings')}
    settings = settings_cache.get_or_set('video_settings', 15.0, _load_video_settings)
    from modules.packages import render_free_live_banner
    with database() as db:
        free_live_banner = render_free_live_banner(db)
    site_title = settings.get('site_title') or 'SAL Videos'
    brand = f'<img src="{PREFIX}/site-logo" alt="" style="max-width:160px;max-height:42px;object-fit:contain;vertical-align:middle">' if (DATA / 'site-logo.png').is_file() else '<span>▶</span> ' + escape(site_title)
    disabled_mods = {x.strip() for x in str(settings.get('disabled_modules') or '').split(',') if x.strip()}
    mini_player_script = f'<script src="{PREFIX}/mini-player.js?v=20261208" defer></script>' if 'mini_player' not in disabled_mods else ''
    legal_footer_links = (
        f'<a href="{PREFIX}/roadmap" data-sal-rm-footer-link>Roadmap</a>'
        f'<a href="{PREFIX}/changelog" data-site-info="changelog">Changelog</a>'
        f'<a href="{PREFIX}/impressum" data-site-info="impressum">Kontakt</a>'
        f'<a href="{PREFIX}/agb" data-site-info="agb">AGB</a>'
        f'<a href="{PREFIX}/datenschutz" data-site-info="datenschutz">Datenschutzerklärung</a>'
        f'<a href="{PREFIX}/impressum" data-site-info="impressum">Impressum</a>'
    )
    site_footer = f'''<footer class="sal-site-footer" style="display:flex;justify-content:center;align-items:center;gap:16px;flex-wrap:wrap;padding:12px 16px 4px;margin:20px 0 0;border-top:1px solid #e2e8f0;font-size:13px;">
      <nav class="sal-footer-legal" aria-label="Projekt &amp; Rechtliches" style="display:flex;justify-content:center;gap:16px;flex-wrap:wrap;">{legal_footer_links}</nav>
    </footer>'''
    seo_title = settings.get('seo_title') or site_title
    seo_description = settings.get('seo_description') or settings.get('site_description', '')
    social_title = settings.get('social_title') or seo_title
    social_description = settings.get('social_description') or seo_description
    extra_meta = ''
    if social:
        seo_description = social['description']
        social_title = social['title']
        social_description = social['description']
        tags = [('og:type', social.get('type', 'video.other')), ('og:url', social['url']), ('og:site_name', site_title), ('twitter:card', social.get('card', 'summary_large_image')), ('twitter:title', social_title), ('twitter:description', social_description)]
        if social.get('image'):
            tags.extend([
                ('og:image', social['image']),
                ('og:image:secure_url', social['image']),
                ('og:image:type', 'image/jpeg'),
                ('og:image:width', '1200'),
                ('og:image:height', '630'),
                ('twitter:image', social['image']),
            ])
        extra_meta = ''.join(f'<meta {"name" if key.startswith("twitter:") else "property"}="{key}" content="{escape(value, quote=True)}">' for key, value in tags)
        extra_meta += f'<link rel="canonical" href="{escape(social["url"], quote=True)}">'
    badges = ''
    plans_dialog_html = ''
    if user:
        from modules.subscriptions import render_plans_dialog_html
        from modules.account_security import render_badge_html, resolve_user_display_badge
        act_ch_hdr = active_channel_context.get()
        with database() as db:
            u_row = db.execute('SELECT id FROM users WHERE LOWER(username)=LOWER(?)', (user,)).fetchone()
            chosen_b = resolve_user_display_badge(db, int(u_row['id']), author_channel_id=(act_ch_hdr['id'] if act_ch_hdr else None)) if u_row else None
            badges = render_badge_html(chosen_b) if chosen_b else ''
            plans_dialog_html = render_plans_dialog_html(db, PREFIX)
    admin_link = f'<a href="{PREFIX}/moderation">Moderation CP</a><a href="{PREFIX}/admin">⚙ Admin CP</a>' if user and admin_context.get() else ''
    if impersonation_context.get():
        act_ch_imp = active_channel_context.get()
        imp_who = f'{act_ch_imp["title"]} (@{act_ch_imp["name"]})' if act_ch_imp and act_ch_imp.get('title') else (user or '')
        body = (
            f'<div role="status" style="position:sticky;top:0;z-index:9999;display:flex;align-items:center;justify-content:space-between;gap:12px;flex-wrap:wrap;padding:12px 16px;background:linear-gradient(90deg,#b45309,#9a3412);color:#fff;border-radius:10px;margin-bottom:16px;box-shadow:0 6px 20px rgba(0,0,0,.28)">'
            f'<span><strong>🎭 Nachahmung aktiv:</strong> Du agierst vollständig als <strong>{escape(imp_who)}</strong></span>'
            f'<form method="post" action="{PREFIX}/admin/impersonation/stop" data-no-spa style="margin:0"><button type="submit" style="background:#fff;color:#9a3412;border:0;font-weight:800;padding:7px 14px;border-radius:8px;cursor:pointer">⏹ Nachahmung beenden</button></form>'
            f'</div>'
        ) + body
    if user:
        with database() as db:
            unread = db.execute('SELECT count(*) FROM notifications JOIN users ON users.id=notifications.user_id WHERE users.username=? AND notifications.is_read=0', (user,)).fetchone()[0]
            inbox_user = db.execute('SELECT id FROM users WHERE username=?', (user,)).fetchone()
            message_count = unread_messages(db, inbox_user['id']) if inbox_user else 0
    reg_open = str(settings.get('registration_enabled', '1')).strip().lower() not in ('0', 'false', 'no', 'off')
    guest_reg_btn = f'<a class="guest-register" href="{PREFIX}/register">Registrieren</a>' if reg_open else ''
    act_ch = active_channel_context.get() if user else None
    if user and act_ch and act_ch.get('avatar'):
        hdr_avatar_html = f'<img src="{PREFIX}/channels/{act_ch["id"]}/avatar" alt="" style="width:42px;height:42px;border-radius:50%;object-fit:cover;margin:-10px">'
    elif user:
        hdr_initial = (act_ch['title'] if act_ch and act_ch.get('title') else user)[:1].upper()
        hdr_avatar_html = escape(hdr_initial)
    else:
        hdr_avatar_html = ''
    hdr_label = (f'{act_ch["title"]} @{act_ch["name"]}' if act_ch and act_ch.get('name') else (user or '')) if user else ''
    prof_active_mark = ' ✓' if (act_ch and act_ch.get('is_profile_channel')) else ''
    account = (f'''<div class="top-actions"><details class="menu"><summary>＋ Erstellen</summary><div class="dropdown"><button type="button" id="open-upload">⇧ &nbsp; Videos hochladen</button><button type="button" id="open-short-upload">&#9654; &nbsp; Short Video hochladen</button><a href="/SALVideos/studio/posts/new">Beitrag erstellen</a><a href="/SALVideos/studio/podcasts/new" data-podcast-create>Podcast erstellen</a></div></details><a class="button top-videos" href="{PREFIX}/studio?tab=videos">Meine Videos</a><details class="menu"><summary class="avatar" aria-label="Profilmenü" id="current-avatar">{hdr_avatar_html}</summary><div class="dropdown profile"><strong id="current-channel">{escape(hdr_label)}</strong><a href="{PREFIX}/account">👤 Account-Profil bearbeiten</a><a href="{PREFIX}/account?tab=connections">🔗 Logins &amp; SSO</a><a href="{PREFIX}/my">📺 Mein Kanal</a><a href="{PREFIX}/notifications">🔔 Benachrichtigungen ({unread})</a><form method="post" action="{PREFIX}/logout"><button>Abmelden</button></form><hr><details data-profile-switch><summary>Profil / Kanal wechseln</summary><form method="post" action="{PREFIX}/account/select-profile" style="margin:0"><button type="submit" style="font-weight:700">👤 Profil auswählen{prof_active_mark}</button></form><div data-profile-switch-choices>Auswahl öffnen …</div><p data-profile-switch-status role="status"></p><a href="{PREFIX}/channels">＋ Kanal erstellen</a></details><hr><a href="/SALMusic/">SAL Music</a><a href="/SALSocial/">SAL Social</a><a href="{PREFIX}/label">Label CP</a>{f'<hr>{admin_link}' if admin_link else ''}</div></details></div>'''
               if user else f'<div class="guest-actions"><a href="{PREFIX}/login">Anmelden</a>{guest_reg_btn}</div>')
    if user:
        message_link = f'<a href="{PREFIX}/messages">Nachrichten (<span data-dm-count>{message_count}</span>)</a>'
        mail_menu = f'''<details class="menu dm-mail" data-dm-popup>
              <summary aria-label="Ungelesene Nachrichten ({message_count})" title="Nachrichten">✉<span data-dm-badge{' hidden' if not message_count else ''}>{message_count}</span></summary>
              <div class="dropdown dm-mail-panel"><strong>Neue Nachrichten</strong>
                <p data-dm-status role="status"></p><ul data-dm-list></ul>
                <button type="button" data-dm-more hidden>Weitere laden</button>
                <a href="{PREFIX}/messages">Zum Postfach</a>
              </div></details><script src="{PREFIX}/direct-messages.js" defer></script>'''
        account = account.replace(f'<a href="{PREFIX}/my">📺 Mein Kanal</a>', f'<a href="{PREFIX}/my">📺 Mein Kanal</a>' + message_link, 1)
        account = account.replace('<details class="menu"><summary class="avatar"', mail_menu + '<details class="menu"><summary class="avatar"', 1)
        account = account.replace(f'<a href="{PREFIX}/channels">＋ Kanal erstellen</a>', f'<a href="{PREFIX}/channels">＋ Kanal erstellen</a><a href="{PREFIX}/channels/manage">Kanäle verwalten</a><a data-no-spa href="{PREFIX}/karaoke">🎤 Karaoke</a>')
        account = account.replace(f'<a href="{PREFIX}/my">Mein Kanal</a>', f'<a href="{PREFIX}/my">Mein Kanal</a><a href="{PREFIX}/offline">⬇ Meine Offline-Videos</a><button type="button" onclick="document.getElementById(\'plans-dialog\').showModal()">💎 Premium &amp; VIP entdecken</button><a href="{PREFIX}/memberships">Meine Abos</a><a href="{PREFIX}/vip-group">👨‍👩‍👧‍👦 VIP-Gruppe</a>')
    can_live_studio = False
    if user:
        if admin_context.get():
            can_live_studio = True
        else:
            from modules.packages import active_free_live_window, effective_user_entitlements
            with database() as db:
                u_row = db.execute('SELECT id FROM users WHERE username=?', (user,)).fetchone()
                if u_row:
                    ent = effective_user_entitlements(db, int(u_row['id']))
                    can_live_studio = bool(ent['livestream_enabled'] or (
                        ent['membership_slug'] == 'free' and active_free_live_window(db)
                    ))
    if can_live_studio:
        account = account.replace('<div class="dropdown"><button type="button" id="open-upload">', f'<div class="dropdown"><a href="{PREFIX}/studio/live">🔴 Live-Studio</a><button type="button" id="open-upload">', 1)
    upload_fmt_pref = (settings.get('upload_format_preference') or 'webm_prefer').strip()
    upload_fmt_hint = 'Empfohlen: WebM (MP4 als Alternative · bis 2 GiB)' if upload_fmt_pref == 'webm_prefer' else 'Empfohlen: MP4 (WebM als Alternative · bis 2 GiB)'
    upload = (f'''<dialog id="upload-dialog"><div class="dialog-head"><strong>Videodetails</strong><button type="button" id="close-upload" aria-label="Schließen">✕</button></div><div class="dialog-content"><div id="drop-zone"><div class="upload-icon">↑</div><p>Datei hier ablegen oder auswählen</p><p style="margin:4px 0 0;font-size:13px;color:#64748b">{escape(upload_fmt_hint)}</p><input id="video-file" type="file" accept="video/webm,video/mp4,.webm,.mp4" hidden><div style="display:flex;gap:10px;flex-wrap:wrap;justify-content:center;margin-top:12px"><button type="button" id="choose-video">Datei auswählen</button><button type="button" id="open-youtube-import" data-upload-video-only>▶ YouTube-Video importieren</button><button type="button" id="open-youtube-channel-import" data-upload-video-only>📺 YouTube-Kanal importieren</button><button type="button" id="open-youtube-short-import" data-upload-short-only hidden>▶ YouTube-Short importieren</button></div></div><div id="video-details" hidden><label>Titel<input id="video-title" maxlength="100" required></label><label>Beschreibung<textarea id="video-description" maxlength="5000" rows="7"></textarea></label><label>Schlagw&#246;rter<input id="video-tags" maxlength="10000" placeholder="Durch Komma getrennt"></label><label>Sichtbarkeit<select id="video-visibility"><option value="private">Privat</option><option value="public">Öffentlich</option></select></label><label style="display:flex;align-items:center;gap:8px;margin:10px 0;cursor:pointer"><input type="checkbox" id="video-karaoke-prepare" style="width:auto;margin:0"> 🎤 Als Karaoke-Song aufbereiten (Gesang trennen &amp; Songtext automatisch laden)</label><p>Vorschaubild</p><div id="thumbnail-options"></div><button type="button" id="generate-thumbnails">Automatische Vorschaubilder erzeugen</button><label>Eigene Vorschaubilder (WebP, JPG, PNG; bis zu 8 Dateien)<input type="file" id="thumbnail-file" accept="image/webp,image/jpeg,image/png" multiple></label><p id="file-label"></p><button type="button" id="save-video" disabled>Details speichern</button></div><progress id="upload-progress" max="100" value="0" hidden></progress><p id="upload-status" role="status"></p></div></dialog><script src="/SALVideos/ui.js?v=2" defer></script>''' if user else '')
    if user:
        upload += '''<dialog id="youtube-import-dialog"><div class="dialog-head"><strong id="youtube-import-title">YouTube importieren</strong><button type="button" id="youtube-import-close" aria-label="Schlie&#223;en">&#10005;</button></div><div class="dialog-content"><form id="youtube-import-form"><label>YouTube-Adresse<input name="url" type="url" required maxlength="500" placeholder="https://www.youtube.com/..."></label><label style="display:flex;align-items:center;gap:8px;margin:10px 0;cursor:pointer"><input type="checkbox" name="karaoke_prepare" value="1" style="width:auto;margin:0"> 🎤 Als Karaoke-Song aufbereiten (Gesang trennen &amp; Songtext laden)</label><p id="youtube-import-hint">Videos werden lokal gespeichert und zun&#228;chst privat angelegt.</p><button type="submit">Import starten</button></form><p id="youtube-import-status" role="status" aria-live="polite"></p><a id="youtube-import-link" href="/SALVideos/studio?tab=videos">Meine Videos</a></div></dialog><script src="/SALVideos/youtube-import.js" defer></script>'''
    if user:
        upload += '''<dialog id="podcast-create-dialog"><div class="dialog-head"><strong>Podcast erstellen</strong><button type="button" data-podcast-close aria-label="Schlie&#223;en">&#10005;</button></div><div class="dialog-content"><p data-podcast-status role="status"></p><div data-podcast-content></div></div></dialog><script src="/SALVideos/podcast-popup.js" defer></script>'''
    if user:
        upload += plans_dialog_html
    if user:
        music_pub = (os.environ.get('SAL_MUSIC_PUBLIC_URL') or 'https://music.sal-sys.de').strip().rstrip('/') + '/'
        social_pub = (os.environ.get('SAL_SOCIAL_PUBLIC_URL') or 'https://social.sal-sys.de').strip().rstrip('/') + '/'
        upload = f'''<script src="{escape(music_pub, quote=True)}static/profile-switch.js?v=13" data-platform="video" data-music-public="{escape(music_pub, quote=True)}" data-social-public="{escape(social_pub, quote=True)}" data-music-base="/SALMUSIC/" data-video-base="/SALVideos/" defer onerror="document.querySelector('[data-profile-switch-status]').textContent='Profilwechsel nicht verfügbar. Bitte SAL Music und die Verbindung prüfen.'"></script>''' + upload
        upload += f'<a class="button" href="{PREFIX}/account/dashboard">Account-Dashboard</a>'
        upload += '<script src="/shared-chat.js" defer></script>'
    return HTMLResponse(f'''<!doctype html><html lang="de"><head><meta charset="utf-8"><script>try{{document.documentElement.dataset.theme=localStorage.getItem('sal-video-theme')==='dark'?'dark':'light'}}catch(e){{document.documentElement.dataset.theme='light'}}</script><meta name="viewport" content="width=device-width,initial-scale=1"><title>{escape(title)} · {escape(seo_title)}</title><meta name="description" content="{escape(seo_description, quote=True)}"><meta property="og:title" content="{escape(social_title, quote=True)}"><meta property="og:description" content="{escape(social_description, quote=True)}">{extra_meta}<style>
    *{{box-sizing:border-box}}body{{margin:0;background:#0f0f0f;color:#f1f1f1;font:15px system-ui}}a{{color:inherit;text-decoration:none}}header{{background:#0f0f0f;position:sticky;top:0;z-index:2;height:64px;padding:0 24px;display:flex;align-items:center;justify-content:space-between;gap:20px}}header form{{display:inline}}.brand{{font-weight:800;font-size:19px;white-space:nowrap}}.brand span{{color:#f34257}}.search{{color:#aaa;border:1px solid #333;border-radius:24px;padding:10px 20px;width:min(48vw,580px)}}.layout{{display:flex;min-height:calc(100vh - 64px)}}aside{{width:215px;flex-shrink:0;padding:15px 10px;border-right:1px solid #262626}}aside a{{display:block;padding:12px 15px;border-radius:10px}}aside a:hover,.selected{{background:#282828}}aside small{{display:block;color:#999;padding:20px 15px 4px}}main{{width:100%;max-width:1500px;padding:30px 28px}}h1{{font-size:25px}}.card{{background:#212121;padding:24px;border-radius:14px;margin:16px 0}}label{{display:block;margin:16px 0}}input,textarea{{display:block;width:100%;padding:12px;background:#181818;color:#fff;border:1px solid #555;border-radius:8px}}button,.button{{display:inline-block;border:0;background:#303030;color:white;padding:11px 18px;border-radius:20px;cursor:pointer}}button:hover,.button:hover{{background:#464646}}@media(max-width:700px){{aside{{width:70px}}aside .label,aside small,.search{{display:none}}main{{padding:20px 14px}}header{{padding:0 14px}}}}
    .top-actions{{display:flex;gap:12px;align-items:center}}.menu{{position:relative}}.menu summary{{list-style:none;cursor:pointer;background:#292929;padding:10px 16px;border-radius:25px}}.menu summary::-webkit-details-marker{{display:none}}.menu summary.avatar{{border-radius:50%;width:42px;height:42px;text-align:center;background:#7555c4;padding:10px;font-weight:700}}.dropdown{{position:absolute;right:0;top:50px;background:#272727;border-radius:14px;padding:14px;min-width:240px;box-shadow:0 8px 25px #0009}}.dropdown.profile{{width:min(440px,calc(100vw - 24px));max-height:calc(100vh - 85px);overflow-y:auto}}.dropdown.profile hr{{border:0;border-top:1px solid #666;margin:8px 0}}.dropdown a,.dropdown button,.dropdown strong{{display:block;width:100%;text-align:left;padding:12px;background:transparent;border-radius:6px}}.dropdown a:hover,.dropdown button:hover{{background:#444}}dialog{{width:min(820px,94vw);max-height:90vh;border:1px solid #444;border-radius:14px;padding:0;background:#202020;color:white}}dialog::backdrop{{background:#000b}}.dialog-head{{display:flex;justify-content:space-between;align-items:center;border-bottom:1px solid #444;padding:14px 24px}}.dialog-content{{padding:28px}}#drop-zone{{text-align:center;padding:75px 10px}}.upload-icon{{font-size:52px;background:#333;border-radius:50%;width:100px;height:100px;margin:auto}}progress{{width:100%;margin-top:16px}}select{{padding:10px;background:#303030;color:white;border:1px solid #666;border-radius:8px}}[hidden]{{display:none!important}}
    footer{{border-top:1px solid #353535;padding:22px 28px;color:#aaa;display:flex;gap:20px;flex-wrap:wrap}}footer a:hover{{color:#fff}}.sal-link{{border-top:1px solid #353535;margin-top:15px}}
    .dm-mail summary{{position:relative;display:grid;place-items:center;width:42px;height:42px;padding:0!important;font-size:23px;border-radius:50%!important}}
    .dm-mail summary [data-dm-badge]{{position:absolute;top:-3px;right:-5px;min-width:16px;padding:2px 4px;border-radius:99px;background:#a60c38;color:#fff;text-align:center;font-size:11px}}
    .dm-mail .dm-mail-panel{{width:min(330px,calc(100vw - 72px));max-height:min(65vh,480px);overflow:auto;padding:12px;overflow-wrap:anywhere;white-space:normal}}
    .dm-mail-panel ul{{list-style:none;padding:0;margin:6px 0}}
    .dm-mail-panel li{{border-bottom:1px solid #8885}}
    .dm-mail-panel li a{{display:grid;gap:3px;white-space:normal}}
    .dm-mail-panel [hidden]{{display:none!important}}
    .sal-site-footer{{display:grid;grid-template-columns:minmax(0,1fr) auto minmax(0,1fr);align-items:start;gap:14px 20px;padding-inline:0}}
    .sal-site-footer nav{{display:flex;flex-wrap:wrap;gap:8px 14px;min-width:0}}
    .sal-footer-project{{justify-content:center;text-align:center}}
    .sal-footer-legal{{justify-content:flex-end;text-align:right}}
    .sal-site-footer a:hover{{color:inherit;text-decoration:underline}}
    @media(max-width:760px){{.sal-site-footer{{grid-template-columns:1fr}}.sal-site-footer nav{{justify-content:center;text-align:center}}.sal-footer-project:empty{{display:none}}}}
    html[data-theme=light] body,html[data-theme=light] header{{background:#fff;color:#151515}}html[data-theme=light] .card,html[data-theme=light] .dropdown,html[data-theme=light] dialog{{background:#f3f3f3;color:#151515;border-color:#ddd}}html[data-theme=light] input,html[data-theme=light] textarea,html[data-theme=light] select{{background:white;color:#151515;border-color:#aaa}}html[data-theme=light] button,html[data-theme=light] .button,html[data-theme=light] .menu summary{{background:#eee;color:#151515}}html[data-theme=light] .dropdown button{{background:transparent}}html[data-theme=light] aside a:hover,html[data-theme=light] .selected{{background:#eee}}html[data-theme=light] .channel-tabs a{{color:#151515}}html[data-theme=light] .channel-ident p{{color:#555}}html[data-theme=light] footer{{color:#555;border-color:#ddd}}
    .brand-group{{display:flex;align-items:center;gap:8px;min-width:0;flex-shrink:0}}.membership-badge{{display:inline-flex;align-items:center;padding:5px 11px;border:1px solid #f5a5bb;border-radius:999px;background:#ffe5ed;color:#a00037;font-size:14px;font-weight:750;line-height:1.2;white-space:nowrap}}@media(max-width:700px){{.brand-group{{gap:5px}}.membership-badge{{font-size:12px;padding:4px 7px}}}}
    .sal-info-md h2{{margin:20px 0 8px;font-size:18px;border-bottom:1px solid rgba(128,128,128,.25);padding-bottom:6px}}.sal-info-md h2:first-child{{margin-top:0}}.sal-info-md ul{{margin:6px 0 14px;padding-left:20px;display:grid;gap:6px}}.sal-info-md li{{line-height:1.5}}.sal-info-md code{{padding:1px 5px;border-radius:5px;background:rgba(128,128,128,.2);font-size:13px}}
    </style></head><body><header><div class="brand-group"><a class="brand" href="{PREFIX}/">{brand}</a>{badges}</div><div class="search">Videos entdecken</div><nav><button type="button" id="theme-toggle" aria-label="Hell- oder Dunkelmodus wechseln">◐ Design</button> {account}</nav></header>{free_live_banner}<div class="layout"><aside><a href="{PREFIX}/" class="selected">⌂ <span class="label">Startseite</span></a><small>DEIN BEREICH</small><a href="{PREFIX}/my">◉ <span class="label">Mein Kanal</span></a><a href="{PREFIX}/studio?tab=videos">▤ <span class="label">Meine Videos</span></a><a href="{PREFIX}/offline">⬇ <span class="label">Offline-Videos</span></a><a class="sal-link" href="/SALMusic/">♫ <span class="label">Zu SAL Music</span></a><a href="{PREFIX}/movies">🎬 <span class="label">SAL Movies</span></a></aside><main><h1>{escape(title)}</h1>{body}{site_footer}</main></div><dialog id="sal-info-dialog"><div class="dialog-head"><strong id="sal-info-title">Information</strong><button type="button" id="sal-info-close" aria-label="Schließen">✕</button></div><div class="dialog-content sal-info-md" id="sal-info-body" style="max-height:74vh;overflow:auto"></div></dialog>{upload}<script>document.getElementById('theme-toggle').onclick=()=>{{const d=document.documentElement;d.dataset.theme=d.dataset.theme==='dark'?'light':'dark';try{{localStorage.setItem('sal-video-theme',d.dataset.theme)}}catch(e){{}}}};</script><script>(()=>{{const dlg=document.getElementById('sal-info-dialog');if(!dlg||typeof dlg.showModal!=='function')return;const t=document.getElementById('sal-info-title'),b=document.getElementById('sal-info-body');document.getElementById('sal-info-close').onclick=()=>dlg.close();dlg.addEventListener('click',e=>{{if(e.target===dlg)dlg.close()}});const apiBase=location.pathname.startsWith('/SALVideos/')?'/SALVideos':'';document.querySelectorAll('a[data-site-info]').forEach(a=>a.addEventListener('click',async ev=>{{if(ev.metaKey||ev.ctrlKey||ev.shiftKey||ev.altKey||ev.button!==0)return;ev.preventDefault();const kind=a.dataset.siteInfo;t.textContent=a.textContent;b.textContent='Wird geladen …';dlg.showModal();try{{const r=await fetch(apiBase+'/info/'+encodeURIComponent(kind)+'.json',{{credentials:'same-origin'}});if(!r.ok)throw Error('HTTP '+r.status);const d=await r.json();t.textContent=d.title||a.textContent;if(d.html)b.innerHTML=d.html;else b.textContent=d.content||'Noch keine Einträge vorhanden.';}}catch(_){{b.textContent='Inhalt konnte nicht geladen werden.';}}}}));}})();</script>{mini_player_script}<script src="{PREFIX}/site-offline.js" defer></script><script src="{PREFIX}/spa-nav.js?v=2" defer></script></body></html>''')

@app.get('/site-logo')
def site_logo():
    path = DATA / 'site-logo.png'
    if not path.is_file():
        raise HTTPException(404)
    return FileResponse(path, media_type='image/png', headers={'Cache-Control': 'no-cache', 'X-Content-Type-Options': 'nosniff'})


@app.get('/social-logo.png')
def social_logo():
    path = DATA / 'site-logo.png'
    if path.is_file():
        return FileResponse(path, media_type='image/png', headers={'Cache-Control': 'no-cache', 'X-Content-Type-Options': 'nosniff'})
    from io import BytesIO
    from PIL import ImageDraw
    image = Image.new('RGB', (600, 600), '#141414')
    draw = ImageDraw.Draw(image)
    draw.rounded_rectangle((70, 165, 530, 435), radius=75, fill='#ef1648')
    draw.polygon([(250, 220), (250, 380), (385, 300)], fill='white')
    output = BytesIO()
    image.save(output, 'PNG')
    output.seek(0)
    return StreamingResponse(output, media_type='image/png', headers={'Cache-Control': 'public, max-age=3600', 'X-Content-Type-Options': 'nosniff'})


@app.get('/paypal/return')
def paypal_return(request: Request):
    handler = getattr(app.state, 'handle_paypal_return', None)
    if handler:
        return handler(request)
    user = current(request)
    return page('PayPal-Rückleitung', '<section class="card"><p>Du bist von PayPal zurückgekehrt.</p><a class="button" href="/SALVideos/">Zur Startseite</a></section>', user['username'] if user else None)


@app.get('/paypal/cancel')
def paypal_cancel(request: Request):
    user = current(request)
    return page('PayPal-Abbruch', '<section class="card"><p>Die PayPal-Buchung wurde abgebrochen. Es wurde hier keine Mitgliedschaft freigeschaltet.</p><a class="button" href="/SALVideos/">Zur Startseite</a></section>', user['username'] if user else None)

@app.post('/bank-orders')
def create_bank_order(request: Request, plan: str = Form(...)):
    user = current(request)
    if not user:
        if 'application/json' not in request.headers.get('accept', ''):
            return RedirectResponse(PREFIX + '/login?next=' + quote(PREFIX + '/memberships'), status_code=303)
        raise HTTPException(401, 'Bitte zuerst anmelden.')
    if plan not in ('premium', 'vip'):
        raise HTTPException(422)
    with database() as db:
        bank = {row['key']: row['value'] for row in db.execute("SELECT key,value FROM video_settings WHERE key LIKE 'bank_%'")}
        if any(not bank.get('bank_' + key, '').strip() for key in ('recipient', 'iban', 'bic', 'name')):
            raise HTTPException(503, 'Überweisung ist noch nicht eingerichtet.')
        order_id = 'SAL-' + secrets.token_hex(8).upper()
        price_row = db.execute('SELECT value FROM video_settings WHERE key=?', ('price_' + plan + '_cents',)).fetchone()
        cents = int(price_row['value']) if price_row else (999 if plan == 'premium' else 1999)
        db.execute('INSERT INTO bank_orders(id,user_id,plan,amount_cents) VALUES (?,?,?,?)', (order_id, user['id'], plan, cents))
    amount = f'{cents // 100},{cents % 100:02d}'
    body = f'''<section class="card"><h2>Überweisung für {escape(plan.upper())}</h2><p>Betrag: <strong>{amount} €</strong></p><p>Empfänger: {escape(bank['bank_recipient'])}<br>IBAN: {escape(bank['bank_iban'])}<br>BIC: {escape(bank['bank_bic'])}<br>Bank: {escape(bank['bank_name'])}<br>Verwendungszweck: <strong>{order_id}</strong></p><p>Nach Eingang wird deine Bestellung manuell geprüft und freigeschaltet. Eine automatische monatliche Abbuchung per Überweisung ist nicht eingerichtet.</p></section>'''
    return page('Überweisung', body, user['username'])


def _render_simple_markdown(text: str) -> str:
    if not (text or '').strip():
        return '<p>Noch keine Einträge vorhanden.</p>'
    def _inline(line: str) -> str:
        s = escape(line)
        s = re.sub(r'\*\*(.+?)\*\*', r'<strong>\1</strong>', s)
        s = re.sub(r'`([^`]+)`', r'<code>\1</code>', s)
        return s
    parts = []
    in_list = False
    for raw in text.splitlines():
        line = raw.strip()
        if not line:
            if in_list:
                parts.append('</ul>')
                in_list = False
            continue
        if line.startswith('# '):
            if in_list:
                parts.append('</ul>'); in_list = False
            parts.append(f'<h2 style="font-size:21px;margin-top:0">{_inline(line[2:])}</h2>')
        elif line.startswith('## '):
            if in_list:
                parts.append('</ul>'); in_list = False
            parts.append(f'<h2>{_inline(line[3:])}</h2>')
        elif line.startswith('### '):
            if in_list:
                parts.append('</ul>'); in_list = False
            parts.append(f'<h3>{_inline(line[4:])}</h3>')
        elif line.startswith('- ') or line.startswith('* '):
            if not in_list:
                parts.append('<ul>')
                in_list = True
            parts.append(f'<li>{_inline(line[2:])}</li>')
        else:
            if in_list:
                parts.append('</ul>'); in_list = False
            parts.append(f'<p>{_inline(line)}</p>')
    if in_list:
        parts.append('</ul>')
    return ''.join(parts)


def _read_video_changelog_md() -> str:
    src = Path(__file__).with_name('CHANGELOG.md')
    if src.is_file():
        return src.read_text(encoding='utf-8')
    fallback = INFO_DIR / 'CHANGELOG.md'
    return fallback.read_text(encoding='utf-8') if fallback.is_file() else ''


@app.get('/info/{page_name}.json')
def video_info_json(page_name: str):
    if page_name == 'changelog':
        md = _read_video_changelog_md()
        return JSONResponse(
            {'title': 'Changelog · SAL Videos', 'content': md, 'html': _render_simple_markdown(md)},
            headers={'Cache-Control': 'no-cache'},
        )
    if page_name == 'roadmap':
        return RedirectResponse(PREFIX + '/api/roadmap', status_code=307)
    if page_name in {'impressum', 'datenschutz', 'agb'}:
        from modules.site_formatting import LEGAL_PAGES
        meta = LEGAL_PAGES[page_name]
        with database() as db:
            row = db.execute('SELECT value FROM video_settings WHERE key=?', (meta['setting_key'],)).fetchone()
        raw_text = (row['value'] if row and row['value'] and row['value'].strip() else meta['default']).strip()
        return JSONResponse(
            {'title': meta['title'], 'content': raw_text, 'html': _render_simple_markdown(raw_text)},
            headers={'Cache-Control': 'no-cache'},
        )
    raise HTTPException(404, 'Inhalt nicht gefunden.')


@app.get('/changelog')
@app.get('/impressum')
@app.get('/datenschutz')
@app.get('/agb')
def information(request: Request):
    key = request.url.path.rsplit('/', 1)[-1]
    if key in {'impressum', 'datenschutz', 'agb'}:
        from modules.site_formatting import LEGAL_PAGES
        meta = LEGAL_PAGES[key]
        with database() as db:
            row = db.execute('SELECT value FROM video_settings WHERE key=?', (meta['setting_key'],)).fetchone()
        raw_text = (row['value'] if row and row['value'] and row['value'].strip() else meta['default']).strip()
        title = meta['title']
        body = '<div class="card sal-info-md">' + _render_simple_markdown(raw_text) + '</div>'
    else:
        title = 'Changelog'
        body = '<div class="card sal-info-md">' + _render_simple_markdown(_read_video_changelog_md()) + '</div>'
    user = current(request)
    return page(title, body, user['username'] if user else None)

def ensure_user_profile_channel(db, user_id: int):
    """Stellt sicher, dass jeder Account automatisch einen eigenen Profil-Kanal besitzt."""
    u = db.execute('SELECT id, username, profile_channel_id FROM users WHERE id=?', (int(user_id),)).fetchone()
    if not u:
        return None
    prof_cid = u['profile_channel_id'] if 'profile_channel_id' in u.keys() else None
    if prof_cid:
        existing = db.execute('SELECT * FROM channels WHERE id=? AND user_id=?', (int(prof_cid), int(user_id))).fetchone()
        if existing:
            return existing
    matched = db.execute(
        '''SELECT c.* FROM channels c
           LEFT JOIN music_artist_channels m ON m.channel_id=c.id
           WHERE c.user_id=? AND LOWER(c.name)=LOWER(?)
           ORDER BY CASE WHEN m.channel_id IS NULL THEN 0 ELSE 1 END, c.id ASC LIMIT 1''',
        (int(user_id), u['username']),
    ).fetchone()
    if matched:
        db.execute('UPDATE users SET profile_channel_id=? WHERE id=?', (int(matched['id']), int(user_id)))
        return matched
    base = re.sub(r'[^A-Za-z0-9_-]', '-', (u['username'] or 'profil')).strip('-_')[:32]
    if len(base) < 3:
        base = (base + 'profil')[:32]
    candidate = base
    suffix = 1
    while db.execute('SELECT 1 FROM channels WHERE LOWER(name)=LOWER(?)', (candidate,)).fetchone():
        suffix += 1
        candidate = f'{base[:34]}-{suffix}'
    cur = db.execute(
        'INSERT INTO channels(user_id,name,title,description) VALUES (?,?,?,?)',
        (int(user_id), candidate, (u['username'] or candidate)[:100], ''),
    )
    new_cid = int(cur.lastrowid)
    db.execute('UPDATE users SET profile_channel_id=? WHERE id=?', (new_cid, int(user_id)))
    return db.execute('SELECT * FROM channels WHERE id=?', (new_cid,)).fetchone()


def current(request):
    admin_context.set(False)
    impersonation_context.set(False)
    artist_context.set(False)
    active_channel_context.set(None)
    if request.session.get('impersonator_id'):
        if request.session.get('impersonation_until', 0) <= time.time():
            request.session.clear()
            return None
        impersonation_context.set(True)
    uid = request.session.get('uid')
    if not isinstance(uid, int):
        return None
    refresh_shared_membership(uid)
    with database() as db:
        user = db.execute('SELECT * FROM users WHERE id=? AND status=?', (uid, 'active')).fetchone()
        if user:
            if not impersonation_context.get():
                from modules.packages import credit_weekly_coins
                credit_weekly_coins(db, uid)
            prof_ch = ensure_user_profile_channel(db, uid)
            channel = db.execute('''SELECT c.id, c.name, c.title, c.avatar FROM channels c LEFT JOIN channel_members m ON m.channel_id=c.id AND m.user_id=?
                WHERE (c.user_id=? OR m.user_id=?) ORDER BY CASE WHEN c.id=? THEN 0 WHEN c.user_id=? THEN 1 ELSE 2 END,c.id LIMIT 1''',
                (uid, uid, uid, request.session.get('channel_id'), uid)).fetchone()
            if channel:
                artist_context.set(bool(db.execute('SELECT 1 FROM agency_artist_channels WHERE channel_id=? UNION ALL SELECT 1 FROM music_artist_channels WHERE channel_id=? LIMIT 1', (channel['id'], channel['id'])).fetchone()))
                active_channel_context.set({
                    'id': int(channel['id']),
                    'name': channel['name'],
                    'title': channel['title'],
                    'avatar': channel['avatar'] or '',
                    'is_profile_channel': bool(prof_ch and int(channel['id']) == int(prof_ch['id'])),
                })
        if user and not request.session.get('impersonator_id') and (user['is_admin'] or request.session.get('admin_until', 0) > time.time()):
            admin_context.set(True)
        return user

def active_channel(request, user):
    with database() as db:
        query = '''SELECT channels.*, CASE WHEN channels.user_id=? THEN 'owner' ELSE channel_members.role END AS access_role
                   FROM channels LEFT JOIN channel_members ON channel_members.channel_id=channels.id AND channel_members.user_id=?
                   WHERE (channels.user_id=? OR channel_members.user_id=?)'''
        args = (user['id'], user['id'], user['id'], user['id'])
        channel = db.execute(query + ' AND channels.id=?', args + (request.session.get('channel_id'),)).fetchone()
        if not channel:
            channel = db.execute(query + ' ORDER BY CASE WHEN channels.user_id=? THEN 0 ELSE 1 END,channels.id LIMIT 1', args + (user['id'],)).fetchone()
        if channel and channel['access_role'] != 'owner' and request.method == 'POST':
            route = getattr(request.scope.get('route'), 'path', '')
            if route in {'/api/videos/upload', '/api/youtube-import', '/studio/videos/bulk'}:
                require_channel_role(channel, {'admin', 'uploader'})
            elif (
                route in {
                    '/my', '/my/avatar', '/my/avatar/remove', '/my/banner', '/my/banner/remove',
                    '/my/watermark', '/my/watermark/settings', '/my/watermark/remove',
                    '/studio/trailer', '/studio/about', '/studio/links',
                    '/studio/links/{link_id}/display', '/studio/links/{link_id}/delete',
                    '/studio/posts',
                }
                or route.startswith('/studio/home')
                or route.startswith('/playlists')
                or route.startswith('/studio/podcasts')
                or route.startswith('/api/podcasts/')
            ):
                require_channel_role(channel, {'admin', 'manager'})
            elif route == '/watch/{video_id}/comments':
                pass
            elif route.startswith('/api/cloud/'):
                require_channel_role(channel, set())
            else:
                require_channel_role(channel, {'admin'})
        return channel


def require_live_channel(request, channel_id: int | None = None):
    user = current(request)
    if not user:
        raise HTTPException(401, 'Bitte anmelden.')
    is_admin = not request.session.get('impersonator_id') and bool(user['is_admin'] or request.session.get('admin_until', 0) > time.time())
    if not is_admin:
        from modules.packages import active_free_live_window, effective_user_entitlements
        with database() as db:
            ent = effective_user_entitlements(db, int(user['id']))
            free_window = ent['membership_slug'] == 'free' and active_free_live_window(db)
        if not ent['livestream_enabled'] and not free_window:
            raise HTTPException(403, 'Live-Streaming erfordert ein Creator-Zusatzpaket oder ein aktives Gratis-Live-Zeitfenster.')
    takeover = request.session.get('live_takeover') or {}
    live_route = getattr(request.scope.get('route'), 'path', request.url.path)
    if takeover and live_route.startswith(('/studio/live','/api/live/')) and (channel_id is None or channel_id==takeover.get('channel')):
        if not is_admin or takeover.get('expires',0)<=time.time():
            request.session.pop('live_takeover',None)
            raise HTTPException(403,'Übernahmesitzung abgelaufen. Studio neu öffnen.')
        with database() as db:
            target=db.execute('SELECT * FROM channels WHERE id=?',(takeover['channel'],)).fetchone()
            if target:
                return user, dict(target,access_role='admin')
    if channel_id is not None:
        with database() as db:
            role = channel_role(db, int(channel_id), int(user['id']))
            if role not in {'owner', 'admin'}:
                raise HTTPException(403, 'Für diesen Kanal fehlen die Verwaltungsrechte.')
            row = db.execute('SELECT * FROM channels WHERE id=?', (int(channel_id),)).fetchone()
            if not row:
                raise HTTPException(404, 'Kanal nicht gefunden.')
            ch = dict(row)
            ch['access_role'] = role
            return user, ch
    channel = active_channel(request, user)
    if not channel or channel['access_role'] not in {'owner', 'admin'}:
        raise HTTPException(403, 'Für diesen Kanal fehlen die Verwaltungsrechte.')
    return user, channel


@app.get('/studio/live')
def live_studio(request: Request):
    user, channel = require_live_channel(request)
    with database() as db:
        player_domains="\n".join(row["domain"] for row in db.execute("SELECT domain FROM live_player_domains WHERE channel_id=? ORDER BY domain",(channel["id"],)).fetchall())
    phone_panel = """
        <dialog data-studio-phone aria-labelledby="sip-desk-title">
          <div class="dialog-head"><h2 id="sip-desk-title">Telefonzentrale (Home-PBX)</h2><button type="button" data-phone-close aria-label="Schließen">✕</button></div>
          <div data-phone-content></div>
        </dialog>"""
    phone_nav = ''
    bonus_enabled = 'sal_live_bonus' not in getattr(request.state, 'disabled_video_modules', ())
    countdown_button = '<button type="button" data-lb-open="countdown">⏳ Countdown</button>' if bonus_enabled else ''
    ticker_button = '<button type="button" data-lb-open="ticker">Live-Ticker</button><span data-lb-st role="status"></span>' if bonus_enabled else ''
    is_admin = not request.session.get('impersonator_id') and bool(user['is_admin'] or request.session.get('admin_until', 0) > time.time())
    from modules.packages import get_livestream_quota_status
    with database() as db:
        settings = db.execute('SELECT title,description,enabled,live_public,chat_overlay_enabled,live_views_count,live_likes_count FROM channel_live_settings WHERE channel_id=?', (channel['id'],)).fetchone()
        quota = get_livestream_quota_status(db, int(user['id']), force_admin=is_admin)
    chat_overlay_on = bool(settings['chat_overlay_enabled']) if settings is not None else True
    studio_live_views = int(settings['live_views_count'] or 0) if settings is not None else 0
    studio_live_likes = int(settings['live_likes_count'] or 0) if settings is not None else 0
    if quota['unlimited']:
        quota_text = '⏱ Kontingent: Unbegrenzt'
    else:
        rem_min = quota['remaining_seconds'] // 60
        lim_min = quota['limit_seconds'] // 60
        quota_text = f'⏱ {rem_min}/{lim_min} Min. frei · {quota["window_label"]}'
    quota_cls = 'is-live' if quota['allowed'] else 'is-private'
    title = settings['title'] if settings else ''
    description = settings['description'] if settings else ''
    is_public = bool(settings and settings['live_public'])
    status = 'Freigegeben' if is_public else 'Nicht öffentlich'
    status_cls = 'is-live' if is_public else 'is-private'
    rtmp_url = os.environ.get('SAL_VIDEO_RTMP_URL', '').rstrip('/')
    suite_url = os.environ.get('SAL_SUITE_URL', 'https://sal-sys.de').rstrip('/')
    if urlsplit(suite_url).scheme not in {'http', 'https'} or not urlsplit(suite_url).netloc:
        suite_url = 'https://sal-sys.de'
    body = f'''<style>
    main:has(.live-studio){{max-width:none!important}}
    .live-studio{{background:#0d0d10;color:#f4f4f5;border:1px solid #27272a;border-radius:16px;padding:18px;display:grid;grid-template-columns:156px minmax(0,1fr) clamp(350px,28vw,480px);gap:18px;align-items:start}}
    .live-studio *{{box-sizing:border-box}}
    html body .live-studio button,html body .live-studio .button{{background:#27272a!important;color:#f4f4f5!important;border:1px solid #3f3f46!important;border-radius:10px!important;padding:8px 13px!important;font-size:13px!important;font-weight:600!important;cursor:pointer;transition:background .15s,border-color .15s,opacity .15s}}
    html body .live-studio button:hover:not(:disabled),html body .live-studio .button:hover{{background:#3f3f46!important;border-color:#52525b!important}}
    html body .live-studio button:disabled{{opacity:.45;cursor:not-allowed}}
    html body .live-studio button.is-primary{{background:#be123c!important;border-color:#e11d48!important;color:#fff!important}}
    html body .live-studio button.is-primary:hover:not(:disabled){{background:#e11d48!important}}
    html body .live-studio button.is-danger{{background:#450a0a!important;border-color:#991b1b!important;color:#fecaca!important}}
    html body .live-studio button.is-danger:hover:not(:disabled){{background:#7f1d1d!important}}
    html body .live-studio input,html body .live-studio textarea,html body .live-studio select{{width:100%;background:#141418!important;color:#f4f4f5!important;border:1px solid #3f3f46!important;padding:9px 11px;border-radius:8px;font-size:13px}}
    html body .live-studio input:focus,html body .live-studio textarea:focus,html body .live-studio select:focus{{outline:none;border-color:#e11d48!important}}
    html body .live-studio input[type=checkbox]{{width:auto;accent-color:#e11d48}}
    .live-nav{{display:grid;align-content:start;gap:8px;position:sticky;top:76px}}
    .live-nav-title{{font-size:13px;text-transform:uppercase;letter-spacing:.06em;color:#a1a1aa;padding:2px 4px}}
    html body .live-nav button{{width:100%;text-align:left;padding:10px 12px!important;border-radius:10px!important}}
    html body .live-nav button[aria-pressed=true]{{background:#be123c!important;border-color:#e11d48!important;color:#fff!important}}
    .live-workspace{{min-width:0;display:grid;gap:12px}}
    .live-topbar{{display:flex;align-items:center;justify-content:space-between;gap:10px;flex-wrap:wrap;padding:2px 2px 4px}}
    .live-topbar-meta{{display:flex;align-items:center;gap:8px;flex-wrap:wrap;min-width:0}}
    .live-channel-name{{font-size:16px;font-weight:700}}
    .live-status-pill{{display:inline-flex;align-items:center;gap:5px;padding:3px 9px;border-radius:999px;font-size:12px;font-weight:700}}
    .live-status-pill.is-live{{background:#052e16;color:#86efac;border:1px solid #166534}}
    .live-status-pill.is-private{{background:#27272a;color:#d4d4d8;border:1px solid #3f3f46}}
    .live-viewers-box{{position:relative;display:inline-block}}
    .live-viewers-box summary{{list-style:none;cursor:pointer;display:inline-flex;align-items:center;gap:5px;padding:4px 10px;border-radius:999px;background:#18181b;border:1px solid #3f3f46;color:#f4f4f5;font-size:12px;font-weight:700;user-select:none}}
    .live-viewers-box summary::-webkit-details-marker{{display:none}}
    .live-viewers-box summary:hover{{background:#27272a}}
    .live-viewers-list{{position:absolute;top:calc(100% + 6px);left:0;z-index:20;min-width:220px;max-width:min(320px,calc(100vw - 24px));max-height:260px;overflow-y:auto;background:#18181b;border:1px solid #3f3f46;border-radius:12px;padding:8px;box-shadow:0 12px 30px #000a;display:grid;gap:4px}}
    .live-viewer-row{{display:flex;align-items:center;justify-content:space-between;gap:8px;padding:5px 8px;border-radius:8px;background:#202026;font-size:12.5px;color:#f4f4f5}}
    .live-viewer-tag{{padding:1px 6px;border-radius:999px;font-size:10px;font-weight:700;background:#be123c;color:#fff;white-space:nowrap}}
    .live-viewer-tag.is-guest{{background:#475569}}
    .live-viewer-tag.is-stage{{background:#047857}}
    .live-topbar-actions{{display:flex;align-items:center;gap:8px;flex-wrap:wrap}}
    .live-open-link{{display:inline-flex;align-items:center;gap:5px;padding:6px 11px;border-radius:999px;background:#18181b;border:1px solid #3f3f46;color:#93c5fd;font-size:12px;font-weight:600}}
    .live-open-link:hover{{background:#27272a}}
    .live-preview{{background:#050505;border:1px solid #2e2e34;border-radius:14px;min-height:260px;display:grid;place-items:center;position:relative;overflow:hidden}}
    .live-preview:fullscreen,.live-preview:-webkit-full-screen{{border-radius:0;border:0;width:100vw;height:100vh;background:#000}}
    .live-preview video,.live-preview canvas{{width:100%;max-height:54vh;aspect-ratio:16/9;object-fit:contain;display:block;background:#050505}}
    .live-preview:fullscreen video,.live-preview:fullscreen canvas{{max-height:100vh;height:100%;width:100%;object-fit:contain!important}}
    .live-placeholder{{padding:28px 20px;text-align:center;max-width:520px}}
    .live-placeholder h2{{margin:0 0 8px;font-size:18px}}
    .live-placeholder p{{margin:0;color:#a1a1aa;font-size:13px;line-height:1.5}}
    .live-preview video[hidden],.live-preview canvas[hidden],.live-placeholder[hidden],.live-pane[hidden]{{display:none!important}}
    .live-preview-tools{{position:absolute;top:10px;right:10px;z-index:4;display:flex;gap:6px;flex-wrap:wrap;justify-content:flex-end}}
    html body .live-preview-tools button{{background:rgba(15,15,20,.78)!important;backdrop-filter:blur(8px);border:1px solid rgba(255,255,255,.18)!important;color:#fff!important;padding:6px 10px!important;border-radius:999px!important;font-size:12px!important}}
    html body .live-preview-tools button[aria-pressed=true]{{background:rgba(190,18,60,.9)!important;border-color:#fb7185!important}}
    .live-stream-overlay{{position:absolute;left:12px;bottom:12px;z-index:3;width:min(54%,360px);max-height:62%;overflow:hidden;pointer-events:none;display:flex;flex-direction:column;justify-content:flex-end;-webkit-mask-image:linear-gradient(to bottom,transparent 0%,#000 18%,#000 100%);mask-image:linear-gradient(to bottom,transparent 0%,#000 18%,#000 100%)}}
    .live-stream-overlay[hidden]{{display:none!important}}
    .live-overlay-list{{display:flex;flex-direction:column;gap:5px;overflow-y:auto;scrollbar-width:none;-ms-overflow-style:none;padding-top:18px;max-height:100%}}
    .live-overlay-list::-webkit-scrollbar{{display:none}}
    .live-overlay-msg{{background:rgba(10,10,14,.72);backdrop-filter:blur(6px);border:1px solid rgba(255,255,255,.12);border-radius:10px;padding:5px 9px;font-size:12.5px;line-height:1.4;color:#fff;text-shadow:0 1px 2px rgba(0,0,0,.8);overflow-wrap:anywhere;width:fit-content;max-width:100%}}
    .live-overlay-msg strong{{color:#fda4af;margin-right:4px}}
    .live-overlay-msg .chat-badge{{display:inline-flex!important;align-items:center;padding:2px 7px!important;margin:0 5px 0 2px!important;border-radius:999px!important;background:#a82650!important;color:#fff!important;font-size:10px!important;font-weight:700!important;line-height:1.25!important;white-space:nowrap;vertical-align:middle;text-shadow:none!important}}
    .live-overlay-msg .chat-badge.is-guest{{background:#475569!important}}
    .live-webcam-bar{{background:linear-gradient(135deg,#1c1218,#18181b);border:1px solid #522334;border-radius:12px;padding:12px 14px;display:grid;gap:8px}}
    .live-webcam-head{{display:flex;align-items:center;justify-content:space-between;gap:10px;flex-wrap:wrap}}
    .live-webcam-head strong{{font-size:14px;display:flex;align-items:center;gap:6px}}
    .live-device-row{{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,210px),1fr));gap:8px}}
    .live-device-row label{{display:grid;gap:4px;margin:0;font-size:12px;color:#d4d4d8}}
    .live-device-row select{{padding:7px 9px!important;font-size:12.5px!important}}
    .live-audio-mixer{{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,230px),1fr));gap:12px;background:#16161a;border:1px solid #2e2e34;border-radius:12px;padding:11px 14px}}
    .live-mixer-ctrl{{display:grid;gap:5px;font-size:12.5px;color:#e4e4e7}}
    .live-mixer-head{{display:flex;align-items:center;justify-content:space-between;gap:8px}}
    .live-mixer-row{{display:flex;align-items:center;gap:8px}}
    html body .live-studio .live-mixer-mute{{flex:none;padding:4px 8px!important;font-size:12px!important;border-radius:8px!important;min-width:34px}}
    html body .live-studio .live-mixer-mute[aria-pressed=true]{{background:#7f1d1d!important;border-color:#ef4444!important;color:#fecaca!important}}
    html body .live-studio input[type=range]{{width:100%!important;padding:0!important;margin:0!important;height:22px!important;accent-color:#e11d48;background:transparent!important;border:0!important;border-radius:0!important;cursor:pointer}}
    .live-vu-track{{height:5px;border-radius:999px;background:#27272a;overflow:hidden}}
    .live-vu-fill{{height:100%;width:0%;background:linear-gradient(90deg,#22c55e,#eab308,#ef4444);transition:width 60ms linear}}
    .stage-chip-vol{{display:inline-flex;align-items:center;gap:4px;font-size:11px;color:#d4d4d8}}
    html body .live-studio .stage-chip-vol input[type=range]{{width:70px!important;height:18px!important}}
    .live-webcam-hint{{margin:0;color:#a1a1aa;font-size:12px;line-height:1.4}}
    .live-stage-bar{{background:#16161a;border:1px solid #2e2e34;border-radius:12px;padding:10px 13px;display:grid;gap:8px}}
    .live-stage-layouts{{display:flex;gap:6px;flex-wrap:wrap;align-items:center}}
    .live-stage-layouts strong{{font-size:12.5px;color:#a1a1aa;margin-right:2px}}
    html body .live-stage-layouts button{{padding:6px 10px!important;font-size:12px!important;border-radius:8px!important}}
    html body .live-stage-layouts button[aria-pressed=true]{{background:#be123c!important;border-color:#e11d48!important;color:#fff!important}}
    .live-stage-participants{{display:flex;gap:6px;flex-wrap:wrap;align-items:center}}
    .stage-chip{{display:inline-flex;align-items:center;gap:6px;padding:4px 9px;border-radius:999px;background:#27272a;border:1px solid #3f3f46;font-size:12px}}
    .stage-chip.is-spot{{border-color:#f43f5e;background:#4c0519}}
    html body .stage-chip button{{padding:2px 6px!important;font-size:11px!important;border-radius:6px!important}}
    .live-status-strip{{display:flex;align-items:center;justify-content:space-between;gap:8px;flex-wrap:wrap;padding:0 2px}}
    .live-state{{color:#a1a1aa;font-size:12.5px}}
    .live-detail-tabs{{display:flex;gap:6px;overflow-x:auto;border-bottom:1px solid #27272a;padding:4px 0 8px;-webkit-overflow-scrolling:touch;scrollbar-width:none}}
    .live-detail-tabs::-webkit-scrollbar{{display:none}}
    html body .live-detail-tabs button{{white-space:nowrap;border-radius:999px!important;padding:7px 13px!important;font-size:13px!important;background:#18181b!important;border-color:#2e2e34!important}}
    html body .live-detail-tabs button[aria-selected=true]{{background:#be123c!important;border-color:#e11d48!important;color:#fff!important}}
    .live-tab-mobile-only{{display:none!important}}
    .live-unread-badge{{display:inline-flex;align-items:center;justify-content:center;min-width:18px;height:18px;padding:0 5px;border-radius:999px;background:#e11d48;color:#fff;font-size:11px;font-weight:700;margin-left:5px}}
    .live-unread-badge[hidden]{{display:none!important}}
    [data-detail-panel][hidden]{{display:none!important}}
    .live-accordion{{border:1px solid #2e2e34;background:#16161a;border-radius:12px;overflow:hidden}}
    .live-accordion summary{{list-style:none;cursor:pointer;padding:13px 15px;display:flex;align-items:center;justify-content:space-between;gap:10px;user-select:none;font-weight:700;font-size:14px;color:#f4f4f5}}
    .live-accordion summary::-webkit-details-marker{{display:none}}
    .live-accordion summary:hover{{background:#1e1e24}}
    .live-accordion-meta{{display:inline-flex;align-items:center;gap:8px;font-size:12px;font-weight:500;color:#a1a1aa}}
    .live-accordion-chevron{{transition:transform .18s ease;display:inline-block;font-size:13px;color:#a1a1aa}}
    .live-accordion[open] summary .live-accordion-chevron{{transform:rotate(180deg)}}
    .live-accordion[open] summary{{border-bottom:1px solid #27272a}}
    .live-accordion-body{{padding:14px 15px;display:grid;gap:10px}}
    .live-accordion-body label{{display:block;margin:0;font-size:12.5px;color:#d4d4d8}}
    .live-accordion-body label input,.live-accordion-body label textarea{{margin-top:5px}}
    .live-field-row{{display:grid;gap:6px}}
    .live-field-actions{{display:flex;gap:8px;flex-wrap:wrap;align-items:center}}
    .live-note{{margin:0;font-size:12px;color:#a1a1aa}}
    .yt-restream-box{{border:1px solid #991b1b;background:#261215;border-radius:10px;padding:14px;margin-bottom:12px;display:grid;gap:10px}}
    .yt-restream-box .yt-btn{{display:inline-flex;align-items:center;gap:8px;background:#dc2626!important;border-color:#ef4444!important;color:#fff!important;padding:9px 15px;border-radius:8px;text-decoration:none;font-weight:700;width:fit-content}}
    .yt-restream-box .yt-btn:hover{{background:#b91c1c!important}}
    .rtmp-presets{{display:flex;gap:8px;flex-wrap:wrap;margin:8px 0}}
    html body .rtmp-presets button{{font-size:12px!important;padding:6px 10px!important;background:#27272a!important;border:1px solid #52525b!important}}
    .restream-log{{display:block;font-size:12px;color:#fca5a5;margin-top:4px;overflow-wrap:anywhere}}
    .live-settings{{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,290px),1fr));gap:14px}}
    .live-card{{border:1px solid #2e2e34;background:#16161a;border-radius:12px;padding:16px}}
    .live-card h2{{margin:0 0 10px;font-size:16px}}
    .live-card label{{display:block;margin:10px 0;font-size:13px;color:#d4d4d8}}
    .live-card label input,.live-card label textarea,.live-card label select{{margin-top:5px}}
    dialog[data-studio-phone]{{position:fixed;inset:0 0 0 auto;margin:0;width:min(34rem,100%);height:100dvh;max-height:100dvh;max-width:100%;box-sizing:border-box;overflow:auto;border-radius:12px 0 0 12px}}
    dialog[data-studio-phone][open]{{animation:sip-slide .2s ease-out}}
    @keyframes sip-slide{{from{{transform:translateX(100%)}}to{{transform:translateX(0)}}}}
    @media(prefers-reduced-motion:reduce){{dialog[data-studio-phone][open]{{animation:none}}}}
    .live-toolbar{{display:flex;gap:8px;flex-wrap:wrap;align-items:center}}
    .live-card a{{color:#93c5fd}}
    .live-studio .live-chat{{background:#16161a!important;color:#f5f5f5!important;border:1px solid #2e2e34;border-radius:12px;padding:14px;min-width:0;min-height:72vh;max-height:82vh;width:100%;display:flex;flex-direction:column;position:sticky;top:76px}}
    .live-chat-head{{display:flex;align-items:center;justify-content:space-between;gap:8px;margin-bottom:8px;padding-bottom:8px;border-bottom:1px solid #27272a}}
    .live-chat-head h2{{margin:0;font-size:15px}}
    .live-chat-list{{flex:1;overflow:auto;max-height:66vh;padding-right:4px}}
    .live-chat-list p{{white-space:pre-wrap;overflow-wrap:anywhere;margin:8px 0}}
    .live-chat form{{display:flex;gap:6px;margin-top:6px}}
    .live-chat input{{min-width:0;flex:1}}
    @media(max-width:1180px){{
      .live-studio{{grid-template-columns:140px minmax(0,1fr)}}
      .live-studio .live-chat{{grid-column:2;min-height:380px!important;max-height:520px;position:static}}
    }}
    .live-mobile-only-btn{{display:none!important}}
    .live-mobile-drawer-backdrop{{display:none}}
    .live-chat-close-btn{{display:none!important}}
    .live-chat-quick-invite{{display:flex;gap:6px;align-items:center;flex-wrap:wrap;margin-bottom:8px;padding:8px 10px;background:#1f1520;border:1px solid #4c1d31;border-radius:10px;font-size:12px}}
    .live-chat-quick-invite span{{flex:1;color:#e4e4e7;min-width:120px}}
    .live-mobile-collapse{{border:1px solid #2e2e34;background:#16161a;border-radius:12px;overflow:hidden}}
    .live-mobile-collapse>summary{{list-style:none;cursor:pointer;padding:10px 13px;display:flex;align-items:center;justify-content:space-between;gap:8px;font-size:13px;font-weight:700;color:#e4e4e7;user-select:none}}
    .live-mobile-collapse>summary::-webkit-details-marker{{display:none}}
    .live-mobile-collapse>summary::after{{content:"▾";font-size:12px;color:#a1a1aa;transition:transform .16s}}
    .live-mobile-collapse[open]>summary::after{{transform:rotate(180deg)}}
    .live-mobile-collapse-body{{padding:0 12px 12px;display:grid;gap:10px}}
    .live-webcam-bar .live-toolbar{{display:flex;gap:5px;flex-wrap:wrap;align-items:center}}
    .live-webcam-bar .live-toolbar button{{display:inline-flex;align-items:center;justify-content:center;gap:4px;padding:6px 10px!important;font-size:12px!important}}
    .live-music-dock{{display:flex;align-items:center;gap:8px;flex-wrap:wrap;padding:7px 11px;border-radius:10px;background:#141a29;border:1px solid #293652;font-size:12.5px}}
    .live-music-dock[hidden]{{display:none!important}}
    .live-music-dock-title{{flex:1;min-width:130px;font-weight:700;color:#e2e8f0;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}}
    html body .live-music-dock button{{padding:4px 9px!important;font-size:12px!important;border-radius:8px!important}}
    html body .live-music-dock input[type=range]{{width:86px!important;height:18px!important}}
    .live-mobile-more-wrap{{position:relative;display:none}}
    .live-mobile-more-menu{{position:absolute;right:0;top:calc(100% + 6px);z-index:60;min-width:210px;background:#18181b;border:1px solid #3f3f46;border-radius:12px;padding:6px;box-shadow:0 14px 36px rgba(0,0,0,.65);display:grid;gap:4px}}
    .live-mobile-more-menu[hidden]{{display:none!important}}
    html body .live-mobile-more-menu button,html body .live-mobile-more-menu a{{width:100%;justify-content:flex-start!important;text-align:left!important;padding:8px 10px!important;font-size:12.5px!important;min-height:0!important;flex-direction:row!important;gap:8px!important}}
    .live-layout-drop-wrap{{position:relative;display:inline-flex;align-items:center;gap:6px;flex-wrap:wrap}}
    .live-layout-popover{{position:absolute;left:0;top:calc(100% + 6px);z-index:70;min-width:255px;max-width:min(92vw,320px);background:#121622;border:1px solid #334155;border-radius:14px;padding:8px;box-shadow:0 18px 42px rgba(0,0,0,.78);display:grid;gap:4px}}
    .live-layout-popover[hidden]{{display:none!important}}
    html body .live-layout-popover button{{width:100%;justify-content:flex-start!important;text-align:left!important;padding:8px 10px!important;font-size:12.5px!important;border-radius:9px!important;background:#1a2133!important;border:1px solid #2b364d!important;color:#f1f5f9!important}}
    html body .live-layout-popover button[aria-pressed=true]{{background:#be123c!important;border-color:#f43f5e!important;color:#fff!important}}
    .live-ajax-dialog{{width:min(540px,94vw);max-height:88dvh;overflow:auto;padding:18px;border-radius:16px;border:1px solid #334155;background:#111624;color:#f8fafc;box-shadow:0 24px 60px rgba(0,0,0,.8)}}
    .live-ajax-dialog::backdrop{{background:rgba(2,6,23,.72);backdrop-filter:blur(4px)}}
    .live-ajax-dialog .dialog-head{{display:flex;align-items:center;justify-content:space-between;gap:10px;padding-bottom:10px;margin-bottom:12px;border-bottom:1px solid #243045}}
    .live-ajax-dialog .dialog-head h2{{margin:0;font-size:16px}}
    .live-chat-caller-card{{margin:6px 0;padding:9px 11px;border-radius:12px;background:linear-gradient(135deg,#1e1b4b,#31102f);border:1px solid #be123c;display:grid;gap:6px;font-size:12.5px}}
    .live-chat-caller-card.is-live{{background:linear-gradient(135deg,#052e16,#14532d);border-color:#22c55e}}
    .live-chat-caller-actions{{display:flex;gap:6px;flex-wrap:wrap}}
    html body .live-chat-caller-actions button{{padding:5px 10px!important;font-size:11.5px!important;border-radius:999px!important}}
    @media(min-width:769px){{
      .live-studio{{padding:12px;gap:12px;grid-template-columns:144px minmax(0,1fr) clamp(320px,26vw,430px)}}
      .live-workspace{{gap:9px}}
      .live-preview{{min-height:220px}}
      .live-preview video,.live-preview canvas{{max-height:46vh}}
      .live-stage-layouts button{{padding:4px 8px!important;font-size:11.5px!important}}
    }}
    .live-btn-ico{{font-size:15px;line-height:1}}
    .live-btn-lbl{{line-height:1.15}}
    @media(max-width:768px){{
      body:not(.sal-app-menu-open) .layout:has(.live-studio) > aside{{display:none}}
      main:has(.live-studio){{padding:6px 6px 14px!important}}
      main:has(.live-studio) > h1{{display:none}}
      .live-studio{{grid-template-columns:1fr;padding:8px;border-radius:12px;gap:8px}}
      .live-nav{{position:static;display:grid;grid-template-columns:1fr 1fr;gap:6px}}
      .live-nav-title{{display:none}}
      html body .live-nav button{{text-align:center;padding:8px 6px!important;font-size:12.5px!important}}
      .live-topbar{{padding:0;gap:6px}}
      .live-channel-name{{font-size:14px}}
      .live-preview{{min-height:190px;border-radius:12px}}
      .live-preview video,.live-preview canvas{{max-height:40vh}}
      .live-preview-tools{{top:8px;right:8px;gap:5px}}
      html body .live-preview-tools button{{padding:5px 9px!important;font-size:11.5px!important}}
      .live-mobile-only-btn{{display:none!important}}
      .live-stream-overlay{{left:8px;bottom:8px;width:min(84%,320px);max-height:66%}}
      .live-overlay-msg{{font-size:12px;padding:4px 8px}}
      .live-webcam-bar{{padding:8px;gap:6px}}
      .live-webcam-head{{gap:6px}}
      .live-webcam-head strong{{font-size:12.5px}}
      .live-webcam-bar .live-toolbar{{display:grid;grid-template-columns:repeat(6,minmax(0,1fr));gap:5px;width:100%}}
      html body .live-webcam-bar .live-toolbar > button{{width:100%;flex-direction:column;gap:2px;padding:7px 2px!important;font-size:10px!important;border-radius:10px!important;min-height:44px}}
      .live-desktop-sec{{display:none!important}}
      .live-mobile-more-wrap{{display:block!important}}
      html body .live-mobile-more-wrap > button{{width:100%;flex-direction:column;gap:2px;padding:7px 2px!important;font-size:10px!important;border-radius:10px!important;min-height:44px}}
      .live-btn-ico{{font-size:17px}}
      .live-webcam-hint{{display:none}}
      .live-stage-bar{{padding:8px}}
      .live-studio .live-chat{{grid-column:1;min-height:260px!important;max-height:44vh;position:static;display:flex!important}}
      .live-studio .live-chat-close-btn{{display:none!important}}
      .live-accordion summary{{padding:10px 12px;font-size:13px}}
      .live-accordion-body{{padding:11px}}
    }}
    </style><section class="live-studio" data-live-studio data-channel-id="{channel['id']}" data-channel-handle="{escape(channel['name'], quote=True)}" data-channel-title="{escape(channel['title'], quote=True)}" data-chat-overlay-enabled="{'1' if chat_overlay_on else '0'}" data-mobile-tab="stream">
      <div class="live-mobile-drawer-backdrop" data-mobile-chat-backdrop></div>
      <nav class="live-nav" aria-label="Übertragungsmethode"><span class="live-nav-title">Live-Studio</span><button type="button" data-mode="encoder" aria-pressed="true">◉ Streamingsoftware</button><button type="button" data-mode="webcam" aria-pressed="false">▣ Webcam</button>{phone_nav}<a data-open-cohost class="button" href="{PREFIX}/studio/live/co-stream">Co-Streaming</a>
        <a target="_blank" rel="noopener" class="button" href="{PREFIX}/studio/live/crew/{channel['id']}">Regie &amp; Team</a></nav>
      <div class="live-workspace">
        <div class="live-topbar">
          <div class="live-topbar-meta"><span class="live-channel-name">{escape(channel['title'])}</span><span data-visibility-pill class="live-status-pill {status_cls}">● {status}</span><span class="live-status-pill {quota_cls}" data-live-quota-pill>{escape(quota_text)}</span><details class="live-viewers-box" data-live-viewers><summary>👁 <strong data-viewer-count>0</strong> Zuschauer ▾</summary><div class="live-viewers-list" data-viewer-list><span class="live-note">Noch keine Zuschauer</span></div></details><span class="live-status-pill" style="background:#1e293b;color:#e2e8f0" title="Aufrufe in diesem Livestream">▶ <strong data-live-views-count>{studio_live_views}</strong> Aufrufe</span><span class="live-status-pill" style="background:#881337;color:#ffe4e6" title="Herzen in diesem Livestream">❤️ <strong data-live-likes-count>{studio_live_likes}</strong></span><button type="button" data-reset-live-metrics title="Aufrufe &amp; Herzen für neues Live zurücksetzen" style="padding:4px 9px;font-size:11.5px;border-radius:999px;background:#1e293b;color:#cbd5e1;border:1px solid #334155">↻ Zähler</button></div>
          <div class="live-topbar-actions"><a class="live-open-link" target="_blank" rel="noopener" href="{PREFIX}/@{quote(channel['name'])}/live">Live-Seite öffnen ↗</a></div>
        </div>
        {phone_panel}
        <dialog data-cohost-panel aria-labelledby="cohost-title">
          <div class="dialog-head"><h2 id="cohost-title">Co-Host-Verwaltung</h2><button type="button" data-co-close aria-label="Schließen">✕</button></div>
          <div class="dialog-content"><div data-co-content></div><p data-co-status role="status"></p><button type="button" data-co-refresh>Aktualisieren</button></div>
        </dialog>

        <div class="live-preview" data-live-preview-wrap>
          <div class="live-preview-tools">
            <button type="button" data-studio-overlay-toggle aria-pressed="{'true' if chat_overlay_on else 'false'}" title="Chat im Livestream für alle Zuschauer, Gäste und Restream ein-/ausblenden">{'💬 Chat im Stream: An' if chat_overlay_on else '💬 Chat im Stream: Aus'}</button>
            <button type="button" class="live-mobile-only-btn" data-mobile-chat-drawer-toggle title="Live-Chat als Seitenleiste öffnen">💬 Chat<span class="live-unread-badge" data-chat-unread-drawer hidden>0</span></button>
            <button type="button" data-preview-fullscreen title="Vollbild mit Chat-Overlay">⛶</button>
          </div>
          <div class="live-placeholder" data-live-placeholder><h2>Encoder verbinden oder Webcam + Gäste starten</h2><p>Verbinde OBS über WHIP oder wähle <b>Webcam</b>, um direkt im Browser oder am Handy live zu gehen.</p></div>
          <video data-live-preview autoplay muted playsinline hidden></video>
          <canvas data-live-canvas width="1280" height="720" hidden></canvas>
          <div class="live-stream-overlay" data-studio-chat-overlay {'hidden' if not chat_overlay_on else ''} aria-live="polite"><div class="live-overlay-list" data-studio-chat-overlay-list></div></div>
        </div>
        <section class="live-webcam-bar live-pane" data-pane="webcam" hidden>
          {('<form method="post" action="'+PREFIX+'/studio/live/leave-takeover"><button>Übernahme beenden</button></form>') if request.session.get('live_takeover') else ''}
          <dialog data-clips-panel style="margin-right:0;width:min(420px,95vw);max-height:90vh;overflow:auto">
            <form method="dialog"><button>Schließen</button></form><h2>Videos im Programm</h2>
            <label>SAL Videos durchsuchen<input data-clip-search type="search" autocomplete="off"></label>
            <div data-clip-results></div><label>Playlist<select data-clip-list></select></label>
            <video data-clip-player controls playsinline preload="metadata" style="width:100%"></video>
            <div><button type="button" data-clip-air>Im Stream einblenden</button>
            <button type="button" data-clip-clear>Zur Kamera</button></div>
            <label>Gastfreigabe<select data-clip-guest></select></label><button type="button" data-clip-share>Video an Gast senden</button>
            <p data-clip-status role="status"></p></dialog>
          <div class="live-webcam-head">
            <strong>🎛 Regie &amp; Steuerung</strong>
            <div class="live-toolbar">
              <button type="button" data-camera-preview title="Kamera-Vorschau"><span class="live-btn-ico">📷</span><span class="live-btn-lbl">Vorschau</span></button>
              <button type="button" class="is-primary" data-camera-start disabled title="Live starten"><span class="live-btn-ico">🔴</span><span class="live-btn-lbl">Live</span></button>
              <button type="button" class="is-danger" data-camera-stop disabled title="Stream beenden"><span class="live-btn-ico">⏹</span><span class="live-btn-lbl">Stop</span></button>
              <button type="button" data-host-mic-mute disabled title="Mikrofon an/aus"><span class="live-btn-ico">🎤</span><span class="live-btn-lbl">Mikro</span></button>
              <button type="button" data-host-video-hide disabled title="Bild pausieren (Gleich zurück)"><span class="live-btn-ico">🎥</span><span class="live-btn-lbl">Bild</span></button>
              <button type="button" data-cam-settings-open title="Kamera, Mikrofon, Lautstärke &amp; Hintergrund"><span class="live-btn-ico">🎛</span><span class="live-btn-lbl">Kamera &amp; Ton</span></button>
              <button type="button" class="live-desktop-sec" data-camera-flip title="Kamera wechseln / spiegeln"><span class="live-btn-ico">🔄</span><span class="live-btn-lbl">Wechseln</span></button>
              <button type="button" class="live-desktop-sec" data-camera-screen title="Bildschirm oder Fenster teilen"><span class="live-btn-ico">🖥</span><span class="live-btn-lbl">Screen</span></button>
              <span class="live-desktop-sec" style="display:inline-flex;gap:5px;align-items:center">{countdown_button}{ticker_button}</span>
              <button type="button" class="live-desktop-sec" data-open-clips aria-haspopup="dialog" title="Video aus Mediathek einblenden">🎞 Video</button>
              <button type="button" class="live-desktop-sec" data-studio-music-open title="Hintergrundmusik verwalten">♫ Musik</button>
              <button type="button" class="live-desktop-sec" data-webm-record title="Privat unter Livestreams speichern">⏺ Aufn.</button>
              <span class="live-desktop-sec" data-webm-status role="status"></span>
              <div class="live-mobile-more-wrap">
                <button type="button" data-mobile-more-toggle aria-expanded="false" title="Weitere Werkzeuge"><span class="live-btn-ico">⋮</span><span class="live-btn-lbl">Mehr</span></button>
                <div class="live-mobile-more-menu" data-mobile-more-menu hidden>
                  <button type="button" data-cam-settings-open>🎛 Kamera &amp; Ton</button>
                  <button type="button" data-camera-flip>🔄 Kamera drehen</button>
                  <button type="button" data-camera-screen>🖥 Bildschirm teilen</button>
                  {countdown_button}
                  {ticker_button}
                  <button type="button" data-open-clips aria-haspopup="dialog">🎞 Video einblenden</button>
                  <button type="button" data-studio-music-open>♫ Hintergrundmusik</button>
                  <button type="button" data-webm-record>⏺ Aufnahme (WebM)</button>
                </div>
              </div>
            </div>
          </div>
          <div class="live-music-dock" data-music-dock hidden aria-label="Hintergrundmusik Steuerung">
            <span>♫</span>
            <span class="live-music-dock-title" data-music-dock-title>Hintergrundmusik</span>
            <button type="button" data-music-dock-prev title="Vorheriger Titel">⏮</button>
            <button type="button" data-music-dock-play title="Play / Pause">▶</button>
            <button type="button" data-music-dock-next title="Nächster Titel">⏭</button>
            <input type="range" min="0" max="100" value="25" data-music-dock-vol title="Musiklautstärke" aria-label="Musiklautstärke">
            <button type="button" data-studio-music-open title="Playlist &amp; Suche öffnen">Playlist</button>
          </div>
          <dialog class="live-ajax-dialog" data-cam-settings-dialog aria-labelledby="cam-settings-title">
            <div class="dialog-head">
              <h2 id="cam-settings-title">🎛 Kamera, Mikrofon &amp; Effekte</h2>
              <button type="button" data-cam-settings-close aria-label="Schließen">✕</button>
            </div>
            <div class="live-mobile-collapse-body" style="padding:0">
              <div class="live-device-row">
                <label>📷 Kamera
                  <select data-host-camera-select aria-label="Kamera auswählen"><option value="">Automatisch (Standardkamera)</option></select>
                </label>
                <label>🎤 Mikrofon
                  <select data-host-mic-select aria-label="Mikrofon auswählen"><option value="">Automatisch (Standardmikrofon)</option></select>
                </label>
              </div>
              <div class="live-audio-mixer" data-studio-audio-mixer aria-label="Audio-Pegel">
                <div class="live-mixer-ctrl">
                  <div class="live-mixer-head"><span>🎤 Mikrofon-Lautstärke</span><strong data-host-mic-gain-label>50 %</strong></div>
                  <div class="live-mixer-row">
                    <input type="range" min="0" max="200" value="50" step="5" data-host-mic-gain aria-label="Mikrofon-Lautstärke">
                  </div>
                  <div class="live-vu-track"><div class="live-vu-fill" data-host-mic-vu></div></div>
                </div>
                <div class="live-mixer-ctrl">
                  <div class="live-mixer-head"><span>🔊 Lautsprecher-Lautstärke</span><strong data-host-monitor-vol-label>100 %</strong></div>
                  <div class="live-mixer-row">
                    <button type="button" class="live-mixer-mute" data-host-speaker-mute aria-pressed="false" title="Lautsprecher stummschalten">🔊</button>
                    <input type="range" min="0" max="100" value="100" step="5" data-host-monitor-vol aria-label="Lautsprecher-Lautstärke">
                  </div>
                </div>
              </div>
              <div class="live-cam-fx" data-host-cam-fx style="margin-top:4px;padding:10px 12px;border-radius:10px;background:#0e1526;border:1px solid #263248;display:grid;gap:8px">
                <div style="display:flex;align-items:center;justify-content:space-between;gap:8px;flex-wrap:wrap">
                  <strong style="font-size:12.5px;color:#e2e8f0">🎭 Kamera-Effekte (Client-seitig · 0 % Server-Last)</strong>
                  <label style="display:inline-flex;align-items:center;gap:6px;margin:0;font-size:12.5px;color:#f8fafc;cursor:pointer">
                    <input type="checkbox" data-host-cam-mirror style="width:auto;margin:0"> 🪞 Kamera spiegeln
                  </label>
                </div>
                <div class="live-device-row" style="margin:0">
                  <label style="margin:0">🖼️ Hintergrund
                    <select data-host-bg-mode aria-label="Kamera-Hintergrundmodus">
                      <option value="none">Original (Aus)</option>
                      <option value="chroma">🟩 Greenscreen entfernen (Chroma-Key · sehr sparsam)</option>
                      <option value="ai">🤖 KI-Hintergrund entfernen (ohne Greenscreen)</option>
                      <option value="blur">🌫️ Hintergrund weichzeichnen (Blur)</option>
                    </select>
                  </label>
                  <label style="margin:0" data-host-bg-preset-wrap hidden>🎨 Ersatz-Hintergrund
                    <select data-host-bg-preset aria-label="Hintergrund-Vorlage">
                      <option value="sal_dark">SAL Studio Dunkel</option>
                      <option value="neon">Neon-Verlauf</option>
                      <option value="warm">Warmes Studio</option>
                      <option value="black">Tiefschwarz</option>
                      <option value="custom">🖼 Eigenes Bild wählen …</option>
                    </select>
                  </label>
                </div>
                <div data-host-bg-custom-wrap hidden style="display:flex;align-items:center;gap:8px;flex-wrap:wrap">
                  <input type="file" accept="image/*" data-host-bg-file style="width:auto;font-size:12px">
                  <span class="live-note" style="margin:0">Bleibt 100 % lokal in deinem Browser.</span>
                </div>
                <div data-host-chroma-wrap hidden style="display:grid;gap:4px">
                  <div class="live-mixer-head"><span>🟩 Greenscreen-Stärke / Toleranz</span><strong data-host-chroma-tol-label>48</strong></div>
                  <input type="range" min="15" max="95" value="48" step="1" data-host-chroma-tol aria-label="Greenscreen Toleranz">
                </div>
                <p class="live-note" data-host-fx-status style="margin:0">Spiegeln &amp; Hintergrund-Effekte laufen direkt auf deinem Gerät – der Server wird dadurch nicht belastet.</p>
              </div>
            </div>
          </dialog>
        </section>
        <div class="live-stage-bar" data-stage-controls>
          <div class="live-stage-layouts" style="justify-content:space-between">
            <div class="live-layout-drop-wrap">
              <button type="button" data-layout-menu-toggle aria-expanded="false" title="Bühnen-Layout wählen">📐 Layout: <strong data-layout-active-label>⊞ Grid</strong> ▾</button>
              <div class="live-layout-popover" data-layout-menu hidden role="menu" aria-label="Layout auswählen">
                <button type="button" data-layout-btn="grid" aria-pressed="true">⊞ Grid (Alle gleich groß)</button>
                <button type="button" data-layout-btn="host_focus" aria-pressed="false">⭐ Host groß</button>
                <button type="button" data-layout-btn="duo_bottom" aria-pressed="false">👥 2 Groß · Gäste unten</button>
                <button type="button" data-layout-btn="duo_right" aria-pressed="false">👥 2 Groß · Gäste rechts</button>
                <button type="button" data-layout-btn="spotlight" aria-pressed="false">🎯 Teilnehmer groß</button>
                <button type="button" data-layout-btn="stage_solo" aria-pressed="false">🎭 Talk · Hauptfenster (Vorlage)</button>
                <button type="button" data-layout-btn="stage_duo" aria-pressed="false">🎭 Talk · Doppelstudio (2 Groß + Unten)</button>
                <button type="button" data-layout-btn="stage_light" aria-pressed="false">🎭 Talk · Interview (2 Groß)</button>
              </div>
              <button type="button" data-scene-editor-open hidden title="Hintergrundbild, Logo &amp; Fenster-Zuweisung bearbeiten">🎨 Bühnenbild &amp; Fenster</button>
            </div>
            <span class="stage-chip" data-stage-count>👥 0 / 20 Gäste</span>
          </div>
          <div class="live-stage-participants" data-stage-participants><span class="stage-chip">🎙 Host ({escape(channel['title'])})</span><span style="color:#a1a1aa;font-size:12px">Lade Zuschauer im Chat mit <b>„Ins Live einladen“</b> ein.</span></div>
        </div>
        <dialog class="live-ajax-dialog" data-scene-editor-dialog aria-labelledby="scene-editor-title">
          <div class="dialog-head">
            <h2 id="scene-editor-title">🎨 Bühnenbild &amp; Fenster bearbeiten</h2>
            <button type="button" data-scene-editor-close aria-label="Schließen">✕</button>
          </div>
          <div data-scene-editor-body style="display:grid;gap:10px"></div>
        </dialog>
        <div class="live-status-strip"><span class="live-state" data-live-status role="status">Streamingsoftware-Modus ausgewählt.</span></div>
        <nav class="live-detail-tabs" data-detail-tabs aria-label="Live-Studio-Bereiche"><button type="button" class="live-tab-mobile-only" data-detail-tab="chat" aria-selected="false">💬 Chat<span class="live-unread-badge" data-chat-unread hidden>0</span></button><button type="button" data-detail-tab="stream" aria-selected="true">⚡ Stream &amp; Teilen</button><button type="button" data-detail-tab="settings" aria-selected="false">⚙ Einstellungen</button><button type="button" data-detail-tab="restream" aria-selected="false">📡 Restream</button><button type="button" data-detail-tab="chat_sources" aria-selected="false">🌐 Externe Chats</button><button type="button" data-detail-tab="guests" aria-selected="false">🎙 Gäste</button></nav>
        <details class="live-accordion live-pane" data-pane="encoder" data-encoder-accordion>
          <summary><span>🔑 Streaming-Links &amp; Keys (OBS / WHIP / RTMP)</span><span class="live-accordion-meta"><span>WHIP · RTMP · Schlüssel</span><span class="live-accordion-chevron">▾</span></span></summary>
          <div class="live-accordion-body">
            <label>WHIP-Server<input readonly data-whip-url></label>
            <label>RTMP-Server (Alternative)<input readonly value="{escape(rtmp_url, quote=True)}" placeholder="Nicht konfiguriert"></label>
            <p class="live-note">RTMP ist unverschlüsselt und benötigt einen freigegebenen RTMP-Port.</p>
            <label>WHIP-Bearer-Token<input type="password" data-encoder-key readonly placeholder="Neuen Schlüssel erstellen, um ihn hier anzuzeigen"></label>
            <label>RTMP-Streamschlüssel<input type="password" data-rtmp-key readonly placeholder="Wird nach dem Erstellen angezeigt"></label>
            <div class="live-field-actions"><button type="button" data-key-toggle>👁 Anzeigen</button><button type="button" data-key-copy>Kopieren (WHIP)</button><button type="button" data-rtmp-copy>Kopieren (RTMP)</button><button type="button" class="is-primary" data-key-generate>Schlüssel erstellen / erneuern</button></div>
            <p class="live-note" data-key-status role="status">Bestehende Schlüssel können nicht erneut angezeigt werden.</p>
          </div>
        </details>
        <details class="live-accordion" data-share-accordion>
          <summary><span>🔗 Stream teilen &amp; einbetten</span><span class="live-accordion-meta"><span>Zuschauerlink &amp; iFrames</span><span class="live-accordion-chevron">▾</span></span></summary>
          <div class="live-accordion-body">
            <div class="live-field-row"><label>Zuschauerseite<input readonly data-live-share-url></label><div class="live-field-actions"><button type="button" data-copy-live="url">Link kopieren</button></div></div>
            <div class="live-field-row"><label>Einbettung ohne Chat<textarea readonly rows="2" data-live-share-nochat></textarea></label><div class="live-field-actions"><button type="button" data-copy-live="nochat">Code kopieren</button></div></div>
            <div class="live-field-row"><label>Einbettung mit Chat<textarea readonly rows="2" data-live-share-chat></textarea></label><div class="live-field-actions"><button type="button" data-copy-live="chat">Code kopieren</button></div></div>
            <p class="live-note" data-live-share-status role="status">Links sind nur bei öffentlicher Freigabe erreichbar.</p>
          </div>
        </details>
        <section class="live-settings"><div class="live-card"><h2>Stream-Einstellungen</h2><form method="post" action="{PREFIX}/studio/live"><label>Streamtitel<input name="title" maxlength="150" required value="{escape(title, quote=True)}"></label><label>Beschreibung<textarea name="description" maxlength="5000" rows="4">{escape(description)}</textarea></label><button class="is-primary">Entwurf speichern</button></form><hr><h3>Domains für die Live-Seite</h3><form method="post" action="{PREFIX}/studio/live/player-domains"><label>Domain pro Zeile<textarea name="domains" rows="3" maxlength="3000" placeholder="empathic-room.de">{escape(player_domains)}</textarea></label><p class="live-note">DNS und HTTPS-Proxy müssen auf den Stack zeigen. Proxy-Ziel für diesen Kanal: <code>/SALVideos/live-domain/{channel['id']}</code></p><button>Domains speichern</button></form></div>
        <div class="live-card"><h2>Sichtbarkeit</h2><p class="live-note" style="margin-bottom:10px">Online wird der Stream angezeigt, sobald die Freigabe und ein Signal vorliegen.</p><form method="post" action="{PREFIX}/studio/live/visibility" class="live-toolbar"><button class="is-primary" name="visible" value="1">Öffentlich freigeben</button><button name="visible" value="0">Öffentlichkeit deaktivieren</button></form><p class="live-note" style="margin:10px 0 12px">Zum Beenden auch OBS oder Webcam stoppen. Bereits verbundene Zuschauer werden nicht automatisch getrennt.</p><details class="live-accordion"><summary><span>💬 Chat-Link &amp; Einbettungscode</span><span class="live-accordion-chevron">▾</span></summary><div class="live-accordion-body"><label>Chat-Link<input readonly data-chat-link></label><label>Einbettungscode<textarea readonly data-chat-embed rows="3"></textarea></label><p class="live-note">Die Einbettung zeigt den öffentlichen Chat lesend an.</p></div></details></div></section>
        <section class="live-card" data-restream><h2>Restream (YouTube, Facebook &amp; RTMP)</h2><p class="live-note" style="margin-bottom:12px">Streame gleichzeitig zu YouTube, Facebook Live oder weiteren RTMP(S)-Plattformen (automatische H.264 + AAC Konvertierung für stabile Übertragung).</p><div class="yt-restream-box" data-yt-restream><strong>YouTube-Kanal verknüpfen</strong><p style="margin:0;color:#d4d4d8">Status wird geladen …</p></div><div data-restream-list></div><p role="status" data-restream-status></p><h3 style="margin:16px 0 6px;font-size:15px">Manuelles RTMP-/RTMPS-Ziel hinzufügen</h3><div class="rtmp-presets"><button type="button" data-rtmp-preset="youtube">YouTube RTMPS</button><button type="button" data-rtmp-preset="facebook">Facebook Live RTMPS</button><button type="button" data-rtmp-preset="twitch">Twitch RTMPS</button></div><form data-restream-form><label>Name<input name="name" maxlength="100" required placeholder="z. B. Facebook Live"></label><label>RTMP-/RTMPS-Zieladresse einschließlich Streamschlüssel<input name="address" type="password" maxlength="2048" autocomplete="off" required></label><button class="is-primary">Ziel hinzufügen</button></form></section>
        <section class="live-card" data-chat-sources><h2>🌐 Externe Chats (YouTube &amp; Facebook)</h2><p class="live-note">Wird geladen …</p></section>
        <section class="live-card" data-guests><h2>Gäste und Regie</h2><p>Lade Zuschauer direkt im Live-Chat mit 1 Klick ein oder erstelle einen Einladungslink.</p><a class="button" href="{escape(suite_url, quote=True)}/agency/talk-room" target="_blank" rel="noopener noreferrer">Talk Room öffnen ↗</a></section>
      </div>
      <div class="live-chat" data-live-chat data-channel-id="{channel['id']}"><div class="live-chat-head"><h2>💬 Live-Chat</h2><button type="button" class="live-chat-close-btn" data-mobile-chat-close aria-label="Chat schließen">✕</button></div><div data-chat-caller-alerts></div><div class="live-chat-list" data-live-chat-list></div><p data-live-chat-status role="status" class="live-note"></p><form data-live-chat-form><input name="body" maxlength="500" placeholder="Nachricht schreiben"><label>📎<input type="file" name="media" accept="image/jpeg,image/png,image/webp,video/mp4,video/webm"></label><button class="is-primary">Senden</button></form><div data-live-emoji></div></div>
    </section><script src="{PREFIX}/live-chat-tabs.js" defer></script><script src="{PREFIX}/studio-pbx.js" defer></script><script src="{PREFIX}/live-studio.js?v=pbx-2" defer></script><script src="{PREFIX}/live-crew.js?v=20261208-phone-popup" defer></script>'''
    response = page('Live-Studio', body, user['username'])
    response.headers['Cache-Control'] = 'no-store'
    return response


@app.get('/live-chat-tabs.js')
def live_chat_tabs_script():
    return FileResponse(Path(__file__).parent / 'modules/live-chat-tabs.js', media_type='application/javascript')

@app.get('/studio/layout-image/{name}')
def studio_layout_image(name: str):
    if name not in ("solo","duo","light"):raise HTTPException(404)
    return FileResponse(Path(__file__).parent / "modules" / f"stage-{name}.png",media_type="image/png")

@app.get('/studio/live/music/{channel_id}')
def studio_music_list(request: Request,channel_id:int):
    require_live_channel(request,channel_id)
    with database() as db:
        return {"tracks":[dict(row) for row in db.execute("SELECT track_key,title FROM studio_music_tracks WHERE channel_id=? ORDER BY created,track_key",(channel_id,)).fetchall()]}

@app.post('/studio/live/music/{channel_id}')
def studio_music_upload(request: Request,channel_id:int,file:UploadFile=File(...)):
    require_live_channel(request,channel_id)
    title=Path(file.filename or "").name
    ext=Path(title).suffix.lower()
    if ext not in (".mp3",".wav",".ogg",".m4a"):raise HTTPException(422,"MP3, WAV, OGG oder M4A auswählen.")
    key=secrets.token_hex(16)
    folder=DATA/"studio-music"/str(channel_id)
    folder.mkdir(parents=True,exist_ok=True)
    target=folder/(key+ext)
    try:
        with target.open("xb") as out:
            while chunk:=file.file.read(1024*1024):
                if out.tell()+len(chunk)>64*1024*1024:raise HTTPException(413,"Maximal 64 MB pro Titel.")
                out.write(chunk)
            if not out.tell():raise HTTPException(422,"Datei ist leer.")
        with database() as db:
            db.execute("INSERT INTO studio_music_tracks(track_key,channel_id,title,extension,created) VALUES(?,?,?,?,?)",(key,channel_id,title[:200],ext,time.time_ns()//1000))
    except BaseException:
        target.unlink(missing_ok=True)
        raise
    return {"track_key":key,"title":title[:200]}

@app.delete('/studio/live/music/{channel_id}')
def clear_studio_music(request: Request, channel_id: int):
    require_live_channel(request, channel_id)
    with database() as db:
        removed = db.execute('DELETE FROM studio_music_tracks WHERE channel_id=? RETURNING track_key,extension', (channel_id,)).fetchall()
    for row in removed:
        if row['extension'] in ('.mp3', '.wav', '.ogg', '.m4a'):
            (DATA / 'studio-music' / str(channel_id) / (row['track_key'] + row['extension'])).unlink(missing_ok=True)
    return {'ok': True}


@app.post('/studio/live/music/{channel_id}/catalog')
def add_catalog_music(request: Request, channel_id: int, track_id: int = Form(..., gt=0), title: str = Form(..., max_length=200)):
    require_live_channel(request, channel_id)
    key = secrets.token_hex(16)
    with database() as db:
        db.execute('INSERT INTO studio_music_tracks(track_key,channel_id,title,extension,created) VALUES(?,?,?,?,?)',
                   (key, channel_id, title, 'catalog:' + str(track_id), time.time_ns() // 1000))
    return {'track_key': key}


@app.get('/studio/live/music/{channel_id}/{key}')
def studio_music_file(request:Request,channel_id:int,key:str):
    require_live_channel(request,channel_id)
    with database() as db:
        track=db.execute("SELECT extension FROM studio_music_tracks WHERE channel_id=? AND track_key=?",(channel_id,key)).fetchone()
    if not track:raise HTTPException(404)
    if track['extension'].startswith('catalog:'):
        return RedirectResponse('/SALMUSIC/stream/public/' + str(int(track['extension'][8:])))
    return FileResponse(DATA/"studio-music"/str(channel_id)/(key+track["extension"]),headers={"Cache-Control":"private","X-Content-Type-Options":"nosniff"})

@app.get('/live-contact-portrait.png')
def contact_portrait():
    return FileResponse(Path(__file__).parent / 'modules/live-contact-portrait.png', media_type='image/png')

@app.get('/live-contact-overlay.png')
def live_contact_overlay_image():
    return FileResponse(Path(__file__).parent / 'modules/live-contact-overlay.png', media_type='image/png')


@app.get('/studio-pbx.js')
def studio_pbx_script():
    return FileResponse(Path(__file__).parent / 'modules' / 'studio-pbx.js', media_type='application/javascript')

@app.get('/studio-sip.js')
def studio_sip_library():
    return FileResponse(Path(__file__).with_name('studio-sip.js'), media_type='application/javascript')

@app.get('/live-studio.js')
def live_studio_script():
    return FileResponse(Path(__file__).with_name('live-studio.js'), media_type='application/javascript', headers={'Cache-Control': 'no-cache'})


@app.get('/live-crew.js')
def live_crew_script():
    return FileResponse(Path(__file__).with_name('live-crew.js'), media_type='application/javascript', headers={'Cache-Control': 'no-cache'})


@app.get('/direct-messages.js')
def direct_messages_script():
    return FileResponse(Path(__file__).with_name('direct-messages.js'), media_type='application/javascript',
                        headers={'Cache-Control': 'no-cache'})


@app.get('/offline-cache.js')
def offline_cache_script():
    return FileResponse(Path(__file__).with_name('offline-cache.js'), media_type='application/javascript', headers={'Cache-Control': 'no-cache'})


@app.get('/site-offline.js')
@app.get('/site-offline-worker.js')
@app.get('/spa-nav.js')
def site_offline_script(request: Request):
    filename = request.url.path.rsplit('/', 1)[-1]
    return FileResponse(Path(__file__).with_name(filename), media_type='application/javascript',
                        headers={'Cache-Control': 'no-cache'})


@app.get('/mini-player.js')
def mini_player_script_route():
    return FileResponse(Path(__file__).with_name('mini-player.js'), media_type='application/javascript', headers={'Cache-Control': 'no-cache'})


@app.get('/offline')
def offline_videos_page(request: Request):
    user = current(request)
    if not user:
        return RedirectResponse(PREFIX + '/login', status_code=303)
    from modules.packages import effective_user_entitlements
    with database() as db:
        ent = effective_user_entitlements(db, int(user['id']))
    hint = (
        '<p>Deine gespeicherten Videos liegen geschützt direkt im <strong>Browser-Cache (PC)</strong> bzw. im <strong>App-Speicher (Android)</strong> und können hier jederzeit offline abgespielt werden.</p>'
        if ent['offline_downloads'] else
        f'<p>Offline-Downloads für alle Videos sind ab <strong>Premium</strong> enthalten (sowie für unterstützte Kanal-Mitgliedschaften). <a class="button" href="{PREFIX}/memberships">💎 Mitgliedschaften ansehen</a></p>'
    )
    return page('Meine Offline-Videos', offline_library_body(hint), user['username'])


@app.get('/offline-shell')
def offline_shell():
    hint = f'''<p>Du kannst bereits gespeicherte öffentliche Seiten öffnen und heruntergeladene Videos abspielen.
    Anmeldung, Uploads, Kommentare und Livestreams benötigen Internet.</p>
    <p><a href="{PREFIX}/">Startseite</a> · <a href="{PREFIX}/shorts">Shorts</a> ·
    <a href="{PREFIX}/explore/channels">Kanäle</a></p>'''
    return page('Offline-Bibliothek', offline_library_body(hint))


def offline_library_body(hint):
    return f'''
    <div data-offline-library>
      <section class="card">
        <h2>⬇ Meine Offline-Videos (Browser- &amp; App-Cache)</h2>
        {hint}
        <button type="button" data-native-offline-library hidden>Auf dem Gerät gespeicherte Videos</button>
        <p data-offline-summary role="status">Lade lokalen Cache …</p>
      </section>
      <section class="card" data-offline-player-box hidden>
        <h3 data-offline-player-title style="margin-top:0">Offline-Wiedergabe</h3>
        <video data-offline-player controls playsinline style="width:100%;max-height:65vh;background:#000;border-radius:12px"></video>
      </section>
      <section class="card">
        <div data-offline-list style="display:grid;grid-template-columns:repeat(auto-fill,minmax(min(100%,260px),1fr));gap:16px"></div>
      </section>
    </div>
    <script src="{PREFIX}/offline-cache.js" defer></script>
    '''


def guest_provider():
    base = os.environ.get('SAL_VDO_NINJA_URL', 'https://rtc.ninja/').strip()
    parsed = urlsplit(base)
    if parsed.scheme != 'https' or not parsed.hostname or parsed.username or parsed.password or parsed.query or parsed.fragment:
        raise HTTPException(503, 'Gästedienst benötigt eine gültige HTTPS-Adresse.')
    return base.rstrip('/') + '/'


@app.get('/studio/live/guest-domain')
def guest_domain_setting(request: Request):
    _, channel = require_live_channel(request)
    with database() as db:
        row = db.execute('SELECT domain FROM channel_guest_domains WHERE channel_id=?', (channel['id'],)).fetchone()
    return JSONResponse({'domain': row['domain'] if row else ''}, headers={'Cache-Control': 'no-store'})


@app.post('/studio/live/guest-domain')
def save_guest_domain(request: Request, domain: str = Form('')):
    _, channel = require_live_channel(request)
    domain = domain.strip().lower().removeprefix('https://').rstrip('/')
    if domain and (len(domain) > 253 or not re.fullmatch(r'(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}', domain)):
        raise HTTPException(422, 'Bitte eine Domain ohne Pfad eingeben.')
    with database() as db:
        db.execute('INSERT INTO channel_guest_domains(channel_id,domain) VALUES (?,?) ON CONFLICT(channel_id) DO UPDATE SET domain=excluded.domain', (channel['id'], domain))
    return {'domain': domain}


@app.post('/studio/live/guests')
def create_guest_room(request: Request):
    _, channel = require_live_channel(request)
    provider = guest_provider()
    now = int(time.time())
    expires = now + 6 * 3600
    password, director, invite = secrets.token_urlsafe(24), secrets.token_urlsafe(24), secrets.token_urlsafe(32)
    with database() as db:
        existing = db.execute('SELECT room_id FROM channel_guest_rooms WHERE channel_id=? AND expires>?', (channel['id'], now)).fetchone()
        room_id = existing['room_id'] if existing else secrets.token_hex(12)
        db.execute('''INSERT INTO channel_guest_rooms(channel_id,room_id,room_password,director_password,invite_hash,expires) VALUES (?,?,?,?,?,?)
            ON CONFLICT(channel_id) DO UPDATE SET room_id=excluded.room_id,room_password=excluded.room_password,director_password=excluded.director_password,invite_hash=excluded.invite_hash,expires=excluded.expires''',
            (channel['id'], room_id, password, director, hashlib.sha256(invite.encode()).hexdigest(), expires))
        alias = db.execute('SELECT domain FROM channel_guest_domains WHERE channel_id=?', (channel['id'],)).fetchone()
    params = urlencode({'director': room_id, 'password': password, 'codirector': director})
    scene = urlencode({'room': room_id, 'password': password})
    return JSONResponse({'guest_domain': alias['domain'] if alias else '', 'invite': f'{PREFIX}/live/guest/{channel["id"]}/{invite}', 'director': provider + '?cleandirector&showlabels#' + params,
                         'obs': provider + '?scene=1&cleanoutput#' + scene, 'expires': expires, 'max_guests': 20}, headers={'Cache-Control': 'no-store', 'Referrer-Policy': 'no-referrer'})


@app.post('/studio/live/guests/close')
def close_guest_room(request: Request):
    _, channel = require_live_channel(request)
    with database() as db:
        db.execute('DELETE FROM channel_guest_rooms WHERE channel_id=?', (channel['id'],))
    return JSONResponse({'ok': True}, headers={'Cache-Control': 'no-store'})


def _sanitize_guest_name(raw: str, fallback: str = '') -> str:
    cleaned = re.sub(r'[\x00-\x1f\x7f]+', '', (raw or '')).strip()
    cleaned = re.sub(r'\s+', ' ', cleaned)[:32].strip()
    if cleaned:
        return cleaned
    return fallback or f'Gast-{secrets.randbelow(9000) + 1000}'


def _sign_guest_id(guest_id: str) -> str:
    sig = hmac.new(SECRET.encode(), ('live-guest:' + guest_id).encode(), hashlib.sha256).hexdigest()[:24]
    return f'{guest_id}.{sig}'


def _verify_guest_cookie(raw: str) -> str:
    if not raw or '.' not in raw:
        return ''
    gid, sig = raw.split('.', 1)
    if not re.fullmatch(r'[a-f0-9]{16}', gid) or not re.fullmatch(r'[a-f0-9]{24}', sig):
        return ''
    expected = hmac.new(SECRET.encode(), ('live-guest:' + gid).encode(), hashlib.sha256).hexdigest()[:24]
    return gid if hmac.compare_digest(sig, expected) else ''


def _get_or_create_live_guest(request: Request, *, create: bool = True):
    gid = _verify_guest_cookie(request.cookies.get('sal_live_guest', ''))
    now = int(time.time())
    if gid:
        with database() as db:
            row = db.execute('SELECT display_name FROM live_chat_guests WHERE id=?', (gid,)).fetchone()
            if row:
                return gid, row['display_name'], False
            if create:
                default_name = f'Gast-{secrets.randbelow(9000) + 1000}'
                db.execute('INSERT INTO live_chat_guests(id,display_name,updated_at) VALUES (?,?,?)', (gid, default_name, now))
                return gid, default_name, True
        return gid, 'Gast', False
    if not create:
        return '', '', False
    gid = secrets.token_hex(8)
    default_name = f'Gast-{secrets.randbelow(9000) + 1000}'
    with database() as db:
        db.execute('INSERT INTO live_chat_guests(id,display_name,updated_at) VALUES (?,?,?)', (gid, default_name, now))
    return gid, default_name, True


def _attach_live_guest_cookie(response, request: Request, guest_id: str) -> None:
    if not guest_id:
        return
    response.set_cookie(
        'sal_live_guest',
        _sign_guest_id(guest_id),
        path='/',
        max_age=7 * 86400,
        httponly=True,
        samesite='lax',
        secure=(request.url.scheme == 'https'),
    )


def _ensure_guest_room(db, channel_id: int, now: int):
    room = db.execute('SELECT room_id,expires FROM channel_guest_rooms WHERE channel_id=? AND expires>?', (channel_id, now)).fetchone()
    if room:
        return room
    room_id = secrets.token_hex(12)
    password = secrets.token_urlsafe(24)
    director = secrets.token_urlsafe(24)
    invite_secret = secrets.token_urlsafe(32)
    expires = now + 6 * 3600
    db.execute(
        '''INSERT INTO channel_guest_rooms(channel_id,room_id,room_password,director_password,invite_hash,expires) VALUES (?,?,?,?,?,?)
           ON CONFLICT(channel_id) DO UPDATE SET room_id=excluded.room_id,room_password=excluded.room_password,director_password=excluded.director_password,invite_hash=excluded.invite_hash,expires=excluded.expires''',
        (channel_id, room_id, password, director, hashlib.sha256(invite_secret.encode()).hexdigest(), expires),
    )
    return {'room_id': room_id, 'expires': expires}


def _format_mod_remaining(expires_at: int, now: int) -> str:
    if not expires_at or int(expires_at) <= 0:
        return 'dauerhaft'
    rem = max(1, int(expires_at) - int(now))
    if rem < 60:
        return f'{rem} Sek.'
    mins = (rem + 59) // 60
    if mins < 60:
        return f'{mins} Min.'
    hours = mins // 60
    rem_mins = mins % 60
    if hours < 24:
        return f'{hours} Std. {rem_mins} Min.' if rem_mins else f'{hours} Std.'
    days = hours // 24
    rem_hours = hours % 24
    return f'{days} Tage {rem_hours} Std.' if rem_hours else f'{days} Tage'


def _active_live_moderation(db, channel_id: int, user_id: int = 0, guest_id: str = ''):
    now = int(time.time())
    db.execute(
        'DELETE FROM channel_live_moderation WHERE channel_id=? AND expires_at>0 AND expires_at<=?',
        (int(channel_id), now),
    )
    rows = []
    if user_id and int(user_id) > 0:
        rows.extend(
            db.execute(
                'SELECT * FROM channel_live_moderation WHERE channel_id=? AND target_user_id=? AND (expires_at=0 OR expires_at>?)',
                (int(channel_id), int(user_id), now),
            ).fetchall()
        )
    if guest_id:
        rows.extend(
            db.execute(
                "SELECT * FROM channel_live_moderation WHERE channel_id=? AND target_guest_id=? AND target_guest_id<>'' AND (expires_at=0 OR expires_at>?)",
                (int(channel_id), guest_id, now),
            ).fetchall()
        )
    if not rows:
        return None
    chosen = next((r for r in rows if r['action'] == 'stream_ban'), rows[0])
    dur_lbl = _format_mod_remaining(int(chosen['expires_at'] or 0), now)
    reason_txt = f' Grund: {chosen["reason"]}' if (chosen['reason'] or '').strip() else ''
    if chosen['action'] == 'stream_ban':
        msg = (
            f'Du wurdest dauerhaft von diesem Livestream ausgeschlossen.{reason_txt}'
            if dur_lbl == 'dauerhaft'
            else f'Du bist noch {dur_lbl} von diesem Livestream ausgeschlossen.{reason_txt}'
        )
    else:
        msg = (
            f'Du bist dauerhaft im Live-Chat dieses Kanals gesperrt.{reason_txt}'
            if dur_lbl == 'dauerhaft'
            else f'Du bist noch {dur_lbl} im Live-Chat dieses Kanals gesperrt.{reason_txt}'
        )
    return {
        'id': int(chosen['id']),
        'action': chosen['action'],
        'expires_at': int(chosen['expires_at'] or 0),
        'remaining': dur_lbl,
        'reason': chosen['reason'] or '',
        'message': msg,
    }


def _require_live_moderator(request: Request, channel_id: int):
    user = current(request)
    if not user:
        raise HTTPException(401, 'Bitte anmelden.')
    is_admin = not request.session.get('impersonator_id') and bool(user['is_admin'] or request.session.get('admin_until', 0) > time.time())
    with database() as db:
        ch = db.execute('SELECT * FROM channels WHERE id=?', (int(channel_id),)).fetchone()
        if not ch:
            raise HTTPException(404, 'Kanal nicht gefunden.')
        role = channel_role(db, int(channel_id), int(user['id']))
    if not is_admin and role not in {'owner', 'admin', 'moderator'}:
        raise HTTPException(403, 'Keine Moderationsrechte für diesen Kanal.')
    return user, ch


@app.post('/studio/live/moderation/message/{message_id}')
def moderate_live_message(
    message_id: int,
    request: Request,
    action: str = Form(...),
    duration_seconds: int = Form(600),
    delete_message: str = Form('0'),
    reason: str = Form(''),
):
    if action not in {'chat_mute', 'stream_ban', 'delete_only', 'promote_mod', 'demote_mod'}:
        raise HTTPException(422, 'Ungültige Moderationsaktion.')
    clean_reason = (reason or '').strip()[:240]
    now = int(time.time())
    with database() as db:
        msg = db.execute(
            '''SELECT c.id, c.channel_id, c.user_id, c.guest_id, c.guest_name, c.author_channel_id,
                      COALESCE(NULLIF(ch.title,''), NULLIF(u.username,''), NULLIF(g.display_name,''), NULLIF(c.guest_name,''), 'Gast') AS display_name
               FROM channel_live_chat c
               LEFT JOIN users u ON u.id=c.user_id AND c.user_id>0
               LEFT JOIN channels ch ON ch.id=c.author_channel_id
               LEFT JOIN live_chat_guests g ON g.id=c.guest_id AND c.guest_id<>''
               WHERE c.id=?''',
            (int(message_id),),
        ).fetchone()
    if not msg:
        raise HTTPException(404, 'Chat-Nachricht nicht gefunden.')
    cid = int(msg['channel_id'])
    actor, ch = _require_live_moderator(request, cid)
    is_platform_admin = not request.session.get('impersonator_id') and bool(actor['is_admin'] or request.session.get('admin_until', 0) > time.time())
    target_uid = int(msg['user_id'] or 0)
    target_gid = (msg['guest_id'] or '').strip()
    target_name = (msg['display_name'] or 'Gast').strip()[:80]
    expires_at = 0

    with database() as db:
        actor_role = channel_role(db, cid, int(actor['id']))
        can_manage_mods = bool(is_platform_admin or actor_role in {'owner', 'admin'})
        target_role = channel_role(db, cid, target_uid) if target_uid > 0 else None

        if action in {'promote_mod', 'demote_mod'}:
            if not can_manage_mods:
                raise HTTPException(403, 'Nur der Kanalinhaber oder Kanal-Admins können Moderatoren ernennen oder entfernen.')
            if target_uid <= 0:
                raise HTTPException(400, 'Gäste ohne Benutzerkonto können nicht zum Moderator ernannt werden.')
            if target_uid == int(ch['user_id']):
                raise HTTPException(400, 'Der Kanalinhaber besitzt bereits alle Rechte.')
            if action == 'promote_mod':
                if target_role == 'admin':
                    return JSONResponse({'ok': True, 'message': f'{target_name} ist bereits Kanal-Admin und kann schon moderieren.', 'action': action, 'target_name': target_name, 'author_is_mod': True}, headers={'Cache-Control': 'no-store'})
                db.execute(
                    "INSERT INTO channel_members(channel_id,user_id,role) VALUES (?,?,'moderator') "
                    "ON CONFLICT(channel_id,user_id) DO UPDATE SET role='moderator'",
                    (cid, target_uid),
                )
                return JSONResponse({'ok': True, 'message': f'🛡️ {target_name} wurde zum Moderator ernannt und kann jetzt den Live-Chat moderieren.', 'action': action, 'target_name': target_name, 'author_is_mod': True}, headers={'Cache-Control': 'no-store'})
            else:
                if target_role == 'admin':
                    raise HTTPException(400, 'Kanal-Admins können nur in der Team-Verwaltung geändert werden.')
                db.execute("DELETE FROM channel_members WHERE channel_id=? AND user_id=? AND role='moderator'", (cid, target_uid))
                return JSONResponse({'ok': True, 'message': f'{target_name} wurde als Moderator entfernt.', 'action': action, 'target_name': target_name, 'author_is_mod': False}, headers={'Cache-Control': 'no-store'})

        if action in {'chat_mute', 'stream_ban'}:
            if target_uid <= 0 and not target_gid:
                raise HTTPException(400, 'Diese Nachricht gehört keinem moderierbaren Benutzer oder Gast.')
            if target_uid > 0 and target_uid == int(ch['user_id']):
                raise HTTPException(400, 'Der Kanalinhaber kann nicht gesperrt oder gebannt werden.')
            if not can_manage_mods and target_role in {'owner', 'admin', 'moderator'}:
                raise HTTPException(403, 'Moderatoren können keine anderen Moderatoren oder Kanal-Admins sperren.')
            if int(duration_seconds) > 0:
                expires_at = now + min(max(60, int(duration_seconds)), 365 * 86400)
            else:
                expires_at = 0
            if target_uid > 0:
                db.execute('DELETE FROM channel_live_moderation WHERE channel_id=? AND target_user_id=?', (cid, target_uid))
            elif target_gid:
                db.execute('DELETE FROM channel_live_moderation WHERE channel_id=? AND target_guest_id=?', (cid, target_gid))
            db.execute(
                '''INSERT INTO channel_live_moderation(channel_id,target_user_id,target_guest_id,target_name,action,expires_at,reason,created_by,created_at)
                   VALUES (?,?,?,?,?,?,?,?,?)''',
                (cid, target_uid, target_gid, target_name, action, expires_at, clean_reason, int(actor['id']), now),
            )
            if action == 'stream_ban':
                if target_uid > 0:
                    db.execute('DELETE FROM live_stream_viewers WHERE channel_id=? AND user_id=?', (cid, target_uid))
                    stage_rows = db.execute(
                        "SELECT id FROM live_stage_participants WHERE channel_id=? AND user_id=? AND role='guest' AND active=1",
                        (cid, target_uid),
                    ).fetchall()
                    for sr in stage_rows:
                        db.execute('UPDATE live_stage_participants SET active=0 WHERE id=? AND channel_id=?', (sr['id'], cid))
                        db.execute(
                            "INSERT INTO live_stage_signals (channel_id, from_id, to_id, kind, payload, created_at) VALUES (?, 'host', ?, 'kick', '{}', ?)",
                            (cid, sr['id'], now),
                        )
                elif target_gid:
                    db.execute('DELETE FROM live_stream_viewers WHERE channel_id=? AND guest_id=?', (cid, target_gid))
                    db.execute('DELETE FROM channel_guest_invites WHERE channel_id=? AND guest_id=?', (cid, target_gid))
        if action == 'delete_only' or delete_message in {'1', 'true', 'yes', 'on'}:
            db.execute('DELETE FROM channel_live_chat WHERE id=? AND channel_id=?', (int(message_id), cid))

    dur_lbl = _format_mod_remaining(expires_at, now)
    if action == 'delete_only':
        summary = f'Nachricht von {target_name} wurde gelöscht.'
    elif action == 'stream_ban':
        summary = f'{target_name} wurde {"dauerhaft" if dur_lbl == "dauerhaft" else "für " + dur_lbl} vom Livestream gebannt.'
    else:
        summary = f'{target_name} wurde {"dauerhaft" if dur_lbl == "dauerhaft" else "für " + dur_lbl} im Live-Chat gesperrt.'
    return JSONResponse({'ok': True, 'message': summary, 'action': action, 'target_name': target_name}, headers={'Cache-Control': 'no-store'})


@app.get('/studio/live/moderation/{channel_id}')
def list_live_moderation(channel_id: int, request: Request):
    _require_live_moderator(request, channel_id)
    now = int(time.time())
    with database() as db:
        db.execute(
            'DELETE FROM channel_live_moderation WHERE channel_id=? AND expires_at>0 AND expires_at<=?',
            (int(channel_id), now),
        )
        rows = db.execute(
            'SELECT * FROM channel_live_moderation WHERE channel_id=? ORDER BY created_at DESC, id DESC LIMIT 200',
            (int(channel_id),),
        ).fetchall()
    entries = [
        {
            'id': int(r['id']),
            'target_name': r['target_name'] or 'Gast',
            'is_guest': bool(r['target_guest_id'] and not r['target_user_id']),
            'action': r['action'],
            'expires_at': int(r['expires_at'] or 0),
            'remaining': _format_mod_remaining(int(r['expires_at'] or 0), now),
            'reason': r['reason'] or '',
        }
        for r in rows
    ]
    return JSONResponse({'entries': entries}, headers={'Cache-Control': 'no-store'})


@app.post('/studio/live/moderation/{entry_id}/revoke')
def revoke_live_moderation(entry_id: int, request: Request):
    with database() as db:
        row = db.execute('SELECT channel_id FROM channel_live_moderation WHERE id=?', (int(entry_id),)).fetchone()
    if not row:
        raise HTTPException(404, 'Sperre nicht gefunden.')
    _require_live_moderator(request, int(row['channel_id']))
    with database() as db:
        db.execute('DELETE FROM channel_live_moderation WHERE id=?', (int(entry_id),))
    return JSONResponse({'ok': True}, headers={'Cache-Control': 'no-store'})


@app.post('/studio/live/guests/invite/{message_id}')
def invite_live_commenter(message_id: int, request: Request):
    user, channel = require_live_channel(request)
    now = int(time.time())
    with database() as db:
        message = db.execute('SELECT user_id, author_channel_id, guest_id, guest_name FROM channel_live_chat WHERE id=? AND channel_id=?', (message_id, channel['id'])).fetchone()
        if not message or (not message['user_id'] and not message['guest_id']):
            raise HTTPException(404, 'Diese Person kann nicht eingeladen werden.')
        room = _ensure_guest_room(db, int(channel['id']), now)
        invite_id = secrets.token_hex(24)
        target_uid = int(message['user_id'] or 0)
        target_cid = int(message['author_channel_id'] or 0)
        target_gid = message['guest_id'] or ''
        db.execute(
            'INSERT INTO channel_guest_invites(id,channel_id,room_id,user_id,guest_id,target_channel_id,expires) VALUES (?,?,?,?,?,?,?)',
            (invite_id, channel['id'], room['room_id'], target_uid, target_gid, target_cid, room['expires']),
        )
        if target_uid > 0:
            db.execute('INSERT INTO notifications(user_id,message,target_url) VALUES (?,?,?)', (target_uid, f'{channel["title"]} lädt dich als Live-Gast ein.', f'{PREFIX}/live/guest-invitation/{invite_id}'))
    return JSONResponse({'ok': True, 'invite_url': f'{PREFIX}/live/guest-invitation/{invite_id}'}, headers={'Cache-Control': 'no-store'})


@app.post('/studio/live/guests/invite-channel/{target_channel_id}')
def invite_own_channel_as_guest(target_channel_id: int, request: Request):
    user, channel = require_live_channel(request)
    if int(target_channel_id) == int(channel['id']):
        raise HTTPException(400, 'Bitte wähle einen anderen Kanal als den aktuell streamenden Kanal.')
    now = int(time.time())
    with database() as db:
        if not channel_role(db, int(target_channel_id), int(user['id'])):
            raise HTTPException(403, 'Du hast keinen Zugriff auf diesen Ziel-Kanal.')
        target_ch = db.execute('SELECT id, name, title FROM channels WHERE id=?', (int(target_channel_id),)).fetchone()
        if not target_ch:
            raise HTTPException(404, 'Ziel-Kanal nicht gefunden.')
        room = _ensure_guest_room(db, int(channel['id']), now)
        invite_id = secrets.token_hex(24)
        db.execute(
            'INSERT INTO channel_guest_invites(id,channel_id,room_id,user_id,guest_id,target_channel_id,expires) VALUES (?,?,?,?,?,?,?)',
            (invite_id, channel['id'], room['room_id'], int(user['id']), '', int(target_ch['id']), room['expires']),
        )
        db.execute(
            'INSERT INTO notifications(user_id,message,target_url) VALUES (?,?,?)',
            (int(user['id']), f'{channel["title"]} lädt deinen Kanal {target_ch["title"]} als Live-Gast ein.', f'{PREFIX}/live/guest-invitation/{invite_id}'),
        )
    return JSONResponse(
        {'ok': True, 'invite_url': f'{PREFIX}/live/guest-invitation/{invite_id}', 'channel_title': target_ch['title']},
        headers={'Cache-Control': 'no-store'},
    )


@app.post('/live/{channel_id}/join-own-channel')
def join_live_with_own_channel(channel_id: int, request: Request):
    user = current(request)
    if not user:
        return RedirectResponse(PREFIX + '/login', status_code=303)
    guest_ch = active_channel(request, user)
    if not guest_ch or int(guest_ch['id']) == int(channel_id):
        raise HTTPException(400, 'Bitte wechsle auf diesem Gerät zuerst zu einem anderen Kanal.')
    now = int(time.time())
    with database() as db:
        if channel_role(db, int(channel_id), int(user['id'])) not in {'owner', 'admin'}:
            raise HTTPException(403, 'Direktbeitritt ist nur für eigene Kanäle desselben Accounts verfügbar.')
        room = _ensure_guest_room(db, int(channel_id), now)
        invite_id = secrets.token_hex(24)
        db.execute(
            'INSERT INTO channel_guest_invites(id,channel_id,room_id,user_id,guest_id,target_channel_id,expires) VALUES (?,?,?,?,?,?,?)',
            (invite_id, int(channel_id), room['room_id'], int(user['id']), '', int(guest_ch['id']), room['expires']),
        )
    return RedirectResponse(f'{PREFIX}/live/guest-invitation/{invite_id}', status_code=303)


@app.get('/live/guest-invitation/{invite_id}')
def join_live_invitation(invite_id: str, request: Request):
    user = current(request)
    guest_id, guest_name, _ = ('', '', False) if user else _get_or_create_live_guest(request, create=False)
    if not user and not guest_id:
        raise HTTPException(401, 'Bitte zuerst anmelden oder den Einladungslink im gleichen Browser öffnen.')
    if not re.fullmatch(r'[a-f0-9]{48}', invite_id):
        raise HTTPException(404)
    now = int(time.time())
    guest_ch_title = ''
    guest_cid = 0
    with database() as db:
        if user:
            room = db.execute('''SELECT i.channel_id, i.target_channel_id, r.room_id, r.expires, c.title AS channel_title
                FROM channel_guest_invites i
                JOIN channel_guest_rooms r ON r.channel_id=i.channel_id AND r.room_id=i.room_id
                JOIN channels c ON c.id=i.channel_id
                WHERE i.id=? AND i.user_id=? AND i.expires>? AND r.expires>?''', (invite_id, user['id'], now, now)).fetchone()
            if room:
                t_cid = int(room['target_channel_id'] or 0)
                if t_cid > 0 and channel_role(db, t_cid, int(user['id'])):
                    tch = db.execute('SELECT id, title FROM channels WHERE id=?', (t_cid,)).fetchone()
                    if tch:
                        guest_cid = int(tch['id'])
                        guest_ch_title = tch['title']
        else:
            room = db.execute('''SELECT i.channel_id, 0 AS target_channel_id, r.room_id, r.expires, c.title AS channel_title
                FROM channel_guest_invites i
                JOIN channel_guest_rooms r ON r.channel_id=i.channel_id AND r.room_id=i.room_id
                JOIN channels c ON c.id=i.channel_id
                WHERE i.id=? AND i.guest_id=? AND i.guest_id<>'' AND i.expires>? AND r.expires>?''', (invite_id, guest_id, now, now)).fetchone()
    if not room:
        raise HTTPException(404, 'Diese Einladung ist nicht verfügbar.')
    with database() as db:
        mod_check = _active_live_moderation(db, int(room['channel_id']), int(user['id']) if user else 0, guest_id)
        if mod_check and mod_check['action'] == 'stream_ban':
            raise HTTPException(403, mod_check['message'])
    from modules.live_stage import make_stage_token, render_native_guest_page
    if user:
        if not guest_ch_title:
            act_ch = active_channel(request, user)
            if act_ch and int(act_ch['id']) != int(room['channel_id']):
                guest_cid = int(act_ch['id'])
                guest_ch_title = act_ch['title']
        participant_id = f'guest-{user["id"]}-c{guest_cid}-{invite_id[:8]}' if guest_cid else f'guest-{user["id"]}-{invite_id[:8]}'
        display_name = guest_ch_title or user['username']
    else:
        participant_id = f'guest-anon-{invite_id[:10]}'
        display_name = guest_name or 'Gast'
    token = make_stage_token(room['channel_id'], participant_id, int(room['expires']))
    return render_native_guest_page(room['channel_id'], room['channel_title'], display_name, participant_id, token, PREFIX)


@app.get('/live/guest/{channel_id}/{invite}')
def guest_join(channel_id: int, invite: str, request: Request):
    now = int(time.time())
    with database() as db:
        room = db.execute('''SELECT r.*, c.title AS channel_title
            FROM channel_guest_rooms r JOIN channels c ON c.id=r.channel_id
            WHERE r.channel_id=? AND r.expires>?''', (channel_id, now)).fetchone()
    if not room or len(invite) > 256 or not hmac.compare_digest(room['invite_hash'], hashlib.sha256(invite.encode()).hexdigest()):
        raise HTTPException(404, 'Einladung ist nicht verfügbar.')
    user = current(request)
    guest_id_chk = '' if user else _verify_guest_cookie(request.cookies.get('sal_live_guest', ''))
    with database() as db:
        mod_check = _active_live_moderation(db, int(channel_id), int(user['id']) if user else 0, guest_id_chk)
        if mod_check and mod_check['action'] == 'stream_ban':
            raise HTTPException(403, mod_check['message'])
    from modules.live_stage import make_stage_token, render_native_guest_page
    participant_id = 'guest-' + secrets.token_hex(6)
    if user:
        act_ch = active_channel(request, user)
        if act_ch and int(act_ch['id']) != int(channel_id):
            guest_name = act_ch['title'] or user['username']
        else:
            guest_name = user['username']
    else:
        _, existing_name, _ = _get_or_create_live_guest(request, create=False)
        guest_name = existing_name or f'Gast-{secrets.randbelow(9000) + 1000}'
    token = make_stage_token(channel_id, participant_id, int(room['expires']))
    return render_native_guest_page(channel_id, room['channel_title'], guest_name, participant_id, token, PREFIX)


def restream_request(method, path, payload=None):
    base = os.environ.get('SAL_RESTREAMER_API_URL', '').rstrip('/')
    user, password = os.environ.get('SAL_RESTREAMER_USERNAME', ''), os.environ.get('SAL_RESTREAMER_PASSWORD', '')
    if not base or not user or not password:
        raise HTTPException(503, 'Restreamer ist nicht konfiguriert.')
    try:
        with httpx.Client(timeout=5, trust_env=False, follow_redirects=False) as client:
            login = client.post(base + '/api/login', json={'username': user, 'password': password})
            login.raise_for_status()
            token = login.json()['access_token']
            result = client.request(method, base + path, json=payload, headers={'Authorization': 'Bearer ' + token})
            result.raise_for_status()
            return result.json() if result.content else None
    except (httpx.HTTPError, ValueError, KeyError, TypeError):
        raise HTTPException(502, 'Restreamer nicht erreichbar oder Anfrage fehlgeschlagen.')


@app.get('/studio/live/restream')
def restream_list(request: Request):
    _, channel = require_live_channel(request)
    with database() as db:
        targets = [dict(row) for row in db.execute('SELECT id,name FROM channel_restream_targets WHERE channel_id=? ORDER BY name', (channel['id'],))]
    processes = restream_request('GET', '/api/v3/process?filter=state') if targets else []
    states = {p.get('id'): p.get('state', {}) for p in processes if isinstance(p, dict)} if isinstance(processes, list) else {}
    for target in targets:
        state = states.get(target['id']) or {}
        target['enabled'] = state.get('order') == 'start'
        target['status'] = str(state.get('exec') or 'unbekannt')
        target['last_log'] = '' if target['id'].startswith('sal-radio-') else str(state.get('last_logline') or '')[:220]
    return JSONResponse({'targets': targets}, headers={'Cache-Control': 'no-store'})


@app.post('/studio/live/restream')
def restream_add(request: Request, name: str = Form(...), address: str = Form(...), stream_key: str = Form(''),
                 kind: str = Form('rtmp'), radio_user: str = Form('source'), radio_password: str = Form('')):
    _, channel = require_live_channel(request)
    name, address = name.strip(), address.strip()
    stream_key = stream_key.strip()
    if kind == 'radio':
        try:
            parsed = urlsplit(address)
            host = parsed.hostname or ''
            port = parsed.port if parsed.port is not None else (443 if parsed.scheme == 'https' else 80)
            allowed = {value.strip().lower() for value in os.getenv('SAL_RADIO_TARGETS', '').split(',')}
            if f'{host}:{port}' not in allowed:
                raise HTTPException(422, 'Radio-Host und Port sind nicht in SAL_RADIO_TARGETS freigegeben.')
            if (parsed.scheme not in {'http', 'https'} or parsed.username is not None
                    or not re.fullmatch(r'[a-z0-9.-]{1,253}', host) or not 1 <= port <= 65535
                    or parsed.query or parsed.fragment or not re.fullmatch(r'/[A-Za-z0-9._/-]{1,200}', parsed.path)
                    or '..' in parsed.path.split('/') or not re.fullmatch(r'[A-Za-z0-9_.-]{1,80}', radio_user)
                    or not 1 <= len(radio_password) <= 200 or any(ord(char) < 32 for char in radio_password)
                    or not 1 <= len(name) <= 100):
                raise ValueError()
        except ValueError:
            raise HTTPException(422, 'Bitte eine gültige Radio-Quelladresse mit Mountpoint und Zugangsdaten eingeben.')
        prefix = 'sal-radio-'
    elif kind != 'rtmp':
        raise HTTPException(422, 'Unbekannter Restream-Typ.')
    else:
        prefix = 'sal-video-'
    if kind == 'rtmp' and stream_key:
        if any(ord(c) < 33 or c in '\\{}#' for c in stream_key) or urlsplit(address).query:
            raise HTTPException(422, 'Serveradresse oder Streamschlüssel ist ungültig.')
        address = address.rstrip('/') + '/' + stream_key.lstrip('/')
    if kind == 'rtmp':
        try:
            parsed = urlsplit(address)
            hostname = (parsed.hostname or '').lower()
            allowed_domains = ('youtube.com', 'google.com', 'facebook.com', 'fbcdn.net', 'twitch.tv', 'tiktok.com', 'instagram.com', 'restream.io', 'kick.com', 'vimeo.com')
            allowed = any(hostname == domain or hostname.endswith('.' + domain) for domain in allowed_domains)
            if not name or len(name) > 100 or len(address) > 2048 or any(ord(c) < 33 or c in '\\{}' for c in address) or parsed.scheme not in ('rtmp', 'rtmps') or not allowed or not parsed.path.strip('/') or parsed.username or parsed.password or parsed.fragment or parsed.port == 0:
                raise ValueError()
        except ValueError:
            raise HTTPException(422, 'Bitte einen gültigen RTMP(S)-Link (YouTube, Facebook, Twitch, Restream …) eingeben.')
    secret = os.environ.get('SAL_MEDIA_AUTH_KEY', '')
    if not secret:
        raise HTTPException(503, 'Interne Streaming-Authentifizierung fehlt.')
    process_id = prefix + secrets.token_hex(16)
    source = f'http://sal-restream:{quote(secret, safe="")}@mediamtx:8888/video-{channel["id"]}/index.m3u8'
    from modules.live_stage import build_restreamer_process_payload
    payload = build_restreamer_process_payload(process_id, name, source, address)
    if kind == 'radio':
        payload['output'] = [{
            'id': 'radio',
            'address': f'icecast://{radio_user}@{host}:{port}{parsed.path}',
            'options': ['-map', '0:a:0', '-vn', '-c:a', 'libmp3lame', '-b:a', '128k',
                        '-ar', '44100', '-f', 'mp3', '-password', radio_password,
                        '-tls', '1' if parsed.scheme == 'https' else '0'],
        }]
    restream_request('POST', '/api/v3/process', payload)
    try:
        with database() as db:
            db.execute('INSERT INTO channel_restream_targets(id,channel_id,name) VALUES (?,?,?)', (process_id, channel['id'], name))
    except sqlite3.Error:
        try: restream_request('DELETE', '/api/v3/process/' + process_id)
        except HTTPException: pass
        raise
    return JSONResponse({'ok': True}, headers={'Cache-Control': 'no-store'})


@app.post('/studio/live/restream/{process_id}')
def restream_control(process_id: str, request: Request, command: str = Form(...)):
    _, channel = require_live_channel(request)
    if not re.fullmatch(r'sal-(?:video|radio)-[a-f0-9]{32}', process_id) or command not in ('start', 'stop', 'remove'):
        raise HTTPException(422)
    with database() as db:
        if not db.execute('SELECT 1 FROM channel_restream_targets WHERE id=? AND channel_id=?', (process_id, channel['id'])).fetchone():
            raise HTTPException(404)
        if command == 'remove':
            restream_request('DELETE', '/api/v3/process/' + process_id)
            db.execute('DELETE FROM channel_restream_targets WHERE id=? AND channel_id=?', (process_id, channel['id']))
        else:
            restream_request('PUT', '/api/v3/process/' + process_id + '/command', {'command': command})
    return JSONResponse({'ok': True}, headers={'Cache-Control': 'no-store'})


def _reset_live_session_metrics(db, channel_id: int) -> str:
    """Startet eine frische Livestream-Session: setzt Aufrufe & Herzen auf 0, leert alten Chat und widerruft alte Gäste-Einladungen."""
    new_sid = secrets.token_hex(8)
    now = int(time.time())
    cid = int(channel_id)
    db.execute(
        'UPDATE channel_live_settings SET live_session_id=?, live_views_count=0, live_likes_count=0, live_started_at=? WHERE channel_id=?',
        (new_sid, now, cid),
    )
    db.execute('DELETE FROM live_stream_session_views WHERE channel_id=?', (cid,))
    db.execute('DELETE FROM channel_live_chat WHERE channel_id=?', (cid,))
    db.execute('DELETE FROM channel_guest_invites WHERE channel_id=?', (cid,))
    db.execute('DELETE FROM channel_guest_rooms WHERE channel_id=?', (cid,))
    try:
        db.execute('DELETE FROM live_stage_participants WHERE channel_id=?', (cid,))
        db.execute('DELETE FROM live_stage_signals WHERE channel_id=?', (cid,))
    except Exception:
        pass
    try:
        db.execute('DELETE FROM live_gift_events WHERE channel_id=?', (cid,))
    except Exception:
        pass
    return new_sid


def _ensure_live_session_id(db, channel_id: int) -> str:
    row = db.execute('SELECT live_session_id FROM channel_live_settings WHERE channel_id=?', (int(channel_id),)).fetchone()
    if row and (row['live_session_id'] or '').strip():
        return str(row['live_session_id'])
    new_sid = secrets.token_hex(8)
    db.execute(
        'UPDATE channel_live_settings SET live_session_id=?, live_started_at=CASE WHEN live_started_at=0 THEN ? ELSE live_started_at END WHERE channel_id=?',
        (new_sid, int(time.time()), int(channel_id)),
    )
    return new_sid


def _record_live_session_view(db, channel_id: int, viewer_key: str) -> None:
    if not viewer_key:
        return
    sid = _ensure_live_session_id(db, channel_id)
    cur = db.execute(
        'INSERT OR IGNORE INTO live_stream_session_views(channel_id, session_id, viewer_key, created_at) VALUES (?,?,?,?)',
        (int(channel_id), sid, viewer_key[:96], int(time.time())),
    )
    if cur.rowcount and cur.rowcount > 0:
        db.execute(
            'UPDATE channel_live_settings SET live_views_count = COALESCE(live_views_count, 0) + 1 WHERE channel_id=?',
            (int(channel_id),),
        )


def _get_live_session_metrics(db, channel_id: int) -> tuple[int, int]:
    row = db.execute(
        'SELECT live_views_count, live_likes_count FROM channel_live_settings WHERE channel_id=?',
        (int(channel_id),),
    ).fetchone()
    if not row:
        return 0, 0
    return int(row['live_views_count'] or 0), int(row['live_likes_count'] or 0)


@app.post('/studio/live/reset-metrics')
def reset_live_metrics_endpoint(request: Request):
    _, channel = require_live_channel(request)
    with database() as db:
        _reset_live_session_metrics(db, int(channel['id']))
    return JSONResponse({'ok': True, 'live_views': 0, 'live_likes': 0}, headers={'Cache-Control': 'no-store'})


@app.post('/studio/live/webcam-token')
def live_webcam_token(request: Request):
    from modules.channel_club import club_live_private
    user, channel = require_live_channel(request)
    is_admin = not request.session.get('impersonator_id') and bool(user['is_admin'] or request.session.get('admin_until', 0) > time.time())
    was_live_already = f'video-{channel["id"]}' in live_ready_paths()
    from modules.packages import get_livestream_quota_status, record_livestream_heartbeat
    with database() as db:
        quota = get_livestream_quota_status(db, int(user['id']), force_admin=is_admin)
        if not quota['allowed']:
            raise HTTPException(403, quota['reason'] or 'Livestream aktuell nicht freigegeben.')
        record_livestream_heartbeat(db, int(user['id']), int(channel['id']), stop=False)
        db.execute('''INSERT INTO channel_live_settings(channel_id,enabled) VALUES (?,1)
                      ON CONFLICT(channel_id) DO UPDATE SET enabled=1''', (channel['id'],))
        if not was_live_already:
            _reset_live_session_metrics(db, int(channel['id']))
        live_row = db.execute('SELECT title, live_public FROM channel_live_settings WHERE channel_id=?', (channel['id'],)).fetchone()
        base_url = ''
        notify_public = live_row and int(live_row['live_public'] or 0) == 1 and not club_live_private(db, channel['id'])
        if notify_public:
            from modules.mail_service import resolve_public_base_url
            base_url = resolve_public_base_url(request, db, PREFIX)
    if notify_public:
        from modules.mail_service import dispatch_mail_event_async
        dispatch_mail_event_async(
            database,
            'live_started',
            channel_id=int(channel['id']),
            exclude_user_id=int(user['id']),
            context={
                'channel_title': channel['title'],
                'stream_title': (live_row['title'] or '').strip() or f'{channel["title"]} ist live',
                'rel_url': f'/@{channel["name"]}/live',
            },
            base_url=base_url,
        )
    now = int(time.time())
    token = jwt.encode({'sub': str(channel['id']), 'aud': 'sal-video-webcam', 'iat': now, 'exp': now + 300, 'jti': secrets.token_urlsafe(16)}, SECRET, algorithm='HS256')
    return JSONResponse({'token': token, 'path': f'/media-webrtc/video-{channel["id"]}/whip', 'quota': quota}, headers={'Cache-Control': 'no-store', 'Referrer-Policy': 'no-referrer'})


@app.post('/studio/live')
def save_live_studio(request: Request, title: str = Form(...), description: str = Form('')):
    _, channel = require_live_channel(request)
    title, description = title.strip(), description.strip()
    if not title or len(title) > 150 or len(description) > 5000:
        raise HTTPException(422, 'Ungültiger Streamtitel oder Beschreibung.')
    with database() as db:
        db.execute('''INSERT INTO channel_live_settings(channel_id,title,description) VALUES (?,?,?)
                      ON CONFLICT(channel_id) DO UPDATE SET title=excluded.title,description=excluded.description''', (channel['id'], title, description))
    if 'application/json' in request.headers.get('accept', ''):
        return JSONResponse({"saved": True})
    return RedirectResponse(PREFIX + '/studio/live', status_code=303, headers={'Cache-Control': 'no-store'})


@app.post('/studio/live/player-domains')
def save_player_domains(request: Request, domains: str = Form('')):
    _,channel=require_live_channel(request)
    names=set()
    if len(domains)>3000:raise HTTPException(422,'Domainliste zu lang.')
    for line in domains.splitlines():
        if not line.strip():continue
        try:
            name=line.strip().rstrip('.').encode('idna').decode('ascii').lower()
        except UnicodeError:
            raise HTTPException(422,'Ungültiger Domainname.')
        labels=name.split('.')
        if (len(name)>253 or len(labels)<2 or labels[-1].isdigit() or
                not all(re.fullmatch(r'[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?',label) for label in labels)):
            raise HTTPException(422,'Bitte nur Domainnamen ohne Pfad, Port oder https:// eingeben.')
        names.add(name)
    with database() as db:
        db.execute("UPDATE channels SET id=id WHERE id=?",(channel["id"],))
        db.execute("DELETE FROM live_player_domains WHERE channel_id=?",(channel["id"],))
        for name in sorted(names):
            db.execute("INSERT INTO live_player_domains(channel_id,domain) VALUES(?,?)",(channel["id"],name))
    return JSONResponse({"saved":True}) if 'application/json' in request.headers.get('accept','') else RedirectResponse(PREFIX+'/studio/live',303)


@app.get('/live-domain/{channel_id}')
def open_live_domain(request:Request,channel_id:int):
    from modules.mail_service import resolve_public_base_url
    host=(request.url.hostname or '').lower().rstrip('.')
    with database() as db:
        row=db.execute("SELECT c.name FROM live_player_domains d JOIN channels c ON c.id=d.channel_id WHERE d.channel_id=? AND d.domain=?",(channel_id,host)).fetchone()
        if not row:raise HTTPException(404,'Diese Domain ist für diesen Kanal nicht eingerichtet.')
        base=resolve_public_base_url(None,db,PREFIX)
    return RedirectResponse(base.rstrip('/')+'/@'+quote(row["name"],safe='')+'/live',302,headers={'Cache-Control':'no-store'})


@app.post('/studio/live/visibility')
def set_live_visibility(request: Request, visible: int = Form(...)):
    from modules.channel_club import club_live_private
    user, channel = require_live_channel(request)
    if visible not in (0, 1):
        raise HTTPException(422, 'Ungültiger Status.')
    base_url = ''
    stream_title = ''
    with database() as db:
        settings = db.execute('SELECT title,enabled,live_public FROM channel_live_settings WHERE channel_id=?', (channel['id'],)).fetchone()
        if not settings or (visible and (not settings['enabled'] or not settings['title'].strip())):
            raise HTTPException(422, 'Bitte zuerst einen Titel speichern und einen Streamschlüssel erstellen.')
        was_public = int(settings['live_public'] or 0)
        db.execute('UPDATE channel_live_settings SET live_public=? WHERE channel_id=?', (visible, channel['id']))
        if visible == 1 and not was_public:
            _reset_live_session_metrics(db, int(channel['id']))
        notify_public = visible == 1 and not club_live_private(db, channel['id'])
        if notify_public:
            from modules.mail_service import resolve_public_base_url
            base_url = resolve_public_base_url(request, db, PREFIX)
            stream_title = settings['title'].strip()
    if notify_public:
        from modules.mail_service import dispatch_mail_event_async
        dispatch_mail_event_async(
            database,
            'live_started',
            channel_id=int(channel['id']),
            exclude_user_id=int(user['id']),
            context={
                'channel_title': channel['title'],
                'stream_title': stream_title or f'{channel["title"]} ist live',
                'rel_url': f'/@{channel["name"]}/live',
            },
            base_url=base_url,
        )
    if 'application/json' in request.headers.get('accept', ''):
        return JSONResponse({"visible": bool(visible)})
    return RedirectResponse(PREFIX + '/studio/live', status_code=303, headers={'Cache-Control': 'no-store'})


def live_ready_paths():
    secret = os.environ.get('SAL_MEDIA_AUTH_KEY', '')
    if not secret:
        return set()
    from modules.cache_layer import live_status_cache
    cached = live_status_cache.get('ready_paths')
    if cached is not None:
        return set(cached)
    try:
        response = httpx.get('http://mediamtx:9997/v3/paths/list', params={'itemsPerPage': 1000},
                             auth=('sal-video-status', secret), timeout=1.5, trust_env=False)
        response.raise_for_status()
        result = {item['name'] for item in response.json().get('items', [])
                  if isinstance(item, dict) and item.get('ready') is True and isinstance(item.get('name'), str)}
    except (httpx.HTTPError, ValueError, TypeError, KeyError):
        result = set()
    live_status_cache.set('ready_paths', result, 5.0)
    return set(result)


def _sanitize_paypal_donate_url(raw: str) -> str:
    text = (raw or '').strip()
    if not text:
        return ''
    if not text.startswith(('http://', 'https://')):
        lower = text.lower()
        if lower.startswith(('paypal.me/', 'www.paypal.me/', 'paypal.com/', 'www.paypal.com/')):
            text = 'https://' + text.lstrip('/')
        else:
            raise ValueError('Bitte einen gültigen PayPal-Spenden-Link eingeben (z. B. https://paypal.me/DeinName oder https://www.paypal.com/donate/...).')
    if len(text) > 500:
        raise ValueError('Der PayPal-Spenden-Link darf maximal 500 Zeichen lang sein.')
    parts = urlsplit(text)
    host = (parts.hostname or '').lower()
    if parts.scheme not in {'http', 'https'} or not host or parts.username or parts.password:
        raise ValueError('Bitte eine gültige PayPal-Adresse eingeben.')
    if not (host in {'paypal.me', 'www.paypal.me', 'paypal.com'} or host.endswith('.paypal.com')):
        raise ValueError('Erlaubt sind PayPal-Links (paypal.me oder paypal.com).')
    if parts.scheme == 'http':
        text = 'https://' + text[7:]
    return text


def _render_paypal_donate_button(url: str, label: str = '', compact: bool = False) -> str:
    clean_url = (url or '').strip()
    if not clean_url or not clean_url.startswith('https://'):
        return ''
    clean_lbl = (label or '').strip()[:40] or 'PayPal Spenden'
    pad = '5px 10px' if compact else '8px 13px'
    fs = '12px' if compact else '13px'
    return (
        f'<a class="button paypal-donate-btn" href="{escape(clean_url, quote=True)}" target="_blank" rel="noopener noreferrer" '
        f'style="display:inline-flex;align-items:center;gap:6px;background:linear-gradient(135deg,#0070ba,#003087)!important;'
        f'color:#fff!important;border:1px solid #38bdf8!important;border-radius:999px!important;padding:{pad}!important;'
        f'font-size:{fs}!important;font-weight:700!important;text-decoration:none!important;white-space:nowrap">'
        f'💙 {escape(clean_lbl)}</a>'
    )


@app.get('/@{name}/live/embed')
@app.get('/@{name}/live')
def live_watch_by_handle(name: str, request: Request):
    with database() as db:
        entry = db.execute('SELECT id FROM channels WHERE LOWER(name)=LOWER(?)', (name,)).fetchone()
    if not entry:
        raise HTTPException(404, 'Kanal nicht gefunden.')
    return live_watch(int(entry['id']), request)


@app.get('/live/{channel_id}/embed')
@app.get('/live/{channel_id}')
def live_watch(channel_id: int, request: Request):
    from modules.channel_club import club_live_private, club_rights

    user = current(request)
    guest_id, guest_name, guest_is_new = ('', '', False)
    if not user:
        guest_id, guest_name, guest_is_new = _get_or_create_live_guest(request, create=True)
    with database() as db:
        visibility = require_channel_visibility(db, channel_id, user)
        stream = db.execute('''SELECT s.title,s.description,s.live_views_count,s.live_likes_count,
            c.title AS channel_title,c.name,c.paypal_donate_url,c.paypal_donate_label
            FROM channel_live_settings s JOIN channels c ON c.id=s.channel_id
            WHERE s.channel_id=? AND s.enabled=1 AND s.live_public=1''', (channel_id,)).fetchone()
        co_stream = public_co_stream(db, channel_id)
        if co_stream and co_stream['cohost_id'] == channel_id:
            ready = live_ready_paths()
            if f'video-{co_stream["host_id"]}' in ready and f'video-{channel_id}' not in ready:
                embed = '/embed' if request.url.path.endswith('/embed') else ''
                options = urlencode({key: request.query_params[key] for key in ('preview', 'chat')
                                     if key in request.query_params})
                query = '?' + options if options else ''
                return RedirectResponse(f'{PREFIX}/live/{co_stream["host_id"]}{embed}{query}', status_code=307,
                                        headers={'Cache-Control': 'no-store'})
        exclusive = club_live_private(db, channel_id) or visibility == 'private'
        if exclusive and visibility != 'private':
            uid = int(user['id']) if user else 0
            if not uid or ('live' not in club_rights(db, channel_id, uid)
                           and channel_role(db, channel_id, uid) not in {'owner', 'admin'}):
                raise HTTPException(403, 'Dieser Livestream ist ausschließlich für berechtigte Kanal-Mitglieder.')
    if not stream:
        raise HTTPException(404, 'Dieser Livestream ist nicht öffentlich.')
    is_embed = request.url.path.endswith('/embed')
    moderator_phone = ''
    if user and not is_embed:
        try:
            authorize_live_crew(request, channel_id, 'phone')
        except HTTPException:
            pass
        else:
            moderator_phone = (
                f'<button type="button" data-phone-popup="{PREFIX}/studio/live/crew/{channel_id}/phone?fragment=1">Telefonzentrale</button>'
                f'<script src="{PREFIX}/live-crew.js?v=20261208-phone-popup" defer></script>'
            )
    if user and not is_embed:
        try:
            authorize_live_crew(request, channel_id, 'moderation')
        except HTTPException:
            pass
        else:
            if not moderator_phone:
                moderator_phone = f'<script src="{PREFIX}/live-crew.js" defer></script>'
            moderator_phone += f'<button type="button" data-regie-popup="{PREFIX}/studio/live/crew/{channel_id}/moderation?fragment=1">Moderation &amp; Regie</button>'
    cohost_credit = (
        f'<p>Co-Streaming mit <a href="{PREFIX}/@{quote(co_stream["cohost_name"])}">'
        f'{escape(co_stream["cohost_title"])}</a></p>'
        if co_stream and co_stream['host_id'] == channel_id else ''
    )
    is_preview = is_embed and request.query_params.get('preview') == '1'
    with database() as db:
        watch_mod = _active_live_moderation(db, int(channel_id), int(user['id']) if user else 0, guest_id)
        if not is_embed:
            v_key_init = f'u:{user["id"]}' if user else (f'g:{guest_id}' if guest_id else '')
            _record_live_session_view(db, int(channel_id), v_key_init)
        live_views_cnt, live_likes_cnt = _get_live_session_metrics(db, int(channel_id))
        from modules.live_gifts import user_wallet_balance_cents
        from modules.monetization import format_sal_coins
        viewer_wallet_cents = user_wallet_balance_cents(db, int(user['id'])) if user else 0
        viewer_wallet_fmt = format_sal_coins(viewer_wallet_cents)
    if watch_mod and watch_mod['action'] == 'stream_ban':
        ban_html = f'<section class="card" style="max-width:540px;margin:28px auto"><h2 style="margin-top:0">⛔ Zugang gesperrt</h2><p>{escape(watch_mod["message"])}</p><p><a class="button" href="{PREFIX}/">Zur Startseite</a></p></section>'
        res_ban = page('Livestream gesperrt', ban_html, user['username'] if user else None)
        res_ban.status_code = 403
        return res_ban
    base = os.environ.get('SAL_VIDEO_WEBRTC_URL', '').rstrip('/')
    parsed = urlsplit(base)
    if parsed.scheme not in ('http', 'https') or not parsed.netloc:
        base = '/media-webrtc'
    url = json.dumps(f'{base}/video-{channel_id}/whep').replace('<', '\\u003c')
    embed_chat = request.query_params.get('chat') == '1'
    video_attrs = 'muted playsinline autoplay' if is_preview else 'controls playsinline autoplay'
    own_other_guest_btn = ''
    if user and not is_embed:
        act_ch_watch = active_channel(request, user)
        if act_ch_watch and int(act_ch_watch['id']) != int(channel_id):
            with database() as db:
                if channel_role(db, int(channel_id), int(user['id'])) in {'owner', 'admin'}:
                    own_other_guest_btn = f'<form method="post" action="{PREFIX}/live/{channel_id}/join-own-channel" style="margin:0;display:inline-flex"><button type="submit" style="background:#be123c!important;color:#fff!important">🎙 Als Gast ({escape(act_ch_watch["title"])}) beitreten</button></form>'
    desc_html = f'<details class="live-desc-box"><summary>Beschreibung anzeigen</summary><p style="white-space:pre-wrap;margin:8px 0 0">{escape(stream["description"])}</p></details>' if (stream['description'] or '').strip() else ''
    live_donate_url = (stream['paypal_donate_url'] if 'paypal_donate_url' in stream.keys() else '') or ''
    live_donate_lbl = (stream['paypal_donate_label'] if 'paypal_donate_label' in stream.keys() else '') or ''
    live_donate_btn = _render_paypal_donate_button(live_donate_url, live_donate_lbl, compact=False)
    live_donate_overlay_btn = _render_paypal_donate_button(live_donate_url, live_donate_lbl, compact=True)
    chat_form_html = (
        '<form data-live-chat-form><input name="body" maxlength="500" placeholder="Nachricht schreiben"><label>📎<input type="file" name="media" accept="image/jpeg,image/png,image/webp,video/mp4,video/webm"></label><button>Senden</button></form><div data-live-emoji></div>'
        if user else
        f'<div class="guest-name-bar" data-guest-name-bar><span class="guest-name-label">✏️ Name:</span><input type="text" maxlength="32" value="{escape(guest_name, quote=True)}" data-guest-name-input aria-label="Dein Gast-Name" placeholder="Gast-Name"><button type="button" data-guest-name-save title="Namen speichern">✓</button><a class="guest-login-link" href="{PREFIX}/login">Anmelden</a></div><form data-live-chat-form><input name="body" maxlength="500" placeholder="Als Gast schreiben …"><button>Senden</button></form><div data-live-emoji></div>'
    )
    body = f'''<style>
    main:has(.live-watch-layout){{max-width:none!important}}
    .live-watch-layout{{display:grid;grid-template-columns:minmax(0,1fr) clamp(340px,28vw,460px);gap:18px;align-items:start}}
    .live-watch-main{{min-width:0;margin:0!important;display:grid;gap:12px}}
    .live-watch-header{{display:flex;align-items:center;justify-content:space-between;gap:10px;flex-wrap:wrap}}
    .live-watch-header h2{{margin:0;font-size:20px}}
    .live-watch-meta{{display:flex;align-items:center;gap:8px;flex-wrap:wrap;font-size:14px}}
    .live-pill-live{{display:inline-flex;align-items:center;gap:5px;padding:3px 9px;border-radius:999px;background:#be123c;color:#fff;font-size:12px;font-weight:800;letter-spacing:.03em}}
    .live-metric-pill{{display:inline-flex;align-items:center;gap:5px;padding:4px 11px;border-radius:999px;background:rgba(128,128,128,.16);border:1px solid rgba(128,128,128,.3);font-size:12.5px;font-weight:700;white-space:nowrap}}
    .live-heart-btn{{position:relative;display:inline-flex;align-items:center;gap:5px;padding:4px 12px!important;border-radius:999px!important;background:linear-gradient(135deg,#e11d48,#f43f5e)!important;border:1px solid #fb7185!important;color:#fff!important;font-size:12.5px!important;font-weight:800!important;cursor:pointer;user-select:none;transition:transform .1s ease}}
    .live-heart-btn:active{{transform:scale(1.12)}}
    @keyframes salHeartFloat{{0%{{opacity:1;transform:translate(-50%,0) scale(.9)}}100%{{opacity:0;transform:translate(-50%,-52px) scale(1.45)}}}}
    .sal-float-heart{{position:absolute;left:50%;top:0;pointer-events:none;font-size:18px;animation:salHeartFloat .85s ease-out forwards;z-index:30}}
    .live-gift-stage-bar{{position:absolute;left:12px;top:12px;z-index:6;display:grid;gap:6px;pointer-events:none;max-width:min(82%,340px)}}
    @keyframes salGiftSlide{{0%{{opacity:0;transform:translateX(-24px) scale(.94)}}12%{{opacity:1;transform:translateX(0) scale(1)}}86%{{opacity:1;transform:translateX(0) scale(1)}}100%{{opacity:0;transform:translateY(-10px) scale(.96)}}}}
    .live-gift-toast{{display:flex;align-items:center;gap:9px;padding:7px 12px;border-radius:999px;background:linear-gradient(135deg,rgba(190,18,60,.94),rgba(124,58,237,.92));border:1px solid rgba(255,255,255,.35);color:#fff;box-shadow:0 10px 26px rgba(0,0,0,.45);animation:salGiftSlide 5.2s ease forwards}}
    .live-gift-toast-ico{{font-size:24px;line-height:1}}
    .live-gift-toast-txt{{display:grid;font-size:12px;line-height:1.25}}
    .live-gift-toast-txt strong{{font-size:13px}}
    .live-chat-gift-bar{{display:flex;align-items:center;justify-content:space-between;gap:8px;flex-wrap:wrap;padding:7px 10px;margin:0 0 8px;border-radius:11px;background:linear-gradient(135deg,rgba(190,18,60,.12),rgba(37,99,235,.10));border:1px solid rgba(190,18,60,.25)}}
    .live-gift-trigger-btn{{display:inline-flex;align-items:center;gap:6px;padding:6px 12px!important;border-radius:999px!important;background:linear-gradient(135deg,#e11d48,#db2777)!important;color:#fff!important;border:0!important;font-size:12.5px!important;font-weight:800!important;cursor:pointer}}
    .live-gift-popover{{position:relative;margin:0 0 10px;padding:12px;border-radius:13px;background:#0f172a;color:#f8fafc;border:1px solid #334155;box-shadow:0 14px 36px rgba(0,0,0,.38);display:grid;gap:10px}}
    .live-gift-popover[hidden]{{display:none!important}}
    .live-gift-tabs{{display:flex;gap:6px}}
    .live-gift-tabs button{{flex:1;padding:6px 10px!important;border-radius:9px!important;background:#1e293b!important;color:#cbd5e1!important;border:1px solid #334155!important;font-size:12px!important;font-weight:700!important}}
    .live-gift-tabs button[aria-selected=true]{{background:#be123c!important;color:#fff!important;border-color:#fb7185!important}}
    .live-gift-grid{{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:7px}}
    .live-gift-item{{display:grid;place-items:center;gap:2px;padding:8px 5px!important;border-radius:10px!important;background:#1e293b!important;color:#f8fafc!important;border:1px solid #334155!important;cursor:pointer;text-align:center}}
    .live-gift-item:hover,.live-gift-item.is-selected{{border-color:#f43f5e!important;background:#311026!important}}
    .live-gift-item .g-ico{{font-size:24px;line-height:1.1}}
    .live-gift-item .g-name{{font-size:11.5px;font-weight:700}}
    .live-gift-item .g-price{{font-size:10.5px;color:#fde047;font-weight:700}}
    .live-viewers-box{{position:relative;display:inline-block}}
    .live-viewers-box summary{{list-style:none;cursor:pointer;display:inline-flex;align-items:center;gap:5px;padding:4px 11px;border-radius:999px;background:rgba(128,128,128,.16);border:1px solid rgba(128,128,128,.3);font-size:12.5px;font-weight:700;user-select:none}}
    .live-viewers-box summary::-webkit-details-marker{{display:none}}
    .live-viewers-list{{position:absolute;top:calc(100% + 6px);left:0;z-index:20;min-width:220px;max-width:min(320px,calc(100vw - 24px));max-height:260px;overflow-y:auto;background:#18181b;color:#f4f4f5;border:1px solid #3f3f46;border-radius:12px;padding:8px;box-shadow:0 12px 30px #000a;display:grid;gap:4px}}
    .live-viewer-row{{display:flex;align-items:center;justify-content:space-between;gap:8px;padding:5px 8px;border-radius:8px;background:#24242b;font-size:12.5px;color:#f4f4f5}}
    .live-viewer-tag{{padding:1px 6px;border-radius:999px;font-size:10px;font-weight:700;background:#be123c;color:#fff;white-space:nowrap}}
    .live-viewer-tag.is-guest{{background:#475569}}
    .live-viewer-tag.is-stage{{background:#047857}}
    .live-video-wrap{{position:relative;background:#000;border-radius:12px;overflow:hidden}}
    .live-video-wrap:fullscreen,.live-video-wrap:-webkit-full-screen{{border-radius:0;width:100vw;height:100vh;display:flex;align-items:center;justify-content:center;background:#000}}
    .live-watch-main video{{display:block;width:100%;aspect-ratio:16/9;background:#000;border-radius:12px}}
    .live-video-wrap:fullscreen video,.live-video-wrap:-webkit-full-screen video{{border-radius:0;max-height:100vh;height:100%;width:100%;object-fit:contain}}
    .live-video-tools{{position:absolute;top:10px;right:10px;z-index:4;display:flex;gap:6px}}
    .live-video-tools button{{background:rgba(15,15,20,.74)!important;backdrop-filter:blur(8px);border:1px solid rgba(255,255,255,.2)!important;color:#fff!important;padding:6px 10px!important;border-radius:999px!important;font-size:12px!important;font-weight:600}}
    .live-video-tools button[aria-pressed=true]{{background:rgba(190,18,60,.9)!important;border-color:#fb7185!important}}
    .live-overlay{{position:absolute;right:12px;left:auto;bottom:56px;z-index:3;width:min(48%,360px);max-height:60%;overflow:hidden;pointer-events:none;display:flex;flex-direction:column;justify-content:flex-end;align-items:flex-end;-webkit-mask-image:linear-gradient(to bottom,transparent 0%,#000 18%,#000 100%);mask-image:linear-gradient(to bottom,transparent 0%,#000 18%,#000 100%)}}
    .live-overlay[hidden]{{display:none!important}}
    .live-overlay [data-live-chat-list]{{display:flex;flex-direction:column;align-items:flex-end;gap:5px;max-height:240px;overflow-y:auto;scrollbar-width:none;-ms-overflow-style:none;padding-top:18px;width:100%}}
    .live-overlay [data-live-chat-list]::-webkit-scrollbar{{display:none}}
    .live-overlay [data-live-chat-list] p{{margin:0!important;background:rgba(10,10,14,.66);backdrop-filter:blur(6px);border:1px solid rgba(255,255,255,.1);border-radius:10px;padding:5px 9px;color:#fff!important;font-size:12.5px;line-height:1.35;text-shadow:0 1px 2px rgba(0,0,0,.8);width:fit-content;max-width:100%}}
    .live-overlay [data-live-chat-list] p strong{{color:#fda4af}}
    .live-overlay .chat-badge{{display:inline-flex!important;align-items:center;padding:2px 7px!important;margin:0 5px 0 3px!important;border-radius:999px!important;background:#a82650!important;color:#fff!important;font-size:10px!important;font-weight:700!important;line-height:1.25!important;white-space:nowrap;vertical-align:middle;text-shadow:none!important}}
    .live-overlay .chat-badge.is-guest{{background:#475569!important}}
    .live-overlay [data-live-chat-list] p>img,.live-overlay [data-live-chat-list] p>span:first-child{{width:20px!important;height:20px!important;line-height:20px!important;font-size:11px!important}}
    .live-overlay img,.live-overlay video,.live-overlay [data-live-chat-status]{{display:none!important}}
    .live-overlay [data-live-chat-list] p>img{{display:block!important}}
    .live-watch-actions{{display:flex;align-items:center;justify-content:space-between;gap:8px;flex-wrap:wrap}}
    .live-watch-btns{{display:flex;gap:8px;flex-wrap:wrap;align-items:center}}
    .live-watch-btns button{{padding:8px 13px;border-radius:999px;font-size:13px;font-weight:600}}
    .live-watch-btns button[aria-pressed=true]{{background:#be123c!important;color:#fff!important}}
    .live-watch-status{{margin:0;font-size:13px;opacity:.8}}
    .live-desc-box{{border:1px solid rgba(128,128,128,.3);border-radius:10px;padding:10px 12px}}
    .live-desc-box summary{{cursor:pointer;font-weight:600;font-size:13px}}
    .live-watch-layout .live-chat{{min-width:0;width:100%;min-height:clamp(460px,66vh,820px);max-height:82vh;display:flex;flex-direction:column;margin:0!important;padding:16px}}
    .live-watch-layout .live-chat h2{{margin:0 0 8px;font-size:16px}}
    .live-watch-layout [data-live-chat-list]{{flex:1;max-height:66vh;overflow:auto}}
    @media(max-width:950px){{
      .live-watch-layout{{grid-template-columns:1fr;gap:12px}}
      .live-watch-layout .live-chat{{min-height:360px;max-height:54vh}}
    }}
    @media(max-width:768px){{
      body:not(.sal-app-menu-open) .layout:has(.live-watch-layout) > aside{{display:none}}
      main:has(.live-watch-layout){{padding:6px 6px 14px!important}}
      main:has(.live-watch-layout) > h1{{display:none}}
      .live-watch-main{{padding:10px!important;border-radius:12px;gap:9px}}
      .live-watch-header h2{{font-size:16px}}
      .live-video-wrap{{margin:0 -2px;border-radius:10px}}
      .live-watch-main video{{border-radius:10px}}
      .live-overlay{{right:8px;left:auto;bottom:48px;width:min(84%,320px);max-height:68%}}
      .live-overlay [data-live-chat-list] p{{font-size:11.5px;padding:4px 8px}}
      .live-watch-btns{{width:100%}}
      .live-watch-btns button{{flex:1 1 auto;padding:8px 10px;font-size:12.5px;text-align:center}}
      .live-watch-layout .live-chat{{padding:12px!important;border-radius:12px;min-height:300px;max-height:48vh}}
    }}
    </style><div class="live-watch-layout"><section class="card live-watch-main">
        <div class="live-watch-header">
          <div class="live-watch-meta"><span class="live-pill-live">● LIVE</span><a href="{PREFIX}/@{escape(stream['name'], quote=True)}"><strong>{escape(stream['channel_title'])}</strong></a><details class="live-viewers-box" data-live-viewers><summary>👁 <strong data-viewer-count>0</strong> Zuschauer ▾</summary><div class="live-viewers-list" data-viewer-list><span style="font-size:12px;color:#a1a1aa">Wird geladen …</span></div></details><span class="live-metric-pill" title="Gesamte Aufrufe in diesem Livestream">▶ <strong data-live-views-count>{live_views_cnt}</strong> Aufrufe</span><button type="button" class="live-heart-btn" data-live-like-btn data-channel-id="{channel_id}" title="Herz senden – zeigt die Beliebtheit dieses Livestreams &amp; empfiehlt ihn weiter">❤️ <strong data-live-likes-count>{live_likes_cnt}</strong></button></div>
          <h2>{escape(stream['title'])}</h2>
        </div>
        <div class="live-video-wrap" data-live-video-wrap>
          <div class="live-gift-stage-bar" data-live-gift-stage aria-live="polite"></div>
          <div class="live-video-tools">
            {live_donate_overlay_btn}
            <button type="button" data-overlay-toggle aria-pressed="true">💬 Chat aus</button>
            <button type="button" data-watch-fullscreen title="Vollbild mit Chat-Overlay">⛶</button>
          </div>
          <video id="live-player" {video_attrs}></video>
          <div class="live-overlay" data-live-overlay data-live-chat data-channel-id="{channel_id}"><div data-live-chat-list></div><span data-live-chat-status></span></div>
        </div>
        <div class="live-watch-actions">
          <div class="live-watch-btns">
            {own_other_guest_btn}
            {moderator_phone}
            {live_donate_btn}
            <button type="button" data-overlay-toggle aria-pressed="true">💬 Chat im Stream ausblenden</button>
            <button type="button" data-watch-fullscreen>⛶ Vollbild</button>
            <button type="button" id="live-retry">↻ Neu verbinden</button>
          </div>
          <p id="live-status" class="live-watch-status">Verbindung zum Livestream wird hergestellt …</p>
        </div>
        {cohost_credit}{desc_html}</section><div class="card live-chat" data-live-chat data-channel-id="{channel_id}"><div style="display:flex;align-items:center;justify-content:space-between;gap:8px;flex-wrap:wrap;margin-bottom:8px"><h2 style="margin:0">Live-Chat</h2>{live_donate_overlay_btn}</div><div class="live-chat-gift-bar" data-live-gift-bar data-channel-id="{channel_id}"><button type="button" class="live-gift-trigger-btn" data-gift-menu-toggle aria-expanded="false">🎁 Geschenk / SAL Coins</button><div style="display:flex;align-items:center;gap:8px;font-size:12px"><span style="font-weight:700" data-wallet-balance-badge>🪙 {escape(viewer_wallet_fmt) if user else 'SAL Coins'}</span><a href="{PREFIX}/account?tab=wallet" style="font-weight:800;color:#0070ba;text-decoration:underline">＋ Aufladen</a></div></div><div class="live-gift-popover" data-gift-popover hidden><div style="display:flex;align-items:center;justify-content:space-between;gap:8px"><strong style="font-size:13.5px">🎁 Geschenke &amp; SAL Coins senden</strong><button type="button" data-gift-close style="padding:3px 8px!important;font-size:12px!important;background:#1e293b!important;color:#fff!important;border:1px solid #334155!important">✕</button></div><div class="live-gift-tabs"><button type="button" data-gift-tab="gift" aria-selected="true">🎁 Geschenke</button><button type="button" data-gift-tab="coins" aria-selected="false">🪙 SAL Coins</button></div><div data-gift-pane="gift" style="display:grid;gap:8px"><div class="live-gift-grid" data-gift-grid></div><input type="text" maxlength="180" data-gift-msg placeholder="Optionaler Gruß zum Geschenk …" style="margin:0;background:#1e293b;color:#fff;border:1px solid #334155;border-radius:8px;padding:7px 9px;font-size:12.5px"><button type="button" class="live-gift-trigger-btn" data-gift-send-btn style="justify-content:center;width:100%">🎁 Ausgewähltes Geschenk senden</button></div><div data-gift-pane="coins" hidden style="display:grid;gap:8px"><div style="display:flex;gap:6px;flex-wrap:wrap"><button type="button" data-coins-quick="0,50" style="padding:5px 9px!important;font-size:12px!important;background:#1e293b!important;color:#fde047!important;border:1px solid #334155!important">0,50</button><button type="button" data-coins-quick="1,00" style="padding:5px 9px!important;font-size:12px!important;background:#1e293b!important;color:#fde047!important;border:1px solid #334155!important">1,00</button><button type="button" data-coins-quick="5,00" style="padding:5px 9px!important;font-size:12px!important;background:#1e293b!important;color:#fde047!important;border:1px solid #334155!important">5,00</button><button type="button" data-coins-quick="10,00" style="padding:5px 9px!important;font-size:12px!important;background:#1e293b!important;color:#fde047!important;border:1px solid #334155!important">10,00</button></div><input type="text" data-coins-input value="1,00" placeholder="Betrag in SAL Coins (z. B. 2,50)" style="margin:0;background:#1e293b;color:#fff;border:1px solid #334155;border-radius:8px;padding:7px 9px;font-size:13px"><input type="text" maxlength="180" data-coins-msg placeholder="Optionale Nachricht …" style="margin:0;background:#1e293b;color:#fff;border:1px solid #334155;border-radius:8px;padding:7px 9px;font-size:12.5px"><button type="button" class="live-gift-trigger-btn" data-coins-send-btn style="justify-content:center;width:100%">🪙 SAL Coins jetzt senden</button></div><div style="display:flex;align-items:center;justify-content:space-between;gap:8px;font-size:12px;color:#cbd5e1;border-top:1px solid #1e293b;padding-top:8px"><span data-gift-status role="status">1,00 € = 1,00 SAL Coins</span><a href="{PREFIX}/account?tab=wallet" style="color:#60a5fa;font-weight:700;text-decoration:underline;white-space:nowrap">💳 Mit PayPal aufladen</a></div></div><div data-live-chat-list></div><p data-live-chat-status role="status"></p>{chat_form_html}</div></div><script src="{PREFIX}/live-chat-tabs.js" defer></script><script src="{PREFIX}/live-studio.js?v=chat-tabs-1" defer></script>
        <script>(()=>{{const video=document.getElementById('live-player'), status=document.getElementById('live-status'); let pc=null, session=null, generation=0;
        {'video.muted=true;' if is_embed else ''}async function connect(){{const current=++generation;if(pc)pc.close();if(session)fetch(session,{{method:'DELETE',keepalive:true}}).catch(()=>{{}});session=null;
        status.textContent='Verbindung zum Livestream wird hergestellt …';
        try{{const connection=new RTCPeerConnection();pc=connection;connection.addTransceiver('video',{{direction:'recvonly'}});connection.addTransceiver('audio',{{direction:'recvonly'}});
        connection.ontrack=e=>{{if(current===generation){{video.srcObject=e.streams[0];status.textContent='Live';video.play().catch(()=>{{status.textContent='Zum Abspielen auf Play drücken.'}})}}}};
        connection.onconnectionstatechange=()=>{{if(current===generation && ['failed','disconnected'].includes(connection.connectionState))status.textContent='Verbindung unterbrochen. Bitte erneut verbinden.'}};
        await connection.setLocalDescription(await connection.createOffer());
        await new Promise(resolve=>{{if(connection.iceGatheringState==='complete')return resolve();let timer=setTimeout(resolve,5000);connection.addEventListener('icegatheringstatechange',()=>{{if(connection.iceGatheringState==='complete'){{clearTimeout(timer);resolve()}}}})}});
        const headers={{'Content-Type':'application/sdp'}};
        if ({json.dumps(exclusive)}) {{
          const access=await fetch('{PREFIX}/api/live/{channel_id}/club-token',{{cache:'no-store'}});
          if(!access.ok) throw new Error('Zugang zum Mitglieder-Livestream nicht mehr verfügbar.');
          headers.Authorization='Bearer '+(await access.json()).token;
        }}
        const response=await fetch({url},{{method:'POST',headers,body:connection.localDescription.sdp}});
        if(!response.ok)throw Error('offline');const location=response.headers.get('Location');if(location)session=new URL(location,response.url).href;
        await connection.setRemoteDescription({{type:'answer',sdp:await response.text()}});
        }}catch(e){{if(current===generation)status.textContent='Der Stream ist noch nicht verfügbar oder die Verbindung ist fehlgeschlagen.'}}}}
        document.getElementById('live-retry').addEventListener('click',connect);window.addEventListener('pagehide',()=>{{if(pc)pc.close();if(session)fetch(session,{{method:'DELETE',keepalive:true}}).catch(()=>{{}})}});connect()}})();</script>'''
    if is_embed:
        embed_style = '<style>html,body{margin:0;padding:0;background:#111;color:#fff;font:14px system-ui;overflow-x:hidden}.card{padding:8px;background:#18181b;border-radius:0}.live-watch-layout{grid-template-columns:minmax(0,1fr)' + (' minmax(240px,30%)' if embed_chat else '') + '!important}.live-watch-header,.live-desc-box{display:none}.live-watch-layout>.live-chat{display:' + ('flex' if embed_chat else 'none') + '}.live-watch-main{width:100%}button{cursor:pointer}</style>'
        if is_preview:
            embed_style += '<style>html,body{margin:0!important;padding:0!important;width:100%!important;height:100%!important;overflow:hidden!important;background:#000!important}.live-watch-layout,.live-watch-main,.live-video-wrap{margin:0!important;padding:0!important;border:0!important;border-radius:0!important;width:100%!important;height:100%!important;display:block!important;overflow:hidden!important;box-shadow:none!important;background:#000!important}.live-watch-main video{width:100%!important;height:100%!important;aspect-ratio:auto!important;object-fit:cover!important;border-radius:0!important;display:block!important}.live-video-tools,.live-watch-actions,.live-watch-header,.live-desc-box,.live-watch-layout>.live-chat,.live-overlay{display:none!important}</style>'
        embed_resp = HTMLResponse('<!doctype html><html lang="de"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><body>' + body + embed_style + '</body></html>', headers={'Cache-Control': 'no-store', 'Content-Security-Policy': 'frame-ancestors *', 'X-Content-Type-Options': 'nosniff'})
        if guest_id and guest_is_new:
            _attach_live_guest_cookie(embed_resp, request, guest_id)
        return embed_resp
    response = page(stream['title'], body, user['username'] if user else None)
    response.headers['Cache-Control'] = 'no-store'
    if guest_id and guest_is_new:
        _attach_live_guest_cookie(response, request, guest_id)
    return response

@app.post('/studio/live/chat-overlay')
def set_live_chat_overlay(request: Request, enabled: int = Form(1), burned_in: int = Form(-1)):
    user, channel = require_live_channel(request)
    en_val = 1 if int(enabled) else 0
    with database() as db:
        db.execute(
            '''INSERT INTO channel_live_settings(channel_id, chat_overlay_enabled) VALUES (?, ?)
               ON CONFLICT(channel_id) DO UPDATE SET chat_overlay_enabled=excluded.chat_overlay_enabled''',
            (channel['id'], en_val),
        )
        if int(burned_in) in (0, 1):
            db.execute(
                'UPDATE channel_live_settings SET chat_burned_in=? WHERE channel_id=?',
                (int(burned_in), channel['id']),
            )
        row = db.execute(
            'SELECT chat_overlay_enabled, chat_burned_in FROM channel_live_settings WHERE channel_id=?',
            (channel['id'],),
        ).fetchone()
    return JSONResponse(
        {
            'ok': True,
            'chat_overlay_enabled': bool(row['chat_overlay_enabled']) if row else bool(en_val),
            'chat_burned_in': bool(row['chat_burned_in']) if row else False,
        },
        headers={'Cache-Control': 'no-store'},
    )


@app.post('/studio/live/key')
def create_live_key(request: Request):
    user, channel = require_live_channel(request)
    key = secrets.token_urlsafe(32)
    digest = hashlib.sha256(key.encode()).hexdigest()
    with database() as db:
        db.execute('''INSERT INTO channel_live_settings(channel_id,stream_key_hash,enabled) VALUES (?,?,1)
                      ON CONFLICT(channel_id) DO UPDATE SET stream_key_hash=excluded.stream_key_hash,enabled=1''',
                   (channel['id'], digest))
    base = os.environ.get('SAL_VIDEO_WEBRTC_URL', '').strip().rstrip('/')
    parsed_base = urlsplit(base)
    if parsed_base.scheme not in ('http', 'https') or not parsed_base.netloc:
        suite = os.environ.get('SAL_SUITE_URL', 'https://sal-sys.de').strip().rstrip('/')
        parsed_suite = urlsplit(suite)
        if parsed_suite.scheme not in ('http', 'https') or not parsed_suite.netloc:
            suite = 'https://sal-sys.de'
        base = suite + '/media-webrtc'
    whip_url = f'{base}/video-{channel["id"]}/whip'
    if 'application/json' in request.headers.get('accept', ''):
        return JSONResponse({'key': key, 'whip_url': whip_url}, headers={'Cache-Control': 'no-store', 'Referrer-Policy': 'no-referrer'})
    body = f'''<section class="card"><h2>Streamschlüssel · {escape(channel['title'])}</h2>
        <p>Dieser Schlüssel wird nur jetzt angezeigt. Bewahre ihn sicher auf.</p>
        <label>Streamschlüssel<input readonly value="{escape(key, quote=True)}"></label>
        <p>WHIP-Server: <code>{escape(whip_url)}</code></p>
        <p>Verwende den Schlüssel in OBS als WHIP-Bearer-Token. Beende die Übertragung zusätzlich in OBS.</p>
        <a href="{PREFIX}/studio/live">Zurück zum Live-Studio</a></section>'''
    response = page('Streamschlüssel', body, user['username'])
    response.headers['Cache-Control'] = 'no-store'
    response.headers['Referrer-Policy'] = 'no-referrer'
    return response


@app.get('/api/live/{channel_id}/club-token')
def club_live_token(channel_id: int, request: Request):
    from modules.channel_club import club_live_private, club_rights

    user = current(request)
    if not user:
        raise HTTPException(401)
    uid = int(user['id'])
    with database() as db:
        visibility = require_channel_visibility(db, channel_id, user)
        if visibility != 'private' and (not club_live_private(db, channel_id) or (
            'live' not in club_rights(db, channel_id, uid) and channel_role(db, channel_id, uid) not in {'owner', 'admin'}
        )):
            raise HTTPException(403)
    token = jwt.encode({'sub': str(uid), 'channel': channel_id, 'aud': 'sal-video-club-live',
                        'exp': int(time.time()) + 90}, SECRET, algorithm='HS256')
    return JSONResponse({'token': token}, headers={'Cache-Control': 'private, no-store'})


def live_chat_access(channel_id, request):
    from modules.channel_club import club_live_private, club_rights

    with database() as db:
        settings = db.execute('SELECT live_public FROM channel_live_settings WHERE channel_id=?', (channel_id,)).fetchone()
        visibility = require_channel_visibility(db, channel_id, current(request) if request.session.get('uid') else None)
        exclusive = club_live_private(db, channel_id)
    if visibility == 'private':
        return
    if exclusive:
        user = current(request)
        with database() as db:
            uid = int(user['id']) if user else 0
            if uid and ('live' in club_rights(db, channel_id, uid)
                        or channel_role(db, channel_id, uid) in {'owner', 'admin'}):
                return
        raise HTTPException(403)
    if settings and settings['live_public']:
        return
    stage_pid = (request.query_params.get('stage_pid') or '').strip()
    stage_token = (request.query_params.get('stage_token') or '').strip()
    if stage_pid and stage_token:
        from modules.live_stage import verify_stage_token
        if verify_stage_token(stage_token, channel_id, stage_pid):
            return
    _, channel = require_live_channel(request, channel_id=int(channel_id))
    if int(channel['id']) != int(channel_id):
        raise HTTPException(404)


def _touch_and_list_live_viewers(db, channel_id: int, request: Request, viewer, guest_id: str, guest_name: str, *, track: bool = True):
    now = int(time.time())
    cutoff = now - 30
    db.execute('DELETE FROM live_stream_viewers WHERE channel_id=? AND last_seen<?', (channel_id, cutoff))
    if track:
        stage_pid = (request.query_params.get('stage_pid') or '').strip()
        role = 'stage' if stage_pid else 'viewer'
        if viewer:
            ch = active_channel(request, viewer)
            v_key = f'u:{viewer["id"]}:c:{ch["id"]}' if ch else f'u:{viewer["id"]}'
            d_name = (ch['title'] if ch and ch['title'] else viewer['username']) or 'Nutzer'
            db.execute(
                '''INSERT INTO live_stream_viewers(channel_id,viewer_key,user_id,guest_id,display_name,role,last_seen)
                   VALUES (?,?,?,?,?,?,?)
                   ON CONFLICT(channel_id,viewer_key) DO UPDATE SET display_name=excluded.display_name,role=excluded.role,last_seen=excluded.last_seen''',
                (channel_id, v_key, viewer['id'], '', d_name, role, now),
            )
            _record_live_session_view(db, channel_id, f'u:{viewer["id"]}')
        elif guest_id:
            v_key = f'g:{guest_id}'
            d_name = guest_name or 'Gast'
            db.execute(
                '''INSERT INTO live_stream_viewers(channel_id,viewer_key,user_id,guest_id,display_name,role,last_seen)
                   VALUES (?,?,?,?,?,?,?)
                   ON CONFLICT(channel_id,viewer_key) DO UPDATE SET display_name=excluded.display_name,role=excluded.role,last_seen=excluded.last_seen''',
                (channel_id, v_key, 0, guest_id, d_name, role, now),
            )
            _record_live_session_view(db, channel_id, v_key)
        elif stage_pid:
            v_key = f's:{stage_pid[:48]}'
            db.execute(
                '''INSERT INTO live_stream_viewers(channel_id,viewer_key,user_id,guest_id,display_name,role,last_seen)
                   VALUES (?,?,?,?,?,?,?)
                   ON CONFLICT(channel_id,viewer_key) DO UPDATE SET role=excluded.role,last_seen=excluded.last_seen''',
                (channel_id, v_key, 0, '', 'Live-Gast', 'stage', now),
            )
    rows = db.execute(
        '''SELECT v.viewer_key, v.user_id, v.guest_id, v.role,
                  COALESCE(NULLIF(g.display_name,''), NULLIF(v.display_name,''), NULLIF(u.username,''), 'Gast') AS name,
                  COALESCE(u.is_vip,0) AS is_vip, COALESCE(u.is_premium,0) AS is_premium
           FROM live_stream_viewers v
           LEFT JOIN users u ON u.id=v.user_id AND v.user_id>0
           LEFT JOIN live_chat_guests g ON g.id=v.guest_id AND v.guest_id<>''
           WHERE v.channel_id=? AND v.last_seen>=?
           ORDER BY CASE WHEN v.role='stage' THEN 0 WHEN v.user_id>0 THEN 1 ELSE 2 END,
                    LOWER(COALESCE(NULLIF(g.display_name,''), NULLIF(v.display_name,''), NULLIF(u.username,''), 'Gast')) ASC''',
        (channel_id, cutoff),
    ).fetchall()
    total = len(rows)
    viewers = []
    from modules.account_security import resolve_user_display_badge
    badge_cache_v = {}
    for r in rows[:200]:
        uid_v = int(r['user_id'] or 0)
        if uid_v > 0:
            if uid_v not in badge_cache_v:
                b = resolve_user_display_badge(db, uid_v, context_channel_id=channel_id)
                badge_cache_v[uid_v] = b['label'] if b else ''
            badge = badge_cache_v[uid_v]
        else:
            badge = ''
        viewers.append(
            {
                'name': r['name'],
                'is_guest': bool(r['guest_id'] or r['user_id'] == 0),
                'private_peer': live_private_chat.peer_key(SECRET,channel_id,uid_v,
                    r['viewer_key'].split(':c:')[-1] if ':c:' in r['viewer_key'] else 0,r['guest_id'])
                    if not ((viewer and uid_v == viewer['id']) or (guest_id and guest_id == r['guest_id'])) else '',
                'is_stage': r['role'] == 'stage',
                'badge': badge,
            }
        )
    return total, viewers


@app.get('/api/live/{channel_id}/viewers')
def live_viewers_read(channel_id: int, request: Request):
    live_chat_access(channel_id, request)
    viewer = current(request)
    guest_id, guest_name, _ = ('', '', False) if viewer else _get_or_create_live_guest(request, create=False)
    track = request.query_params.get('studio') != '1' and request.query_params.get('passive') != '1'
    with database() as db:
        total, viewers = _touch_and_list_live_viewers(db, channel_id, request, viewer, guest_id, guest_name, track=track)
        live_views, live_likes = _get_live_session_metrics(db, channel_id)
    return JSONResponse({'viewer_count': total, 'viewers': viewers, 'live_views': live_views, 'live_likes': live_likes}, headers={'Cache-Control': 'no-store'})


@app.post('/api/live/{channel_id}/like')
def live_stream_send_heart(channel_id: int, request: Request, count: int = Form(1)):
    live_chat_access(channel_id, request)
    inc = max(1, min(15, int(count or 1)))
    with database() as db:
        _ensure_live_session_id(db, channel_id)
        db.execute(
            'UPDATE channel_live_settings SET live_likes_count = COALESCE(live_likes_count, 0) + ? WHERE channel_id=?',
            (inc, int(channel_id)),
        )
        live_views, live_likes = _get_live_session_metrics(db, channel_id)
    return JSONResponse({'ok': True, 'live_likes': live_likes, 'live_views': live_views}, headers={'Cache-Control': 'no-store'})


@app.post('/api/live/{channel_id}/viewers/leave')
def live_viewers_leave(channel_id: int, request: Request):
    viewer = current(request)
    guest_id = '' if viewer else _verify_guest_cookie(request.cookies.get('sal_live_guest', ''))
    stage_pid = (request.query_params.get('stage_pid') or '').strip()
    if viewer:
        ch = active_channel(request, viewer)
        v_key = f'u:{viewer["id"]}:c:{ch["id"]}' if ch else f'u:{viewer["id"]}'
    else:
        v_key = f'g:{guest_id}' if guest_id else (f's:{stage_pid[:48]}' if stage_pid else '')
    if v_key:
        with database() as db:
            db.execute('DELETE FROM live_stream_viewers WHERE channel_id=? AND viewer_key=?', (channel_id, v_key))
    return JSONResponse({'ok': True}, headers={'Cache-Control': 'no-store'})


@app.get('/api/live/{channel_id}/chat')
def live_chat_read(channel_id: int, request: Request):
    live_chat_access(channel_id, request)
    viewer = current(request)
    guest_id, guest_name, guest_is_new = ('', '', False)
    if not viewer:
        guest_id, guest_name, guest_is_new = _get_or_create_live_guest(request, create=True)
    track_viewer = request.query_params.get('studio') != '1' and request.query_params.get('overlay') != '1'
    my_chat_muted = False
    my_chat_mute_message = ''
    with database() as db:
        viewer_mod = _active_live_moderation(db, int(channel_id), int(viewer['id']) if viewer else 0, guest_id)
        if viewer_mod:
            if viewer_mod['action'] == 'stream_ban':
                raise HTTPException(403, viewer_mod['message'])
            my_chat_muted = True
            my_chat_mute_message = viewer_mod['message']
        live_ov_row = db.execute('SELECT chat_overlay_enabled, chat_burned_in, live_views_count, live_likes_count FROM channel_live_settings WHERE channel_id=?', (channel_id,)).fetchone()
        chat_overlay_enabled = bool(live_ov_row['chat_overlay_enabled']) if live_ov_row is not None else True
        chat_burned_in = bool(live_ov_row['chat_burned_in']) if live_ov_row is not None else False
        viewer_count, viewers_list = _touch_and_list_live_viewers(db, channel_id, request, viewer, guest_id, guest_name, track=track_viewer)
        live_views_now, live_likes_now = _get_live_session_metrics(db, channel_id)
        recent_gift_rows = db.execute(
            '''SELECT id, sender_name, gift_emoji, gift_name, coins_cents, message, created_at
               FROM live_gift_events WHERE channel_id=? AND created_at>=? ORDER BY id ASC LIMIT 10''',
            (channel_id, int(time.time()) - 45),
        ).fetchall()
        recent_gifts = [dict(gr) for gr in recent_gift_rows]
        rows = db.execute('''SELECT c.id,c.user_id,c.guest_id,c.body,c.created_at,c.media_name,c.media_kind,
           COALESCE(NULLIF(c.source_platform,''),'sal') AS source_platform,
           COALESCE(c.source_avatar_url,'') AS source_avatar_url,
           COALESCE(NULLIF(ch.title,''), NULLIF(u.username,''), NULLIF(g.display_name,''), NULLIF(c.guest_name,''), 'Gast') AS username,
           ch.id AS author_channel_id,ch.avatar,COALESCE(u.is_premium,0) AS is_premium,COALESCE(u.is_vip,0) AS is_vip,
           CASE WHEN ch.id IS NOT NULL AND (EXISTS(SELECT 1 FROM music_artist_channels m WHERE m.channel_id=ch.id) OR EXISTS(SELECT 1 FROM agency_artist_channels a WHERE a.channel_id=ch.id)) THEN 1 ELSE 0 END AS is_artist
           FROM channel_live_chat c
           LEFT JOIN users u ON u.id=c.user_id AND c.user_id>0
           LEFT JOIN channels ch ON ch.id=c.author_channel_id
           LEFT JOIN live_chat_guests g ON g.id=c.guest_id AND c.guest_id<>''
           WHERE c.channel_id=? ORDER BY c.id DESC LIMIT 100''', (channel_id,)).fetchall()
    messages = [dict(row) for row in reversed(rows)]
    for author_id in list(dict.fromkeys(row['author_channel_id'] for row in messages if row['author_channel_id']))[:10]:
        cached = live_label_cache.get(author_id)
        if not cached or cached[0] < time.monotonic():
            try:
                result = music_label_data(f'/api/agency/v1/public-labels?video_channel_id={author_id}')
                live_label_cache[author_id] = (time.monotonic() + 120, bool(result))
            except HTTPException:
                live_label_cache[author_id] = (time.monotonic() + 30, False)
    my_invite_url = ''
    now = int(time.time())
    viewer_ch = active_channel(request, viewer) if viewer else None
    viewer_cid = int(viewer_ch['id']) if viewer_ch else 0
    if viewer:
        with database() as db:
            inv = db.execute('''SELECT i.id FROM channel_guest_invites i
                JOIN channel_guest_rooms r ON r.channel_id=i.channel_id AND r.room_id=i.room_id
                WHERE i.channel_id=? AND i.user_id=?
                  AND (i.target_channel_id=? OR (i.target_channel_id=0 AND ?<>i.channel_id))
                  AND i.expires>? AND r.expires>?
                ORDER BY CASE WHEN i.target_channel_id=? THEN 0 ELSE 1 END, i.expires DESC LIMIT 1''',
                (channel_id, viewer['id'], viewer_cid, viewer_cid, now, now, viewer_cid)).fetchone()
        if inv:
            my_invite_url = f'{PREFIX}/live/guest-invitation/{inv["id"]}'
    elif guest_id:
        with database() as db:
            inv = db.execute('''SELECT i.id FROM channel_guest_invites i
                JOIN channel_guest_rooms r ON r.channel_id=i.channel_id AND r.room_id=i.room_id
                WHERE i.channel_id=? AND i.guest_id=? AND i.guest_id<>'' AND i.expires>? AND r.expires>?
                ORDER BY i.expires DESC LIMIT 1''', (channel_id, guest_id, now, now)).fetchone()
        if inv:
            my_invite_url = f'{PREFIX}/live/guest-invitation/{inv["id"]}'
    from modules.account_security import resolve_user_display_badge
    is_platform_admin = bool(viewer and not request.session.get('impersonator_id') and (viewer['is_admin'] or request.session.get('admin_until', 0) > time.time()))
    chat_badge_map = {}
    channel_owner_uid = 0
    mod_role_map = {}
    viewer_role = None
    with database() as db:
        ch_owner_row = db.execute('SELECT user_id FROM channels WHERE id=?', (channel_id,)).fetchone()
        if ch_owner_row:
            channel_owner_uid = int(ch_owner_row['user_id'] or 0)
        if viewer:
            viewer_role = channel_role(db, int(channel_id), int(viewer['id']))
        for mr in db.execute("SELECT user_id, role FROM channel_members WHERE channel_id=? AND role IN ('admin','moderator')", (channel_id,)).fetchall():
            mod_role_map[int(mr['user_id'])] = mr['role']
        for pair in {(int(r['user_id']), int(r['author_channel_id'] or 0)) for r in messages if r['user_id'] and int(r['user_id']) > 0}:
            uid_c, ach_c = pair
            b = resolve_user_display_badge(db, uid_c, context_channel_id=channel_id, author_channel_id=(ach_c or None))
            chat_badge_map[pair] = b['label'] if b else ''
    can_moderate = bool(is_platform_admin or viewer_role in {'owner', 'admin', 'moderator'})
    can_manage_mods = bool(is_platform_admin or viewer_role in {'owner', 'admin'})
    for row in messages:
        uid_c = int(row['user_id'] or 0)
        ach_c = int(row['author_channel_id'] or 0)
        row['is_guest'] = bool(row['guest_id']) and row['source_platform'] == 'sal'
        row['is_self'] = bool(
            row['source_platform'] == 'sal' and (
                (viewer and row['user_id'] == viewer['id'] and (not viewer_cid or not row['author_channel_id'] or int(row['author_channel_id']) == viewer_cid))
                or (not viewer and guest_id and row['guest_id'] == guest_id)
            )
        )
        author_role = ''
        if uid_c > 0 and row['source_platform'] == 'sal':
            if uid_c == channel_owner_uid:
                author_role = 'owner'
            elif uid_c in mod_role_map:
                author_role = mod_role_map[uid_c]
        row['author_role'] = author_role
        row['author_is_mod'] = author_role in {'moderator', 'admin'}
        row['can_promote_mod'] = bool(can_manage_mods and row['source_platform'] == 'sal' and uid_c > 0 and uid_c != channel_owner_uid)
        row['can_be_moderated'] = bool(
            can_moderate
            and row['source_platform'] == 'sal'
            and not row['is_self']
            and uid_c != channel_owner_uid
            and (can_manage_mods or author_role not in {'owner', 'admin', 'moderator'})
        )
        if uid_c > 0 and row['source_platform'] == 'sal':
            row['display_badge'] = chat_badge_map.get((uid_c, ach_c), '')
            row['display_badge_explicit'] = True
        else:
            row['display_badge'] = ''
            row['display_badge_explicit'] = False
        del row['user_id']
        row['private_peer'] = live_private_chat.peer_key(SECRET, channel_id, uid_c, row['author_channel_id'], row['guest_id']) if row['source_platform'] == 'sal' and not row['is_self'] else ''
        del row['guest_id']
        row['is_label'] = live_label_cache.get(row['author_channel_id'], (0, False))[1]
        row['media_url'] = f'{PREFIX}/api/live/{channel_id}/chat/media/{row["id"]}' if row['media_name'] else ''
        del row['media_name']
    inbox = []
    if request.query_params.get("overlay") != "1":
        uid = int(viewer["id"]) if viewer else 0
        mine = live_private_chat.peer_key(SECRET, channel_id, uid, viewer_cid, guest_id)
        avatar = f"/channels/{viewer_cid}/avatar" if viewer_ch and viewer_ch["avatar"] else ""
        with database() as db:
            inbox = live_private_chat.presence(db, channel_id, mine, uid,
                viewer_ch["title"] if viewer_ch else viewer["username"] if viewer else guest_name, avatar)
    resp = JSONResponse(
        {
            'messages': messages,
            'private_inbox': inbox,
            'my_invite_url': my_invite_url,
            'viewer_is_guest': not bool(viewer),
            'guest_name': guest_name if not viewer else '',
            'viewer_count': viewer_count,
            'viewers': viewers_list,
            'live_views': live_views_now,
            'live_likes': live_likes_now,
            'recent_gifts': recent_gifts,
            'chat_overlay_enabled': chat_overlay_enabled,
            'chat_burned_in': chat_burned_in,
            'my_chat_muted': my_chat_muted,
            'my_chat_mute_message': my_chat_mute_message,
            'can_moderate': can_moderate,
            'can_manage_mods': can_manage_mods,
        },
        headers={'Cache-Control': 'no-store'},
    )
    if guest_id and guest_is_new:
        _attach_live_guest_cookie(resp, request, guest_id)
    return resp


@app.post('/api/live/{channel_id}/chat/guest-name')
def live_chat_guest_rename(channel_id: int, request: Request, name: str = Form('')):
    live_chat_access(channel_id, request)
    if current(request):
        raise HTTPException(400, 'Angemeldete Konten nutzen ihren Kanalnamen.')
    guest_id, current_name, _ = _get_or_create_live_guest(request, create=True)
    clean_name = _sanitize_guest_name(name, current_name)
    now = int(time.time())
    with database() as db:
        db.execute(
            'INSERT INTO live_chat_guests(id,display_name,updated_at) VALUES (?,?,?) '
            'ON CONFLICT(id) DO UPDATE SET display_name=excluded.display_name, updated_at=excluded.updated_at',
            (guest_id, clean_name, now),
        )
        db.execute('UPDATE channel_live_chat SET guest_name=? WHERE guest_id=?', (clean_name, guest_id))
    resp = JSONResponse({'ok': True, 'guest_name': clean_name}, headers={'Cache-Control': 'no-store'})
    _attach_live_guest_cookie(resp, request, guest_id)
    return resp


@app.post('/api/live/{channel_id}/chat')
def live_chat_send(channel_id: int, request: Request, body: str = Form(''), guest_name: str = Form(''), media: UploadFile | None = File(None)):
    live_chat_access(channel_id, request)
    user = current(request)
    body = body.strip()
    if len(body) > 500 or (not body and not (media and media.filename)):
        raise HTTPException(422, 'Bitte eine Nachricht mit höchstens 500 Zeichen eingeben.')
    media_name, media_kind = '', ''
    if media and media.filename:
        if not user:
            raise HTTPException(403, 'Dateianhänge im Chat sind nur für angemeldete Konten verfügbar.')
        content = media.file.read(20 * 1024 * 1024 + 1)
        if len(content) > 20 * 1024 * 1024:
            raise HTTPException(413, 'Die Datei darf höchstens 20 MiB groß sein.')
        from io import BytesIO
        if media.content_type in {'image/jpeg', 'image/png', 'image/webp'}:
            try:
                with Image.open(BytesIO(content)) as picture:
                    if picture.width * picture.height > 16_000_000 or getattr(picture, 'n_frames', 1) != 1:
                        raise ValueError()
                    image = picture.convert('RGB')
                    image.thumbnail((2048, 2048))
                    output = BytesIO()
                    image.save(output, 'JPEG', quality=85)
                    content = output.getvalue()
                media_name, media_kind = secrets.token_hex(16) + '.jpg', 'image'
            except (UnidentifiedImageError, Image.DecompressionBombError, OSError, ValueError):
                raise HTTPException(422, 'Ungültiges oder zu großes Bild.')
        elif media.content_type == 'video/mp4' and len(content) > 12 and content[4:8] == b'ftyp':
            media_name, media_kind = secrets.token_hex(16) + '.mp4', 'video'
        elif media.content_type == 'video/webm' and content.startswith(b'\x1a\x45\xdf\xa3'):
            media_name, media_kind = secrets.token_hex(16) + '.webm', 'video'
        else:
            raise HTTPException(422, 'Bitte JPG, PNG, WebP, MP4 oder WebM auswählen.')
        folder = DATA / 'live-chat'
        folder.mkdir(exist_ok=True)
        (folder / media_name).write_bytes(content)
    if user:
        with database() as db:
            mod_send = _active_live_moderation(db, int(channel_id), int(user['id']), '')
            if mod_send:
                raise HTTPException(403, mod_send['message'])
            channel = active_channel(request, user)
            db.execute(
                'INSERT INTO channel_live_chat(channel_id,user_id,body,author_channel_id,media_name,media_kind,guest_id,guest_name) VALUES (?,?,?,?,?,?,?,?)',
                (channel_id, user['id'], body, channel['id'] if channel else None, media_name, media_kind, '', ''),
            )
        return JSONResponse({'ok': True})
    guest_id, current_name, _ = _get_or_create_live_guest(request, create=True)
    with database() as db:
        mod_send_g = _active_live_moderation(db, int(channel_id), 0, guest_id)
        if mod_send_g:
            raise HTTPException(403, mod_send_g['message'])
    final_name = _sanitize_guest_name(guest_name, current_name) if guest_name.strip() else current_name
    now = int(time.time())
    with database() as db:
        if final_name != current_name:
            db.execute(
                'INSERT INTO live_chat_guests(id,display_name,updated_at) VALUES (?,?,?) '
                'ON CONFLICT(id) DO UPDATE SET display_name=excluded.display_name, updated_at=excluded.updated_at',
                (guest_id, final_name, now),
            )
            db.execute('UPDATE channel_live_chat SET guest_name=? WHERE guest_id=?', (final_name, guest_id))
        db.execute(
            'INSERT INTO channel_live_chat(channel_id,user_id,body,author_channel_id,media_name,media_kind,guest_id,guest_name) VALUES (?,?,?,?,?,?,?,?)',
            (channel_id, 0, body, None, '', '', guest_id, final_name),
        )
    resp = JSONResponse({'ok': True, 'guest_name': final_name}, headers={'Cache-Control': 'no-store'})
    _attach_live_guest_cookie(resp, request, guest_id)
    return resp


@app.get('/api/live/{channel_id}/chat/media/{message_id}')
def live_chat_media(channel_id: int, message_id: int, request: Request):
    live_chat_access(channel_id, request)
    with database() as db:
        row = db.execute('SELECT media_name FROM channel_live_chat WHERE id=? AND channel_id=?', (message_id, channel_id)).fetchone()
    if not row or not re.fullmatch(r'[a-f0-9]{32}\.(jpg|mp4|webm)', row['media_name']):
        raise HTTPException(404)
    path = DATA / 'live-chat' / row['media_name']
    if not path.is_file():
        raise HTTPException(404)
    content_type = {'.jpg': 'image/jpeg', '.mp4': 'video/mp4', '.webm': 'video/webm'}[path.suffix]
    return FileResponse(path, media_type=content_type, headers={'X-Content-Type-Options': 'nosniff', 'Content-Security-Policy': "default-src 'none'; sandbox", 'Cache-Control': 'private, no-store'})


@app.get('/live/{channel_id}/chat/embed')
def live_chat_embed(channel_id: int, request: Request):
    with database() as db:
        visible = db.execute('SELECT live_public FROM channel_live_settings WHERE channel_id=?', (channel_id,)).fetchone()
    if not visible or not visible['live_public']:
        raise HTTPException(404)
    content = f'''<!doctype html><html lang="de"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><style>body{{margin:0;background:#171717;color:white;font:14px system-ui}}section{{padding:14px}}[data-live-chat-list]{{overflow:auto;max-height:90vh}}p{{overflow-wrap:anywhere}}</style><section data-live-chat data-channel-id="{channel_id}"><h3>Live-Chat</h3><div data-live-chat-list></div><p data-live-chat-status></p></section><script src="{PREFIX}/live-studio.js" defer></script></html>'''
    return HTMLResponse(content, headers={'Cache-Control': 'no-store', 'Content-Security-Policy': "frame-ancestors *", 'X-Content-Type-Options': 'nosniff'})


@app.post('/internal/live/authorize')
async def authorize_live_publish(request: Request):
    secret = os.getenv('SAL_MEDIA_AUTH_KEY', '')
    if not secret or not hmac.compare_digest(request.headers.get('authorization', ''), 'Bearer ' + secret):
        logger.warning('Live-Schlüsselprüfung: interne Authentifizierung fehlgeschlagen')
        raise HTTPException(403)
    try:
        data = await request.json()
        path, token, action = data.get('path', ''), data.get('token', ''), data.get('action', 'publish')
        if not isinstance(path, str) or not isinstance(token, str) or len(token) > 2048:
            raise ValueError()
        match = re.fullmatch(r'video-([1-9][0-9]{0,17})', path)
        if not match or action not in ('read', 'publish', 'restream') or (action == 'publish' and not token):
            raise ValueError()
        from modules.channel_club import club_live_private, club_rights
        cid = int(match.group(1))
        with database() as db:
            settings = db.execute('SELECT s.stream_key_hash,s.live_public,c.user_id,c.channel_visibility FROM channel_live_settings s JOIN channels c ON c.id=s.channel_id WHERE s.channel_id=? AND s.enabled=1', (cid,)).fetchone()
            channel = settings or db.execute('SELECT user_id, channel_visibility FROM channels WHERE id=?', (cid,)).fetchone()
            private = channel and channel['channel_visibility'] == 'private'
            exclusive = private or club_live_private(db, cid)
            if action == 'restream' and not exclusive:
                return JSONResponse({'authorized': True})
            if settings and action == 'read' and settings['live_public']:
                if not exclusive:
                    return JSONResponse({'authorized': True})
                try:
                    claims = jwt.decode(token, SECRET, algorithms=['HS256'], audience='sal-video-club-live',
                                        options={'require': ['sub', 'channel', 'exp']})
                    uid = int(claims['sub'])
                    if claims['channel'] == cid and db.execute("SELECT 1 FROM users WHERE id=? AND status='active'", (uid,)).fetchone() and (
                        uid == channel['user_id'] or (not private and (
                            'live' in club_rights(db, cid, uid) or channel_role(db, cid, uid) == 'admin'
                        ))
                    ):
                        return JSONResponse({'authorized': True})
                except (jwt.PyJWTError, ValueError, TypeError):
                    pass
        webcam_authorized = False
        if settings and action == 'publish':
            try:
                claims = jwt.decode(token, SECRET, algorithms=['HS256'], audience='sal-video-webcam', options={'require': ['sub', 'iat', 'exp', 'jti']})
                webcam_authorized = hmac.compare_digest(claims['sub'], match.group(1))
            except (jwt.PyJWTError, TypeError):
                pass
        if settings and action == 'publish' and (webcam_authorized or hmac.compare_digest(settings['stream_key_hash'], hashlib.sha256(token.encode()).hexdigest())):
            result = {'authorized': True}
            if action == 'publish':
                from modules.packages import get_livestream_quota_status, record_livestream_heartbeat
                with database() as db:
                    q = get_livestream_quota_status(db, int(settings['user_id']))
                    if not q['allowed']:
                        logger.warning('Live-Kontingent/Zeitfenster für Kanal %s abgelehnt: %s', match.group(1), q['reason'])
                        raise HTTPException(403, q['reason'])
                    if q.get('free_window_ends_at'):
                        result['expireAt'] = datetime.fromtimestamp(q['free_window_ends_at'], timezone.utc).isoformat()
                    record_livestream_heartbeat(db, int(settings['user_id']), int(match.group(1)), stop=False)
            return JSONResponse(result)
        if action == 'publish':
            logger.warning('Live-Schlüsselprüfung für Kanal %s abgelehnt: %s', match.group(1), 'Schlüssel stimmt nicht' if settings else 'kein aktiver Streamschlüssel vorhanden')
    except (ValueError, TypeError, AttributeError):
        pass
    raise HTTPException(401)


def require_channel_role(channel, roles):
    if not channel or channel['access_role'] not in roles:
        raise HTTPException(403, 'Für diese Aktion fehlen die Kanalrechte.')

def channel_role(db, channel_id, user_id):
    row = db.execute('''SELECT CASE WHEN c.user_id=? THEN 'owner' ELSE m.role END AS role
                        FROM channels c LEFT JOIN channel_members m ON m.channel_id=c.id AND m.user_id=?
                        WHERE c.id=?''', (user_id, user_id, channel_id)).fetchone()
    return row['role'] if row else None

def migrate_channel_subscriptions(db, user, selected):
    if not selected or selected['user_id'] != user['id']:
        return
    if not db.execute('SELECT 1 FROM channel_subscriptions WHERE user_id=? LIMIT 1', (user['id'],)).fetchone():
        return
    db.execute('''INSERT OR IGNORE INTO channel_profile_subscriptions(channel_id,subscriber_channel_id)
                  SELECT channel_id,? FROM channel_subscriptions WHERE user_id=? AND channel_id<>?''',
               (selected['id'], user['id'], selected['id']))
    db.execute('DELETE FROM channel_subscriptions WHERE user_id=?', (user['id'],))

@app.get('/api/channels')
def channel_choices(request: Request):
    user = current(request)
    if not user:
        raise HTTPException(401)
    selected = active_channel(request, user)
    with database() as db:
        prof_ch = ensure_user_profile_channel(db, int(user['id']))
        prof_cid = int(prof_ch['id']) if prof_ch else 0
        rows = db.execute('''SELECT c.id,c.name,c.title,c.avatar,music.artist_id AS music_artist_id FROM channels c
                             LEFT JOIN channel_members m ON m.channel_id=c.id AND m.user_id=?
                             LEFT JOIN music_artist_channels music ON music.channel_id=c.id
                             WHERE c.user_id=? OR m.user_id=?
                             ORDER BY CASE WHEN c.id=? THEN 0 ELSE 1 END, c.id''', (user['id'], user['id'], user['id'], prof_cid)).fetchall()
    profiles = {entry.get('id'): entry for entry in music_artist_topics()} if any(row['music_artist_id'] for row in rows) else {}
    channels = []
    for row in rows:
        channel = dict(row)
        channel['is_profile_channel'] = bool(prof_cid and int(channel['id']) == prof_cid)
        music_image = profiles.get(channel['music_artist_id'], {}).get('profile_image_filename', '')
        if isinstance(music_image, str) and re.fullmatch(r'[0-9a-f]{32}\.webp', music_image):
            channel['avatar_url'] = '/SALMusic/media/' + music_image
        elif channel['avatar']:
            channel['avatar_url'] = f'{PREFIX}/channels/{channel["id"]}/avatar'
        else:
            channel['avatar_url'] = ''
        channels.append(channel)
    return JSONResponse({'selected': selected['id'] if selected else None, 'profile_channel_id': prof_cid or None, 'channels': channels}, headers={'Cache-Control': 'no-store'})

def linked_label_request(request: Request, method='GET', payload=None):
    user = current(request)
    if not user:
        raise HTTPException(401, 'Bitte anmelden.')
    with database() as db:
        link = db.execute('SELECT agency_user_id FROM agency_accounts WHERE video_user_id=?', (user['id'],)).fetchone()
    if not link:
        raise HTTPException(403, 'Bitte mit deinem verknüpften SAL-Suite-Konto anmelden.')
    base = os.environ.get('SAL_MUSIC_API_URL', '').strip().rstrip('/')
    key = os.environ.get('SAL_MUSIC_API_KEY', '').strip()
    parts = urlsplit(base)
    if not key or parts.scheme not in {'http','https'} or not parts.hostname or parts.username or parts.password or parts.query or parts.fragment:
        raise HTTPException(503, 'Die Verbindung zu SAL Music ist noch nicht eingerichtet.')
    try:
        with httpx.Client(timeout=8, trust_env=False, follow_redirects=False) as client:
            response = client.request(method, base + '/api/agency/v1/labels/by-user/' + str(link['agency_user_id']), headers={'Authorization':'Bearer ' + key}, json=payload)
        if response.status_code in {401, 403}:
            raise HTTPException(502, 'SAL Music lehnt den API-Schlüssel ab. Bitte setup-music-connection.py ausführen und beide Dienste neu erstellen.')
        if response.status_code == 404:
            raise HTTPException(404, 'Diesem Suite-Konto ist in SAL Music noch kein Label zugeordnet.')
        if response.status_code != 200:
            raise HTTPException(502, 'SAL Music hat die Anfrage mit HTTP ' + str(response.status_code) + ' beantwortet. Bitte die Logs von SAL Music prüfen.')
        return response.json()
    except (httpx.HTTPError, ValueError):
        raise HTTPException(502, 'SAL Music ist nicht erreichbar.')

@app.get('/label')
def label_control_panel(request: Request):
    user = current(request)
    if not user:
        return RedirectResponse(PREFIX + '/login', status_code=303)
    try:
        label = linked_label_request(request)
    except HTTPException as exc:
        return page('Label CP', '<div class="card"><p>' + escape(str(exc.detail)) + '</p>' + ('<p>Ein Administrator kann das Label in SAL Music dem verknüpften Music-Konto zuweisen.</p>' if exc.status_code == 404 else '') + '</div>', user['username'])
    artists = ''.join('<li>' + escape(str(artist['name'])) + '</li>' for artist in label.get('artists', []))
    tracks = ''.join('<li>' + escape(str(track['title'])) + '</li>' for track in label.get('tracks', []))
    body = f'''<div class="card"><p>Dieses Label wird direkt in SAL Music verwaltet. Änderungen gelten auf beiden Seiten.</p><form method="post" action="{PREFIX}/label"><label>Labelname<input name="name" maxlength="150" required value="{escape(label['name'], quote=True)}"></label><label>Beschreibung<textarea name="description" maxlength="12000">{escape(label.get('description', ''))}</textarea></label><label>Website<input type="url" name="website_url" maxlength="500" value="{escape(label.get('website_url', ''), quote=True)}"></label><button>Label speichern</button></form></div><div class="card"><h2>Künstler</h2><ul>{artists or '<li>Keine Künstler zugeordnet.</li>'}</ul><h2>Titel</h2><ul>{tracks or '<li>Keine Titel vorhanden.</li>'}</ul><a class="button" href="/SALMusic/cp/label">Label in SAL Music öffnen</a></div>'''
    return page('Label CP', body, user['username'])

@app.post('/label')
def save_label_profile(request: Request, name: str = Form(...), description: str = Form(''), website_url: str = Form('')):
    if not 1 <= len(name.strip()) <= 150 or len(description) > 12000 or len(website_url) > 500:
        raise HTTPException(422, 'Ungültige Labeldaten.')
    linked_label_request(request, 'PUT', {'name':name, 'description':description, 'website_url':website_url})
    return RedirectResponse(PREFIX + '/label', status_code=303)

@app.get('/internal/agency/overview')
def agency_overview(request: Request):
    try:
        token = request.headers.get('authorization', '').removeprefix('Bearer ')
        jwt.decode(token, os.environ['SAL_VIDEO_SSO_SECRET'], algorithms=['HS256'], issuer='sal-agency', audience='sal-videos-admin', options={'require':['exp']})
    except jwt.InvalidTokenError:
        raise HTTPException(403)
    with database() as db:
        users = [dict(row) for row in db.execute('''SELECT u.id,u.username,u.email,u.status,u.is_admin,u.is_premium,u.is_vip,
            (SELECT count(*) FROM channels c WHERE c.user_id=u.id) AS channel_count
            FROM users u ORDER BY u.username''')]
        settings = {row['key']: row['value'] for row in db.execute('SELECT key,value FROM video_settings')}
        groups = [dict(row) for row in db.execute('SELECT id,name,description FROM video_groups ORDER BY name')]
        channels = [dict(row) for row in db.execute('''SELECT channels.id,channels.name,channels.title,channels.description,channels.about,channels.channel_visibility,users.username,agency_artist_channels.artist_id,
            (SELECT count(*) FROM videos v WHERE v.channel_id=channels.id) AS video_count
            FROM channels JOIN users ON users.id=channels.user_id
            LEFT JOIN agency_artist_channels ON agency_artist_channels.channel_id=channels.id
            ORDER BY channels.title''')]
        videos = [dict(row) for row in db.execute('''SELECT v.id,v.title,v.description,v.visibility,v.channel_id,v.created_at,c.title AS channel_title,u.username
            FROM videos v JOIN channels c ON c.id=v.channel_id JOIN users u ON u.id=c.user_id
            ORDER BY v.created_at DESC, v.id DESC LIMIT 300''')]
    return JSONResponse({'users':users, 'settings':settings, 'groups':groups, 'channels':channels, 'videos':videos}, headers={'Cache-Control':'no-store'})


@app.post('/internal/agency/channels/{channel_id}')
async def agency_update_channel(channel_id: int, request: Request):
    try:
        token = request.headers.get('authorization', '').removeprefix('Bearer ')
        jwt.decode(token, os.environ['SAL_VIDEO_SSO_SECRET'], algorithms=['HS256'], issuer='sal-agency', audience='sal-videos-admin', options={'require':['exp']})
    except jwt.InvalidTokenError:
        raise HTTPException(403)
    form = await request.form()
    action = str(form.get('action') or 'save').strip()
    if action == 'delete':
        with database() as db:
            channel = db.execute('SELECT id,avatar,banner,watermark FROM channels WHERE id=?', (channel_id,)).fetchone()
            if not channel:
                raise HTTPException(404)
            videos = db.execute('SELECT id,filename FROM videos WHERE channel_id=?', (channel_id,)).fetchall()
            db.execute('DELETE FROM playlist_videos WHERE playlist_id IN (SELECT id FROM playlists WHERE channel_id=?) OR video_id IN (SELECT id FROM videos WHERE channel_id=?)', (channel_id, channel_id))
            db.execute('DELETE FROM playlists WHERE channel_id=?', (channel_id,))
            db.execute('DELETE FROM comment_reactions WHERE comment_id IN (SELECT id FROM video_comments WHERE video_id IN (SELECT id FROM videos WHERE channel_id=?))', (channel_id,))
            db.execute('DELETE FROM video_comments WHERE video_id IN (SELECT id FROM videos WHERE channel_id=?)', (channel_id,))
            db.execute('DELETE FROM video_reactions WHERE video_id IN (SELECT id FROM videos WHERE channel_id=?)', (channel_id,))
            db.execute('DELETE FROM video_views WHERE video_id IN (SELECT id FROM videos WHERE channel_id=?)', (channel_id,))
            db.execute('DELETE FROM content_reports WHERE channel_id=? OR video_id IN (SELECT id FROM videos WHERE channel_id=?)', (channel_id, channel_id))
            db.execute('DELETE FROM videos WHERE channel_id=?', (channel_id,))
            db.execute('DELETE FROM channel_links WHERE channel_id=?', (channel_id,))
            db.execute('DELETE FROM channel_subscriptions WHERE channel_id=?', (channel_id,))
            db.execute('DELETE FROM channel_profile_subscriptions WHERE channel_id=? OR subscriber_channel_id=?', (channel_id, channel_id))
            db.execute('DELETE FROM agency_artist_channels WHERE channel_id=?', (channel_id,))
            db.execute('DELETE FROM music_artist_channels WHERE channel_id=?', (channel_id,))
            db.execute('DELETE FROM channel_members WHERE channel_id=?', (channel_id,))
            db.execute('DELETE FROM channel_team_invites WHERE channel_id=?', (channel_id,))
            db.execute('DELETE FROM channels WHERE id=?', (channel_id,))
        for video in videos:
            if re.fullmatch(r'[a-f0-9]{32}\.(mp4|webm)', video['filename']):
                (DATA / 'videos' / video['filename']).unlink(missing_ok=True)
            for image in (DATA / 'images').glob(video['id'] + '-*.jpg'):
                image.unlink(missing_ok=True)
        for image_name in (channel['avatar'] or '', channel['banner'] or ''):
            if re.fullmatch(r'[a-f0-9]{32}\.jpg', image_name):
                (DATA / 'images' / image_name).unlink(missing_ok=True)
        if re.fullmatch(r'[a-f0-9]{32}\.png', channel['watermark'] or ''):
            (DATA / 'images' / channel['watermark']).unlink(missing_ok=True)
        return JSONResponse({'ok': True, 'deleted': True})
    if action == 'visibility':
        vis = str(form.get('channel_visibility') or 'public').strip()
        if vis not in ('public', 'private'):
            vis = 'public'
        with database() as db:
            ch = db.execute('SELECT id FROM channels WHERE id=?', (channel_id,)).fetchone()
            if not ch:
                raise HTTPException(404)
            db.execute('UPDATE channels SET channel_visibility=? WHERE id=?', (vis, channel_id))
        return JSONResponse({'ok': True})
    title = str(form.get('title') or '').strip()[:100]
    slug = str(form.get('name') or '').strip().lower()
    description = str(form.get('description') or '').strip()[:4000]
    about = str(form.get('about') or '').strip()[:10000]
    vis = str(form.get('channel_visibility') or 'public').strip()
    if vis not in ('public', 'private'):
        vis = 'public'
    with database() as db:
        ch = db.execute('SELECT id,name FROM channels WHERE id=?', (channel_id,)).fetchone()
        if not ch:
            raise HTTPException(404)
        new_name = ch['name']
        if slug and slug != ch['name']:
            if not re.fullmatch(r'[a-z0-9][a-z0-9_-]{1,49}', slug):
                raise HTTPException(422, 'Ungültiger Kanal-Slug.')
            if db.execute('SELECT 1 FROM channels WHERE name=? AND id!=?', (slug, channel_id)).fetchone():
                raise HTTPException(409, 'Dieser Kanal-Slug ist bereits vergeben.')
            new_name = slug
        if title:
            db.execute('UPDATE channels SET title=?, name=?, description=?, about=?, channel_visibility=? WHERE id=?', (title, new_name, description, about, vis, channel_id))
        else:
            db.execute('UPDATE channels SET name=?, description=?, about=?, channel_visibility=? WHERE id=?', (new_name, description, about, vis, channel_id))
    return JSONResponse({'ok': True})


@app.post('/internal/agency/videos/{video_id}')
async def agency_update_video(video_id: str, request: Request):
    try:
        token = request.headers.get('authorization', '').removeprefix('Bearer ')
        jwt.decode(token, os.environ['SAL_VIDEO_SSO_SECRET'], algorithms=['HS256'], issuer='sal-agency', audience='sal-videos-admin', options={'require':['exp']})
    except jwt.InvalidTokenError:
        raise HTTPException(403)
    form = await request.form()
    action = str(form.get('action') or 'save').strip()
    with database() as db:
        v = db.execute('SELECT id FROM videos WHERE id=?', (video_id,)).fetchone()
        if not v:
            raise HTTPException(404)
        if action == 'delete':
            db.execute('DELETE FROM videos WHERE id=?', (video_id,))
            return JSONResponse({'ok': True, 'deleted': True})
        title = str(form.get('title') or '').strip()[:200]
        description = str(form.get('description') or '').strip()[:5000]
        vis = str(form.get('visibility') or 'public').strip()
        if vis not in ('public', 'private'):
            vis = 'private'
        if title:
            db.execute('UPDATE videos SET title=?, description=?, visibility=? WHERE id=?', (title, description, vis, video_id))
        else:
            db.execute('UPDATE videos SET description=?, visibility=? WHERE id=?', (description, vis, video_id))
    return JSONResponse({'ok': True})


def _check_sso_bearer(request: Request) -> None:
    supplied = request.headers.get('authorization', '')
    if not supplied.startswith('Bearer '):
        raise HTTPException(401, 'Nicht autorisiert.')
    token = supplied[7:].strip()
    keys = [os.environ.get('SAL_VIDEO_SSO_SECRET', '').strip(), os.environ.get('SAL_MUSIC_API_KEY', '').strip()]
    if not any(k and hmac.compare_digest(k, token) for k in keys):
        raise HTTPException(401, 'Nicht autorisiert.')


@app.get('/internal/sso/user-channels/{agency_user_id}')
def sso_user_channels(agency_user_id: int, request: Request):
    _check_sso_bearer(request)
    if agency_user_id < 1:
        raise HTTPException(422)
    with database() as db:
        acc = db.execute('SELECT video_user_id FROM agency_accounts WHERE agency_user_id=?', (agency_user_id,)).fetchone()
        if not acc:
            return JSONResponse({'account_linked': False, 'channels': []}, headers={'Cache-Control': 'no-store'})
        vuid = int(acc['video_user_id'])
        u_row = db.execute('SELECT profile_channel_id FROM users WHERE id=?', (vuid,)).fetchone()
        prof_cid = int(u_row['profile_channel_id']) if (u_row and u_row['profile_channel_id']) else 0
        rows = db.execute('''SELECT DISTINCT c.id,c.name,c.title,c.description,c.about,c.channel_visibility,
                                    music.artist_id AS music_artist_id
                             FROM channels c
                             LEFT JOIN channel_members m ON m.channel_id=c.id AND m.user_id=?
                             LEFT JOIN music_artist_channels music ON music.channel_id=c.id
                             WHERE c.user_id=? OR m.user_id=?
                             ORDER BY c.title, c.id''', (vuid, vuid, vuid)).fetchall()
    channels = []
    for r in rows:
        item = dict(r)
        item['is_profile_channel'] = bool(prof_cid and int(item['id']) == prof_cid)
        channels.append(item)
    return JSONResponse({'account_linked': True, 'channels': channels}, headers={'Cache-Control': 'no-store'})


@app.post('/internal/sso/channels/{channel_id}')
async def sso_update_channel(channel_id: int, request: Request):
    _check_sso_bearer(request)
    data = await request.json()
    agency_uid = int(data.get('agency_user_id') or 0)
    is_admin = bool(data.get('is_admin'))
    with database() as db:
        row = db.execute('''SELECT c.id, a.agency_user_id
                            FROM channels c LEFT JOIN agency_accounts a ON a.video_user_id=c.user_id
                            WHERE c.id=?''', (channel_id,)).fetchone()
        if not row:
            raise HTTPException(404)
        if not is_admin and (not row['agency_user_id'] or int(row['agency_user_id']) != agency_uid):
            raise HTTPException(403)
        title = str(data.get('title') or '').strip()[:100]
        description = str(data.get('description') or '').strip()[:4000]
        about = str(data.get('about') or '').strip()[:10000]
        social_links = str(data.get('social_links') or '').strip()[:2000]
        if social_links and social_links not in about:
            about = (about + ('\n\n' if about else '') + 'Social Media & Links:\n' + social_links)[:10000]
        vis = str(data.get('channel_visibility') or 'public').strip()
        if vis not in ('public', 'private'):
            vis = 'public'
        if title:
            db.execute('UPDATE channels SET title=?, description=?, about=?, channel_visibility=? WHERE id=?', (title, description, about, vis, channel_id))
        else:
            db.execute('UPDATE channels SET description=?, about=?, channel_visibility=? WHERE id=?', (description, about, vis, channel_id))
        expected = (os.environ.get('SAL_VIDEO_SSO_SECRET') or os.environ.get('SAL_VIDEO_SESSION_SECRET') or '').strip()
        for field_key, col in (('avatar_url', 'avatar'), ('cover_url', 'banner')):
            img_url = str(data.get(field_key) or '').strip()
            if img_url.startswith(('http://', 'https://')):
                try:
                    with httpx.Client(timeout=6.0, verify=False) as client:
                        r = client.get(img_url, headers={'Authorization': f'Bearer {expected}'} if expected else {})
                    if r.status_code == 200 and r.content and len(r.content) <= 4 * 1024 * 1024:
                        ext = os.path.splitext(urlsplit(img_url).path)[1].lower()
                        if ext in {'.jpg', '.jpeg', '.png', '.webp', '.gif'}:
                            img_dir = get_data_dir() / 'images'
                            img_dir.mkdir(parents=True, exist_ok=True)
                            fname = f'sso-{col}-{channel_id}-{secrets.token_hex(8)}{ext}'
                            (img_dir / fname).write_bytes(r.content)
                            db.execute(f'UPDATE channels SET {col}=? WHERE id=?', (fname, channel_id))
                except Exception:
                    pass
    return JSONResponse({'ok': True})

@app.get('/internal/public/channel-summary/{channel_id}')
def public_channel_summary(channel_id: int):
    """Small public aggregate used by the linked SAL Music artist profile."""
    with database() as db:
        channel = db.execute("SELECT id,name,title,avatar,banner,description FROM channels WHERE id=? AND channel_visibility='public'", (channel_id,)).fetchone()
        if not channel:
            raise HTTPException(404)
        subscribers = db.execute('SELECT (SELECT count(*) FROM channel_subscriptions WHERE channel_id=channels.id) + (SELECT count(*) FROM channel_profile_subscriptions WHERE channel_id=channels.id) + subscriber_boost FROM channels WHERE id=?', (channel_id,)).fetchone()[0]
        likes = db.execute('''SELECT count(*) FROM video_reactions r
                              JOIN videos v ON v.id=r.video_id
                              WHERE v.channel_id=? AND v.visibility='public' AND r.value=1''', (channel_id,)).fetchone()[0] + sum(row[0] for row in db.execute('SELECT like_boost FROM videos WHERE channel_id=? AND visibility=?', (channel_id, 'public')))
        comments = db.execute('''SELECT count(*) FROM video_comments c
                                   JOIN videos v ON v.id=c.video_id
                                   WHERE v.channel_id=? AND v.visibility='public' ''', (channel_id,)).fetchone()[0]
        ratings = db.execute('''SELECT count(*) FROM video_reactions r
                                  JOIN videos v ON v.id=r.video_id
                                  WHERE v.channel_id=? AND v.visibility='public' ''', (channel_id,)).fetchone()[0]
    return JSONResponse({'id': channel['id'], 'name': channel['name'], 'title': channel['title'], 'avatar': channel['avatar'], 'banner': channel['banner'], 'description': channel['description'] or '',
                          'subscribers': subscribers, 'likes': likes, 'comments': comments, 'ratings': ratings},
                        headers={'Cache-Control': 'public, max-age=120', 'X-Content-Type-Options': 'nosniff'})


@app.get('/internal/public/channel-search')
def public_channel_search(q: str = ''):
    query = q.strip()[:100]
    if not query:
        return JSONResponse([], headers={'Cache-Control': 'public, max-age=60'})
    q_low = query.lstrip('@').lower()
    escaped = '%' + q_low.replace('\\', '\\\\').replace('%', '\\%').replace('_', '\\_') + '%'
    with database() as db:
        rows = db.execute('''SELECT id,name,title,avatar FROM channels
                             WHERE channel_visibility='public' AND (LOWER(name) LIKE ? ESCAPE '\\' OR LOWER(title) LIKE ? ESCAPE '\\')
                             ORDER BY LOWER(title) ASC LIMIT 30''', (escaped, escaped)).fetchall()
    return JSONResponse([{'id': row['id'], 'name': row['name'], 'title': row['title'], 'avatar': bool(row['avatar'])} for row in rows],
                        headers={'Cache-Control': 'public, max-age=60', 'X-Content-Type-Options': 'nosniff'})


@app.get('/internal/public/channel-videos/{channel_id}')
def public_channel_videos(channel_id: int):
    """Public video list embedded on the linked SAL Music artist page."""
    with database() as db:
        exists = db.execute("SELECT 1 FROM channels WHERE id=? AND channel_visibility='public'", (channel_id,)).fetchone()
        if not exists:
            raise HTTPException(404)
        rows = db.execute('''SELECT id,title,description,thumbnail,created_at FROM videos
                             WHERE channel_id=? AND visibility='public'
                             ORDER BY created_at DESC,id DESC LIMIT 24''', (channel_id,)).fetchall()
    return JSONResponse([{'id': row['id'], 'title': row['title'], 'description': row['description'],
                          'thumbnail': bool(row['thumbnail']), 'created_at': row['created_at']}
                         for row in rows],
                        headers={'Cache-Control': 'public, max-age=120', 'X-Content-Type-Options': 'nosniff'})


@app.get('/internal/music/comment-channel/{agency_user_id}/{channel_id}')
def music_comment_channel(agency_user_id: int, channel_id: int, request: Request):
    key = os.environ.get('SAL_MUSIC_API_KEY', '').strip()
    if not key or not hmac.compare_digest(request.headers.get('authorization', ''), 'Bearer ' + key):
        raise HTTPException(401)
    with database() as db:
        channel = db.execute('''SELECT c.title,c.avatar,c.id FROM agency_accounts a JOIN channels c
            LEFT JOIN channel_members m ON m.channel_id=c.id AND m.user_id=a.video_user_id
            WHERE a.agency_user_id=? AND c.id=? AND (c.user_id=a.video_user_id OR m.user_id=a.video_user_id)''', (agency_user_id, channel_id)).fetchone()
    if not channel:
        raise HTTPException(404)
    return {'title': channel['title'], 'avatar_url': f'/SALVideos/channels/{channel["id"]}/avatar' if channel['avatar'] else ''}


@app.get('/internal/social-profile/{agency_user_id}')
def social_profile_channels(agency_user_id: int, request: Request, linked_channel_id: int = 0):
    key = os.environ.get('SAL_MUSIC_API_KEY', '').strip()
    if not key or not hmac.compare_digest(request.headers.get('authorization', ''), 'Bearer ' + key):
        raise HTTPException(401, 'Nicht autorisiert.')
    if agency_user_id < 1:
        raise HTTPException(422, 'Ungültiges Suite-Konto.')
    with database() as db:
        channels = db.execute('''SELECT c.id,c.name,c.title FROM channels c
                                 LEFT JOIN agency_accounts a ON a.video_user_id=c.user_id
                                 WHERE c.channel_visibility='public' AND (a.agency_user_id=? OR c.id=?) ORDER BY c.title,c.id''',
                              (agency_user_id, linked_channel_id)).fetchall()
        result = []
        for channel in channels:
            videos = db.execute('''SELECT id,title,thumbnail,created_at FROM videos
                                   WHERE channel_id=? AND visibility='public'
                                   ORDER BY created_at DESC,id DESC''', (channel['id'],)).fetchall()
            result.append({'id': channel['id'], 'name': channel['name'], 'title': channel['title'],
                           'videos': [{'id': video['id'], 'title': video['title'],
                                       'thumbnail': bool(video['thumbnail']), 'created_at': video['created_at']}
                                      for video in videos]})
    return JSONResponse({'channels': result}, headers={'Cache-Control': 'no-store'})


@app.get('/Topic/{artist_id}')
def music_artist_topic(artist_id: int, name: str = ''):
    if artist_id < 1 or artist_id > 2_000_000_000:
        raise HTTPException(404)
    music_url = music_public_url() + f'/artists/{artist_id}'
    with database() as db:
        linked_channel = db.execute("SELECT c.name FROM music_artist_channels m JOIN channels c ON c.id=m.channel_id WHERE m.artist_id=? AND c.channel_visibility='public'", (artist_id,)).fetchone()
    if linked_channel:
        return RedirectResponse(PREFIX + '/@' + linked_channel['name'], status_code=302)
    artist = linked_music_profile(artist_id)
    title = str(artist.get('name', '')).strip()[:150] or 'SAL Music Artist'
    profile_image = str(artist.get('profile_image_filename', '')).strip()
    banner_image = str(artist.get('banner_image_filename', '')).strip()
    avatar = (f'<img src="/SALMusic/media/{escape(profile_image, quote=True)}" alt="Profilbild von {escape(title)}" '
              'style="width:96px;height:96px;border-radius:50%;object-fit:cover;border:4px solid #fff">'
              if re.fullmatch(r'[0-9a-f]{32}\.webp', profile_image) else '<span style="font-size:64px">♫</span>')
    banner = (f'<img src="/SALMusic/media/{escape(banner_image, quote=True)}" alt="Titelbild" '
              'style="display:block;width:100%;height:220px;object-fit:cover;border-radius:12px;margin-bottom:-48px">'
              if re.fullmatch(r'[0-9a-f]{32}\.webp', banner_image) else '')
    label = artist.get('label')
    label_html = ''
    if isinstance(label, dict) and label.get('name'):
        label_name = escape(str(label['name'])[:150])
        label_id = label.get('id')
        label_channel_id = label.get('video_channel_id')
        if isinstance(label_id, int) and not isinstance(label_id, bool) and label_id > 0:
            label_html = f'<p><a class="button" href="{PREFIX}/label/{label_id}">Label: {label_name}</a></p>'
        elif isinstance(label_channel_id, int) and not isinstance(label_channel_id, bool) and label_channel_id > 0:
            label_html = f'<p><a class="button" href="{PREFIX}/channel/{label_channel_id}">Label: {label_name}</a></p>'
        else:
            label_html = f'<p>Label: {label_name}</p>'
    topic_body = (f'<section class="card">{banner}<div style="padding:20px;position:relative">{avatar}'
                  f'<h2>{escape(title)} (Topic)</h2><p><strong>SAL Music Artist · Topic</strong></p>'
                  '<p>Dieser Kanal zeigt die Musik und Veröffentlichungen dieses Künstlerprofils auf SAL Videos.</p>'
                  f'{label_html}<a class="button" href="{escape(music_url, quote=True)}">Zum Artist-Profil bei SAL Music</a></div></section>')
    topic_body += music_release_rows(artist_id, artist['tracks'])
    return page(title + ' (Topic)', topic_body)

@app.get('/channel/{channel_id}')
def channel_by_id(channel_id: int):
    with database() as db:
        channel = db.execute('SELECT name FROM channels WHERE id=?', (channel_id,)).fetchone()
    if not channel:
        raise HTTPException(404, 'Kanal nicht gefunden.')
    return RedirectResponse(PREFIX + '/@' + quote(channel['name']), status_code=302)

def music_label_data(path: str):
    base = os.environ.get('SAL_MUSIC_API_URL', '').strip().rstrip('/')
    key = os.environ.get('SAL_MUSIC_API_KEY', '').strip()
    if not base or not key:
        raise HTTPException(503, 'Die Verbindung zu SAL Music ist nicht eingerichtet.')
    try:
        with httpx.Client(timeout=3, trust_env=False, follow_redirects=False) as client:
            response = client.get(base + path, headers={'Authorization': 'Bearer ' + key})
        if response.status_code == 404:
            raise HTTPException(404, 'Label nicht gefunden.')
        response.raise_for_status()
        return response.json()
    except (httpx.HTTPError, ValueError) as exc:
        raise HTTPException(502, 'Label-Daten aus SAL Music sind derzeit nicht erreichbar.') from exc


@app.get('/labels')
def video_label_directory(q: str = ''):
    query = q.strip()[:100]
    labels = music_label_data('/api/agency/v1/label-directory?q=' + quote(query, safe=''))
    if not isinstance(labels, list):
        raise HTTPException(502, 'SAL Music hat ungültige Label-Daten zurückgegeben.')
    cards = []
    for label in labels:
        if not isinstance(label, dict) or not isinstance(label.get('id'), int) or isinstance(label['id'], bool) or label['id'] < 1 or not isinstance(label.get('name'), str):
            raise HTTPException(502, 'SAL Music hat ungültige Label-Daten zurückgegeben.')
        image = label.get('profile_image_filename', '')
        channel_id = label.get('video_channel_id')
        fallback = f'{PREFIX}/channels/{channel_id}/avatar' if isinstance(channel_id, int) and not isinstance(channel_id, bool) and channel_id > 0 else ''
        image_url = f'/SALMusic/media/{image}' if isinstance(image, str) and re.fullmatch(r'[0-9a-f]{32}\.webp', image) else fallback
        initial = escape(label['name'][:1].upper()) or '♫'
        portrait = f'<span class="label-avatar" style="position:relative;display:grid;place-items:center;width:64px;height:64px;flex:none;border-radius:50%;background:#e2e8f0">{initial}'
        if image_url:
            fallback_attr = f' data-fallback="{fallback}"' if fallback and fallback != image_url else ''
            portrait += f'<img src="{image_url}"{fallback_attr} alt="" onerror="if(this.dataset.fallback){{this.src=this.dataset.fallback;delete this.dataset.fallback}}else{{this.hidden=true}}" style="position:absolute;inset:0;width:100%;height:100%;border-radius:50%;object-fit:cover">'
        portrait += '</span>'
        cards.append(f'<a class="channel-card" href="{PREFIX}/label/{label["id"]}" style="display:flex;gap:12px;align-items:center">{portrait}<strong>{escape(label["name"])}</strong></a>')
    body = (f'<section class="card"><form action="{PREFIX}/labels" method="get">'
            f'<label>Labels suchen<input type="search" name="q" maxlength="100" value="{escape(query, quote=True)}"></label><button>Suchen</button></form>'
            f'<div class="channel-list">{"".join(cards) if cards else "<p>Keine Labels gefunden.</p>"}</div></section>')
    return page('Labels', body)


def label_artist_cards(labels):
    cards = []
    seen = set()
    for label in labels:
        for artist in label.get('artists', []):
            artist_id = artist.get('id')
            if not isinstance(artist_id, int) or isinstance(artist_id, bool) or artist_id < 1 or artist_id in seen:
                continue
            seen.add(artist_id)
            name = escape(str(artist.get('name', 'Künstler'))[:150])
            image = artist.get('profile_image_filename', '')
            portrait = (f'<img src="/SALMusic/media/{image}" alt="" style="width:64px;height:64px;border-radius:50%;object-fit:cover">'
                        if isinstance(image, str) and re.fullmatch(r'[0-9a-f]{32}\.webp', image) else '<span class="music-release-art">♫</span>')
            channel_id = artist.get('video_channel_id')
            url = f'{PREFIX}/channel/{channel_id}' if isinstance(channel_id, int) and not isinstance(channel_id, bool) and channel_id > 0 else f'{PREFIX}/Topic/{artist_id}'
            banner = artist.get('banner_image_filename', '')
            banner_url = (f'/SALMusic/media/{banner}' if isinstance(banner, str) and re.fullmatch(r'[0-9a-f]{32}\.webp', banner)
                          else f'{PREFIX}/channels/{channel_id}/banner' if isinstance(channel_id, int) and not isinstance(channel_id, bool) and channel_id > 0 else '')
            background = f'<img class="artist-card-banner" src="{banner_url}" alt="" onerror="this.parentElement.classList.remove(\'has-banner\');this.remove()">' if banner_url else ''
            cards.append(f'<a class="channel-card label-artist-card{" has-banner" if banner_url else ""}" href="{url}">{background}<span class="artist-card-identity">{portrait}<strong>{name}</strong></span></a>')
    return '<div class="channel-list">' + ''.join(cards) + '</div>' if cards else '<p>Noch keine Künstler zugeordnet.</p>'

@app.get('/label/{label_id}')
def public_video_label(label_id: int, view: str = 'overview'):
    if label_id < 1 or view not in {'overview', 'artists', 'releases'}:
        raise HTTPException(404)
    label = music_label_data(f'/api/agency/v1/public-labels/{label_id}')
    if not isinstance(label, dict) or not isinstance(label.get('artists'), list):
        raise HTTPException(502, 'SAL Music hat ungültige Label-Daten zurückgegeben.')
    channel_id = label.get('video_channel_id')
    if isinstance(channel_id, int) and not isinstance(channel_id, bool) and channel_id > 0:
        with database() as db:
            channel = db.execute('SELECT name FROM channels WHERE id=?', (channel_id,)).fetchone()
        if channel:
            suffix = '?view=' + view if view in {'artists', 'releases'} else ''
            return RedirectResponse(PREFIX + '/@' + quote(channel['name']) + suffix, status_code=302)
    name = escape(str(label.get('name', 'Label'))[:150])
    nav = f'<nav class="channel-tabs" aria-label="Labelbereiche"><a href="{PREFIX}/label/{label_id}">Startseite</a> <a href="{PREFIX}/label/{label_id}?view=artists">Unsere Künstler</a> <a href="{PREFIX}/label/{label_id}?view=releases">Veröffentlichungen</a></nav>'
    content = ('<h2>Unsere Künstler</h2>' + label_artist_cards([label])) if view == 'artists' else label_release_rows([label]) if view == 'releases' else f'<p>{escape(str(label.get("description", "")))}</p><a class="button" href="{PREFIX}/label/{label_id}?view=artists">Unsere Künstler</a>'
    image = label.get('profile_image_filename', '')
    portrait = (f'<img src="/SALMusic/media/{image}" alt="" style="width:96px;height:96px;border-radius:50%;object-fit:cover">'
                if isinstance(image, str) and re.fullmatch(r'[0-9a-f]{32}\.webp', image) else '')
    return page(name, f'<section class="card">{portrait}<h2>{name}</h2><p>Label · SAL Videos</p>{nav}{content}</section>')

@app.get('/internal/agency/artist-channel-options')
def agency_artist_channel_options(request: Request):
    """Return only the channels belonging to the currently linked Suite account."""
    try:
        claims = jwt.decode(request.headers.get('authorization', '').removeprefix('Bearer '),
                            os.environ['SAL_VIDEO_SSO_SECRET'], algorithms=['HS256'],
                            issuer='sal-agency', audience='sal-videos-admin',
                            options={'require':['exp', 'sub']})
        agency_user_id = int(claims['sub'])
    except (jwt.InvalidTokenError, ValueError, TypeError, KeyError):
        raise HTTPException(403)
    with database() as db:
        account = db.execute('SELECT users.id,users.username FROM agency_accounts JOIN users ON users.id=agency_accounts.video_user_id WHERE agency_user_id=?',
                             (agency_user_id,)).fetchone()
        if not account:
            return JSONResponse({'connected': False}, headers={'Cache-Control':'no-store'})
        channels = [dict(row) for row in db.execute(
            'SELECT channels.id,channels.name,channels.title,agency_artist_channels.artist_id '
            'FROM channels LEFT JOIN agency_artist_channels ON agency_artist_channels.channel_id=channels.id '
            'WHERE channels.user_id=? ORDER BY channels.title,channels.id', (account['id'],)
        )]
    return JSONResponse({'connected': True, 'username': account['username'], 'channels': channels},
                        headers={'Cache-Control':'no-store'})


def require_agency_artist_content(request: Request, artist_id: int):
    try:
        claims = jwt.decode(request.headers.get('authorization', '').removeprefix('Bearer '),
                            os.environ['SAL_VIDEO_SSO_SECRET'], algorithms=['HS256'],
                            issuer='sal-agency', audience='sal-videos-artist-content',
                            options={'require': ['exp', 'sub', 'artist_id']})
        if int(claims['artist_id']) != artist_id or int(claims['sub']) < 1:
            raise HTTPException(403)
    except (jwt.InvalidTokenError, ValueError, TypeError, KeyError):
        raise HTTPException(403)


@app.get('/internal/agency/artists/{artist_id}/videos')
def agency_artist_videos(artist_id: int, request: Request):
    require_agency_artist_content(request, artist_id)
    with database() as db:
        channel = db.execute('SELECT channels.id,channels.name,channels.title FROM agency_artist_channels '
                             'JOIN channels ON channels.id=agency_artist_channels.channel_id '
                             'WHERE agency_artist_channels.artist_id=?', (artist_id,)).fetchone()
        if not channel:
            raise HTTPException(409, 'Kein SAL-Videos-Channel verknüpft.')
        cid = channel['id']
        videos = [
            {
                'id': row['id'],
                'title': row['title'],
                'description': row['description'] or '',
                'visibility': row['visibility'],
                'is_short': bool(row['is_short']),
                'thumbnail': bool(row['thumbnail']),
                'created_at': str(row['created_at'] or ''),
                'views': int(row['views'] or 0),
            }
            for row in db.execute(
                '''SELECT v.id,v.title,v.description,v.visibility,v.is_short,v.thumbnail,v.created_at,
                          (SELECT count(*) FROM video_views vv WHERE vv.video_id=v.id) AS views
                   FROM videos v WHERE v.channel_id=?
                   ORDER BY v.created_at DESC,v.id''',
                (cid,),
            )
        ]
        podcasts = [
            {
                'id': row['id'],
                'title': row['title'],
                'description': row['description'] or '',
                'visibility': row['visibility'],
                'episode_count': int(row['episode_count'] or 0),
                'created_at': str(row['created_at'] or ''),
            }
            for row in db.execute(
                '''SELECT p.id,p.title,p.description,p.visibility,p.created_at,
                          (SELECT count(*) FROM podcast_episodes pe WHERE pe.podcast_id=p.id) AS episode_count
                   FROM podcasts p WHERE p.channel_id=?
                   ORDER BY p.created_at DESC,p.id DESC''',
                (cid,),
            )
        ]
        playlists = [
            {
                'id': row['id'],
                'title': row['title'],
                'description': row['description'] or '',
                'show_on_home': bool(row['show_on_home']),
                'video_count': int(row['video_count'] or 0),
                'public_code': row['public_code'] or '',
            }
            for row in db.execute(
                '''SELECT pl.id,pl.title,pl.description,pl.show_on_home,pl.public_code,
                          (SELECT count(*) FROM playlist_videos pv WHERE pv.playlist_id=pl.id) AS video_count
                   FROM playlists pl WHERE pl.channel_id=?
                   ORDER BY pl.position,pl.id''',
                (cid,),
            )
        ]
    return JSONResponse(
        {
            'channel_id': channel['id'],
            'channel_handle': channel['name'],
            'name': channel['title'],
            'videos': videos,
            'podcasts': podcasts,
            'playlists': playlists,
        },
        headers={'Cache-Control': 'no-store'},
    )


@app.get('/internal/agency/artists/{artist_id}/videos/{video_id}')
def agency_artist_video(artist_id: int, video_id: str, request: Request):
    require_agency_artist_content(request, artist_id)
    if not re.fullmatch(r'[a-f0-9]{32}', video_id):
        raise HTTPException(404)
    with database() as db:
        video = db.execute('SELECT videos.id,videos.channel_id,videos.title,videos.description,videos.visibility,videos.is_short '
                           'FROM videos JOIN agency_artist_channels ON agency_artist_channels.channel_id=videos.channel_id '
                           'WHERE agency_artist_channels.artist_id=? AND videos.id=?', (artist_id, video_id)).fetchone()
        if not video:
            raise HTTPException(404, 'Video nicht gefunden oder Verknüpfung geändert.')
    row = dict(video)
    row['is_short'] = bool(row.get('is_short'))
    return JSONResponse(row, headers={'Cache-Control': 'no-store'})


@app.post('/internal/agency/artists/{artist_id}/videos/{video_id}')
def agency_artist_edit_video(artist_id: int, video_id: str, request: Request,
                             channel_id: int = Form(...), title: str = Form(...),
                             description: str = Form(''), visibility: str = Form(...)):
    require_agency_artist_content(request, artist_id)
    if not re.fullmatch(r'[a-f0-9]{32}', video_id):
        raise HTTPException(404)
    if not 1 <= len(title.strip()) <= 100 or len(description) > 5000 or visibility not in {'private', 'public'}:
        raise HTTPException(422, 'Ungültige Videoeinstellungen.')
    with database() as db:
        linked = db.execute('SELECT channel_id FROM agency_artist_channels WHERE artist_id=?',
                            (artist_id,)).fetchone()
        if not linked or linked['channel_id'] != channel_id:
            raise HTTPException(409, 'Die Verknüpfung wurde geändert. Bitte die Liste neu laden.')
        from modules.channel_club import check_publication
        check_publication(db, [video_id], visibility)
        updated = db.execute(
            "UPDATE videos SET title=?,description=?,published_at=CASE WHEN ?='public' AND published_at IS NULL THEN CURRENT_TIMESTAMP ELSE published_at END,visibility=? WHERE id=? AND channel_id=?",
            (title.strip(), description, visibility, visibility, video_id, channel_id),
        )
        if not updated.rowcount:
            raise HTTPException(404, 'Video nicht gefunden.')
    return JSONResponse({'ok': True})


@app.post('/internal/agency/artists/{artist_id}/podcasts')
def agency_artist_create_podcast(artist_id: int, request: Request,
                                 channel_id: int = Form(...), title: str = Form(...),
                                 description: str = Form(''), visibility: str = Form('private')):
    require_agency_artist_content(request, artist_id)
    if not 1 <= len(title.strip()) <= 120 or len(description) > 3000 or visibility not in {'private', 'public'}:
        raise HTTPException(422, 'Ungültige Podcast-Angaben.')
    with database() as db:
        linked = db.execute('SELECT channel_id FROM agency_artist_channels WHERE artist_id=?', (artist_id,)).fetchone()
        if not linked or linked['channel_id'] != channel_id:
            raise HTTPException(409, 'Die Verknüpfung wurde geändert. Bitte die Liste neu laden.')
        pid = db.execute(
            'INSERT INTO podcasts(channel_id,title,description,visibility) VALUES (?,?,?,?)',
            (channel_id, title.strip(), description.strip(), visibility),
        ).lastrowid
    return JSONResponse({'ok': True, 'id': pid})


@app.post('/internal/agency/artists/{artist_id}/podcasts/{podcast_id}')
def agency_artist_edit_podcast(artist_id: int, podcast_id: int, request: Request,
                               channel_id: int = Form(...), title: str = Form(...),
                               description: str = Form(''), visibility: str = Form(...)):
    require_agency_artist_content(request, artist_id)
    if not 1 <= len(title.strip()) <= 120 or len(description) > 3000 or visibility not in {'private', 'public'}:
        raise HTTPException(422, 'Ungültige Podcast-Angaben.')
    with database() as db:
        linked = db.execute('SELECT channel_id FROM agency_artist_channels WHERE artist_id=?', (artist_id,)).fetchone()
        if not linked or linked['channel_id'] != channel_id:
            raise HTTPException(409, 'Die Verknüpfung wurde geändert. Bitte die Liste neu laden.')
        updated = db.execute(
            'UPDATE podcasts SET title=?,description=?,visibility=? WHERE id=? AND channel_id=?',
            (title.strip(), description.strip(), visibility, podcast_id, channel_id),
        )
        if not updated.rowcount:
            raise HTTPException(404, 'Podcast nicht gefunden.')
    return JSONResponse({'ok': True})


@app.post('/internal/agency/artists/{artist_id}/playlists')
def agency_artist_create_playlist(artist_id: int, request: Request,
                                  channel_id: int = Form(...), title: str = Form(...),
                                  description: str = Form(''), show_on_home: str = Form('0')):
    require_agency_artist_content(request, artist_id)
    if not 1 <= len(title.strip()) <= 100 or len(description) > 3000:
        raise HTTPException(422, 'Ungültige Playlist-Angaben.')
    home_flag = 1 if show_on_home in {'1', 'true', 'True', 'on'} else 0
    with database() as db:
        linked = db.execute('SELECT channel_id FROM agency_artist_channels WHERE artist_id=?', (artist_id,)).fetchone()
        if not linked or linked['channel_id'] != channel_id:
            raise HTTPException(409, 'Die Verknüpfung wurde geändert. Bitte die Liste neu laden.')
        pos = db.execute('SELECT COALESCE(MAX(position),0)+1 FROM playlists WHERE channel_id=?', (channel_id,)).fetchone()[0]
        code = secrets.token_hex(6)
        pl_id = db.execute(
            'INSERT INTO playlists(channel_id,title,description,position,show_on_home,public_code) VALUES (?,?,?,?,?,?)',
            (channel_id, title.strip(), description.strip(), pos, home_flag, code),
        ).lastrowid
    return JSONResponse({'ok': True, 'id': pl_id})


@app.post('/internal/agency/artists/{artist_id}/playlists/{playlist_id}')
def agency_artist_edit_playlist(artist_id: int, playlist_id: int, request: Request,
                                channel_id: int = Form(...), title: str = Form(...),
                                description: str = Form(''), show_on_home: str = Form('0')):
    require_agency_artist_content(request, artist_id)
    if not 1 <= len(title.strip()) <= 100 or len(description) > 3000:
        raise HTTPException(422, 'Ungültige Playlist-Angaben.')
    home_flag = 1 if show_on_home in {'1', 'true', 'True', 'on'} else 0
    with database() as db:
        linked = db.execute('SELECT channel_id FROM agency_artist_channels WHERE artist_id=?', (artist_id,)).fetchone()
        if not linked or linked['channel_id'] != channel_id:
            raise HTTPException(409, 'Die Verknüpfung wurde geändert. Bitte die Liste neu laden.')
        updated = db.execute(
            'UPDATE playlists SET title=?,description=?,show_on_home=? WHERE id=? AND channel_id=?',
            (title.strip(), description.strip(), home_flag, playlist_id, channel_id),
        )
        if not updated.rowcount:
            raise HTTPException(404, 'Playlist nicht gefunden.')
    return JSONResponse({'ok': True})


@app.get('/internal/agency/videos/search')
def agency_search_videos(request: Request, q: str = '', artist_id: int = 0, scope: str = 'all', video_id: str = ''):
    # Allow either artist-content token or agency admin token
    token = request.headers.get('authorization', '')
    secret = os.environ.get('SAL_VIDEO_SSO_SECRET') or os.environ.get('SECRET_SALT') or ''
    if not token.startswith('Bearer ') or not secret:
        raise HTTPException(401)
    try:
        claims = jwt.decode(token[7:], secret, algorithms=['HS256'], issuer='sal-agency',
                            options={'verify_aud': False})
        if claims.get('aud') not in {'sal-videos-artist-content', 'sal-videos-admin'}:
            raise HTTPException(403)
    except Exception:
        raise HTTPException(401)
    q = (q or '').strip()
    video_id = (video_id or '').strip().lower()
    with database() as db:
        if video_id and re.fullmatch(r'[a-f0-9]{32}', video_id):
            row = db.execute(
                '''SELECT v.id,v.title,v.description,v.visibility,v.is_short,v.thumbnail,v.created_at,
                          c.title AS channel_title,c.name AS channel_name
                   FROM videos v JOIN channels c ON c.id=v.channel_id
                   WHERE v.id=? AND v.visibility='public' ''',
                (video_id,),
            ).fetchone()
            items = [row] if row else []
        else:
            linked_cid = None
            if artist_id > 0:
                link = db.execute('SELECT channel_id FROM agency_artist_channels WHERE artist_id=?', (artist_id,)).fetchone()
                linked_cid = link['channel_id'] if link else None
            if scope == 'channel' and linked_cid:
                if q:
                    like = f'%{q}%'
                    items = db.execute(
                        '''SELECT v.id,v.title,v.description,v.visibility,v.is_short,v.thumbnail,v.created_at,
                                  c.title AS channel_title,c.name AS channel_name
                           FROM videos v JOIN channels c ON c.id=v.channel_id
                           WHERE v.channel_id=? AND v.visibility='public' AND (LOWER(v.title) LIKE LOWER(?) OR LOWER(v.description) LIKE LOWER(?))
                           ORDER BY v.created_at DESC LIMIT 40''',
                        (linked_cid, like, like),
                    ).fetchall()
                else:
                    items = db.execute(
                        '''SELECT v.id,v.title,v.description,v.visibility,v.is_short,v.thumbnail,v.created_at,
                                  c.title AS channel_title,c.name AS channel_name
                           FROM videos v JOIN channels c ON c.id=v.channel_id
                           WHERE v.channel_id=? AND v.visibility='public'
                           ORDER BY v.created_at DESC LIMIT 40''',
                        (linked_cid,),
                    ).fetchall()
            else:
                if q:
                    like = f'%{q}%'
                    items = db.execute(
                        '''SELECT v.id,v.title,v.description,v.visibility,v.is_short,v.thumbnail,v.created_at,
                                  c.title AS channel_title,c.name AS channel_name
                           FROM videos v JOIN channels c ON c.id=v.channel_id
                           WHERE v.visibility='public' AND (LOWER(v.title) LIKE LOWER(?) OR LOWER(c.title) LIKE LOWER(?) OR LOWER(c.name) LIKE LOWER(?))
                           ORDER BY v.created_at DESC LIMIT 40''',
                        (like, like, like),
                    ).fetchall()
                else:
                    items = db.execute(
                        '''SELECT v.id,v.title,v.description,v.visibility,v.is_short,v.thumbnail,v.created_at,
                                  c.title AS channel_title,c.name AS channel_name
                           FROM videos v JOIN channels c ON c.id=v.channel_id
                           WHERE v.visibility='public'
                           ORDER BY v.created_at DESC LIMIT 30''',
                    ).fetchall()
    return JSONResponse({
        'videos': [
            {
                'id': r['id'],
                'title': r['title'],
                'description': (r['description'] or '')[:200],
                'channel_title': r['channel_title'],
                'channel_name': r['channel_name'],
                'is_short': bool(r['is_short']),
                'has_thumbnail': bool(r['thumbnail']),
                'created_at': str(r['created_at'] or '')[:10],
            }
            for r in items
        ]
    }, headers={'Cache-Control': 'no-store'})


def require_music_platform_api(request: Request) -> None:
    """Authenticate server-to-server calls from SAL Music with the shared key."""
    key = os.environ.get('SAL_MUSIC_API_KEY', '').strip()
    supplied = request.headers.get('authorization', '')
    if not key or not secrets.compare_digest(supplied, 'Bearer ' + key):
        raise HTTPException(401, 'Nicht autorisiert.')


@app.get('/internal/music/admin/channels')
def music_admin_channels(request: Request):
    require_music_platform_api(request)
    with database() as db:
        channels = db.execute('''SELECT c.id,c.name,c.title,mac.artist_id AS music_artist_id
                                 FROM channels c
                                 LEFT JOIN music_artist_channels mac ON mac.channel_id=c.id
                                 ORDER BY c.title COLLATE NOCASE,c.id''').fetchall()
    return JSONResponse({'channels': [dict(row) for row in channels]}, headers={'Cache-Control': 'no-store'})

@app.get('/internal/music/admin/statistics')
def music_admin_statistics(request: Request):
    require_music_platform_api(request)
    from admin import statistics
    with database() as db:
        return JSONResponse(statistics(db), headers={'Cache-Control': 'no-store'})


@app.get('/internal/music/artists/{artist_id}/videos')
def music_artist_videos(artist_id: int, request: Request):
    require_music_platform_api(request)
    with database() as db:
        link = db.execute("""SELECT m.channel_id FROM music_artist_channels m JOIN channels c ON c.id=m.channel_id
                            WHERE m.artist_id=? AND c.channel_visibility='public'""", (artist_id,)).fetchone()
        if not link:
            raise HTTPException(404, 'Kein Video-Kanal mit diesem Artist-Profil verknüpft.')
        videos = db.execute('SELECT id,title,thumbnail,created_at FROM videos WHERE channel_id=? AND visibility=? ORDER BY created_at DESC,id DESC',
                            (link['channel_id'], 'public')).fetchall()
    return JSONResponse(
        {
            'channel_id': link['channel_id'],
            'videos': [
                {
                    'id': v['id'],
                    'title': v['title'],
                    'thumbnail': bool(v['thumbnail']),
                    'created_at': str(v['created_at'] or '')[:10],
                }
                for v in videos
            ],
        },
        headers={'Cache-Control': 'no-store'},
    )


@app.post('/internal/music/admin/statistics/channels/{channel_id}')
def music_admin_channel_statistics(channel_id: int, request: Request, subscribers: int = Form(...)):
    require_music_platform_api(request)
    from admin import set_channel_boost
    with database() as db:
        set_channel_boost(db, channel_id, subscribers)
    return JSONResponse({'ok': True})


@app.post('/internal/music/admin/statistics/videos/{video_id}')
def music_admin_video_statistics(video_id: str, request: Request, views: int = Form(...), likes: int = Form(...)):
    require_music_platform_api(request)
    from admin import set_video_boost
    with database() as db:
        set_video_boost(db, video_id, views, likes)
    return JSONResponse({'ok': True})


@app.post('/internal/music/admin/channel-link')
def music_admin_channel_link(request: Request, artist_id: int = Form(...), channel_id: int = Form(...)):
    require_music_platform_api(request)
    if artist_id < 1 or channel_id < 1:
        raise HTTPException(422, 'Ungültige Zuordnung.')
    with database() as db:
        channel = db.execute('SELECT id,title,name FROM channels WHERE id=?', (channel_id,)).fetchone()
        if not channel:
            raise HTTPException(404, 'Video-Channel nicht gefunden.')
        assigned_artist = db.execute('SELECT artist_id FROM music_artist_channels WHERE channel_id=?', (channel_id,)).fetchone()
        assigned_channel = db.execute('SELECT channel_id FROM music_artist_channels WHERE artist_id=?', (artist_id,)).fetchone()
        if assigned_artist and assigned_artist['artist_id'] != artist_id:
            raise HTTPException(409, 'Dieser Video-Channel ist bereits mit einem anderen SAL-Music-Artist-Profil verknüpft.')
        if assigned_channel and assigned_channel['channel_id'] != channel_id:
            raise HTTPException(409, 'Dieses SAL-Music-Artist-Profil ist bereits mit einem anderen Video-Channel verknüpft.')
        db.execute('INSERT INTO music_artist_channels(artist_id,channel_id) VALUES (?,?) ON CONFLICT(artist_id) DO UPDATE SET channel_id=excluded.channel_id', (artist_id, channel_id))
    return JSONResponse({'ok': True, 'channel': dict(channel)})


@app.post('/internal/music/admin/channel-unlink')
def music_admin_channel_unlink(request: Request, artist_id: int = Form(...)):
    require_music_platform_api(request)
    if artist_id < 1:
        raise HTTPException(422, 'Ungültige Zuordnung.')
    with database() as db:
        db.execute('DELETE FROM music_artist_channels WHERE artist_id=?', (artist_id,))
    return JSONResponse({'ok': True})

@app.post('/internal/agency/users/{user_id}')
async def agency_update_user(user_id: int, request: Request):
    try:
        claims = jwt.decode(request.headers.get('authorization', '').removeprefix('Bearer '), os.environ['SAL_VIDEO_SSO_SECRET'], algorithms=['HS256'], issuer='sal-agency', audience='sal-videos-admin', options={'require':['exp', 'sub']})
        actor_id = int(claims['sub'])
    except (jwt.InvalidTokenError, ValueError, TypeError, KeyError):
        raise HTTPException(403)
    form = await request.form()
    action = str(form.get('action') or 'save').strip()
    with database() as db:
        target = db.execute('SELECT id,username,email,status,is_admin,is_premium,is_vip FROM users WHERE id=?', (user_id,)).fetchone()
        if not target:
            raise HTTPException(404)
        actor = db.execute('SELECT video_user_id FROM agency_accounts WHERE agency_user_id=?', (actor_id,)).fetchone()
        is_self = bool(actor and actor['video_user_id'] == user_id)
        if action == 'delete':
            if is_self:
                raise HTTPException(422, 'Das eigene Konto kann nicht gelöscht werden.')
            channels = db.execute('SELECT id,avatar,banner,watermark FROM channels WHERE user_id=?', (user_id,)).fetchall()
            videos = db.execute('SELECT id,filename FROM videos WHERE channel_id IN (SELECT id FROM channels WHERE user_id=?)', (user_id,)).fetchall()
            db.execute('DELETE FROM playlist_videos WHERE playlist_id IN (SELECT id FROM playlists WHERE channel_id IN (SELECT id FROM channels WHERE user_id=?)) OR video_id IN (SELECT id FROM videos WHERE channel_id IN (SELECT id FROM channels WHERE user_id=?))', (user_id, user_id))
            db.execute('DELETE FROM playlists WHERE channel_id IN (SELECT id FROM channels WHERE user_id=?)', (user_id,))
            db.execute('DELETE FROM comment_reactions WHERE comment_id IN (SELECT id FROM video_comments WHERE video_id IN (SELECT id FROM videos WHERE channel_id IN (SELECT id FROM channels WHERE user_id=?)))', (user_id,))
            db.execute('DELETE FROM video_comments WHERE video_id IN (SELECT id FROM videos WHERE channel_id IN (SELECT id FROM channels WHERE user_id=?))', (user_id,))
            db.execute('DELETE FROM video_reactions WHERE video_id IN (SELECT id FROM videos WHERE channel_id IN (SELECT id FROM channels WHERE user_id=?))', (user_id,))
            db.execute('DELETE FROM video_views WHERE video_id IN (SELECT id FROM videos WHERE channel_id IN (SELECT id FROM channels WHERE user_id=?))', (user_id,))
            db.execute('DELETE FROM content_reports WHERE channel_id IN (SELECT id FROM channels WHERE user_id=?) OR video_id IN (SELECT id FROM videos WHERE channel_id IN (SELECT id FROM channels WHERE user_id=?))', (user_id, user_id))
            db.execute('DELETE FROM videos WHERE channel_id IN (SELECT id FROM channels WHERE user_id=?)', (user_id,))
            db.execute('DELETE FROM channel_links WHERE channel_id IN (SELECT id FROM channels WHERE user_id=?)', (user_id,))
            db.execute('DELETE FROM channel_subscriptions WHERE channel_id IN (SELECT id FROM channels WHERE user_id=?) OR user_id=?', (user_id, user_id))
            db.execute('DELETE FROM channel_profile_subscriptions WHERE channel_id IN (SELECT id FROM channels WHERE user_id=?) OR subscriber_channel_id IN (SELECT id FROM channels WHERE user_id=?)', (user_id, user_id))
            db.execute('DELETE FROM agency_artist_channels WHERE channel_id IN (SELECT id FROM channels WHERE user_id=?)', (user_id,))
            db.execute('DELETE FROM music_artist_channels WHERE channel_id IN (SELECT id FROM channels WHERE user_id=?)', (user_id,))
            db.execute('DELETE FROM channel_members WHERE user_id=? OR channel_id IN (SELECT id FROM channels WHERE user_id=?)', (user_id, user_id))
            db.execute('DELETE FROM channel_team_invites WHERE invited_by=? OR channel_id IN (SELECT id FROM channels WHERE user_id=?)', (user_id, user_id))
            db.execute('DELETE FROM channels WHERE user_id=?', (user_id,))
            db.execute('DELETE FROM agency_accounts WHERE video_user_id=?', (user_id,))
            db.execute('DELETE FROM notifications WHERE user_id=?', (user_id,))
            db.execute('DELETE FROM users WHERE id=?', (user_id,))
            for video in videos:
                if re.fullmatch(r'[a-f0-9]{32}\.(mp4|webm)', video['filename']):
                    (DATA / 'videos' / video['filename']).unlink(missing_ok=True)
                for image in (DATA / 'images').glob(video['id'] + '-*.jpg'):
                    image.unlink(missing_ok=True)
            for ch in channels:
                for image_name in (ch['avatar'] or '', ch['banner'] or ''):
                    if re.fullmatch(r'[a-f0-9]{32}\.jpg', image_name):
                        (DATA / 'images' / image_name).unlink(missing_ok=True)
                if re.fullmatch(r'[a-f0-9]{32}\.png', ch['watermark'] or ''):
                    (DATA / 'images' / ch['watermark']).unlink(missing_ok=True)
            return JSONResponse({'ok': True, 'deleted': True})
        status = str(form.get('status') or target['status'] or 'active').strip()
        if status not in {'active', 'inactive', 'blocked'}:
            raise HTTPException(422, 'Ungültiger Status.')
        if is_self and status != 'active':
            raise HTTPException(422, 'Das eigene Konto kann nicht deaktiviert werden.')
        if action == 'status':
            db.execute('UPDATE users SET status=? WHERE id=?', (status, user_id))
            return JSONResponse({'ok': True, 'status': status})
        username = str(form.get('username') or target['username']).strip()[:60]
        email = str(form.get('email') if 'email' in form else target['email']).strip()
        password = str(form.get('password') or '')
        if not username or len(email) > 254 or (password and not 12 <= len(password) <= 200):
            raise HTTPException(422, 'Ungültige Benutzerdaten.')
        if username != target['username']:
            if db.execute('SELECT 1 FROM users WHERE username=? AND id!=?', (username, user_id)).fetchone():
                raise HTTPException(409, 'Benutzername ist bereits vergeben.')
        is_admin = int(str(form.get('is_admin') or '0') in {'1', 'true', 'on'}) if 'is_admin_present' in form or 'is_admin' in form else int(target['is_admin'] or 0)
        is_premium = int(str(form.get('is_premium') or '0') in {'1', 'true', 'on'}) if 'is_premium_present' in form or 'is_premium' in form else int(target['is_premium'] or 0)
        is_vip = int(str(form.get('is_vip') or '0') in {'1', 'true', 'on'}) if 'is_vip_present' in form or 'is_vip' in form else int(target['is_vip'] or 0)
        if is_self and not is_admin:
            is_admin = int(target['is_admin'] or 0)
        db.execute('UPDATE users SET username=?, email=?, status=?, is_admin=?, is_premium=?, is_vip=? WHERE id=?', (username, email, status, is_admin, is_premium, is_vip, user_id))
        if password:
            db.execute('UPDATE users SET password_hash=? WHERE id=?', (passwords.hash(password), user_id))
    return JSONResponse({'ok': True})


@app.post('/internal/agency/demo/reset')
async def agency_demo_reset(request: Request):
    try:
        token = request.headers.get('authorization', '').removeprefix('Bearer ')
        jwt.decode(token, os.environ['SAL_VIDEO_SSO_SECRET'], algorithms=['HS256'], issuer='sal-agency', audience='sal-videos-admin', options={'require': ['exp']})
    except jwt.InvalidTokenError:
        raise HTTPException(403)
    payload = await request.json()
    demo_admin_user = str(payload.get('demo_admin_username') or 'demo-admin').strip()
    demo_admin_pass = str(payload.get('demo_admin_password') or 'DemoAdmin2026!')
    demo_user_name = str(payload.get('demo_user_username') or 'demo-user').strip()
    demo_user_pass = str(payload.get('demo_user_password') or 'DemoUser2026!')
    accounts = payload.get('accounts') or []
    preserve_usernames = {str(u).strip().casefold() for u in (payload.get('preserve_usernames') or ['admin']) if str(u).strip()}
    created_channels = []
    created_users = 0
    with database() as db:
        # 1. Alte Demo-Konten (demo_*, demo_admin, demo_user) sicher entfernen, echte Konten nie anfassen
        demo_rows = db.execute("SELECT id, username FROM users").fetchall()
        old_demo_ids = []
        for r in demo_rows:
            uname_low = str(r['username'] or '').casefold()
            if uname_low in preserve_usernames:
                continue
            if uname_low in {demo_admin_user.casefold(), demo_user_name.casefold()} or uname_low.startswith('demo_'):
                old_demo_ids.append(int(r['id']))
        for uid in old_demo_ids:
            vids = db.execute('SELECT id, filename FROM videos WHERE channel_id IN (SELECT id FROM channels WHERE user_id=?)', (uid,)).fetchall()
            db.execute('DELETE FROM playlist_videos WHERE playlist_id IN (SELECT id FROM playlists WHERE channel_id IN (SELECT id FROM channels WHERE user_id=?)) OR video_id IN (SELECT id FROM videos WHERE channel_id IN (SELECT id FROM channels WHERE user_id=?))', (uid, uid))
            db.execute('DELETE FROM playlists WHERE channel_id IN (SELECT id FROM channels WHERE user_id=?)', (uid,))
            db.execute('DELETE FROM video_comments WHERE video_id IN (SELECT id FROM videos WHERE channel_id IN (SELECT id FROM channels WHERE user_id=?))', (uid,))
            db.execute('DELETE FROM video_reactions WHERE video_id IN (SELECT id FROM videos WHERE channel_id IN (SELECT id FROM channels WHERE user_id=?))', (uid,))
            db.execute('DELETE FROM video_views WHERE video_id IN (SELECT id FROM videos WHERE channel_id IN (SELECT id FROM channels WHERE user_id=?))', (uid,))
            db.execute('DELETE FROM videos WHERE channel_id IN (SELECT id FROM channels WHERE user_id=?)', (uid,))
            db.execute('DELETE FROM channel_links WHERE channel_id IN (SELECT id FROM channels WHERE user_id=?)', (uid,))
            db.execute('DELETE FROM channel_subscriptions WHERE channel_id IN (SELECT id FROM channels WHERE user_id=?) OR user_id=?', (uid, uid))
            db.execute('DELETE FROM agency_artist_channels WHERE channel_id IN (SELECT id FROM channels WHERE user_id=?)', (uid,))
            db.execute('DELETE FROM music_artist_channels WHERE channel_id IN (SELECT id FROM channels WHERE user_id=?)', (uid,))
            db.execute('DELETE FROM channel_members WHERE user_id=? OR channel_id IN (SELECT id FROM channels WHERE user_id=?)', (uid, uid))
            db.execute('DELETE FROM channels WHERE user_id=?', (uid,))
            db.execute('DELETE FROM agency_accounts WHERE video_user_id=?', (uid,))
            db.execute('DELETE FROM notifications WHERE user_id=?', (uid,))
            db.execute('DELETE FROM users WHERE id=?', (uid,))
            for v in vids:
                if re.fullmatch(r'[a-f0-9]{32}\.(mp4|webm)', v['filename'] or ''):
                    (DATA / 'videos' / v['filename']).unlink(missing_ok=True)
        # 2. Neue Demo-Konten + Channels anlegen
        seed_list = [
            {'username': demo_admin_user, 'password': demo_admin_pass, 'email': f'{demo_admin_user}@demo.local', 'is_admin': 1, 'channel_title': 'Demo Admin Studio', 'channel_slug': 'demo_admin_studio', 'bio': 'Offizieller Demo-Admin-Kanal.'},
            {'username': demo_user_name, 'password': demo_user_pass, 'email': f'{demo_user_name}@demo.local', 'is_admin': 0, 'channel_title': 'Demo User Channel', 'channel_slug': 'demo_user_channel', 'bio': 'Beispiel-Kanal für Demo-Besucher.'},
        ] + list(accounts)
        for item in seed_list:
            uname = str(item.get('username') or '').strip()[:60]
            if not uname or uname.casefold() in preserve_usernames:
                continue
            pw = str(item.get('password') or demo_user_pass)
            email = str(item.get('email') or f'{uname}@demo.local')[:254]
            is_adm = 1 if item.get('is_admin') else 0
            if db.execute('SELECT 1 FROM users WHERE username=?', (uname,)).fetchone():
                continue
            cur = db.execute('INSERT INTO users(username, password_hash, email, status, is_admin) VALUES (?,?,?,?,?)', (uname, passwords.hash(pw), email, 'active', is_adm))
            uid = cur.lastrowid
            if not uid:
                row_u = db.execute('SELECT id FROM users WHERE username=?', (uname,)).fetchone()
                uid = row_u['id'] if row_u else None
            if not uid:
                continue
            created_users += 1
            ch_title = str(item.get('channel_title') or uname).strip()[:100]
            ch_slug = re.sub(r'[^a-z0-9_-]', '_', str(item.get('channel_slug') or uname).lower())[:45]
            if db.execute('SELECT 1 FROM channels WHERE name=?', (ch_slug,)).fetchone():
                ch_slug = f'{ch_slug}_{secrets.token_hex(2)}'
            bio = str(item.get('bio') or 'Automatisch erstellter Demo-Kanal.').strip()[:1000]
            db.execute('INSERT INTO channels(user_id, name, title, description, channel_visibility) VALUES (?,?,?,?,?)', (uid, ch_slug, ch_title, bio, 'public'))
            ch_row = db.execute('SELECT id, name, title FROM channels WHERE name=?', (ch_slug,)).fetchone()
            if ch_row:
                created_channels.append({'id': int(ch_row['id']), 'name': ch_row['name'], 'title': ch_row['title']})
    return JSONResponse({'ok': True, 'users': created_users, 'channels': created_channels})


@app.post('/internal/agency/demo/upload-video')
async def agency_demo_upload_video(request: Request, channel_id: int = Form(...), title: str = Form(...), description: str = Form(''), file: UploadFile = File(...)):
    try:
        token = request.headers.get('authorization', '').removeprefix('Bearer ')
        jwt.decode(token, os.environ['SAL_VIDEO_SSO_SECRET'], algorithms=['HS256'], issuer='sal-agency', audience='sal-videos-admin', options={'require': ['exp']})
    except jwt.InvalidTokenError:
        raise HTTPException(403)
    ext = Path(file.filename or 'demo.mp4').suffix.lower()
    if ext not in {'.mp4', '.webm'}:
        raise HTTPException(422, 'Nur .mp4 oder .webm erlaubt.')
    vid = secrets.token_hex(16)
    fname = f'{vid}{ext}'
    dest = DATA / 'videos' / fname
    dest.parent.mkdir(parents=True, exist_ok=True)
    content = await file.read()
    dest.write_bytes(content)
    with database() as db:
        if not db.execute('SELECT 1 FROM channels WHERE id=?', (channel_id,)).fetchone():
            dest.unlink(missing_ok=True)
            raise HTTPException(404, 'Channel nicht gefunden.')
        db.execute('INSERT INTO videos(id, channel_id, filename, title, description, visibility) VALUES (?,?,?,?,?,?)', (vid, channel_id, fname, title.strip()[:200] or 'Demo Video', description.strip()[:4000], 'public'))
    return JSONResponse({'ok': True, 'video_id': vid})

@app.post('/internal/agency/artist-channel')
def agency_artist_channel(request: Request, artist_id: int = Form(...), artist_name: str = Form(''),
                          artist_slug: str = Form(''), owner_agency_id: int = Form(0), channel_id: int = Form(0)):
    try:
        token = request.headers.get('authorization', '').removeprefix('Bearer ')
        claims = jwt.decode(token, os.environ['SAL_VIDEO_SSO_SECRET'], algorithms=['HS256'], issuer='sal-agency', audience='sal-videos-admin', options={'require':['exp']})
    except jwt.InvalidTokenError:
        raise HTTPException(403)
    if artist_id < 1 or len(artist_name) > 100: raise HTTPException(422)
    with database() as db:
        existing = db.execute('SELECT channel_id FROM agency_artist_channels WHERE artist_id=?', (artist_id,)).fetchone()
        if existing:
            if not channel_id or existing['channel_id'] == channel_id:
                return JSONResponse({'channel_id': existing['channel_id']})
        owner = db.execute('SELECT video_user_id FROM agency_accounts WHERE agency_user_id=?', (owner_agency_id,)).fetchone()
        admin_override = claims.get('channel_admin') is True
        if not owner and not (admin_override and channel_id):
            raise HTTPException(409, 'Das Suite-Konto muss sich zuerst bei SAL Videos anmelden.')
        if channel_id:
            channel = db.execute('SELECT id,user_id FROM channels WHERE id=?', (channel_id,)).fetchone()
            if not channel or (not admin_override and channel['user_id'] != owner['video_user_id']):
                raise HTTPException(404)
        else:
            base = artist_slug.strip().casefold()
            if not re.fullmatch(r'[a-z0-9]+(?:[-_][a-z0-9]+)*', base):
                base = re.sub(r'[^a-z0-9_-]+', '-', artist_name.lower()).strip('-_')[:26] or 'artist'
            slug = base[:64]
            if db.execute('SELECT 1 FROM channels WHERE name=?', (slug,)).fetchone():
                slug += '-' + secrets.token_hex(3)
            channel_id = db.execute('INSERT INTO channels(user_id,name,title) VALUES (?,?,?)', (owner['video_user_id'], slug, artist_name.strip() or 'Künstler')).lastrowid
        try:
            db.execute('INSERT INTO agency_artist_channels(artist_id,channel_id) VALUES (?,?) ON CONFLICT(artist_id) DO UPDATE SET channel_id=excluded.channel_id', (artist_id, channel_id))
        except sqlite3.IntegrityError:
            raise HTTPException(409, 'Channel ist bereits einem Künstler zugeordnet.')
    return JSONResponse({'channel_id': channel_id})

@app.post('/internal/agency/artist-channel/disconnect')
def agency_artist_channel_disconnect(request: Request, artist_id: int = Form(...), owner_agency_id: int = Form(0)):
    try:
        claims = jwt.decode(request.headers.get('authorization', '').removeprefix('Bearer '), os.environ['SAL_VIDEO_SSO_SECRET'],
                   algorithms=['HS256'], issuer='sal-agency', audience='sal-videos-admin', options={'require':['exp']})
    except jwt.InvalidTokenError:
        raise HTTPException(403)
    with database() as db:
        owner = db.execute('SELECT video_user_id FROM agency_accounts WHERE agency_user_id=?', (owner_agency_id,)).fetchone()
        admin_override = claims.get('channel_admin') is True
        if not owner and not admin_override:
            raise HTTPException(409, 'Das Suite-Konto ist nicht mit SAL Videos verbunden.')
        linked = db.execute('SELECT channel_id FROM agency_artist_channels WHERE artist_id=?', (artist_id,)).fetchone()
        if not linked:
            return JSONResponse({'ok': True})
        if not admin_override:
            channel = db.execute('SELECT 1 FROM channels WHERE id=? AND user_id=?', (linked['channel_id'], owner['video_user_id'])).fetchone()
            if not channel:
                raise HTTPException(403)
        db.execute('DELETE FROM agency_artist_channels WHERE artist_id=?', (artist_id,))
    return JSONResponse({'ok': True})


@app.post('/internal/agency/artist-channel/delete')
def agency_artist_channel_delete(request: Request, artist_id: int = Form(...), owner_agency_id: int = Form(0)):
    """Permanently remove the Video channel assigned to one Agency artist."""
    try:
        jwt.decode(request.headers.get('authorization', '').removeprefix('Bearer '), os.environ['SAL_VIDEO_SSO_SECRET'],
                   algorithms=['HS256'], issuer='sal-agency', audience='sal-videos-admin', options={'require':['exp']})
    except jwt.InvalidTokenError:
        raise HTTPException(403)
    if artist_id < 1:
        raise HTTPException(422)
    with database() as db:
        db.execute('BEGIN IMMEDIATE')
        linked = db.execute('SELECT channel_id FROM agency_artist_channels WHERE artist_id=?', (artist_id,)).fetchone()
        if not linked:
            return JSONResponse({'ok': True, 'deleted': False})
        channel = db.execute('SELECT * FROM channels WHERE id=?', (linked['channel_id'],)).fetchone()
        if not channel:
            db.execute('DELETE FROM agency_artist_channels WHERE artist_id=?', (artist_id,))
            return JSONResponse({'ok': True, 'deleted': False})
        videos = db.execute('SELECT id,filename,cloud_item_id FROM videos WHERE channel_id=?', (channel['id'],)).fetchall()
        db.execute('DELETE FROM playlist_videos WHERE playlist_id IN (SELECT id FROM playlists WHERE channel_id=?) OR video_id IN (SELECT id FROM videos WHERE channel_id=?)', (channel['id'], channel['id']))
        db.execute('DELETE FROM playlists WHERE channel_id=?', (channel['id'],))
        db.execute('DELETE FROM comment_reactions WHERE comment_id IN (SELECT id FROM video_comments WHERE video_id IN (SELECT id FROM videos WHERE channel_id=?))', (channel['id'],))
        db.execute('DELETE FROM video_comments WHERE video_id IN (SELECT id FROM videos WHERE channel_id=?)', (channel['id'],))
        db.execute('UPDATE video_comments SET channel_id=NULL WHERE channel_id=?', (channel['id'],))
        db.execute('DELETE FROM video_reactions WHERE video_id IN (SELECT id FROM videos WHERE channel_id=?)', (channel['id'],))
        db.execute('DELETE FROM video_views WHERE video_id IN (SELECT id FROM videos WHERE channel_id=?)', (channel['id'],))
        db.execute('DELETE FROM content_reports WHERE channel_id=? OR video_id IN (SELECT id FROM videos WHERE channel_id=?)', (channel['id'], channel['id']))
        db.execute('DELETE FROM podcast_episodes WHERE podcast_id IN (SELECT id FROM podcasts WHERE channel_id=?) OR video_id IN (SELECT id FROM videos WHERE channel_id=?)', (channel['id'], channel['id']))
        db.execute('DELETE FROM podcasts WHERE channel_id=?', (channel['id'],))
        db.execute('DELETE FROM channel_posts WHERE channel_id=?', (channel['id'],))
        db.execute('DELETE FROM videos WHERE channel_id=?', (channel['id'],))
        db.execute('DELETE FROM channel_links WHERE channel_id=?', (channel['id'],))
        db.execute('DELETE FROM channel_subscriptions WHERE channel_id=?', (channel['id'],))
        db.execute('DELETE FROM channel_profile_subscriptions WHERE channel_id=? OR subscriber_channel_id=?', (channel['id'], channel['id']))
        db.execute('DELETE FROM agency_artist_channels WHERE artist_id=?', (artist_id,))
        db.execute('DELETE FROM channel_members WHERE channel_id=?', (channel['id'],))
        db.execute('DELETE FROM channel_team_invites WHERE channel_id=?', (channel['id'],))
        db.execute('DELETE FROM channels WHERE id=?', (channel['id'],))
    for video in videos:
        video_id = video['id']
        if re.fullmatch(r'[a-f0-9]{32}', video_id) and not video['cloud_item_id']:
            if re.fullmatch(re.escape(video_id) + r'\.(mp4|webm)', video['filename']):
                (DATA / 'videos' / video['filename']).unlink(missing_ok=True)
            for image in (DATA / 'images').glob(video_id + '-*.jpg'):
                if re.fullmatch(re.escape(video_id) + r'-(?:[0-2]|[a-f0-9]{32})\.jpg', image.name):
                    image.unlink(missing_ok=True)
    for name in (channel['avatar'], channel['banner']):
        if re.fullmatch(r'[a-f0-9]{32}\.jpg', name):
            (DATA / 'images' / name).unlink(missing_ok=True)
    if re.fullmatch(r'[a-f0-9]{32}\.png', channel['watermark']):
        (DATA / 'images' / channel['watermark']).unlink(missing_ok=True)
    return JSONResponse({'ok': True, 'deleted': True})

def save_image(file: UploadFile, path: Path):
    data = file.file.read(8 * 1024 * 1024 + 1)
    if len(data) > 8 * 1024 * 1024:
        raise HTTPException(413, 'Das Bild darf höchstens 8 MiB groß sein.')
    from io import BytesIO
    try:
        with Image.open(BytesIO(data), formats=['JPEG', 'PNG', 'WEBP']) as image:
            if image.width * image.height > 16_000_000:
                raise HTTPException(413, 'Das Bild ist zu groß.')
            image.thumbnail((1280, 1280))
            if path.suffix.lower() == '.webp':
                image.convert('RGB').save(path, 'WEBP', quality=82, method=4)
            else:
                image.convert('RGB').save(path, 'JPEG', quality=86)
    except (UnidentifiedImageError, Image.DecompressionBombError, OSError, ValueError) as exc:
        raise HTTPException(422, 'Bitte ein gültiges JPG-, PNG- oder WebP-Bild auswählen.') from exc

@app.get('/channels/{channel_id}/watermark')
def channel_watermark(channel_id: int, request: Request):
    user = current(request) if request.session.get('uid') else None
    with database() as db:
        require_channel_visibility(db, channel_id, user)
        channel = db.execute('SELECT watermark FROM channels WHERE id=?', (channel_id,)).fetchone()
    if not channel or not re.fullmatch(r'[a-f0-9]{32}\.png', channel['watermark']):
        raise HTTPException(404)
    path = DATA / 'images' / channel['watermark']
    if not path.is_file():
        raise HTTPException(404)
    return FileResponse(path, media_type='image/png', headers={'Cache-Control': 'no-cache', 'X-Content-Type-Options': 'nosniff'})


@app.post('/my/watermark')
def set_watermark(request: Request, image: UploadFile = File(...)):
    user = current(request)
    if not user:
        raise HTTPException(401)
    channel = active_channel(request, user)
    if not channel:
        raise HTTPException(404)
    data = image.file.read(4 * 1024 * 1024 + 1)
    if len(data) > 4 * 1024 * 1024:
        raise HTTPException(413, 'Das Wasserzeichen darf höchstens 4 MiB groß sein.')
    from io import BytesIO
    try:
        with Image.open(BytesIO(data), formats=['JPEG', 'PNG', 'WEBP', 'GIF']) as source:
            if source.width * source.height > 16_000_000:
                raise HTTPException(413, 'Das Bild ist zu groß.')
            if getattr(source, 'n_frames', 1) != 1:
                raise HTTPException(422, 'Bitte ein nicht animiertes Bild auswählen.')
            converted = source.convert('RGBA')
            converted.thumbnail((512, 512))
            output = BytesIO()
            converted.save(output, 'PNG')
    except (UnidentifiedImageError, Image.DecompressionBombError, OSError, ValueError) as exc:
        raise HTTPException(422, 'Bitte ein gültiges JPG-, PNG-, WebP- oder statisches GIF-Bild auswählen.') from exc
    folder = DATA / 'images'
    folder.mkdir(exist_ok=True)
    name = secrets.token_hex(16) + '.png'
    (folder / name).write_bytes(output.getvalue())
    try:
        with database() as db:
            db.execute('BEGIN IMMEDIATE')
            previous = db.execute('SELECT watermark FROM channels WHERE id=? AND user_id=?', (channel['id'], channel['user_id'])).fetchone()
            if not previous:
                raise HTTPException(404)
            db.execute('UPDATE channels SET watermark=? WHERE id=? AND user_id=?', (name, channel['id'], channel['user_id']))
    except (sqlite3.Error, HTTPException):
        (folder / name).unlink(missing_ok=True)
        raise
    if re.fullmatch(r'[a-f0-9]{32}\.png', previous['watermark']):
        (folder / previous['watermark']).unlink(missing_ok=True)
    return RedirectResponse(PREFIX + '/studio?tab=channel#watermark', status_code=303)


@app.post('/my/watermark/settings')
def set_watermark_settings(request: Request, mode: str = Form(...), start: int = Form(0)):
    user = current(request)
    if not user:
        raise HTTPException(401)
    channel = active_channel(request, user)
    if not channel:
        raise HTTPException(404)
    if mode not in {'entire', 'custom', 'end'} or not 0 <= start <= 864000:
        raise HTTPException(422, 'Ungültiger Anzeigezeitpunkt.')
    with database() as db:
        db.execute('UPDATE channels SET watermark_mode=?,watermark_start=? WHERE id=? AND user_id=?', (mode, start, channel['id'], channel['user_id']))
    return RedirectResponse(PREFIX + '/studio?tab=channel#watermark', status_code=303)


@app.post('/my/watermark/remove')
def remove_watermark(request: Request):
    user = current(request)
    if not user:
        raise HTTPException(401)
    channel = active_channel(request, user)
    if not channel:
        raise HTTPException(404)
    with database() as db:
        db.execute('BEGIN IMMEDIATE')
        previous = db.execute('SELECT watermark FROM channels WHERE id=? AND user_id=?', (channel['id'], channel['user_id'])).fetchone()
        if not previous:
            raise HTTPException(404)
        db.execute('UPDATE channels SET watermark="" WHERE id=? AND user_id=?', (channel['id'], channel['user_id']))
    if re.fullmatch(r'[a-f0-9]{32}\.png', previous['watermark']):
        (DATA / 'images' / previous['watermark']).unlink(missing_ok=True)
    return RedirectResponse(PREFIX + '/studio?tab=channel#watermark', status_code=303)

@app.get('/channels/{channel_id}/avatar')
def channel_avatar(channel_id: int, request: Request):
    with database() as db:
        visibility = require_channel_visibility(db, channel_id, current(request) if request.session.get('uid') else None)
    from modules.cache_layer import media_meta_cache
    def _load():
        with database() as db:
            row = db.execute('SELECT avatar FROM channels WHERE id=?', (channel_id,)).fetchone()
            return row['avatar'] if row else ''
    avatar_name = media_meta_cache.get_or_set(f'avatar:{channel_id}', 60.0, _load)
    if not avatar_name or not re.fullmatch(r'[a-f0-9]{32}\.(?:jpg|webp)', avatar_name):
        raise HTTPException(404)
    path = DATA / 'images' / avatar_name
    if not path.is_file():
        raise HTTPException(404)
    mt = 'image/webp' if avatar_name.endswith('.webp') else 'image/jpeg'
    cc = 'no-cache' if visibility == 'public' else 'private, no-store'
    return FileResponse(path, media_type=mt, headers={'X-Content-Type-Options': 'nosniff', 'Cache-Control': cc})

@app.post('/my/avatar')
def set_avatar(request: Request, image: UploadFile = File(...)):
    user = current(request)
    if not user:
        raise HTTPException(401)
    channel = active_channel(request, user)
    if not channel:
        raise HTTPException(404)
    with database() as db:
        linked = db.execute('SELECT artist_id FROM music_artist_channels WHERE channel_id=?', (channel['id'],)).fetchone()
    if linked:
        raise HTTPException(409, 'Das Profilbild dieses verknüpften Kanals wird in SAL Music verwaltet.')
    folder = DATA / 'images'
    folder.mkdir(exist_ok=True)
    name = secrets.token_hex(16) + '.jpg'
    save_image(image, folder / name)
    with database() as db:
        db.execute('UPDATE channels SET avatar=? WHERE id=? AND user_id=?', (name, channel['id'], channel['user_id']))
    if re.fullmatch(r'[a-f0-9]{32}\.jpg', channel['avatar']):
        (folder / channel['avatar']).unlink(missing_ok=True)
    from modules.cache_layer import invalidate_media_meta, invalidate_feed_cache
    invalidate_media_meta(channel_id=channel['id'])
    invalidate_feed_cache()
    return RedirectResponse(PREFIX + '/studio?tab=channel', status_code=303)


@app.post('/my/avatar/remove')
def remove_avatar(request: Request):
    user = current(request)
    if not user:
        raise HTTPException(401)
    channel = active_channel(request, user)
    if not channel:
        raise HTTPException(404)
    with database() as db:
        if db.execute('SELECT 1 FROM music_artist_channels WHERE channel_id=?', (channel['id'],)).fetchone():
            raise HTTPException(409, 'Das Profilbild dieses verknüpften Kanals wird in SAL Music verwaltet.')
        db.execute('UPDATE channels SET avatar="" WHERE id=? AND user_id=?', (channel['id'], channel['user_id']))
    if re.fullmatch(r'[a-f0-9]{32}\.jpg', channel['avatar']):
        (DATA / 'images' / channel['avatar']).unlink(missing_ok=True)
    from modules.cache_layer import invalidate_media_meta, invalidate_feed_cache
    invalidate_media_meta(channel_id=channel['id'])
    invalidate_feed_cache()
    return RedirectResponse(PREFIX + '/studio?tab=channel', status_code=303)

@app.get('/channels/{channel_id}/banner')
def channel_banner(channel_id: int, request: Request):
    with database() as db:
        visibility = require_channel_visibility(db, channel_id, current(request) if request.session.get('uid') else None)
    from modules.cache_layer import media_meta_cache
    def _load():
        with database() as db:
            row = db.execute('SELECT banner FROM channels WHERE id=?', (channel_id,)).fetchone()
            return row['banner'] if row else ''
    banner_name = media_meta_cache.get_or_set(f'banner:{channel_id}', 60.0, _load)
    if not banner_name or not re.fullmatch(r'[a-f0-9]{32}\.(?:jpg|webp)', banner_name):
        raise HTTPException(404)
    path = DATA / 'images' / banner_name
    if not path.is_file():
        raise HTTPException(404)
    mt = 'image/webp' if banner_name.endswith('.webp') else 'image/jpeg'
    cc = 'no-cache' if visibility == 'public' else 'private, no-store'
    return FileResponse(path, media_type=mt, headers={'X-Content-Type-Options': 'nosniff', 'Cache-Control': cc})

@app.post('/my/banner')
def set_banner(request: Request, image: UploadFile = File(...)):
    user = current(request)
    if not user:
        raise HTTPException(401)
    selected = active_channel(request, user)
    if not selected:
        raise HTTPException(404)
    with database() as db:
        linked = db.execute('SELECT artist_id FROM music_artist_channels WHERE channel_id=?', (selected['id'],)).fetchone()
    if linked:
        raise HTTPException(409, 'Das Titelbild dieses verknüpften Kanals wird in SAL Music verwaltet.')
    folder = DATA / 'images'
    folder.mkdir(exist_ok=True)
    name = secrets.token_hex(16) + '.jpg'
    save_image(image, folder / name)
    with database() as db:
        db.execute('UPDATE channels SET banner=? WHERE id=? AND user_id=?', (name, selected['id'], selected['user_id']))
    if re.fullmatch(r'[a-f0-9]{32}\.jpg', selected['banner']):
        (folder / selected['banner']).unlink(missing_ok=True)
    from modules.cache_layer import invalidate_media_meta
    invalidate_media_meta(channel_id=selected['id'])
    return RedirectResponse(PREFIX + '/studio?tab=channel', status_code=303)


@app.post('/my/banner/remove')
def remove_banner(request: Request):
    user = current(request)
    if not user:
        raise HTTPException(401)
    channel = active_channel(request, user)
    if not channel:
        raise HTTPException(404)
    with database() as db:
        if db.execute('SELECT 1 FROM music_artist_channels WHERE channel_id=?', (channel['id'],)).fetchone():
            raise HTTPException(409, 'Das Titelbild dieses verknüpften Kanals wird in SAL Music verwaltet.')
        db.execute('UPDATE channels SET banner="" WHERE id=? AND user_id=?', (channel['id'], channel['user_id']))
    if re.fullmatch(r'[a-f0-9]{32}\.jpg', channel['banner']):
        (DATA / 'images' / channel['banner']).unlink(missing_ok=True)
    from modules.cache_layer import invalidate_media_meta
    invalidate_media_meta(channel_id=channel['id'])
    return RedirectResponse(PREFIX + '/studio?tab=channel', status_code=303)


HOME_PAGE_SIZE = 12


def _format_home_metrics(video):
    from video_metrics import video_metrics
    raw_date = video['published_at'] or video['created_at'] or ''
    try:
        date_text = datetime.fromisoformat(raw_date.replace('Z', '+00:00')).strftime('%d.%m.%Y')
    except (ValueError, TypeError):
        date_text = ''
    return video_metrics(video) + (f'<small class="video-date">{date_text}</small>' if date_text else '')


def _render_home_video_card(video):
    thumb_ver = quote(str(video['thumbnail'] or '')[-12:], safe='')
    av_ver = quote(str(video['avatar'] or '')[-12:], safe='')
    thumbnail = (
        f'<img src="{PREFIX}/api/videos/{video["id"]}/thumbnail?v={thumb_ver}" alt="" loading="lazy" decoding="async">'
        if video['thumbnail'] else '<span class="home-placeholder">▶</span>'
    )
    avatar = (
        f'<img class="home-avatar" src="{PREFIX}/channels/{video["channel_id"]}/avatar?v={av_ver}" alt="" loading="lazy" decoding="async">'
        if video['avatar'] else f'<span class="home-avatar home-initial">{escape(video["channel_title"][:1].upper())}</span>'
    )
    return (
        f'<article class="home-video">'
        f'<a href="{PREFIX}/watch/{video["id"]}" class="home-thumbnail">{thumbnail}</a>'
        f'<div class="home-meta">{avatar}<div>'
        f'<a class="home-title" href="{PREFIX}/watch/{video["id"]}"><strong>{escape(video["title"])}</strong></a>'
        f'<a class="home-channel" href="{PREFIX}/@{escape(video["channel_name"], quote=True)}">{escape(video["channel_title"])}</a>'
        f'{_format_home_metrics(video)}'
        f'</div><span class="video-more">⋮</span></div></article>'
    )


def _fetch_home_videos_page(offset: int, limit: int):
    from modules.cache_layer import feed_cache
    safe_offset = max(0, int(offset))
    safe_limit = max(1, min(48, int(limit)))
    cache_key = f'home_videos:{safe_offset}:{safe_limit}'

    def _load():
        with database() as db:
            total = int(
                db.execute("SELECT COUNT(*) FROM videos JOIN channels ON channels.id=videos.channel_id WHERE channels.channel_visibility='public' AND videos.visibility='public' AND is_short=0 AND COALESCE(is_movie,0)=0").fetchone()[0]
            )
            rows = db.execute(
                '''SELECT videos.id,videos.title,videos.thumbnail,videos.created_at,videos.published_at,videos.is_short,
                          channels.id AS channel_id,channels.name AS channel_name,channels.title AS channel_title,channels.avatar,
                          (SELECT count(*) FROM video_views vv WHERE vv.video_id=videos.id) + videos.view_boost AS view_count,
                          (SELECT count(*) FROM video_reactions r WHERE r.video_id=videos.id AND r.value=1) + videos.like_boost AS like_count,
                          (SELECT count(*) FROM video_reactions r WHERE r.video_id=videos.id AND r.value=-1) AS dislike_count,
                          (SELECT count(*) FROM video_comments c WHERE c.video_id=videos.id) AS comment_count
                   FROM videos JOIN channels ON channels.id=videos.channel_id
                   WHERE channels.channel_visibility='public' AND videos.visibility='public' AND videos.is_short=0 AND COALESCE(videos.is_movie,0)=0
                   ORDER BY videos.created_at DESC,videos.id DESC
                   LIMIT ? OFFSET ?''',
                (safe_limit, safe_offset),
            ).fetchall()
        cards_html = ''.join(_render_home_video_card(dict(v)) for v in rows)
        return {'total': total, 'count': len(rows), 'html': cards_html}

    return feed_cache.get_or_set(cache_key, 30.0, _load)


def _fetch_home_shorts_shelf():
    from modules.cache_layer import feed_cache

    def _load():
        with database() as db:
            rows = db.execute(
                '''SELECT videos.id,videos.title,videos.thumbnail,videos.created_at,videos.published_at,videos.is_short,
                          channels.id AS channel_id,channels.name AS channel_name,channels.title AS channel_title,channels.avatar,
                          (SELECT count(*) FROM video_views vv WHERE vv.video_id=videos.id) + videos.view_boost AS view_count,
                          (SELECT count(*) FROM video_reactions r WHERE r.video_id=videos.id AND r.value=1) + videos.like_boost AS like_count,
                          (SELECT count(*) FROM video_reactions r WHERE r.video_id=videos.id AND r.value=-1) AS dislike_count,
                          (SELECT count(*) FROM video_comments c WHERE c.video_id=videos.id) AS comment_count
                   FROM videos JOIN channels ON channels.id=videos.channel_id
                   WHERE channels.channel_visibility='public' AND videos.visibility='public' AND videos.is_short=1
                   ORDER BY videos.created_at DESC,videos.id DESC
                   LIMIT 12'''
            ).fetchall()
        items = []
        for row in rows:
            v = dict(row)
            tv = quote(str(v['thumbnail'] or '')[-12:], safe='')
            items.append(
                f'<a class="short-tile" href="{PREFIX}/shorts?start={v["id"]}">'
                f'<img src="{PREFIX}/api/videos/{v["id"]}/thumbnail?v={tv}" alt="" loading="lazy" decoding="async">'
                f'<strong>{escape(v["title"])}</strong><small>{escape(v["channel_title"])}</small>{_format_home_metrics(v)}</a>'
            )
        return ''.join(items)

    return feed_cache.get_or_set('home_shorts:12', 30.0, _load)


@app.get('/api/home/videos')
def api_home_videos(offset: int = 0, limit: int = HOME_PAGE_SIZE):
    safe_offset = max(0, int(offset))
    safe_limit = max(1, min(36, int(limit)))
    chunk = _fetch_home_videos_page(safe_offset, safe_limit)
    next_offset = safe_offset + chunk['count']
    return JSONResponse(
        {
            'ok': True,
            'html': chunk['html'],
            'loaded': next_offset,
            'count': chunk['count'],
            'total': chunk['total'],
            'has_more': next_offset < chunk['total'],
            'next_offset': next_offset,
        },
        headers={'Cache-Control': 'no-cache'},
    )


@app.get('/')
def home(request: Request, page_num: int = 1):
    from modules.packages import effective_user_entitlements

    user = current(request)
    try:
        req_page = max(1, int(request.query_params.get('page', page_num) or 1))
    except ValueError:
        req_page = 1
    initial_limit = HOME_PAGE_SIZE * min(req_page, 5)
    video_chunk = _fetch_home_videos_page(0, initial_limit)
    short_items = _fetch_home_shorts_shelf()
    with database() as db:
        featured = db.execute("""WITH candidates AS (
            SELECT v.id, v.title, v.thumbnail, c.id AS channel_id, c.name AS channel_name,
                   c.title AS channel_title, c.avatar, c.user_id,
                   ROW_NUMBER() OVER (PARTITION BY c.user_id ORDER BY v.created_at DESC, v.id DESC) AS position
            FROM users u JOIN creator_addon_plans a ON a.slug=u.creator_addon_slug
            JOIN channels c ON c.user_id=u.id JOIN videos v ON v.channel_id=c.id
            WHERE c.channel_visibility='public' AND u.status='active' AND a.active=1 AND (a.recommend_channel=1 OR a.recommend_video=1)
              AND v.visibility='public' AND v.is_short=0 AND COALESCE(v.is_movie,0)=0
        ) SELECT * FROM candidates WHERE position=1 ORDER BY user_id""").fetchall()
        boosts = {int(row['user_id']): effective_user_entitlements(db, int(row['user_id'])) for row in featured}
        active_cutoff = int(time.time()) - 35
        live_streams = db.execute('''SELECT s.channel_id,s.title,
            COALESCE(s.live_views_count,0) AS live_views_count,
            COALESCE(s.live_likes_count,0) AS live_likes_count,
            (SELECT count(*) FROM live_stream_viewers lv WHERE lv.channel_id=s.channel_id AND lv.last_seen>=?) AS active_viewers,
            c.name AS channel_name,c.title AS channel_title,c.avatar,c.user_id,
            COALESCE(a.recommend_live,0) AS boost_candidate
            FROM channel_live_settings s
            JOIN channels c ON c.id=s.channel_id
            LEFT JOIN users u ON u.id=c.user_id AND u.status='active'
            LEFT JOIN creator_addon_plans a ON a.slug=u.creator_addon_slug AND a.active=1
            WHERE c.channel_visibility='public' AND s.enabled=1 AND s.live_public=1
              AND NOT EXISTS (SELECT 1 FROM channel_club_live private_live WHERE private_live.channel_id=s.channel_id)
            ORDER BY (COALESCE(s.live_likes_count,0) * 2 + COALESCE(s.live_views_count,0) + (SELECT count(*) FROM live_stream_viewers lv WHERE lv.channel_id=s.channel_id AND lv.last_seen>=?) * 10) DESC, s.channel_id ASC''',
            (active_cutoff, active_cutoff),
        ).fetchall()
        for stream in live_streams:
            owner = int(stream['user_id'])
            if stream['boost_candidate'] and owner not in boosts:
                boosts[owner] = effective_user_entitlements(db, owner)

    def boosted_cards(field, is_video):
        candidates = [row for row in featured if boosts[int(row['user_id'])][field]]
        if not candidates:
            return ""
        # Rotate limited placements so the same accounts do not always appear first.
        index = (int(time.time()) // 86400 * 2) % len(candidates)
        cards = []
        for row in (candidates[index:] + candidates[:index])[:2]:
            if is_video:
                href = f'{PREFIX}/watch/{quote(row["id"])}'
                title = row["title"]
                src = f'{PREFIX}/api/videos/{quote(row["id"])}/thumbnail' if row["thumbnail"] else ""
            else:
                href = f'{PREFIX}/@{quote(row["channel_name"], safe="")}'
                title = row["channel_title"]
                src = f'{PREFIX}/channels/{row["channel_id"]}/avatar' if row["avatar"] else ""
            thumbnail = (f'<img src="{src}" alt="" loading="lazy">' if src else
                         '<span class="home-placeholder" aria-hidden="true">▶</span>')
            cards.append(f'<a href="{href}" class="home-title"><div class="home-thumbnail">{thumbnail}</div>'
                         f'<strong>{escape(title)}</strong></a>')
        heading = 'Hervorgehobene Videos' if is_video else 'Hervorgehobene Kanäle'
        return f'<section><h2>{heading} <small>· Boost</small></h2><div class="home-grid">{"".join(cards)}</div></section>'

    featured_shelves = boosted_cards('recommend_channel', False) + boosted_cards('recommend_video', True)

    styles = '''<style>
      .home-feed-wrap{max-width:1520px;margin:0 auto}
      .feed-head{display:flex;align-items:center;justify-content:space-between;gap:16px;margin:0 0 22px}.feed-head h2{margin:0}
      .feed-chips{display:flex;gap:8px;flex-wrap:wrap}.feed-chip{padding:8px 14px;border-radius:9px;background:#f1f1f1;font-weight:600}.feed-chip.active{background:#171717;color:#fff}
      .home-grid{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:28px 18px}
      .home-thumbnail,.home-thumbnail img,.home-placeholder{display:block;width:100%;aspect-ratio:16/9;border-radius:11px;object-fit:cover}
      .home-thumbnail{background:#e5e5e5;overflow:hidden}.home-thumbnail:hover img{transform:scale(1.02)}.home-thumbnail img{transition:transform .18s}
      .home-placeholder{display:grid;place-items:center;background:#242424;font-size:42px;color:#fff}
      .home-meta{display:grid;grid-template-columns:40px minmax(0,1fr) 22px;gap:12px;margin-top:12px}
      .home-title{display:block;line-height:1.35;display:-webkit-box;-webkit-line-clamp:2;-webkit-box-orient:vertical;overflow:hidden}.home-title strong{font-size:15px}
      .home-avatar{width:38px;height:38px;object-fit:cover;border-radius:50%;flex:none}.home-initial{display:grid;place-items:center;background:#7156a6;color:#fff}
      .home-channel,.home-meta small{display:block;color:#606060;margin-top:4px;font-size:13px}
      .video-metrics{display:flex;flex-wrap:wrap;gap:3px 8px;color:#606060;font-size:12px;line-height:1.45;margin-top:5px}.video-metrics span{white-space:nowrap}
      .video-more{font-size:22px;line-height:20px;text-align:center}
      .home-load-more{display:flex;flex-direction:column;align-items:center;gap:10px;margin:30px 0 12px}
      .home-load-more small{color:#64748b;font-size:13px}
      .home-load-more button{min-width:220px}
      .short-shelf-head{display:flex;align-items:center;justify-content:space-between;gap:12px;margin:6px 0 4px}
      .short-shelf-head h2{margin:0}
      @media(max-width:1360px){.home-grid{grid-template-columns:repeat(3,minmax(0,1fr))}}
      @media(max-width:960px){.home-grid{grid-template-columns:repeat(2,minmax(0,1fr))}}
      @media(max-width:680px){.home-grid{grid-template-columns:1fr;gap:22px}.feed-head{display:block}.feed-chips{margin-top:13px}}
    </style>''' + (
        '<div class="home-feed-wrap">'
        '<section class="feed-head"><div><h2>Neu für dich</h2><p>Aktuelle Videos aus der SAL-Community</p></div>'
        '<nav class="feed-chips"><span class="feed-chip active">Alle</span>'
        f'<a class="feed-chip" href="{PREFIX}/shorts">Shorts</a>'
        f'<a class="feed-chip" href="{PREFIX}/explore/channels">Kanäle</a></nav></section>'
    )
    short_shelf = (
        '<style>.short-shelf{display:flex;gap:14px;overflow-x:auto;padding:8px 0 24px}.short-tile{flex:0 0 165px;display:grid;gap:5px}.short-tile img{width:100%;aspect-ratio:9/16;object-fit:cover;border-radius:12px;background:#222}.short-tile small{color:#888}</style>'
        f'<div class="short-shelf-head"><h2>Shorts</h2><a class="feed-chip" href="{PREFIX}/shorts">Alle Shorts →</a></div>'
        '<div class="short-shelf">' + short_items + '</div>'
    ) if short_items else ''
    ready = live_ready_paths() if live_streams else set()

    def live_card(stream, rank_idx=0, boosted=False):
        cid = stream['channel_id']
        live_href = f"{PREFIX}/@{quote(stream['channel_name'])}/live" if stream['channel_name'] else f"{PREFIX}/live/{cid}"
        avatar = f'<img src="{PREFIX}/channels/{cid}/avatar" alt="" loading="lazy" decoding="async">' if stream['avatar'] else f'<span>{escape(stream["channel_title"][:1].upper())}</span>'
        lv = int(stream['live_views_count'] or 0)
        ll = int(stream['live_likes_count'] or 0)
        av = int(stream['active_viewers'] or 0)
        hot_badge = '<em style="position:absolute;top:10px;left:10px;z-index:3;font-style:normal;background:linear-gradient(135deg,#f59e0b,#e11d48);color:#fff;border-radius:999px;padding:3px 9px;font-size:11px;font-weight:800;box-shadow:0 4px 12px rgba(0,0,0,.4)">🔥 Empfohlen</em>' if (rank_idx == 0 and (ll >= 10 or lv >= 5 or av >= 2)) else ''
        if boosted:
            hot_badge = '<em style="position:absolute;top:10px;left:10px;z-index:3;background:#831843;color:#fff;border-radius:999px;padding:3px 9px;font-size:11px;font-style:normal">Livestream-Boost</em>'
        return f'''<article class="live-feed-card"><div class="live-feed-preview"><iframe src="{PREFIX}/live/{cid}/embed?preview=1" title="Live-Vorschau {escape(stream['title'], quote=True)}" loading="lazy" scrolling="no" allow="autoplay"></iframe><a href="{live_href}" aria-label="Livestream {escape(stream['title'], quote=True)} ansehen"></a>{hot_badge}<b>LIVE · 👁 {av} · ❤️ {ll}</b></div><div class="live-feed-meta"><div class="live-avatar">{avatar}<small>LIVE</small></div><div><a href="{live_href}"><strong>{escape(stream['title'])}</strong></a><p>{escape(stream['channel_title'])} · ▶ {lv} Aufrufe · ❤️ {ll}</p></div></div></article>'''

    ready_live_streams = [stream for stream in live_streams if f'video-{stream["channel_id"]}' in ready]
    boosted_streams = []
    boosted_owners = set()
    for stream in ready_live_streams:
        owner = int(stream['user_id'])
        if stream['boost_candidate'] and owner not in boosted_owners and boosts[owner]['recommend_live']:
            boosted_streams.append(stream)
            boosted_owners.add(owner)
            if len(boosted_streams) == 2:
                break
    remaining = [stream for stream in ready_live_streams if stream not in boosted_streams]
    live_cards = ''.join(live_card(stream, boosted=True) for stream in boosted_streams)
    live_cards += ''.join(live_card(stream, idx) for idx, stream in enumerate(remaining))
    live_shelf = (
        '<style>.live-feed-preview{position:relative;aspect-ratio:16/9;background:#111;border-radius:12px;overflow:hidden}.live-feed-preview iframe,.live-feed-preview>a{position:absolute;inset:0;width:100%;height:100%;border:0}.live-feed-preview>a{z-index:2}.live-feed-preview b{position:absolute;bottom:10px;left:10px;z-index:3;background:#e11d48;color:white;border-radius:6px;padding:3px 8px;font-size:11.5px;font-weight:800}.live-feed-meta{display:flex;gap:12px;align-items:center;margin:14px 0}.live-feed-meta p{margin:4px 0;color:#666;font-size:13px}.live-avatar{position:relative;flex:none;width:50px;height:50px;border:3px solid #e11d48;border-radius:50%;display:grid;place-items:center;background:#333;color:#fff}.live-avatar img{width:100%;height:100%;border-radius:50%;object-fit:cover}.live-avatar small{position:absolute;bottom:-8px;background:#e11d48;color:#fff;border-radius:4px;font-size:9px;padding:1px 5px}</style>'
        '<h2>🔥 Jetzt live</h2><div class="home-grid">' + live_cards + '</div>'
    ) if live_cards else ''

    loaded_count = video_chunk['count']
    total_count = video_chunk['total']
    has_more = loaded_count < total_count
    load_more_html = ''
    if total_count > 0:
        btn_html = (
            f'<button type="button" id="home-load-more-btn" data-next-offset="{loaded_count}" data-limit="{HOME_PAGE_SIZE}">Mehr Videos laden</button>'
            f'<noscript><a class="button" href="{PREFIX}/?page={req_page + 1}">Mehr Videos laden</a></noscript>'
            if has_more else ''
        )
        load_more_html = (
            f'<div class="home-load-more" id="home-load-more-wrap">'
            f'<small id="home-load-more-info">{loaded_count} von {total_count} Videos angezeigt</small>'
            f'{btn_html}</div>'
            f'<script>(()=>{{const btn=document.getElementById("home-load-more-btn"),grid=document.getElementById("home-videos-grid"),info=document.getElementById("home-load-more-info");if(!btn||!grid)return;let busy=false;btn.addEventListener("click",async()=>{{if(busy)return;busy=true;const orig=btn.textContent;btn.disabled=true;btn.textContent="Lädt weitere Videos …";try{{const off=Number(btn.dataset.nextOffset||0),lim=Number(btn.dataset.limit||{HOME_PAGE_SIZE});const res=await fetch("{PREFIX}/api/home/videos?offset="+off+"&limit="+lim,{{credentials:"same-origin"}});if(!res.ok)throw Error("HTTP "+res.status);const data=await res.json();if(data.html)grid.insertAdjacentHTML("beforeend",data.html);if(info)info.textContent=data.loaded+" von "+data.total+" Videos angezeigt";if(data.has_more){{btn.dataset.nextOffset=String(data.next_offset);btn.disabled=false;btn.textContent=orig;}}else{{btn.remove();}}}}catch(_){{btn.disabled=false;btn.textContent="Erneut versuchen";}}finally{{busy=false;}}}});}})();</script>'
        )

    videos_block = (
        '<div class="home-grid" id="home-videos-grid">' + video_chunk['html'] + '</div>' + load_more_html
        if video_chunk['html'] else '<p>Noch keine öffentlichen Videos vorhanden.</p>'
    )
    return page('Entdecken', styles + live_shelf + featured_shelves + short_shelf + videos_block + '</div>', user['username'] if user else None)

@app.get('/shorts')
def shorts_feed(request: Request, start: str = ''):
    user = current(request)
    with database() as db:
        shorts = db.execute("""SELECT videos.id,videos.title,channels.id AS channel_id,channels.name AS channel_name,channels.title AS channel_title,channels.avatar AS channel_avatar,
                               related.id AS related_id,related.title AS related_title,
                               (SELECT count(*) FROM video_reactions r WHERE r.video_id=videos.id AND r.value=1)+videos.like_boost AS likes,
                               (SELECT count(*) FROM video_reactions r WHERE r.video_id=videos.id AND r.value=-1) AS dislikes,
                               (SELECT count(*) FROM video_comments c WHERE c.video_id=videos.id) AS comments,
                               COALESCE((SELECT value FROM video_reactions r WHERE r.video_id=videos.id AND r.user_id=?),0) AS my_vote
                               FROM videos JOIN channels ON channels.id=videos.channel_id
                               LEFT JOIN videos related ON related.id=videos.related_video_id AND related.is_short=0 AND related.visibility='public' AND related.channel_id=videos.channel_id
                               WHERE channels.channel_visibility='public' AND videos.visibility='public' AND videos.is_short=1
                               ORDER BY (CASE WHEN videos.id=? THEN 0 ELSE 1 END), videos.created_at DESC, videos.id DESC
                               LIMIT 30""", (user['id'] if user else None, start or '')).fetchall()
    items = list(shorts)
    total = len(items)
    def short_card(v, idx=0):
        if user:
            actions = (
                f'<button type="button" data-short-vote="1" aria-label="Gef&#228;llt mir" aria-pressed="{str(v["my_vote"] == 1).lower()}"><span class="sa-ico">&#128077;</span><span class="sa-lbl">{v["likes"]}</span></button>'
                f'<button type="button" data-short-vote="-1" aria-label="Gef&#228;llt mir nicht" aria-pressed="{str(v["my_vote"] == -1).lower()}"><span class="sa-ico">&#128078;</span><span class="sa-lbl">{v["dislikes"]}</span></button>'
            )
        else:
            actions = f'<a class="sa-link" href="{PREFIX}/login"><span class="sa-ico">&#128077;</span><span class="sa-lbl">{v["likes"]}</span></a>'
        comment_form = ('<form data-short-comment-form><input type="hidden" name="parent_id" value="0"><div class="sc-reply-bar" data-reply-bar hidden><span data-reply-target></span><button type="button" data-reply-cancel>✕</button></div><div class="sc-input-row"><textarea name="body" maxlength="3000" required rows="2" placeholder="Kommentar schreiben …"></textarea><button type="submit">Senden</button></div></form>' if user else f'<p class="sc-login-hint"><a href="{PREFIX}/login">Zum Kommentieren anmelden</a></p>')
        related_link = f'<a class="short-related" href="{PREFIX}/watch/{v["related_id"]}">▶ {escape(v["related_title"])}</a>' if v['related_id'] else ''
        ch_label = v['channel_title'] or v['channel_name']
        if v['channel_avatar']:
            avatar_html = f'<img class="short-ch-avatar" src="{PREFIX}/channels/{v["channel_id"]}/avatar" alt="" loading="lazy">'
        else:
            avatar_html = f'<span class="short-ch-avatar short-ch-avatar-ph">{escape((ch_label or "?")[:1].upper())}</span>'
        # WICHTIG: Kein src="" im HTML -> Lazy-Loading über data-src verhindert 30+ parallele Streams & Container-Abstürze!
        return (
            f'<article class="short-feed-item" data-short-id="{v["id"]}" data-short-idx="{idx}">'
            f'<div class="short-stage">'
            f'<div class="short-frame">'
            f'<video playsinline webkit-playsinline muted loop preload="none" data-src="{PREFIX}/media/{v["id"]}" poster="{PREFIX}/api/videos/{v["id"]}/thumbnail"></video>'
            f'<div class="short-loader" data-short-loader hidden><span class="short-spinner"></span></div>'
            f'<div class="short-tap-zone" role="button" tabindex="0" data-short-toggle aria-label="Abspielen oder pausieren"><span class="short-play-flash" data-play-flash>▶</span></div>'
            f'<div class="short-top-bar">'
            f'<span class="short-counter">{idx + 1} / {total}</span>'
            f'<button type="button" class="short-sound" aria-label="Ton einschalten">🔇 Ton an</button>'
            f'</div>'
            f'<div class="short-overlay-bottom">'
            f'<div class="short-caption">'
            f'<a class="short-ch-link" href="{PREFIX}/@{escape(v["channel_name"], quote=True)}">{avatar_html}<span>@{escape(v["channel_name"])}</span></a>'
            f'<strong>{escape(v["title"])}</strong>'
            f'{related_link}'
            f'</div>'
            f'<div class="short-player-controls">'
            f'<input type="range" class="short-seek" data-short-seek min="0" max="1000" value="0" aria-label="Wiedergabeposition">'
            f'<div class="short-player-row">'
            f'<button type="button" data-short-playbtn aria-label="Abspielen/Pause">⏸</button>'
            f'<button type="button" data-short-mutebtn aria-label="Ton ein/aus">🔇</button>'
            f'<span class="short-time" data-short-time>0:00 / 0:00</span>'
            f'<span class="short-spacer"></span>'
            f'<button type="button" data-short-fs aria-label="Vollbild">⛶</button>'
            f'</div>'
            f'</div>'
            f'</div>'
            f'</div>'
            f'<div class="short-actions">'
            f'{actions}'
            f'<button type="button" data-short-comments aria-label="Kommentare öffnen"><span class="sa-ico">&#128172;</span><span class="sa-lbl">{v["comments"]}</span></button>'
            f'<button type="button" data-short-share aria-label="Short teilen"><span class="sa-ico">&#10150;</span><span class="sa-lbl">Teilen</span></button>'
            f'<div class="short-nav-btns">'
            f'<button type="button" data-short-prev aria-label="Vorheriges Short" {"disabled" if idx == 0 else ""}>▲</button>'
            f'<button type="button" data-short-next aria-label="Nächstes Short" {"disabled" if idx >= total - 1 else ""}>▼</button>'
            f'</div>'
            f'<p data-short-status role="status"></p>'
            f'</div>'
            f'</div>'
            f'<section class="short-comment-panel" aria-label="Kommentare" hidden>'
            f'<header><h2>💬 Kommentare <span data-comment-count>{v["comments"]}</span></h2><button type="button" data-short-comments-close aria-label="Kommentare schließen">&#10005;</button></header>'
            f'<p data-comment-status role="status">Kommentare werden geladen …</p>'
            f'<div data-comment-list></div>'
            f'{comment_form}'
            f'</section>'
            f'</article>'
        )
    cards = ''.join(short_card(v, i) for i, v in enumerate(items))
    body = '''<style>
    main:has(.short-feed){max-width:none!important;padding:10px 16px!important;overflow:hidden;position:relative;z-index:1}
    main:has(.short-feed)>h1,main:has(.short-feed)>footer{display:none!important}
    .short-feed{position:relative;z-index:1;height:calc(100dvh - 118px);max-height:calc(100dvh - 118px);min-height:340px;overflow-y:auto;scroll-snap-type:y mandatory;scroll-behavior:smooth;box-sizing:border-box;scrollbar-width:none}
    .short-feed::-webkit-scrollbar{display:none}
    .short-feed-item{scroll-snap-align:start;height:100%;box-sizing:border-box;display:flex;align-items:center;justify-content:center;gap:18px;padding:8px 0;position:relative}
    .short-stage{height:100%;display:flex;align-items:flex-end;justify-content:center;gap:14px;max-width:100%}
    /* Eigenes SAL-Videos Player-Design (#050b12, #071221e8, #58caff) */
    .short-frame{position:relative;height:100%;max-height:calc(100dvh - 136px);aspect-ratio:9/16;max-width:calc(100vw - 96px);background:#050b12;border-radius:18px;overflow:hidden;border:1px solid rgba(88,202,255,.2);box-shadow:0 18px 44px rgba(5,11,18,.42);flex-shrink:0}
    .short-frame:fullscreen{max-height:100vh;max-width:100vw;border-radius:0;border:0}
    .short-frame video{display:block;width:100%;height:100%;object-fit:contain;background:#050b12}
    .short-tap-zone,.short-tap-zone:hover,.short-tap-zone:focus,.short-tap-zone:active{position:absolute;inset:0;z-index:2;background:transparent!important;border:0!important;outline:none!important;box-shadow:none!important;padding:0!important;margin:0;cursor:pointer;display:grid;place-items:center;-webkit-tap-highlight-color:transparent}
    .short-play-flash{width:64px;height:64px;border-radius:50%;background:rgba(7,18,33,.72);border:2px solid rgba(88,202,255,.85);color:#fff;font-size:26px;display:grid;place-items:center;opacity:0;transform:scale(.85);transition:opacity .18s,transform .18s;pointer-events:none}
    .short-frame.is-paused .short-play-flash{opacity:1;transform:scale(1)}
    .short-loader{position:absolute;inset:0;z-index:3;display:grid;place-items:center;background:rgba(5,11,18,.35);pointer-events:none}
    .short-loader[hidden]{display:none!important}
    .short-spinner{width:40px;height:40px;border-radius:50%;border:3px solid rgba(88,202,255,.25);border-top-color:#58caff;animation:shortSpin .75s linear infinite}
    @keyframes shortSpin{to{transform:rotate(360deg)}}
    .short-top-bar{position:absolute;top:0;left:0;right:0;z-index:4;padding:12px 14px;display:flex;align-items:center;justify-content:space-between;background:linear-gradient(to bottom,rgba(5,11,18,.72),transparent);pointer-events:none}
    .short-counter{font-size:12px;font-weight:700;color:#cbd5e1;background:rgba(7,18,33,.72);border:1px solid rgba(255,255,255,.14);padding:4px 10px;border-radius:999px;backdrop-filter:blur(6px)}
    .short-sound{pointer-events:auto;background:rgba(7,18,33,.85)!important;color:#fff!important;border:1px solid rgba(88,202,255,.45)!important;border-radius:999px!important;padding:6px 13px!important;font-size:12.5px!important;font-weight:700!important;backdrop-filter:blur(6px);cursor:pointer}
    .short-sound:hover{background:#10293a!important}
    .short-overlay-bottom{position:absolute;left:0;right:0;bottom:0;z-index:4;background:linear-gradient(to top,#071221f2 0%,#071221b8 55%,transparent 100%);padding:36px 14px 10px;display:flex;flex-direction:column;gap:8px;pointer-events:none}
    .short-caption{display:grid;gap:5px;color:#fff}
    .short-ch-link{display:inline-flex;align-items:center;gap:8px;width:fit-content;color:#fff!important;font-weight:800;font-size:14px;text-decoration:none;pointer-events:auto;text-shadow:0 1px 4px rgba(0,0,0,.85)}
    .short-ch-link:hover{color:#58caff!important}
    .short-ch-avatar{width:30px;height:30px;border-radius:50%;object-fit:cover;border:1.5px solid rgba(88,202,255,.7);flex:none}
    .short-ch-avatar-ph{display:inline-grid;place-items:center;background:#10293a;color:#58caff;font-size:13px;font-weight:800}
    .short-caption strong{font-size:13.5px;font-weight:500;line-height:1.35;color:#f1f5f9;text-shadow:0 1px 4px rgba(0,0,0,.85);display:-webkit-box;-webkit-line-clamp:2;-webkit-box-orient:vertical;overflow:hidden}
    .short-related{display:inline-block;margin-top:2px;padding:4px 11px;border-radius:999px;background:rgba(88,202,255,.18);border:1px solid rgba(88,202,255,.55);color:#fff!important;font-size:12px;font-weight:700;width:fit-content;pointer-events:auto;text-decoration:none}
    .short-related:hover{background:rgba(88,202,255,.32)}
    /* Custom SAL-Videos Player Controls */
    .short-player-controls{pointer-events:auto;display:flex;flex-direction:column;gap:4px;padding-top:2px}
    html .short-seek{width:100%;height:4px;padding:0!important;margin:0;border:0!important;accent-color:#58caff;background:rgba(255,255,255,.22)!important;border-radius:999px;cursor:pointer}
    .short-player-row{display:flex;align-items:center;gap:6px;color:#fff;font-size:12px}
    html .short-player-row button{padding:5px 7px!important;border:0!important;border-radius:7px!important;background:transparent!important;color:#fff!important;font-size:14px!important;cursor:pointer;line-height:1}
    html .short-player-row button:hover{background:rgba(88,202,255,.22)!important}
    .short-time{font-size:11.5px;color:#cbd5e1;font-variant-numeric:tabular-nums;margin-left:2px}
    .short-spacer{flex:1}
    /* Rechte Aktionsleiste */
    .short-actions{display:flex;flex-direction:column;gap:10px;padding-bottom:14px;align-items:center;flex-shrink:0}
    .short-actions>button,.short-actions>a.sa-link{width:54px;height:54px;padding:4px;border-radius:16px;border:1px solid #cbd5e1;background:#fff;color:#0f172a;display:flex;flex-direction:column;align-items:center;justify-content:center;gap:2px;box-shadow:0 6px 18px rgba(15,23,42,.08);cursor:pointer;text-decoration:none;transition:transform .12s,background .12s,border-color .12s}
    .short-actions>button:hover,.short-actions>a.sa-link:hover{transform:translateY(-2px);background:#f0f9ff;border-color:#58caff}
    .short-actions>button[aria-pressed="true"]{background:#0f172a!important;color:#58caff!important;border-color:#58caff!important}
    .short-actions .sa-ico{font-size:19px;line-height:1}
    .short-actions .sa-lbl{font-size:11px;font-weight:700;line-height:1}
    .short-nav-btns{display:flex;flex-direction:column;gap:6px;margin-top:4px}
    .short-nav-btns button{width:42px;height:36px;border-radius:11px;border:1px solid #cbd5e1;background:#0f172a!important;color:#58caff!important;font-size:13px;cursor:pointer;display:grid;place-items:center}
    .short-nav-btns button:disabled{opacity:.3;cursor:not-allowed}
    .short-actions [data-short-status]{margin:0;font-size:11px;color:#be123c;max-width:64px;text-align:center}
    /* Kommentar-Panel direkt am Video */
    .short-comment-panel:not([hidden]){width:min(380px,36vw);height:100%;max-height:calc(100dvh - 120px);display:flex;flex-direction:column;background:#fff;color:#0f172a;border:1px solid #cbd5e1;border-radius:18px;box-shadow:0 16px 40px rgba(15,23,42,.14);overflow:hidden;flex-shrink:0}
    .short-comment-panel header{position:static;height:auto;background:#0f172a;color:#fff;padding:13px 16px;border-bottom:1px solid #1e293b;display:flex;justify-content:space-between;align-items:center}
    .short-comment-panel header h2{margin:0;font-size:15.5px;font-weight:800;display:flex;align-items:center;gap:8px;color:#fff}
    .short-comment-panel header h2 span{font-size:12px;font-weight:700;background:#1e293b;color:#58caff;padding:2px 9px;border-radius:999px}
    .short-comment-panel [data-short-comments-close]{background:rgba(255,255,255,.12)!important;color:#fff!important;border:0!important;border-radius:8px;width:30px;height:30px;padding:0;cursor:pointer;font-weight:800}
    .short-comment-panel [data-comment-status]{margin:0;padding:10px 16px;font-size:13px;color:#64748b}
    .short-comment-panel [data-comment-status]:empty{display:none}
    .short-comment-panel [data-comment-list]{flex:1;overflow-y:auto;padding:6px 16px 12px}
    .short-comment-panel article{border-bottom:1px solid #f1f5f9;padding:10px 0}
    .short-comment-panel article p{white-space:pre-wrap;overflow-wrap:anywhere;margin:6px 0 4px;font-size:13.5px;color:#1e293b}
    .short-comment-panel article button[data-short-reply]{background:transparent!important;color:#64748b!important;border:0!important;padding:2px 0!important;font-size:12px!important;font-weight:700;cursor:pointer}
    .short-comment-panel article button[data-short-reply]:hover{color:#0284c7!important}
    .short-comment-panel .short-replies{margin-left:16px;border-left:2px solid #e2e8f0;padding-left:10px}
    .short-comment-panel form{padding:10px 14px;border-top:1px solid #e2e8f0;background:#f8fafc;display:grid;gap:6px}
    .short-comment-panel .sc-reply-bar{display:flex;justify-content:space-between;align-items:center;font-size:12px;color:#0369a1;font-weight:700;background:#e0f2fe;padding:4px 8px;border-radius:8px}
    .short-comment-panel .sc-reply-bar button{background:none!important;color:#0369a1!important;border:0!important;padding:0 4px!important;cursor:pointer}
    .short-comment-panel .sc-input-row{display:flex;gap:8px;align-items:flex-end}
    .short-comment-panel textarea{flex:1;min-height:42px;max-height:110px;border:1px solid #cbd5e1;border-radius:10px;padding:8px 10px;font:inherit;font-size:13.5px;background:#fff;resize:vertical}
    .short-comment-panel .sc-input-row button{background:#0f172a!important;color:#58caff!important;border:1px solid #334155!important;border-radius:10px!important;padding:9px 14px!important;font-weight:700!important;cursor:pointer;white-space:nowrap}
    .short-comment-panel .sc-login-hint{padding:12px 16px;margin:0;border-top:1px solid #e2e8f0;font-size:13px;text-align:center}
    #short-share-dialog{border:1px solid #e2e8f0;border-radius:16px;background:#fff;color:#0f172a;width:min(440px,92vw);padding:20px;box-shadow:0 24px 60px rgba(15,23,42,.25)}
    #short-share-dialog::backdrop{background:rgba(15,23,42,.55)}
    #short-share-dialog header{position:static;background:none;color:#0f172a;height:auto;padding:0;display:flex;justify-content:space-between;align-items:center}
    #short-share-dialog nav{display:flex;gap:8px;flex-wrap:wrap;margin:16px 0}
    #short-share-dialog nav a{padding:8px 12px;background:#f1f5f9;color:#0f172a;border-radius:999px;font-weight:650;font-size:13px;text-decoration:none}
    #short-share-dialog input{width:100%;margin-bottom:10px;padding:9px 12px;border:1px solid #cbd5e1;border-radius:10px;box-sizing:border-box}
    @media(max-width:860px){
      main:has(.short-feed){padding:2px 6px!important}
      .short-feed{height:calc(100dvh - 84px - env(safe-area-inset-bottom,0px));max-height:calc(100dvh - 84px - env(safe-area-inset-bottom,0px))}
      .short-feed-item{padding:4px 0;gap:0}
      .short-stage{width:100%;gap:8px;align-items:flex-end}
      .short-frame{height:100%;max-height:calc(100dvh - 96px - env(safe-area-inset-bottom,0px));max-width:calc(100vw - 68px);border-radius:14px}
      .short-actions{gap:8px;padding-bottom:10px}
      .short-actions>button,.short-actions>a.sa-link{width:46px;height:46px;border-radius:13px}
      .short-nav-btns{display:none}
      .short-comment-panel:not([hidden]){position:fixed;left:0;right:0;bottom:0;top:auto;width:100%;height:min(70dvh,540px);max-height:70dvh;border-radius:18px 18px 0 0;z-index:80;box-shadow:0 -12px 40px rgba(15,23,42,.28)}
    }
    </style><div class="short-feed">''' + (cards or '<p style="padding:24px;text-align:center;color:#64748b">Noch keine &ouml;ffentlichen Shorts vorhanden.</p>') + '''</div>
    <dialog id="short-share-dialog" aria-labelledby="short-share-title"><header><h2 id="short-share-title" style="margin:0;font-size:18px">Teilen</h2><button type="button" data-share-close aria-label="Schließen" style="background:#f1f5f9;color:#0f172a;border:0;border-radius:8px;width:32px;height:32px;cursor:pointer">✕</button></header><nav><a data-share-whatsapp target="_blank" rel="noopener noreferrer">WhatsApp</a><a data-share-facebook target="_blank" rel="noopener noreferrer">Facebook</a><a data-share-x target="_blank" rel="noopener noreferrer">X</a><a data-share-email>E-Mail</a></nav><input data-share-url readonly aria-label="Link zum Short"><button type="button" data-share-copy>📋 Link kopieren</button><p data-share-status role="status"></p></dialog>'''
    body += f'<script src="{PREFIX}/short-interactions.js?v=20261227v2" defer></script>'
    return page('Shorts', body, user['username'] if user else None)


@app.get('/api/shorts/{video_id}/comments')
def short_comments(video_id: str, request: Request):
    video = video_access(video_id, request)
    if not video['is_short'] or video['visibility'] != 'public':
        raise HTTPException(404)
    with database() as db:
        rows = db.execute("""SELECT c.id,c.parent_id,c.body,COALESCE(ch.title,u.username) AS author,c.created_at,ch.id AS author_channel_id,ch.avatar AS author_avatar
                             FROM video_comments c JOIN users u ON u.id=c.user_id
                             LEFT JOIN channels ch ON ch.id=c.channel_id
                             WHERE c.video_id=? ORDER BY c.id ASC""", (video_id,)).fetchall()
    return JSONResponse({'comments': [{**dict(row), 'avatar_url': f'/SALVideos/channels/{row["author_channel_id"]}/avatar' if row['author_channel_id'] and row['author_avatar'] else ''} for row in rows]}, headers={'Cache-Control': 'private, no-store'})


@app.get('/short-interactions.js')
def short_interactions_script():
    return FileResponse(Path(__file__).with_name('short-interactions.js'), media_type='application/javascript', headers={'Cache-Control': 'no-cache'})


@app.get('/feed/subscriptions')
def subscription_feed(request: Request):
    """YouTube-style chronological feed limited to channels the viewer follows."""
    user = current(request)
    if not user:
        return RedirectResponse(PREFIX + '/login', status_code=303)
    selected = active_channel(request, user)
    with database() as db:
        migrate_channel_subscriptions(db, user, selected)
        subscription_query = ('SELECT channel_id FROM channel_profile_subscriptions WHERE subscriber_channel_id=? UNION SELECT channel_id FROM channel_subscriptions WHERE user_id=?'
                              if selected else 'SELECT channel_id FROM channel_subscriptions WHERE user_id=?')
        subscriber_ids = (selected['id'], user['id']) if selected else (user['id'],)
        videos = db.execute('''SELECT videos.id,videos.title,videos.thumbnail,videos.created_at,
                                      channels.id AS channel_id,channels.name AS channel_name,channels.title AS channel_title,channels.avatar,
                                      (SELECT count(*) FROM video_views vv WHERE vv.video_id=videos.id) + videos.view_boost AS view_count
                               FROM videos JOIN channels ON channels.id=videos.channel_id
                               WHERE channels.channel_visibility='public' AND videos.visibility='public' AND channels.id IN
                                     (''' + subscription_query + ''')
                               ORDER BY videos.created_at DESC,videos.id DESC''', subscriber_ids).fetchall()
    cards = []
    for video in videos:
        thumbnail = f'<img src="{PREFIX}/api/videos/{video["id"]}/thumbnail" alt="" loading="lazy">' if video['thumbnail'] else '<span class="home-placeholder">▶</span>'
        avatar = f'<img class="home-avatar" src="{PREFIX}/channels/{video["channel_id"]}/avatar" alt="">' if video['avatar'] else f'<span class="home-avatar home-initial">{escape(video["channel_title"][:1].upper())}</span>'
        cards.append(f'<article class="home-video"><a href="{PREFIX}/watch/{video["id"]}" class="home-thumbnail">{thumbnail}</a><div class="home-meta">{avatar}<div><a class="home-title" href="{PREFIX}/watch/{video["id"]}"><strong>{escape(video["title"])}</strong></a><a class="home-channel" href="{PREFIX}/@{escape(video["channel_name"], quote=True)}">{escape(video["channel_title"])}</a><small>{int(video["view_count"] or 0)} Aufrufe · {escape((video["created_at"] or "")[:10])}</small></div><span class="video-more">⋮</span></div></article>')
    style = '''<style>.home-grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(min(100%,285px),1fr));gap:34px 18px}.home-thumbnail,.home-thumbnail img,.home-placeholder{display:block;width:100%;aspect-ratio:16/9;border-radius:11px;object-fit:cover}.home-thumbnail{background:#e5e5e5;overflow:hidden}.home-placeholder{display:grid;place-items:center;background:#242424;font-size:42px;color:#fff}.home-meta{display:grid;grid-template-columns:40px minmax(0,1fr) 22px;gap:12px;margin-top:12px}.home-title{display:block;line-height:1.35}.home-title strong{font-size:15px}.home-avatar{width:38px;height:38px;object-fit:cover;border-radius:50%;flex:none}.home-initial{display:grid;place-items:center;background:#7156a6;color:#fff}.home-channel,.home-meta small{display:block;color:#606060;margin-top:4px;font-size:13px}.video-more{font-size:22px;line-height:20px;text-align:center}</style>'''
    body = style + '<h2>Videos aus deinen Abos</h2><p>Neue Veröffentlichungen von Kanälen, die du abonniert hast.</p>'
    body += '<div class="home-grid">' + ''.join(cards) + '</div>' if cards else '<p>Du hast noch keine Kanäle abonniert oder es gibt keine neuen öffentlichen Videos.</p>'
    return page('Abos', body, user['username'])


def music_artist_topics():
    """Load SAL Music artists for the public Topic-channel directory.

    A temporary connection error must never make the video directory unusable,
    so an unavailable Music service simply yields no Topic cards for that call.
    """
    base = os.environ.get('SAL_MUSIC_API_URL', '').strip().rstrip('/')
    key = os.environ.get('SAL_MUSIC_API_KEY', '').strip()
    if not base or not key:
        return []
    try:
        with httpx.Client(timeout=2.5, trust_env=False, follow_redirects=False) as client:
            response = client.get(base + '/api/agency/v1/public-artists',
                                  headers={'Authorization': 'Bearer ' + key})
        if response.status_code != 200:
            return []
        data = response.json()
        return data if isinstance(data, list) else []
    except (httpx.HTTPError, ValueError):
        return []


def music_artist_releases(artist_id: int):
    """Approved SAL Music releases, shown as entries of the public Topic channel."""
    base = os.environ.get('SAL_MUSIC_API_URL', '').strip().rstrip('/')
    key = os.environ.get('SAL_MUSIC_API_KEY', '').strip()
    if not base or not key:
        return []
    try:
        with httpx.Client(timeout=3, trust_env=False, follow_redirects=False) as client:
            response = client.get(base + f'/api/agency/v1/public-artists/{artist_id}',
                                  headers={'Authorization': 'Bearer ' + key})
        data = response.json() if response.status_code == 200 else {}
        tracks = data.get('tracks', []) if isinstance(data, dict) else []
        return tracks if isinstance(tracks, list) else []
    except (httpx.HTTPError, ValueError):
        return []


def linked_music_profile(artist_id: int):
    base = os.environ.get('SAL_MUSIC_API_URL', '').strip().rstrip('/')
    key = os.environ.get('SAL_MUSIC_API_KEY', '').strip()
    if not base or not key:
        raise HTTPException(503, 'Die Verbindung zu SAL Music ist nicht eingerichtet.')
    try:
        with httpx.Client(timeout=5, trust_env=False, follow_redirects=False) as client:
            response = client.get(base + f'/api/agency/v1/public-artists/{artist_id}',
                                  headers={'Authorization': 'Bearer ' + key})
        if response.status_code == 404:
            raise HTTPException(404, 'Das Music-Profil wurde nicht gefunden.')
        response.raise_for_status()
        data = response.json()
    except (httpx.HTTPError, ValueError) as exc:
        raise HTTPException(502, 'Das verknüpfte Music-Profil ist derzeit nicht erreichbar.') from exc
    if not isinstance(data, dict) or not isinstance(data.get('tracks'), list):
        raise HTTPException(502, 'SAL Music hat ungültige Profildaten zurückgegeben.')
    return data


def music_release_rows(artist_id: int, tracks=None) -> str:
    """Render Music releases: albums and EPs once, individual videos and singles separately."""
    groups = {'Musikvideos': [], 'Alben': [], 'EPs': [], 'Singles': []}
    collections = {}
    for track in music_artist_releases(artist_id) if tracks is None else tracks:
        try:
            track_id = int(track.get('id', 0))
            album_id = int(track.get('album_id', 0) or 0)
        except (TypeError, ValueError):
            continue
        if track_id < 1:
            continue
        release_type = str(track.get('release_type', 'single')).lower()
        title = escape(str(track.get('title', 'Unbenannter Titel'))[:180])
        release = escape(str(track.get('album_title', ''))[:120])
        image = (f'<img src="/SALMusic/tracks/{track_id}/cover" alt="">'
                 if track.get('cover_filename') else '<span class="music-release-art">♫</span>')
        if track.get('has_music_video'):
            groups['Musikvideos'].append(
                f'<a class="channel-card" href="{PREFIX}/music-playlist/{artist_id}/{album_id if release_type in ("album", "ep") else 0}?track={track_id}" style="display:flex;gap:12px;align-items:center">'
                f'{image}<span><strong>{title}</strong><br><small>Musikvideo</small></span></a>'
            )
        collection_group = {'album': 'Alben', 'ep': 'EPs'}.get(release_type)
        if collection_group and album_id:
            collection = collections.setdefault((collection_group, album_id), {
                'id': album_id, 'group': collection_group, 'title': release or title,
                'image': image, 'has_cover': bool(track.get('cover_filename')), 'count': 0,
            })
            if track.get('cover_filename') and not collection['has_cover']:
                collection['image'], collection['has_cover'] = image, True
            collection['count'] += 1
        elif not collection_group:
            groups['Singles'].append(
                f'<a class="channel-card" href="{PREFIX}/music-playlist/{artist_id}/0?track={track_id}" style="display:flex;gap:12px;align-items:center">'
                f'{image}<span><strong>{title}</strong><br><small>SAL Music Single</small></span></a>'
            )
    for collection in collections.values():
        group = collection['group']
        count_label = f"{collection['count']} Titel" if collection['count'] != 1 else '1 Titel'
        groups[group].append(
            f'<a class="channel-card music-collection-card" href="{PREFIX}/music-playlist/{artist_id}/{collection["id"]}" '
            f'style="display:flex;gap:12px;align-items:center">{collection["image"]}'
            f'<span><strong>{collection["title"]}</strong><br><small>{"Album" if group == "Alben" else "EP"} · {count_label}</small></span></a>'
        )
    rows = []
    for group in ('Musikvideos', 'Alben', 'EPs', 'Singles'):
        if groups[group]:
            rows.append(f'<section class="music-release-row"><h2>{group}</h2><div class="channel-list">' + ''.join(groups[group]) + '</div></section>')
    return '<section class="music-release-section"><h2>Musik-Veröffentlichungen</h2>' + ''.join(rows) + '</section>' if rows else ''


def label_release_rows(labels):
    grouped = {}
    for label in labels:
        for track in label.get('releases', []):
            if not isinstance(track, dict) or type(track.get('artist_id')) is not int or track['artist_id'] < 1:
                continue
            artist = grouped.setdefault(track['artist_id'], {'name': str(track.get('artist_name', 'Artist'))[:150], 'tracks': {}})
            if type(track.get('id')) is int and track['id'] > 0:
                artist['tracks'][track['id']] = track
    categories = {'Musikvideos': [], 'Alben': [], 'EPs': [], 'Singles': []}
    for artist_id, artist in sorted(grouped.items(), key=lambda item: item[1]['name'].casefold()):
        rows = music_release_rows(artist_id, list(artist['tracks'].values()))
        for category, cards in re.findall(r'<section class="music-release-row"><h2>(Musikvideos|Alben|EPs|Singles)</h2><div class="channel-list">(.*?)</div></section>', rows, re.DOTALL):
            cards = cards.replace('<a class="channel-card', f'<a data-release-artist="{artist_id}" class="channel-card')
            cards = cards.replace('</small></span></a>', '</small><br><small class="release-artist">' + escape(artist['name']) + '</small></span></a>')
            categories[category].append(cards)
    sections = ''.join(f'<section class="music-release-row"><h2>{category}</h2><div class="channel-list">{"".join(cards)}</div></section>' for category, cards in categories.items() if cards)
    if not sections:
        return '<section class="card"><h2>Veröffentlichungen</h2><p>Noch keine öffentlichen Veröffentlichungen vorhanden.</p></section>'
    options = '<option value="">Alle Künstler</option>' + ''.join(f'<option value="{artist_id}">{escape(artist["name"])}</option>' for artist_id, artist in sorted(grouped.items(), key=lambda item: item[1]['name'].casefold()))
    return ('<section class="music-release-section" data-label-releases><h2>Veröffentlichungen</h2>'
            '<label>Künstler filtern <select data-release-filter>' + options + '</select></label>' + sections +
            '<p data-release-empty hidden>Keine Veröffentlichungen für diesen Künstler vorhanden.</p></section>'
            '<script>(()=>{const box=document.querySelector("[data-label-releases]");if(!box)return;const filter=box.querySelector("[data-release-filter]");filter.addEventListener("change",()=>{let total=0;box.querySelectorAll(".music-release-row").forEach(row=>{let count=0;row.querySelectorAll("[data-release-artist]").forEach(card=>{card.hidden=!!filter.value&&card.dataset.releaseArtist!==filter.value;if(!card.hidden){count++;total++}});row.hidden=!count});box.querySelector("[data-release-empty]").hidden=!!total})})();</script>')


@app.get('/music-playlist/{artist_id}/{album_id}')
def music_release_playlist(artist_id: int, album_id: int, request: Request, track: int = 0):
    """Play an approved SAL Music release directly inside the SAL Videos interface."""
    if artist_id < 1 or album_id < 0 or track < 0:
        raise HTTPException(404)
    release_tracks = []
    profile = linked_music_profile(artist_id)
    for entry in profile['tracks']:
        try:
            entry_id = int(entry.get('id', 0))
            entry_album_id = int(entry.get('album_id', 0) or 0)
        except (TypeError, ValueError):
            continue
        if entry_id < 1 or (album_id and entry_album_id != album_id) or (not album_id and entry_id != track):
            continue
        release_tracks.append(entry)
    if not release_tracks:
        raise HTTPException(404, 'Release nicht gefunden.')
    release_tracks.sort(key=lambda entry: (int(entry.get('sort_order', 0) or 0), int(entry.get('id', 0) or 0)))
    if track and not any(int(entry['id']) == track for entry in release_tracks):
        raise HTTPException(404, 'Titel gehört nicht zu diesem Release.')
    active = next((entry for entry in release_tracks if int(entry.get('id', 0) or 0) == track), release_tracks[0])
    active_id = int(active['id'])
    with database() as db:
        music_channel = db.execute('''SELECT channels.* FROM channels JOIN music_artist_channels
                                      ON channels.id=music_artist_channels.channel_id
                                      WHERE music_artist_channels.artist_id=?''', (artist_id,)).fetchone()
    music_mark = watermark_markup(music_channel, PREFIX, 'music-playlist-video')
    music_fullscreen = '<button type="button" class="watermark-fullscreen" aria-label="Video-Vollbild" hidden>⛶</button>' if music_mark else ''
    release_title = str(active.get('album_title', '')).strip() or str(active.get('title', 'Single')).strip()
    album_cover_id = next((int(entry['id']) for entry in release_tracks if entry.get('cover_filename')), 0)
    def cover_url(entry):
        cover_id = int(entry['id']) if entry.get('cover_filename') else album_cover_id
        return f'/SALMusic/tracks/{cover_id}/cover' if cover_id else ''
    active_cover = cover_url(active)
    playlist_rows = []
    for index, entry in enumerate(release_tracks, start=1):
        entry_id = int(entry['id'])
        title = escape(str(entry.get('title', 'Unbenannter Titel'))[:180])
        entry_cover = cover_url(entry)
        is_active = ' is-active' if entry_id == active_id else ''
        playlist_rows.append(
            f'<button class="music-playlist-item{is_active}" type="button" data-track-id="{entry_id}" '
            f'data-track-title="{escape(str(entry.get("title", "Unbenannter Titel"))[:180], quote=True)}" data-track-cover="{escape(entry_cover, quote=True)}" data-track-video="{str(bool(entry.get("has_music_video"))).lower()}"'
            f' aria-current="{str(entry_id == active_id).lower()}">'
            f'<span class="music-playlist-number">{index}</span><span class="music-playlist-item-title">{title}</span>'
            '<span class="music-playlist-play">▶</span></button>'
        )
    from interactions import share_button
    share_release = share_button('', release_title)
    body = f'''<style>
        .music-playlist-shell{{max-width:1240px;margin:0 auto}}.music-playlist-head{{margin-bottom:18px;color:#64748b}}
        .music-playlist-player{{display:grid;grid-template-columns:minmax(0,1.45fr) minmax(290px,.75fr);background:#111827;border-radius:18px;overflow:hidden;box-shadow:0 18px 42px #0f172a33;color:#f8fafc;min-height:470px}}
        .music-playlist-stage{{padding:30px;display:grid;align-content:center;justify-items:center;background:radial-gradient(circle at 20% 10%,#334155,#111827 64%)}}
        .music-playlist-stage img,.music-playlist-placeholder{{width:min(100%,480px);aspect-ratio:1;object-fit:cover;border-radius:12px;box-shadow:0 18px 48px #0008}}.music-playlist-placeholder{{display:grid;place-items:center;background:linear-gradient(135deg,#e11d48,#7c3aed);font-size:110px}}.music-playlist-stage video{{width:100%;aspect-ratio:16/9;background:#000;border-radius:12px}}
        .music-playlist-now{{width:min(100%,480px);margin-top:22px}}.music-playlist-now h2{{font-size:1.3rem;margin:0 0 5px;color:#fff}}.music-playlist-now p{{margin:0;color:#cbd5e1}}.music-playlist-now audio{{width:100%;margin-top:18px}}
        .music-playlist-panel{{padding:22px 16px;background:#0b1220;overflow:auto;max-height:650px}}.music-playlist-panel h2{{font-size:1.1rem;margin:0 8px 4px;color:#fff}}.music-playlist-panel p{{font-size:.9rem;color:#94a3b8;margin:0 8px 14px}}
        .music-playlist-item{{width:100%;display:grid!important;grid-template-columns:28px 1fr 22px;align-items:center;gap:10px;background:transparent!important;color:#e2e8f0!important;border-radius:9px!important;padding:12px 9px!important;text-align:left!important}}.music-playlist-item:hover,.music-playlist-item.is-active{{background:#1e293b!important;color:#fff!important}}.music-playlist-number{{color:#94a3b8;text-align:center}}.music-playlist-item-title{{font-weight:700;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}}.music-playlist-play{{color:#fb7185}}
        @media(max-width:760px){{.music-playlist-player{{grid-template-columns:1fr}}.music-playlist-stage{{padding:20px}}.music-playlist-panel{{max-height:360px}}}}
        </style>{watermark_assets(PREFIX) if music_mark else ''}<section class="music-playlist-shell"><div class="music-playlist-player"><div class="music-playlist-stage"><div id="music-playlist-video-frame" class="watermark-frame" hidden><video id="music-playlist-video" controls playsinline preload="metadata" hidden></video>{music_mark}{music_fullscreen}</div><img id="music-playlist-cover" src="{escape(active_cover, quote=True)}" alt="Release-Cover" {'hidden' if not active_cover else ''}><div id="music-playlist-placeholder" class="music-playlist-placeholder" {'hidden' if active_cover else ''}>♫</div><div class="music-playlist-now"><h2 id="music-playlist-title">{escape(str(active.get('title', 'Unbenannter Titel')))}</h2><p>{escape(release_title)}</p>{share_release}<audio id="music-playlist-audio" controls preload="metadata" hidden></audio><noscript><audio controls preload="metadata" src="/SALMusic/stream/public/{active_id}"></audio></noscript><p id="music-playlist-status" role="status" aria-live="polite"></p></div></div><section class="music-playlist-panel"><h2>{escape(release_title)}</h2><p>{len(release_tracks)} Titel · SAL Music Release</p>{''.join(playlist_rows)}</section></div></section><script src="{PREFIX}/watch.js" defer></script><script src="{PREFIX}/music-playlist.js" defer></script>'''
    user = current(request)
    release_key = f'album:{album_id}' if album_id else f'track:{active_id}'
    with database() as db:
        votes = dict(db.execute('SELECT value,COUNT(*) FROM music_release_reactions WHERE artist_id=? AND release_key=? GROUP BY value', (artist_id, release_key)).fetchall())
        mine = db.execute('SELECT value FROM music_release_reactions WHERE artist_id=? AND release_key=? AND user_id=?', (artist_id, release_key, user['id'])).fetchone() if user else None
        comments = db.execute('SELECT c.body,c.created_at,u.username FROM music_release_comments c JOIN users u ON u.id=c.user_id WHERE c.artist_id=? AND c.release_key=? ORDER BY c.id DESC', (artist_id, release_key)).fetchall()
    endpoint = f'{PREFIX}/music-playlist/{artist_id}/{album_id}'
    hidden = f'<input type="hidden" name="track" value="{active_id}">'
    if user:
        buttons = ''.join(f'<form method="post" action="{endpoint}/reaction" style="display:inline-block">{hidden}<button name="value" value="{value}" aria-pressed="{str(bool(mine and mine[0] == value)).lower()}">{label} {votes.get(value, 0)}</button></form> ' for value, label in ((1,'&#128077;'),(-1,'&#128078;')))
        comment_form = f'<form method="post" action="{endpoint}/comments">{hidden}<label>Dein Kommentar<textarea name="body" required maxlength="3000"></textarea></label><button>Kommentieren</button></form>'
    else:
        buttons = f'<a href="{PREFIX}/login">&#128077; {votes.get(1,0)} ? &#128078; {votes.get(-1,0)} ? Anmelden</a>'
        comment_form = f'<p><a href="{PREFIX}/login">Melde dich an, um zu kommentieren.</a></p>'
    comment_rows = ''.join(f'<article><strong>{escape(row["username"])}</strong> <small>{escape(row["created_at"])}</small><p>{escape(row["body"])}</p></article>' for row in comments)
    body += f'<section class="card"><h2>Bewertungen und Kommentare</h2>{buttons}<h3>Kommentare auf SAL Videos ({len(comments)})</h3>{comment_form}{comment_rows or "<p>Noch keine Kommentare.</p>"}<h3>Kommentare zum aktuellen Song auf SAL Music</h3><div id="music-track-comments" aria-live="polite">Kommentare werden geladen …</div></section>'
    return page(release_title + ' - Playlist', body, user['username'] if user else None)


def checked_release_key(artist_id: int, album_id: int, track: int):
    if artist_id < 1 or album_id < 0 or track < 1:
        raise HTTPException(404)
    profile = linked_music_profile(artist_id)
    valid = any(int(item.get('id', 0) or 0) == track and (int(item.get('album_id', 0) or 0) == album_id if album_id else True) for item in profile['tracks'])
    if not valid:
        raise HTTPException(404)
    return f'album:{album_id}' if album_id else f'track:{track}'


@app.post('/music-playlist/{artist_id}/{album_id}/reaction')
def music_release_reaction(artist_id: int, album_id: int, request: Request, track: int = Form(...), value: int = Form(...)):
    user = current(request)
    if not user:
        raise HTTPException(401)
    if value not in (-1, 1):
        raise HTTPException(422)
    key = checked_release_key(artist_id, album_id, track)
    with database() as db:
        previous = db.execute('SELECT value FROM music_release_reactions WHERE artist_id=? AND release_key=? AND user_id=?', (artist_id, key, user['id'])).fetchone()
        if previous and previous[0] == value:
            db.execute('DELETE FROM music_release_reactions WHERE artist_id=? AND release_key=? AND user_id=?', (artist_id, key, user['id']))
        else:
            db.execute('INSERT INTO music_release_reactions(artist_id,release_key,user_id,value) VALUES (?,?,?,?) ON CONFLICT(artist_id,release_key,user_id) DO UPDATE SET value=excluded.value', (artist_id, key, user['id'], value))
    return RedirectResponse(f'{PREFIX}/music-playlist/{artist_id}/{album_id}?track={track}', status_code=303)


@app.post('/music-playlist/{artist_id}/{album_id}/comments')
def music_release_comment(artist_id: int, album_id: int, request: Request, track: int = Form(...), body: str = Form(...)):
    user = current(request)
    if not user:
        raise HTTPException(401)
    body = body.strip()
    if not 1 <= len(body) <= 3000:
        raise HTTPException(422)
    key = checked_release_key(artist_id, album_id, track)
    with database() as db:
        db.execute('INSERT INTO music_release_comments(artist_id,release_key,user_id,body) VALUES (?,?,?,?)', (artist_id, key, user['id'], body))
    return RedirectResponse(f'{PREFIX}/music-playlist/{artist_id}/{album_id}?track={track}', status_code=303)


@app.get('/explore/channels')
def explore_channels(request: Request):
    """Public directory for every visible SAL Videos channel."""
    user = current(request)
    with database() as db:
        channels = db.execute('''SELECT c.id,c.name,c.title,c.description,c.avatar,c.banner,
                                        count(v.id) AS video_count
                                 FROM channels c
                                 LEFT JOIN videos v ON v.channel_id=c.id AND v.visibility='public'
                                 WHERE c.channel_visibility='public' GROUP BY c.id ORDER BY c.title COLLATE NOCASE''').fetchall()
    cards = []
    for channel in channels:
        avatar = (f'<img src="{PREFIX}/channels/{channel["id"]}/avatar" alt="" style="width:48px;height:48px;border-radius:50%;object-fit:cover">'
                  if channel['avatar'] else '<span style="font-size:30px">◉</span>')
        cards.append(f'''<a class="channel-card" href="{PREFIX}/@{escape(channel['name'], quote=True)}">
            {avatar}<h2>{escape(channel['title'])}</h2><p>@{escape(channel['name'])} · {channel['video_count']} Videos</p>
            <p>{escape((channel['description'] or '')[:130])}</p></a>''')
    channel_banners = {str(channel['id']): channel['banner'] for channel in channels if channel['banner']}
    for index, card in enumerate(cards):
        match = re.search(rf'{re.escape(PREFIX)}/@(.*?)"', card)
        if not match:
            continue
        matching_channel = next((channel for channel in channels if channel['name'] == match.group(1)), None)
        if matching_channel and matching_channel['banner']:
            cover = (f'<img src="{PREFIX}/channels/{matching_channel["id"]}/banner" alt="" '
                     'style="width:100%;height:92px;object-fit:cover;border-radius:9px;margin-bottom:10px">')
            cards[index] = card.replace('<img src=', cover + '<img src=', 1)
    linked_artist_ids = set()
    with database() as db:
        linked_artist_ids = {row['artist_id'] for row in db.execute('SELECT artist_id FROM agency_artist_channels')}
    topic_artists = music_artist_topics()
    for artist in topic_artists:
        try:
            artist_id = int(artist.get('id', 0))
        except (TypeError, ValueError):
            continue
        if artist_id < 1 or artist_id in linked_artist_ids or artist.get('video_channel_id'):
            continue
        name = str(artist.get('name', '')).strip()
        if not name:
            continue
        cards.append(f'''<a class="channel-card" href="{PREFIX}/Topic/{artist_id}?name={escape(name, quote=True)}">
            <span style="font-size:30px">♫</span><h2>{escape(name)} (Topic)</h2>
            <p>SAL Music Artist · Topic</p><p>Musik und Veröffentlichungen dieses Künstlerprofils.</p></a>''')
    artist_by_id = {str(entry.get('id')): entry for entry in topic_artists}
    for index, card in enumerate(cards):
        match = re.search(r'/Topic/(\d+)', card)
        if not match:
            continue
        artist = artist_by_id.get(match.group(1), {})
        profile_image = str(artist.get('profile_image_filename', '')).strip()
        banner_image = str(artist.get('banner_image_filename', '')).strip()
        banner = (f'<img src="/SALMusic/media/{escape(banner_image, quote=True)}" alt="" '
                  'style="width:100%;height:92px;object-fit:cover;border-radius:9px;margin-bottom:10px">'
                  if banner_image else '')
        avatar = (f'<img src="/SALMusic/media/{escape(profile_image, quote=True)}" alt="" '
                  'style="width:48px;height:48px;border-radius:50%;object-fit:cover">'
                  if profile_image else '<span style="font-size:30px">♫</span>')
        cards[index] = re.sub(r'<span style="font-size:30px">.*?</span>', banner + avatar, card, count=1)
    # Föderierte Kanäle von Partner-Instanzen (z. B. Empathic Leon @sal-sys.de) direkt in "Alle Kanäle" anzeigen
    fed_data = federation_videos_catalog('')
    for fc in fed_data.get('channels', []):
        fname = str(fc.get('name') or fc.get('handle') or '').strip()
        finst = str(fc.get('instance') or '').strip()
        fpeer = str(fc.get('peer') or '').strip()
        fid = str(fc.get('id') or '')
        if not fname:
            continue
        furl = f'{PREFIX}/federation/channel?peer={quote(fpeer, safe="")}&id={quote(fid, safe="")}&name={quote(fname, safe="")}'
        cards.append(f'''<a class="channel-card" href="{furl}">
            <span style="font-size:30px">🌍</span><h2>{escape(fname)}</h2>
            <p style="color:#2563eb;font-weight:600">@{escape(str(fc.get('handle') or fname))}@{escape(finst)} · Partner-Instanz</p>
            <p>{escape((str(fc.get('description') or 'Föderierter Kanal einer Partner-Instanz.'))[:140])}</p></a>''')
    body = '<div class="channel-list">' + ''.join(cards) + '</div>' if cards else '<p>Es gibt noch keine Kanäle.</p>'
    return page('Alle Kanäle', body, user['username'] if user else None)


@app.get('/federation/channel')
def federation_channel_view(request: Request, peer: str = '', id: str = '', name: str = ''):
    """Zeigt einen föderierten Partner-Channel & spielt dessen Videos direkt ohne Umleitung ab."""
    user = current(request)
    fed = federation_videos_catalog('')
    vids = [v for v in fed.get('videos', []) if str(v.get('peer') or '') == peer and (not id or str(v.get('channel_id') or '') == str(id))]
    vid_cards = ''.join(
        f'''<div class="card" style="padding:14px;border:1px solid #e2e8f0;border-radius:12px;margin-bottom:14px">
            <h3 style="margin:0 0 8px">{escape(str(v.get('title') or 'Video'))}</h3>
            <video controls preload="metadata" style="width:100%;max-height:460px;border-radius:10px;background:#000" src="{escape(str(v.get('stream_url') or ''))}"></video>
        </div>''' for v in vids
    )
    body = f'''<div style="margin-bottom:14px"><a href="{PREFIX}/explore/channels">← Zurück zu Alle Kanäle</a></div>
        <h1>🌍 {escape(name or 'Partner-Kanal')}</h1>
        <p style="color:#64748b">Föderierter Kanal ({escape(peer)}) – Wiedergabe direkt auf dieser Instanz ohne Umleitung.</p>
        {vid_cards or '<div class="card"><p>Dieser Partner-Kanal hat aktuell keine öffentlichen Videos.</p></div>'}'''
    return page(name or 'Partner-Kanal', body, user['username'] if user else None)

def search_results(query: str, limit: int):
    pattern = '%' + query.replace('\\', '\\\\').replace('%', '\\%').replace('_', '\\_') + '%'
    with database() as db:
        videos = db.execute('''SELECT v.id,v.title,v.description,v.thumbnail,v.created_at,
                                      v.song_title,v.song_artist,
                                      c.name AS channel_name,c.title AS channel_title,
                                      (SELECT count(*) FROM video_views vv WHERE vv.video_id=v.id) + v.view_boost AS view_count
                               FROM videos v JOIN channels c ON c.id=v.channel_id
                               WHERE c.channel_visibility='public' AND v.visibility='public'
                                 AND (v.title LIKE ? ESCAPE '\\' OR v.description LIKE ? ESCAPE '\\'
                                      OR v.song_title LIKE ? ESCAPE '\\' OR v.song_artist LIKE ? ESCAPE '\\')
                               ORDER BY v.created_at DESC,v.id DESC LIMIT ?''', (pattern, pattern, pattern, pattern, limit)).fetchall()
        channels = db.execute('''SELECT id,name,title,description,avatar FROM channels
                                 WHERE channel_visibility='public' AND (name LIKE ? ESCAPE '\\' OR title LIKE ? ESCAPE '\\' OR description LIKE ? ESCAPE '\\')
                                 ORDER BY title COLLATE NOCASE LIMIT ?''', (pattern, pattern, pattern, limit)).fetchall()
    return videos, channels


@app.get('/api/search/suggestions')
def search_suggestions(q: str = ''):
    query = q.strip()[:100]
    videos, channels = search_results(query, 5) if query else ([], [])
    fed = federation_videos_catalog(query) if query else {'channels': [], 'videos': []}
    chan_list = [{'title': c['title'], 'name': c['name'],
                  'url': f'{PREFIX}/@{quote(c["name"], safe="")}',
                  'image': f'{PREFIX}/channels/{c["id"]}/avatar' if c['avatar'] else ''}
                 for c in channels]
    for fc in fed.get('channels', [])[:5]:
        fname = str(fc.get('name') or '')
        finst = str(fc.get('instance') or '')
        chan_list.append({
            'title': f'🌍 {fname} ({finst})',
            'name': f'{fc.get("handle") or fname}@{finst}',
            'url': f'{PREFIX}/federation/channel?peer={quote(str(fc.get("peer") or ""), safe="")}&id={quote(str(fc.get("id") or ""), safe="")}&name={quote(fname, safe="")}',
            'image': '',
        })
    return JSONResponse({
        'videos': [{'id':v['id'],'description':(v['description'] or '')[:180], 'title': v['title'],
                    'song_title': v['song_title'] or '', 'song_artist': v['song_artist'] or '',
                    'channel': v['channel_title'],
                    'url': f'{PREFIX}/watch/{quote(v["id"], safe="")}',
                    'image': f'{PREFIX}/api/videos/{quote(v["id"], safe="")}/thumbnail' if v['thumbnail'] else ''}
                   for v in videos],
        'channels': chan_list,
    }, headers={'Cache-Control': 'no-store'})


@app.get('/search')
def search(request: Request, q: str = ''):
    """Search public videos and channels together from the persistent database."""
    user = current(request)
    query = q.strip()[:100]
    if not query:
        return page('Suche', '<div class="card"><p>Gib einen Suchbegriff für Videos oder Kanäle ein.</p></div>', user['username'] if user else None)
    videos, channels = search_results(query, 50)
    fed_srch = federation_videos_catalog(query)
    fed_chan_html = ''.join(f'''<a class="channel-card" href="{PREFIX}/federation/channel?peer={quote(str(fc.get('peer') or ''), safe='')}&id={quote(str(fc.get('id') or ''), safe='')}&name={quote(str(fc.get('name') or ''), safe='')}">
        <span class="search-channel-placeholder">🌍</span>
        <h2>{escape(str(fc.get('name') or ''))}</h2><p style="color:#2563eb;font-weight:600">@{escape(str(fc.get('handle') or ''))}@{escape(str(fc.get('instance') or ''))}</p>
        <p>{escape((str(fc.get('description') or 'Föderierter Partner-Kanal'))[:140])}</p></a>''' for fc in fed_srch.get('channels', []))
    channel_results = ''.join(f'''<a class="channel-card" href="{PREFIX}/@{escape(c['name'], quote=True)}">
        {f'<img class="search-channel-avatar" src="{PREFIX}/channels/{c["id"]}/avatar" alt="" onerror="this.hidden=true">' if c['avatar'] else '<span class="search-channel-placeholder">◉</span>'}
        <h2>{escape(c['title'])}</h2><p>@{escape(c['name'])}</p><p>{escape((c['description'] or '')[:140])}</p></a>''' for c in channels) + fed_chan_html
    def _song_line(v):
        st = (v['song_title'] or '').strip()
        sa = (v['song_artist'] or '').strip()
        if not st and not sa:
            return ''
        lbl = f'{sa} – {st}' if sa and st else (st or sa)
        return f'<p style="margin:4px 0;font-size:13px;color:#5b21b6;font-weight:700">🎵 {escape(lbl)}</p>'
    video_results = ''.join(f'''<article class="search-video"><a class="search-video-image" href="{PREFIX}/watch/{escape(v['id'], quote=True)}">
        <span class="search-video-placeholder">▶</span>{f'<img src="{PREFIX}/api/videos/{escape(v["id"], quote=True)}/thumbnail" alt="" loading="lazy" onerror="this.hidden=true">' if v['thumbnail'] else ''}</a>
        <div><a class="search-video-title" href="{PREFIX}/watch/{escape(v['id'], quote=True)}"><strong>{escape(v['title'])}</strong></a>{_song_line(v)}
        <p class="search-video-meta">{int(v['view_count'] or 0)} Aufrufe · {escape((v['created_at'] or '')[:10])}</p>
        <a href="{PREFIX}/@{escape(v['channel_name'], quote=True)}">{escape(v['channel_title'])}</a><p>{escape((v['description'] or '')[:180])}</p></div></article>''' for v in videos)
    style = '''<style>.search-video{display:grid;grid-template-columns:minmax(200px,320px) minmax(0,1fr);gap:20px;margin:18px 0 24px}.search-video-image{position:relative;display:grid;place-items:center;aspect-ratio:16/9;border-radius:12px;overflow:hidden;background:#e2e8f0}.search-video-image img{position:absolute;inset:0;width:100%;height:100%;object-fit:cover}.search-video-placeholder{font-size:35px;color:#64748b}.search-video-title{font-size:19px}.search-video p{color:#64748b;margin:8px 0}.search-video-meta{font-size:13px}.search-channel-avatar,.search-channel-placeholder{width:64px;height:64px;border-radius:50%;object-fit:cover}.search-channel-placeholder{display:grid;place-items:center;background:#e2e8f0;font-size:30px}@media(max-width:700px){.search-video{grid-template-columns:1fr;gap:10px}.search-video-title{font-size:17px}}</style>'''
    body = (style + f'<h2>Kanäle ({len(channels)})</h2>' + (f'<div class="channel-list">{channel_results}</div>' if channels else '<p>Keine Kanäle gefunden.</p>') +
            f'<h2 style="margin-top:32px">Videos ({len(videos)})</h2>' + (video_results or '<p>Keine Videos gefunden.</p>'))
    return page(f'Suche: {query}', body, user['username'] if user else None)

_SAL_SSO_POLICY_CACHE: dict = {'ts': 0.0, 'enforced': False, 'allow_fallback': True}


def _get_sso_policy() -> tuple[bool, bool]:
    now = time.time()
    if now - float(_SAL_SSO_POLICY_CACHE['ts']) < 5.0:
        return bool(_SAL_SSO_POLICY_CACHE['enforced']), bool(_SAL_SSO_POLICY_CACHE['allow_fallback'])
    base = (os.environ.get('SAL_BACKEND_INTERNAL_URL') or 'http://sal-backend:8000').strip().rstrip('/')
    enforced, allow_fallback = False, True
    try:
        import urllib.request as _ureq
        with _ureq.urlopen(f'{base}/internal/backend/policy', timeout=1.5) as resp:
            data = json.loads(resp.read().decode('utf-8'))
        pol = (data or {}).get('sso_policy') or {}
        enforced = bool(pol.get('enforce_all')) or bool((pol.get('platforms') or {}).get('videos'))
        allow_fallback = bool(pol.get('allow_local_admin_fallback', True))
    except Exception:
        pass
    _SAL_SSO_POLICY_CACHE.update({'ts': now, 'enforced': enforced, 'allow_fallback': allow_fallback})
    return enforced, allow_fallback


@app.get('/register')
def register_form():
    sso_enforced, _ = _get_sso_policy()
    if sso_enforced:
        return RedirectResponse(PREFIX + '/sso/start', status_code=303, headers={'Cache-Control': 'no-store'})
    from modules.mail_service import get_auth_mail_policies
    from modules.social_login import render_social_login_buttons
    with database() as db:
        policies = get_auth_mail_policies(db)
        if not policies['registration_enabled']:
            return page(
                'Registrierung deaktiviert',
                f'<section class="card" style="max-width:520px;margin:24px auto">'
                '<h2 style="margin-top:0">🔒 Registrierung derzeit deaktiviert</h2>'
                '<p>Die öffentliche Registrierung neuer Konten ist aktuell vom Administrator deaktiviert.</p>'
                f'<p><a class="button" href="{PREFIX}/login">Zur Anmeldung</a></p></section>',
            )
        social_btns = render_social_login_buttons(db, PREFIX, mode='register')
    verify_hint = (
        '<p style="margin:0 0 14px;padding:10px 12px;border-radius:10px;background:#eff6ff;border:1px solid #bfdbfe;color:#1e3a8a;font-size:13px">'
        '📧 Nach der Registrierung erhältst du eine Aktivierungs-E-Mail, um dein Konto freizuschalten.</p>'
        if policies['email_verification_required'] else ''
    )
    return page(
        'Registrieren',
        f'{verify_hint}<form method="post" action="{PREFIX}/register">'
        '<label>Benutzername<input name="username" required minlength="3" maxlength="40" pattern="[A-Za-z0-9_-]+"></label>'
        '<label>E-Mail-Adresse<input name="email" type="email" required maxlength="200" placeholder="name@beispiel.de"></label>'
        '<label>Passwort<input name="password" type="password" required minlength="12" maxlength="200"></label>'
        '<button>Konto erstellen</button></form>'
        f'{social_btns}<p>Bereits ein Konto? <a href="{PREFIX}/login" style="text-decoration:underline;font-weight:700">Jetzt anmelden</a></p>',
    )

@app.post('/register')
def register(request: Request, username: str = Form(...), email: str = Form(...), password: str = Form(...)):
    sso_enforced, _ = _get_sso_policy()
    if sso_enforced:
        raise HTTPException(403, 'Registrierung deaktiviert – Anmeldung nur über SAL Login (SSO) erlaubt.')
    from modules.mail_service import (
        create_email_token,
        dispatch_mail_event_async,
        get_auth_mail_policies,
        resolve_public_base_url,
        send_email,
    )
    username = username.strip()
    clean_email = email.strip()
    if not re.fullmatch(r'[A-Za-z0-9_-]{3,40}', username) or not 12 <= len(password) <= 200:
        raise HTTPException(422, 'Ungültiger Benutzername oder Passwort (mind. 12 Zeichen).')
    if not re.fullmatch(r'[^@\s]+@[^@\s]+\.[^@\s]+', clean_email) or len(clean_email) > 200:
        raise HTTPException(422, 'Bitte eine gültige E-Mail-Adresse angeben.')
    mail_ok = True
    mail_msg = ''
    base_url = ''
    try:
        with database() as db:
            policies = get_auth_mail_policies(db)
            if not policies['registration_enabled']:
                raise HTTPException(403, 'Die öffentliche Registrierung ist aktuell deaktiviert.')
            if db.execute('SELECT 1 FROM users WHERE LOWER(email)=LOWER(?) AND email <> ""', (clean_email,)).fetchone():
                raise HTTPException(409, 'Diese E-Mail-Adresse ist bereits registriert.')
            verified_flag = 0 if policies['email_verification_required'] else 1
            cursor = db.execute(
                'INSERT INTO users(username,password_hash,email,email_verified) VALUES (?,?,?,?)',
                (username, passwords.hash(password), clean_email, verified_flag),
            )
            uid = int(cursor.lastrowid)
            ch_cur = db.execute('INSERT INTO channels(user_id,name,title) VALUES (?,?,?)', (uid, username, username))
            db.execute('UPDATE users SET profile_channel_id=? WHERE id=?', (int(ch_cur.lastrowid), uid))
            from modules.user_mail import assign_user_mail_address
            assign_user_mail_address(db, uid, username)
            base_url = resolve_public_base_url(request, db, PREFIX)
            if policies['email_verification_required']:
                raw_tok = create_email_token(db, uid, 'verify_email', ttl_seconds=86400)
                verify_url = f"{base_url}/verify-email?token={quote(raw_tok, safe='')}"
                site_row = db.execute("SELECT value FROM video_settings WHERE key='site_title'").fetchone()
                site_title = (site_row['value'] if site_row else '') or 'SAL Videos'
                mail_ok, mail_msg = send_email(
                    db,
                    clean_email,
                    f'Konto aktivieren · {site_title}',
                    f'Hallo {username},\n\nwillkommen bei {site_title}!\n\n'
                    f'Bitte bestätige deine E-Mail-Adresse über folgenden Link, um dein Konto zu aktivieren:\n\n'
                    f'{verify_url}\n\nDer Link ist 24 Stunden gültig.\n\nViele Grüße\n{site_title}',
                )
    except sqlite3.IntegrityError:
        raise HTTPException(409, 'Dieser Benutzername ist bereits vergeben.')
    dispatch_mail_event_async(
        database,
        'new_user_registered',
        context={'username': username, 'email': clean_email, 'rel_url': '/admin?section=users'},
        base_url=base_url,
    )
    if policies['email_verification_required']:
        warn_html = (
            f'<div role="alert" style="margin:12px 0;padding:10px 14px;border-radius:10px;background:#fef2f2;border:1px solid #fecaca;color:#991b1b;font-size:13px">'
            f'⚠️ Hinweis zum E-Mail-Versand: {escape(mail_msg)}</div>'
            if not mail_ok else ''
        )
        return page(
            'Konto aktivieren',
            f'<section class="card" style="max-width:540px;margin:24px auto">'
            '<h2 style="margin-top:0">📧 Bitte bestätige deine E-Mail-Adresse</h2>'
            f'<p>Dein Konto <strong>{escape(username)}</strong> wurde erstellt. Wir haben einen Aktivierungslink an '
            f'<strong>{escape(clean_email)}</strong> gesendet.</p>'
            f'{warn_html}'
            '<p style="color:#475569;font-size:14px">Öffne den Link in der E-Mail (24 Stunden gültig), um dein Konto freizuschalten und dich anzumelden.</p>'
            f'<div style="display:flex;gap:10px;flex-wrap:wrap;margin-top:16px">'
            f'<a class="button" href="{PREFIX}/login">Zur Anmeldung</a>'
            f'<a class="button" href="{PREFIX}/resend-verification" style="background:#334155">📨 Link erneut senden</a>'
            '</div></section>',
        )
    pending_invite = request.session.get('pending_team_invite')
    request.session.clear()
    request.session['uid'] = uid
    if pending_invite:
        return RedirectResponse(f'{PREFIX}/team-invite/{quote(str(pending_invite), safe="")}', status_code=303)
    return RedirectResponse(PREFIX + '/my', status_code=303)

@app.get('/login')
def login_form(request: Request, notice: str = '', error: str = '', unverified: str = ''):
    if current(request):
        candidate = request.query_params.get('next') or request.headers.get('referer', '')
        try:
            if video_profile_origin(candidate):
                return RedirectResponse(candidate, status_code=303, headers={'Cache-Control': 'no-store'})
        except ValueError:
            pass
        return RedirectResponse(PREFIX + '/my', status_code=303, headers={'Cache-Control': 'no-store'})
    if request.headers.get('x-sal-direct-alias') == 'video' and not current(request) and request.query_params.get('sso_unavailable') != '1':
        return RedirectResponse(PREFIX + '/sso/start?silent=1', status_code=303, headers={'Cache-Control': 'no-store'})
    sso_enforced, allow_fallback = _get_sso_policy()
    if sso_enforced and (not allow_fallback or (request.query_params.get('local_admin') != '1' and not error and not notice)):
        if not error and not notice:
            return RedirectResponse(PREFIX + '/sso/start', status_code=303, headers={'Cache-Control': 'no-store'})
        if not allow_fallback:
            err_box = f'<div role="alert" style="margin-bottom:14px;padding:11px 14px;border-radius:10px;background:#fef2f2;border:1px solid #fecaca;color:#991b1b;font-weight:600">⚠️ {escape(error)}</div>' if error else ''
            return page(
                'Anmelden',
                f'{err_box}<section class="card" style="max-width:460px;margin:24px auto">'
                '<h2 style="margin-top:0">🔐 Anmeldung nur über SAL Login (SSO)</h2>'
                '<p>Der Administrator hat den zentralen SAL Login (SSO) für SAL Videos aktiviert.</p>'
                f'<p><a class="button" href="{PREFIX}/sso/start">🔐 Mit SAL Login (SSO) anmelden</a></p></section>',
            )
    from modules.mail_service import get_auth_mail_policies
    from modules.social_login import render_social_login_buttons
    with database() as db:
        policies = get_auth_mail_policies(db)
        social_btns = render_social_login_buttons(db, PREFIX, mode='login')
    alert_html = ''
    if error:
        extra_resend = (
            f' <a href="{PREFIX}/resend-verification" style="text-decoration:underline;font-weight:800;color:#991b1b">Aktivierungs-E-Mail erneut senden</a>'
            if unverified == '1' else ''
        )
        alert_html = f'<div role="alert" style="margin-bottom:14px;padding:11px 14px;border-radius:10px;background:#fef2f2;border:1px solid #fecaca;color:#991b1b;font-weight:600">⚠️ {escape(error)}{extra_resend}</div>'
    elif notice:
        alert_html = f'<div role="status" style="margin-bottom:14px;padding:11px 14px;border-radius:10px;background:#ecfdf5;border:1px solid #86efac;color:#166534;font-weight:600">✅ {escape(notice)}</div>'
    reg_line = (
        f'<p>Noch kein Konto? <a href="{PREFIX}/register" style="text-decoration:underline;font-weight:700">Jetzt registrieren</a></p>'
        if policies['registration_enabled'] else ''
    )
    return page(
        'Anmelden',
        f'{alert_html}<form method="post" action="{PREFIX}/login">'
        '<label>Benutzername oder E-Mail<input name="username" required></label>'
        '<label>Passwort<input name="password" type="password" required></label>'
        '<div style="display:flex;align-items:center;justify-content:space-between;gap:12px;flex-wrap:wrap">'
        '<button>Anmelden</button>'
        f'<a href="{PREFIX}/forgot-password" style="font-size:14px;font-weight:700;color:#be123c;text-decoration:underline">Passwort vergessen?</a>'
        '</div></form>'
        f'{social_btns}<p>Oder mit deinem bestehenden SAL-Suite-Konto (Single Sign-On):</p>'
        f'<p><a class="button" href="{PREFIX}/sso/start">🔐 Mit SAL Login (SSO) anmelden</a></p>{reg_line}',
    )

@app.get('/sso/start')
def sso_start(request: Request):
    state = secrets.token_urlsafe(32)
    request.session['sso_state'] = state
    if request.query_params.get('link') == '1':
        actor = current(request)
        if actor:
            request.session['sso_link_uid'] = int(actor['id'])
        else:
            request.session.pop('sso_link_uid', None)
    else:
        request.session.pop('sso_link_uid', None)
    alias = request.url.hostname if request.headers.get('x-sal-direct-alias') == 'video' else None
    suite = ''
    if alias:
        raw_sso = (os.environ.get('SAL_SSO_URL') or '').strip().rstrip('/')
        if raw_sso.endswith('/sso'):
            raw_sso = raw_sso[:-4]
        if raw_sso.startswith(('http://', 'https://')):
            suite = raw_sso
        else:
            raw_pub = os.environ.get('SAL_SUITE_URL', '').rstrip('/')
            p_pub = urlsplit(raw_pub)
            h_pub = (p_pub.hostname or '').lower()
            for _pr in ('www.', 'agency.', 'sso.'):
                if h_pub.startswith(_pr):
                    h_pub = h_pub[len(_pr):]
                    break
            suite = f"{p_pub.scheme or 'https'}://sso.{h_pub}" + (f":{p_pub.port}" if p_pub.port else "") if (h_pub and '.' in h_pub) else raw_pub
        parts = urlsplit(suite)
        if parts.scheme != 'https' or not parts.hostname or parts.username or parts.password or parts.query or parts.fragment:
            raise HTTPException(503, 'SAL_SUITE_URL ist nicht gültig.')
    silent = '&silent=1' if request.query_params.get('silent') == '1' else ''
    return RedirectResponse(suite + '/agency/video-login?state=' + state + ('&alias=' + quote(alias, safe='') if alias else '') + silent, status_code=303, headers={'Cache-Control': 'no-store'})

@app.get('/sso/callback')
def sso_callback(request: Request, token: str = ''):
    state = request.session.pop('sso_state', None)
    link_uid = request.session.pop('sso_link_uid', None)
    if not state:
        raise HTTPException(400, 'Bitte die Anmeldung erneut starten.')
    try:
        claims = jwt.decode(token, os.environ['SAL_VIDEO_SSO_SECRET'], algorithms=['HS256'],
                            issuer='sal-agency', audience='sal-videos', options={'require': ['exp', 'iat', 'sub', 'state']})
        if not secrets.compare_digest(state, claims['state']):
            raise ValueError('state')
        agency_id = int(claims['sub'])
        if agency_id < 1:
            raise ValueError('user')
    except (jwt.InvalidTokenError, ValueError, TypeError, KeyError):
        raise HTTPException(403, 'Die Anmeldung ist ungültig oder abgelaufen.')
    with database() as db:
        linked = db.execute('SELECT video_user_id FROM agency_accounts WHERE agency_user_id=?', (agency_id,)).fetchone()
        if link_uid:
            if linked and int(linked['video_user_id']) != int(link_uid):
                raise HTTPException(409, 'Dieses SAL-Suite-Konto ist bereits mit einem anderen SAL-Videos-Benutzer verknüpft.')
            existing_for_user = db.execute('SELECT agency_user_id FROM agency_accounts WHERE video_user_id=?', (int(link_uid),)).fetchone()
            if not existing_for_user and not linked:
                db.execute('INSERT INTO agency_accounts(agency_user_id,video_user_id) VALUES (?,?)', (agency_id, int(link_uid)))
            if claims.get('role') == 'admin' or claims.get('video_admin') is True:
                request.session['admin_until'] = int(time.time()) + 8 * 60 * 60
            return RedirectResponse(PREFIX + '/account?tab=connections&notice=SAL+Login+wurde+erfolgreich+verkn%C3%BCpft.', status_code=303, headers={'Cache-Control': 'no-store', 'Referrer-Policy': 'no-referrer'})
        if linked:
            uid = linked['video_user_id']
        else:
            name = re.sub(r'[^A-Za-z0-9_-]', '-', str(claims.get('name', '')))[:25].strip('-_') or 'suite'
            base = name + '-suite-' + str(agency_id)
            candidate, number = base, 1
            while db.execute('SELECT 1 FROM users WHERE LOWER(username)=LOWER(?)', (candidate,)).fetchone() or db.execute('SELECT 1 FROM channels WHERE LOWER(name)=LOWER(?)', (candidate,)).fetchone():
                number += 1
                candidate = base + '-' + str(number)
            uid = db.execute('INSERT INTO users(username,password_hash) VALUES (?,?)', (candidate, '')).lastrowid
            ch_cur = db.execute('INSERT INTO channels(user_id,name,title) VALUES (?,?,?)', (uid, candidate, str(claims.get('name', 'SAL Suite'))[:100]))
            db.execute('UPDATE users SET profile_channel_id=? WHERE id=?', (int(ch_cur.lastrowid), int(uid)))
            db.execute('INSERT INTO agency_accounts(agency_user_id,video_user_id) VALUES (?,?)', (agency_id, uid))
            from modules.user_mail import assign_user_mail_address
            assign_user_mail_address(db, int(uid), candidate)
    pending_invite = request.session.get('pending_team_invite')
    request.session.clear()
    request.session['uid'] = uid
    if claims.get('role') == 'admin' or claims.get('video_admin') is True:
        request.session['admin_until'] = int(time.time()) + 8 * 60 * 60
    if pending_invite:
        return RedirectResponse(f'{PREFIX}/team-invite/{quote(str(pending_invite), safe="")}', status_code=303, headers={'Cache-Control': 'no-store', 'Referrer-Policy': 'no-referrer'})
    return RedirectResponse(PREFIX + '/my', status_code=303, headers={'Cache-Control': 'no-store', 'Referrer-Policy': 'no-referrer'})

@app.post('/login')
def login(request: Request, username: str = Form(...), password: str = Form(...)):
    sso_enforced, allow_fallback = _get_sso_policy()
    if sso_enforced and not allow_fallback:
        raise HTTPException(403, 'Anmeldung nur über SAL Login (SSO) erlaubt.')
    from modules.mail_service import get_auth_mail_policies
    ident = username.strip()
    with database() as db:
        user = db.execute('SELECT * FROM users WHERE LOWER(username)=LOWER(?) OR (email <> "" AND LOWER(email)=LOWER(?))', (ident, ident)).fetchone()
        policies = get_auth_mail_policies(db)
    if not user or user['status'] != 'active' or not user['password_hash'] or not passwords.verify(password, user['password_hash']):
        raise HTTPException(401, 'Benutzername oder Passwort ungültig.')
    if sso_enforced and allow_fallback:
        is_adm = (
            bool(user['is_admin'] if 'is_admin' in user.keys() else 0)
            or str(user['role'] if 'role' in user.keys() else '').lower() == 'admin'
            or str(user['username']).lower() == str(os.environ.get('SAL_ADMIN_USERNAME', 'admin')).strip().lower()
        )
        if not is_adm:
            raise HTTPException(403, 'Anmeldung nur über SAL Login (SSO) erlaubt.')
    if policies['email_verification_required'] and not int(user['email_verified'] if 'email_verified' in user.keys() else 1):
        return RedirectResponse(
            PREFIX + '/login?unverified=1&error=' + quote('Dein Konto ist noch nicht aktiviert. Bitte bestätige zuerst deine E-Mail-Adresse.'),
            status_code=303,
        )
    pending_invite = request.session.get('pending_team_invite')
    if user['twofa_enabled']:
        method = (user['twofa_method'] or 'totp').strip().lower()
        if method == 'email':
            from modules.account_security import create_email_2fa_code
            from modules.mail_service import send_email
            with database() as db:
                code = create_email_2fa_code(db, int(user['id']))
                send_email(
                    db,
                    user['email'] or '',
                    'Dein SAL Videos 2FA-Bestätigungscode',
                    f'Hallo {user["username"]},\n\ndein Bestätigungscode für die Anmeldung lautet:\n\n{code}\n\nDer Code ist 10 Minuten gültig.',
                )
        request.session.clear()
        request.session['pending_2fa_uid'] = int(user['id'])
        request.session['pending_2fa_ts'] = int(time.time())
        if pending_invite:
            request.session['pending_team_invite'] = pending_invite
        return RedirectResponse(PREFIX + '/login/2fa', status_code=303, headers={'Cache-Control': 'no-store'})
    request.session.clear()
    request.session['uid'] = user['id']
    if pending_invite:
        return RedirectResponse(f'{PREFIX}/team-invite/{quote(str(pending_invite), safe="")}', status_code=303)
    return RedirectResponse(PREFIX + '/my', status_code=303)


@app.get('/login/2fa')
def login_2fa_form(request: Request, error: str = '', notice: str = ''):
    pending_uid = request.session.get('pending_2fa_uid')
    pending_ts = int(request.session.get('pending_2fa_ts') or 0)
    if not pending_uid or int(time.time()) - pending_ts > 600:
        request.session.pop('pending_2fa_uid', None)
        return RedirectResponse(PREFIX + '/login', status_code=303)
    with database() as db:
        u = db.execute('SELECT username, email, twofa_method FROM users WHERE id=?', (int(pending_uid),)).fetchone()
    if not u:
        return RedirectResponse(PREFIX + '/login', status_code=303)
    method = (u['twofa_method'] or 'totp').lower()
    hint = (
        f'Wir haben einen 6-stelligen Code an <strong>{escape(u["email"] or "deine E-Mail")}</strong> gesendet.'
        if method == 'email'
        else 'Öffne deine Authenticator-App (z. B. Google Authenticator, Authy oder 1Password) und gib den 6-stelligen Code ein.'
    )
    resend_btn = (
        f'<form method="post" action="{PREFIX}/login/2fa/resend" style="margin-top:10px"><button type="submit" style="background:#334155!important">📨 Code erneut senden</button></form>'
        if method == 'email' else ''
    )
    msg_box = (
        f'<div role="alert" style="margin-bottom:12px;padding:10px 14px;border-radius:10px;background:#fef2f2;border:1px solid #fecaca;color:#991b1b;font-weight:600">⚠️ {escape(error)}</div>'
        if error else
        (f'<div role="status" style="margin-bottom:12px;padding:10px 14px;border-radius:10px;background:#ecfdf5;border:1px solid #86efac;color:#166534;font-weight:600">✅ {escape(notice)}</div>' if notice else '')
    )
    body = (
        f'<section class="card" style="max-width:460px;margin:20px auto"><h2 style="margin-top:0">🔐 Zwei-Faktor-Authentifizierung</h2>'
        f'{msg_box}<p>{hint}</p>'
        f'<form method="post" action="{PREFIX}/login/2fa" style="display:grid;gap:12px">'
        '<label>6-stelliger Code oder Backup-Code<input name="code" required autocomplete="one-time-code" placeholder="123456" autofocus></label>'
        '<button type="submit">Bestätigen &amp; anmelden</button></form>'
        f'{resend_btn}<p style="margin-top:14px"><a href="{PREFIX}/login">← Zurück zur Anmeldung</a></p></section>'
    )
    return page('2FA-Bestätigung', body)


@app.post('/login/2fa/resend')
def login_2fa_resend(request: Request):
    pending_uid = request.session.get('pending_2fa_uid')
    if not pending_uid:
        return RedirectResponse(PREFIX + '/login', status_code=303)
    from modules.account_security import create_email_2fa_code
    from modules.mail_service import send_email
    with database() as db:
        u = db.execute('SELECT id, username, email, twofa_method FROM users WHERE id=?', (int(pending_uid),)).fetchone()
        if not u or u['twofa_method'] != 'email':
            return RedirectResponse(PREFIX + '/login/2fa', status_code=303)
        code = create_email_2fa_code(db, int(u['id']))
        ok, msg = send_email(
            db,
            u['email'] or '',
            'Dein SAL Videos 2FA-Bestätigungscode',
            f'Hallo {u["username"]},\n\ndein neuer Bestätigungscode lautet:\n\n{code}\n\nDer Code ist 10 Minuten gültig.',
        )
    if not ok:
        return RedirectResponse(PREFIX + '/login/2fa?error=' + quote(msg), status_code=303)
    return RedirectResponse(PREFIX + '/login/2fa?notice=' + quote('Ein neuer Code wurde per E-Mail gesendet.'), status_code=303)


@app.post('/login/2fa')
def login_2fa_verify(request: Request, code: str = Form(...)):
    pending_uid = request.session.get('pending_2fa_uid')
    pending_ts = int(request.session.get('pending_2fa_ts') or 0)
    if not pending_uid or int(time.time()) - pending_ts > 600:
        request.session.pop('pending_2fa_uid', None)
        return RedirectResponse(PREFIX + '/login', status_code=303)
    from modules.account_security import consume_backup_code, decrypt_2fa_secret, verify_email_2fa_code, verify_totp
    with database() as db:
        u = db.execute('SELECT * FROM users WHERE id=?', (int(pending_uid),)).fetchone()
        if not u or u['status'] != 'active':
            return RedirectResponse(PREFIX + '/login', status_code=303)
        method = (u['twofa_method'] or 'totp').lower()
        ok = False
        if method == 'email':
            ok = verify_email_2fa_code(db, int(u['id']), code)
        else:
            secret_b32 = decrypt_2fa_secret(u['twofa_secret'] or '')
            ok = verify_totp(secret_b32, code)
        if not ok:
            ok = consume_backup_code(db, int(u['id']), u['twofa_backup_hashes'] or '[]', code)
    if not ok:
        return RedirectResponse(PREFIX + '/login/2fa?error=' + quote('Der eingegebene Code ist ungültig oder abgelaufen.'), status_code=303)
    pending_invite = request.session.get('pending_team_invite')
    request.session.clear()
    request.session['uid'] = int(u['id'])
    if pending_invite:
        return RedirectResponse(f'{PREFIX}/team-invite/{quote(str(pending_invite), safe="")}', status_code=303)
    return RedirectResponse(PREFIX + '/my', status_code=303)


@app.get('/verify-email')
def verify_email_route(token: str = ''):
    from modules.mail_service import consume_email_token
    with database() as db:
        uid = consume_email_token(db, token, 'verify_email')
        if not uid:
            return RedirectResponse(
                PREFIX + '/login?unverified=1&error=' + quote('Der Aktivierungslink ist ungültig oder abgelaufen.'),
                status_code=303,
            )
        db.execute('UPDATE users SET email_verified=1 WHERE id=?', (int(uid),))
    return RedirectResponse(
        PREFIX + '/login?notice=' + quote('Dein Konto wurde erfolgreich aktiviert! Du kannst dich jetzt anmelden.'),
        status_code=303,
    )


@app.get('/resend-verification')
def resend_verification_form(notice: str = '', error: str = ''):
    msg_box = (
        f'<div role="alert" style="margin-bottom:12px;padding:10px 14px;border-radius:10px;background:#fef2f2;border:1px solid #fecaca;color:#991b1b;font-weight:600">⚠️ {escape(error)}</div>'
        if error else
        (f'<div role="status" style="margin-bottom:12px;padding:10px 14px;border-radius:10px;background:#ecfdf5;border:1px solid #86efac;color:#166534;font-weight:600">✅ {escape(notice)}</div>' if notice else '')
    )
    body = (
        f'<section class="card" style="max-width:480px;margin:20px auto">'
        '<h2 style="margin-top:0">📨 Aktivierungs-E-Mail erneut senden</h2>'
        f'{msg_box}<p>Gib deine registrierte E-Mail-Adresse ein, um einen neuen Aktivierungslink zu erhalten.</p>'
        f'<form method="post" action="{PREFIX}/resend-verification" style="display:grid;gap:12px">'
        '<label>E-Mail-Adresse<input name="email" type="email" required maxlength="200" placeholder="name@beispiel.de"></label>'
        '<button type="submit">Aktivierungslink senden</button></form>'
        f'<p style="margin-top:14px"><a href="{PREFIX}/login">← Zurück zur Anmeldung</a></p></section>'
    )
    return page('Konto aktivieren', body)


@app.post('/resend-verification')
def resend_verification_submit(request: Request, email: str = Form(...)):
    from modules.mail_service import create_email_token, get_mail_config, resolve_public_base_url, send_email
    clean_email = email.strip()
    with database() as db:
        if not get_mail_config(db)['configured']:
            return RedirectResponse(
                PREFIX + '/resend-verification?error=' + quote('Der Mailserver ist derzeit nicht konfiguriert. Bitte wende dich an einen Administrator.'),
                status_code=303,
            )
        u = db.execute(
            "SELECT id, username, email, email_verified FROM users WHERE status='active' AND email <> '' AND LOWER(email)=LOWER(?)",
            (clean_email,),
        ).fetchone()
        if u and not int(u['email_verified'] if 'email_verified' in u.keys() else 1):
            raw_tok = create_email_token(db, int(u['id']), 'verify_email', ttl_seconds=86400)
            base_url = resolve_public_base_url(request, db, PREFIX)
            verify_url = f"{base_url}/verify-email?token={quote(raw_tok, safe='')}"
            site_row = db.execute("SELECT value FROM video_settings WHERE key='site_title'").fetchone()
            site_title = (site_row['value'] if site_row else '') or 'SAL Videos'
            ok, msg = send_email(
                db,
                u['email'],
                f'Konto aktivieren · {site_title}',
                f'Hallo {u["username"]},\n\nhier ist dein neuer Aktivierungslink für {site_title}:\n\n'
                f'{verify_url}\n\nDer Link ist 24 Stunden gültig.\n\nViele Grüße\n{site_title}',
            )
            if not ok:
                return RedirectResponse(PREFIX + '/resend-verification?error=' + quote(msg), status_code=303)
    return RedirectResponse(
        PREFIX + '/resend-verification?notice=' + quote('Falls ein noch nicht aktiviertes Konto mit dieser E-Mail-Adresse existiert, wurde ein neuer Aktivierungslink gesendet.'),
        status_code=303,
    )


@app.get('/forgot-password')
def forgot_password_form(notice: str = '', error: str = ''):
    msg_box = (
        f'<div role="alert" style="margin-bottom:12px;padding:10px 14px;border-radius:10px;background:#fef2f2;border:1px solid #fecaca;color:#991b1b;font-weight:600">⚠️ {escape(error)}</div>'
        if error else
        (f'<div role="status" style="margin-bottom:12px;padding:10px 14px;border-radius:10px;background:#ecfdf5;border:1px solid #86efac;color:#166534;font-weight:600">✅ {escape(notice)}</div>' if notice else '')
    )
    body = (
        f'<section class="card" style="max-width:480px;margin:20px auto">'
        '<h2 style="margin-top:0">🔑 Passwort vergessen?</h2>'
        f'{msg_box}<p>Gib deinen Benutzernamen oder deine hinterlegte E-Mail-Adresse ein. Wir senden dir einen Link zum Zurücksetzen deines Passworts.</p>'
        f'<form method="post" action="{PREFIX}/forgot-password" style="display:grid;gap:12px">'
        '<label>Benutzername oder E-Mail<input name="ident" required maxlength="200" placeholder="Benutzername oder name@beispiel.de"></label>'
        '<button type="submit">Reset-Link anfordern</button></form>'
        f'<p style="margin-top:14px"><a href="{PREFIX}/login">← Zurück zur Anmeldung</a></p></section>'
    )
    return page('Passwort vergessen', body)


@app.post('/forgot-password')
def forgot_password_submit(request: Request, ident: str = Form(...)):
    from modules.mail_service import create_email_token, get_mail_config, resolve_public_base_url, send_email
    clean_ident = ident.strip()
    with database() as db:
        if not get_mail_config(db)['configured']:
            return RedirectResponse(
                PREFIX + '/forgot-password?error=' + quote('Der Mailserver ist derzeit noch nicht konfiguriert. Bitte wende dich an einen Administrator.'),
                status_code=303,
            )
        u = db.execute(
            "SELECT id, username, email FROM users WHERE status='active' AND (LOWER(username)=LOWER(?) OR (email <> '' AND LOWER(email)=LOWER(?)))",
            (clean_ident, clean_ident),
        ).fetchone()
        if u and (u['email'] or '').strip():
            raw_tok = create_email_token(db, int(u['id']), 'reset_password', ttl_seconds=3600)
            base_url = resolve_public_base_url(request, db, PREFIX)
            reset_url = f"{base_url}/reset-password?token={quote(raw_tok, safe='')}"
            site_row = db.execute("SELECT value FROM video_settings WHERE key='site_title'").fetchone()
            site_title = (site_row['value'] if site_row else '') or 'SAL Videos'
            ok, msg = send_email(
                db,
                u['email'],
                f'Passwort zurücksetzen · {site_title}',
                f'Hallo {u["username"]},\n\ndu hast das Zurücksetzen deines Passworts bei {site_title} angefordert.\n\n'
                f'Öffne diesen Link, um ein neues Passwort festzulegen:\n{reset_url}\n\n'
                f'Der Link ist 1 Stunde gültig. Falls du das nicht warst, kannst du diese E-Mail ignorieren.\n\nViele Grüße\n{site_title}',
            )
            if not ok:
                return RedirectResponse(PREFIX + '/forgot-password?error=' + quote(msg), status_code=303)
    return RedirectResponse(
        PREFIX + '/forgot-password?notice=' + quote('Falls ein passendes Konto mit hinterlegter E-Mail-Adresse existiert, haben wir einen Link zum Zurücksetzen gesendet (1 Stunde gültig).'),
        status_code=303,
    )


@app.get('/reset-password')
def reset_password_form(token: str = '', error: str = ''):
    from modules.mail_service import peek_email_token
    with database() as db:
        uid = peek_email_token(db, token, 'reset_password')
    if not uid:
        return page(
            'Link ungültig',
            f'<section class="card" style="max-width:480px;margin:20px auto">'
            '<h2 style="margin-top:0">⚠️ Link ungültig oder abgelaufen</h2>'
            '<p>Dieser Link zum Zurücksetzen des Passworts ist leider abgelaufen oder wurde bereits verwendet.</p>'
            f'<p><a class="button" href="{PREFIX}/forgot-password">Neuen Reset-Link anfordern</a></p></section>',
        )
    err_box = (
        f'<div role="alert" style="margin-bottom:12px;padding:10px 14px;border-radius:10px;background:#fef2f2;border:1px solid #fecaca;color:#991b1b;font-weight:600">⚠️ {escape(error)}</div>'
        if error else ''
    )
    body = (
        f'<section class="card" style="max-width:480px;margin:20px auto">'
        '<h2 style="margin-top:0">🔒 Neues Passwort festlegen</h2>'
        f'{err_box}<form method="post" action="{PREFIX}/reset-password" style="display:grid;gap:12px">'
        f'<input type="hidden" name="token" value="{escape(token)}">'
        '<label>Neues Passwort (mind. 12 Zeichen)<input name="new_password" type="password" required minlength="12" maxlength="200" autofocus></label>'
        '<label>Neues Passwort wiederholen<input name="confirm_password" type="password" required minlength="12" maxlength="200"></label>'
        '<button type="submit">Passwort speichern</button></form></section>'
    )
    return page('Neues Passwort', body)


@app.post('/reset-password')
def reset_password_submit(token: str = Form(...), new_password: str = Form(...), confirm_password: str = Form(...)):
    from modules.mail_service import consume_email_token
    if new_password != confirm_password:
        return RedirectResponse(
            PREFIX + '/reset-password?token=' + quote(token, safe='') + '&error=' + quote('Die beiden Passwörter stimmen nicht überein.'),
            status_code=303,
        )
    if not 12 <= len(new_password) <= 200:
        return RedirectResponse(
            PREFIX + '/reset-password?token=' + quote(token, safe='') + '&error=' + quote('Das Passwort muss zwischen 12 und 200 Zeichen lang sein.'),
            status_code=303,
        )
    with database() as db:
        uid = consume_email_token(db, token, 'reset_password')
        if not uid:
            return RedirectResponse(
                PREFIX + '/forgot-password?error=' + quote('Der Reset-Link ist ungültig oder abgelaufen. Bitte fordere einen neuen Link an.'),
                status_code=303,
            )
        db.execute('UPDATE users SET password_hash=?, email_verified=1 WHERE id=?', (passwords.hash(new_password), int(uid)))
    return RedirectResponse(
        PREFIX + '/login?notice=' + quote('Dein Passwort wurde erfolgreich zurückgesetzt. Du kannst dich jetzt anmelden.'),
        status_code=303,
    )

@app.post('/logout')
def logout(request: Request):
    request.session.clear()
    return RedirectResponse(PREFIX + '/', status_code=303)


@app.post('/account/delete')
def delete_own_account(request: Request, confirmation: str = Form(...)):
    """Remove only the SAL Videos identity; a linked SAL Suite account stays intact."""
    user = current(request)
    if not user:
        raise HTTPException(401)
    if confirmation.strip() != user['username']:
        raise HTTPException(422, 'Zur Bestätigung muss der eigene Benutzername eingegeben werden.')
    with database() as db:
        channels = db.execute('SELECT id,avatar,banner,watermark FROM channels WHERE user_id=?', (user['id'],)).fetchall()
        channel_ids = [row['id'] for row in channels]
        videos = db.execute('SELECT id,filename FROM videos WHERE channel_id IN (SELECT id FROM channels WHERE user_id=?)', (user['id'],)).fetchall()
        db.execute('DELETE FROM playlist_videos WHERE playlist_id IN (SELECT id FROM playlists WHERE channel_id IN (SELECT id FROM channels WHERE user_id=?)) OR video_id IN (SELECT id FROM videos WHERE channel_id IN (SELECT id FROM channels WHERE user_id=?))', (user['id'], user['id']))
        db.execute('DELETE FROM playlists WHERE channel_id IN (SELECT id FROM channels WHERE user_id=?)', (user['id'],))
        db.execute('DELETE FROM comment_reactions WHERE comment_id IN (SELECT id FROM video_comments WHERE video_id IN (SELECT id FROM videos WHERE channel_id IN (SELECT id FROM channels WHERE user_id=?)))', (user['id'],))
        db.execute('DELETE FROM video_comments WHERE video_id IN (SELECT id FROM videos WHERE channel_id IN (SELECT id FROM channels WHERE user_id=?))', (user['id'],))
        db.execute('DELETE FROM video_reactions WHERE video_id IN (SELECT id FROM videos WHERE channel_id IN (SELECT id FROM channels WHERE user_id=?))', (user['id'],))
        db.execute('DELETE FROM video_views WHERE video_id IN (SELECT id FROM videos WHERE channel_id IN (SELECT id FROM channels WHERE user_id=?))', (user['id'],))
        db.execute('DELETE FROM content_reports WHERE channel_id IN (SELECT id FROM channels WHERE user_id=?) OR video_id IN (SELECT id FROM videos WHERE channel_id IN (SELECT id FROM channels WHERE user_id=?))', (user['id'], user['id']))
        db.execute('DELETE FROM podcast_episodes WHERE podcast_id IN (SELECT id FROM podcasts WHERE channel_id IN (SELECT id FROM channels WHERE user_id=?)) OR video_id IN (SELECT id FROM videos WHERE channel_id IN (SELECT id FROM channels WHERE user_id=?))', (user['id'], user['id']))
        db.execute('DELETE FROM podcasts WHERE channel_id IN (SELECT id FROM channels WHERE user_id=?)', (user['id'],))
        db.execute('DELETE FROM channel_posts WHERE channel_id IN (SELECT id FROM channels WHERE user_id=?)', (user['id'],))
        db.execute('DELETE FROM videos WHERE channel_id IN (SELECT id FROM channels WHERE user_id=?)', (user['id'],))
        db.execute('DELETE FROM channel_links WHERE channel_id IN (SELECT id FROM channels WHERE user_id=?)', (user['id'],))
        db.execute('DELETE FROM channel_subscriptions WHERE channel_id IN (SELECT id FROM channels WHERE user_id=?) OR user_id=?', (user['id'], user['id']))
        db.execute('DELETE FROM channel_profile_subscriptions WHERE channel_id IN (SELECT id FROM channels WHERE user_id=?) OR subscriber_channel_id IN (SELECT id FROM channels WHERE user_id=?)', (user['id'], user['id']))
        db.execute('DELETE FROM agency_artist_channels WHERE channel_id IN (SELECT id FROM channels WHERE user_id=?)', (user['id'],))
        db.execute('DELETE FROM music_artist_channels WHERE channel_id IN (SELECT id FROM channels WHERE user_id=?)', (user['id'],))
        db.execute('DELETE FROM channel_members WHERE user_id=? OR channel_id IN (SELECT id FROM channels WHERE user_id=?)', (user['id'], user['id']))
        db.execute('DELETE FROM channel_team_invites WHERE invited_by=? OR channel_id IN (SELECT id FROM channels WHERE user_id=?)', (user['id'], user['id']))
        db.execute('DELETE FROM channels WHERE user_id=?', (user['id'],))
        db.execute('DELETE FROM channel_followers WHERE user_id=? OR channel_id IN (SELECT id FROM channels WHERE user_id=?)', (user['id'], user['id']))
        db.execute('DELETE FROM social_login_identities WHERE user_id=?', (user['id'],))
        db.execute('DELETE FROM agency_accounts WHERE video_user_id=?', (user['id'],))
        db.execute('DELETE FROM notifications WHERE user_id=?', (user['id'],))
        db.execute('DELETE FROM direct_messages WHERE sender_id=? OR recipient_id=?', (user['id'], user['id']))
        db.execute('DELETE FROM direct_message_blocks WHERE user_id=? OR blocked_user_id=?', (user['id'], user['id']))
        db.execute('DELETE FROM users WHERE id=?', (user['id'],))
    for video in videos:
        filename = video['filename']
        if re.fullmatch(r'[a-f0-9]{32}\.(mp4|webm)', filename):
            (DATA / 'videos' / filename).unlink(missing_ok=True)
        for image in (DATA / 'images').glob(video['id'] + '-*.jpg'):
            image.unlink(missing_ok=True)
    for channel in channels:
        for image_name in (channel['avatar'], channel['banner']):
            if re.fullmatch(r'[a-f0-9]{32}\.jpg', image_name):
                (DATA / 'images' / image_name).unlink(missing_ok=True)
        if re.fullmatch(r'[a-f0-9]{32}\.png', channel['watermark']):
            (DATA / 'images' / channel['watermark']).unlink(missing_ok=True)
    request.session.clear()
    return RedirectResponse(PREFIX + '/?notice=Konto+wurde+aus+SAL+Videos+entfernt.', status_code=303)


@app.post('/account/avatar')
def upload_account_avatar(request: Request, image: UploadFile = File(...)):
    user = current(request)
    if not user:
        raise HTTPException(401)
    with database() as db:
        prof_ch = ensure_user_profile_channel(db, int(user['id']))
        if not prof_ch:
            raise HTTPException(404)
        linked = db.execute('SELECT artist_id FROM music_artist_channels WHERE channel_id=?', (prof_ch['id'],)).fetchone()
    if linked:
        return RedirectResponse(
            PREFIX + '/account?tab=profile&error=' + quote('Das Profilbild dieses verknüpften Artist-Kanals wird in SAL Music verwaltet.'),
            status_code=303,
        )
    folder = DATA / 'images'
    folder.mkdir(exist_ok=True)
    name = secrets.token_hex(16) + '.jpg'
    try:
        save_image(image, folder / name)
    except HTTPException as exc:
        return RedirectResponse(PREFIX + '/account?tab=profile&error=' + quote(str(exc.detail)), status_code=303)
    with database() as db:
        db.execute('UPDATE channels SET avatar=? WHERE id=? AND user_id=?', (name, prof_ch['id'], prof_ch['user_id']))
    if re.fullmatch(r'[a-f0-9]{32}\.(?:jpg|webp)', prof_ch['avatar'] or ''):
        (folder / prof_ch['avatar']).unlink(missing_ok=True)
    from modules.cache_layer import invalidate_media_meta, invalidate_feed_cache
    invalidate_media_meta(channel_id=prof_ch['id'])
    invalidate_feed_cache()
    return RedirectResponse(PREFIX + '/account?tab=profile&notice=' + quote('Profilbild wurde erfolgreich gespeichert.'), status_code=303)


@app.post('/account/avatar/remove')
def remove_account_avatar(request: Request):
    user = current(request)
    if not user:
        raise HTTPException(401)
    with database() as db:
        prof_ch = ensure_user_profile_channel(db, int(user['id']))
        if not prof_ch:
            raise HTTPException(404)
        if db.execute('SELECT 1 FROM music_artist_channels WHERE channel_id=?', (prof_ch['id'],)).fetchone():
            return RedirectResponse(
                PREFIX + '/account?tab=profile&error=' + quote('Das Profilbild dieses verknüpften Artist-Kanals wird in SAL Music verwaltet.'),
                status_code=303,
            )
        db.execute('UPDATE channels SET avatar="" WHERE id=? AND user_id=?', (prof_ch['id'], prof_ch['user_id']))
    if re.fullmatch(r'[a-f0-9]{32}\.(?:jpg|webp)', prof_ch['avatar'] or ''):
        (DATA / 'images' / prof_ch['avatar']).unlink(missing_ok=True)
    from modules.cache_layer import invalidate_media_meta, invalidate_feed_cache
    invalidate_media_meta(channel_id=prof_ch['id'])
    invalidate_feed_cache()
    return RedirectResponse(PREFIX + '/account?tab=profile&notice=' + quote('Profilbild wurde entfernt.'), status_code=303)


@app.post('/account/links')
def add_account_social_link(request: Request, title: str = Form(...), url: str = Form(...), show_title: bool = Form(False)):
    user = current(request)
    if not user:
        raise HTTPException(401)
    clean_title, clean_url = title.strip(), url.strip()
    try:
        parts = urlsplit(clean_url)
        if not 1 <= len(clean_title) <= 60 or len(clean_url) > 500 or parts.scheme not in {'http', 'https'} or not parts.hostname or parts.username or parts.password:
            raise ValueError()
    except ValueError:
        return RedirectResponse(PREFIX + '/account?tab=profile&error=' + quote('Bitte eine gültige Bezeichnung und Webadresse (https://...) eingeben.') + '#social-links', status_code=303)
    with database() as db:
        prof_ch = ensure_user_profile_channel(db, int(user['id']))
        if not prof_ch:
            raise HTTPException(404)
        db.execute('INSERT INTO channel_links(channel_id,title,url,show_title) VALUES (?,?,?,?)', (prof_ch['id'], clean_title, clean_url, int(show_title)))
    return RedirectResponse(PREFIX + '/account?tab=profile&notice=' + quote('Social-Media-Link wurde hinzugefügt.') + '#social-links', status_code=303)


@app.post('/account/links/{link_id}/delete')
def delete_account_social_link(link_id: int, request: Request):
    user = current(request)
    if not user:
        raise HTTPException(401)
    with database() as db:
        prof_ch = ensure_user_profile_channel(db, int(user['id']))
        if not prof_ch:
            raise HTTPException(404)
        db.execute('DELETE FROM channel_links WHERE id=? AND channel_id=?', (link_id, prof_ch['id']))
    return RedirectResponse(PREFIX + '/account?tab=profile&notice=' + quote('Social-Media-Link wurde entfernt.') + '#social-links', status_code=303)


@app.post('/account/profile')
def update_account_profile(
    request: Request,
    username: str = Form(...),
    channel_title: str = Form(''),
    channel_handle: str = Form(''),
    description: str = Form(''),
    linkstack_url: str = Form(''),
    paypal_donate_url: str = Form(''),
    paypal_donate_label: str = Form(''),
    channel_type: str = Form('auto'),
    display_badge: str = Form('auto'),
):
    user = current(request)
    if not user:
        raise HTTPException(401)
    new_username = username.strip()
    if not re.fullmatch(r'[A-Za-z0-9_-]{3,40}', new_username):
        return RedirectResponse(PREFIX + '/account?tab=profile&error=' + quote('Der Benutzername muss 3–40 Zeichen lang sein (Buchstaben, Zahlen, _ oder -).'), status_code=303)
    new_title = (channel_title or '').strip() or new_username
    if not 1 <= len(new_title) <= 100:
        return RedirectResponse(PREFIX + '/account?tab=profile&error=' + quote('Der Anzeigename muss zwischen 1 und 100 Zeichen lang sein.'), status_code=303)
    clean_handle = (channel_handle or '').strip().lstrip('@')
    if clean_handle and not re.fullmatch(r'[A-Za-z0-9_-]{3,40}', clean_handle):
        return RedirectResponse(PREFIX + '/account?tab=profile&error=' + quote('Die Kanal-Adresse (@Handle) muss 3–40 Zeichen lang sein (Buchstaben, Zahlen, _ oder -).'), status_code=303)
    clean_desc = (description or '').replace('\r\n', '\n').replace('\r', '\n')
    if len(clean_desc) > 4000:
        return RedirectResponse(PREFIX + '/account?tab=profile&error=' + quote('Der Kurztext darf höchstens 4000 Zeichen enthalten.'), status_code=303)
    clean_linkstack = (linkstack_url or '').strip()
    if clean_linkstack:
        parts = urlsplit(clean_linkstack)
        if parts.scheme not in {'http', 'https'} or not parts.netloc or len(clean_linkstack) > 500:
            return RedirectResponse(PREFIX + '/account?tab=profile&error=' + quote('Bitte eine gültige LinkStack-Adresse (https://...) eingeben.'), status_code=303)
    try:
        clean_paypal_donate = _sanitize_paypal_donate_url(paypal_donate_url)
    except ValueError as exc:
        return RedirectResponse(PREFIX + '/account?tab=profile&error=' + quote(str(exc)), status_code=303)
    clean_paypal_label = (paypal_donate_label or '').strip()[:40]
    from modules.account_security import ensure_account_security_tables, get_user_unlocked_badges, normalize_channel_type
    clean_type = normalize_channel_type(channel_type)
    badge_val = (display_badge or 'auto').strip()
    with database() as db:
        ensure_account_security_tables(db)
        prof_ch = ensure_user_profile_channel(db, int(user['id']))
        if db.execute('SELECT 1 FROM users WHERE LOWER(username)=LOWER(?) AND id<>?', (new_username, user['id'])).fetchone():
            return RedirectResponse(PREFIX + '/account?tab=profile&error=' + quote('Dieser Benutzername ist bereits vergeben.'), status_code=303)
        final_handle = clean_handle or (prof_ch['name'] if prof_ch else new_username)
        if prof_ch and db.execute('SELECT 1 FROM channels WHERE LOWER(name)=LOWER(?) AND id<>?', (final_handle, prof_ch['id'])).fetchone():
            return RedirectResponse(PREFIX + '/account?tab=profile&error=' + quote(f'Die Kanal-Adresse @{final_handle} ist bereits vergeben.'), status_code=303)
        if prof_ch:
            db.execute(
                'UPDATE channels SET name=?, title=?, description=?, linkstack_url=?, paypal_donate_url=?, paypal_donate_label=?, channel_type=?, display_badge=? WHERE id=? AND user_id=?',
                (final_handle, new_title, clean_desc, clean_linkstack, clean_paypal_donate, clean_paypal_label, clean_type, 'inherit', prof_ch['id'], prof_ch['user_id']),
            )
        unlocked_keys = {b['key'] for b in get_user_unlocked_badges(db, int(user['id']), channel_id=(int(prof_ch['id']) if prof_ch else None))}
        if badge_val not in {'auto', 'none'} and badge_val not in unlocked_keys:
            badge_val = 'auto'
        db.execute('UPDATE users SET username=?, display_badge=? WHERE id=?', (new_username, badge_val, user['id']))
    from modules.cache_layer import invalidate_feed_cache
    invalidate_feed_cache()
    return RedirectResponse(PREFIX + '/account?tab=profile&notice=' + quote('Profil, @Adresse, Profil-Typ, Kurztext und Button wurden gespeichert.'), status_code=303)


@app.post('/account/email')
def update_account_email(request: Request, email: str = Form(...)):
    user = current(request)
    if not user:
        raise HTTPException(401)
    new_email = (email or '').strip()
    if not re.fullmatch(r'[^@\s]+@[^@\s]+\.[^@\s]+', new_email) or len(new_email) > 200:
        return RedirectResponse(PREFIX + '/account?tab=settings&error=' + quote('Bitte eine gültige E-Mail-Adresse eingeben.'), status_code=303)
    with database() as db:
        if db.execute('SELECT 1 FROM users WHERE LOWER(email)=LOWER(?) AND email<>"" AND id<>?', (new_email, user['id'])).fetchone():
            return RedirectResponse(PREFIX + '/account?tab=settings&error=' + quote('Diese E-Mail-Adresse wird bereits von einem anderen Konto verwendet.'), status_code=303)
        db.execute('UPDATE users SET email=? WHERE id=?', (new_email, user['id']))
    return RedirectResponse(PREFIX + '/account?tab=settings&notice=' + quote('Deine E-Mail-Adresse wurde aktualisiert.'), status_code=303)


@app.post('/account/password')
def update_account_password(request: Request, current_password: str = Form(''), new_password: str = Form(...), confirm_password: str = Form(...)):
    user = current(request)
    if not user:
        raise HTTPException(401)
    if not 12 <= len(new_password) <= 200:
        return RedirectResponse(PREFIX + '/account?tab=settings&error=' + quote('Das neue Passwort muss zwischen 12 und 200 Zeichen lang sein.'), status_code=303)
    if new_password != confirm_password:
        return RedirectResponse(PREFIX + '/account?tab=settings&error=' + quote('Die neuen Passwörter stimmen nicht überein.'), status_code=303)
    if user['password_hash'] and not passwords.verify(current_password, user['password_hash']):
        return RedirectResponse(PREFIX + '/account?tab=settings&error=' + quote('Das aktuelle Passwort ist nicht korrekt.'), status_code=303)
    with database() as db:
        db.execute('UPDATE users SET password_hash=? WHERE id=?', (passwords.hash(new_password), user['id']))
    return RedirectResponse(PREFIX + '/account?tab=settings&notice=' + quote('Passwort wurde erfolgreich gespeichert.'), status_code=303)


@app.post('/account/2fa/totp/setup')
def account_2fa_totp_setup(request: Request):
    user = current(request)
    if not user:
        raise HTTPException(401)
    from modules.account_security import encrypt_2fa_secret, ensure_account_security_tables, generate_totp_secret
    secret_b32 = generate_totp_secret()
    with database() as db:
        ensure_account_security_tables(db)
        db.execute('UPDATE users SET twofa_pending_secret=? WHERE id=?', (encrypt_2fa_secret(secret_b32), user['id']))
    return RedirectResponse(PREFIX + '/account?tab=settings&notice=' + quote('Authenticator-Schlüssel erstellt. Bitte in deiner App eintragen und mit einem 6-stelligen Code bestätigen.') + '#twofa', status_code=303)


@app.post('/account/2fa/totp/confirm')
def account_2fa_totp_confirm(request: Request, code: str = Form(...)):
    user = current(request)
    if not user:
        raise HTTPException(401)
    from modules.account_security import decrypt_2fa_secret, ensure_account_security_tables, generate_backup_codes, verify_totp
    with database() as db:
        ensure_account_security_tables(db)
        row = db.execute('SELECT twofa_pending_secret FROM users WHERE id=?', (user['id'],)).fetchone()
        pending_enc = row['twofa_pending_secret'] if row else ''
        secret_b32 = decrypt_2fa_secret(pending_enc)
        if not secret_b32 or not verify_totp(secret_b32, code):
            return RedirectResponse(PREFIX + '/account?tab=settings&error=' + quote('Der 6-stellige Authenticator-Code war nicht korrekt. Bitte erneut versuchen.') + '#twofa', status_code=303)
        plain_codes, hashed_codes = generate_backup_codes(8)
        db.execute(
            'UPDATE users SET twofa_enabled=1, twofa_method="totp", twofa_secret=?, twofa_pending_secret="", twofa_backup_hashes=? WHERE id=?',
            (pending_enc, json.dumps(hashed_codes), user['id']),
        )
    request.session['new_backup_codes'] = plain_codes
    return RedirectResponse(PREFIX + '/account?tab=settings&notice=' + quote('2-Faktor-Authentifizierung (Authenticator-App) ist jetzt aktiv! Bitte sichere deine Backup-Codes.') + '#twofa', status_code=303)


@app.post('/account/2fa/email/enable')
def account_2fa_email_enable(request: Request):
    user = current(request)
    if not user:
        raise HTTPException(401)
    if not (user['email'] or '').strip():
        return RedirectResponse(PREFIX + '/account?tab=settings&error=' + quote('Bitte hinterlege zuerst eine E-Mail-Adresse, bevor du E-Mail-2FA aktivierst.') + '#twofa', status_code=303)
    from modules.account_security import ensure_account_security_tables, generate_backup_codes
    from modules.mail_service import get_mail_config, send_email
    with database() as db:
        ensure_account_security_tables(db)
        if not get_mail_config(db)['configured']:
            return RedirectResponse(PREFIX + '/account?tab=settings&error=' + quote('Der Mailserver wurde vom Administrator noch nicht eingerichtet. Bitte nutze die Authenticator-App oder richte zuerst den Mailserver ein.') + '#twofa', status_code=303)
        ok, msg = send_email(
            db,
            user['email'],
            'SAL Videos – E-Mail-2FA aktiviert',
            f'Hallo {user["username"]},\n\ndie 2-Faktor-Authentifizierung per E-Mail wurde für dein SAL-Videos-Konto aktiviert.\nBei jeder zukünftigen Anmeldung erhältst du einen 6-stelligen Einmal-Code an diese Adresse.',
        )
        if not ok:
            return RedirectResponse(PREFIX + '/account?tab=settings&error=' + quote('E-Mail-2FA konnte nicht aktiviert werden: ' + msg) + '#twofa', status_code=303)
        plain_codes, hashed_codes = generate_backup_codes(8)
        db.execute(
            'UPDATE users SET twofa_enabled=1, twofa_method="email", twofa_pending_secret="", twofa_backup_hashes=? WHERE id=?',
            (json.dumps(hashed_codes), user['id']),
        )
    request.session['new_backup_codes'] = plain_codes
    return RedirectResponse(PREFIX + '/account?tab=settings&notice=' + quote('2-Faktor-Authentifizierung per E-Mail ist jetzt aktiv! Bitte sichere deine Backup-Codes.') + '#twofa', status_code=303)


@app.post('/account/2fa/disable')
def account_2fa_disable(request: Request, password: str = Form('')):
    user = current(request)
    if not user:
        raise HTTPException(401)
    if user['password_hash'] and not passwords.verify(password, user['password_hash']):
        return RedirectResponse(PREFIX + '/account?tab=settings&error=' + quote('Bitte gib dein aktuelles Passwort ein, um 2FA zu deaktivieren.') + '#twofa', status_code=303)
    with database() as db:
        db.execute('UPDATE users SET twofa_enabled=0, twofa_method="", twofa_secret="", twofa_pending_secret="", twofa_backup_hashes="[]" WHERE id=?', (user['id'],))
        db.execute('DELETE FROM user_2fa_codes WHERE user_id=?', (user['id'],))
    return RedirectResponse(PREFIX + '/account?tab=settings&notice=' + quote('2-Faktor-Authentifizierung wurde deaktiviert.') + '#twofa', status_code=303)


@app.post('/account/mail-preferences')
def account_mail_preferences_save(
    request: Request,
    notify_uploads: str = Form(''),
    notify_live: str = Form(''),
    notify_comments: str = Form(''),
    notify_community: str = Form(''),
):
    user = current(request)
    if not user:
        raise HTTPException(401)
    from modules.mail_service import ensure_mail_tables
    u_flag = 1 if notify_uploads == '1' else 0
    l_flag = 1 if notify_live == '1' else 0
    c_flag = 1 if notify_comments == '1' else 0
    m_flag = 1 if notify_community == '1' else 0
    with database() as db:
        ensure_mail_tables(db)
        db.execute(
            '''INSERT INTO user_mail_preferences (user_id, notify_uploads, notify_live, notify_comments, notify_community)
               VALUES (?, ?, ?, ?, ?)
               ON CONFLICT(user_id) DO UPDATE SET
                   notify_uploads=excluded.notify_uploads,
                   notify_live=excluded.notify_live,
                   notify_comments=excluded.notify_comments,
                   notify_community=excluded.notify_community''',
            (int(user['id']), u_flag, l_flag, c_flag, m_flag),
        )
    return RedirectResponse(
        PREFIX + '/account?tab=settings&notice=' + quote('E-Mail-Benachrichtigungen wurden gespeichert.') + '#mail-prefs',
        status_code=303,
    )


@app.post('/account/connections/{provider}/disconnect')
def disconnect_account_sso(provider: str, request: Request):
    user = current(request)
    if not user:
        raise HTTPException(401)
    slug = (provider or '').strip().lower()
    from modules.social_login import SOCIAL_PROVIDERS, ensure_social_login_tables
    if slug != 'sal' and slug not in SOCIAL_PROVIDERS:
        raise HTTPException(404, 'Unbekannter Login-Dienst.')
    with database() as db:
        ensure_social_login_tables(db)
        has_pw = bool((user['password_hash'] or '').strip())
        has_sal = bool(db.execute('SELECT 1 FROM agency_accounts WHERE video_user_id=?', (user['id'],)).fetchone())
        social_rows = db.execute('SELECT provider FROM social_login_identities WHERE user_id=?', (user['id'],)).fetchall()
        linked_socials = {r['provider'] for r in social_rows}
        other_methods = (1 if has_pw else 0) + (1 if (has_sal and slug != 'sal') else 0) + len(linked_socials - {slug})
        if other_methods <= 0:
            return RedirectResponse(
                PREFIX + '/account?tab=connections&error=' + quote('Du kannst deine einzige aktive Anmeldemethode nicht trennen. Lege zuerst unter „Meine Einstellungen“ ein Passwort fest oder verbinde einen weiteren Dienst.'),
                status_code=303,
            )
        if slug == 'sal':
            db.execute('DELETE FROM agency_accounts WHERE video_user_id=?', (user['id'],))
            label = 'SAL Login (SSO)'
        else:
            db.execute('DELETE FROM social_login_identities WHERE user_id=? AND provider=?', (user['id'], slug))
            label = SOCIAL_PROVIDERS[slug]['name']
    return RedirectResponse(PREFIX + '/account?tab=connections&notice=' + quote(f'Verbindung zu {label} wurde getrennt.'), status_code=303)


@app.get('/account')
def account_settings(request: Request, tab: str = 'profile', notice: str = '', error: str = ''):
    user = current(request)
    if not user:
        return RedirectResponse(PREFIX + '/login', status_code=303)
    if tab == 'security':
        tab = 'settings'
    active_tab = tab if tab in {'profile', 'wallet', 'moderators', 'settings', 'connections', 'memberships', 'channels'} else 'profile'
    from modules.social_login import PROVIDER_ORDER, SOCIAL_PROVIDERS, ensure_social_login_tables, get_social_login_config
    from modules.account_security import (
        CHANNEL_TYPE_OPTIONS,
        build_otpauth_uri,
        decrypt_2fa_secret,
        ensure_account_security_tables,
        get_user_unlocked_badges,
        normalize_channel_type,
        render_badge_html,
        resolve_user_display_badge,
    )
    from modules.packages import compute_user_storage_and_video_usage, effective_user_entitlements, get_livestream_quota_status
    from modules.mail_service import get_mail_config, get_user_mail_preferences

    new_backup_codes = request.session.pop('new_backup_codes', None)
    with database() as db:
        ensure_social_login_tables(db)
        ensure_account_security_tables(db)
        prof_ch = ensure_user_profile_channel(db, int(user['id']))
        prof_cid = int(prof_ch['id']) if prof_ch else 0
        prof_links = db.execute('SELECT * FROM channel_links WHERE channel_id=? ORDER BY id', (prof_cid,)).fetchall() if prof_cid else []
        user_channels = db.execute('''SELECT c.* FROM channels c LEFT JOIN channel_members m ON m.channel_id=c.id AND m.user_id=?
                                      WHERE c.user_id=? OR m.user_id=?
                                      ORDER BY CASE WHEN c.id=? THEN 0 ELSE 1 END, c.id''', (user['id'], user['id'], user['id'], prof_cid)).fetchall()
        channel_count = db.execute('SELECT count(*) FROM channels WHERE user_id=?', (user['id'],)).fetchone()[0]
        video_count = db.execute('SELECT count(*) FROM videos WHERE channel_id IN (SELECT id FROM channels WHERE user_id=?)', (user['id'],)).fetchone()[0]
        sal_link = db.execute('SELECT agency_user_id FROM agency_accounts WHERE video_user_id=?', (user['id'],)).fetchone()
        social_links_rows = db.execute('SELECT provider, email, display_name, created_at FROM social_login_identities WHERE user_id=?', (user['id'],)).fetchall()
        social_cfg = get_social_login_config(db)
        unlocked_badges = get_user_unlocked_badges(db, int(user['id']), channel_id=(prof_cid or None))
        active_badge = resolve_user_display_badge(db, int(user['id']), author_channel_id=(prof_cid or None))
        ent = effective_user_entitlements(db, int(user['id']))
        used_bytes, _, _ = compute_user_storage_and_video_usage(db, int(user['id']), DATA)
        live_quota = get_livestream_quota_status(db, int(user['id']), force_admin=bool(user['is_admin']))
        ch_memberships = db.execute(
            '''SELECT m.id, m.status, m.created_at, c.id AS channel_id, c.name AS channel_name, c.title AS channel_title,
                      t.title AS tier_name, t.price_cents, t.badge_label
               FROM channel_memberships m
               JOIN channels c ON c.id=m.channel_id
               JOIN channel_membership_tiers t ON t.id=m.tier_id
               WHERE m.user_id=? ORDER BY CASE WHEN m.status='active' THEN 0 ELSE 1 END, m.id DESC''',
            (user['id'],),
        ).fetchall()
        live_team_rows = db.execute(
            '''SELECT g.channel_id, g.role, c.name AS channel_name, c.title AS channel_title, c.avatar,
                      c.user_id AS owner_id, u.username AS owner_username
               FROM channel_live_control g
               JOIN channels c ON c.id=g.channel_id
               JOIN users u ON u.id=c.user_id
               WHERE g.user_id=? ORDER BY c.title COLLATE NOCASE, g.role''',
            (user['id'],),
        ).fetchall()
        mail_configured = get_mail_config(db)['configured']
        mail_prefs = get_user_mail_preferences(db, int(user['id']))
        from modules.user_mail import get_user_mail_address
        my_user_mail = get_user_mail_address(db, int(user['id']))
        u_sec = db.execute('SELECT display_badge, twofa_enabled, twofa_method, twofa_pending_secret FROM users WHERE id=?', (user['id'],)).fetchone()

    linked_social_map = {r['provider']: dict(r) for r in social_links_rows}
    selected_ch = active_channel(request, user)
    connected_count = (1 if sal_link else 0) + len(linked_social_map)
    cur_badge_pref = (u_sec['display_badge'] if u_sec else 'auto') or 'auto'
    twofa_on = bool(u_sec and u_sec['twofa_enabled'])
    twofa_method = (u_sec['twofa_method'] if u_sec else '') or ''
    pending_totp = decrypt_2fa_secret(u_sec['twofa_pending_secret']) if (u_sec and u_sec['twofa_pending_secret']) else ''

    alert_html = ''
    if notice:
        alert_html = f'<div role="status" class="acc-alert is-ok">✅ {escape(notice)}</div>'
    elif error:
        alert_html = f'<div role="alert" class="acc-alert is-err">⚠️ {escape(error)}</div>'

    is_on_profile_ch = bool(selected_ch and prof_cid and int(selected_ch['id']) == prof_cid)
    switch_to_profile_btn = (
        f'<form method="post" action="{PREFIX}/account/select-profile" style="margin:0"><input type="hidden" name="next" value="{PREFIX}/account"><button type="submit" style="background:#be123c!important">👤 Als Profil (@{escape(prof_ch["name"])}) einloggen</button></form>'
        if (prof_ch and not is_on_profile_ch) else ''
    )
    switch_to_channel_btn = (
        f'{switch_to_profile_btn}<a class="button" href="{PREFIX}/@{quote(selected_ch["name"])}">📺 Aktiver Kanal: @{escape(selected_ch["name"])}</a>'
        if selected_ch else f'<a class="button" href="{PREFIX}/channels">＋ Kanal erstellen</a>'
    )

    from modules.live_gifts import user_wallet_balance_cents
    from modules.monetization import format_sal_coins
    with database() as db:
        acc_wallet_cents = user_wallet_balance_cents(db, int(user['id']))
    portal_nav = ''.join(
        f'<a href="{PREFIX}/account?tab={k}" class="portal-nav-item {"active" if active_tab == k else ""}">{lbl}</a>'
        for k, lbl in [
            ('profile', '👤 Profil bearbeiten'),
            ('wallet', f'🪙 Guthaben ({format_sal_coins(acc_wallet_cents).replace(" SAL Coins", "")} Coins)'),
            ('moderators', '🛡️ Moderatoren'),
            ('settings', f'⚙️ Meine Einstellungen{" · 🔐" if twofa_on else ""}'),
            ('connections', f'🔗 SSO &amp; Logins ({connected_count})'),
            ('memberships', f'⭐ Abos &amp; Mitgliedschaften'),
            ('channels', f'📺 Meine Kanäle ({len(user_channels)})'),
        ]
    )

    if active_tab == 'wallet':
        from modules.live_gifts import render_wallet_account_tab
        with database() as db:
            tab_html = render_wallet_account_tab(db, user, PREFIX)
    elif active_tab == 'moderators':
        if prof_ch:
            with database() as db:
                tab_html = _render_moderators_manager(
                    db,
                    prof_ch,
                    return_url=f'{PREFIX}/account?tab=moderators',
                    is_profile=True,
                )
        else:
            tab_html = '<section class="card"><p>Profil-Kanal konnte nicht geladen werden.</p></section>'
    elif active_tab == 'connections':
        conn_cards = []
        sal_status = '<span class="acc-pill is-on">✓ Verbunden</span>' if sal_link else '<span class="acc-pill">Nicht verbunden</span>'
        sal_action = (
            f'<form method="post" action="{PREFIX}/account/connections/sal/disconnect" onsubmit="return confirm(\'SAL Login (SSO) wirklich von diesem Konto trennen?\')" style="margin:0"><button type="submit" class="acc-btn-danger">✕ Trennen</button></form>'
            if sal_link else
            f'<a class="button" href="{PREFIX}/sso/start?link=1">🔗 Mit SAL Login verbinden</a>'
        )
        conn_cards.append(
            f'<div class="acc-conn-row"><div class="acc-conn-info"><span class="acc-conn-ico" style="background:#be123c;color:#fff">S</span>'
            f'<div><strong>SAL Login (Single Sign-On)</strong><small>Verbindet dein SAL-Videos-Konto mit der SAL Suite &amp; SAL Music{f" · Konto #{sal_link[0]}" if sal_link else ""}</small></div></div>'
            f'<div class="acc-conn-actions">{sal_status}{sal_action}</div></div>'
        )
        for slug in PROVIDER_ORDER:
            meta = SOCIAL_PROVIDERS[slug]
            p_cfg = social_cfg['providers'].get(slug, {})
            linked_info = linked_social_map.get(slug)
            if linked_info:
                sub_parts = [x for x in (linked_info.get('display_name'), linked_info.get('email')) if x]
                sub_txt = ' · '.join(sub_parts) or 'Verknüpftes Konto'
                st_badge = '<span class="acc-pill is-on">✓ Verbunden</span>'
                act_html = f'<form method="post" action="{PREFIX}/account/connections/{slug}/disconnect" onsubmit="return confirm(\'{escape(meta["name"])} wirklich trennen?\')" style="margin:0"><button type="submit" class="acc-btn-danger">✕ Trennen</button></form>'
            elif p_cfg.get('ready'):
                sub_txt = f'Mit deinem {meta["name"]}-Konto anmelden'
                st_badge = '<span class="acc-pill">Nicht verbunden</span>'
                act_html = f'<a class="button" href="{PREFIX}/auth/social/{slug}/start?next=/account?tab=connections">🔗 Verbinden</a>'
            else:
                sub_txt = f'{meta["name"]} Login ist im Admin CP aktuell nicht aktiviert.'
                st_badge = '<span class="acc-pill">Deaktiviert</span>'
                act_html = ''
            conn_cards.append(
                f'<div class="acc-conn-row"><div class="acc-conn-info">'
                f'<span class="acc-conn-ico" style="background:{meta["bg"]};color:{meta["fg"]};border:1px solid {meta["border"]}">{escape(meta["icon"])}</span>'
                f'<div><strong>{escape(meta["name"])}</strong><small>{escape(sub_txt)}</small></div></div>'
                f'<div class="acc-conn-actions">{st_badge}{act_html}</div></div>'
            )
        tab_html = (
            '<section class="card"><h2 style="margin-top:0">🔗 SSO &amp; Verknüpfte Logins</h2>'
            '<p style="color:#64748b;margin-top:0">Verwalte deine Anmeldedienste: verbinde zusätzliche Anbieter oder trenne bestehende Verknüpfungen.</p>'
            '<div class="acc-conn-list">' + ''.join(conn_cards) + '</div></section>'
        )
    elif active_tab == 'memberships':
        used_gb = round(used_bytes / (1024 ** 3), 2)
        plan_name = ent.get('membership_name') or 'Kostenlos'
        addon_name = ent.get('creator_addon_name') or 'Kein Creator-Zusatzpaket'
        ch_mem_rows = []
        for cm in ch_memberships:
            st_cls = 'is-on' if cm['status'] == 'active' else ''
            st_lbl = '✓ Aktiv' if cm['status'] == 'active' else escape(cm['status'])
            price_txt = f"{int(cm['price_cents'] or 0) // 100},{int(cm['price_cents'] or 0) % 100:02d} €/Monat"
            ch_mem_rows.append(
                f'<div class="acc-conn-row"><div class="acc-conn-info"><span class="acc-conn-ico" style="background:#fef3c7;color:#92400e">★</span>'
                f'<div><strong>{escape(cm["channel_title"])} · {escape(cm["tier_name"])}</strong>'
                f'<small>{price_txt} · Label: {escape(cm["badge_label"] or cm["tier_name"])}</small></div></div>'
                f'<div class="acc-conn-actions"><span class="acc-pill {st_cls}">{st_lbl}</span>'
                f'<a class="button" href="{PREFIX}/@{quote(cm["channel_name"])}">Zum Kanal</a>'
                f'<a class="button" href="{PREFIX}/@{quote(cm["channel_name"])}/membership" style="background:#334155!important">Verwalten</a></div></div>'
            )
        live_summary = (
            '✓ Aktiv (Unbegrenzt)'
            if ent.get('livestream_enabled') and live_quota['unlimited']
            else (f'✓ Aktiv ({live_quota["limit_seconds"] // 60} Min./Woche)' if ent.get('livestream_enabled') else 'Über Creator-Zusatzpaket')
        )
        tab_html = (
            '<div style="display:grid;gap:16px">'
            '<section class="card"><div style="display:flex;justify-content:space-between;align-items:center;gap:12px;flex-wrap:wrap">'
            '<div><h2 style="margin:0">⭐ Mein Plattform-Abo &amp; Upgrade</h2><p style="margin:4px 0 0;color:#64748b">Gilt plattformübergreifend für SAL Videos &amp; SAL Music.</p></div>'
            f'<a class="button" href="{PREFIX}/memberships" style="background:#be123c!important">⬆️ Upgrade / Pakete ansehen</a></div>'
            '<div class="account-stats">'
            f'<div><strong>{escape(plan_name)}</strong><span>Aktive Mitgliedschaft</span></div>'
            f'<div><strong>{escape(addon_name)}</strong><span>Creator-Zusatzpaket</span></div>'
            f'<div><strong>{used_gb} / {ent["storage_gb"]} GB</strong><span>Speicher · max. {ent["video_limit"]} Videos</span></div>'
            '</div>'
            f'<p style="margin:14px 0 0;font-size:13.5px;color:#475569">Offline-Downloads: <strong>{"✓ Freigeschaltet" if ent.get("offline_downloads") else "Ab Premium"}</strong> · '
            f'Livestream: <strong>{escape(live_summary)}</strong> · '
            f'Max. Qualität: <strong>{escape(str(ent.get("max_quality", "1080p")))}</strong></p></section>'
            '<section class="card"><h2 style="margin-top:0">🌟 Meine Kanal-Mitgliedschaften</h2>'
            '<p style="color:#64748b;margin-top:0">Alle Kanäle, die du aktuell als Mitglied unterstützt (inkl. Exklusiv-Label &amp; Kanal-Vorteilen).</p>'
            '<div class="acc-conn-list">' + (''.join(ch_mem_rows) or '<p style="color:#64748b">Du hast noch keine Kanal-Mitgliedschaft abgeschlossen.</p>') + '</div></section></div>'
        )
    elif active_tab == 'channels':
        ch_cards = []
        for ch in user_channels:
            is_cur = bool(selected_ch and int(selected_ch['id']) == int(ch['id']))
            is_prof = bool(prof_cid and int(ch['id']) == prof_cid)
            av = f'<img src="{PREFIX}/channels/{ch["id"]}/avatar" alt="" style="width:48px;height:48px;border-radius:50%;object-fit:cover">' if ch['avatar'] else f'<span class="acc-conn-ico" style="background:#6850a6;color:#fff">{escape(ch["title"][:1].upper())}</span>'
            prof_tag = ' <span class="acc-pill is-on">👤 Profil-Kanal</span>' if is_prof else ''
            cur_tag = ' <span class="acc-pill">✓ Eingeloggt</span>' if is_cur else ''
            btn_lbl = 'Als Profil einloggen' if is_prof else 'Auswählen'
            ch_cards.append(
                f'<div class="acc-conn-row"><div class="acc-conn-info">{av}'
                f'<div><strong>{escape(ch["title"])}{prof_tag}{cur_tag}</strong><small>@{escape(ch["name"])}</small></div></div>'
                f'<div class="acc-conn-actions"><a class="button" href="{PREFIX}/@{quote(ch["name"])}">📺 Kanal öffnen</a>'
                f'<form method="post" action="{PREFIX}/channels/{ch["id"]}/select" style="margin:0"><button type="submit">{btn_lbl}</button></form></div></div>'
            )
        tab_html = (
            '<section class="card"><h2 style="margin-top:0">📺 Meine Kanäle &amp; Profil-Wechsel</h2>'
            '<p style="color:#64748b;margin-top:0">Wechsle jederzeit zwischen deinem persönlichen Profil-Kanal und deinen weiteren Kanälen.</p>'
            '<div class="acc-conn-list">' + (''.join(ch_cards) or '<p>Du hast noch keinen Kanal angelegt.</p>') + '</div>'
            f'<div style="margin-top:16px;display:flex;gap:8px;flex-wrap:wrap"><a class="button" href="{PREFIX}/channels">＋ Neuen Kanal erstellen</a> <a class="button" href="{PREFIX}/channels/manage" style="background:#334155!important">Kanäle verwalten</a></div></section>'
        )
    elif active_tab == 'settings':
        has_pw = bool((user['password_hash'] or '').strip())
        cur_pw_field = '<label>Aktuelles Passwort<input name="current_password" type="password" required autocomplete="current-password"></label>' if has_pw else '<p style="color:#475569;font-size:13.5px;margin:0">Du hast noch kein lokales Passwort gesetzt. Lege hier ein Passwort fest, um dich auch direkt mit E-Mail/Benutzername anzumelden.</p>'
        backup_box = ''
        if new_backup_codes:
            codes_html = ''.join(f'<code style="padding:5px 9px;background:#fff;border:1px solid #cbd5e1;border-radius:7px;font-weight:700">{escape(c)}</code>' for c in new_backup_codes)
            backup_box = (
                '<div style="margin:12px 0;padding:14px;background:#fffbeb;border:1px solid #fcd34d;border-radius:12px">'
                '<strong>🔑 Deine einmaligen Backup-Codes (bitte sicher speichern!):</strong>'
                '<div style="display:flex;gap:8px;flex-wrap:wrap;margin-top:8px">' + codes_html + '</div></div>'
            )
        if twofa_on:
            twofa_label = 'Authenticator-App (TOTP)' if twofa_method == 'totp' else f'E-Mail-Code ({user["email"] or ""})'
            disable_pw = '<label>Passwort zur Bestätigung<input name="password" type="password" required autocomplete="current-password"></label>' if has_pw else ''
            twofa_body = (
                f'<p><span class="acc-pill is-on">✓ Aktiv: {escape(twofa_label)}</span></p>'
                f'{backup_box}'
                f'<form method="post" action="{PREFIX}/account/2fa/disable" onsubmit="return confirm(\'2-Faktor-Authentifizierung wirklich deaktivieren?\')" style="display:grid;gap:10px;max-width:420px">'
                f'{disable_pw}<button type="submit" class="acc-btn-danger" style="width:fit-content">2FA deaktivieren</button></form>'
            )
        else:
            pending_box = ''
            if pending_totp:
                otp_uri = build_otpauth_uri(user['username'], pending_totp)
                pending_box = (
                    '<div style="margin:12px 0;padding:14px;background:#f8fafc;border:1px solid #cbd5e1;border-radius:12px;display:grid;gap:10px">'
                    '<strong>Schritt 1: In deiner Authenticator-App (Google Authenticator, Authy, 1Password …) hinzufügen:</strong>'
                    f'<div>Manueller Schlüssel: <code style="padding:4px 8px;background:#e2e8f0;border-radius:6px;user-select:all;font-weight:700">{escape(pending_totp)}</code></div>'
                    f'<div style="font-size:12px;color:#475569;word-break:break-all">OTP-URI: <code style="user-select:all">{escape(otp_uri)}</code></div>'
                    f'<form method="post" action="{PREFIX}/account/2fa/totp/confirm" style="display:flex;gap:8px;flex-wrap:wrap;align-items:end">'
                    '<label style="margin:0">Schritt 2: 6-stelligen Code aus der App eingeben<input name="code" required pattern="[0-9]{6}" maxlength="6" placeholder="123456" autocomplete="one-time-code"></label>'
                    '<button type="submit">✓ 2FA aktivieren</button></form></div>'
                )
            email_2fa_btn = (
                f'<form method="post" action="{PREFIX}/account/2fa/email/enable" style="margin:0"><button type="submit" style="background:#334155!important">📧 E-Mail-2FA aktivieren</button></form>'
                if (mail_configured and (user['email'] or '').strip())
                else '<small style="color:#64748b">E-Mail-2FA verfügbar, sobald eine E-Mail-Adresse hinterlegt und der Mailserver eingerichtet ist.</small>'
            )
            twofa_body = (
                '<p><span class="acc-pill">Nicht aktiviert</span> · Schütze dein Konto zusätzlich mit einem 6-stelligen Einmal-Code bei jeder Anmeldung.</p>'
                f'<div style="display:flex;gap:10px;flex-wrap:wrap;align-items:center">'
                f'<form method="post" action="{PREFIX}/account/2fa/totp/setup" style="margin:0"><button type="submit">📱 Authenticator-App einrichten</button></form>'
                f'{email_2fa_btn}</div>{pending_box}'
            )
        tab_html = (
            '<div style="display:grid;gap:16px">'
            '<section class="card"><h2 style="margin-top:0">📧 E-Mail-Adresse ändern</h2>'
            f'<form method="post" action="{PREFIX}/account/email" style="display:grid;gap:10px;max-width:480px">'
            f'<label>E-Mail-Adresse<input name="email" type="email" required maxlength="200" value="{escape(user["email"] or "", quote=True)}" placeholder="name@beispiel.de"></label>'
            '<button type="submit" style="width:fit-content">E-Mail speichern</button></form></section>'
            f'<section class="card"><h2 style="margin-top:0">🔑 Passwort {"ändern" if has_pw else "festlegen"}</h2>'
            f'<form method="post" action="{PREFIX}/account/password" style="display:grid;gap:10px;max-width:480px">'
            f'{cur_pw_field}'
            '<label>Neues Passwort (mind. 12 Zeichen)<input name="new_password" type="password" required minlength="12" maxlength="200" autocomplete="new-password"></label>'
            '<label>Neues Passwort bestätigen<input name="confirm_password" type="password" required minlength="12" maxlength="200" autocomplete="new-password"></label>'
            '<button type="submit" style="width:fit-content">Passwort speichern</button></form></section>'
            f'<section class="card" id="twofa"><h2 style="margin-top:0">🔐 Zwei-Faktor-Authentifizierung (2FA)</h2>{twofa_body}</section>'
            '<section class="card" id="mail-prefs"><h2 style="margin-top:0">🔔 E-Mail-Benachrichtigungen</h2>'
            '<p style="color:#64748b;margin-top:0">Wähle aus, bei welchen Ereignissen du per E-Mail informiert werden möchtest.</p>'
            f'<form method="post" action="{PREFIX}/account/mail-preferences" style="display:grid;gap:10px;max-width:560px">'
            f'<label style="display:flex;align-items:center;gap:10px;margin:0"><input type="checkbox" name="notify_uploads" value="1" {"checked" if mail_prefs["notify_uploads"] else ""} style="width:auto"><span>🎬 Neue Videos &amp; Shorts von abonnierten oder gefolgten Kanälen</span></label>'
            f'<label style="display:flex;align-items:center;gap:10px;margin:0"><input type="checkbox" name="notify_live" value="1" {"checked" if mail_prefs["notify_live"] else ""} style="width:auto"><span>🔴 Wenn ein abonnierter oder gefolgter Kanal live geht</span></label>'
            f'<label style="display:flex;align-items:center;gap:10px;margin:0"><input type="checkbox" name="notify_comments" value="1" {"checked" if mail_prefs["notify_comments"] else ""} style="width:auto"><span>💬 Neue Kommentare unter meinen Videos</span></label>'
            f'<label style="display:flex;align-items:center;gap:10px;margin:0"><input type="checkbox" name="notify_community" value="1" {"checked" if mail_prefs["notify_community"] else ""} style="width:auto"><span>⭐ Neue Abonnenten, Follower &amp; Kanal-Mitgliedschaften</span></label>'
            '<button type="submit" style="width:fit-content;margin-top:4px">Benachrichtigungen speichern</button></form></section>'
            '<section class="card"><h2 style="margin-top:0">🛡️ Datenschutz &amp; Konto löschen</h2>'
            '<p style="color:#64748b">Das Löschen entfernt ausschließlich dein SAL-Videos-Konto samt Kanälen und lokalen Videodaten. Ein verknüpftes SAL-Suite-Konto bleibt bestehen.</p>'
            f'<details class="danger-zone"><summary>Konto aus SAL Videos löschen</summary><form method="post" action="{PREFIX}/account/delete" onsubmit="return confirm(\'Das SAL-Videos-Konto und alle Kanäle wirklich endgültig löschen?\')"><label>Zur Bestätigung Benutzername eingeben<input name="confirmation" required autocomplete="off" placeholder="{escape(user["username"], quote=True)}"></label><button type="submit">Konto endgültig löschen</button></form></details></section>'
            '</div>'
        )
    else:
        badge_options = [
            ('auto', 'Automatisch (höchstes freigeschaltetes Label)'),
            ('none', 'Kein Label neben dem Namen anzeigen'),
        ]
        for b in unlocked_badges:
            extra = f' ({b["channel_title"]})' if b.get('channel_title') else ''
            badge_options.append((b['key'], f'{b["label"]}{extra}'))
        badge_select_html = ''.join(
            f'<option value="{escape(k, quote=True)}" {"selected" if cur_badge_pref == k else ""}>{escape(lbl)}</option>'
            for k, lbl in badge_options
        )
        unlocked_preview = ' '.join(render_badge_html(b, compact=True) for b in unlocked_badges) or '<span style="color:#64748b;font-size:13px">Noch keine speziellen Labels freigeschaltet.</span>'
        active_preview = render_badge_html(active_badge) if active_badge else '<span style="color:#64748b;font-size:13px">Kein Label</span>'
        prof_avatar_preview = (
            f'<img src="{PREFIX}/channels/{prof_cid}/avatar" alt="Profilbild" style="width:88px;height:88px;border-radius:50%;object-fit:cover;border:3px solid #e2e8f0;flex:none">'
            if (prof_ch and prof_ch['avatar']) else
            f'<span style="width:88px;height:88px;border-radius:50%;display:grid;place-items:center;background:#be123c;color:#fff;font-size:34px;font-weight:800;flex:none">{escape(user["username"][:1].upper())}</span>'
        )
        prof_avatar_remove = (
            f'<form method="post" action="{PREFIX}/account/avatar/remove" onsubmit="return confirm(\'Profilbild wirklich entfernen?\')" style="margin:0"><button type="submit" class="acc-btn-danger">Bild entfernen</button></form>'
            if (prof_ch and prof_ch['avatar']) else ''
        )
        prof_handle_val = prof_ch['name'] if prof_ch else user['username']
        prof_title_val = prof_ch['title'] if prof_ch else user['username']
        prof_desc_val = (prof_ch['description'] if prof_ch else '') or ''
        prof_linkstack_val = (prof_ch['linkstack_url'] if prof_ch and 'linkstack_url' in prof_ch.keys() else '') or ''
        prof_paypal_donate_val = (prof_ch['paypal_donate_url'] if prof_ch and 'paypal_donate_url' in prof_ch.keys() else '') or ''
        prof_paypal_label_val = (prof_ch['paypal_donate_label'] if prof_ch and 'paypal_donate_label' in prof_ch.keys() else '') or ''
        prof_type_val = normalize_channel_type(prof_ch['channel_type'] if prof_ch and 'channel_type' in prof_ch.keys() else 'auto')
        prof_type_select_html = ''.join(
            f'<option value="{escape(opt["key"], quote=True)}" {"selected" if prof_type_val == opt["key"] else ""}>{escape(opt["label"])}</option>'
            for opt in CHANNEL_TYPE_OPTIONS
        )
        prof_social_rows = ''.join(
            f'<div class="acc-conn-row"><div class="acc-conn-info">{channel_link_icon(lk["title"], lk["url"])}'
            f'<div><strong>{escape(lk["title"])}</strong><small>{escape(lk["url"])}</small></div></div>'
            f'<div class="acc-conn-actions"><a class="button" href="{escape(lk["url"], quote=True)}" target="_blank" rel="noopener">Öffnen ↗</a>'
            f'<form method="post" action="{PREFIX}/account/links/{lk["id"]}/delete" onsubmit="return confirm(\'Diesen Social-Media-Link löschen?\')" style="margin:0"><button type="submit" class="acc-btn-danger">Löschen</button></form></div></div>'
            for lk in prof_links
        )
        live_team_cards = []
        for team in live_team_rows:
            team_avatar = (f'<img src="{PREFIX}/channels/{team["channel_id"]}/avatar" alt="" class="acc-team-avatar">'
                           if team['avatar'] else f'<span class="acc-team-avatar acc-team-placeholder">{escape(team["channel_title"][:1].upper())}</span>')
            role_label = 'Regie' if team['role'] == 'director' else 'Telefonzentrale'
            role_icon = '🎬' if team['role'] == 'director' else '☎'
            team_link = f'{PREFIX}/studio/live/crew/{team["channel_id"]}/{team["role"]}'
            live_team_cards.append(
                f'<article class="acc-team-card">{team_avatar}<div class="acc-team-info"><span class="acc-team-kicker">LIVE-TEAM</span>'
                f'<strong>{escape(team["channel_title"])}</strong><small>@{escape(team["channel_name"])} · Betreiber: @{escape(team["owner_username"])}</small></div>'
                f'<span class="acc-team-role">{role_icon} {role_label}</span><a class="button acc-team-open" href="{team_link}">Öffnen&nbsp;↗</a></article>'
            )
        live_team_section = (
            '<section class="card acc-live-team-section"><div class="acc-section-title"><div><span class="acc-section-kicker">ZUSAMMENARBEIT</span><h2>🎬 Meine Live-Teams</h2></div><span class="acc-team-count">'
            + str(len(live_team_cards)) + ' Zugriffe</span></div><p class="acc-muted">Kanäle, deren Regie oder Telefonzentrale für dich freigegeben wurde.</p>'
            + '<div class="acc-team-grid">' + (''.join(live_team_cards) or '<div class="acc-team-empty">Noch keinem Live-Team zugewiesen. Sobald ein Kanal dich freigibt, erscheint er hier.</div>') + '</div></section>'
        )
        user_mail_card = (
            '<section class="card" style="background:linear-gradient(135deg,#f8fbff,#eef6ff);border:1px solid #dbeafe">'
            '<div style="display:flex;justify-content:space-between;align-items:center;gap:12px;flex-wrap:wrap">'
            '<div><h2 style="margin:0 0 4px">📬 Deine SAL-Videos-E-Mail-Adresse</h2>'
            f'<p style="margin:0 0 6px"><code style="font-size:15px;font-weight:800;background:#fff;padding:4px 10px;border-radius:8px;border:1px solid #cbd5e1">{escape(my_user_mail["address"])}</code> '
            f'<span class="acc-pill {"is-on" if my_user_mail.get("status") == "active" else ""}">{"✓ Aktiv" if my_user_mail.get("status") == "active" else "🔒 Gesperrt"}</span></p>'
            '<small style="color:#475569">Eingehende Antworten an diese Adresse landen direkt in deinem SAL-Videos-Postfach.</small></div>'
            '<div style="display:flex;gap:8px;flex-wrap:wrap">'
            f'<button type="button" data-copy-mail="{escape(my_user_mail["address"], quote=True)}">📋 Adresse kopieren</button>'
            f'<a class="button" href="{PREFIX}/messages">✉ Zum Postfach</a>'
            '</div></div></section>'
        )
        tab_html = (
            '<div style="display:grid;gap:16px">' + user_mail_card + live_team_section +
            '<section class="card"><h2 style="margin-top:0">🖼️ Profilbild</h2>'
            '<div style="display:flex;align-items:center;gap:18px;flex-wrap:wrap">'
            f'{prof_avatar_preview}'
            '<div style="display:grid;gap:10px;flex:1;min-width:220px">'
            '<p style="margin:0;color:#64748b;font-size:13.5px">Dein Profilbild erscheint in deinem Profil-Kanal, im Menü oben rechts und bei deinen Kommentaren (JPG, PNG oder WebP).</p>'
            f'<div style="display:flex;gap:10px;flex-wrap:wrap;align-items:center"><form method="post" enctype="multipart/form-data" action="{PREFIX}/account/avatar" style="display:flex;gap:10px;flex-wrap:wrap;align-items:center;margin:0">'
            '<input type="file" name="image" accept="image/jpeg,image/png,image/webp" required style="width:auto;max-width:260px">'
            '<button type="submit">📤 Profilbild hochladen</button></form>'
            f'{prof_avatar_remove}</div></div></div></section>'
            '<section class="card"><div style="display:flex;justify-content:space-between;align-items:center;gap:10px;flex-wrap:wrap">'
            '<h2 style="margin:0">👤 Profil &amp; Kanal-Adresse bearbeiten</h2>'
            f'<a class="button" href="{PREFIX}/@{quote(prof_handle_val)}" style="background:#334155!important">👁 Profil-Kanal /@{escape(prof_handle_val)} ansehen</a></div>'
            f'<form method="post" action="{PREFIX}/account/profile" style="display:grid;gap:14px;max-width:620px;margin-top:14px">'
            f'<label style="margin:0">Benutzername (Account-Login, 3–40 Zeichen)<input name="username" required minlength="3" maxlength="40" pattern="[A-Za-z0-9_-]+" value="{escape(user["username"], quote=True)}"></label>'
            f'<label style="margin:0">Anzeigename des Profil-Kanals<input name="channel_title" required maxlength="100" value="{escape(prof_title_val, quote=True)}"></label>'
            f'<label style="margin:0">Kanal-Adresse (was hinter dem @ steht)<div style="display:flex;align-items:center;gap:6px"><span style="padding:11px 12px;border-radius:8px;background:#e2e8f0;color:#0f172a;font-weight:800">@</span><input name="channel_handle" required minlength="3" maxlength="40" pattern="[A-Za-z0-9_-]+" value="{escape(prof_handle_val, quote=True)}" style="flex:1"></div><small style="color:#64748b">Öffentliche Adresse: /@{escape(prof_handle_val)}</small></label>'
            f'<label style="margin:0">Kurztext / Kanal-Beschreibung<textarea name="description" maxlength="4000" rows="4" placeholder="Erzähle kurz etwas über dich …">{escape(prof_desc_val)}</textarea></label>'
            f'<label style="margin:0">🔗 LinkStack-Seite (optional – erscheint unter deinem Kurztext)<input name="linkstack_url" type="url" maxlength="500" value="{escape(prof_linkstack_val, quote=True)}" placeholder="https://..."></label>'
            '<div style="padding:14px;background:#eff6ff;border:1px solid #bfdbfe;border-radius:12px;display:grid;gap:10px">'
            f'<label style="margin:0">💙 PayPal Spenden-Link (optional – erscheint auf deinem Profil, unter deinen Videos &amp; im Livestream)<input name="paypal_donate_url" type="text" maxlength="500" value="{escape(prof_paypal_donate_val, quote=True)}" placeholder="https://paypal.me/DeinName oder https://www.paypal.com/donate/..."></label>'
            f'<label style="margin:0">Button-Text (optional, Standard: „PayPal Spenden“)<input name="paypal_donate_label" type="text" maxlength="40" value="{escape(prof_paypal_label_val, quote=True)}" placeholder="PayPal Spenden"></label>'
            '</div>'
            '<div style="padding:14px;background:#f8fafc;border:1px solid #e2e8f0;border-radius:12px;display:grid;gap:10px">'
            f'<label style="margin:0">🎭 Profil-Typ (Was möchtest du auf deinem Profil-Kanal sein? z. B. Artist, Creator, Profil)<select name="channel_type">{prof_type_select_html}</select></label>'
            f'<label style="margin:0">🏷️ Dein Button / Label neben dem Namen (Account-Standard – jeder weitere Kanal kann im Kanal-Studio seinen eigenen wählen)<select name="display_badge">{badge_select_html}</select></label>'
            f'<div style="font-size:13px;color:#475569">Aktuelle Vorschau: <strong>{escape(prof_title_val)}</strong> {active_preview}</div>'
            f'<div style="font-size:12.5px;color:#64748b">Für dich freigeschaltet: {unlocked_preview}</div>'
            '</div>'
            '<button type="submit" style="width:fit-content">💾 Profil speichern</button></form>'
            '<div class="account-stats">'
            f'<div><strong>{channel_count}</strong><span>Eigene Kanäle</span></div>'
            f'<div><strong>{video_count}</strong><span>Videos</span></div>'
            f'<div><strong>{connected_count}</strong><span>Verknüpfte Logins/SSO</span></div>'
            '</div></section>'
            '<section class="card" id="social-links"><h2 style="margin-top:0">🌐 Social-Media-Links &amp; Webseiten</h2>'
            '<p style="color:#64748b;margin-top:0">Deine Social-Media-Links werden mit passendem Plattform-Symbol direkt unter deinem Kurztext auf deinem Profil-Kanal angezeigt.</p>'
            f'<form method="post" action="{PREFIX}/account/links" style="display:grid;grid-template-columns:repeat(auto-fit,minmax(200px,1fr));gap:10px;align-items:end">'
            '<label style="margin:0">Plattform / Bezeichnung<input name="title" maxlength="60" required placeholder="z. B. Instagram, TikTok, YouTube"></label>'
            '<label style="margin:0">Webadresse (URL)<input name="url" type="url" maxlength="500" required placeholder="https://..."></label>'
            '<label style="display:flex;align-items:center;gap:8px;margin:0"><input type="checkbox" name="show_title" value="1" style="width:auto"><span>Text anzeigen</span></label>'
            '<button type="submit" style="width:fit-content">＋ Link hinzufügen</button></form>'
            '<div class="acc-conn-list">' + (prof_social_rows or '<p style="color:#64748b;margin:0">Noch keine Social-Media-Links hinterlegt.</p>') + '</div></section>'
            '</div>'
        )

    hero_badge = (' ' + render_badge_html(active_badge)) if active_badge else ''
    hero_avatar = (
        f'<img class="acc-avatar" src="{PREFIX}/channels/{prof_cid}/avatar" alt="" style="object-fit:cover;padding:0">'
        if (prof_ch and prof_ch['avatar']) else
        f'<span class="acc-avatar">{escape(user["username"][:1].upper())}</span>'
    )
    body = f'''<style>
      .portal-wrap{{max-width:1100px;margin:0 auto;display:grid;gap:16px}}
      .acc-alert{{padding:12px 15px;border-radius:12px;font-weight:600}}
      .acc-alert.is-ok{{background:#ecfdf5;border:1px solid #86efac;color:#166534}}
      .acc-alert.is-err{{background:#fef2f2;border:1px solid #fecaca;color:#991b1b}}
      .acc-hero{{display:flex;align-items:center;justify-content:space-between;gap:16px;flex-wrap:wrap;padding:22px 24px;border-radius:18px;background:linear-gradient(135deg,#111827,#1e293b);color:#fff}}
      .acc-hero-id{{display:flex;align-items:center;gap:14px}}
      .acc-avatar{{width:56px;height:56px;border-radius:50%;display:grid;place-items:center;background:#be123c;color:#fff;font-size:24px;font-weight:800;flex:none}}
      .acc-hero h1{{margin:0;font-size:22px;color:#fff;display:flex;align-items:center;gap:8px;flex-wrap:wrap}}
      .acc-hero p{{margin:2px 0 0;color:#cbd5e1;font-size:13.5px}}
      .acc-hero-actions{{display:flex;gap:8px;flex-wrap:wrap}}
      .portal-grid{{display:grid;grid-template-columns:240px minmax(0,1fr);gap:18px;align-items:start}}
      .portal-nav{{display:grid;gap:6px;background:#fff;border:1px solid #e2e8f0;border-radius:16px;padding:10px;position:sticky;top:86px}}
      .portal-nav-item{{display:block;padding:11px 13px;border-radius:10px;color:#334155;font-weight:700;font-size:13.5px;text-decoration:none}}
      .portal-nav-item:hover{{background:#f1f5f9;color:#0f172a}}
      .portal-nav-item.active{{background:#ffe8ee;color:#be123c}}
      .portal-main{{min-width:0}}
      .account-stats{{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:14px;margin:20px 0 0}}
      .account-stats div{{padding:16px;border:1px solid #e5e7eb;border-radius:14px;background:#f8fafc}}
      .account-stats strong,.account-stats span{{display:block}}
      .account-stats strong{{font-size:20px}}
      .account-stats span{{color:#64748b;font-size:13px}}
      .acc-conn-list{{display:grid;gap:10px;margin-top:14px}}
      .acc-conn-row{{display:flex;align-items:center;justify-content:space-between;gap:12px;flex-wrap:wrap;padding:14px;border:1px solid #e2e8f0;border-radius:14px;background:#f8fafc}}
      .acc-conn-info{{display:flex;align-items:center;gap:12px;min-width:0}}
      .acc-conn-info strong{{display:block;font-size:15px}}
      .acc-conn-info small{{display:block;color:#64748b;font-size:12.5px}}
      .acc-conn-ico{{width:40px;height:40px;border-radius:12px;display:inline-grid;place-items:center;font-weight:900;font-size:18px;flex:none}}
      .acc-conn-actions{{display:flex;align-items:center;gap:8px;flex-wrap:wrap}}
      .acc-pill{{display:inline-block;padding:4px 10px;border-radius:999px;background:#e2e8f0;color:#475569;font-size:12px;font-weight:700}}
      .acc-pill.is-on{{background:#dcfce7;color:#166534}}
      .acc-section-title{{display:flex;align-items:end;justify-content:space-between;gap:12px;flex-wrap:wrap}}.acc-section-title h2{{margin:3px 0 0}}.acc-section-kicker{{font-size:11px;letter-spacing:.13em;font-weight:800;color:#be123c}}.acc-muted{{color:#64748b;margin:5px 0 0}}.acc-team-count{{padding:5px 10px;border-radius:999px;background:#ffe4ec;color:#9f1239;font-size:12px;font-weight:800}}.acc-team-grid{{display:grid;grid-template-columns:repeat(auto-fit,minmax(280px,1fr));gap:11px;margin-top:16px}}.acc-team-card{{display:grid;grid-template-columns:auto 1fr auto;align-items:center;gap:11px;padding:14px;border:1px solid #f1d8e1;border-radius:15px;background:linear-gradient(135deg,#fff,#fff7fa);box-shadow:0 6px 18px rgba(190,18,60,.06)}}.acc-team-avatar{{width:46px;height:46px;border-radius:13px;object-fit:cover;display:grid;place-items:center;flex:none}}.acc-team-placeholder{{background:#6850a6;color:#fff;font-size:20px;font-weight:800}}.acc-team-info{{min-width:0}}.acc-team-info strong{{display:block;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}}.acc-team-info small{{display:block;color:#64748b;font-size:11.5px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;margin-top:3px}}.acc-team-kicker{{display:block;color:#be123c;font-size:9px;letter-spacing:.12em;font-weight:850;margin-bottom:3px}}.acc-team-role{{grid-column:2/3;color:#475569;font-size:12px;font-weight:750}}.acc-team-open{{grid-column:3/4;grid-row:1/3;white-space:nowrap;background:#be123c!important;color:#fff!important;padding:8px 10px!important;font-size:12px!important}}.acc-team-empty{{grid-column:1/-1;padding:20px;border:1px dashed #e6bdcc;border-radius:14px;color:#64748b;text-align:center;background:#fff}} 
      html body .acc-btn-danger{{background:#b91c1c!important;color:#fff!important}}
      .danger-zone{{margin-top:12px;border:1px solid #fecaca;border-radius:13px;padding:14px}}
      .danger-zone summary{{color:#b91c1c;font-weight:800;cursor:pointer}}
      .danger-zone button{{margin-top:12px;background:#b91c1c!important}}
      @media(max-width:840px){{.portal-grid{{grid-template-columns:1fr}}.portal-nav{{position:static;display:flex;overflow-x:auto;gap:6px;padding:8px}}.portal-nav-item{{white-space:nowrap;padding:8px 12px}}}}
      @media(max-width:650px){{.account-stats{{grid-template-columns:1fr}}.acc-hero{{padding:16px}}}}
    </style>
    <div class="portal-wrap">
      {alert_html}
      <div class="acc-hero">
        <div class="acc-hero-id">
          {hero_avatar}
          <div><h1>{escape(user['username'])}{hero_badge}</h1><p>{escape(user['email'] or 'Keine E-Mail-Adresse hinterlegt')} · Profil-Kanal @{escape(prof_ch['name'] if prof_ch else user['username'])}</p></div>
        </div>
        <div class="acc-hero-actions">{switch_to_channel_btn}<a class="button" href="{PREFIX}/offline" style="background:#334155!important">💾 Offline</a></div>
      </div>
      <div class="portal-grid">
        <nav class="portal-nav" aria-label="Benutzer-Portal">{portal_nav}</nav>
        <div class="portal-main">{tab_html}</div>
      </div>
    </div>'''
    return page('Benutzer-Portal', body, user['username'])

@app.get('/my')
def selected_channel_page(request: Request):
    user = current(request)
    if not user:
        return RedirectResponse(PREFIX + '/login', status_code=303)
    selected = active_channel(request, user)
    if not selected:
        return RedirectResponse(PREFIX + '/channels', status_code=303)
    return RedirectResponse(PREFIX + '/@' + selected['name'], status_code=303)

def studio_tabs(active):
    groups = [
        ('Veranstaltungen', [('karaoke', '🎤 Karaoke starten & verwalten', PREFIX + '/karaoke')]),
        ('Kanal & Profil', [('channel', 'Anpassen', PREFIX + '/studio?tab=channel'), ('home', 'Startseite', PREFIX + '/studio/home'), ('moderators', '🛡️ Moderatoren', PREFIX + '/studio?tab=moderators'), ('memberships', 'Mitgliedschaften', PREFIX + '/studio/memberships'), ('monetization', 'SAL Coins', PREFIX + '/studio/monetization'), ('about', 'Über mich', PREFIX + '/studio?tab=about'), ('social', 'Social Media', PREFIX + '/studio?tab=social')]),
        ('Inhalte', [('videos', 'Videos', PREFIX + '/studio?tab=videos'), ('shorts', 'Short Videos', PREFIX + '/studio?tab=shorts'), ('podcasts', 'Podcasts', PREFIX + '/studio?tab=podcasts'), ('livestreams', 'Livestreams', PREFIX + '/studio?tab=livestreams'), ('music', 'Musik-Releases', PREFIX + '/studio?tab=music'), ('playlists', 'Playlists', PREFIX + '/playlists/manage')]),
    ]
    nav = ''
    for label, tabs in groups:
        links = ''.join(f'<a href="{link}" class="studio-tab {"active" if key == active else ""}" {"aria-current=page" if key == active else ""}>{name}</a>' for key, name, link in tabs)
        if label == 'Veranstaltungen':
            links = links.replace('<a ', '<a data-no-spa ')
        nav += f'<div class="studio-nav-group"><span>{label}</span><nav class="studio-tabs" aria-label="{label}">{links}</nav></div>'
    return '''<style>
    .layout main{min-width:0}.studio-intro{flex-wrap:wrap}
    .studio-navigation{margin:0 0 20px;border:1px solid #e5e7eb;border-radius:16px;background:#fff;overflow:hidden}
    .studio-nav-group{display:flex;align-items:center;gap:18px;padding:4px 16px}.studio-nav-group+ .studio-nav-group{border-top:1px solid #e5e7eb}
    .studio-nav-group>span{font-size:12px;font-weight:800;text-transform:uppercase;letter-spacing:.05em;color:#64748b;min-width:110px}
    .studio-navigation .studio-tabs{display:flex!important;overflow-x:auto;gap:2px!important;padding:0!important;margin:0!important;background:none!important;border:0!important;border-radius:0!important}
    .studio-navigation .studio-tab{flex:none;padding:15px 13px!important;border:0!important;border-bottom:3px solid transparent!important;border-radius:0!important;background:none!important;color:#475569!important}
    .studio-navigation .studio-tab.active,.studio-navigation .studio-tab:hover{color:#be123c!important;border-bottom-color:#e11d48!important}
    .studio-table-wrap{overflow-x:auto}.studio-table{width:100%;min-width:780px;border-collapse:collapse;text-align:left}.studio-table th,.studio-table td{padding:13px 10px;border-bottom:1px solid #e5e7eb;vertical-align:middle}.studio-table th{color:#64748b;font-size:12px;text-transform:uppercase;letter-spacing:.05em}.studio-table td p{margin:4px 0;color:#64748b;font-size:13px}.studio-table img{width:120px;height:68px;object-fit:cover;border-radius:8px;background:#e2e8f0}.studio-row-actions{display:flex;gap:6px;flex-wrap:wrap}.studio-row-actions form{margin:0}.studio-row-actions button{padding:8px 10px!important}
    @media(max-width:700px){.studio-nav-group{display:block;padding:8px 12px}.studio-nav-group>span{display:block}.studio-navigation .studio-tab{padding:10px!important}}
    </style><div class="studio-navigation">''' + nav + '</div>'

from modules.account_dashboard import install as install_dashboard
install_dashboard(app,database,current,page,PREFIX)

@app.get('/studio')
def my_channel(request: Request, tab: str = 'channel', page_num: int = 1, per_page: int = 10, show_podcast_episodes: int = 0, notice: str = '', error: str = ''):
    user = current(request)
    if not user:
        return RedirectResponse(PREFIX + '/login', status_code=303)
    if tab not in {'channel','moderators','about','social','videos','shorts','podcasts','music','livestreams'}:
        raise HTTPException(404)
    with database() as db:
        channel = active_channel(request, user)
        if not channel:
            return RedirectResponse(PREFIX + '/channels', status_code=303)
        if channel['access_role'] == 'moderator':
            return RedirectResponse(f'{PREFIX}/channels/{channel["id"]}/comments', status_code=303)
        if channel['access_role'] == 'uploader' and tab not in {'videos', 'shorts'}:
            return RedirectResponse(PREFIX + '/studio?tab=videos', status_code=303)
        videos = db.execute('''SELECT videos.*,
                            (SELECT count(*) FROM video_views WHERE video_id=videos.id) + view_boost AS view_count,
                            (SELECT count(*) FROM video_comments WHERE video_id=videos.id) AS comment_count
                            FROM videos WHERE channel_id=? ORDER BY created_at DESC''', (channel['id'],)).fetchall()
        links = db.execute('SELECT * FROM channel_links WHERE channel_id=? ORDER BY id', (channel['id'],)).fetchall()
        youtube_connection = db.execute('SELECT youtube_title FROM youtube_channel_connections WHERE channel_id=?', (channel['id'],)).fetchone()
        artist_link = db.execute('SELECT artist_id FROM music_artist_channels WHERE channel_id=?', (channel['id'],)).fetchone()
        bulk_playlists = db.execute('SELECT id,title FROM playlists WHERE channel_id=? ORDER BY title,id', (channel['id'],)).fetchall()
        bulk_podcasts = db.execute('SELECT id,title FROM podcasts WHERE channel_id=? ORDER BY title,id', (channel['id'],)).fetchall()
        ep_rows = db.execute('''SELECT e.video_id, p.title AS podcast_title
                                FROM podcast_episodes e JOIN podcasts p ON p.id=e.podcast_id
                                WHERE p.channel_id=? ORDER BY p.title''', (channel['id'],)).fetchall()
    podcast_map = {}
    for er in ep_rows:
        podcast_map.setdefault(er['video_id'], []).append(er['podcast_title'])
    raw_listed = [v for v in videos if bool(v['is_livestream_recording']) == (tab == 'livestreams')
                  and bool(v['is_short']) == (tab == 'shorts')]
    hidden_podcast_count = 0
    if tab == 'videos' and not show_podcast_episodes:
        listed_videos = [v for v in raw_listed if v['id'] not in podcast_map]
        hidden_podcast_count = len(raw_listed) - len(listed_videos)
    else:
        listed_videos = raw_listed
    if per_page not in {10, 20, 30, 40, 50}:
        per_page = 10
    total = len(listed_videos)
    pages = max(1, (total + per_page - 1) // per_page)
    page_num = max(1, min(page_num, pages))
    listed_videos = listed_videos[(page_num - 1) * per_page:page_num * per_page]
    move_action = 'to_videos' if tab == 'shorts' else 'to_shorts'
    move_label = '→ Video' if tab == 'shorts' else '→ Short'
    move_title = 'Zu normalen Videos verschieben' if tab == 'shorts' else 'Zu Short Videos verschieben'
    is_recording_tab = tab == 'livestreams'
    premiere_map = {}
    try:
        from zoneinfo import ZoneInfo
        _berlin = ZoneInfo('Europe/Berlin')
        _now_ts = int(time.time())
        with database() as _pdb:
            for _pr in _pdb.execute('SELECT video_id, starts_at FROM sal_video_premieres WHERE starts_at > ?', (_now_ts,)).fetchall():
                _dt_lbl = datetime.fromtimestamp(int(_pr['starts_at']), _berlin).strftime('%d.%m.%Y %H:%M')
                premiere_map[str(_pr['video_id'])] = _dt_lbl
    except Exception:
        premiere_map = {}
    def _vis_cell(vid_row):
        vid = str(vid_row['id'])
        if vid in premiere_map:
            return f'<span style="color:#be123c;font-weight:700">🎬 Premiere ({escape(premiere_map[vid])})</span>'
        return 'Öffentlich' if vid_row['visibility'] == 'public' else 'Privat'

    karaoke_enabled_for_channel = False
    karaoke_meta_map: dict[str, dict] = {}
    karaoke_channel_engine = 'light'
    if tab == 'videos' and 'karaoke' not in getattr(request.state, 'disabled_video_modules', ()):
        try:
            from modules.karaoke import allowed as karaoke_allowed, initial as karaoke_initial
            from modules.karaoke_processor import read_track_meta
            with database() as db:
                kr = db.execute("SELECT state FROM karaoke_channels WHERE channel_id=?", (channel['id'],)).fetchone()
                k_cfg = json.loads(kr['state']) if kr and kr['state'] else karaoke_initial()
                karaoke_enabled_for_channel = bool(karaoke_allowed(db, channel, k_cfg))
                karaoke_channel_engine = k_cfg.get('engine', 'light')
            if karaoke_enabled_for_channel:
                for v in listed_videos:
                    karaoke_meta_map[v['id']] = read_track_meta(DATA / 'videos', v['id'])
        except Exception:
            karaoke_enabled_for_channel = False

    def _karaoke_badges(vid: str, vrow=None) -> str:
        if not karaoke_enabled_for_channel:
            return ''
        m = karaoke_meta_map.get(vid) or {}
        parts = []
        if vrow is not None:
            st = (vrow['song_title'] if 'song_title' in vrow.keys() else '') or ''
            sa = (vrow['song_artist'] if 'song_artist' in vrow.keys() else '') or ''
            if st or sa:
                lbl = f'{sa} – {st}' if sa and st else (st or sa)
                parts.append(f'<span data-song-meta-badge="{vid}" style="display:inline-block;padding:2px 7px;border-radius:999px;background:#dbeafe;color:#1e3a8a;font-size:11px;font-weight:700">🎵 {escape(lbl)}</span>')
        if m.get('has_stems'):
            parts.append('<span style="display:inline-block;padding:2px 7px;border-radius:999px;background:#dcfce7;color:#166534;font-size:11px;font-weight:700">🎧 Karaoke-Spuren</span>')
        elif m.get('status') in ('queued', 'processing'):
            parts.append('<span style="display:inline-block;padding:2px 7px;border-radius:999px;background:#fef3c7;color:#92400e;font-size:11px;font-weight:700">⏳ Spuren laufen</span>')
        if m.get('has_lyrics'):
            parts.append(f'<span style="display:inline-block;padding:2px 7px;border-radius:999px;background:#ede9fe;color:#5b21b6;font-size:11px;font-weight:700">📝 {len(m.get("lyrics") or [])} Textzeilen</span>')
        return (' ' + ' '.join(parts)) if parts else ''

    entries = ''.join(
        f'<tr><td><input type="checkbox" form="video-bulk-form" name="video_ids" value="{v["id"]}" aria-label="{escape(v["title"], quote=True)} ausw&#228;hlen" style="width:auto"></td>'
        f'<td><img src="{PREFIX}/api/videos/{v["id"]}/thumbnail" alt=""></td>'
        f'<td><strong>{escape(v["title"])}</strong>'
        + (''.join(f' <span style="display:inline-block;padding:2px 7px;border-radius:999px;background:#e0f2fe;color:#0369a1;font-size:11px;font-weight:700">🎧 {escape(pt)}</span>' for pt in podcast_map.get(v["id"], [])))
        + _karaoke_badges(v["id"], v)
        + f'<p>{escape(v["description"][:150])}</p></td>'
        f'<td>{_vis_cell(v)}</td>'
        f'<td>{escape(_fmt_site_date(v["created_at"]))}</td><td>{v["view_count"]}</td><td>{v["comment_count"]}</td>'
        f'<td><div class="studio-row-actions"><button type="button" class="edit-video" data-id="{v["id"]}">Bearbeiten</button>'
        + (f'<button type="button" data-studio-karaoke-open="{v["id"]}" data-studio-karaoke-title="{escape(v["title"], quote=True)}" data-studio-karaoke-song="{escape((v["song_title"] if "song_title" in v.keys() else "") or "", quote=True)}" data-studio-karaoke-artist="{escape((v["song_artist"] if "song_artist" in v.keys() else "") or "", quote=True)}" style="background:#5b21b6;color:white">🎤 Karaoke</button><a class="button" data-no-spa target="_blank" href="{PREFIX}/karaoke/preview/{v["id"]}" style="background:#0f766e;color:white">📺 Vorschau</a>' if karaoke_enabled_for_channel else '')
        + (f'<a class="button" href="{PREFIX}/watch/{v["id"]}">Ansehen</a>' if is_recording_tab else
           f'<form method="post" action="{PREFIX}/studio/videos/bulk"><input type="hidden" name="action" value="{move_action}"><input type="hidden" name="video_ids" value="{v["id"]}"><input type="hidden" name="tab" value="{tab}"><input type="hidden" name="page_num" value="{page_num}"><input type="hidden" name="per_page" value="{per_page}"><input type="hidden" name="show_podcast_episodes" value="{show_podcast_episodes}"><button type="submit" title="{move_title}">{move_label}</button></form>')
        + f'<button type="button" data-youtube-upload="{v["id"]}" style="background:#c91b31;color:white">YouTube-Upload</button><span data-youtube-status="{v["id"]}" role="status"></span>'
        f'<form method="post" action="{PREFIX}/videos/{v["id"]}/delete" onsubmit="return confirm(\'Video endgültig löschen?\')"><button type="submit">Löschen</button></form></div></td></tr>'
        for v in listed_videos
    )
    if tab == 'channel':
        current_trailer = next((video for video in videos if video['id'] == channel['trailer_video_id']), None)
        avatar_preview = (f'<img class="studio-avatar-preview" src="{PREFIX}/channels/{channel["id"]}/avatar" alt="Aktuelles Kanalbild">'
                          if channel['avatar'] else '<div class="studio-avatar-placeholder" aria-hidden="true">👤</div>')
        banner_preview = (f'<img class="studio-banner-preview" src="{PREFIX}/channels/{channel["id"]}/banner" alt="Aktuelles Titelbild">'
                          if channel['banner'] else '<div class="studio-banner-placeholder">Noch kein Titelbild</div>')
        avatar_remove = (f'<form method="post" action="{PREFIX}/my/avatar/remove" onsubmit="return confirm(\'Kanalbild entfernen?\')"><button class="button-secondary" type="submit">Kanalbild entfernen</button></form>'
                         if channel['avatar'] else '')
        banner_remove = (f'<form method="post" action="{PREFIX}/my/banner/remove" onsubmit="return confirm(\'Titelbild entfernen?\')"><button class="button-secondary" type="submit">Titelbild entfernen</button></form>'
                         if channel['banner'] else '')
        trailer_preview = (f'<a class="studio-trailer-preview" href="{PREFIX}/watch/{current_trailer["id"]}"><img src="{PREFIX}/api/videos/{current_trailer["id"]}/thumbnail" alt=""><span><strong>{escape(current_trailer["title"])}</strong><small>Aktueller Kanaltrailer · Video ansehen</small></span></a>'
                           if current_trailer else '<p class="muted">Noch kein Kanaltrailer ausgewählt.</p>')
        watermark_preview = (f'<img class="studio-watermark-preview" src="{PREFIX}/channels/{channel["id"]}/watermark?v={quote(channel["watermark"])}" alt="Aktuelles Video-Wasserzeichen">'
                             if channel['watermark'] else '<p class="muted">Noch kein Wasserzeichen hochgeladen.</p>')
        watermark_remove = (f'<form method="post" action="{PREFIX}/my/watermark/remove"><button class="button-secondary">Wasserzeichen entfernen</button></form>'
                            if channel['watermark'] else '')
        if artist_link:
            image_cards = f'''<section class="card studio-channel-card"><h2>Profilbild und Titelbild</h2><p>Diese Bilder werden gemeinsam in SAL Music verwaltet und auf beiden Profilen angezeigt.</p><a class="button" href="/SALMusic/artists/{int(artist_link['artist_id'])}/manage#profil">Bilder in SAL Music bearbeiten</a></section>'''
        else:
            image_cards = f'''<section class="card studio-channel-card"><h2>Profilbild</h2>{avatar_preview}<p class="muted">Quadratisches Bild, JPG, PNG oder WEBP.</p><form method="post" enctype="multipart/form-data" action="{PREFIX}/my/avatar"><label>Neues Kanalbild<input type="file" name="image" accept="image/jpeg,image/png,image/webp" required></label><button>Profilbild speichern</button></form>{avatar_remove}</section>
        <section class="card studio-channel-card"><h2>Titelbild</h2>{banner_preview}<p class="muted">Breites Bild für die Kopfzeile deines Kanals.</p><form method="post" enctype="multipart/form-data" action="{PREFIX}/my/banner"><label>Neues Titelbild<input type="file" name="image" accept="image/jpeg,image/png,image/webp" required></label><button>Titelbild speichern</button></form>{banner_remove}</section>'''
        from modules.account_security import (
            CHANNEL_TYPE_OPTIONS,
            get_user_unlocked_badges,
            normalize_channel_type,
            render_badge_html,
            resolve_channel_type_badge_html,
            resolve_user_display_badge,
        )
        with database() as db:
            ch_unlocked_badges = get_user_unlocked_badges(db, int(channel['user_id']), channel_id=int(channel['id']))
            ch_active_badge = resolve_user_display_badge(db, int(channel['user_id']), context_channel_id=int(channel['id']), author_channel_id=int(channel['id']))
        ch_type_cur = normalize_channel_type(channel['channel_type'] if 'channel_type' in channel.keys() else 'auto')
        ch_badge_cur = (channel['display_badge'] if 'display_badge' in channel.keys() else 'inherit') or 'inherit'
        ch_type_opts = ''.join(
            f'<option value="{escape(opt["key"], quote=True)}" {"selected" if ch_type_cur == opt["key"] else ""}>{escape(opt["label"])}</option>'
            for opt in CHANNEL_TYPE_OPTIONS
        )
        ch_badge_list = [
            ('inherit', 'Account-Einstellung übernehmen (Standard)'),
            ('auto', 'Automatisch (höchstes freigeschaltetes Label)'),
            ('none', 'Kein Button / Label neben dem Kanalnamen'),
        ]
        for b in ch_unlocked_badges:
            extra = f' ({b["channel_title"]})' if b.get('channel_title') else ''
            ch_badge_list.append((b['key'], f'{b["label"]}{extra}'))
        ch_badge_opts = ''.join(
            f'<option value="{escape(k, quote=True)}" {"selected" if ch_badge_cur == k else ""}>{escape(lbl)}</option>'
            for k, lbl in ch_badge_list
        )
        ch_paypal_donate_val = (channel['paypal_donate_url'] if 'paypal_donate_url' in channel.keys() else '') or ''
        ch_paypal_label_val = (channel['paypal_donate_label'] if 'paypal_donate_label' in channel.keys() else '') or ''
        ch_type_preview = resolve_channel_type_badge_html(channel, has_artist_link=bool(artist_link))
        ch_badge_preview = render_badge_html(ch_active_badge) if ch_active_badge else ''
        body = f'''<style>
        .studio-channel-grid{{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(280px,100%),1fr));gap:20px}}
        .studio-channel-card{{margin:0!important;padding:22px!important;min-width:0;max-width:100%;overflow:hidden;box-sizing:border-box}}
        .studio-channel-card h2{{margin-top:0;font-size:1.12rem}}
        .studio-channel-card form{{display:grid;gap:11px;margin-top:14px;min-width:0;max-width:100%}}
        .studio-channel-card label,.studio-channel-card fieldset{{min-width:0;max-width:100%;box-sizing:border-box}}
        .studio-channel-card select,.studio-channel-card input:not([type=radio]):not([type=checkbox]),.studio-channel-card textarea,.studio-channel-card button{{min-width:0;max-width:100%;width:100%;box-sizing:border-box}}
        .studio-channel-card select{{overflow:hidden;text-overflow:ellipsis;white-space:nowrap}}
        .studio-channel-card .button-secondary{{background:#e8edf6;color:#18243a}}
        .studio-avatar-preview,.studio-avatar-placeholder{{width:110px;height:110px;border-radius:50%;object-fit:cover;background:#e9edf4;display:grid;place-items:center;font-size:42px;margin-bottom:12px}}
        .studio-banner-preview,.studio-banner-placeholder{{width:100%;height:132px;object-fit:cover;border-radius:12px;background:#e9edf4;display:grid;place-items:center;color:#536077;margin-bottom:12px}}
        .studio-trailer-preview{{display:flex;gap:12px;align-items:center;text-decoration:none;color:inherit;border:1px solid #dce3ee;border-radius:12px;padding:10px;margin:12px 0;min-width:0;max-width:100%;box-sizing:border-box;overflow:hidden}}
        .studio-trailer-preview img{{width:128px;height:72px;object-fit:cover;border-radius:8px;flex:none}} .studio-trailer-preview span{{display:grid;gap:4px;min-width:0;overflow-wrap:anywhere}} .studio-trailer-preview small,.muted{{color:#64748b}}
        .studio-watermark-preview{{width:100px;height:100px;object-fit:contain;background:repeating-conic-gradient(#e2e8f0 0 25%,#fff 0 50%) 0 0/16px 16px;border:1px solid #cbd5e1;border-radius:8px}}
        .studio-watermark-options label{{display:flex;align-items:center;gap:8px;margin:6px 0}}.studio-watermark-options input[type=radio]{{width:auto;margin:0}}
        </style><div class="studio-channel-grid">
        {image_cards}
        <section class="card studio-channel-card"><h2>YouTube</h2><p>{('Verbunden mit ' + escape(youtube_connection['youtube_title'])) if youtube_connection else 'Noch kein YouTube-Kanal verbunden.'}</p><a class="button" href="{PREFIX}/youtube/oauth/start">YouTube-Kanal verbinden</a>{f'<form method="post" action="{PREFIX}/youtube/disconnect"><button>Verbindung entfernen</button></form>' if youtube_connection else ''}</section>
        <section class="card studio-channel-card"><h2>Kanalinformationen</h2><form method="post" action="{PREFIX}/my"><label>Kanaltitel<input name="title" maxlength="100" value="{escape(channel["title"], quote=True)}" required></label><label>Kanal-Adresse (hinter dem @)<div style="display:flex;align-items:center;gap:6px"><span style="padding:10px 12px;border-radius:8px;background:#e2e8f0;color:#0f172a;font-weight:800">@</span><input name="handle" minlength="3" maxlength="40" pattern="[A-Za-z0-9_-]+" value="{escape(channel["name"], quote=True)}" required style="flex:1"></div></label><label>🎭 Kanal-Typ (Was ist dieser Kanal? z. B. Artist, Creator, Streamer …)<select name="channel_type">{ch_type_opts}</select></label><label>🏷️ Eigener Kanal-Button / Label neben dem Namen<select name="display_badge">{ch_badge_opts}</select></label><div style="font-size:13px;color:#475569;padding:8px 10px;border-radius:10px;background:#f8fafc;border:1px solid #e2e8f0">Vorschau: {ch_type_preview} <strong>{escape(channel["title"])}</strong> {ch_badge_preview}</div><label>Kurzbeschreibung<textarea name="description" maxlength="4000" rows="5">{escape(channel["description"])}</textarea></label><label>🔗 LinkStack-Seite (URL, optional – erscheint direkt unter deiner Kurzbeschreibung)<input type="url" name="linkstack_url" maxlength="500" value="{escape(channel["linkstack_url"] or "", quote=True)}" placeholder="https://..."></label><div style="padding:12px;background:#eff6ff;border:1px solid #bfdbfe;border-radius:10px;display:grid;gap:8px"><label style="margin:0">💙 PayPal Spenden-Link (optional – erscheint auf deiner Kanalseite, unter Videos &amp; im Livestream)<input type="text" name="paypal_donate_url" maxlength="500" value="{escape(ch_paypal_donate_val, quote=True)}" placeholder="https://paypal.me/DeinKanal oder https://www.paypal.com/donate/..."></label><label style="margin:0">Button-Text (optional)<input type="text" name="paypal_donate_label" maxlength="40" value="{escape(ch_paypal_label_val, quote=True)}" placeholder="PayPal Spenden"></label></div><button>Informationen speichern</button></form><p style="margin:12px 0 0;font-size:13px"><a href="{PREFIX}/studio?tab=social" style="font-weight:700;text-decoration:underline">🌐 Soziale Netzwerke verwalten</a> (werden ebenfalls direkt unter der Kurzbeschreibung angezeigt)</p></section>
        <section class="card studio-channel-card"><h2>Kanaltrailer</h2><p class="muted">Der Trailer wird neuen Besucherinnen und Besuchern auf deinem Kanal hervorgehoben angezeigt.</p>{trailer_preview}<form method="post" action="{PREFIX}/studio/trailer"><label>Öffentliches Video als Trailer<select name="video_id"><option value="">Kein Trailer</option>{''.join(f'<option value="{v["id"]}" {"selected" if channel["trailer_video_id"] == v["id"] else ""}>{escape(v["title"])}</option>' for v in videos if v['visibility'] == 'public')}</select></label><button>Trailer speichern</button></form></section>
        <section class="card studio-channel-card" id="watermark"><h2>Wasserzeichen im Video</h2><p class="muted">Das Bild erscheint unten rechts in deinen Videos. PNG mit Transparenz, JPG, WebP oder statisches GIF; maximal 4 MiB.</p>{watermark_preview}
        <form method="post" enctype="multipart/form-data" action="{PREFIX}/my/watermark"><label>Wasserzeichen auswählen<input type="file" name="image" accept="image/png,image/jpeg,image/webp,image/gif" required></label><button>Bild hochladen</button></form>{watermark_remove}
        <form method="post" action="{PREFIX}/my/watermark/settings"><fieldset class="studio-watermark-options"><legend>Zeitpunkt der Anzeige</legend><label><input type="radio" name="mode" value="entire" {"checked" if channel["watermark_mode"] == "entire" else ""}> Gesamtes Video</label><label><input type="radio" name="mode" value="custom" {"checked" if channel["watermark_mode"] == "custom" else ""}> Ab benutzerdefiniertem Zeitpunkt</label><label>Startzeit in Sekunden<input type="number" name="start" min="0" max="864000" value="{channel["watermark_start"]}" required></label><label><input type="radio" name="mode" value="end" {"checked" if channel["watermark_mode"] == "end" else ""}> Videoende (letzte 15 Sekunden)</label></fieldset><button>Anzeige speichern</button></form></section>
        </div>'''
    if tab == 'channel':
        if artist_link:
            artist_id = int(artist_link['artist_id'])
            body = f'<div class="card"><h2>Verknüpftes Artist-Profil</h2><p>Für diesen Kanal werden vorhandenes Profilbild und Titelbild aus SAL Music angezeigt. Die unten gespeicherten Kanalbilder dienen als Rückfall, wenn dort kein Bild hinterlegt ist.</p><a class="button" href="/SALMusic/artists/{artist_id}/manage#profil">Music-Profil verwalten</a></div>' + body
    elif tab == 'about':
        if artist_link:
            artist_id = int(artist_link['artist_id'])
            body = f'<div class="card"><h2>Über mich</h2><p>Der Text wird vom verknüpften SAL-Music-Profil übernommen und dort bearbeitet.</p><a class="button" href="/SALMusic/artists/{artist_id}/manage#profil">Music-Profil verwalten</a></div>'
        else:
            body = f'<div class="card"><h2>Über mich</h2><form method="post" action="{PREFIX}/studio/about"><label>Text<textarea name="about" maxlength="10000" rows="12">{escape(channel["about"])}</textarea></label><button>Speichern</button></form></div>'
    elif tab == 'social':
        items = ''.join(f'''<li class="studio-social-row">{channel_link_icon(link['title'], link['url'])}<span><strong>{escape(link['title'])}</strong><small>{escape(link['url'])}</small></span><a href="{escape(link['url'], quote=True)}" target="_blank" rel="noopener">Öffnen ↗</a><form method="post" action="{PREFIX}/studio/links/{link['id']}/display"><label><input type="checkbox" name="show_title" value="1" {'checked' if link['show_title'] else ''} style="width:auto"> Text anzeigen</label><button type="submit" class="button-secondary">Speichern</button></form><form method="post" action="{PREFIX}/studio/links/{link['id']}/delete" onsubmit="return confirm('Diesen Link löschen?')"><button type="submit" class="button-secondary">Löschen</button></form></li>''' for link in links)
        body = f'''<style>.studio-social-list{{list-style:none;padding:0;margin:22px 0 0;display:grid;gap:10px}}.studio-social-row{{display:flex;align-items:center;gap:12px;border:1px solid #dce3ee;border-radius:10px;padding:12px}}.studio-social-row>span:not(.channel-link-icon){{display:grid;gap:3px;flex:1}}.studio-social-row small{{color:#64748b;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;max-width:600px}}.studio-social-row a{{font-weight:700}}.button-secondary{{background:#e8edf6;color:#18243a}}@media(max-width:650px){{.studio-social-row{{align-items:flex-start;flex-wrap:wrap}}}}</style><div class="card"><h2>Social Media & Webseiten</h2><p class="muted">Bekannte Plattformen erhalten ihr passendes Symbol. Bei Webseiten wird das Favicon der Zielseite verwendet, sofern es unter /favicon.ico verfügbar ist.</p><form method="post" action="{PREFIX}/studio/links"><label>Bezeichnung<input name="title" maxlength="60" required></label><label>Adresse<input type="url" name="url" maxlength="500" placeholder="https://..." required></label><label><input type="checkbox" name="show_title" value="1" style="width:auto"> Text auf dem Kanal anzeigen</label><button>Link hinzufügen</button></form><ul class="studio-social-list">{items or '<li>Noch keine Links vorhanden.</li>'}</ul></div>'''
    elif tab in {'videos', 'shorts', 'livestreams'}:
        heading = {'videos': 'Videos', 'shorts': 'Short Videos', 'livestreams': 'Livestreams'}[tab]
        playlist_options = ''.join(f'<option value="{p["id"]}">{escape(p["title"])}</option>' for p in bulk_playlists)
        podcast_options = ''.join(f'<option value="{p["id"]}">{escape(p["title"])}</option>' for p in bulk_podcasts)
        size_options = ''.join(f'<option value="{n}" {"selected" if n == per_page else ""}>{n}</option>' for n in (10,20,30,40,50))
        sp_qs = f'&amp;show_podcast_episodes={1 if show_podcast_episodes else 0}' if tab == 'videos' else ''
        previous = f'<a class="button" href="{PREFIX}/studio?tab={tab}&amp;per_page={per_page}&amp;page_num={page_num-1}{sp_qs}">Zur&#252;ck</a>' if page_num > 1 else ''
        following = f'<a class="button" href="{PREFIX}/studio?tab={tab}&amp;per_page={per_page}&amp;page_num={page_num+1}{sp_qs}">Weiter</a>' if page_num < pages else ''
        podcast_filter_bar = ''
        if tab == 'videos':
            if show_podcast_episodes:
                podcast_filter_bar = f'<p style="margin:0 0 12px;font-size:13px;color:#475569">🎧 Podcast-Folgen werden mit angezeigt. <a href="{PREFIX}/studio?tab=videos&amp;per_page={per_page}&amp;show_podcast_episodes=0" style="text-decoration:underline;font-weight:700">Podcast-Folgen ausblenden (aufgeräumte Ansicht)</a></p>'
            elif hidden_podcast_count > 0:
                podcast_filter_bar = f'<p style="margin:0 0 12px;font-size:13px;color:#475569">🎧 <strong>{hidden_podcast_count}</strong> bereits einem Podcast zugeordnete Folge(n) ausgeblendet, damit deine Videoliste aufgeräumt bleibt. <a href="{PREFIX}/studio?tab=videos&amp;per_page={per_page}&amp;show_podcast_episodes=1" style="text-decoration:underline;font-weight:700">Mit anzeigen</a> · <a href="{PREFIX}/studio?tab=podcasts" style="text-decoration:underline">Zu den Podcasts</a></p>'
        move_opt = '<option value="to_videos">Zu normalen Videos verschieben</option>' if tab == 'shorts' else '<option value="to_shorts">Zu Short Videos verschieben</option>'
        move_quick_btn = f'<button type="button" data-bulk-action="{move_action}">{move_title}</button>'
        if is_recording_tab:
            move_opt = move_quick_btn = ''
        karaoke_toolbar = (
            '<div style="display:flex;align-items:center;gap:10px;flex-wrap:wrap;margin:0 0 14px;padding:10px 14px;border-radius:12px;background:#f5f3ff;border:1px solid #ddd6fe">'
            '<strong style="color:#4c1d95">🎤 Karaoke-Werkzeuge:</strong>'
            '<button type="button" id="sk-autodetect-all" style="background:#5b21b6;color:#fff">✨ Interpret &amp; Songtitel für alle Videos erkennen</button>'
            '<span id="sk-autodetect-status" role="status" style="font-size:13px;color:#4c1d95;font-weight:600"></span>'
            '</div>'
        ) if karaoke_enabled_for_channel else ''
        body = f'''<section class="card"><h2>{heading}</h2>{karaoke_toolbar}{podcast_filter_bar}<form id="video-bulk-form" method="post" action="{PREFIX}/studio/videos/bulk"><input type="hidden" name="tab" value="{tab}"><input type="hidden" name="page_num" value="{page_num}"><input type="hidden" name="per_page" value="{per_page}"><input type="hidden" name="show_podcast_episodes" value="{show_podcast_episodes}"><div style="display:grid;grid-template-columns:repeat(auto-fit,minmax(200px,1fr));gap:10px;align-items:end"><label style="margin:0">Aktion<select name="action"><option value="public">&#214;ffentlich stellen</option><option value="private">Privat stellen</option>{move_opt}<option value="podcast">In Podcast verschieben</option><option value="playlist">Zur Playlist hinzuf&#252;gen</option><option value="delete">Videos l&#246;schen</option></select></label><label style="margin:0">Podcast (für Podcast-Aktion)<select name="podcast_id"><option value="0">Bitte ausw&#228;hlen</option>{podcast_options}</select></label><label style="margin:0">Playlist (für Playlist-Aktion)<select name="playlist_id"><option value="0">Bitte ausw&#228;hlen</option>{playlist_options}</select></label></div><div style="display:flex;gap:10px;align-items:center;flex-wrap:wrap;margin-top:10px"><button>Auf markierte Videos anwenden</button><span data-bulk-count role="status"> 0 ausgew&#228;hlt</span></div><div data-bulk-quick hidden style="display:flex;gap:8px;flex-wrap:wrap;margin-top:12px"><button type="button" data-bulk-action="public">&#214;ffentlich stellen</button><button type="button" data-bulk-action="private">Privat stellen</button>{move_quick_btn}<button type="button" data-bulk-action="delete" style="background:#b91c1c;color:white">Auswahl l&#246;schen</button></div></form><div class="studio-table-wrap"><table class="studio-table"><thead><tr><th><input type="checkbox" data-select-page aria-label="Alle Videos auf dieser Seite ausw&#228;hlen" style="width:auto"></th><th>Vorschau</th><th>Video</th><th>Sichtbarkeit</th><th>Datum</th><th>Aufrufe</th><th>Kommentare</th><th>Aktionen</th></tr></thead><tbody>{entries or "<tr><td colspan=8>Noch keine Videos vorhanden.</td></tr>"}</tbody></table></div><form method="get" action="{PREFIX}/studio"><input type="hidden" name="tab" value="{tab}"><input type="hidden" name="show_podcast_episodes" value="{show_podcast_episodes}"><label>Videos pro Seite<select name="per_page" onchange="this.form.submit()">{size_options}</select></label><noscript><button>Anzeigen</button></noscript></form><nav aria-label="Seitennavigation">{previous} <span>Seite {page_num} von {pages} · {total} Videos</span> {following}</nav></section><script src="{PREFIX}/video-bulk.js" defer></script>'''
        if karaoke_enabled_for_channel:
            body += f'''
            <dialog id="studio-karaoke-dialog" style="width:min(680px,95vw);max-height:90vh;overflow:auto;border-radius:16px">
              <div class="dialog-head"><strong id="sk-title">🎤 Karaoke-Spuren &amp; Songtext</strong><button type="button" id="sk-close" aria-label="Schließen">✕</button></div>
              <div class="dialog-content" id="sk-body">Lade …</div>
            </dialog>
            <script>
            (() => {{
              if (window.__salStudioKaraokeBound) return;
              window.__salStudioKaraokeBound = true;
              const PREFIX = {json.dumps(PREFIX)};
              const DEF_ENGINE = {json.dumps(karaoke_channel_engine)};
              const esc = s => String(s ?? '').replace(/[&<>"']/g, c => ({{'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}}[c]));
              document.addEventListener('click', async ev => {{
                const autoAll = ev.target.closest('#sk-autodetect-all');
                if (autoAll) {{
                  const st = document.getElementById('sk-autodetect-status');
                  if (st) st.textContent = 'Erkenne Interpret & Songtitel …';
                  autoAll.disabled = true;
                  try {{
                    const r = await fetch(PREFIX + '/api/studio/karaoke/autodetect-all', {{ method: 'POST', credentials: 'same-origin' }});
                    const d = await r.json().catch(() => ({{}}));
                    if (st) st.textContent = r.ok ? `✅ ${{d.updated || 0}} von ${{d.total || 0}} Videos aktualisiert.` : ('Fehler: ' + (d.detail || r.status));
                    if (r.ok && (d.updated || 0) > 0) setTimeout(() => location.reload(), 900);
                  }} finally {{
                    autoAll.disabled = false;
                  }}
                  return;
                }}
                const btn = ev.target.closest('[data-studio-karaoke-open]');
                if (!btn) return;
                const dlg = document.getElementById('studio-karaoke-dialog');
                const body = document.getElementById('sk-body');
                const titleEl = document.getElementById('sk-title');
                if (!dlg || !body) return;
                const vid = btn.dataset.studioKaraokeOpen;
                const vtitle = btn.dataset.studioKaraokeTitle || vid;
                let curSong = btn.dataset.studioKaraokeSong || '';
                let curArtist = btn.dataset.studioKaraokeArtist || '';
                titleEl.textContent = '🎤 Karaoke: ' + vtitle;
                body.innerHTML = '<p>Lade Spuren &amp; Songtext …</p>';
                document.getElementById('sk-close').onclick = () => dlg.close();
                if (!dlg.open) dlg.showModal();
                async function renderMeta() {{
                  const r = await fetch(PREFIX + '/karaoke/tracks/' + encodeURIComponent(vid) + '/meta', {{ credentials: 'same-origin', cache: 'no-store' }});
                  const meta = await r.json().catch(() => ({{}}));
                  const lrc = (meta.lyrics || []).map(l => {{
                    const mm = String(Math.floor(l.time / 60)).padStart(2, '0');
                    const ss = (l.time % 60).toFixed(2).padStart(5, '0');
                    return `[${{mm}}:${{ss}}] ${{l.text}}`;
                  }}).join('\\n');
                  body.innerHTML = `
                    <form id="sk-meta-form" style="background:#f8fafc;border:1px solid #cbd5e1;border-radius:12px;padding:12px;display:grid;gap:8px;margin-bottom:14px">
                      <strong>🎵 Interpret &amp; Songtitel (für Karaoke-Vollbild &amp; Suche)</strong>
                      <div style="display:grid;grid-template-columns:repeat(auto-fit,minmax(200px,1fr));gap:8px">
                        <label style="margin:0;font-size:12.5px">Originalinterpret<input name="song_artist" id="sk-artist" maxlength="120" value="${{esc(curArtist)}}" placeholder="z. B. Adel Tawil"></label>
                        <label style="margin:0;font-size:12.5px">Songtitel<input name="song_title" id="sk-song" maxlength="200" value="${{esc(curSong)}}" placeholder="z. B. Lieder"></label>
                      </div>
                      <div style="display:flex;gap:8px;flex-wrap:wrap;align-items:center">
                        <button type="button" id="sk-detect-one">✨ Aus Videotitel erkennen</button>
                        <button type="submit" style="background:#1e40af;color:#fff">💾 Interpret &amp; Titel speichern</button>
                      </div>
                    </form>
                    <div style="background:#0f172a;color:#f8fafc;border:1px solid #334155;border-radius:12px;padding:14px;display:grid;gap:10px;margin-bottom:14px">
                      <strong>🎧 Gespeicherte Spuren (${{meta.has_stems ? '✅ vorhanden · ' + (meta.mode === 'ai' ? 'KI' : 'Ultra-Leicht') : esc(meta.message || 'noch nicht erstellt')}})</strong>
                      ${{meta.has_stems ? `
                        <label style="margin:0;color:#cbd5e1">🎹 Instrumental (Melodie)<audio controls preload="none" style="width:100%;margin-top:4px" src="${{PREFIX}}/karaoke/tracks/${{encodeURIComponent(vid)}}/instrumental?v=${{meta.updated_at||Date.now()}}"></audio></label>
                        <label style="margin:0;color:#cbd5e1">🎤 Gesangsspur (Vocals)<audio controls preload="none" style="width:100%;margin-top:4px" src="${{PREFIX}}/karaoke/tracks/${{encodeURIComponent(vid)}}/vocals?v=${{meta.updated_at||Date.now()}}"></audio></label>
                      ` : '<p style="margin:0;color:#94a3b8;font-size:13px">Noch keine getrennten Spuren vorhanden.</p>'}}
                      <div style="display:flex;gap:8px;flex-wrap:wrap">
                        <button type="button" id="sk-proc-btn">🎤 Spuren &amp; Text erzeugen / neu laden</button>
                        <button type="button" id="sk-gen-lyrics-btn" style="background:#0f766e;color:#fff">📝 Songtext prüfen &amp; generieren (LRCLIB + KI)</button>
                        <button type="button" id="sk-force-ai-lyrics-btn" style="background:#7c3aed;color:#fff" title="Ignoriert LRCLIB komplett und erkennt den Text direkt per KI (Whisper) aus dem Audio">🤖 KI-Text erzwingen (ohne LRCLIB)</button>
                        <a class="button" data-no-spa target="_blank" href="${{PREFIX}}/karaoke/preview/${{encodeURIComponent(vid)}}" style="background:#1d4ed8;color:#fff">📺 Bühnen-Vorschau ↗</a>
                      </div>
                      ${{meta.lyrics_source ? `<small style="color:#94a3b8">Aktuelle Textquelle: <strong style="color:#7dd3fc">${{esc(meta.lyrics_source)}}</strong></small>` : ''}}
                    </div>
                    <form id="sk-lyrics-form" style="display:grid;gap:8px">
                      <label style="margin:0"><strong>📝 Synchroner Songtext (LRC-Format, z. B. [00:12.50] Erste Zeile)</strong>
                        <textarea name="lrc" rows="10" style="font-family:monospace;font-size:13px;margin-top:6px" placeholder="[00:12.50] Erste Zeile …">${{esc(lrc)}}</textarea>
                      </label>
                      <div style="display:flex;align-items:center;justify-content:space-between;gap:10px;flex-wrap:wrap">
                        <span id="sk-status" role="status" style="font-size:13px;color:#059669;font-weight:600"></span>
                        <button type="submit" style="background:#5b21b6;color:#fff">✓ Songtext speichern</button>
                      </div>
                    </form>
                  `;
                  document.getElementById('sk-detect-one').onclick = async () => {{
                    const st = document.getElementById('sk-status');
                    const dr = await fetch(PREFIX + '/api/studio/videos/' + encodeURIComponent(vid) + '/song-meta', {{
                      method: 'POST', credentials: 'same-origin',
                      headers: {{ 'Content-Type': 'application/json' }},
                      body: JSON.stringify({{ autodetect: true }})
                    }});
                    const dd = await dr.json().catch(() => ({{}}));
                    if (dr.ok) {{
                      curSong = dd.song_title || '';
                      curArtist = dd.song_artist || '';
                      document.getElementById('sk-song').value = curSong;
                      document.getElementById('sk-artist').value = curArtist;
                      btn.dataset.studioKaraokeSong = curSong;
                      btn.dataset.studioKaraokeArtist = curArtist;
                      st.textContent = `✨ Erkannt & gespeichert: ${{curArtist ? curArtist + ' – ' : ''}}${{curSong}}`;
                    }} else {{
                      st.textContent = 'Fehler: ' + (dd.detail || dr.status);
                    }}
                  }};
                  document.getElementById('sk-meta-form').onsubmit = async me => {{
                    me.preventDefault();
                    const st = document.getElementById('sk-status');
                    const sVal = document.getElementById('sk-song').value.trim();
                    const aVal = document.getElementById('sk-artist').value.trim();
                    const mr = await fetch(PREFIX + '/api/studio/videos/' + encodeURIComponent(vid) + '/song-meta', {{
                      method: 'POST', credentials: 'same-origin',
                      headers: {{ 'Content-Type': 'application/json' }},
                      body: JSON.stringify({{ song_title: sVal, song_artist: aVal }})
                    }});
                    const md = await mr.json().catch(() => ({{}}));
                    if (mr.ok) {{
                      curSong = md.song_title || '';
                      curArtist = md.song_artist || '';
                      btn.dataset.studioKaraokeSong = curSong;
                      btn.dataset.studioKaraokeArtist = curArtist;
                      st.textContent = '✅ Interpret & Songtitel gespeichert.';
                    }} else {{
                      st.textContent = 'Fehler: ' + (md.detail || mr.status);
                    }}
                  }};
                  let pollTimer = null;
                  const stopPoll = () => {{ if (pollTimer) {{ clearInterval(pollTimer); pollTimer = null; }} }};
                  document.getElementById('sk-close').onclick = () => {{ stopPoll(); dlg.close(); }};
                  dlg.onclose = stopPoll;
                  function watchJobStatus() {{
                    stopPoll();
                    pollTimer = setInterval(async () => {{
                      if (!dlg.open) return stopPoll();
                      const st = document.getElementById('sk-status');
                      try {{
                        const mr = await fetch(PREFIX + '/karaoke/tracks/' + encodeURIComponent(vid) + '/meta', {{ credentials: 'same-origin', cache: 'no-store' }});
                        const md = await mr.json().catch(() => ({{}}));
                        if (md.status === 'processing' || md.status === 'queued') {{
                          if (st) st.textContent = `⏳ ${{md.progress || 0}} % · ${{md.stage || md.message || 'Läuft …'}}`;
                        }} else {{
                          stopPoll();
                          await renderMeta();
                          const st2 = document.getElementById('sk-status');
                          if (st2) st2.textContent = md.status === 'ready' ? ('✅ ' + (md.message || 'Fertig!')) : ('❌ ' + (md.message || 'Fehlgeschlagen'));
                        }}
                      }} catch (_) {{}}
                    }}, 2500);
                  }}
                  document.getElementById('sk-proc-btn').onclick = async () => {{
                    const st = document.getElementById('sk-status');
                    st.textContent = 'Aufbereitung wird gestartet …';
                    const pr = await fetch(PREFIX + '/karaoke/tracks/' + encodeURIComponent(vid) + '/process', {{
                      method: 'POST', credentials: 'same-origin',
                      headers: {{ 'Content-Type': 'application/json', 'X-Karaoke': '1' }},
                      body: JSON.stringify({{ mode: DEF_ENGINE }})
                    }});
                    const pd = await pr.json().catch(() => ({{}}));
                    if (pr.ok) {{
                      st.textContent = '⏳ ' + (pd.message || 'Gestartet …');
                      watchJobStatus();
                    }} else {{
                      st.textContent = 'Fehler: ' + (pd.detail || pr.status);
                    }}
                  }};
                  document.getElementById('sk-gen-lyrics-btn').onclick = async () => {{
                    const st = document.getElementById('sk-status');
                    st.textContent = 'Songtext-Prüfung & KI-Generierung wird gestartet …';
                    const gr = await fetch(PREFIX + '/karaoke/tracks/' + encodeURIComponent(vid) + '/lyrics/generate', {{
                      method: 'POST', credentials: 'same-origin',
                      headers: {{ 'Content-Type': 'application/json', 'X-Karaoke': '1' }},
                      body: JSON.stringify({{}})
                    }});
                    const gd = await gr.json().catch(() => ({{}}));
                    if (gr.ok) {{
                      st.textContent = '⏳ Gestartet (beim ersten Mal lädt Whisper-Modell ~500 MB) …';
                      watchJobStatus();
                    }} else {{
                      st.textContent = 'Fehler: ' + (gd.detail || gr.status);
                    }}
                  }};
                  document.getElementById('sk-force-ai-lyrics-btn').onclick = async () => {{
                    const st = document.getElementById('sk-status');
                    st.textContent = 'Reine KI-Texterkennung (ohne LRCLIB) wird gestartet …';
                    const gr = await fetch(PREFIX + '/karaoke/tracks/' + encodeURIComponent(vid) + '/lyrics/generate', {{
                      method: 'POST', credentials: 'same-origin',
                      headers: {{ 'Content-Type': 'application/json', 'X-Karaoke': '1' }},
                      body: JSON.stringify({{ force_ai: true }})
                    }});
                    const gd = await gr.json().catch(() => ({{}}));
                    if (gr.ok) {{
                      st.textContent = '⏳ KI-Texterkennung (ohne LRCLIB) gestartet …';
                      watchJobStatus();
                    }} else {{
                      st.textContent = 'Fehler: ' + (gd.detail || gr.status);
                    }}
                  }};
                  document.getElementById('sk-lyrics-form').onsubmit = async fe => {{
                    fe.preventDefault();
                    const st = document.getElementById('sk-status');
                    const txt = String(new FormData(fe.target).get('lrc') || '');
                    const sr = await fetch(PREFIX + '/karaoke/tracks/' + encodeURIComponent(vid) + '/lyrics', {{
                      method: 'POST', credentials: 'same-origin',
                      headers: {{ 'Content-Type': 'application/json', 'X-Karaoke': '1' }},
                      body: JSON.stringify({{ lrc: txt }})
                    }});
                    const sd = await sr.json().catch(() => ({{}}));
                    st.textContent = sr.ok ? (`✅ Songtext gespeichert (${{sd.count}} Zeilen).`) : ('Fehler: ' + (sd.detail || sr.status));
                  }};
                }}
                renderMeta();
              }});
            }})();
            </script>'''
        if tab == 'shorts':
            forms = []
            for short in listed_videos:
                options = ''.join(f'<option value="{v["id"]}" {"selected" if short["related_video_id"] == v["id"] else ""}>{escape(v["title"])}{" (privat)" if v["visibility"] != "public" else ""}</option>' for v in videos if not v['is_short'])
                forms.append(f'<form method="post" action="{PREFIX}/studio/shorts/{short["id"]}/related"><label>{escape(short["title"])} – verknüpftes Video<select name="video_id"><option value="">Keine Verknüpfung</option>{options}</select></label><button>Verknüpfung speichern</button></form>')
            body += '<section class="card"><h2>Videos mit Shorts verknüpfen</h2><p>Nur öffentliche Videos erscheinen für Zuschauer im Short.</p>' + (''.join(forms) or '<p>Keine Shorts auf dieser Seite.</p>') + '</section>'

    elif tab == 'moderators':
        if channel['access_role'] not in {'owner', 'admin'}:
            body = '<section class="card"><h2>🛡️ Moderatoren</h2><p>Nur der Kanalinhaber oder Kanal-Admins können Moderatoren hinzufügen oder entfernen.</p></section>'
        else:
            with database() as db:
                body = _render_moderators_manager(
                    db,
                    channel,
                    return_url=f'{PREFIX}/studio?tab=moderators',
                    notice=notice,
                    error=error,
                    is_profile=False,
                )
    elif tab == 'music':
        music_studio_card = f'''<section class="card" style="margin-bottom:16px;border-color:#2563eb44">
            <div style="display:flex;justify-content:space-between;align-items:center;gap:12px;flex-wrap:wrap">
              <div>
                <h2 style="margin:0 0 6px">🎹 Artist Music Studio (Lyric-Videos &amp; Stem-Trennung)</h2>
                <p style="margin:0">Trenne Instrumental &amp; Gesang per KI, synchronisiere Songtexte im Takt oder per Whisper, prüfe LUFS/Peak und rendere 16:9-Lyric-Videos, Karaoke-Versionen oder 9:16-Shorts direkt für deinen Kanal.</p>
              </div>
              <a class="button" href="{PREFIX}/studio/music-studio">🎹 Music Studio öffnen</a>
            </div>
        </section>'''
        if artist_link:
            artist_id = int(artist_link['artist_id'])
            try:
                public_tracks = linked_music_profile(artist_id)['tracks']
                public_rows = ''.join(
                    f'<tr><td>{escape(str(track.get("title", "")))}</td><td>{escape(str(track.get("album_title") or "Single"))}</td><td>Veröffentlicht</td><td>{"Vorhanden" if track.get("has_music_video") else "–"}</td></tr>'
                    for track in public_tracks
                )
                public_notice = 'Öffentliche Veröffentlichungen werden angezeigt; für weitere Titel und Bearbeitung ist die Music-Anmeldung erforderlich.'
            except HTTPException as exc:
                public_tracks = []
                public_rows = ''
                public_notice = str(exc.detail)
            fallback_json = json.dumps(public_tracks, ensure_ascii=True).replace('<', '\\u003c')
            body = music_studio_card + f'''<style>.music-release-grid{{display:grid;grid-template-columns:repeat(auto-fill,minmax(150px,1fr));gap:14px}}.music-release-tile{{display:grid!important;align-content:start;gap:7px;text-align:left!important;border-radius:12px!important;padding:10px!important;min-width:0}}.music-release-tile img{{width:100%;aspect-ratio:1;object-fit:cover;border-radius:8px;background:#dce3ee}}.music-release-tile strong,.music-track-choice strong{{overflow-wrap:anywhere}}.music-release-tile small,.music-track-choice small{{display:block;color:#64748b}}.music-track-choice{{display:grid!important;text-align:left!important;width:100%;margin-bottom:8px;border-radius:8px!important}}</style><section class="card" id="music-studio" data-artist-id="{artist_id}" data-music-base="{escape(music_public_url(), quote=True)}"><h2>Musik-Releases</h2><p>Für die Verwaltung ist zusätzlich eine Anmeldung mit einem berechtigten SAL-Music-Konto erforderlich. Künstleränderungen benötigen eine Freigabe.</p>
            <p><a class="button" href="/SALMusic/artists/{artist_id}/manage#uploads">In SAL Music verwalten</a></p><p data-music-status role="status">{escape(public_notice)}</p>
            <div data-release-categories></div><script type="application/json" id="music-public-data">{fallback_json}</script>
            <dialog id="music-release-dialog" aria-labelledby="music-release-title"><div class="dialog-head"><strong id="music-release-title"></strong><button type="button" data-release-close aria-label="Schließen">&#10005;</button></div><div class="dialog-content" data-release-tracks></div></dialog>
            <dialog id="music-track-dialog" aria-labelledby="music-track-title"><div class="dialog-head"><strong id="music-track-title"></strong><button type="button" data-track-close aria-label="Schließen">&#10005;</button></div><div class="dialog-content"><p data-track-status role="status"></p><div data-music-forms hidden>
            <form data-music-link><h3>Video aus diesem Kanal verknüpfen</h3><input type="hidden" name="csrf_token"><input type="hidden" name="track_id"><label>Öffentliches Video<select name="video_id"></select></label><button>Verknüpfung speichern</button></form>
            <form data-music-upload enctype="multipart/form-data"><h3>Musikvideo hochladen</h3><input type="hidden" name="csrf_token"><input type="hidden" name="track_id"><label>Video (MP4/WebM, max. 24 GiB)<input type="file" name="video" accept=".mp4,.webm,video/mp4,video/webm" required></label><progress max="100" value="0" hidden></progress><button>Hochladen</button></form></div><a href="{escape(music_public_url(), quote=True)}/login" data-music-login hidden>Bei SAL Music anmelden</a></div></dialog>
            <noscript><table><tbody>{public_rows}</tbody></table>JavaScript erforderlich.</noscript></section><script src="{PREFIX}/music-studio.js" defer></script>'''
        else:
            body = music_studio_card + '<section class="card"><h2>Musik-Releases</h2><p>Für diesen Kanal ist noch kein SAL-Music-Artist-Profil verknüpft. Die Zuordnung erfolgt im Admin CP unter „Channel Verwaltung“.</p></section>'
    else:
        with database() as db:
            podcasts = db.execute('SELECT p.*, (SELECT count(*) FROM podcast_episodes e WHERE e.podcast_id=p.id) AS episode_count FROM podcasts p WHERE channel_id=? ORDER BY id DESC', (channel['id'],)).fetchall()
        rows = ''.join(f'<tr><td><a href="{PREFIX}/studio/podcasts/{p["id"]}"><strong>{escape(p["title"])}</strong></a><p>{escape(p["description"][:150])}</p></td><td>{"öffentlich" if p["visibility"] == "public" else "Privat"}</td><td>{p["episode_count"]}</td></tr>' for p in podcasts)
        body = f'<section class="card"><h2>Meine Podcasts</h2><a class="button" href="{PREFIX}/studio/podcasts/new" data-podcast-create>Podcast erstellen</a><div class="studio-table-wrap"><table class="studio-table"><thead><tr><th>Podcast</th><th>Sichtbarkeit</th><th>Folgen</th></tr></thead><tbody>{rows or "<tr><td colspan=3>Noch keine Podcasts vorhanden.</td></tr>"}</tbody></table></div></section>'
    team_links = (
        f'<a class="button" href="{PREFIX}/channels/{channel["id"]}/team">👥 Team verwalten</a> '
        f'<a class="button" href="{PREFIX}/channels/{channel["id"]}/comments">Kommentare moderieren</a>'
        if channel['access_role'] in {'owner', 'admin'}
        else (
            f'<a class="button" href="{PREFIX}/channels/{channel["id"]}/comments">Kommentare moderieren</a>'
            if channel['access_role'] == 'moderator' else ''
        )
    )
    upload_btn = '<button type="button" id="studio-open-upload">Video hochladen</button>' if channel['access_role'] in {'owner', 'admin', 'uploader'} else ''
    studio_intro = f'''<section class="studio-intro"><div><span class="studio-kicker">SAL VIDEOS STUDIO</span><h2>{escape(channel['title'])}</h2><p>Verwalte Videos, Auftritt, Trailer und alle Einstellungen deines Kanals an einem Ort.</p></div><div class="studio-intro-actions"><a class="button" href="{PREFIX}/@{escape(channel['name'], quote=True)}">Kanal ansehen</a>{team_links}{upload_btn}</div></section>'''
    return page('Kanalverwaltung', studio_intro + studio_tabs(tab) + body, user['username'])

@app.post('/studio/shorts/{short_id}/related')
def set_short_related_video(short_id: str, request: Request, video_id: str = Form('')):
    short = video_access(short_id, request, owner=True)
    if not short['is_short']:
        raise HTTPException(422, 'Nur Shorts können ein Video verknüpfen.')
    with database() as db:
        if video_id and not db.execute('SELECT 1 FROM videos WHERE id=? AND channel_id=? AND is_short=0', (video_id, short['channel_id'])).fetchone():
            raise HTTPException(422, 'Bitte ein normales Video dieses Kanals auswählen.')
        db.execute('UPDATE videos SET related_video_id=? WHERE id=?', (video_id, short_id))
    return RedirectResponse(PREFIX + '/studio?tab=shorts', status_code=303)


def content_channel(request):
    user = current(request)
    if not user:
        raise HTTPException(401, 'Bitte anmelden.')
    channel = active_channel(request, user)
    require_channel_role(channel, {'owner', 'admin', 'manager'})
    return user, channel


@app.get('/studio/posts/new')
def new_post(request: Request):
    user, channel = content_channel(request)
    body = f'<section class="card"><h2>Beitrag erstellen</h2><form method="post" action="{PREFIX}/studio/posts"><label>Beitrag<textarea name="body" maxlength="5000" rows="8" required></textarea></label><button>Veröffentlichen</button></form></section>'
    return page('Beitrag erstellen', body, user['username'])


@app.post('/studio/posts')
def create_post(request: Request, body: str = Form(...)):
    user, channel = content_channel(request)
    if not 1 <= len(body.strip()) <= 5000:
        raise HTTPException(422, 'Bitte einen Beitrag mit höchstens 5000 Zeichen eingeben.')
    with database() as db:
        db.execute('INSERT INTO channel_posts(channel_id,body) VALUES (?,?)', (channel['id'], body.strip()))
    return RedirectResponse(PREFIX + '/@' + channel['name'] + '?view=posts', status_code=303)


def podcast_form(request, podcast_id=None):
    user, channel = content_channel(request)
    with database() as db:
        podcast = db.execute('SELECT * FROM podcasts WHERE id=? AND channel_id=?', (podcast_id, channel['id'])).fetchone() if podcast_id else None
        if podcast_id and not podcast:
            raise HTTPException(404)
        videos = db.execute('SELECT v.id,v.title,v.visibility,v.created_at,e.position FROM videos v LEFT JOIN podcast_episodes e ON e.video_id=v.id AND e.podcast_id=? WHERE v.channel_id=? AND v.is_short=0 ORDER BY e.position IS NULL,e.position,v.created_at DESC', (podcast_id or 0,channel['id'])).fetchall()
        selected = {row['video_id'] for row in db.execute('SELECT video_id FROM podcast_episodes WHERE podcast_id=?', (podcast_id,))} if podcast else set()
    choices = ''.join(f'<label draggable="true" data-order-item data-title="{escape(v["title"], quote=True)}" data-date="{escape(v["created_at"], quote=True)}"><input type="checkbox" name="videos" value="{v["id"]}" {"checked" if v["id"] in selected else ""} style="width:auto"> {escape(v["title"])} ({"öffentlich" if v["visibility"] == "public" else "privat"})</label>' for v in videos)
    title = escape(podcast['title'], quote=True) if podcast else ''
    description = escape(podcast['description']) if podcast else ''
    public = 'selected' if podcast and podcast['visibility'] == 'public' else ''
    add_top = 'selected' if podcast and podcast['add_position'] == 'top' else ''
    action = f'{PREFIX}/studio/podcasts/{podcast_id}' if podcast else f'{PREFIX}/studio/podcasts'
    body = f'<section class="card"><h2>{"Podcast bearbeiten" if podcast else "Podcast erstellen"}</h2><form method="post" action="{action}"><label>Titel<input name="title" maxlength="100" value="{title}" required></label><label>Beschreibung<textarea name="description" maxlength="5000" rows="6">{description}</textarea></label><label>Sichtbarkeit<select name="visibility"><option value="private">Privat</option><option value="public" {public}>öffentlich</option></select></label><label>Neue Folgen einf&#252;gen<select name="add_position"><option value="bottom">Unten</option><option value="top" {add_top}>Oben</option></select></label><fieldset data-order-list><legend>Folgen aus deinen Videos (verschiebbar)</legend>{choices or "Noch keine Videos vorhanden. Lade zuerst ein Video hoch."}</fieldset><label>Podcast-Cover (JPG, PNG oder WebP)<input type="file" data-podcast-cover accept="image/jpeg,image/png,image/webp"></label><label>Neue Folgen hochladen (MP4 oder WebM)<input type="file" data-podcast-files accept="video/mp4,video/webm" multiple></label><label>YouTube-Podcast-Playlist<input type="url" data-podcast-youtube placeholder="https://www.youtube.com/playlist?list=..."></label><label><input type="checkbox" data-podcast-youtube-info style="width:auto" checked> Podcast-Titel und Beschreibung von YouTube &#252;bernehmen</label><p data-podcast-progress role="status"></p><button>Speichern</button></form></section>'
    return page('Podcast', studio_tabs('podcasts') + body, user['username'])


@app.post('/studio/videos/bulk')
def bulk_videos(request: Request, action: str = Form(...), video_ids: list[str] = Form([]), playlist_id: int = Form(0), podcast_id: int = Form(0), tab: str = Form('videos'), page_num: int = Form(1), per_page: int = Form(10), show_podcast_episodes: int = Form(0)):
    user = current(request)
    if not user:
        raise HTTPException(401, 'Bitte anmelden.')
    channel = active_channel(request, user)
    require_channel_role(channel, {'owner', 'admin', 'uploader'})
    allowed_actions = {'public', 'private', 'playlist', 'podcast', 'delete'}
    if tab != 'livestreams':
        allowed_actions.update({'to_shorts', 'to_videos'})
    if action not in allowed_actions or tab not in {'videos','shorts','livestreams'} or not 1 <= len(video_ids) <= 50 or len(video_ids) != len(set(video_ids)) or any(not re.fullmatch(r'[a-f0-9]{32}', item) for item in video_ids):
        raise HTTPException(422, 'Bitte mindestens ein Video auf dieser Seite ausw\u00e4hlen.')
    if per_page not in {10,20,30,40,50}:
        raise HTTPException(422)
    placeholders = ','.join('?' for _ in video_ids)
    files = []
    with database() as db:
        db.execute('BEGIN IMMEDIATE')
        rows = db.execute(f'SELECT id,filename,cloud_item_id FROM videos WHERE channel_id=? AND is_short=? AND is_livestream_recording=? AND id IN ({placeholders})',
                          (channel['id'], int(tab == 'shorts'), int(tab == 'livestreams'), *video_ids)).fetchall()
        if len(rows) != len(video_ids):
            raise HTTPException(404, 'Ein Video geh\u00f6rt nicht zu diesem Kanal oder ist nicht mehr vorhanden.')
        if action in {'public','private'}:
            from modules.channel_club import check_publication
            check_publication(db, video_ids, action)
            db.execute(f"UPDATE videos SET published_at=CASE WHEN ?='public' AND published_at IS NULL THEN CURRENT_TIMESTAMP ELSE published_at END,visibility=? WHERE channel_id=? AND id IN ({placeholders})", (action, action, channel['id'], *video_ids))
        elif action == 'to_shorts':
            db.execute(f'UPDATE videos SET is_short=1 WHERE channel_id=? AND id IN ({placeholders})', (channel['id'], *video_ids))
            db.execute(f'DELETE FROM podcast_episodes WHERE video_id IN ({placeholders})', video_ids)
        elif action == 'to_videos':
            db.execute(f'UPDATE videos SET is_short=0, related_video_id="" WHERE channel_id=? AND id IN ({placeholders})', (channel['id'], *video_ids))
        elif action == 'podcast':
            podcast = db.execute('SELECT * FROM podcasts WHERE id=? AND channel_id=?', (podcast_id, channel['id'])).fetchone()
            if not podcast:
                raise HTTPException(404, 'Bitte einen Podcast dieses Kanals ausw\u00e4hlen.')
            db.execute(f'UPDATE videos SET is_short=0, related_video_id="" WHERE channel_id=? AND id IN ({placeholders})', (channel['id'], *video_ids))
            for vid in video_ids:
                db.execute("INSERT OR IGNORE INTO podcast_episodes(podcast_id,video_id,position) SELECT ?,?,CASE WHEN ?='top' THEN COALESCE(MIN(position),0)-1 ELSE COALESCE(MAX(position),-1)+1 END FROM podcast_episodes WHERE podcast_id=?", (podcast_id, vid, podcast['add_position'], podcast_id))
        elif action == 'playlist':
            playlist = db.execute('SELECT * FROM playlists WHERE id=? AND channel_id=?', (playlist_id,channel['id'])).fetchone()
            if not playlist:
                raise HTTPException(404, 'Bitte eine Playlist dieses Kanals ausw\u00e4hlen.')
            for vid in video_ids:
                db.execute("INSERT OR IGNORE INTO playlist_videos(playlist_id,video_id,position) SELECT ?,?,CASE WHEN ?='top' THEN COALESCE(MIN(position),0)-1 ELSE COALESCE(MAX(position),-1)+1 END FROM playlist_videos WHERE playlist_id=?", (playlist_id,vid,playlist['add_position'],playlist_id))
        else:
            if any(row['cloud_item_id'] for row in rows):
                raise HTTPException(409, 'Cloud-verkn\u00fcpfte Videos k\u00f6nnen noch nicht gel\u00f6scht werden. Bitte Auswahl anpassen.')
            db.execute(f'DELETE FROM comment_reactions WHERE comment_id IN (SELECT id FROM video_comments WHERE video_id IN ({placeholders}))', video_ids)
            for table, field in [('video_comments','video_id'),('video_reactions','video_id'),('video_views','video_id'),('content_reports','video_id'),('playlist_videos','video_id'),('podcast_episodes','video_id')]:
                db.execute(f'DELETE FROM {table} WHERE {field} IN ({placeholders})', video_ids)
            db.execute(f'UPDATE channels SET trailer_video_id="" WHERE trailer_video_id IN ({placeholders})', video_ids)
            db.execute(f'DELETE FROM videos WHERE channel_id=? AND id IN ({placeholders})', (channel['id'], *video_ids))
            files = [dict(row) for row in rows]
    for row in files:
        vid = row['id']
        if re.fullmatch(re.escape(vid) + r'\.(mp4|webm)', row['filename']):
            (DATA / 'videos' / row['filename']).unlink(missing_ok=True)
        folder = DATA / 'images'
        if folder.exists():
            for image in folder.glob(vid + '-*.*'):
                if re.fullmatch(re.escape(vid) + r'-(?:[0-2]|[a-f0-9]{32})\.(?:jpg|webp)', image.name):
                    image.unlink(missing_ok=True)
    from modules.cache_layer import invalidate_feed_cache, invalidate_media_meta
    invalidate_feed_cache()
    for row in files:
        invalidate_media_meta(video_id=row['id'])
    if action == 'public':
        for vid in video_ids:
            _notify_video_published_mail(request, vid)
    extra = f'&show_podcast_episodes={1 if show_podcast_episodes else 0}' if tab == 'videos' and show_podcast_episodes else ''
    return RedirectResponse(f'{PREFIX}/studio?tab={tab}&per_page={per_page}&page_num={max(1,page_num)}{extra}', status_code=303)


@app.get('/video-bulk.js')
def video_bulk_script():
    return FileResponse(Path(__file__).with_name('video-bulk.js'), media_type='application/javascript', headers={'Cache-Control': 'no-cache'})


@app.get('/studio/podcasts/new')
def new_podcast(request: Request):
    return podcast_form(request)


@app.get('/studio/podcasts/{podcast_id}')
def edit_podcast(podcast_id: int, request: Request):
    return podcast_form(request, podcast_id)


from modules.podcasts import install_podcasts
install_podcasts(app, database, current, content_channel, channel_role, page, DATA, PREFIX)

@app.post('/studio/trailer')
def set_trailer(request: Request, video_id: str = Form('')):
    user = current(request)
    if not user: raise HTTPException(401)
    channel = active_channel(request, user)
    if not channel: raise HTTPException(404)
    with database() as db:
        if video_id and not db.execute('SELECT 1 FROM videos WHERE id=? AND channel_id=? AND visibility=?', (video_id, channel['id'], 'public')).fetchone():
            raise HTTPException(422, 'Bitte ein öffentliches Video dieses Kanals auswählen.')
        db.execute('UPDATE channels SET trailer_video_id=? WHERE id=? AND user_id=?', (video_id, channel['id'], channel['user_id']))
    return RedirectResponse(PREFIX + '/studio?tab=channel', status_code=303)

@app.post('/studio/about')
def set_about(request: Request, about: str = Form('')):
    user = current(request)
    if not user: raise HTTPException(401)
    if len(about) > 10000: raise HTTPException(422)
    channel = active_channel(request, user)
    if not channel: raise HTTPException(404)
    with database() as db:
        db.execute('UPDATE channels SET about=? WHERE id=? AND user_id=?', (about.strip(), channel['id'], channel['user_id']))
    return RedirectResponse(PREFIX + '/studio?tab=about', status_code=303)

@app.post('/studio/links')
def add_channel_link(request: Request, title: str = Form(...), url: str = Form(...), show_title: bool = Form(False)):
    user = current(request)
    if not user: raise HTTPException(401)
    title, url = title.strip(), url.strip()
    try:
        parts = urlsplit(url)
        if not 1 <= len(title) <= 60 or len(url) > 500 or parts.scheme not in {'http','https'} or not parts.hostname or parts.username or parts.password:
            raise ValueError()
    except ValueError:
        raise HTTPException(422, 'Bitte eine gültige Webadresse eingeben.')
    channel = active_channel(request, user)
    if not channel: raise HTTPException(404)
    with database() as db:
        db.execute('INSERT INTO channel_links(channel_id,title,url,show_title) VALUES (?,?,?,?)', (channel['id'], title, url, int(show_title)))
    return RedirectResponse(PREFIX + '/studio?tab=social', status_code=303)

@app.post('/studio/links/{link_id}/display')
def update_channel_link_display(link_id: int, request: Request, show_title: bool = Form(False)):
    user = current(request)
    if not user: raise HTTPException(401)
    channel = active_channel(request, user)
    if not channel: raise HTTPException(404)
    with database() as db:
        if not db.execute('UPDATE channel_links SET show_title=? WHERE id=? AND channel_id=?', (int(show_title), link_id, channel['id'])).rowcount:
            raise HTTPException(404)
    return RedirectResponse(PREFIX + '/studio?tab=social', status_code=303)

@app.post('/studio/links/{link_id}/delete')
def delete_channel_link(link_id: int, request: Request):
    user = current(request)
    if not user: raise HTTPException(401)
    channel = active_channel(request, user)
    if not channel: raise HTTPException(404)
    with database() as db:
        if not db.execute('DELETE FROM channel_links WHERE id=? AND channel_id=?', (link_id, channel['id'])).rowcount:
            raise HTTPException(404)
    return RedirectResponse(PREFIX + '/studio?tab=social', status_code=303)

@app.post('/my')
def update_channel(
    request: Request,
    title: str = Form(...),
    description: str = Form(''),
    linkstack_url: str = Form(''),
    paypal_donate_url: str = Form(''),
    paypal_donate_label: str = Form(''),
    handle: str = Form(''),
    channel_type: str = Form('auto'),
    display_badge: str = Form('inherit'),
):
    user = current(request)
    if not user:
        raise HTTPException(401)
    clean_linkstack = (linkstack_url or '').strip()
    if clean_linkstack:
        parts = urlsplit(clean_linkstack)
        if parts.scheme not in {'http', 'https'} or not parts.netloc or len(clean_linkstack) > 500:
            raise HTTPException(422, 'Bitte eine gültige LinkStack-Adresse (https://...) eingeben.')
    try:
        clean_paypal_donate = _sanitize_paypal_donate_url(paypal_donate_url)
    except ValueError as exc:
        raise HTTPException(422, str(exc))
    clean_paypal_label = (paypal_donate_label or '').strip()[:40]
    clean_handle = (handle or '').strip().lstrip('@')
    if clean_handle and not re.fullmatch(r'[A-Za-z0-9_-]{3,40}', clean_handle):
        raise HTTPException(422, 'Die Kanal-Adresse (@Handle) muss 3–40 Zeichen lang sein (Buchstaben, Zahlen, _ oder -).')
    if not 1 <= len(title.strip()) <= 100 or len(description) > 4000:
        raise HTTPException(422)
    from modules.account_security import ensure_account_security_tables, get_user_unlocked_badges, normalize_channel_type
    clean_type = normalize_channel_type(channel_type)
    badge_val = (display_badge or 'inherit').strip()
    with database() as db:
        ensure_account_security_tables(db)
        selected = active_channel(request, user)
        final_handle = clean_handle or selected['name']
        if db.execute('SELECT 1 FROM channels WHERE LOWER(name)=LOWER(?) AND id<>?', (final_handle, selected['id'])).fetchone():
            raise HTTPException(409, f'Die Kanal-Adresse @{final_handle} ist bereits vergeben.')
        db.execute(
            'UPDATE channels SET name=?,title=?,description=?,linkstack_url=?,paypal_donate_url=?,paypal_donate_label=?,channel_type=? WHERE id=? AND user_id=?',
            (final_handle, title.strip(), description, clean_linkstack, clean_paypal_donate, clean_paypal_label, clean_type, selected['id'], selected['user_id']),
        )
        unlocked_keys = {b['key'] for b in get_user_unlocked_badges(db, int(selected['user_id']), channel_id=int(selected['id']))}
        if badge_val not in {'inherit', 'auto', 'none'} and badge_val not in unlocked_keys:
            badge_val = 'inherit'
        db.execute('UPDATE channels SET display_badge=? WHERE id=? AND user_id=?', (badge_val, selected['id'], selected['user_id']))
    from modules.cache_layer import invalidate_feed_cache
    invalidate_feed_cache()
    return RedirectResponse(PREFIX + '/studio?tab=channel', status_code=303)


@app.post('/channels/{channel_id}/follow')
def toggle_channel_follow(channel_id: int, request: Request, back: str = Form('')):
    user = current(request)
    if not user:
        if 'application/json' in (request.headers.get('accept') or ''):
            raise HTTPException(401, 'Bitte zuerst anmelden.')
        return RedirectResponse(PREFIX + '/login', status_code=303)
    with database() as db:
        ch = db.execute('SELECT id, user_id, name, title, follower_boost FROM channels WHERE id=?', (channel_id,)).fetchone()
        if not ch:
            raise HTTPException(404, 'Kanal nicht gefunden.')
        if int(ch['user_id']) == int(user['id']):
            raise HTTPException(400, 'Du kannst deinem eigenen Kanal nicht selbst folgen.')
        exists = db.execute('SELECT 1 FROM channel_followers WHERE channel_id=? AND user_id=?', (channel_id, user['id'])).fetchone()
        if exists:
            db.execute('DELETE FROM channel_followers WHERE channel_id=? AND user_id=?', (channel_id, user['id']))
            following = False
        else:
            db.execute('INSERT OR IGNORE INTO channel_followers (channel_id, user_id) VALUES (?, ?)', (channel_id, user['id']))
            following = True
        total_followers = int(db.execute('SELECT count(*) FROM channel_followers WHERE channel_id=?', (channel_id,)).fetchone()[0]) + int(ch['follower_boost'] or 0)
        base_url = ''
        if following:
            from modules.mail_service import resolve_public_base_url
            base_url = resolve_public_base_url(request, db, PREFIX)
    if following:
        from modules.mail_service import dispatch_mail_event_async
        dispatch_mail_event_async(
            database,
            'new_subscriber',
            channel_id=int(channel_id),
            exclude_user_id=int(user['id']),
            context={
                'channel_title': ch['title'],
                'actor': user['username'],
                'action_label': 'folgt',
                'rel_url': f'/@{ch["name"]}',
            },
            base_url=base_url,
        )
    if 'application/json' in (request.headers.get('accept') or ''):
        return JSONResponse({'ok': True, 'following': following, 'followers': total_followers})
    target = back if (back or '').startswith(PREFIX + '/') else (PREFIX + '/@' + ch['name'])
    return RedirectResponse(target, status_code=303)

@app.get('/channels')
def manage_channels(request: Request):
    user = current(request)
    if not user:
        return RedirectResponse(PREFIX + '/login', status_code=303)
    selected = active_channel(request, user)
    with database() as db:
        channels = db.execute('''SELECT c.* FROM channels c LEFT JOIN channel_members m ON m.channel_id=c.id AND m.user_id=?
                                 WHERE c.user_id=? OR m.user_id=? ORDER BY c.id''', (user['id'], user['id'], user['id'])).fetchall()
    items = ''.join(f'<form method="post" action="{PREFIX}/channels/{c["id"]}/select"><button>{escape(c["title"])} (@{escape(c["name"])}){" ✓" if selected and c["id"] == selected["id"] else ""}</button></form>' for c in channels)
    return page('Kanal wechseln', f'<div class="card">{items}<h2>Neuen Kanal erstellen</h2><form method="post" action="{PREFIX}/channels"><label>Kanalname (a–z, 0–9, - und _)<input name="name" required pattern="[A-Za-z0-9_-]{{3,40}}" maxlength="40"></label><label>Anzeigename<input name="title" required maxlength="100"></label><button>Kanal erstellen</button></form></div>', user['username'])

@app.get('/channels/manage')
def channels_management(request: Request, notice: str = ''):
    if request.query_params.get('sal_connect') == 'linked':
        notice = 'Von SAL Connect zurückgekehrt. Den aktuellen Verknüpfungsstatus kannst du beim jeweiligen Kanal öffnen.'
    user = current(request)
    if not user:
        return RedirectResponse(PREFIX + '/login', status_code=303)
    with database() as db:
        channels = db.execute('SELECT c.*, (SELECT count(*) FROM videos v WHERE v.channel_id=c.id) AS video_count FROM channels c WHERE c.user_id=? ORDER BY c.id', (user['id'],)).fetchall()
    rows = []
    for c in channels:
        choices = ''.join(f'<option value="{key}"{" selected" if key == c["channel_visibility"] else ""}>{label}</option>'
                          for key, label in CHANNEL_VISIBILITY.items())
        rows.append(f'''<tr><td><strong>{escape(c['title'])}</strong><br>@{escape(c['name'])}</td><td>{c['video_count']}</td>
          <td><form method="post" action="{PREFIX}/channels/{c['id']}/visibility">
            <select name="visibility" aria-label="Sichtbarkeit für {escape(c['title'], quote=True)}">{choices}</select>
            <button type="submit">Speichern</button></form></td>
          <td><a class="button" href="{PREFIX}/channels/{c['id']}/team">Team verwalten</a>
          <a class="button" data-no-spa href="{PREFIX}/karaoke/host/{c['id']}">Karaoke</a>
          <a class="button" href="{escape(os.environ.get('SAL_CONNECT_PUBLIC_URL','https://sal-sys.de/SALChat/connect').rstrip('/') + '?' + urlencode({'platform':'video','external_id':c['id']}), quote=True)}" rel="noopener noreferrer">Fanpage verknüpfen / verwalten</a>
          <form method="post" action="{PREFIX}/channels/{c['id']}/delete" onsubmit="return confirm('Diesen Kanal samt Videos und Playlists endgültig löschen?')"><button type="submit">Kanal löschen</button></form></td></tr>''')
    body = f'''<div class="card">{f'<p role="status">{escape(notice)}</p>' if notice else ''}<p>Nicht gelistete Kanäle sind nur per Link erreichbar. „Nur ich“ sperrt auch den Direktzugriff für andere.</p><div style="overflow:auto"><table><thead><tr><th>Kanal</th><th>Videos</th><th>Sichtbarkeit</th><th>Aktion</th></tr></thead><tbody>{''.join(rows)}</tbody></table></div><p><a class="button" href="{PREFIX}/channels">Kanal erstellen</a></p></div>'''
    return page('Kanäle verwalten', body, user['username'])


@app.post('/channels/{channel_id}/visibility')
def save_channel_visibility(channel_id: int, request: Request, visibility: str = Form(...)):
    user = current(request)
    if not user:
        raise HTTPException(403)
    if visibility not in CHANNEL_VISIBILITY:
        raise HTTPException(422, 'Unbekannte Sichtbarkeit.')
    if visibility == 'private' and f'video-{channel_id}' in live_ready_paths():
        raise HTTPException(409, 'Beende zuerst den laufenden Stream, bevor du den Kanal auf „Nur ich“ stellst.')
    with database() as db:
        result = db.execute('UPDATE channels SET channel_visibility=? WHERE id=? AND user_id=?',
                            (visibility, channel_id, user['id']))
        if not result.rowcount:
            raise HTTPException(404)
    from modules.cache_layer import invalidate_all_caches
    invalidate_all_caches()
    return RedirectResponse(PREFIX + '/channels/manage?notice=' + quote('Sichtbarkeit gespeichert.'), status_code=303)

TEAM_ROLE_INFO = {
    'owner': {
        'label': 'Inhaber',
        'short': 'Eigentümer des Kanals',
        'rights': 'Wem der Kanal gehört · Volle Rechte inkl. Team, Live-Studio, Monetarisierung & Kanal löschen',
        'bg': '#ffedd5',
        'fg': '#9a3412',
        'border': '#fdba74',
        'order': 0,
    },
    'admin': {
        'label': 'Admin',
        'short': 'Volle Rechte',
        'rights': 'Volle Rechte: Kanal, Team, Videos, Einstellungen, Live-Studio & Monetarisierung verwalten',
        'bg': '#ffe4e6',
        'fg': '#9f1239',
        'border': '#fda4af',
        'order': 1,
    },
    'manager': {
        'label': 'Verwalter',
        'short': 'Einstellungen & Design',
        'rights': 'Kanal-Einstellungen, Design, Links, Startseite, Playlists, Podcasts & Beiträge anpassen',
        'bg': '#dbeafe',
        'fg': '#1e40af',
        'border': '#93c5fd',
        'order': 2,
    },
    'uploader': {
        'label': 'Uploader',
        'short': 'Nur Videos hochladen',
        'rights': 'Nur Videos & Shorts hochladen sowie Kanal-Videos bearbeiten',
        'bg': '#d1fae5',
        'fg': '#065f46',
        'border': '#6ee7b7',
        'order': 3,
    },
    'moderator': {
        'label': 'Moderator',
        'short': 'Kommentare & Live-Chat',
        'rights': 'Kommentare & Live-Chat moderieren',
        'bg': '#ede9fe',
        'fg': '#5b21b6',
        'border': '#c4b5fd',
        'order': 4,
    },
}
ASSIGNABLE_TEAM_ROLES = ('admin', 'manager', 'uploader', 'moderator')


def _team_user_avatar_meta(db, user_id: int, username: str, profile_channel_id=None) -> dict:
    ch = None
    if profile_channel_id:
        ch = db.execute('SELECT id, name, title, avatar FROM channels WHERE id=?', (int(profile_channel_id),)).fetchone()
    if not ch:
        ch = db.execute('SELECT id, name, title, avatar FROM channels WHERE user_id=? ORDER BY id ASC LIMIT 1', (int(user_id),)).fetchone()
    avatar_url = ''
    handle = username
    display_name = username
    if ch:
        handle = ch['name'] or username
        display_name = ch['title'] or username
        av = ch['avatar'] or ''
        if re.fullmatch(r'[a-f0-9]{32}\.(?:jpg|webp)', av) and (DATA / 'images' / av).is_file():
            avatar_url = f'{PREFIX}/channels/{ch["id"]}/avatar'
    initial = (display_name[:1] or username[:1] or '?').upper()
    return {'avatar_url': avatar_url, 'handle': handle, 'display_name': display_name, 'initial': initial}


def _render_team_avatar(meta: dict, size: int = 40) -> str:
    if meta.get('avatar_url'):
        return (
            f'<img src="{escape(meta["avatar_url"], quote=True)}" alt="" loading="lazy" '
            f'style="width:{size}px;height:{size}px;border-radius:50%;object-fit:cover;flex:0 0 {size}px;border:1px solid #e2e8f0;background:#f1f5f9">'
        )
    return (
        f'<span aria-hidden="true" style="width:{size}px;height:{size}px;border-radius:50%;flex:0 0 {size}px;'
        f'display:inline-grid;place-items:center;font-weight:800;font-size:{max(13, size // 2 - 3)}px;'
        f'background:linear-gradient(135deg,#0f172a,#334155);color:#fff">{escape(meta.get("initial") or "?")}</span>'
    )


def _render_team_role_pill(role_key: str) -> str:
    info = TEAM_ROLE_INFO.get(role_key) or TEAM_ROLE_INFO['uploader']
    return (
        f'<span style="display:inline-flex;align-items:center;gap:5px;padding:4px 10px;border-radius:999px;'
        f'font-size:12.5px;font-weight:700;background:{info["bg"]};color:{info["fg"]};border:1px solid {info["border"]};white-space:nowrap">'
        f'{escape(info["label"])}</span>'
    )


def _safe_mod_next_url(next_url: str, fallback: str) -> str:
    val = (next_url or '').strip()
    if val.startswith(PREFIX + '/studio') or val.startswith(PREFIX + '/account') or val.startswith(PREFIX + '/channels/'):
        return val
    return fallback


def _append_query_msg(url: str, key: str, msg: str) -> str:
    sep = '&' if '?' in url else '?'
    return f'{url}{sep}{key}={quote(msg)}'


def _render_moderators_manager(db, channel, return_url: str, notice: str = '', error: str = '', is_profile: bool = False) -> str:
    cid = int(channel['id'])
    raw_mods = db.execute(
        '''SELECT u.id, u.username, u.profile_channel_id
           FROM channel_members m
           JOIN users u ON u.id = m.user_id
           WHERE m.channel_id = ? AND m.role = 'moderator'
           ORDER BY LOWER(u.username) ASC''',
        (cid,),
    ).fetchall()
    mod_rows = []
    for m in raw_mods:
        meta = _team_user_avatar_meta(db, int(m['id']), m['username'], m['profile_channel_id'])
        mod_rows.append(
            f'''<tr>
                <td>
                    <div style="display:flex;align-items:center;gap:11px">
                        {_render_team_avatar(meta, 38)}
                        <div>
                            <div style="font-weight:700;color:#0f172a">{escape(meta['display_name'])} <span style="font-weight:500;color:#64748b;font-size:13px">@{escape(meta['handle'])}</span></div>
                            <div style="font-size:12px;color:#64748b">Konto: {escape(m['username'])}</div>
                        </div>
                    </div>
                </td>
                <td>{_render_team_role_pill('moderator')}</td>
                <td style="font-size:13px;color:#334155">Live-Chat moderieren (Sperren, Bannen, Nachrichten löschen) &amp; Kommentare moderieren</td>
                <td style="white-space:nowrap">
                    <form method="post" action="{PREFIX}/channels/{cid}/moderators/remove" onsubmit="return confirm('Moderator {escape(m['username'], quote=True)} wirklich entfernen?')" style="margin:0">
                        <input type="hidden" name="user_id" value="{int(m['id'])}">
                        <input type="hidden" name="next_url" value="{escape(return_url, quote=True)}">
                        <button type="submit" style="padding:6px 11px!important;font-size:12.5px!important;border-radius:8px!important;background:#dc2626!important;color:#fff!important;border:none!important">Entfernen</button>
                    </form>
                </td>
            </tr>'''
        )
    alert_html = ''
    if error:
        alert_html = f'<div role="alert" style="margin:0 0 14px;padding:11px 14px;border-radius:10px;background:#fef2f2;border:1px solid #fecaca;color:#991b1b;font-weight:600">⚠️ {escape(error)}</div>'
    elif notice:
        alert_html = f'<div role="status" style="margin:0 0 14px;padding:11px 14px;border-radius:10px;background:#ecfdf5;border:1px solid #86efac;color:#166534;font-weight:600">✅ {escape(notice)}</div>'

    heading = f'🛡️ Moderatoren für dein Profil (@{escape(channel["name"])})' if is_profile else f'🛡️ Moderatoren · {escape(channel["title"])}'
    subtitle = (
        'Moderatoren können in deinen Livestreams den Chat moderieren (Benutzer & Gäste sperren/bannen, Nachrichten löschen) sowie Kommentare verwalten.'
    )
    widget_id = f'mod-mgr-{cid}'
    return f'''
    <style>
      .mod-search-wrap{{position:relative;max-width:520px}}
      .mod-search-drop{{position:absolute;left:0;right:0;top:100%;z-index:40;margin-top:4px;background:#fff;border:1px solid #cbd5e1;border-radius:12px;box-shadow:0 12px 28px rgba(15,23,42,.14);max-height:290px;overflow-y:auto}}
      .mod-search-opt{{display:flex;align-items:center;gap:10px;width:100%;padding:9px 12px;border:none;border-bottom:1px solid #f1f5f9;background:#fff;text-align:left;cursor:pointer;color:#0f172a;margin:0;border-radius:0}}
      .mod-search-opt:last-child{{border-bottom:none}}
      .mod-search-opt:hover{{background:#f1f5f9}}
      .mod-chip{{display:inline-flex;align-items:center;gap:8px;margin-top:8px;padding:5px 10px 5px 5px;border-radius:999px;background:#ede9fe;border:1px solid #c4b5fd;color:#5b21b6;font-size:13px;font-weight:700}}
      .mod-chip button{{background:transparent!important;color:#5b21b6!important;border:none!important;padding:0 4px!important;margin:0!important;font-size:16px!important;cursor:pointer}}
      .mod-tbl-wrap{{overflow-x:auto;border:1px solid #e2e8f0;border-radius:12px;margin-top:14px}}
      .mod-tbl{{width:100%;border-collapse:collapse;min-width:660px;font-size:14px}}
      .mod-tbl th{{background:#f8fafc;color:#334155;font-size:12.5px;text-transform:uppercase;letter-spacing:.03em;text-align:left;padding:11px 13px;border-bottom:1px solid #e2e8f0}}
      .mod-tbl td{{padding:12px 13px;border-bottom:1px solid #f1f5f9;vertical-align:middle}}
      .mod-tbl tr:last-child td{{border-bottom:none}}
    </style>
    <div style="display:grid;gap:16px" id="{widget_id}">
      <section class="card">
        <div style="display:flex;justify-content:space-between;align-items:center;gap:12px;flex-wrap:wrap;margin-bottom:8px">
          <div>
            <h2 style="margin:0 0 4px">{heading}</h2>
            <p style="margin:0;color:#64748b;font-size:13.5px">{subtitle}</p>
          </div>
          <a class="button" href="{PREFIX}/channels/{cid}/team">👥 Komplettes Team verwalten</a>
        </div>
        {alert_html}
        <form method="post" action="{PREFIX}/channels/{cid}/moderators/add" autocomplete="off" style="margin-top:14px;padding:15px;border-radius:12px;background:#f8fafc;border:1px solid #e2e8f0">
          <input type="hidden" name="user_id" data-mod-uid value="">
          <input type="hidden" name="next_url" value="{escape(return_url, quote=True)}">
          <label style="font-weight:700;display:block;margin-bottom:6px">➕ Moderator per Benutzersuche hinzufügen</label>
          <div style="display:flex;gap:10px;align-items:flex-start;flex-wrap:wrap">
            <div class="mod-search-wrap" style="flex:1;min-width:240px">
              <input type="text" name="identifier" data-mod-search required maxlength="120" placeholder="Benutzername, @Handle oder E-Mail suchen …" autocomplete="off" style="margin:0">
              <div class="mod-search-drop" data-mod-drop hidden></div>
              <div class="mod-chip" data-mod-chip hidden></div>
            </div>
            <button type="submit" style="white-space:nowrap">🛡️ Als Moderator hinzufügen</button>
          </div>
        </form>
        <h3 style="margin:18px 0 6px">Aktive Moderatoren ({len(mod_rows)})</h3>
        <div class="mod-tbl-wrap">
          <table class="mod-tbl">
            <thead><tr><th>Benutzer</th><th>Rolle</th><th>Rechte</th><th>Aktion</th></tr></thead>
            <tbody>{''.join(mod_rows) or '<tr><td colspan="4" style="color:#64748b">Noch keine Moderatoren hinterlegt. Suche oben nach einem Benutzer oder ernenne Zuschauer direkt im Livestream-Chat.</td></tr>'}</tbody>
          </table>
        </div>
      </section>
    </div>
    <script>
    (() => {{
      const root = document.getElementById("{widget_id}");
      if (!root || root.dataset.bound) return;
      root.dataset.bound = "1";
      const searchUrl = "{PREFIX}/api/channels/{cid}/moderators/search";
      const input = root.querySelector("[data-mod-search]");
      const uidInp = root.querySelector("[data-mod-uid]");
      const drop = root.querySelector("[data-mod-drop]");
      const chip = root.querySelector("[data-mod-chip]");
      const esc = (s) => String(s || "").replace(/[&<>"']/g, (c) => ({{"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}}[c]));
      const avHtml = (u, sz) => u.avatar_url
        ? `<img src="${{esc(u.avatar_url)}}" alt="" style="width:${{sz}}px;height:${{sz}}px;border-radius:50%;object-fit:cover;flex:0 0 ${{sz}}px;border:1px solid #e2e8f0">`
        : `<span style="width:${{sz}}px;height:${{sz}}px;border-radius:50%;flex:0 0 ${{sz}}px;display:inline-grid;place-items:center;font-weight:800;font-size:12px;background:#0f172a;color:#fff">${{esc(u.initial || "?")}}</span>`;
      const clearSel = () => {{ uidInp.value = ""; chip.hidden = true; chip.innerHTML = ""; }};
      const pick = (u) => {{
        uidInp.value = String(u.id);
        input.value = u.username;
        drop.hidden = true;
        drop.innerHTML = "";
        chip.hidden = false;
        chip.innerHTML = `${{avHtml(u, 24)}}<span>${{esc(u.display_name)}} <small style="opacity:.8">(@${{esc(u.handle)}})</small></span><button type="button" aria-label="Auswahl entfernen">×</button>`;
        chip.querySelector("button").addEventListener("click", () => {{ input.value = ""; clearSel(); input.focus(); }});
      }};
      let timer = null, seq = 0;
      const run = async () => {{
        const q = (input.value || "").trim();
        if (!q) {{ drop.hidden = true; drop.innerHTML = ""; return; }}
        const cur = ++seq;
        try {{
          const res = await fetch(searchUrl + "?q=" + encodeURIComponent(q), {{ credentials: "same-origin" }});
          if (!res.ok || cur !== seq) return;
          const data = await res.json();
          const users = Array.isArray(data.users) ? data.users : [];
          if (!users.length) {{
            drop.innerHTML = '<div style="padding:10px 12px;color:#64748b;font-size:13px">Kein passender Benutzer gefunden.</div>';
          }} else {{
            drop.innerHTML = users.map((u, i) => `<button type="button" class="mod-search-opt" data-idx="${{i}}">${{avHtml(u, 34)}}<span><strong style="display:block;font-size:13.5px">${{esc(u.display_name)}}</strong><small style="color:#64748b">@${{esc(u.handle)}} · Konto: ${{esc(u.username)}}${{u.existing_role ? ' · aktuell: ' + esc(u.existing_role) : ''}}</small></span></button>`).join("");
            drop.querySelectorAll("[data-idx]").forEach(b => b.addEventListener("click", () => pick(users[Number(b.dataset.idx)])));
          }}
          drop.hidden = false;
        }} catch (_) {{}}
      }};
      input.addEventListener("input", () => {{ if (uidInp.value) clearSel(); clearTimeout(timer); timer = setTimeout(run, 180); }});
      input.addEventListener("focus", () => {{ if ((input.value || "").trim() && !uidInp.value) run(); }});
      document.addEventListener("click", (ev) => {{ if (!ev.target.closest(".mod-search-wrap")) drop.hidden = true; }});
    }})();
    </script>'''


@app.get('/api/channels/{channel_id}/moderators/search')
def search_channel_moderators(channel_id: int, request: Request, q: str = ''):
    user = current(request)
    if not user:
        raise HTTPException(401)
    q_clean = q.strip().lstrip('@')
    if not q_clean:
        return JSONResponse({'users': []}, headers={'Cache-Control': 'no-store'})
    like_any = '%' + q_clean.lower() + '%'
    like_prefix = q_clean.lower() + '%'
    with database() as db:
        if channel_role(db, channel_id, user['id']) not in {'owner', 'admin'}:
            raise HTTPException(403)
        ch = db.execute('SELECT user_id FROM channels WHERE id=?', (channel_id,)).fetchone()
        if not ch:
            raise HTTPException(404)
        rows = db.execute(
            '''SELECT u.id, u.username, u.profile_channel_id, m.role AS existing_role
               FROM users u
               LEFT JOIN channels pc ON pc.id = u.profile_channel_id
               LEFT JOIN channel_members m ON m.channel_id = ? AND m.user_id = u.id
               WHERE u.status = 'active'
                 AND u.id <> ?
                 AND (m.role IS NULL OR m.role NOT IN ('admin', 'moderator'))
                 AND (
                     LOWER(u.username) LIKE ?
                     OR (u.email <> '' AND LOWER(u.email) LIKE ?)
                     OR LOWER(COALESCE(pc.name, '')) LIKE ?
                     OR LOWER(COALESCE(pc.title, '')) LIKE ?
                 )
               ORDER BY CASE WHEN LOWER(u.username) LIKE ? THEN 0 ELSE 1 END, LOWER(u.username) ASC
               LIMIT 10''',
            (channel_id, ch['user_id'], like_any, like_any, like_any, like_any, like_prefix),
        ).fetchall()
        results = []
        for r in rows:
            meta = _team_user_avatar_meta(db, int(r['id']), r['username'], r['profile_channel_id'])
            ex_role = TEAM_ROLE_INFO.get(r['existing_role'], {}).get('label', '') if r['existing_role'] else ''
            results.append({
                'id': int(r['id']),
                'username': r['username'],
                'display_name': meta['display_name'],
                'handle': meta['handle'],
                'avatar_url': meta['avatar_url'],
                'initial': meta['initial'],
                'existing_role': ex_role,
            })
    return JSONResponse({'users': results}, headers={'Cache-Control': 'no-store'})


@app.post('/channels/{channel_id}/moderators/add')
def add_channel_moderator(
    channel_id: int,
    request: Request,
    user_id: str = Form(''),
    identifier: str = Form(''),
    next_url: str = Form(''),
):
    user = current(request)
    if not user:
        raise HTTPException(401)
    dest = _safe_mod_next_url(next_url, f'{PREFIX}/studio?tab=moderators')
    raw_ident = (identifier or '').strip()
    sel_uid = int(user_id) if str(user_id or '').strip().isdigit() else 0
    with database() as db:
        if channel_role(db, channel_id, user['id']) not in {'owner', 'admin'}:
            raise HTTPException(403)
        ch = db.execute('SELECT id, user_id, title FROM channels WHERE id=?', (channel_id,)).fetchone()
        if not ch:
            raise HTTPException(404)
        target = None
        if sel_uid:
            target = db.execute("SELECT id, username FROM users WHERE id=? AND status='active'", (sel_uid,)).fetchone()
        elif raw_ident:
            clean = raw_ident.lstrip('@')
            target = db.execute(
                "SELECT id, username FROM users WHERE (LOWER(username)=LOWER(?) OR (email<>'' AND LOWER(email)=LOWER(?))) AND status='active' LIMIT 1",
                (clean, raw_ident),
            ).fetchone()
            if not target:
                target = db.execute(
                    '''SELECT u.id, u.username
                       FROM users u
                       JOIN channels pc ON pc.id = u.profile_channel_id
                       WHERE LOWER(pc.name)=LOWER(?) AND u.status='active'
                       LIMIT 1''',
                    (clean,),
                ).fetchone()
        if not target:
            return RedirectResponse(_append_query_msg(dest, 'error', f'Benutzer „{raw_ident}“ wurde nicht gefunden.'), status_code=303)
        if int(target['id']) == int(ch['user_id']):
            return RedirectResponse(_append_query_msg(dest, 'error', 'Der Kanalinhaber besitzt bereits volle Rechte.'), status_code=303)
        existing = db.execute('SELECT role FROM channel_members WHERE channel_id=? AND user_id=?', (channel_id, int(target['id']))).fetchone()
        if existing and existing['role'] == 'admin':
            return RedirectResponse(_append_query_msg(dest, 'notice', f'{target["username"]} ist bereits Admin und kann schon moderieren.'), status_code=303)
        db.execute(
            "INSERT INTO channel_members(channel_id,user_id,role) VALUES (?,?,'moderator') "
            "ON CONFLICT(channel_id,user_id) DO UPDATE SET role='moderator'",
            (channel_id, int(target['id'])),
        )
    return RedirectResponse(_append_query_msg(dest, 'notice', f'🛡️ {target["username"]} wurde als Moderator hinzugefügt.'), status_code=303)


@app.post('/channels/{channel_id}/moderators/remove')
def remove_channel_moderator(
    channel_id: int,
    request: Request,
    user_id: int = Form(...),
    next_url: str = Form(''),
):
    user = current(request)
    if not user:
        raise HTTPException(401)
    dest = _safe_mod_next_url(next_url, f'{PREFIX}/studio?tab=moderators')
    with database() as db:
        if channel_role(db, channel_id, user['id']) not in {'owner', 'admin'}:
            raise HTTPException(403)
        db.execute("DELETE FROM channel_members WHERE channel_id=? AND user_id=? AND role='moderator'", (channel_id, int(user_id)))
    return RedirectResponse(_append_query_msg(dest, 'notice', 'Moderator wurde entfernt.'), status_code=303)


@app.get('/api/channels/{channel_id}/team/search')
def search_team_users(channel_id: int, request: Request, q: str = ''):
    user = current(request)
    if not user:
        raise HTTPException(401)
    q_clean = q.strip().lstrip('@')
    if not q_clean:
        return JSONResponse({'users': []}, headers={'Cache-Control': 'no-store'})
    like_any = '%' + q_clean.lower() + '%'
    like_prefix = q_clean.lower() + '%'
    with database() as db:
        if channel_role(db, channel_id, user['id']) not in {'owner', 'admin'}:
            raise HTTPException(403)
        ch = db.execute('SELECT user_id FROM channels WHERE id=?', (channel_id,)).fetchone()
        if not ch:
            raise HTTPException(404)
        rows = db.execute(
            '''SELECT u.id, u.username, u.profile_channel_id
               FROM users u
               LEFT JOIN channels pc ON pc.id = u.profile_channel_id
               WHERE u.status = 'active'
                 AND u.id <> ?
                 AND NOT EXISTS (
                     SELECT 1 FROM channel_members cm WHERE cm.channel_id = ? AND cm.user_id = u.id
                 )
                 AND (
                     LOWER(u.username) LIKE ?
                     OR (u.email <> '' AND LOWER(u.email) LIKE ?)
                     OR LOWER(COALESCE(pc.name, '')) LIKE ?
                     OR LOWER(COALESCE(pc.title, '')) LIKE ?
                 )
               ORDER BY CASE WHEN LOWER(u.username) LIKE ? THEN 0 ELSE 1 END, LOWER(u.username) ASC
               LIMIT 10''',
            (ch['user_id'], channel_id, like_any, like_any, like_any, like_any, like_prefix),
        ).fetchall()
        results = []
        for r in rows:
            meta = _team_user_avatar_meta(db, int(r['id']), r['username'], r['profile_channel_id'])
            results.append({
                'id': int(r['id']),
                'username': r['username'],
                'display_name': meta['display_name'],
                'handle': meta['handle'],
                'avatar_url': meta['avatar_url'],
                'initial': meta['initial'],
            })
    return JSONResponse({'users': results}, headers={'Cache-Control': 'no-store'})


@app.get('/channels/{channel_id}/team')
def channel_team(channel_id: int, request: Request, notice: str = '', error: str = ''):
    user = current(request)
    if not user:
        return RedirectResponse(PREFIX + '/login', status_code=303)
    now_ts = int(time.time())
    with database() as db:
        if channel_role(db, channel_id, user['id']) not in {'owner', 'admin'}:
            raise HTTPException(403)
        channel = db.execute(
            '''SELECT c.id, c.name, c.title, c.avatar, c.user_id,
                      u.username AS owner_username, u.profile_channel_id AS owner_profile_cid
               FROM channels c
               JOIN users u ON u.id = c.user_id
               WHERE c.id = ?''',
            (channel_id,),
        ).fetchone()
        if not channel:
            raise HTTPException(404)
        owner_meta = _team_user_avatar_meta(db, int(channel['user_id']), channel['owner_username'], channel['owner_profile_cid'])
        raw_members = db.execute(
            '''SELECT u.id, u.username, u.profile_channel_id, m.role
               FROM channel_members m
               JOIN users u ON u.id = m.user_id
               WHERE m.channel_id = ?
               ORDER BY LOWER(u.username) ASC''',
            (channel_id,),
        ).fetchall()
        members = []
        for m in raw_members:
            meta = _team_user_avatar_meta(db, int(m['id']), m['username'], m['profile_channel_id'])
            members.append({
                'id': int(m['id']),
                'username': m['username'],
                'role': m['role'],
                'meta': meta,
            })
        members.sort(key=lambda item: (TEAM_ROLE_INFO.get(item['role'], {}).get('order', 99), item['username'].lower()))
        db.execute('DELETE FROM channel_team_invites WHERE channel_id=? AND expires_at < ?', (channel_id, now_ts))
        pending_invites = db.execute(
            '''SELECT i.id, i.email, i.role, i.expires_at, i.created_at, u.username AS inviter_name
               FROM channel_team_invites i
               LEFT JOIN users u ON u.id = i.invited_by
               WHERE i.channel_id = ?
               ORDER BY i.created_at DESC''',
            (channel_id,),
        ).fetchall()
        from modules.mail_service import resolve_public_base_url
        base_url = resolve_public_base_url(request, db, PREFIX)

    alert_html = ''
    if error:
        alert_html = f'<div role="alert" style="margin:0 0 16px;padding:12px 15px;border-radius:12px;background:#fef2f2;border:1px solid #fecaca;color:#991b1b;font-weight:600">⚠️ {escape(error)}</div>'
    elif notice:
        alert_html = f'<div role="status" style="margin:0 0 16px;padding:12px 15px;border-radius:12px;background:#ecfdf5;border:1px solid #86efac;color:#166534;font-weight:600">✅ {escape(notice)}</div>'

    ch_av_url = (
        f'{PREFIX}/channels/{channel["id"]}/avatar'
        if re.fullmatch(r'[a-f0-9]{32}\.(?:jpg|webp)', channel['avatar'] or '') and (DATA / 'images' / channel['avatar']).is_file()
        else ''
    )
    ch_avatar_html = _render_team_avatar({'avatar_url': ch_av_url, 'initial': (channel['title'][:1] or 'K').upper()}, size=48)

    owner_info = TEAM_ROLE_INFO['owner']
    table_rows = [
        f'''<tr class="team-row-owner">
            <td>
                <div class="team-user-cell">
                    {_render_team_avatar(owner_meta, 40)}
                    <div>
                        <div class="team-user-name">{escape(owner_meta['display_name'])} <span class="team-handle">@{escape(owner_meta['handle'])}</span></div>
                        <div class="team-user-sub">Konto: {escape(channel['owner_username'])}</div>
                    </div>
                </div>
            </td>
            <td>{_render_team_role_pill('owner')}</td>
            <td class="team-rights-cell">{escape(owner_info['rights'])}</td>
            <td class="team-actions-cell"><span class="team-muted-tag">Eigentümer (Admin CP)</span></td>
        </tr>'''
    ]

    for m in members:
        r_info = TEAM_ROLE_INFO.get(m['role']) or TEAM_ROLE_INFO['uploader']
        role_opts = ''.join(
            f'<option value="{rk}" {"selected" if m["role"] == rk else ""}>{escape(TEAM_ROLE_INFO[rk]["label"])}</option>'
            for rk in ASSIGNABLE_TEAM_ROLES
        )
        table_rows.append(
            f'''<tr>
                <td>
                    <div class="team-user-cell">
                        {_render_team_avatar(m['meta'], 40)}
                        <div>
                            <div class="team-user-name">{escape(m['meta']['display_name'])} <span class="team-handle">@{escape(m['meta']['handle'])}</span></div>
                            <div class="team-user-sub">Konto: {escape(m['username'])}</div>
                        </div>
                    </div>
                </td>
                <td>
                    <div style="margin-bottom:6px">{_render_team_role_pill(m['role'])}</div>
                    <form method="post" action="{PREFIX}/channels/{channel_id}/team/role" class="team-inline-role">
                        <input type="hidden" name="user_id" value="{m['id']}">
                        <select name="role" aria-label="Rolle für {escape(m['username'], quote=True)}">{role_opts}</select>
                        <button type="submit" class="team-btn-sm">Ändern</button>
                    </form>
                </td>
                <td class="team-rights-cell">{escape(r_info['rights'])}</td>
                <td class="team-actions-cell">
                    <form method="post" action="{PREFIX}/channels/{channel_id}/team/remove" onsubmit="return confirm('Teammitglied {escape(m['username'], quote=True)} wirklich aus diesem Kanal entfernen?')">
                        <input type="hidden" name="user_id" value="{m['id']}">
                        <button type="submit" class="team-btn-danger">Entfernen</button>
                    </form>
                </td>
            </tr>'''
        )

    invite_rows = []
    for inv in pending_invites:
        inv_role_info = TEAM_ROLE_INFO.get(inv['role']) or TEAM_ROLE_INFO['uploader']
        inv_link = f'{base_url}/team-invite/{quote(inv["id"], safe="")}'
        days_left = max(1, int((int(inv['expires_at']) - now_ts + 86399) // 86400))
        invite_rows.append(
            f'''<tr>
                <td><strong>📧 {escape(inv['email'])}</strong><br><small style="color:#64748b">Eingeladen von {escape(inv['inviter_name'] or 'Team')} · noch ca. {days_left} Tage gültig</small></td>
                <td>{_render_team_role_pill(inv['role'])}</td>
                <td class="team-rights-cell">{escape(inv_role_info['rights'])}</td>
                <td class="team-actions-cell">
                    <div style="display:flex;gap:6px;flex-wrap:wrap">
                        <button type="button" class="team-btn-sm" data-copy-invite="{escape(inv_link, quote=True)}">🔗 Link kopieren</button>
                        <form method="post" action="{PREFIX}/channels/{channel_id}/team/invites/{quote(inv['id'], safe='')}/cancel" onsubmit="return confirm('Diese E-Mail-Einladung zurückziehen?')" style="margin:0">
                            <button type="submit" class="team-btn-danger">Zurückziehen</button>
                        </form>
                    </div>
                </td>
            </tr>'''
        )

    pending_block = ''
    if invite_rows:
        pending_block = f'''
        <section class="card team-card">
            <h3 style="margin:0 0 12px">📨 Offene E-Mail-Einladungen ({len(invite_rows)})</h3>
            <div class="team-table-wrap">
                <table class="team-table">
                    <thead><tr><th>E-Mail-Adresse</th><th>Vorgesehene Rolle</th><th>Rechte nach Annahme</th><th>Aktion</th></tr></thead>
                    <tbody>{''.join(invite_rows)}</tbody>
                </table>
            </div>
        </section>'''

    role_legend = ''.join(
        f'''<div class="team-role-card">
                <div style="margin-bottom:6px">{_render_team_role_pill(rk)}</div>
                <p>{escape(TEAM_ROLE_INFO[rk]['rights'])}</p>
            </div>'''
        for rk in ('owner', 'admin', 'manager', 'uploader', 'moderator')
    )
    add_role_options = ''.join(
        f'<option value="{rk}" {"selected" if rk == "uploader" else ""}>{escape(TEAM_ROLE_INFO[rk]["label"])} – {escape(TEAM_ROLE_INFO[rk]["short"])}</option>'
        for rk in ASSIGNABLE_TEAM_ROLES
    )
    role_desc_json = json.dumps({rk: TEAM_ROLE_INFO[rk]['rights'] for rk in ASSIGNABLE_TEAM_ROLES}, ensure_ascii=False)

    body = f'''
    <style>
      .team-wrap{{max-width:1120px;margin:0 auto;display:grid;gap:18px}}
      .team-card{{background:#fff;border:1px solid #e2e8f0;border-radius:16px;padding:20px 22px;box-shadow:0 4px 16px rgba(15,23,42,.04)}}
      .team-head{{display:flex;justify-content:space-between;align-items:center;gap:14px;flex-wrap:wrap}}
      .team-head-ident{{display:flex;align-items:center;gap:14px}}
      .team-table-wrap{{overflow-x:auto;border:1px solid #e2e8f0;border-radius:12px}}
      .team-table{{width:100%;border-collapse:collapse;min-width:760px;font-size:14px}}
      .team-table thead th{{background:#f8fafc;color:#334155;font-weight:700;text-align:left;padding:12px 14px;border-bottom:1px solid #e2e8f0;font-size:13px;text-transform:uppercase;letter-spacing:.03em}}
      .team-table tbody td{{padding:13px 14px;border-bottom:1px solid #f1f5f9;vertical-align:middle}}
      .team-table tbody tr:last-child td{{border-bottom:none}}
      .team-table tbody tr:hover{{background:#f8fafc}}
      .team-row-owner{{background:#fffbeb55}}
      .team-user-cell{{display:flex;align-items:center;gap:12px}}
      .team-user-name{{font-weight:700;color:#0f172a;line-height:1.25}}
      .team-handle{{font-weight:500;color:#64748b;font-size:13px}}
      .team-user-sub{{font-size:12.5px;color:#64748b;margin-top:2px}}
      .team-rights-cell{{color:#334155;font-size:13.5px;line-height:1.45;max-width:360px}}
      .team-actions-cell{{white-space:nowrap}}
      .team-muted-tag{{display:inline-block;padding:5px 10px;border-radius:8px;background:#f1f5f9;color:#475569;font-size:12.5px;font-weight:600}}
      .team-inline-role{{display:flex;align-items:center;gap:6px;margin:0}}
      .team-inline-role select{{width:auto;min-width:120px;padding:5px 8px;font-size:13px;margin:0}}
      .team-btn-sm{{padding:6px 11px!important;font-size:12.5px!important;border-radius:8px!important;margin:0!important}}
      .team-btn-danger{{padding:6px 11px!important;font-size:12.5px!important;border-radius:8px!important;background:#dc2626!important;color:#fff!important;border:none!important;margin:0!important}}
      .team-btn-danger:hover{{background:#b91c1c!important}}
      .team-role-grid{{display:grid;grid-template-columns:repeat(auto-fit,minmax(195px,1fr));gap:10px;margin-top:12px}}
      .team-role-card{{background:#f8fafc;border:1px solid #e2e8f0;border-radius:12px;padding:12px}}
      .team-role-card p{{margin:0;font-size:12.5px;color:#475569;line-height:1.45}}
      .team-add-grid{{display:grid;grid-template-columns:minmax(260px,1.5fr) minmax(220px,1fr);gap:14px;align-items:start}}
      @media(max-width:760px){{.team-add-grid{{grid-template-columns:1fr}}}}
      .team-search-box{{position:relative}}
      .team-search-dropdown{{position:absolute;left:0;right:0;top:100%;z-index:40;margin-top:4px;background:#fff;border:1px solid #cbd5e1;border-radius:12px;box-shadow:0 12px 30px rgba(15,23,42,.14);max-height:310px;overflow-y:auto}}
      .team-search-item{{display:flex;align-items:center;gap:11px;width:100%;padding:10px 12px;border:none;border-bottom:1px solid #f1f5f9;background:#fff;text-align:left;cursor:pointer;color:#0f172a;border-radius:0;margin:0}}
      .team-search-item:last-child{{border-bottom:none}}
      .team-search-item:hover,.team-search-item:focus{{background:#f1f5f9;outline:none}}
      .team-selected-chip{{display:inline-flex;align-items:center;gap:9px;margin-top:8px;padding:6px 10px 6px 6px;border-radius:999px;background:#eff6ff;border:1px solid #93c5fd;color:#1e3a8a;font-size:13.5px;font-weight:700}}
      .team-selected-chip button{{background:transparent!important;color:#1e3a8a!important;border:none!important;padding:0 4px!important;margin:0!important;font-size:16px!important;line-height:1;cursor:pointer}}
      .team-role-preview{{margin-top:6px;padding:9px 11px;border-radius:10px;background:#f8fafc;border:1px solid #e2e8f0;font-size:13px;color:#334155}}
    </style>
    <div class="team-wrap">
      <section class="card team-card">
        <div class="team-head">
          <div class="team-head-ident">
            {ch_avatar_html}
            <div>
              <h2 style="margin:0 0 3px">👥 Team · {escape(channel['title'])}</h2>
              <small style="color:#64748b">@{escape(channel['name'])} · {1 + len(members)} {"Person" if not members else "Personen"} im Team</small>
            </div>
          </div>
          <div style="display:flex;gap:8px;flex-wrap:wrap">
            <a class="button" href="{PREFIX}/studio">← Zurück zum Studio</a>
            <a class="button" href="{PREFIX}/@{escape(channel['name'], quote=True)}">Kanal ansehen</a>
          </div>
        </div>
        {alert_html}
        <h3 style="margin:18px 0 10px">Team &amp; Zugriffsrechte</h3>
        <div class="team-table-wrap">
          <table class="team-table">
            <thead>
              <tr>
                <th>Mitglied</th>
                <th>Rolle</th>
                <th>Rechte für diesen Kanal</th>
                <th>Aktion</th>
              </tr>
            </thead>
            <tbody>{''.join(table_rows)}</tbody>
          </table>
        </div>
      </section>

      <section class="card team-card">
        <h3 style="margin:0 0 6px">＋ Teammitglied hinzufügen oder per E-Mail einladen</h3>
        <p style="margin:0 0 14px;color:#475569;font-size:14px">Suche nach einem vorhandenen Benutzer (wird beim Tippen mit Profilbild angezeigt) oder gib eine <strong>E-Mail-Adresse</strong> ein, um eine Einladung per E-Mail zu senden.</p>
        <form id="team-add-form" method="post" action="{PREFIX}/channels/{channel_id}/team" autocomplete="off">
          <input type="hidden" name="user_id" id="team-selected-uid" value="">
          <div class="team-add-grid">
            <div class="team-search-box">
              <label for="team-search-input" style="font-weight:700">Benutzer suchen oder E-Mail-Adresse eingeben</label>
              <input id="team-search-input" name="identifier" type="text" required maxlength="200" placeholder="Name, @Handle oder E-Mail-Adresse eingeben …" autocomplete="off">
              <div id="team-search-dropdown" class="team-search-dropdown" hidden></div>
              <div id="team-selected-chip" class="team-selected-chip" hidden></div>
            </div>
            <div>
              <label for="team-role-select" style="font-weight:700">Rolle &amp; Rechte</label>
              <select id="team-role-select" name="role">{add_role_options}</select>
              <div id="team-role-preview" class="team-role-preview">{escape(TEAM_ROLE_INFO['uploader']['rights'])}</div>
            </div>
          </div>
          <div style="margin-top:14px;display:flex;align-items:center;gap:12px;flex-wrap:wrap">
            <button type="submit" id="team-submit-btn">＋ Zum Team hinzufügen</button>
            <span id="team-mode-hint" style="font-size:13px;color:#64748b"></span>
          </div>
        </form>
      </section>

      {pending_block}

      <section class="card team-card">
        <h3 style="margin:0 0 4px">ℹ️ Übersicht der Rollen &amp; Rechte</h3>
        <p style="margin:0;color:#64748b;font-size:13.5px">Der Inhaber bestimmt Eigentum und kann nur durch die Plattformadministration geändert werden.</p>
        <div class="team-role-grid">{role_legend}</div>
      </section>
    </div>
    <script>
    (() => {{
      const searchUrl = "{PREFIX}/api/channels/{channel_id}/team/search";
      const roleDescs = {role_desc_json};
      const input = document.getElementById("team-search-input");
      const uidInput = document.getElementById("team-selected-uid");
      const dropdown = document.getElementById("team-search-dropdown");
      const chip = document.getElementById("team-selected-chip");
      const roleSelect = document.getElementById("team-role-select");
      const rolePreview = document.getElementById("team-role-preview");
      const submitBtn = document.getElementById("team-submit-btn");
      const modeHint = document.getElementById("team-mode-hint");
      const emailRe = /^[^@\\s]+@[^@\\s]+\\.[^@\\s]+$/;

      const esc = (s) => String(s || "").replace(/[&<>"']/g, (c) => ({{"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}}[c]));

      const avatarHtml = (u, size) => u.avatar_url
        ? `<img src="${{esc(u.avatar_url)}}" alt="" style="width:${{size}}px;height:${{size}}px;border-radius:50%;object-fit:cover;flex:0 0 ${{size}}px;border:1px solid #e2e8f0">`
        : `<span style="width:${{size}}px;height:${{size}}px;border-radius:50%;flex:0 0 ${{size}}px;display:inline-grid;place-items:center;font-weight:800;font-size:13px;background:#0f172a;color:#fff">${{esc(u.initial || "?")}}</span>`;

      const updateSubmitState = () => {{
        const val = (input.value || "").trim();
        if (uidInput.value) {{
          submitBtn.textContent = "＋ Zum Team hinzufügen";
          modeHint.textContent = "Benutzer wird direkt dem Kanal-Team hinzugefügt.";
        }} else if (emailRe.test(val)) {{
          submitBtn.textContent = "📧 E-Mail-Einladung senden";
          modeHint.textContent = "Es wird eine Einladungs-E-Mail mit Beitrittslink versendet.";
        }} else {{
          submitBtn.textContent = "＋ Zum Team hinzufügen";
          modeHint.textContent = "";
        }}
      }};

      const clearSelection = () => {{
        uidInput.value = "";
        chip.hidden = true;
        chip.innerHTML = "";
        updateSubmitState();
      }};

      const selectUser = (u) => {{
        uidInput.value = String(u.id);
        input.value = u.username;
        dropdown.hidden = true;
        dropdown.innerHTML = "";
        chip.hidden = false;
        chip.innerHTML = `${{avatarHtml(u, 26)}}<span>${{esc(u.display_name)}} <small style="font-weight:500;opacity:.8">(@${{esc(u.handle)}})</small></span><button type="button" aria-label="Auswahl entfernen" title="Auswahl entfernen">×</button>`;
        chip.querySelector("button").addEventListener("click", () => {{
          input.value = "";
          clearSelection();
          input.focus();
        }});
        updateSubmitState();
      }};

      roleSelect.addEventListener("change", () => {{
        rolePreview.textContent = roleDescs[roleSelect.value] || "";
      }});

      let timer = null;
      let reqSeq = 0;

      const runSearch = async () => {{
        const q = (input.value || "").trim();
        if (!q) {{
          dropdown.hidden = true;
          dropdown.innerHTML = "";
          return;
        }}
        const seq = ++reqSeq;
        try {{
          const res = await fetch(searchUrl + "?q=" + encodeURIComponent(q), {{ credentials: "same-origin" }});
          if (!res.ok || seq !== reqSeq) return;
          const data = await res.json();
          const users = Array.isArray(data.users) ? data.users : [];
          let html = "";
          users.forEach((u, idx) => {{
            html += `<button type="button" class="team-search-item" data-user-idx="${{idx}}">${{avatarHtml(u, 36)}}<span style="min-width:0"><strong style="display:block;font-size:14px">${{esc(u.display_name)}}</strong><small style="color:#64748b">@${{esc(u.handle)}} · Konto: ${{esc(u.username)}}</small></span></button>`;
          }});
          if (emailRe.test(q)) {{
            html += `<button type="button" class="team-search-item" data-invite-email="${{esc(q)}}" style="background:#f0fdf4"><span style="width:36px;height:36px;border-radius:50%;display:inline-grid;place-items:center;background:#16a34a;color:#fff;font-size:16px;flex:0 0 36px">📧</span><span><strong style="display:block;font-size:14px;color:#166534">Einladung per E-Mail senden</strong><small style="color:#15803d">An ${{esc(q)}} (funktioniert auch für neue Nutzer)</small></span></button>`;
          }}
          if (!html) {{
            html = `<div style="padding:12px 14px;color:#64748b;font-size:13.5px">Kein passender Benutzer gefunden. Gib eine vollständige E-Mail-Adresse ein, um per E-Mail einzuladen.</div>`;
          }}
          dropdown.innerHTML = html;
          dropdown.hidden = false;
          dropdown.querySelectorAll("[data-user-idx]").forEach((btn) => {{
            btn.addEventListener("click", () => selectUser(users[Number(btn.dataset.userIdx)]));
          }});
          const emailBtn = dropdown.querySelector("[data-invite-email]");
          if (emailBtn) {{
            emailBtn.addEventListener("click", () => {{
              clearSelection();
              input.value = emailBtn.dataset.inviteEmail;
              dropdown.hidden = true;
              updateSubmitState();
            }});
          }}
        }} catch (_) {{}}
      }};

      input.addEventListener("input", () => {{
        if (uidInput.value) clearSelection();
        updateSubmitState();
        clearTimeout(timer);
        timer = setTimeout(runSearch, 180);
      }});

      input.addEventListener("focus", () => {{
        if ((input.value || "").trim() && !uidInput.value) runSearch();
      }});

      document.addEventListener("click", (ev) => {{
        if (!ev.target.closest(".team-search-box")) dropdown.hidden = true;
      }});

      document.querySelectorAll("[data-copy-invite]").forEach((btn) => {{
        btn.addEventListener("click", async () => {{
          try {{
            await navigator.clipboard.writeText(btn.dataset.copyInvite);
            const orig = btn.textContent;
            btn.textContent = "✅ Kopiert";
            setTimeout(() => {{ btn.textContent = orig; }}, 1600);
          }} catch (_) {{
            prompt("Einladungslink kopieren:", btn.dataset.copyInvite);
          }}
        }});
      }});
    }})();
    </script>'''
    return page('Kanal-Team', body, user['username'])


@app.post('/channels/{channel_id}/team')
def set_channel_member(
    channel_id: int,
    request: Request,
    identifier: str = Form(''),
    username: str = Form(''),
    user_id: str = Form(''),
    role: str = Form(...),
):
    user = current(request)
    if not user:
        raise HTTPException(401)
    if role not in ASSIGNABLE_TEAM_ROLES:
        raise HTTPException(422, 'Ungültige Rolle.')
    raw_ident = (identifier or username or '').strip()
    selected_uid = int(user_id) if str(user_id or '').strip().isdigit() else 0
    is_email_input = bool(re.fullmatch(r'[^@\s]+@[^@\s]+\.[^@\s]+', raw_ident)) and len(raw_ident) <= 200
    role_info = TEAM_ROLE_INFO[role]

    with database() as db:
        if channel_role(db, channel_id, user['id']) not in {'owner', 'admin'}:
            raise HTTPException(403)
        channel = db.execute('SELECT id, user_id, title, name FROM channels WHERE id=?', (channel_id,)).fetchone()
        if not channel:
            raise HTTPException(404)

        target = None
        if selected_uid:
            target = db.execute("SELECT id, username, email FROM users WHERE id=? AND status='active'", (selected_uid,)).fetchone()
        elif raw_ident and not is_email_input:
            clean_handle = raw_ident.lstrip('@')
            target = db.execute(
                "SELECT id, username, email FROM users WHERE LOWER(username)=LOWER(?) AND status='active'",
                (clean_handle,),
            ).fetchone()
            if not target:
                target = db.execute(
                    '''SELECT u.id, u.username, u.email
                       FROM users u
                       JOIN channels pc ON pc.id = u.profile_channel_id
                       WHERE LOWER(pc.name)=LOWER(?) AND u.status='active'
                       LIMIT 1''',
                    (clean_handle,),
                ).fetchone()

        if target:
            if int(target['id']) == int(channel['user_id']):
                return RedirectResponse(
                    f'{PREFIX}/channels/{channel_id}/team?error=' + quote('Die Rolle des Inhabers kann nicht geändert werden.'),
                    status_code=303,
                )
            db.execute(
                'INSERT INTO channel_members(channel_id,user_id,role) VALUES (?,?,?) '
                'ON CONFLICT(channel_id,user_id) DO UPDATE SET role=excluded.role',
                (channel_id, int(target['id']), role),
            )
            if (target['email'] or '').strip():
                from modules.mail_service import resolve_public_base_url, send_email
                base_url = resolve_public_base_url(request, db, PREFIX)
                site_row = db.execute("SELECT value FROM video_settings WHERE key='site_title'").fetchone()
                site_title = (site_row['value'] if site_row else '') or 'SAL Videos'
                send_email(
                    db,
                    target['email'].strip(),
                    f'Du wurdest zum Team von {channel["title"]} hinzugefügt · {site_title}',
                    f'Hallo {target["username"]},\n\n'
                    f'{user["username"]} hat dich als „{role_info["label"]}“ zum Kanal „{channel["title"]}“ (@{channel["name"]}) hinzugefügt.\n\n'
                    f'Deine Rechte: {role_info["rights"]}\n\n'
                    f'Zum Studio: {base_url}/studio\n\nViele Grüße\n{site_title}',
                )
            return RedirectResponse(
                f'{PREFIX}/channels/{channel_id}/team?notice=' + quote(f'{target["username"]} wurde als {role_info["label"]} zum Team hinzugefügt.'),
                status_code=303,
            )

        if is_email_input:
            from modules.mail_service import resolve_public_base_url, send_email
            token = secrets.token_urlsafe(24)
            expires_at = int(time.time()) + 7 * 86400
            db.execute('DELETE FROM channel_team_invites WHERE channel_id=? AND LOWER(email)=LOWER(?)', (channel_id, raw_ident))
            db.execute(
                'INSERT INTO channel_team_invites(id,channel_id,email,role,invited_by,expires_at) VALUES (?,?,?,?,?,?)',
                (token, channel_id, raw_ident, role, int(user['id']), expires_at),
            )
            base_url = resolve_public_base_url(request, db, PREFIX)
            invite_url = f'{base_url}/team-invite/{quote(token, safe="")}'
            site_row = db.execute("SELECT value FROM video_settings WHERE key='site_title'").fetchone()
            site_title = (site_row['value'] if site_row else '') or 'SAL Videos'
            mail_ok, mail_msg = send_email(
                db,
                raw_ident,
                f'Team-Einladung für „{channel["title"]}“ · {site_title}',
                f'Hallo,\n\n'
                f'{user["username"]} lädt dich ein, als „{role_info["label"]}“ im Team des Kanals „{channel["title"]}“ (@{channel["name"]}) mitzuwirken.\n\n'
                f'Rechte als {role_info["label"]}: {role_info["rights"]}\n\n'
                f'Klicke auf folgenden Link, um die Einladung anzunehmen (7 Tage gültig):\n\n'
                f'{invite_url}\n\nViele Grüße\n{site_title}',
            )
            if mail_ok:
                return RedirectResponse(
                    f'{PREFIX}/channels/{channel_id}/team?notice=' + quote(f'Einladung als {role_info["label"]} wurde per E-Mail an {raw_ident} gesendet.'),
                    status_code=303,
                )
            return RedirectResponse(
                f'{PREFIX}/channels/{channel_id}/team?error=' + quote(f'Einladung für {raw_ident} wurde erstellt, aber die E-Mail konnte nicht gesendet werden ({mail_msg}). Du kannst den Link unten kopieren.'),
                status_code=303,
            )

    return RedirectResponse(
        f'{PREFIX}/channels/{channel_id}/team?error=' + quote(f'Benutzer „{raw_ident}“ wurde nicht gefunden. Wähle einen Benutzer aus der Suche oder gib eine gültige E-Mail-Adresse ein.'),
        status_code=303,
    )


@app.post('/channels/{channel_id}/team/role')
def update_channel_member_role(channel_id: int, request: Request, user_id: int = Form(...), role: str = Form(...)):
    user = current(request)
    if not user:
        raise HTTPException(401)
    if role not in ASSIGNABLE_TEAM_ROLES:
        raise HTTPException(422, 'Ungültige Rolle.')
    with database() as db:
        if channel_role(db, channel_id, user['id']) not in {'owner', 'admin'}:
            raise HTTPException(403)
        ch = db.execute('SELECT user_id FROM channels WHERE id=?', (channel_id,)).fetchone()
        if not ch:
            raise HTTPException(404)
        if int(user_id) == int(ch['user_id']):
            return RedirectResponse(
                f'{PREFIX}/channels/{channel_id}/team?error=' + quote('Die Rolle des Inhabers kann nicht geändert werden.'),
                status_code=303,
            )
        updated = db.execute('UPDATE channel_members SET role=? WHERE channel_id=? AND user_id=?', (role, channel_id, int(user_id))).rowcount
        if not updated:
            return RedirectResponse(
                f'{PREFIX}/channels/{channel_id}/team?error=' + quote('Teammitglied nicht gefunden.'),
                status_code=303,
            )
    return RedirectResponse(
        f'{PREFIX}/channels/{channel_id}/team?notice=' + quote(f'Rolle wurde auf „{TEAM_ROLE_INFO[role]["label"]}“ geändert.'),
        status_code=303,
    )


@app.post('/channels/{channel_id}/team/remove')
def remove_channel_member(channel_id: int, request: Request, user_id: str = Form(''), username: str = Form('')):
    user = current(request)
    if not user:
        raise HTTPException(401)
    with database() as db:
        if channel_role(db, channel_id, user['id']) not in {'owner', 'admin'}:
            raise HTTPException(403)
        if str(user_id or '').strip().isdigit():
            db.execute('DELETE FROM channel_members WHERE channel_id=? AND user_id=?', (channel_id, int(user_id)))
        elif username.strip():
            db.execute('DELETE FROM channel_members WHERE channel_id=? AND user_id IN (SELECT id FROM users WHERE LOWER(username)=LOWER(?))', (channel_id, username.strip()))
    return RedirectResponse(
        f'{PREFIX}/channels/{channel_id}/team?notice=' + quote('Teammitglied wurde entfernt.'),
        status_code=303,
    )


@app.post('/channels/{channel_id}/team/invites/{invite_id}/cancel')
def cancel_channel_team_invite(channel_id: int, invite_id: str, request: Request):
    user = current(request)
    if not user:
        raise HTTPException(401)
    with database() as db:
        if channel_role(db, channel_id, user['id']) not in {'owner', 'admin'}:
            raise HTTPException(403)
        db.execute('DELETE FROM channel_team_invites WHERE id=? AND channel_id=?', (invite_id, channel_id))
    return RedirectResponse(
        f'{PREFIX}/channels/{channel_id}/team?notice=' + quote('E-Mail-Einladung wurde zurückgezogen.'),
        status_code=303,
    )


@app.get('/team-invite/{token}')
def view_team_invite(token: str, request: Request):
    user = current(request)
    now_ts = int(time.time())
    with database() as db:
        inv = db.execute(
            '''SELECT i.*, c.title AS channel_title, c.name AS channel_name, c.avatar AS channel_avatar,
                      u.username AS inviter_name
               FROM channel_team_invites i
               JOIN channels c ON c.id = i.channel_id
               LEFT JOIN users u ON u.id = i.invited_by
               WHERE i.id = ?''',
            (token,),
        ).fetchone()
    if not inv or int(inv['expires_at']) < now_ts:
        request.session.pop('pending_team_invite', None)
        return page(
            'Einladung abgelaufen',
            f'<section class="card" style="max-width:540px;margin:24px auto"><h2>⚠️ Team-Einladung ungültig oder abgelaufen</h2>'
            f'<p>Diese Einladung wurde bereits angenommen, zurückgezogen oder ist abgelaufen.</p>'
            f'<p><a class="button" href="{PREFIX}/">Zur Startseite</a></p></section>',
            user['username'] if user else None,
        )
    role_info = TEAM_ROLE_INFO.get(inv['role']) or TEAM_ROLE_INFO['uploader']
    ch_av_url = (
        f'{PREFIX}/channels/{inv["channel_id"]}/avatar'
        if re.fullmatch(r'[a-f0-9]{32}\.(?:jpg|webp)', inv['channel_avatar'] or '') and (DATA / 'images' / inv['channel_avatar']).is_file()
        else ''
    )
    av_html = _render_team_avatar({'avatar_url': ch_av_url, 'initial': (inv['channel_title'][:1] or 'K').upper()}, size=54)
    if user:
        actions_html = (
            f'<form method="post" action="{PREFIX}/team-invite/{quote(token, safe="")}/accept" style="margin-top:16px">'
            f'<button type="submit">✅ Einladung als {escape(role_info["label"])} annehmen</button></form>'
            f'<p style="margin-top:10px;font-size:13px;color:#64748b">Angemeldet als <strong>{escape(user["username"])}</strong>.</p>'
        )
    else:
        request.session['pending_team_invite'] = token
        actions_html = (
            f'<p style="margin-top:14px;color:#475569">Bitte melde dich an oder erstelle ein kostenloses Konto, um die Einladung anzunehmen:</p>'
            f'<div style="display:flex;gap:10px;flex-wrap:wrap;margin-top:12px">'
            f'<a class="button" href="{PREFIX}/login">Anmelden &amp; beitreten</a>'
            f'<a class="button" href="{PREFIX}/register" style="background:#334155">Konto erstellen &amp; beitreten</a>'
            f'</div>'
        )
    body = (
        f'<section class="card" style="max-width:580px;margin:24px auto">'
        f'<div style="display:flex;align-items:center;gap:14px;margin-bottom:14px">{av_html}'
        f'<div><h2 style="margin:0 0 4px">Team-Einladung</h2>'
        f'<div style="color:#475569"><strong>{escape(inv["channel_title"])}</strong> (@{escape(inv["channel_name"])})</div></div></div>'
        f'<p><strong>{escape(inv["inviter_name"] or "Ein Kanal-Admin")}</strong> hat dich ({escape(inv["email"])}) eingeladen als:</p>'
        f'<div style="padding:12px 14px;border-radius:12px;background:#f8fafc;border:1px solid #e2e8f0;margin:10px 0">'
        f'<div style="margin-bottom:6px">{_render_team_role_pill(inv["role"])}</div>'
        f'<div style="font-size:13.5px;color:#334155">{escape(role_info["rights"])}</div></div>'
        f'{actions_html}</section>'
    )
    return page('Team-Einladung', body, user['username'] if user else None)


@app.post('/team-invite/{token}/accept')
def accept_team_invite(token: str, request: Request):
    user = current(request)
    if not user:
        request.session['pending_team_invite'] = token
        return RedirectResponse(PREFIX + '/login', status_code=303)
    now_ts = int(time.time())
    with database() as db:
        inv = db.execute(
            'SELECT i.*, c.user_id AS owner_id FROM channel_team_invites i JOIN channels c ON c.id=i.channel_id WHERE i.id=?',
            (token,),
        ).fetchone()
        if not inv or int(inv['expires_at']) < now_ts:
            request.session.pop('pending_team_invite', None)
            return RedirectResponse(f'{PREFIX}/team-invite/{quote(token, safe="")}', status_code=303)
        role = inv['role'] if inv['role'] in ASSIGNABLE_TEAM_ROLES else 'uploader'
        cid = int(inv['channel_id'])
        if int(user['id']) != int(inv['owner_id']):
            db.execute(
                'INSERT INTO channel_members(channel_id,user_id,role) VALUES (?,?,?) '
                'ON CONFLICT(channel_id,user_id) DO UPDATE SET role=excluded.role',
                (cid, int(user['id']), role),
            )
        db.execute('DELETE FROM channel_team_invites WHERE id=?', (token,))
    request.session.pop('pending_team_invite', None)
    request.session['channel_id'] = cid
    if role == 'moderator':
        return RedirectResponse(f'{PREFIX}/channels/{cid}/comments', status_code=303)
    if role == 'uploader':
        return RedirectResponse(f'{PREFIX}/studio?tab=videos', status_code=303)
    return RedirectResponse(f'{PREFIX}/studio', status_code=303)

@app.get('/channels/{channel_id}/comments')
def channel_comments(channel_id: int, request: Request):
    user = current(request)
    if not user:
        raise HTTPException(401)
    with database() as db:
        if channel_role(db, channel_id, user['id']) not in {'owner', 'admin', 'moderator'}:
            raise HTTPException(403)
        comments = db.execute('''SELECT c.id,c.body,u.username,v.title FROM video_comments c
                                 JOIN videos v ON v.id=c.video_id JOIN users u ON u.id=c.user_id
                                 WHERE v.channel_id=? ORDER BY c.id DESC LIMIT 200''', (channel_id,)).fetchall()
    rows = ''.join(f'''<article class="card"><strong>{escape(c['username'])} · {escape(c['title'])}</strong><p>{escape(c['body'])}</p><form method="post" action="{PREFIX}/channels/{channel_id}/comments/{c['id']}/remove"><button>Kommentar entfernen</button></form></article>''' for c in comments)
    return page('Kanal-Kommentare', rows or '<p>Keine Kommentare vorhanden.</p>', user['username'])

@app.post('/channels/{channel_id}/comments/{comment_id}/remove')
def remove_channel_comment(channel_id: int, comment_id: int, request: Request):
    user = current(request)
    if not user:
        raise HTTPException(401)
    with database() as db:
        if channel_role(db, channel_id, user['id']) not in {'owner', 'admin', 'moderator'}:
            raise HTTPException(403)
        if not db.execute('''UPDATE video_comments SET body=? WHERE id=? AND video_id IN
                             (SELECT id FROM videos WHERE channel_id=?)''',
                          ('[Kommentar durch Kanalmoderation entfernt]', comment_id, channel_id)).rowcount:
            raise HTTPException(404)
    return RedirectResponse(f'{PREFIX}/channels/{channel_id}/comments', status_code=303)

@app.post('/channels/{channel_id}/delete')
def delete_channel(channel_id: int, request: Request):
    user = current(request)
    if not user:
        raise HTTPException(401)
    with database() as db:
        db.execute('BEGIN IMMEDIATE')
        channel = db.execute('SELECT * FROM channels WHERE id=? AND user_id=?', (channel_id, user['id'])).fetchone()
        if not channel:
            raise HTTPException(404)
        count = db.execute('SELECT count(*) FROM channels WHERE user_id=?', (user['id'],)).fetchone()[0]
        if count <= 1:
            return RedirectResponse(PREFIX + '/channels/manage?notice=Der+letzte+Kanal+kann+nicht+gel%C3%B6scht+werden.', status_code=303)
        videos = db.execute('SELECT id,filename,cloud_item_id FROM videos WHERE channel_id=?', (channel_id,)).fetchall()
        if any(v['cloud_item_id'] for v in videos):
            return RedirectResponse(PREFIX + '/channels/manage?notice=Kan%C3%A4le+mit+SAL-Cloud-Videos+k%C3%B6nnen+noch+nicht+gel%C3%B6scht+werden.', status_code=303)
        db.execute('DELETE FROM playlist_videos WHERE playlist_id IN (SELECT id FROM playlists WHERE channel_id=?) OR video_id IN (SELECT id FROM videos WHERE channel_id=?)', (channel_id, channel_id))
        db.execute('DELETE FROM playlists WHERE channel_id=?', (channel_id,))
        db.execute('DELETE FROM comment_reactions WHERE comment_id IN (SELECT id FROM video_comments WHERE video_id IN (SELECT id FROM videos WHERE channel_id=?))', (channel_id,))
        db.execute('DELETE FROM video_comments WHERE video_id IN (SELECT id FROM videos WHERE channel_id=?)', (channel_id,))
        db.execute('UPDATE video_comments SET channel_id=NULL WHERE channel_id=?', (channel_id,))
        db.execute('DELETE FROM video_reactions WHERE video_id IN (SELECT id FROM videos WHERE channel_id=?)', (channel_id,))
        db.execute('DELETE FROM video_views WHERE video_id IN (SELECT id FROM videos WHERE channel_id=?)', (channel_id,))
        db.execute('DELETE FROM content_reports WHERE channel_id=? OR video_id IN (SELECT id FROM videos WHERE channel_id=?)', (channel_id, channel_id))
        db.execute('DELETE FROM podcast_episodes WHERE podcast_id IN (SELECT id FROM podcasts WHERE channel_id=?) OR video_id IN (SELECT id FROM videos WHERE channel_id=?)', (channel_id, channel_id))
        db.execute('DELETE FROM podcasts WHERE channel_id=?', (channel_id,))
        db.execute('DELETE FROM channel_posts WHERE channel_id=?', (channel_id,))
        db.execute('DELETE FROM videos WHERE channel_id=?', (channel_id,))
        db.execute('DELETE FROM channel_links WHERE channel_id=?', (channel_id,))
        db.execute('DELETE FROM channel_subscriptions WHERE channel_id=?', (channel_id,))
        db.execute('DELETE FROM channel_profile_subscriptions WHERE channel_id=? OR subscriber_channel_id=?', (channel_id, channel_id))
        db.execute('DELETE FROM agency_artist_channels WHERE channel_id=?', (channel_id,))
        db.execute('DELETE FROM music_artist_channels WHERE channel_id=?', (channel_id,))
        db.execute('DELETE FROM channel_members WHERE channel_id=?', (channel_id,))
        db.execute('DELETE FROM channel_team_invites WHERE channel_id=?', (channel_id,))
        db.execute('DELETE FROM channels WHERE id=? AND user_id=?', (channel_id, user['id']))
    for video in videos:
        vid = video['id']
        if re.fullmatch(r'[a-f0-9]{32}', vid):
            if re.fullmatch(re.escape(vid) + r'\.(mp4|webm)', video['filename']):
                (DATA / 'videos' / video['filename']).unlink(missing_ok=True)
            for image in (DATA / 'images').glob(vid + '-*.jpg'):
                if re.fullmatch(re.escape(vid) + r'-(?:[0-2]|[a-f0-9]{32})\.jpg', image.name):
                    image.unlink(missing_ok=True)
    for name in (channel['avatar'], channel['banner']):
        if re.fullmatch(r'[a-f0-9]{32}\.jpg', name):
            (DATA / 'images' / name).unlink(missing_ok=True)
    if re.fullmatch(r'[a-f0-9]{32}\.png', channel['watermark']):
        (DATA / 'images' / channel['watermark']).unlink(missing_ok=True)
    if request.session.get('channel_id') == channel_id:
        request.session.pop('channel_id', None)
    return RedirectResponse(PREFIX + '/channels/manage?notice=Kanal+wurde+gel%C3%B6scht.', status_code=303)

@app.post('/channels')
def create_channel(request: Request, name: str = Form(...), title: str = Form(...)):
    user = current(request)
    if not user:
        raise HTTPException(401)
    if not re.fullmatch(r'[A-Za-z0-9_-]{3,40}', name) or not 1 <= len(title.strip()) <= 100:
        raise HTTPException(422, 'Ungültiger Kanalname oder Titel.')
    try:
        with database() as db:
            if not user['is_admin'] and request.session.get('admin_until', 0) <= time.time():
                from modules.packages import effective_user_entitlements
                ent = effective_user_entitlements(db, int(user['id']))
                cur_channels = db.execute('SELECT count(*) FROM channels WHERE user_id=?', (user['id'],)).fetchone()[0]
                if cur_channels >= int(ent['channel_limit']):
                    raise HTTPException(403, f'Dein Kanallimit ({ent["channel_limit"]}) ist erreicht. Erweitere es unter Mitgliedschaften.')
            channel_id = db.execute('INSERT INTO channels(user_id,name,title) VALUES (?,?,?)', (user['id'], name, title.strip())).lastrowid
    except sqlite3.IntegrityError:
        raise HTTPException(409, 'Dieser Kanalname ist bereits vergeben.')
    request.session['channel_id'] = channel_id
    return RedirectResponse(PREFIX + '/my', status_code=303)

@app.post('/account/select-profile')
def select_profile_channel(request: Request, next: str = Form('')):
    user = current(request)
    if not user:
        raise HTTPException(401)
    with database() as db:
        prof_ch = ensure_user_profile_channel(db, int(user['id']))
    if not prof_ch:
        raise HTTPException(404)
    request.session['channel_id'] = int(prof_ch['id'])
    if 'application/json' in request.headers.get('accept', ''):
        return JSONResponse({'ok': True, 'channel_id': int(prof_ch['id']), 'channel_name': prof_ch['name']}, headers={'Cache-Control': 'no-store'})
    dest = next if (next or '').startswith(PREFIX + '/') else (PREFIX + '/my')
    return RedirectResponse(dest, status_code=303)


@app.post('/channels/{channel_id}/select')
def select_channel(channel_id: int, request: Request):
    user = current(request)
    if not user:
        raise HTTPException(401)
    with database() as db:
        if not channel_role(db, channel_id, user['id']):
            raise HTTPException(404)
    request.session['channel_id'] = channel_id
    if 'application/json' in request.headers.get('accept', ''):
        return JSONResponse({'ok': True, 'channel_id': channel_id}, headers={'Cache-Control': 'no-store'})
    return RedirectResponse(PREFIX + '/my', status_code=303)

@app.post('/videos/{video_id}/delete')
def delete_video(video_id: str, request: Request):
    video = video_access(video_id, request, owner=True)
    if video['cloud_item_id']:
        raise HTTPException(409, 'Cloud-verknüpfte Videos können noch nicht gelöscht werden, weil der Cloud-Löschschutz dabei sicher freigegeben werden muss.')
    with database() as db:
        db.execute('DELETE FROM playlist_videos WHERE video_id=?', (video_id,))
        db.execute('DELETE FROM podcast_episodes WHERE video_id=?', (video_id,))
        db.execute('DELETE FROM videos WHERE id=?', (video_id,))
    if re.fullmatch(video_id + r'\.(mp4|webm)', video['filename']):
        (DATA / 'videos' / video['filename']).unlink(missing_ok=True)
    folder = DATA / 'images'
    if folder.exists():
        for path in folder.glob(video_id + '-*.*'):
            if re.fullmatch(video_id + r'-(?:[0-2]|[a-f0-9]{32})\.(?:jpg|webp)', path.name):
                path.unlink(missing_ok=True)
    from modules.cache_layer import invalidate_feed_cache, invalidate_media_meta
    invalidate_feed_cache()
    invalidate_media_meta(video_id=video_id)
    tab = 'livestreams' if video['is_livestream_recording'] else 'videos'
    return RedirectResponse(PREFIX + '/studio?tab=' + tab, status_code=303)

def owned_playlist(db, playlist_id, user):
    row = db.execute('SELECT * FROM playlists WHERE id=?', (playlist_id,)).fetchone()
    if not row or channel_role(db, row['channel_id'], user['id']) not in {'owner', 'admin', 'manager'}:
        raise HTTPException(404)
    return row

from modules.playlists import install_playlists
install_playlists(app, database, current, active_channel, require_channel_role, owned_playlist, studio_tabs, page, PREFIX)
@app.get('/ui.js')
def ui_script():
    return FileResponse(Path(__file__).with_name('ui.js'), media_type='application/javascript', headers={'Cache-Control': 'no-cache'})

@app.get('/podcast-popup.js')
def podcast_popup_script():
    return FileResponse(Path(__file__).with_name('podcast-popup.js'), media_type='application/javascript', headers={'Cache-Control': 'no-cache'})

@app.get('/youtube-import.js')
def youtube_import_script():
    return FileResponse(Path(__file__).with_name('youtube-import.js'), media_type='application/javascript', headers={'Cache-Control': 'no-cache'})

@app.get('/search.js')
def search_script():
    return FileResponse(Path(__file__).with_name('search.js'), media_type='application/javascript', headers={'Cache-Control': 'no-cache'})

@app.get('/music-studio.js')
def music_studio_script():
    return FileResponse(Path(__file__).with_name('music-studio.js'), media_type='application/javascript', headers={'Cache-Control': 'no-cache'})

@app.get('/music-playlist.js')
def music_playlist_script():
    return FileResponse(Path(__file__).with_name('music-playlist.js'), media_type='application/javascript', headers={'Cache-Control': 'no-cache'})

@app.get('/watermark.js')
@app.get('/watermark.css')
def watermark_asset(request: Request):
    name = request.url.path.rsplit('/', 1)[-1]
    return FileResponse(Path(__file__).with_name(name), media_type='text/css' if name.endswith('.css') else 'application/javascript', headers={'Cache-Control': 'no-cache'})

@app.get('/watch.js')
@app.get('/watch.css')
def watch_asset(request: Request):
    name = request.url.path.rsplit('/', 1)[-1]
    return FileResponse(Path(__file__).with_name(name), media_type='text/css' if name.endswith('.css') else 'application/javascript', headers={'Cache-Control': 'no-cache'})

@app.post('/api/cloud/intent')
def cloud_intent(request: Request):
    user = current(request)
    if not user:
        raise HTTPException(401)
    channel = active_channel(request, user)
    with database() as db:
        linked = db.execute('SELECT agency_user_id FROM agency_accounts WHERE video_user_id=?', (user['id'],)).fetchone()
    if not linked or not channel:
        raise HTTPException(403, 'Bitte mit deinem SAL-Suite-Konto anmelden.')
    video_id = secrets.token_hex(16)
    ticket = jwt.encode({'iss':'sal-videos', 'aud':'sal-cloud-link', 'sub':str(linked['agency_user_id']),
                         'video_id':video_id, 'exp':int(time.time()) + 300}, os.environ['SAL_VIDEO_SSO_SECRET'], algorithm='HS256')
    request.session['cloud_pending'] = {'video_id':video_id, 'channel_id':channel['id']}
    return JSONResponse({'intent':ticket}, headers={'Cache-Control':'no-store'})

@app.post('/api/cloud/attach')
async def cloud_attach(request: Request, ticket: str = Form(...)):
    user = current(request)
    pending = request.session.get('cloud_pending')
    if not user or not pending:
        raise HTTPException(403)
    try:
        claims = jwt.decode(ticket, os.environ['SAL_VIDEO_SSO_SECRET'], algorithms=['HS256'], issuer='sal-agency', audience='sal-videos-cloud', options={'require':['exp','sub','video_id','item_id','name']})
        if claims['video_id'] != pending['video_id'] or not re.fullmatch(r'[a-f0-9]{32}', claims['video_id']):
            raise ValueError()
        with database() as db:
            linked = db.execute('SELECT agency_user_id FROM agency_accounts WHERE video_user_id=?', (user['id'],)).fetchone()
            channel = db.execute('SELECT id FROM channels WHERE id=? AND user_id=?', (pending['channel_id'], user['id'])).fetchone()
            if not linked or int(claims['sub']) != linked['agency_user_id'] or not channel:
                raise ValueError()
            title = Path(claims['name']).stem[:100] or 'Video'
            db.execute('INSERT INTO videos(id,channel_id,filename,title,cloud_item_id) VALUES (?,?,?,?,?)', (claims['video_id'], channel['id'], '', title, int(claims['item_id'])))
    except (jwt.InvalidTokenError, ValueError, KeyError, TypeError, sqlite3.IntegrityError):
        raise HTTPException(403, 'Die Cloud-Auswahl ist ungültig oder abgelaufen.')
    request.session.pop('cloud_pending', None)
    await asyncio.to_thread(generate_thumbnails, claims['video_id'], None)
    return JSONResponse({'id':claims['video_id'], 'name':claims['name']}, headers={'Cache-Control':'no-store'})

def youtube_import_url(raw, kind):
    from urllib.parse import parse_qs
    parts = urlsplit(raw.strip())
    try:
        port = parts.port
    except ValueError:
        raise HTTPException(422, 'Ung\u00fcltige YouTube-Adresse.')
    if parts.scheme != 'https' or parts.username or parts.password or port not in (None, 443) or parts.hostname not in {'youtube.com', 'www.youtube.com', 'm.youtube.com', 'youtu.be'}:
        raise HTTPException(422, 'Bitte eine g\u00fcltige YouTube-Adresse eingeben.')
    path = parts.path.strip('/')
    if kind in {'video', 'short'}:
        candidate = path if parts.hostname == 'youtu.be' else (parse_qs(parts.query).get('v', [''])[0] if path == 'watch' else path.split('/')[-1] if path.startswith(('shorts/', 'live/')) else '')
        if not re.fullmatch(r'[A-Za-z0-9_-]{11}', candidate):
            raise HTTPException(422, 'Bitte eine g\u00fcltige YouTube-Video-Adresse eingeben.')
        return 'https://www.youtube.com/watch?v=' + candidate
    if kind == 'playlist' and parts.hostname != 'youtu.be' and path in {'playlist', 'watch'}:
        playlist_id = parse_qs(parts.query).get('list', [''])[0]
        if re.fullmatch(r'[A-Za-z0-9_-]{10,100}', playlist_id):
            return 'https://www.youtube.com/playlist?list=' + playlist_id
        raise HTTPException(422, 'Bitte eine g\u00fcltige YouTube-Playlist-Adresse eingeben.')
    if kind == 'channel' and parts.hostname != 'youtu.be' and re.fullmatch(r'(?:@[A-Za-z0-9_.-]{2,100}|channel/UC[A-Za-z0-9_-]{22}|c/[A-Za-z0-9_.-]{1,100}|user/[A-Za-z0-9_.-]{1,100})(?:/videos)?', path):
        return 'https://www.youtube.com/' + path.removesuffix('/videos')
    raise HTTPException(422, 'Bitte eine g\u00fcltige YouTube-Kanaladresse eingeben.')


def run_youtube_import(job_id, url, kind, channel_id, podcast_id=None, import_playlist_info=False, karaoke_prepare=False, *, karaoke_cookie_file=None):
    def update(status, message):
        with database() as db:
            db.execute('UPDATE youtube_import_jobs SET status=?,message=? WHERE id=?', (status, message, job_id))
    update('running', 'YouTube wird abgefragt ...')
    try:
        short_ids = set()
        if kind == 'playlist':
            listing = subprocess.run(['yt-dlp', '--ignore-config', '--flat-playlist', '--dump-single-json', '--no-warnings', '--', url], capture_output=True, text=True, timeout=600, check=True)
            result = json.loads(listing.stdout)
            if import_playlist_info and podcast_id:
                playlist_title = str(result.get('title') or '').strip()[:100]
                playlist_description = str(result.get('description') or '')[:5000]
                with database() as db:
                    db.execute('UPDATE podcasts SET title=CASE WHEN length(?)>0 THEN ? ELSE title END,description=? WHERE id=? AND channel_id=?', (playlist_title, playlist_title, playlist_description, podcast_id, channel_id))
            ids = list(dict.fromkeys(entry.get('id', '') for entry in result.get('entries', []) if isinstance(entry, dict) and re.fullmatch(r'[A-Za-z0-9_-]{11}', entry.get('id', ''))))
        elif kind == 'channel':
            ids = []
            seen = set()
            for tab in ('videos', 'shorts', 'streams'):
                try:
                    listing = subprocess.run(['yt-dlp', '--ignore-config', '--flat-playlist', '--dump-single-json', '--no-warnings', '--', url + '/' + tab], capture_output=True, text=True, timeout=600, check=True)
                    result = json.loads(listing.stdout)
                    for entry in result.get('entries', []):
                        candidate = entry.get('id', '') if isinstance(entry, dict) else ''
                        if re.fullmatch(r'[A-Za-z0-9_-]{11}', candidate) and candidate not in seen:
                            seen.add(candidate)
                            ids.append(candidate)
                            if tab == 'shorts':
                                short_ids.add(candidate)
                except (subprocess.SubprocessError, OSError, ValueError):
                    logger.warning('YouTube channel tab %s could not be read', tab)
                    with database() as db:
                        db.execute('UPDATE youtube_import_jobs SET failed=failed+1 WHERE id=?', (job_id,))
        else:
            single_id = url.rsplit('=', 1)[-1]
            ids = [single_id]
            if kind == 'short':
                short_ids.add(single_id)
        if not ids:
            raise ValueError('Keine verf\u00fcgbaren Videos gefunden.')
        last_error_msg = ''
        for number, youtube_id in enumerate(ids, 1):
            update('running', f'Video {number} von {len(ids)} wird verarbeitet.')
            with database() as db:
                exists = db.execute('SELECT id FROM videos WHERE channel_id=? AND youtube_id=?', (channel_id, youtube_id)).fetchone()
                if exists:
                    if podcast_id:
                        db.execute("INSERT OR IGNORE INTO podcast_episodes(podcast_id,video_id,position) SELECT ?,?,CASE WHEN (SELECT add_position FROM podcasts WHERE id=?)='top' THEN COALESCE(MIN(position),0)-1 ELSE COALESCE(MAX(position),-1)+1 END FROM podcast_episodes WHERE podcast_id=?", (podcast_id, exists['id'], podcast_id, podcast_id))
                    db.execute('UPDATE youtube_import_jobs SET skipped=skipped+1 WHERE id=?', (job_id,))
                    continue
            video_id = secrets.token_hex(16)
            folder = DATA / 'videos'
            folder.mkdir(exist_ok=True)
            prefix = folder / video_id
            try:
                from modules.storage_compression import enqueue_compression, get_compression_policy_settings
                with database() as db:
                    yt_storage_cfg = get_compression_policy_settings(db)
                max_h = int(yt_storage_cfg.get('max_height') or 0)
                yt_fmt_pref = yt_storage_cfg.get('youtube_import_format') or 'webm_prefer'
                thumb_ext = 'webp' if (yt_storage_cfg.get('thumbnail_format') or 'webp') == 'webp' else 'jpg'
                h_filt = f'[height<={max_h}]' if max_h > 0 else ''
                common_flags = [
                    'yt-dlp', '--ignore-config', '--no-playlist', '--no-warnings', '--max-filesize', '2G',
                    '--retries', '5', '--fragment-retries', '5', '--extractor-retries', '3',
                    '--socket-timeout', '25', '--force-ipv4', '--geo-bypass',
                ]
                if yt_fmt_pref == 'webm_prefer':
                    yt_format = (
                        f'bestvideo{h_filt}[ext=webm]+bestaudio[ext=webm]/'
                        f'best{h_filt}[ext=webm]/'
                        f'bestvideo{h_filt}[ext=mp4]+bestaudio[ext=m4a]/'
                        f'best{h_filt}[ext=mp4]/best'
                    )
                    merge_flags = []
                else:
                    yt_format = (
                        f'bestvideo{h_filt}[ext=mp4]+bestaudio[ext=m4a]/best{h_filt}[ext=mp4]/best[ext=mp4]/best'
                    )
                    merge_flags = ['--merge-output-format', 'mp4']

                fallback_fmt = f'bestvideo{h_filt}+bestaudio/best{h_filt}/best'
                attempts = [
                    (yt_format, merge_flags, ['--extractor-args', 'youtube:player_client=android_vr,web'], True),
                    (yt_format, merge_flags, [], True),
                    (yt_format, merge_flags, ['--extractor-args', 'youtube:player_client=ios,android,web'], True),
                    (fallback_fmt, ['--merge-output-format', 'mp4'], ['--extractor-args', 'youtube:player_client=tv_embedded,ios,web'], False),
                ]
                output = None
                if karaoke_cookie_file:
                    common_flags.extend(['--cookies', karaoke_cookie_file])
                    attempts = [(yt_format, merge_flags, [], True),
                                (fallback_fmt, ['--merge-output-format', 'mp4'], [], False)]
                    common_flags.remove('--no-warnings')
                last_err = None
                for attempt_idx, (fmt_str, m_flags, extra_flags, want_thumb) in enumerate(attempts, 1):
                    if attempt_idx > 1:
                        update('running', f'Video {number} von {len(ids)}: Wiederhole Download (Versuch {attempt_idx}/{len(attempts)}) ...')
                        for stale in folder.glob(video_id + '.*'):
                            stale.unlink(missing_ok=True)
                        time.sleep(1.5 * (attempt_idx - 1))
                    yt_cmd = [
                        *common_flags,
                        '--format', fmt_str,
                        *m_flags,
                        *extra_flags,
                        '--print', 'after_move:filepath', '--write-info-json',
                    ]
                    if want_thumb:
                        yt_cmd.extend(['--write-thumbnail', '--convert-thumbnails', thumb_ext])
                    yt_cmd.extend(['--output', str(prefix) + '.%(ext)s', '--', 'https://www.youtube.com/watch?v=' + youtube_id])
                    res = subprocess.run(yt_cmd, capture_output=True, text=True, timeout=3600, check=False)
                    if res.returncode == 0:
                        output = res
                        break
                    error_text = (res.stderr or res.stdout or '').lower()
                    if 'not a bot' in error_text:
                        raise RuntimeError('YouTube Bot-Schutz: YouTube akzeptiert die Sitzung nicht. Server-Anmeldung in der Karaoke-Verwaltung prüfen.')
                    if 'http error 429' in error_text or 'too many requests' in error_text:
                        raise RuntimeError('YouTube Rate-Limit (HTTP 429). Bitte später erneut versuchen.')
                    if karaoke_cookie_file:
                        if 'requested format is not available' in error_text and attempt_idx == 1:
                            continue
                        for marker, reason in (
                            ('javascript runtime', 'JavaScript-Laufzeit für yt-dlp auf dem Server prüfen.'),
                            ('challenge solving failed', 'Der YouTube-Player konnte nicht verarbeitet werden. yt-dlp und JavaScript-Laufzeit prüfen.'),
                            ('cookies are no longer valid', 'YouTube-Anmeldecookies sind nicht mehr gültig. Sitzung neu hinterlegen.'),
                            ('sign in', 'YouTube verlangt eine Anmeldung. Server-Sitzung prüfen.'),
                            ('private video', 'Das Video ist privat.'),
                            ('members-only', 'Das Video ist nur für Kanalmitglieder verfügbar.'),
                            ('video unavailable', 'Dieses Video ist nicht verfügbar.'),
                            ('requested format is not available', 'Kein passendes Video-/Audioformat verfügbar.'),
                            ('http error 403', 'YouTube hat den Medienabruf abgelehnt (HTTP 403).'),
                            ('ffmpeg', 'Fehler bei der Medienverarbeitung mit FFmpeg.'),
                            ('no space left', 'Kein freier Speicherplatz auf dem Server.'),
                            ('timed out', 'Zeitüberschreitung beim Abruf.'),
                        ):
                            if marker in error_text:
                                raise RuntimeError(f'YouTube-Import: {reason}')
                        raise RuntimeError(f'YouTube-Import: Unbekannter Downloaderfehler (Exit-Code {res.returncode}).')
                    last_err = (res.stderr or res.stdout or f'exit {res.returncode}').strip()[-400:]
                    logger.warning('YouTube import attempt %d/%d failed for %s: %s', attempt_idx, len(attempts), youtube_id, last_err)
                if output is None:
                    raise RuntimeError(f'yt-dlp fehlgeschlagen nach {len(attempts)} Versuchen: {last_err}')
                reported_paths = [Path(line.strip()) for line in (output.stdout or '').splitlines() if line.strip()]
                path = next((p for p in reported_paths if p.is_file() and p.suffix.lower() in {'.webm', '.mp4'}), None)
                if path is None:
                    for cand_ext in ('.webm', '.mp4'):
                        cand = prefix.with_suffix(cand_ext)
                        if cand.is_file():
                            path = cand
                            break
                if path is None:
                    # Falls yt-dlp in .mkv gemergt hat, verlustfrei nach .webm/.mp4 remuxen oder ablehnen
                    mkv_cand = prefix.with_suffix('.mkv')
                    if mkv_cand.is_file():
                        remux_target = prefix.with_suffix('.webm' if yt_fmt_pref == 'webm_prefer' else '.mp4')
                        remux = subprocess.run(['ffmpeg', '-nostdin', '-y', '-loglevel', 'error', '-i', str(mkv_cand), '-c', 'copy', str(remux_target)], capture_output=True, text=True, timeout=600)
                        if remux.returncode == 0 and remux_target.is_file():
                            path = remux_target
                        else:
                            remux_target.unlink(missing_ok=True)
                            remux_mp4 = prefix.with_suffix('.mp4')
                            remux2 = subprocess.run(['ffmpeg', '-nostdin', '-y', '-loglevel', 'error', '-i', str(mkv_cand), '-c', 'copy', str(remux_mp4)], capture_output=True, text=True, timeout=600)
                            if remux2.returncode == 0 and remux_mp4.is_file():
                                path = remux_mp4
                        mkv_cand.unlink(missing_ok=True)
                metadata_path = prefix.with_suffix('.info.json')
                if path is None or not path.is_file() or path.stat().st_size > 2 * 1024**3:
                    raise ValueError('Videodatei fehlt oder ist zu gro\u00df.')
                info = json.loads(metadata_path.read_text(encoding='utf-8'))
                title = str(info.get('title') or 'YouTube-Video')[:100]
                description = str(info.get('description') or '')[:5000]
                tags = json.dumps([str(tag)[:100] for tag in (info.get('tags') or [])[:100]], ensure_ascii=False)
                from modules.karaoke_processor import parse_song_metadata
                parsed_song, parsed_artist = parse_song_metadata(title)
                yt_track = str(info.get('track') or '').strip()[:200]
                yt_artist = str(info.get('artist') or '').strip()[:120]
                song_title_val = yt_track or parsed_song
                song_artist_val = yt_artist or parsed_artist
                auto_preset = yt_storage_cfg.get('auto_compress_preset') or ''
                auto_job_id = None
                is_short_flag = 1 if (kind == 'short' or youtube_id in short_ids) and not podcast_id else 0
                with database() as db:
                    db.execute('INSERT INTO videos(id,channel_id,filename,title,description,visibility,youtube_id,tags,is_short,song_title,song_artist) VALUES (?,?,?,?,?,?,?,?,?,?,?)', (video_id, channel_id, path.name, title, description, 'private', youtube_id, tags, is_short_flag, song_title_val, song_artist_val))
                    if podcast_id:
                        db.execute("INSERT OR IGNORE INTO podcast_episodes(podcast_id,video_id,position) SELECT ?,?,CASE WHEN (SELECT add_position FROM podcasts WHERE id=?)='top' THEN COALESCE(MIN(position),0)-1 ELSE COALESCE(MAX(position),-1)+1 END FROM podcast_episodes WHERE podcast_id=?", (podcast_id, video_id, podcast_id, podcast_id))
                    db.execute('UPDATE youtube_import_jobs SET imported=imported+1 WHERE id=?', (job_id,))
                    if auto_preset:
                        try:
                            auto_job_id = enqueue_compression(db, video_id, auto_preset, False, database, lambda: DATA, start_worker=False)
                        except Exception:
                            logger.warning('Auto-Komprimierung für YouTube-Import %s konnte nicht eingereiht werden', video_id)
                if auto_job_id:
                    from modules.storage_compression import dispatch_compression_jobs
                    dispatch_compression_jobs([auto_job_id], database, lambda: DATA)
                thumbnail_file = next((prefix.with_suffix(s) for s in (f'.{thumb_ext}', '.webp', '.jpg', '.png') if prefix.with_suffix(s).is_file()), None)
                try:
                    if thumbnail_file is not None and thumbnail_file.is_file() and thumbnail_file.stat().st_size <= 8 * 1024**2:
                        image_folder = DATA / 'images'
                        image_folder.mkdir(exist_ok=True)
                        image_name = video_id + '-' + secrets.token_hex(16) + '.' + thumb_ext
                        with Image.open(thumbnail_file) as preview:
                            preview.thumbnail((1280, 1280))
                            if thumb_ext == 'webp':
                                preview.convert('RGB').save(image_folder / image_name, 'WEBP', quality=82, method=4)
                            else:
                                preview.convert('RGB').save(image_folder / image_name, 'JPEG', quality=88)
                        with database() as db:
                            db.execute('UPDATE videos SET thumbnail=? WHERE id=?', (image_name, video_id))
                except (OSError, ValueError, Image.DecompressionBombError):
                    logger.warning('YouTube thumbnail could not be imported')
                finally:
                    for s in ('.webp', '.jpg', '.jpeg', '.png'):
                        prefix.with_suffix(s).unlink(missing_ok=True)
                try:
                    generate_thumbnails(video_id, path)
                except Exception:
                    logger.exception('YouTube preview generation failed')
                if karaoke_prepare:
                    try:
                        from modules.karaoke_processor import enqueue_karaoke_job
                        from modules.karaoke_sources import effective_live_engine
                        k_mode = 'light'
                        with database() as db:
                            kr = db.execute("SELECT state FROM karaoke_channels WHERE channel_id=?", (channel_id,)).fetchone()
                            if kr:
                                k_mode = (json.loads(kr['state']) or {}).get('engine', 'light')
                            k_mode = effective_live_engine(db, channel_id, k_mode)
                        enqueue_karaoke_job(
                            DATA / 'videos',
                            video_id,
                            path,
                            song_title_val or title,
                            artist=song_artist_val,
                            mode=k_mode,
                            channel_id=channel_id,
                            ai_lyrics_fallback=True,
                        )
                    except Exception:
                        logger.warning('Karaoke-Aufbereitung für YouTube-Import %s konnte nicht gestartet werden', video_id)
                from modules.cache_layer import invalidate_feed_cache
                invalidate_feed_cache()
            except Exception as exc:
                logger.exception('YouTube import failed for %s', youtube_id)
                last_error_msg = str(exc).strip()[:600] or type(exc).__name__
                with database() as db:
                    db.execute('UPDATE youtube_import_jobs SET failed=failed+1, message=? WHERE id=?', (last_error_msg, job_id))
                for file in folder.glob(video_id + '.*'):
                    file.unlink(missing_ok=True)
            finally:
                prefix.with_suffix('.info.json').unlink(missing_ok=True)
        if len(ids) == 1 and last_error_msg:
            update('failed', last_error_msg)
        elif last_error_msg:
            update('completed', f'Import abgeschlossen (mit Fehlern): {last_error_msg}')
        else:
            update('completed', 'Import abgeschlossen.')
    except Exception as exc:
        logger.exception('YouTube import job failed')
        err_detail = str(exc).strip()[:500] or type(exc).__name__
        update('failed', f'YouTube-Import fehlgeschlagen: {err_detail}')


@app.post('/api/youtube-import')
def start_youtube_import(request: Request, url: str = Form(...), kind: str = Form(...), podcast_id: int = Form(0), import_playlist_info: bool = Form(False), karaoke_prepare: bool = Form(False)):
    user = current(request)
    if not user:
        raise HTTPException(401, 'Bitte anmelden.')
    channel = active_channel(request, user)
    require_channel_role(channel, {'owner', 'admin', 'uploader'})
    if kind == 'playlist':
        require_channel_role(channel, {'owner', 'admin'})
        with database() as db:
            if not db.execute('SELECT 1 FROM podcasts WHERE id=? AND channel_id=?', (podcast_id, channel['id'])).fetchone():
                raise HTTPException(404, 'Podcast nicht gefunden.')
    elif podcast_id:
        raise HTTPException(422)
    canonical = youtube_import_url(url, kind)
    job_id = secrets.token_hex(16)
    with database() as db:
        db.execute("BEGIN IMMEDIATE")
        if db.execute("SELECT 1 FROM youtube_import_jobs WHERE status IN ('queued','running') LIMIT 1").fetchone():
            raise HTTPException(409, 'Es l\u00e4uft bereits ein YouTube-Import.')
        db.execute("INSERT INTO youtube_import_jobs(id,user_id,channel_id,status) VALUES (?,?,?,'queued')", (job_id, user['id'], channel['id']))
    threading.Thread(target=run_youtube_import, args=(job_id, canonical, kind, channel['id'], podcast_id or None, import_playlist_info, karaoke_prepare), daemon=True).start()
    return JSONResponse({'id': job_id})


@app.get('/api/youtube-import/{job_id}')
def youtube_import_status(job_id: str, request: Request):
    user = current(request)
    if not user or not re.fullmatch(r'[a-f0-9]{32}', job_id):
        raise HTTPException(404)
    with database() as db:
        job = db.execute('SELECT status,message,imported,skipped,failed FROM youtube_import_jobs WHERE id=? AND user_id=?', (job_id, user['id'])).fetchone()
    if not job:
        raise HTTPException(404)
    return JSONResponse(dict(job), headers={'Cache-Control': 'no-store'})


@app.post('/api/videos/upload')
async def upload_video(request: Request, ext: str = '', short: int = 0, livestream: int = 0,
                       channel_id: int | None = None):
    user = current(request)
    if not user:
        raise HTTPException(401, 'Bitte erneut bei SAL Videos anmelden.')
    if ext not in {'mp4', 'webm'}:
        raise HTTPException(422, 'Nur MP4- und WebM-Dateien werden unterstützt.')
    channel = active_channel(request, user)
    if not channel:
        raise HTTPException(403, 'Bitte zuerst einen Kanal erstellen oder auswählen.')
    recording_title = 'Unbenanntes Video'
    if livestream:
        if livestream != 1 or ext != 'webm' or short or channel_id is None:
            raise HTTPException(422, 'Ungültige Livestream-Aufnahme.')
        require_channel_role(channel, {'owner', 'admin'})
        if channel['id'] != channel_id:
            raise HTTPException(409, 'Der aktive Kanal wurde gewechselt.')
        with database() as db:
            settings = db.execute('SELECT title FROM channel_live_settings WHERE channel_id=?', (channel_id,)).fetchone()
        recording_title = (settings['title'].strip() if settings else '') or 'Livestream-Aufnahme'
    is_admin_actor = bool(user['is_admin'] or request.session.get('admin_until', 0) > time.time())
    max_upload_bytes = 2 * 1024**3
    storage_remaining_bytes = None
    if not is_admin_actor:
        from modules.packages import compute_user_storage_and_video_usage, effective_user_entitlements
        with database() as db:
            ent = effective_user_entitlements(db, int(user['id']))
            used_bytes, vid_count, _ = compute_user_storage_and_video_usage(db, int(user['id']), DATA)
        if vid_count >= int(ent['video_limit']):
            raise HTTPException(403, f'Dein Videolimit ({ent["video_limit"]} Videos) ist erreicht. Buche unter Mitgliedschaften ein größeres Paket.')
        storage_remaining_bytes = max(0, int(ent['storage_limit_bytes']) - used_bytes)
        if storage_remaining_bytes <= 0:
            raise HTTPException(403, f'Dein Speicherlimit ({ent["storage_gb"]} GB) ist erreicht. Buche unter Mitgliedschaften mehr Speicherplatz.')
        max_upload_bytes = min(int(ent['max_upload_bytes']), 20 * 1024**3)
    video_id = secrets.token_hex(16)
    folder = DATA / 'videos'
    path = folder / (video_id + '.' + ext)
    count, signature = 0, b''
    created = False

    def remove_partial():
        if created:
            try:
                path.unlink(missing_ok=True)
            except OSError:
                logger.exception('Could not remove partial video upload %s', video_id)

    try:
        folder.mkdir(exist_ok=True)
        with path.open('xb') as output:
            created = True
            async for chunk in request.stream():
                count += len(chunk)
                if count > max_upload_bytes:
                    raise HTTPException(413, f'Das Video überschreitet das Upload-Limit ({max_upload_bytes // (1024 * 1024)} MB).')
                if storage_remaining_bytes is not None and count > storage_remaining_bytes:
                    raise HTTPException(413, 'Nicht genügend freier Speicherplatz in deinem Paket für dieses Video.')
                if len(signature) < 16:
                    signature = (signature + chunk)[:16]
                output.write(chunk)
        valid = (ext == 'mp4' and len(signature) >= 12 and signature[4:8] == b'ftyp') or (ext == 'webm' and signature.startswith(b'\x1a\x45\xdf\xa3'))
        if not valid:
            raise HTTPException(422, 'Ungültige Videodatei.')
        if short not in (0, 1):
            raise HTTPException(422, 'Ung\u00fcltiger Videotyp.')
        if short:
            try:
                probe = await asyncio.to_thread(subprocess.run, ['ffprobe', '-v', 'error', '-show_entries', 'format=duration', '-of', 'default=noprint_wrappers=1:nokey=1', str(path)], capture_output=True, text=True, timeout=30)
                duration = float(probe.stdout.strip()) if probe.returncode == 0 else 0
            except (OSError, ValueError, subprocess.TimeoutExpired):
                duration = 0
            if not 0 < duration <= 180:
                raise HTTPException(422, 'Short Videos m\u00fcssen lesbar und h\u00f6chstens 180 Sekunden lang sein.')
        auto_upload_job_id = None
        with database() as db:
            db.execute('INSERT INTO videos(id,channel_id,filename,title,is_short,is_livestream_recording,visibility) VALUES (?,?,?,?,?,?,?)',
                       (video_id, channel['id'], path.name, recording_title, short, livestream, 'private'))
            try:
                from modules.storage_compression import enqueue_compression, get_compression_policy_settings
                pol = get_compression_policy_settings(db)
                up_preset = pol.get('upload_auto_compress_preset') or ''
                if up_preset and not livestream:
                    auto_upload_job_id = enqueue_compression(db, video_id, up_preset, False, database, lambda: DATA, start_worker=False)
            except Exception:
                logger.warning('Auto-Komprimierung nach Upload für %s konnte nicht eingereiht werden', video_id)
        if auto_upload_job_id:
            from modules.storage_compression import dispatch_compression_jobs
            dispatch_compression_jobs([auto_upload_job_id], database, lambda: DATA)
        from modules.cache_layer import invalidate_feed_cache
        invalidate_feed_cache()
    except OSError as exc:
        logger.exception('Video upload could not be stored')
        remove_partial()
        if exc.errno in {errno.ENOSPC, getattr(errno, 'EDQUOT', errno.ENOSPC)}:
            raise HTTPException(507, 'Nicht genügend Speicherplatz für das Video.') from exc
        raise HTTPException(500, 'Die Videodatei konnte nicht gespeichert werden. Bitte Speicher und Zugriffsrechte auf dem Server prüfen.') from exc
    except sqlite3.Error as exc:
        logger.exception('Video upload could not be registered in the database')
        remove_partial()
        raise HTTPException(500, 'Das Video konnte nicht in der Datenbank gespeichert werden. Bitte das Serverprotokoll prüfen.') from exc
    except BaseException:
        remove_partial()
        raise
    warning = ''
    try:
        await asyncio.to_thread(generate_thumbnails, video_id, path)
    except (OSError, sqlite3.Error):
        logger.exception('Video %s was saved but thumbnail generation failed', video_id)
        warning = 'Das Video wurde gespeichert, aber die Vorschaubilder konnten nicht erstellt werden. Bitte Server-Speicher und Zugriffsrechte prüfen.'
    return JSONResponse({'id': video_id, 'warning': warning}, headers={'Cache-Control': 'no-store'})

def generate_thumbnails(video_id, path):
    folder = DATA / 'images'
    folder.mkdir(exist_ok=True)
    if path is None:
        token = jwt.encode({'iss':'sal-videos', 'aud':'sal-cloud-stream', 'video_id':video_id,
                            'exp':int(time.time()) + 300}, os.environ['SAL_VIDEO_SSO_SECRET'], algorithm='HS256')
        source = 'http://suite:8081/cloud/video-stream'
        input_args = ['-protocol_whitelist', 'http,tcp', '-headers', 'Authorization: Bearer ' + token + '\r\n', '-i', source]
    else:
        input_args = ['-protocol_whitelist', 'file,pipe', '-i', str(path)]
    seconds_list = [0, 1, 3]
    try:
        probe_args = ['ffprobe', '-v', 'error', '-show_entries', 'format=duration', '-of', 'default=noprint_wrappers=1:nokey=1'] + input_args
        probe = subprocess.run(probe_args, capture_output=True, text=True, timeout=20)
        duration = float(probe.stdout.strip()) if probe.returncode == 0 else 0
        if 0 < duration < 864000:
            seconds_list = [round(duration * ratio, 3) for ratio in (0.1, 0.5, 0.9)]
    except (OSError, subprocess.TimeoutExpired, ValueError):
        pass
    thumb_ext = 'jpg'
    try:
        from modules.storage_compression import get_compression_policy_settings
        with database() as db:
            thumb_ext = 'webp' if get_compression_policy_settings(db).get('thumbnail_format', 'webp') == 'webp' else 'jpg'
    except Exception:
        thumb_ext = 'jpg'
    first = ''
    for index, seconds in enumerate(seconds_list):
        name = f'{video_id}-{index}.{thumb_ext}'
        try:
            extra = ['-c:v', 'libwebp', '-quality', '80'] if thumb_ext == 'webp' else []
            result = subprocess.run(['ffmpeg', '-nostdin', '-loglevel', 'error', '-ss', str(seconds)] + input_args + ['-frames:v', '1', '-vf', 'scale=640:-2'] + extra + ['-y', str(folder / name)], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=30)
            if (result.returncode != 0 or not (folder / name).is_file()) and thumb_ext == 'webp':
                name = f'{video_id}-{index}.jpg'
                result = subprocess.run(['ffmpeg', '-nostdin', '-loglevel', 'error', '-ss', str(seconds)] + input_args + ['-frames:v', '1', '-vf', 'scale=640:-2', '-y', str(folder / name)], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=30)
            if result.returncode == 0 and (folder / name).is_file() and not first:
                first = name
        except (OSError, subprocess.TimeoutExpired):
            pass
    if first:
        with database() as db:
            db.execute('UPDATE videos SET thumbnail=? WHERE id=? AND thumbnail=?', (first, video_id, ''))
        from modules.cache_layer import invalidate_media_meta, invalidate_feed_cache
        invalidate_media_meta(video_id=video_id)
        invalidate_feed_cache()

@app.post('/api/videos/{video_id}/generate-thumbnails')
async def regenerate_thumbnails(video_id: str, request: Request):
    video = video_access(video_id, request, owner=True)
    path = None if video['cloud_item_id'] else DATA / 'videos' / video['filename']
    if path is not None and (not re.fullmatch(video_id + r'\.(mp4|webm)', video['filename']) or not path.is_file()):
        raise HTTPException(404, 'Videodatei nicht gefunden.')
    await asyncio.to_thread(generate_thumbnails, video_id, path)
    return JSONResponse({'ok':True})

def video_access(video_id, request, owner=False):
    if not re.fullmatch(r'[a-f0-9]{32}', video_id):
        raise HTTPException(404)
    user = current(request)
    with database() as db:
        video = db.execute('SELECT videos.*, channels.user_id FROM videos JOIN channels ON channels.id=videos.channel_id WHERE videos.id=?', (video_id,)).fetchone()
        if video:
            require_channel_visibility(db, video['channel_id'], user)
        role = channel_role(db, video['channel_id'], user['id']) if video and user else None
        from modules.channel_club import club_video_access
        from modules.karaoke import karaoke_video_is_active
        member_view = bool(video and video['visibility'] != 'public' and not owner and
                           club_video_access(db, video['channel_id'], video_id, user['id'] if user else None))
        karaoke_view = bool(video and video['visibility'] != 'public' and not owner and
                            karaoke_video_is_active(db, video_id))
        priv_movie_row = db.execute("SELECT value FROM video_settings WHERE key='sal_movies_show_private'").fetchone() if (video and video['is_movie'] and video['visibility'] != 'public') else None
        private_movie_view = bool(priv_movie_row and str(priv_movie_row['value'] or '') == '1')
    privileged = bool(user and not request.session.get('impersonator_id') and (user['is_admin'] or request.session.get('admin_until', 0) > time.time()))
    can_edit = privileged or role in {'owner', 'admin', 'uploader'}
    can_view = privileged or role in {'owner', 'admin', 'manager', 'uploader', 'moderator'}
    if not video or (owner and not can_edit) or (not owner and video['visibility'] != 'public' and not (can_view or member_view or karaoke_view or private_movie_view)):
        raise HTTPException(404)
    if not owner and video['is_movie'] and not can_view:
        from modules.subscriptions import effective_membership
        with database() as db:
            eff = effective_membership(db, user['id']) if user else {'is_vip': False}
        if not eff['is_vip']:
            raise HTTPException(403, 'Dieser Film ist exklusiv für SAL Movies (VIP-Abo erforderlich).')
    return video

@app.get('/api/videos/{video_id}/edit')
def edit_video_data(video_id: str, request: Request):
    video = video_access(video_id, request, owner=True)
    folder = DATA / 'images'
    candidates = sorted(p.name for p in folder.glob(video_id + '-*.*') if re.fullmatch(re.escape(video_id) + r'-(?:[0-2]|[a-f0-9]{32})\.(?:jpg|webp)', p.name)) if folder.exists() else []
    if video['thumbnail'] and video['thumbnail'] not in candidates:
        candidates.append(video['thumbnail'])
    return JSONResponse({'id': video_id, 'title': video['title'], 'description': video['description'], 'visibility': video['visibility'], 'tags': video['tags'], 'is_short': bool(video['is_short']), 'thumbnail': video['thumbnail'], 'candidates': candidates}, headers={'Cache-Control': 'no-store'})

@app.get('/api/videos/{video_id}/thumbnail')
def video_thumbnail(video_id: str, request: Request, candidate: str = ''):
    if not re.fullmatch(r'[a-f0-9]{32}', video_id):
        raise HTTPException(404)
    with database() as db:
        video = db.execute("""SELECT v.thumbnail FROM videos v JOIN channels c ON c.id=v.channel_id
                            WHERE v.id=? AND v.visibility='public' AND v.is_movie=0
                            AND c.channel_visibility<>'private'""", (video_id,)).fetchone()
    if not video or candidate:
        video = video_access(video_id, request)
    name = candidate or video['thumbnail']
    if not re.fullmatch(re.escape(video_id) + r'-(?:[0-2]|[a-f0-9]{32})\.(?:jpg|webp)', name):
        raise HTTPException(404)
    path = DATA / 'images' / name
    if not path.is_file():
        raise HTTPException(404)
    mt = 'image/webp' if name.endswith('.webp') else 'image/jpeg'
    return FileResponse(path, media_type=mt, headers={'Cache-Control': 'private, no-store', 'X-Content-Type-Options': 'nosniff'})

@app.get('/api/videos/{video_id}/preview.jpg')
def video_preview_image(video_id: str):
    from io import BytesIO
    from PIL import ImageDraw, ImageOps
    with database() as db:
        row = db.execute("""SELECT v.thumbnail FROM videos v JOIN channels c ON c.id=v.channel_id
                            WHERE v.id=? AND v.visibility='public' AND c.channel_visibility='public'
                            AND v.is_movie=0""", (video_id,)).fetchone()
    if not row:
        raise HTTPException(404)
    name = row['thumbnail'] or ''
    candidates = [DATA / 'site-logo.png']
    if re.fullmatch(r'[a-f0-9]{32}', video_id) and re.fullmatch(re.escape(video_id) + r'-(?:[0-2]|[a-f0-9]{32})\.(?:jpg|webp)', name):
        candidates.insert(0, DATA / 'images' / name)
    for path in candidates:
        try:
            with Image.open(path) as source:
                image = ImageOps.fit(source.convert('RGB'), (1200, 630), method=Image.Resampling.LANCZOS)
            break
        except (OSError, ValueError):
            continue
    else:
        image = Image.new('RGB', (1200, 630), '#141414')
        ImageDraw.Draw(image).polygon([(495, 165), (495, 465), (765, 315)], fill='#ef1648')
    output = BytesIO()
    image.save(output, 'JPEG', quality=86, optimize=True)
    return Response(content=output.getvalue(), media_type='image/jpeg', headers={'Cache-Control': 'public, max-age=3600'})


@app.post('/api/videos/{video_id}/thumbnail')
def upload_thumbnail(video_id: str, request: Request, image: UploadFile = File(...)):
    video_access(video_id, request, owner=True)
    folder = DATA / 'images'
    folder.mkdir(exist_ok=True)
    thumb_ext = 'webp'
    try:
        from modules.storage_compression import get_compression_policy_settings
        with database() as db:
            thumb_ext = 'webp' if get_compression_policy_settings(db).get('thumbnail_format', 'webp') == 'webp' else 'jpg'
    except Exception:
        thumb_ext = 'jpg'
    name = video_id + '-' + secrets.token_hex(16) + '.' + thumb_ext
    save_image(image, folder / name)
    with database() as db:
        db.execute('UPDATE videos SET thumbnail=? WHERE id=?', (name, video_id))
    from modules.cache_layer import invalidate_media_meta, invalidate_feed_cache
    invalidate_media_meta(video_id=video_id)
    invalidate_feed_cache()
    return JSONResponse({'thumbnail': name})

def _notify_video_published_mail(request: Request, video_id: str) -> None:
    from modules.mail_service import dispatch_mail_event_async, resolve_public_base_url
    with database() as db:
        cur = db.execute(
            "UPDATE videos SET mail_notified=1 WHERE id=? AND visibility='public' AND COALESCE(mail_notified,0)=0",
            (video_id,),
        )
        if not cur.rowcount:
            return
        row = db.execute(
            "SELECT v.id, v.title, v.is_short, v.channel_id, c.title AS channel_title, c.user_id AS owner_uid "
            "FROM videos v JOIN channels c ON c.id=v.channel_id WHERE v.id=?",
            (video_id,),
        ).fetchone()
        if not row:
            return
        base_url = resolve_public_base_url(request, db, PREFIX)
    is_short = bool(row['is_short'])
    dispatch_mail_event_async(
        database,
        'new_upload',
        channel_id=int(row['channel_id']),
        exclude_user_id=int(row['owner_uid']),
        context={
            'channel_title': row['channel_title'],
            'video_title': row['title'],
            'kind': 'Short' if is_short else 'Video',
            'rel_url': f'/shorts?start={row["id"]}' if is_short else f'/watch/{row["id"]}',
        },
        base_url=base_url,
    )


@app.post('/api/videos/{video_id}/details')
def video_details(video_id: str, request: Request, title: str = Form(...), description: str = Form(''), visibility: str = Form('private'), thumbnail: str = Form(''), tags: str | None = Form(None), karaoke_prepare: bool = Form(False)):
    user = current(request)
    if not user:
        raise HTTPException(401)
    description = description.replace('\r\n', '\n').replace('\r', '\n')
    if not 1 <= len(title.strip()) <= 100:
        raise HTTPException(422, 'Der Titel muss zwischen 1 und 100 Zeichen lang sein.')
    if len(description) > 5000:
        raise HTTPException(422, 'Die Beschreibung darf h\u00f6chstens 5000 Zeichen enthalten.')
    if visibility not in {'private', 'public'}:
        raise HTTPException(422, 'Ung\u00fcltige Sichtbarkeit.')
    if thumbnail and (not re.fullmatch(re.escape(video_id) + r'-(?:[0-2]|[a-f0-9]{32})\.(?:jpg|webp)', thumbnail) or not (DATA / 'images' / thumbnail).is_file()):
        raise HTTPException(422, 'Ungültiges Vorschaubild.')
    video = video_access(video_id, request, owner=True)
    stored_tags = video['tags'] if tags is None else json.dumps([t.strip()[:100] for t in tags.split(',') if t.strip()][:100], ensure_ascii=False)
    from modules.karaoke_processor import parse_song_metadata
    parsed_song, parsed_artist = parse_song_metadata(title.strip())
    cur_song = (video['song_title'] if 'song_title' in video.keys() else '') or ''
    cur_artist = (video['song_artist'] if 'song_artist' in video.keys() else '') or ''
    new_song = cur_song or (parsed_song if parsed_artist or karaoke_prepare else '')
    new_artist = cur_artist or parsed_artist
    with database() as db:
        from modules.channel_club import check_publication
        check_publication(db, [video_id], visibility)
        result = db.execute('UPDATE videos SET title=?, description=?, published_at=CASE WHEN ?=char(112,117,98,108,105,99) AND published_at IS NULL THEN CURRENT_TIMESTAMP ELSE published_at END, visibility=?, thumbnail=CASE WHEN ? = "" THEN thumbnail ELSE ? END, tags=?, song_title=?, song_artist=? WHERE id=?', (title.strip(), description, visibility, visibility, thumbnail, thumbnail, stored_tags, new_song, new_artist, video_id))
        if not result.rowcount:
            raise HTTPException(404)
    from modules.cache_layer import invalidate_media_meta, invalidate_feed_cache
    invalidate_media_meta(video_id=video_id)
    invalidate_feed_cache()
    if karaoke_prepare:
        try:
            from modules.karaoke_processor import enqueue_karaoke_job
            k_mode = 'light'
            with database() as db:
                kr = db.execute("SELECT state FROM karaoke_channels WHERE channel_id=?", (video['channel_id'],)).fetchone()
                if kr:
                    k_mode = (json.loads(kr['state']) or {}).get('engine', 'light')
            vpath = DATA / 'videos' / (video['filename'] or '')
            if vpath.is_file():
                enqueue_karaoke_job(DATA / 'videos', video_id, vpath, new_song or title.strip(), artist=new_artist, mode=k_mode, channel_id=video['channel_id'])
        except Exception:
            logger.warning('Karaoke-Aufbereitung für Upload %s konnte nicht gestartet werden', video_id)
    if visibility == 'public':
        _notify_video_published_mail(request, video_id)
    return JSONResponse({'ok': True})


@app.post('/api/studio/videos/{video_id}/song-meta')
async def studio_update_song_meta(video_id: str, request: Request):
    video = video_access(video_id, request, owner=True)
    data = await request.json()
    from modules.karaoke_processor import parse_song_metadata
    if data.get('autodetect'):
        s_val, a_val = parse_song_metadata(video['title'] or '')
    else:
        s_val = str(data.get('song_title') or '').strip()[:200]
        a_val = str(data.get('song_artist') or '').strip()[:120]
    with database() as db:
        db.execute('UPDATE videos SET song_title=?, song_artist=? WHERE id=?', (s_val, a_val, video_id))
        kr = db.execute('SELECT state FROM karaoke_channels WHERE channel_id=?', (video['channel_id'],)).fetchone()
        if kr:
            try:
                cfg = json.loads(kr['state'])
                if 'tracks' in cfg and video_id in cfg['tracks']:
                    cfg['tracks'][video_id] = {'song': s_val or video['title'], 'artist': a_val}
                    db.execute('UPDATE karaoke_channels SET state=? WHERE channel_id=?', (json.dumps(cfg, ensure_ascii=False), video['channel_id']))
            except Exception:
                pass
    return JSONResponse({'ok': True, 'song_title': s_val, 'song_artist': a_val})


@app.post('/api/studio/karaoke/autodetect-all')
def studio_karaoke_autodetect_all(request: Request):
    user = current(request)
    if not user:
        raise HTTPException(401)
    channel = active_channel(request, user)
    if not channel:
        raise HTTPException(404, 'Kein Kanal ausgewählt.')
    require_channel_role(channel, {'owner', 'admin', 'uploader'})
    from modules.karaoke_processor import parse_song_metadata
    updated = 0
    with database() as db:
        rows = db.execute('SELECT id, title, song_title, song_artist FROM videos WHERE channel_id=? AND is_short=0', (channel['id'],)).fetchall()
        for r in rows:
            if (r['song_title'] or '').strip() and (r['song_artist'] or '').strip():
                continue
            s_val, a_val = parse_song_metadata(r['title'] or '')
            if s_val or a_val:
                db.execute('UPDATE videos SET song_title=?, song_artist=? WHERE id=?', (s_val, a_val, r['id']))
                updated += 1
    return JSONResponse({'ok': True, 'updated': updated, 'total': len(rows)})

@app.get('/watch/{video_id}')
def watch(video_id: str, request: Request):
    user = current(request)
    with database() as db:
        from modules.features.sal_private_share import shared_player
        shared = shared_player(db, request, video_id, PREFIX)
        if shared is not None:
            return shared
        video = db.execute('SELECT videos.*, channels.user_id, channels.name AS channel_name, channels.title AS channel_title FROM videos JOIN channels ON channels.id=videos.channel_id WHERE videos.id=?', (video_id,)).fetchone()
        if video:
            channel_visibility = require_channel_visibility(db, video['channel_id'], user)
        role = channel_role(db, video['channel_id'], user['id']) if video and user else None
        from modules.channel_club import club_video_access
        member_view = bool(video and video['visibility'] != 'public' and
                           club_video_access(db, video['channel_id'], video_id, user['id'] if user else None))
        priv_movie_row = db.execute("SELECT value FROM video_settings WHERE key='sal_movies_show_private'").fetchone() if (video and video['is_movie'] and video['visibility'] != 'public') else None
        private_movie_view = bool(priv_movie_row and str(priv_movie_row['value'] or '') == '1')
    privileged = bool(user and not request.session.get('impersonator_id') and (user['is_admin'] or request.session.get('admin_until', 0) > time.time()))
    can_edit = privileged or role in {'owner', 'admin', 'uploader'}
    if not video or (video['visibility'] != 'public' and not (member_view or private_movie_view or privileged or role in {'owner', 'admin', 'manager', 'uploader', 'moderator'})):
        raise HTTPException(404)
    if video['is_movie'] and not (privileged or role in {'owner', 'admin', 'manager', 'uploader', 'moderator'}):
        from modules.subscriptions import effective_membership
        with database() as db:
            eff = effective_membership(db, user['id']) if user else {'is_vip': False}
        if not eff['is_vip']:
            gate = (
                f'<section class="card"><h2>🎬 {escape(video["title"])} – Exklusiv bei SAL Movies</h2>'
                f'<p>Dieser Film ist Teil von <strong>SAL Movies</strong> und steht exklusiv <strong>VIP-Mitgliedern</strong> '
                f'(sowie Mitgliedern einer VIP Familien- &amp; Freundesgruppe bis zu 10 Personen) zur Verfügung.</p>'
                f'<p><a class="button" href="{PREFIX}/memberships">💎 Jetzt VIP buchen (PayPal &amp; Vorkasse)</a> '
                f'<a class="button" href="{PREFIX}/movies">← Zurück zu SAL Movies</a></p></section>'
            )
            res = page(video['title'], gate, user['username'] if user else None)
            res.status_code = 403
            return res
    from interactions import render_watch
    body = render_watch(video, user, request, can_edit)
    social = None
    if video['visibility'] == 'public' and channel_visibility == 'public' and not video['is_movie']:
        req_proto = (request.headers.get('x-forwarded-proto') or request.url.scheme or 'https').split(',', 1)[0].strip()
        req_host = (request.headers.get('x-forwarded-host') or request.headers.get('host') or '').split(',', 1)[0].strip()
        if req_host:
            origin = f'{req_proto}://{req_host}'.rstrip('/')
        else:
            origin = os.environ.get('SAL_SUITE_URL', 'https://sal-sys.de').rstrip('/')
        is_direct = bool((request.headers.get('x-sal-direct-alias') or '').strip())
        pub_prefix = '' if is_direct else PREFIX
        canonical = f'{origin}{pub_prefix}/watch/{video_id}'
        description = ' '.join((video['description'] or '').split()) or f"{video['title']} auf SAL Videos ansehen."
        if len(description) > 160:
            description = description[:157].rstrip() + '...'
        social = {'title': video['title'], 'description': description, 'url': canonical,
                  'image': f'{origin}{pub_prefix}/api/videos/{video_id}/preview.jpg', 'card': 'summary_large_image'}
    response = page(video['title'], body, user['username'] if user else None, social=social)
    if video['visibility'] != 'public' or channel_visibility != 'public':
        response.headers['Cache-Control'] = 'private, no-store'
        response.headers['X-Robots-Tag'] = 'noindex'
    return response

@app.post('/api/embed/{video_id}/view')
def embed_video_count_view(video_id: str, request: Request):
    if not re.fullmatch(r'[a-f0-9]{32}', video_id):
        raise HTTPException(404)
    user = current(request)
    ip = (request.headers.get('x-forwarded-for') or request.headers.get('x-real-ip') or (request.client.host if request.client else 'guest')).split(',', 1)[0].strip()
    viewer_key = f"u:{user['id']}" if user else f"e:{hashlib.sha256(('embed-view:' + ip).encode()).hexdigest()[:24]}"
    with database() as db:
        v = db.execute("SELECT id, channel_id, view_boost FROM videos WHERE id=? AND visibility='public'", (video_id,)).fetchone()
        if not v:
            raise HTTPException(404)
        require_channel_visibility(db, v['channel_id'], user)
        from modules.account_dashboard import record_view
        record_view(db,video_id,viewer_key,request,"Embed")
        vc = db.execute("SELECT count(*) FROM video_views WHERE video_id=?", (video_id,)).fetchone()[0] + int(v['view_boost'] or 0)
    return JSONResponse({'ok': True, 'view_count': int(vc)}, headers={'Cache-Control': 'no-store'})


@app.get('/embed/{video_id}')
def embed_video(video_id: str, request: Request, interactive: int = 0, details: bool = False):
    if not re.fullmatch(r'[a-f0-9]{32}', video_id):
        raise HTTPException(404)
    user = current(request)
    with database() as db:
        video = db.execute(
            """SELECT v.id, v.channel_id, v.title, v.description, v.created_at, v.published_at, v.view_boost, c.title AS channel_title,
                      (SELECT count(*) FROM video_views vv WHERE vv.video_id=v.id) + v.view_boost AS view_count,
                      (SELECT count(*) FROM video_reactions vr WHERE vr.video_id=v.id AND vr.value=1) AS like_count,
                      (SELECT count(*) FROM video_reactions vr WHERE vr.video_id=v.id AND vr.value=-1) AS dislike_count,
                      (SELECT count(*) FROM video_comments vc WHERE vc.video_id=v.id) AS comment_count
               FROM videos v JOIN channels c ON c.id=v.channel_id
               WHERE v.id=? AND v.visibility='public'""",
            (video_id,),
        ).fetchone()
        if not video:
            raise HTTPException(404)
        require_channel_visibility(db, video['channel_id'], user)
        my_vote = 0
        comments = []
        if interactive:
            if user:
                mv = db.execute("SELECT value FROM video_reactions WHERE video_id=? AND user_id=?", (video_id, user['id'])).fetchone()
                my_vote = int(mv['value']) if mv else 0
            comments = db.execute(
                """SELECT vc.id, vc.body, vc.created_at, COALESCE(ch.title, u.username) AS author
                   FROM video_comments vc
                   JOIN users u ON u.id=vc.user_id
                   LEFT JOIN channels ch ON ch.id=vc.channel_id
                   WHERE vc.video_id=? AND vc.parent_id IS NULL
                   ORDER BY vc.id DESC LIMIT 20""",
                (video_id,),
            ).fetchall()
    title = escape(video['title'], quote=True)
    if not interactive:
        html = f'<!doctype html><html lang="de"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>{title} - SAL Videos</title><style>html,body{{margin:0;width:100%;height:100%;background:#000}}video{{width:100%;height:100%;object-fit:contain}}</style></head><body><video controls playsinline preload="metadata" poster="{PREFIX}/api/videos/{video_id}/thumbnail" src="{PREFIX}/media/{video_id}" aria-label="{title}"></video></body></html>'
        return HTMLResponse(html, headers={'Content-Security-Policy': "default-src 'none'; media-src 'self'; img-src 'self'; style-src 'unsafe-inline'; frame-ancestors *", 'X-Content-Type-Options': 'nosniff', 'Cache-Control': 'no-store'})

    comm_items = ''.join(
        f'<li class="c-item"><div class="c-head"><strong>{escape(c["author"])}</strong><span>{escape((c["created_at"] or "")[:16])}</span></div><p>{escape(c["body"])}</p></li>'
        for c in comments
    ) or '<li class="c-empty">Noch keine Kommentare.</li>'
    comment_form = (
        '<form id="em-cform" class="c-form"><input id="em-cinput" maxlength="3000" placeholder="Kommentar schreiben …" required><button type="submit">Senden</button></form>'
        if user else
        f'<p class="c-login">Zum Liken &amp; Kommentieren bitte <a href="{PREFIX}/watch/{video_id}" target="_blank" rel="noopener">bei SAL Videos anmelden ↗</a>.</p>'
    )
    details_html = ""
    if details:
        published = str(video["published_at"] or video["created_at"] or "")[:10]
        date_html = f'<time datetime="{escape(published, quote=True)}">Veröffentlicht: {escape(published)}</time>' if published else ""
        description = (video["description"] or "").strip()
        description_html = f'<p>{escape(description)}</p>' if description else ""
        if date_html or description_html:
            details_html = f'<section class="video-details" aria-label="Videodetails">{date_html}{description_html}</section>'
    html = f"""<!doctype html><html lang="de"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>{title} · SAL Videos</title><style>
*{{box-sizing:border-box}}html,body{{margin:0;background:#0f1324;color:#f8fafc;font:14px/1.45 system-ui,sans-serif}}
.player-wrap{{background:#000;width:100%;aspect-ratio:16/9}}
video{{width:100%;height:100%;display:block;object-fit:contain;background:#000}}
.bar{{display:flex;align-items:center;justify-content:space-between;gap:8px;flex-wrap:wrap;padding:10px 12px;border-top:1px solid #ffffff1c;background:#151a30}}
.meta{{font-size:12.5px;color:#cbd5e1;display:flex;align-items:center;gap:10px;flex-wrap:wrap}}
.actions{{display:flex;align-items:center;gap:6px;flex-wrap:wrap}}
.act-btn{{border:1px solid #ffffff2b;background:#1e2542;color:#f8fafc;border-radius:999px;padding:5px 11px;font:inherit;font-size:12.5px;font-weight:700;cursor:pointer;display:inline-flex;align-items:center;gap:5px;text-decoration:none}}
.act-btn:hover{{border-color:#f9b38e;color:#f9b38e}}
.act-btn.active{{background:#f9b38e;border-color:#f9b38e;color:#1e1326}}
.comments{{padding:10px 12px 14px;border-top:1px solid #ffffff1a;background:#12172b}}
.comments[hidden]{{display:none}}
.c-form{{display:flex;gap:6px;margin-bottom:10px}}
.c-form input{{flex:1;padding:7px 10px;border-radius:8px;border:1px solid #ffffff2b;background:#0b0f1e;color:#fff;font:inherit}}
.c-form button{{border:0;border-radius:8px;background:#f9b38e;color:#1e1326;font-weight:700;padding:7px 12px;cursor:pointer}}
.c-list{{list-style:none;margin:0;padding:0;display:grid;gap:8px;max-height:190px;overflow:auto}}
.c-item{{background:#19203a;border-radius:8px;padding:8px 10px}}
.c-head{{display:flex;justify-content:space-between;gap:8px;font-size:12px;color:#cbd5e1;margin-bottom:3px}}
.c-item p{{margin:0;font-size:13px;white-space:pre-wrap;overflow-wrap:anywhere}}
.c-empty,.c-login{{margin:0 0 8px;font-size:12.5px;color:#94a3b8}}
.c-login a{{color:#f9b38e;font-weight:700}}
.msg{{font-size:12px;color:#fbbf24;margin:4px 0 0}}
.video-details{{padding:12px;border-top:1px solid #ffffff1a;background:#151a30}}
.video-details time{{color:#cbd5e1;font-size:12.5px}}
.video-details p{{margin:6px 0 0;white-space:pre-wrap;overflow-wrap:anywhere}}
</style></head><body>
<div class="player-wrap"><video id="em-vid" controls playsinline preload="metadata" poster="{PREFIX}/api/videos/{video_id}/thumbnail" src="{PREFIX}/media/{video_id}" aria-label="{title}"></video></div>
<div class="bar">
  <div class="meta"><span>👁️ <strong id="em-views">{int(video["view_count"] or 0)}</strong> Aufrufe</span><span>· {escape(video["channel_title"])}</span></div>
  <div class="actions">
    <button type="button" class="act-btn{' active' if my_vote == 1 else ''}" id="em-like">👍 <span id="em-likes">{int(video["like_count"] or 0)}</span></button>
    <button type="button" class="act-btn{' active' if my_vote == -1 else ''}" id="em-dislike">👎 <span id="em-dislikes">{int(video["dislike_count"] or 0)}</span></button>
    <button type="button" class="act-btn" id="em-ctoggle">💬 <span id="em-ccount">{int(video["comment_count"] or 0)}</span></button>
    <a class="act-btn" href="{PREFIX}/watch/{video_id}" target="_blank" rel="noopener">SAL Videos ↗</a>
  </div>
</div>
{details_html}
<div id="em-comments" class="comments"{'' if details else ' hidden'}>
  {comment_form}
  <p id="em-msg" class="msg"></p>
  <ul id="em-clist" class="c-list">{comm_items}</ul>
</div>
<script>(function(){{
  const vid=document.getElementById('em-vid'),viewsEl=document.getElementById('em-views'),
        likeBtn=document.getElementById('em-like'),disBtn=document.getElementById('em-dislike'),
        likesEl=document.getElementById('em-likes'),disEl=document.getElementById('em-dislikes'),
        ctog=document.getElementById('em-ctoggle'),cbox=document.getElementById('em-comments'),
        cform=document.getElementById('em-cform'),cinput=document.getElementById('em-cinput'),
        clist=document.getElementById('em-clist'),ccnt=document.getElementById('em-ccount'),
        msgEl=document.getElementById('em-msg');
  let counted=false;
  vid.addEventListener('play',async()=>{{
    if(counted)return;counted=true;
    try{{const r=await fetch('{PREFIX}/api/embed/{video_id}/view',{{method:'POST',credentials:'same-origin'}});const d=await r.json();if(r.ok&&d.view_count!=null)viewsEl.textContent=d.view_count;}}catch{{}}
  }});
  async function vote(val){{
    msgEl.textContent='';
    try{{
      const fd=new FormData();fd.append('value',String(val));
      const r=await fetch('{PREFIX}/react/video/{video_id}',{{method:'POST',body:fd,credentials:'same-origin',headers:{{'Accept':'application/json'}}}});
      if(r.status===401){{cbox.hidden=false;msgEl.textContent='Bitte zuerst bei SAL Videos anmelden, um zu bewerten.';return;}}
      const d=await r.json();
      if(r.ok){{
        if(d.likes!=null)likesEl.textContent=d.likes;
        if(d.dislikes!=null)disEl.textContent=d.dislikes;
        likeBtn.classList.toggle('active',d.my_vote===1||d.value===1);
        disBtn.classList.toggle('active',d.my_vote===-1||d.value===-1);
      }}
    }}catch{{}}
  }}
  likeBtn.onclick=()=>vote(1);
  disBtn.onclick=()=>vote(-1);
  ctog.onclick=()=>{{cbox.hidden=!cbox.hidden;}};
  if(cform){{
    cform.onsubmit=async ev=>{{
      ev.preventDefault();msgEl.textContent='';
      const txt=cinput.value.trim();if(!txt)return;
      const fd=new FormData();fd.append('body',txt);
      try{{
        const r=await fetch('{PREFIX}/watch/{video_id}/comments',{{method:'POST',body:fd,credentials:'same-origin',headers:{{'Accept':'application/json'}}}});
        if(!r.ok){{msgEl.textContent='Kommentar konnte nicht gesendet werden.';return;}}
        const d=await r.json();
        const empty=clist.querySelector('.c-empty');if(empty)empty.remove();
        const li=document.createElement('li');li.className='c-item';
        const hd=document.createElement('div');hd.className='c-head';
        const st=document.createElement('strong');st.textContent=d.channel_title||d.username||'Du';
        const sp=document.createElement('span');sp.textContent='Gerade eben';
        hd.append(st,sp);
        const p=document.createElement('p');p.textContent=txt;
        li.append(hd,p);clist.prepend(li);
        cinput.value='';
        ccnt.textContent=String(Number(ccnt.textContent||'0')+1);
      }}catch{{msgEl.textContent='Verbindungsfehler beim Kommentieren.';}}
    }};
  }}
}})();</script></body></html>"""
    return HTMLResponse(html, headers={
        'Content-Security-Policy': "default-src 'none'; connect-src 'self'; media-src 'self'; img-src 'self'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; frame-ancestors *",
        'X-Content-Type-Options': 'nosniff',
        'Cache-Control': 'no-store',
    })


@app.post('/watch/{video_id}/comments')
def comment_video(video_id: str, request: Request, body: str = Form(...), parent_id: int = Form(0)):
    user = current(request)
    if not user:
        raise HTTPException(401)
    target_video = video_access(video_id, request)
    text = body.strip()
    if not 1 <= len(text) <= 3000:
        raise HTTPException(422, 'Bitte einen Kommentar mit höchstens 3000 Zeichen eingeben.')
    with database() as db:
        if parent_id and not db.execute('SELECT id FROM video_comments WHERE id=? AND video_id=?', (parent_id, video_id)).fetchone():
            raise HTTPException(404)
        selected = active_channel(request, user)
        comment_id = db.execute('INSERT INTO video_comments(video_id,user_id,body,parent_id,channel_id) VALUES (?,?,?,?,?)', (video_id, user['id'], text, parent_id or None, selected['id'] if selected else None)).lastrowid
        ch_row = db.execute('SELECT title FROM channels WHERE id=?', (target_video['channel_id'],)).fetchone()
        from modules.mail_service import resolve_public_base_url
        base_url = resolve_public_base_url(request, db, PREFIX)
        if request.headers.get('accept') == 'application/json':
            comment = db.execute('''SELECT c.*,u.username,ch.title AS channel_title,ch.avatar AS channel_avatar,
                                   0 AS likes,0 AS dislikes,0 AS my_vote
                                   FROM video_comments c JOIN users u ON u.id=c.user_id
                                   LEFT JOIN channels ch ON ch.id=c.channel_id WHERE c.id=?''', (comment_id,)).fetchone()
    from modules.mail_service import dispatch_mail_event_async
    dispatch_mail_event_async(
        database,
        'new_comment',
        channel_id=int(target_video['channel_id']),
        exclude_user_id=int(user['id']),
        context={
            'channel_title': ch_row['title'] if ch_row else '',
            'video_title': target_video['title'],
            'actor': selected['title'] if selected else user['username'],
            'comment': text[:300],
            'rel_url': f'/watch/{video_id}#comments',
        },
        base_url=base_url,
    )
    if request.headers.get('accept') == 'application/json':
        from interactions import render_comment
        return JSONResponse({'html': render_comment(comment, user, video_channel_id=target_video['channel_id'], request=request), 'parent_id': parent_id, 'id': comment_id})
    return RedirectResponse(PREFIX + '/watch/' + video_id + '#comments', status_code=303)

@app.get('/api/federation/videos')
def federation_videos_catalog(q: str = ''):
    """Lädt föderierte Channels & Videos von Partner-Instanzen (direkt abspielbar ohne Umleitung)."""
    try:
        import urllib.request as _ureq, json as _ujson
        with _ureq.urlopen('http://sal-backend:8000/internal/federation/remote-catalog', timeout=4) as _r:
            d = _ujson.loads(_r.read().decode('utf-8'))
            ql = (q or '').strip().lower()
            channels = [c for c in d.get('video_channels', []) if not ql or ql in str(c.get('name', '')).lower() or ql in str(c.get('instance', '')).lower()]
            videos = [
                {**v, 'stream_url': '/SALBackend' + str(v.get('proxy_stream_url') or '')}
                for v in d.get('video_items', [])
                if not ql or ql in str(v.get('title', '')).lower() or ql in str(v.get('channel_name', '')).lower() or ql in str(v.get('instance', '')).lower()
            ]
            return {'ok': True, 'channels': channels, 'videos': videos}
    except Exception:
        pass
    return {'ok': False, 'channels': [], 'videos': []}


@app.get('/media/{video_id}')
async def media(video_id: str, request: Request):
    if not re.fullmatch(r'[a-f0-9]{32}', video_id):
        raise HTTPException(404)
    video = await asyncio.to_thread(video_access, video_id, request)
    return await serve_video_media(video_id, video, request)


async def serve_video_media(video_id, video, request):
    if video['cloud_item_id']:
        token = jwt.encode({'iss':'sal-videos', 'aud':'sal-cloud-stream', 'video_id':video_id,
                            'exp':int(time.time()) + 60}, os.environ['SAL_VIDEO_SSO_SECRET'], algorithm='HS256')
        client = httpx.AsyncClient(timeout=httpx.Timeout(60.0, read=120.0), trust_env=False)
        headers = {'Authorization': 'Bearer ' + token}
        if request.headers.get('range'):
            headers['Range'] = request.headers['range']
        try:
            response = await client.send(client.build_request('GET', 'http://suite:8081/cloud/video-stream', headers=headers), stream=True)
        except httpx.HTTPError:
            await client.aclose()
            raise HTTPException(502, 'Cloud nicht erreichbar.')
        if response.status_code not in {200, 206}:
            await response.aclose()
            await client.aclose()
            raise HTTPException(502, 'Cloud-Datei nicht verfügbar.')
        async def stream():
            try:
                async for chunk in response.aiter_bytes():
                    yield chunk
            finally:
                await response.aclose()
                await client.aclose()
        forwarded = {key: response.headers[key] for key in ('content-length', 'content-range', 'accept-ranges', 'content-type') if key in response.headers}
        forwarded.update({'Cache-Control':'private, no-store', 'X-Content-Type-Options':'nosniff'})
        return StreamingResponse(stream(), status_code=response.status_code, headers=forwarded)
    path = DATA / 'videos' / video['filename']
    if not path.is_file():
        raise HTTPException(404)
    ext = path.suffix.lower()
    mime_map = {
        '.mp4': 'video/mp4',
        '.m4v': 'video/mp4',
        '.webm': 'video/webm',
        '.mkv': 'video/x-matroska',
        '.mov': 'video/quicktime',
        '.mp3': 'audio/mpeg',
        '.m4a': 'audio/mp4',
        '.ogg': 'audio/ogg',
        '.opus': 'audio/ogg',
        '.wav': 'audio/wav',
    }
    return FileResponse(path, media_type=mime_map.get(ext, 'video/mp4'), headers={'X-Content-Type-Options': 'nosniff', 'Cache-Control': 'private, no-store'})

@app.get('/Channel/{name}')
@app.get('/@{name}')
def channel(name: str, request: Request, view: str = 'overview', q: str = '', genre: str = ''):
    if view not in {'overview', 'videos', 'movies', 'series', 'music', 'artists', 'releases', 'shorts', 'podcasts', 'about', 'posts'}:
        raise HTTPException(404, 'Kanalbereich nicht gefunden.')
    user = current(request)
    with database() as db:
        entry = db.execute('SELECT * FROM channels WHERE LOWER(name)=LOWER(?)', (name,)).fetchone()
        owner_account = db.execute('SELECT username FROM users WHERE id=?', (entry['user_id'],)).fetchone() if entry else None
        if entry:
            visibility = require_channel_visibility(db, entry['id'], user)
    if not entry:
        raise HTTPException(404, 'Kanal nicht gefunden.')
    if request.url.path.startswith('/Channel/') or name != entry['name']:
        suffix = '?view=' + quote(view) if view != 'overview' else ''
        return RedirectResponse(PREFIX + '/@' + entry['name'] + suffix, status_code=308)
    with database() as db:
        live_setting = db.execute('''SELECT title, description FROM channel_live_settings
            WHERE channel_id=? AND enabled=1 AND live_public=1
            AND NOT EXISTS (SELECT 1 FROM channel_club_live private_live WHERE private_live.channel_id=channel_live_settings.channel_id)''', (entry['id'],)).fetchone()
        co_stream = public_co_stream(db, entry['id'])
        videos = db.execute('''SELECT videos.*, channels.title AS channel_title,
            (SELECT count(*) FROM video_views WHERE video_id=videos.id) + videos.view_boost AS view_count
            FROM videos JOIN channels ON channels.id=videos.channel_id
            WHERE videos.channel_id=? AND videos.visibility=? ORDER BY videos.created_at DESC''', (entry['id'], 'public')).fetchall()
        playlists = db.execute('SELECT * FROM playlists WHERE channel_id=? ORDER BY position,id', (entry['id'],)).fetchall()
        playlist_items = {p['id']: db.execute('''SELECT videos.*, channels.title AS channel_title,
            (SELECT count(*) FROM video_views WHERE video_id=videos.id) + videos.view_boost AS view_count
            FROM playlist_videos JOIN videos ON videos.id=playlist_videos.video_id
            JOIN channels ON channels.id=videos.channel_id
            WHERE playlist_videos.playlist_id=? AND videos.visibility=? ORDER BY playlist_videos.position''', (p['id'], 'public')).fetchall() for p in playlists}
        links = db.execute('SELECT title,url,show_title FROM channel_links WHERE channel_id=? ORDER BY id', (entry['id'],)).fetchall()
        artist_link = db.execute('SELECT artist_id FROM music_artist_channels WHERE channel_id=?', (entry['id'],)).fetchone()
        subscribers = db.execute('SELECT (SELECT count(*) FROM channel_subscriptions WHERE channel_id=?) + (SELECT count(*) FROM channel_profile_subscriptions WHERE channel_id=?)', (entry['id'], entry['id'])).fetchone()[0] + entry['subscriber_boost']
        followers = int(db.execute('SELECT count(*) FROM channel_followers WHERE channel_id=?', (entry['id'],)).fetchone()[0]) + int(entry['follower_boost'] or 0)
        is_following = bool(user and db.execute('SELECT 1 FROM channel_followers WHERE channel_id=? AND user_id=?', (entry['id'], user['id'])).fetchone())
        channel_views = db.execute("SELECT COALESCE(SUM((SELECT count(*) FROM video_views w WHERE w.video_id=v.id) + v.view_boost),0) FROM videos v WHERE v.channel_id=? AND v.visibility='public'", (entry['id'],)).fetchone()[0] + entry['view_boost']
        trailer = db.execute('SELECT id,title,description,thumbnail FROM videos WHERE id=? AND channel_id=? AND visibility=?', (entry['trailer_video_id'], entry['id'], 'public')).fetchone() if entry['trailer_video_id'] else None
    music_profile, music_error = None, ''
    if artist_link:
        try:
            music_profile = linked_music_profile(int(artist_link['artist_id']))
        except HTTPException as exc:
            music_error = str(exc.detail)
    labels = []
    if os.environ.get('SAL_MUSIC_API_URL', '').strip() and os.environ.get('SAL_MUSIC_API_KEY', '').strip():
        try:
            labels = music_label_data(f'/api/agency/v1/public-labels?video_channel_id={entry["id"]}')
            if not isinstance(labels, list) or any(not isinstance(item, dict) or not isinstance(item.get('artists'), list) for item in labels):
                raise HTTPException(502, 'SAL Music hat ungültige Label-Daten zurückgegeben.')
        except HTTPException as exc:
            if view == 'artists':
                raise
            logger.warning('Label-Daten für Video-Kanal %s nicht verfügbar: %s', entry['id'], exc.detail)
            labels = []
    elif view == 'artists':
        raise HTTPException(503, 'Die Verbindung zu SAL Music ist nicht eingerichtet.')
    banner = f'<img class="channel-banner" src="{PREFIX}/channels/{entry["id"]}/banner" alt="">' if entry['banner'] else '<div class="channel-banner channel-placeholder"></div>'
    music_banner = str(music_profile.get('banner_image_filename', '')) if music_profile else ''
    if re.fullmatch(r'[0-9a-f]{32}\.webp', music_banner):
        banner = f'<img class="channel-banner" src="/SALMusic/media/{music_banner}" alt="">'
    social_links = ''.join(
        f'<a class="channel-social-link" style="display:inline-flex;align-items:center;gap:6px;background:#111e;color:white;padding:5px;border-radius:8px" href="{escape(link["url"], quote=True)}" aria-label="{escape(link["title"], quote=True)}" title="{escape(link["title"], quote=True)}" target="_blank" rel="noopener noreferrer">'
        f'{channel_link_icon(link["title"], link["url"])}'
        + (f'<span>{escape(link["title"])}</span>' if link['show_title'] else '') + '</a>'
        for link in links
    )
    banner = f'<div style="position:relative">{banner}<div class="channel-banner-links" style="position:absolute;right:12px;bottom:12px;display:flex;gap:6px;flex-wrap:wrap;justify-content:flex-end">{social_links}</div></div>'
    avatar = f'<img class="channel-avatar" src="{PREFIX}/channels/{entry["id"]}/avatar" alt="">' if entry['avatar'] else f'<span class="channel-avatar channel-avatar-placeholder">{escape(entry["title"][:1].upper())}</span>'
    music_avatar = str(music_profile.get('profile_image_filename', '')) if music_profile else ''
    if re.fullmatch(r'[0-9a-f]{32}\.webp', music_avatar):
        avatar = f'<img class="channel-avatar" src="/SALMusic/media/{music_avatar}" alt="">'
    live_source_id = entry['id']
    ready = live_ready_paths() if live_setting or co_stream else set()
    if (co_stream and co_stream['cohost_id'] == entry['id'] and f'video-{entry["id"]}' not in ready
            and f'video-{co_stream["host_id"]}' in ready):
        live_source_id = co_stream['host_id']
        live_setting = {'title': co_stream['stream_title'], 'description': co_stream['description']}
    is_live_now = bool(live_setting and f'video-{live_source_id}' in ready)
    if is_live_now:
        avatar = f'<a href="{PREFIX}/@{quote(entry["name"])}/live" class="channel-live-avatar" aria-label="Livestream ansehen">{avatar}<span>LIVE</span></a><style>.channel-live-avatar{{position:relative;display:inline-flex;flex:none;border:4px solid #e11d48;border-radius:50%;padding:2px}}.channel-live-avatar span{{position:absolute;bottom:-6px;left:50%;transform:translateX(-50%);background:#e11d48;color:white;padding:2px 8px;border-radius:4px;font-size:10px;font-weight:800}}</style>'
    def video_card(video):
        image = f'<img src="{PREFIX}/api/videos/{video["id"]}/thumbnail" alt="">' if video['thumbnail'] else '<div class="channel-video-placeholder">▶</div>'
        try:
            created = datetime.fromisoformat(video['created_at'].replace('Z', '+00:00'))
            if created.tzinfo is None:
                created = created.replace(tzinfo=timezone.utc)
            days = max(0, (datetime.now(timezone.utc) - created).days)
            amount, unit = (days, 'Tag') if days < 30 else (days // 30, 'Monat') if days < 365 else (days // 365, 'Jahr')
            age = 'heute' if days == 0 else f'vor {amount} {unit if amount == 1 else unit + ("e" if unit != "Tag" else "en")}'
        except (ValueError, TypeError):
            age = video['created_at'][:10]
        url = f'{PREFIX}/shorts?start={video["id"]}' if video['is_short'] else f'{PREFIX}/watch/{video["id"]}'
        return f'''<article class="channel-video"><a href="{url}">{image}</a><div class="channel-video-heading"><a href="{url}"><strong>{escape(video["title"])}</strong></a><button type="button" class="channel-video-menu-button" data-url="{url}" data-title="{escape(video["title"], quote=True)}" aria-label="Videooptionen für {escape(video["title"], quote=True)}">⋮</button></div><div class="channel-video-meta">{escape(video["channel_title"])}<br>{video["view_count"]} Aufrufe · {escape(age)}</div></article>'''
    short_cards = [video_card(video) for video in videos if video['is_short']]
    cards = [video_card(video) for video in videos if not video['is_short']]
    entries = ''.join(cards)
    from interactions import share_button
    selected = active_channel(request, user) if user else None
    owner_link = f'<a class="button" href="{PREFIX}/account">👤 Account-Profil</a> <a class="button" href="{PREFIX}/studio">Kanal anpassen</a> <a class="button" href="{PREFIX}/studio/home">Startseite</a> <a class="button" href="{PREFIX}/studio?tab=videos">Videos verwalten</a>' if selected and selected['id'] == entry['id'] else ''
    from interactions import subscription_button
    if not selected or selected['id'] != entry['id']:
        back = PREFIX + '/@' + entry['name'] + ('?view=' + view if view != 'overview' else '')
        owner_link += subscription_button(entry['id'], user, selected, back, show_count=False)
        if user and owner_account:
            owner_name = str(owner_account['username'])
            owner_link += f''' <details class="channel-more-menu"><summary aria-label="Weitere Kanalaktionen" title="Weitere Kanalaktionen">⋯</summary><div class="channel-more-panel"><strong>{escape(entry['title'])}</strong><a href="{PREFIX}/messages/channel/{entry['id']}">✉ Nachricht an diesen Kanal</a><a href="{PREFIX}/@{quote(entry['name'])}/about">ℹ Kanalinfo</a></div></details>'''
        if user and user['id'] != entry['user_id']:
            follow_cls = 'follow-button is-following' if is_following else 'follow-button'
            follow_txt = '✓ Gefolgt' if is_following else '＋ Folgen'
            owner_link += f'<form method="post" action="{PREFIX}/channels/{entry["id"]}/follow" class="subscription-form"><input type="hidden" name="back" value="{escape(back, quote=True)}"><button type="submit" class="{follow_cls}" aria-pressed="{str(is_following).lower()}">{follow_txt}</button></form>'
        elif not user:
            owner_link += f'<a class="button follow-button" href="{PREFIX}/login">＋ Folgen</a>'
        if user and user['id'] != entry['user_id']:
            owner_link += f'<details><summary>Kanal melden</summary><form method="post" action="{PREFIX}/channels/{entry["id"]}/report"><label>Grund<textarea name="reason" maxlength="1000" required></textarea></label><button>Meldung senden</button></form></details>'
    else:
        owner_link += '<span class="subscription-owner">Dein Kanal</span>'
    owner_link += share_button(PREFIX + '/@' + quote(entry['name']), entry['title'])
    ch_donate_url = (entry['paypal_donate_url'] if 'paypal_donate_url' in entry.keys() else '') or ''
    ch_donate_lbl = (entry['paypal_donate_label'] if 'paypal_donate_label' in entry.keys() else '') or ''
    if ch_donate_url:
        owner_link += ' ' + _render_paypal_donate_button(ch_donate_url, ch_donate_lbl)
    from modules.subscriptions import active_channel_membership_badge, effective_membership
    from modules.packages import channel_has_memberships_privilege
    with database() as db:
        owner_eff = effective_membership(db, entry['user_id'])
        has_tiers = bool(
            channel_has_memberships_privilege(db, entry)
            and db.execute('SELECT 1 FROM channel_membership_tiers WHERE channel_id=? AND active=1 LIMIT 1', (entry['id'],)).fetchone()
        )
        viewer_ch_badge = active_channel_membership_badge(db, entry['id'], user['id']) if user and has_tiers else ''
    if has_tiers:
        if viewer_ch_badge:
            owner_link += f' <a class="button" href="{PREFIX}/@{quote(entry["name"])}/membership" style="background:#f59e0b!important;color:#111!important">★ Mitglied: {escape(viewer_ch_badge)}</a>'
        else:
            owner_link += f' <a class="button" href="{PREFIX}/@{quote(entry["name"])}/membership" style="background:#f59e0b!important;color:#111!important">★ Mitglied werden</a>'
            owner_link += f' <a class="button" href="{PREFIX}/channels/{entry["id"]}/club">Mitgliederbereich</a>'
    from modules.account_security import render_badge_html, resolve_channel_type_badge_html, resolve_user_display_badge
    with database() as db:
        chosen_owner_badge = resolve_user_display_badge(db, int(entry['user_id']), context_channel_id=int(entry['id']), author_channel_id=int(entry['id']))
    owner_member_badge = (' ' + render_badge_html(chosen_owner_badge)) if chosen_owner_badge else ''
    artist_badge = resolve_channel_type_badge_html(entry, has_artist_link=bool(artist_link))
    label_subline = ''
    label = music_profile.get('label') if music_profile else None
    if isinstance(label, dict) and label.get('name'):
        label_name = escape(str(label['name'])[:150])
        label_id = label.get('id')
        label_channel_id = label.get('video_channel_id')
        if isinstance(label_id, int) and not isinstance(label_id, bool) and label_id > 0:
            label_subline = f'<div class="channel-label-meta">Label: <a href="{PREFIX}/label/{label_id}">{label_name}</a></div>'
        elif isinstance(label_channel_id, int) and not isinstance(label_channel_id, bool) and label_channel_id > 0:
            label_subline = f'<div class="channel-label-meta">Label: <a href="{PREFIX}/channel/{label_channel_id}">{label_name}</a></div>'
        else:
            label_subline = f'<div class="channel-label-meta">Label: <span>{label_name}</span></div>'
    linked_music = ''
    if artist_link:
        if music_error:
            linked_music = f'<section class="card" role="status">{escape(music_error)}</section>'
        else:
            linked_music = music_release_rows(int(artist_link['artist_id']), music_profile['tracks']) or '<section class="card"><h2>Musik-Veröffentlichungen</h2><p>Noch keine öffentlichen Veröffentlichungen vorhanden.</p></section>'
    channel_movies_enabled = bool('sal_movies_enabled' in entry.keys() and entry['sal_movies_enabled'])
    channel_base = PREFIX + '/@' + entry['name']
    tab_items = [('overview', 'Startseite'), ('videos', 'Videos')]
    if channel_movies_enabled:
        tab_items.append(('movies', '🎬 Filme'))
        tab_items.append(('series', '📺 Serien'))
    if labels:
        tab_items.append(('artists', 'Unsere Künstler'))
        tab_items.append(('releases', 'Veröffentlichungen'))
    if artist_link:
        tab_items.append(('music', 'Musik-Veröffentlichungen'))
    tab_items += [('shorts', 'Shorts'), ('podcasts', 'Podcasts'), ('about', 'Über mich'), ('posts', 'Beiträge')]
    tabs = ''.join(f'<a href="{channel_base + ("?view=" + key if key != "overview" else "")}"'
                   f'{" aria-current=page" if key == view else ""}>{label}</a>' for key, label in tab_items)
    video_section = f'<section id="videos"><h2>Videos</h2><div class="channel-grid">{entries or "<p>Dieser Kanal hat noch keine Videos veröffentlicht.</p>"}</div></section>'
    if view == 'about':
        about = str(music_profile.get('about_text', '')) if music_profile else entry['about']
        if music_error:
            about = music_error
        content = f'<section class="card"><h2>Über mich</h2><p style="white-space:pre-wrap">{escape(about or "Noch keine Informationen vorhanden.")}</p></section>'
    elif view == 'music':
        content = linked_music if artist_link else '<section class="card"><h2>Musik-Veröffentlichungen</h2><p>Für diesen Kanal ist kein Music-Artist-Profil verknüpft.</p></section>'
    elif view == 'releases':
        if not labels:
            raise HTTPException(404, 'Dieser Kanal ist keinem Label zugeordnet.')
        content = label_release_rows(labels)
    elif view == 'videos':
        content = video_section
    elif view == 'movies':
        if not channel_movies_enabled:
            raise HTTPException(404, 'Das SAL-Movies-Modul ist für diesen Kanal nicht freigeschaltet.')
        from modules.movie_series import ensure_series_tables
        with database() as db:
            ensure_series_tables(db)
            viewer_eff = effective_membership(db, user['id']) if user else {'is_vip': False}
            is_ch_owner = bool(selected and selected['id'] == entry['id'])
            has_vip = bool(viewer_eff.get('is_vip') or (user and user['is_admin']) or is_ch_owner)
            priv_row = db.execute("SELECT value FROM video_settings WHERE key='sal_movies_show_private'").fetchone()
            show_priv = bool((priv_row and str(priv_row['value'] or '') == '1') or is_ch_owner or (user and user['is_admin']))
            vis_sql = '' if show_priv else "AND v.visibility='public'"
            ch_movies = db.execute(
                f"""SELECT v.*, (SELECT count(*) FROM video_views vv WHERE vv.video_id=v.id) + COALESCE(v.view_boost,0) AS view_count
                    FROM videos v
                    WHERE v.channel_id=? AND v.is_movie=1 {vis_sql}
                      AND v.id NOT IN (SELECT video_id FROM sal_movie_episodes)
                    ORDER BY v.created_at DESC, v.id DESC""",
                (entry['id'],),
            ).fetchall()
        m_genres = sorted({(m['movie_genre'] or '').strip() for m in ch_movies if (m['movie_genre'] or '').strip()})
        q_low = q.strip().casefold()
        g_clean = genre.strip()
        ch_movies_f = [
            m for m in ch_movies
            if (not g_clean or (m['movie_genre'] or '').strip() == g_clean)
            and (not q_low or q_low in (m['title'] or '').casefold() or q_low in (m['description'] or '').casefold())
        ]
        m_cards = []
        for m in ch_movies_f:
            tv = quote(str(m['thumbnail'] or '')[-12:], safe='')
            thumb = (
                f'<img src="{PREFIX}/api/videos/{quote(m["id"])}/thumbnail?v={tv}" alt="" style="width:100%;aspect-ratio:16/9;object-fit:cover;border-radius:10px;display:block">'
                if m['thumbnail']
                else '<div style="width:100%;aspect-ratio:16/9;border-radius:10px;background:#1e293b;display:grid;place-items:center;font-size:34px;color:#fff">🎬</div>'
            )
            meta = ' · '.join(x for x in [m['movie_genre'], m['movie_year'], f'{m["view_count"]} Aufrufe'] if x)
            priv_pill = '<span style="position:absolute;top:10px;left:10px;background:#92400ee6;color:#fff;padding:3px 8px;border-radius:999px;font-size:11px;font-weight:700">🔒 Privat</span>' if m['visibility'] != 'public' else ''
            desc_s = escape((m['description'] or '').strip()[:110])
            act = f'<a class="button" href="{PREFIX}/watch/{quote(m["id"])}" style="width:100%;text-align:center">▶ Film abspielen</a>' if has_vip else f'<a class="button" href="{PREFIX}/memberships" style="width:100%;text-align:center">💎 VIP freischalten</a>'
            lock = '' if has_vip else '<span style="position:absolute;top:10px;right:10px;background:#0f172ad9;color:#fff;padding:4px 9px;border-radius:999px;font-size:12px;font-weight:700">🔒 VIP</span>'
            m_cards.append(
                f'<article class="card" style="margin:0;padding:14px;position:relative;display:flex;flex-direction:column;gap:8px">'
                f'{priv_pill}{lock}{thumb}<div style="flex:1"><h3 style="margin:4px 0 4px;font-size:17px">{escape(m["title"])}</h3>'
                f'<small style="display:block;color:#64748b;margin-bottom:4px">{escape(meta)}</small>'
                f'{("<p style=margin:0;font-size:13px;color:#475569>" + desc_s + ("…" if len((m["description"] or "").strip()) > 110 else "") + "</p>") if desc_s else ""}</div>{act}</article>'
            )
        mg_opts = '<option value="">Alle Genres</option>' + ''.join(
            f'<option value="{escape(g, quote=True)}" {"selected" if g == g_clean else ""}>{escape(g)}</option>' for g in m_genres
        )
        content = (
            f'<section style="padding:18px 0"><h2>🎬 Filme</h2>'
            f'<form method="get" action="{channel_base}" style="display:flex;gap:10px;flex-wrap:wrap;margin-bottom:16px">'
            f'<input type="hidden" name="view" value="movies">'
            f'<input type="search" name="q" value="{escape(q, quote=True)}" placeholder="Film suchen …" style="max-width:280px">'
            f'<select name="genre">{mg_opts}</select><button type="submit">Filtern</button></form>'
            f'<div style="display:grid;grid-template-columns:repeat(auto-fill,minmax(260px,1fr));gap:18px">'
            f'{"".join(m_cards) or "<section class=card style=grid-column:1/-1><p>Dieser Kanal hat noch keine Filme veröffentlicht.</p></section>"}</div></section>'
        )
    elif view == 'series':
        if not channel_movies_enabled:
            raise HTTPException(404, 'Das SAL-Movies-Modul ist für diesen Kanal nicht freigeschaltet.')
        from modules.movie_series import render_public_series_tab
        with database() as db:
            viewer_eff = effective_membership(db, user['id']) if user else {'is_vip': False}
            is_ch_owner = bool(selected and selected['id'] == entry['id'])
            has_vip = bool(viewer_eff.get('is_vip') or (user and user['is_admin']) or is_ch_owner)
            priv_row = db.execute("SELECT value FROM video_settings WHERE key='sal_movies_show_private'").fetchone()
            show_priv = bool((priv_row and str(priv_row['value'] or '') == '1') or is_ch_owner or (user and user['is_admin']))
            series_html = render_public_series_tab(
                db, PREFIX, has_vip, q=q, genre=genre, channel=str(entry['id']),
                show_private=show_priv, form_action=channel_base, hide_channel_filter=True,
            )
        content = f'<section style="padding:18px 0"><h2>📺 Serien</h2>{series_html}</section>'
    elif view == 'artists':
        if not labels:
            raise HTTPException(404, 'Dieser Kanal ist keinem Label zugeordnet.')
        content = '<section class="card"><h2>Unsere Künstler</h2>' + label_artist_cards(labels) + '</section>'
    elif view == 'shorts':
        content = f'<section id="shorts"><h2>Shorts</h2><div class="channel-grid">{"".join(short_cards) or "<p>Dieser Kanal hat noch keine Shorts ver&ouml;ffentlicht.</p>"}</div></section>'
    elif view == 'posts':
        with database() as db:
            posts = db.execute('SELECT * FROM channel_posts WHERE channel_id=? ORDER BY id DESC', (entry['id'],)).fetchall()
        post_cards = ''.join(f'<article class="card"><p style="white-space:pre-wrap;overflow-wrap:anywhere">{escape(p["body"])}</p><small>{escape(p["created_at"][:10])}</small></article>' for p in posts)
        content = '<section><h2>Beiträge</h2>' + (post_cards or '<p>Noch keine Beiträge vorhanden.</p>') + '</section>'
    elif view == 'podcasts':
        with database() as db:
            podcasts = db.execute("SELECT * FROM podcasts WHERE channel_id=? AND visibility='public' ORDER BY id DESC", (entry['id'],)).fetchall()
            podcast_cards = []
            for podcast in podcasts:
                episodes = db.execute("SELECT v.id,v.title,v.thumbnail FROM podcast_episodes e JOIN videos v ON v.id=e.video_id WHERE e.podcast_id=? AND v.visibility='public' ORDER BY e.position,e.video_id", (podcast['id'],)).fetchall()
                first_thumb = next((v['id'] for v in episodes if v['thumbnail']), None)
                if podcast['cover']:
                    cover = f'<img src="{PREFIX}/podcasts/{podcast["id"]}/cover" alt="" loading="lazy">'
                elif first_thumb:
                    cover = f'<img src="{PREFIX}/api/videos/{quote(first_thumb)}/thumbnail" alt="" loading="lazy">'
                else:
                    cover = '<div class="podcast-placeholder">🎙️</div>'
                ep_label = '1 Folge' if len(episodes) == 1 else f'{len(episodes)} Folgen'
                play_link = f'<a class="podcast-play-link" href="{PREFIX}/podcasts/{podcast["id"]}/play">▶ Alle abspielen</a>' if episodes else ''
                podcast_cards.append(
                    f'<article class="podcast-card">'
                    f'<a class="podcast-card-main" href="{PREFIX}/podcasts/{podcast["id"]}">'
                    f'<div class="podcast-cover-wrap">{cover}<span class="podcast-count-badge">🎙️ {ep_label}</span></div>'
                    f'<strong>{escape(podcast["title"])}</strong>'
                    f'</a>'
                    f'<div class="podcast-card-foot"><a href="{PREFIX}/podcasts/{podcast["id"]}">Alle Folgen ansehen</a>{play_link}</div>'
                    f'</article>'
                )
        content = (
            '<style>'
            '.podcast-grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(210px,260px));gap:20px}'
            '.podcast-card{display:flex;flex-direction:column;gap:8px}'
            '.podcast-card-main{display:block;text-decoration:none;color:inherit}'
            '.podcast-cover-wrap{position:relative;border-radius:12px;overflow:hidden;background:#0f172a;aspect-ratio:1}'
            '.podcast-cover-wrap img,.podcast-placeholder{width:100%;height:100%;object-fit:cover;display:block;transition:transform .2s ease}'
            '.podcast-card-main:hover .podcast-cover-wrap img{transform:scale(1.03)}'
            '.podcast-placeholder{display:grid;place-items:center;font-size:48px;color:#fff;background:linear-gradient(135deg,#334155,#0f172a)}'
            '.podcast-count-badge{position:absolute;right:8px;bottom:8px;padding:4px 9px;border-radius:8px;background:#0f172ad9;color:#fff;font-size:12px;font-weight:700}'
            '.podcast-card-main strong{display:block;margin-top:10px;font-size:16px;line-height:1.3;color:#0f172a}'
            '.podcast-card-foot{display:flex;flex-wrap:wrap;gap:10px;align-items:center;font-size:13px}'
            '.podcast-card-foot a{color:#475569;text-decoration:none;font-weight:600}'
            '.podcast-card-foot a:hover{text-decoration:underline;color:#0f172a}'
            '.podcast-play-link{color:#bd123d!important}'
            '</style>'
            '<section><h2>🎙️ Podcasts</h2><div class="podcast-grid">'
            + (''.join(podcast_cards) or '<p>Noch keine Podcasts vorhanden.</p>')
            + '</div></section>'
        )
    else:
        karaoke_hero = ''
        if 'karaoke' not in getattr(request.state, 'disabled_video_modules', ()):
            try:
                from modules.karaoke import allowed as karaoke_allowed, initial as karaoke_initial
                with database() as db:
                    k_row = db.execute("SELECT state FROM karaoke_channels WHERE channel_id=?", (entry['id'],)).fetchone()
                    if k_row:
                        k_cfg = json.loads(k_row['state']) if k_row['state'] else karaoke_initial()
                        k_ev = k_cfg.get('event')
                        if k_ev and karaoke_allowed(db, entry, k_cfg):
                            k_join = k_ev.get('join', '')
                            k_name = (k_ev.get('name') or 'Karaoke-Abend').strip()
                            karaoke_hero = f'''<style>
                            .channel-karaoke-hero{{display:grid;grid-template-columns:minmax(0,1.45fr) minmax(260px,1fr);gap:18px;align-items:stretch;padding:20px 0;border-bottom:1px solid #8885}}
                            .channel-karaoke-stage{{position:relative;aspect-ratio:16/9;background:#03060c;border-radius:14px;overflow:hidden;border:1px solid #29334b}}
                            .channel-karaoke-stage iframe{{width:100%;height:100%;border:0}}
                            .channel-karaoke-chat{{background:#111624;color:#f8fafc;border:1px solid #29334b;border-radius:14px;padding:14px;display:flex;flex-direction:column;gap:8px;max-height:420px}}
                            .channel-karaoke-chat-list{{flex:1;overflow-y:auto;display:grid;gap:6px;align-content:start;min-height:140px}}
                            .channel-karaoke-msg{{background:#1a2236;border-radius:10px;padding:6px 10px;font-size:13px;overflow-wrap:anywhere}}
                            .channel-karaoke-form{{display:flex;gap:6px;flex-wrap:wrap}}
                            .channel-karaoke-form input{{flex:1;min-width:110px;background:#090d19;color:#f8fafc;border:1px solid #334155;border-radius:10px;padding:7px 10px}}
                            @media(max-width:820px){{.channel-karaoke-hero{{grid-template-columns:1fr}}}}
                            </style>
                            <section class="channel-karaoke-hero" aria-label="Karaoke-Bühne">
                              <div>
                                <div class="channel-karaoke-stage">
                                  <iframe src="{PREFIX}/karaoke/channel-stage/{entry['id']}" title="Karaoke-Bühne {escape(k_name, quote=True)}" allow="autoplay; fullscreen" allowfullscreen></iframe>
                                </div>
                                <div style="display:flex;align-items:center;justify-content:space-between;gap:10px;flex-wrap:wrap;margin-top:10px">
                                  <div><span class="channel-live-pill">🎤 KARAOKE LIVE</span> <strong style="margin-left:6px">{escape(k_name)}</strong></div>
                                  {f'<a class="button channel-live-cta" href="{PREFIX}/karaoke/join/{quote(k_join)}" target="_blank" rel="noopener">🎤 Selbst mitsingen ↗</a>' if k_join else ''}
                                </div>
                              </div>
                              <div class="channel-karaoke-chat" data-channel-karaoke-chat data-cid="{entry['id']}">
                                <div style="display:flex;align-items:center;justify-content:space-between;gap:8px">
                                  <strong>💬 Bühnen-Chat zum aktuellen Auftritt</strong>
                                  <small data-ck-singer style="color:#74ead3"></small>
                                </div>
                                <div class="channel-karaoke-chat-list" data-ck-list><span style="color:#94a3b8;font-size:12.5px">Lade Chat …</span></div>
                                <form class="channel-karaoke-form" data-ck-form>
                                  {'<input name="guest_name" maxlength="48" placeholder="Dein Name" style="max-width:120px" required>' if not user else ''}
                                  <input name="text" maxlength="240" placeholder="Nachricht an den Sänger / Bühne …" required>
                                  <button class="is-primary" type="submit">Senden</button>
                                </form>
                              </div>
                            </section>
                            <script>
                            (() => {{
                              const box = document.querySelector('[data-channel-karaoke-chat]');
                              if (!box) return;
                              const cid = box.dataset.cid, list = box.querySelector('[data-ck-list]'), singer = box.querySelector('[data-ck-singer]'), form = box.querySelector('[data-ck-form]');
                              const esc = s => String(s ?? '').replace(/[&<>"']/g, c => ({{'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}}[c]));
                              let tok = localStorage.getItem('sal-ck-tok') || '';
                              if (!tok) {{ tok = Array.from(crypto.getRandomValues(new Uint8Array(32)), n => n.toString(16).padStart(2,'0')).join(''); localStorage.setItem('sal-ck-tok', tok); }}
                              async function load() {{
                                try {{
                                  const r = await fetch('{PREFIX}/karaoke/api/channel-stage/' + cid, {{ method:'POST', headers:{{'Content-Type':'application/json','X-Karaoke':'1','X-Guest':tok}}, body:JSON.stringify({{op:'read'}}) }});
                                  if (!r.ok) return;
                                  const d = await r.json();
                                  const q0 = d.queue && d.queue[0];
                                  singer.textContent = q0 ? ('🎤 ' + q0.people.map(p => d.names[p] || 'Gast').join(' & ')) : '';
                                  list.innerHTML = (d.chat || []).map(m => `<div class="channel-karaoke-msg"><strong>${{esc(m.name)}}</strong>: ${{esc(m.text)}}</div>`).join('') || '<span style="color:#94a3b8;font-size:12.5px">Noch keine Nachrichten.</span>';
                                  list.scrollTop = list.scrollHeight;
                                }} catch (_) {{}}
                              }}
                              form.onsubmit = async e => {{
                                e.preventDefault();
                                const fd = new FormData(form);
                                const txt = String(fd.get('text') || '').trim();
                                if (!txt) return;
                                await fetch('{PREFIX}/karaoke/api/channel-stage/' + cid, {{
                                  method:'POST', headers:{{'Content-Type':'application/json','X-Karaoke':'1','X-Guest':tok}},
                                  body:JSON.stringify({{op:'chat', scope:'room', text:txt, guest_name:String(fd.get('guest_name') || 'Zuschauer')}})
                                }}).catch(() => {{}});
                                form.elements.text.value = '';
                                load();
                              }};
                              load(); setInterval(load, 3000);
                            }})();
                            </script>'''
            except Exception:
                karaoke_hero = ''
        if is_live_now:
            live_href = f'{PREFIX}/@{quote(entry["name"])}/live'
            live_title = (live_setting['title'] or '').strip() or f'Livestream von {entry["title"]}'
            live_desc = (live_setting['description'] or '').strip()
            live_desc_html = f'<p class="channel-live-desc">{escape(live_desc)}</p>' if live_desc else ''
            live_hero = f'''<style>.channel-live-hero{{display:grid;grid-template-columns:minmax(0,1fr) minmax(220px,1fr);gap:24px;align-items:start;padding:22px 0;border-bottom:1px solid #8885}}.channel-live-preview{{position:relative;width:100%;aspect-ratio:16/9;background:#0f172a;border-radius:12px;overflow:hidden;box-shadow:0 8px 24px rgba(15,23,42,.16)}}.channel-live-preview iframe,.channel-live-preview>a{{position:absolute;inset:0;width:100%;height:100%;border:0;overflow:hidden}}.channel-live-preview>a{{z-index:2}}.channel-live-badge{{position:absolute;left:12px;bottom:12px;z-index:3;display:inline-flex;align-items:center;gap:6px;background:#e11d48;color:#fff;padding:4px 10px;border-radius:6px;font-size:12px;font-weight:800;letter-spacing:.04em;box-shadow:0 4px 12px rgba(0,0,0,.35)}}.channel-live-info{{display:flex;flex-direction:column;align-items:flex-start;gap:10px}}.channel-live-pill{{display:inline-flex;align-items:center;gap:6px;background:#ffe4e6;color:#be123c;padding:4px 10px;border-radius:999px;font-size:12px;font-weight:800;letter-spacing:.04em}}.channel-live-hero h2{{margin:0}}.channel-live-hero h2 a{{color:inherit;text-decoration:none}}.channel-live-hero h2 a:hover{{text-decoration:underline;color:#be123c}}.channel-live-desc{{margin:0;white-space:pre-wrap;overflow-wrap:anywhere;color:#475569}}html body .channel-live-hero .channel-live-cta{{display:inline-flex!important;align-items:center;gap:8px;background:#e11d48!important;color:#fff!important;border:0!important;margin-top:4px}}html body .channel-live-hero .channel-live-cta:hover{{background:#be123c!important}}@media(max-width:700px){{.channel-live-hero{{grid-template-columns:1fr}}}}</style><section class="channel-live-hero" aria-label="Aktueller Livestream"><div class="channel-live-preview"><iframe src="{PREFIX}/live/{live_source_id}/embed?preview=1" title="Live-Vorschau {escape(live_title, quote=True)}" loading="eager" scrolling="no" allow="autoplay"></iframe><a href="{live_href}" aria-label="Livestream {escape(live_title, quote=True)} ansehen"></a><span class="channel-live-badge">● LIVE</span></div><div class="channel-live-info"><span class="channel-live-pill">● JETZT LIVE</span><h2><a href="{live_href}">{escape(live_title)}</a></h2>{live_desc_html}<a class="button channel-live-cta" href="{live_href}">▶ Livestream öffnen</a></div></section>'''
            trailer_html = ''
        else:
            live_hero = ''
            if trailer:
                poster = f' poster="{PREFIX}/api/videos/{trailer["id"]}/thumbnail"' if trailer['thumbnail'] else ''
                trailer_mark = watermark_markup(entry, PREFIX, 'channel-trailer-video')
                fullscreen = '<button type="button" class="watermark-fullscreen" aria-label="Trailer-Vollbild" hidden>⛶</button>' if trailer_mark else ''
                trailer_html = f'''{watermark_assets(PREFIX) if trailer_mark else ''}<style>.channel-trailer{{display:grid;grid-template-columns:minmax(0,1fr) minmax(220px,1fr);gap:24px;align-items:start;padding:22px 0;border-bottom:1px solid #8885}}.channel-trailer video{{display:block;width:100%;aspect-ratio:16/9;background:#000;border-radius:12px}}.channel-trailer h2{{margin:0 0 10px}}.channel-trailer p{{white-space:pre-wrap;overflow-wrap:anywhere}}@media(max-width:700px){{.channel-trailer{{grid-template-columns:1fr}}}}</style><section class="channel-trailer" aria-label="Kanaltrailer"><div class="watermark-frame"><video id="channel-trailer-video" controls playsinline preload="metadata"{poster} src="{PREFIX}/media/{trailer["id"]}"></video>{trailer_mark}{fullscreen}</div><div><h2>{escape(trailer['title'])}</h2><p>{escape(trailer['description'] or '')}</p><a class="button" href="{PREFIX}/watch/{trailer['id']}">Video öffnen</a></div></section>'''
            else:
                trailer_html = ''
        from modules.channel_home import render_channel_home_sections
        label_releases_html = label_release_rows(labels) if labels else ''
        with database() as db:
            home_sections_html = render_channel_home_sections(
                db=db,
                entry=entry,
                playlists=playlists,
                playlist_items=playlist_items,
                video_card=video_card,
                share_button=share_button,
                linked_music_html=linked_music,
                label_releases_html=label_releases_html,
                prefix=PREFIX,
                is_owner=bool(selected and selected['id'] == entry['id']),
                has_trailer=bool(trailer or is_live_now),
            )
        content = karaoke_hero + live_hero + trailer_html + home_sections_html
    desc_clean = (entry['description'] or '').strip()
    desc_block = f'<p class="channel-desc">{escape(desc_clean)}</p>' if desc_clean else ''
    linkstack_url = (entry['linkstack_url'] or '').strip()
    bio_social_items = []
    if linkstack_url:
        bio_social_items.append(
            f'<a class="bio-linkstack-pill" href="{escape(linkstack_url, quote=True)}" target="_blank" rel="noopener noreferrer">🔗 LinkStack</a>'
        )
    for link in links:
        lbl = f'<span>{escape(link["title"])}</span>' if link['show_title'] else ''
        bio_social_items.append(
            f'<a class="bio-social-pill" href="{escape(link["url"], quote=True)}" aria-label="{escape(link["title"], quote=True)}" title="{escape(link["title"], quote=True)}" target="_blank" rel="noopener noreferrer">{channel_link_icon(link["title"], link["url"])}{lbl}</a>'
        )
    bio_links_block = f'<div class="channel-bio-links" aria-label="Links und Soziale Netzwerke">{"".join(bio_social_items)}</div>' if bio_social_items else ''
    body = f'''<style>
    .layout main{{min-width:0}}.channel-header{{max-width:1200px;margin:auto}}
    .channel-banner{{width:100%;height:clamp(115px,22vw,230px);object-fit:cover;border-radius:14px;display:block}}
    .channel-placeholder{{background:linear-gradient(115deg,#242a40,#6b3053)}}
    .channel-ident{{display:flex;gap:24px;align-items:center;padding:22px 0}}
    .channel-ident-info{{min-width:0;flex:1}}
    .channel-avatar{{width:112px;height:112px;border-radius:50%;object-fit:cover;flex:none;box-shadow:0 4px 16px rgba(0,0,0,.18)}}
    .channel-avatar-placeholder{{display:grid;place-items:center;background:#6850a6;color:#fff;font-size:40px;font-weight:800}}
    .channel-ident h2{{margin:0 0 4px;font-size:30px;line-height:1.2}}
    .channel-handle-line{{color:#64748b;margin:4px 0 8px;font-size:14px}}
    .channel-stats-bar{{display:inline-flex;gap:14px;flex-wrap:wrap;margin:4px 0 8px;font-size:13.5px;color:#475569}}
    .channel-stat-item{{display:inline-flex;align-items:baseline;gap:4px}}
    .channel-stat-item strong{{color:#0f172a;font-size:14.5px}}
    .channel-label-meta{{font-size:13px;color:#64748b;margin:0 0 6px;display:flex;align-items:center;gap:4px}}
    .channel-label-meta a{{color:#475569;font-weight:600;text-decoration:none}}.channel-label-meta a:hover{{text-decoration:underline;color:#be123c}}
    .channel-desc{{color:#64748b;margin:6px 0 8px;white-space:pre-wrap;font-size:14px;line-height:1.45}}
    .channel-bio-links{{display:flex;gap:8px;flex-wrap:wrap;align-items:center;margin:4px 0 10px}}
    .bio-social-pill{{display:inline-flex;align-items:center;gap:6px;padding:4px 8px 4px 4px;border-radius:999px;background:#f1f5f9;border:1px solid #e2e8f0;color:#0f172a;font-size:12.5px;font-weight:700;text-decoration:none;transition:transform .12s,background .12s}}
    .bio-social-pill:not(:has(span)){{padding:3px}}
    .bio-social-pill:hover{{background:#e2e8f0;transform:translateY(-1px)}}
    .bio-linkstack-pill{{display:inline-flex;align-items:center;gap:6px;padding:7px 13px;border-radius:999px;background:#111827;color:#fff!important;font-size:12.5px;font-weight:750;text-decoration:none;box-shadow:0 3px 10px rgba(15,23,42,.15)}}
    .bio-linkstack-pill:hover{{background:#be123c}}
    html body .follow-button{{background:#0f172a!important;color:#fff!important}}
    html body .follow-button:hover{{background:#334155!important}}
    html body .follow-button.is-following{{background:#e2e8f0!important;color:#0f172a!important}}
    .channel-actions{{display:flex;gap:8px;flex-wrap:wrap;align-items:center;margin-top:8px}}
    .channel-more-menu{{position:relative;display:inline-block;margin:0}}.channel-more-menu>summary{{display:grid;place-items:center;width:39px;height:39px;border:1px solid #dbe3eb;border-radius:11px;background:#fff;color:#334155;font-size:24px;line-height:1;cursor:pointer;list-style:none;font-weight:800;letter-spacing:2px}}.channel-more-menu>summary::-webkit-details-marker{{display:none}}.channel-more-menu>summary:hover{{border-color:#e11d48;color:#be123c;background:#fff7fa}}.channel-more-panel{{position:absolute;right:0;top:calc(100% + 8px);z-index:20;min-width:205px;display:grid;gap:3px;padding:9px;border:1px solid #f1d8e1;border-radius:14px;background:#fff;box-shadow:0 14px 35px rgba(15,23,42,.16)}}.channel-more-panel strong{{padding:7px 9px 5px;color:#64748b;font-size:12px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}}.channel-more-panel a{{padding:10px 9px;border-radius:9px;color:#172033;text-decoration:none;font-weight:650;font-size:13px}}.channel-more-panel a:hover{{background:#fff0f4;color:#be123c}}
    .channel-tabs{{display:flex;gap:22px;border-bottom:1px solid #e5e7eb;padding:0!important;overflow-x:auto;-webkit-overflow-scrolling:touch;scrollbar-width:none}}
    .channel-tabs::-webkit-scrollbar{{display:none}}
    .channel-tabs a{{display:block;flex:none;color:#475569;padding:13px 2px;border-bottom:3px solid transparent;font-weight:600;white-space:nowrap}}
    .channel-tabs a[aria-current=page]{{color:#be123c!important;border-color:#e11d48}}
    .channel-grid{{display:grid;grid-template-columns:repeat(auto-fill,minmax(190px,1fr));gap:18px;padding:18px 0}}
    .channel-shelf{{display:flex;gap:18px;overflow-x:auto;padding:12px 0 18px;scrollbar-width:none}}.channel-shelf::-webkit-scrollbar{{display:none}}
    .channel-shelf .channel-video{{flex:0 0 220px}}
    .channel-playlist{{border-bottom:1px solid #e5e7eb;padding-top:12px}}.channel-playlist h2{{margin-bottom:4px}}.channel-playlist p{{margin:0;color:#64748b}}
    .channel-video img,.channel-video-placeholder{{width:100%;aspect-ratio:16/9;object-fit:cover;border-radius:10px;background:#282828}}
    .channel-video-placeholder{{display:grid;place-items:center;font-size:30px;color:white}}
    .channel-video strong{{display:block;margin:9px 0}}
    @media(max-width:768px){{
      .channel-banner{{height:clamp(92px,26vw,140px);border-radius:12px}}
      .channel-banner-links{{display:none!important}}
      .channel-ident{{flex-direction:column;align-items:center;text-align:center;gap:10px;padding:0 0 16px}}
      .channel-ident>.channel-avatar,.channel-ident>.channel-live-avatar{{margin-top:-42px;position:relative;z-index:2;background:#fff}}
      .channel-avatar{{width:88px;height:88px;border:4px solid #fff}}
      .channel-ident-info{{width:100%;display:flex;flex-direction:column;align-items:center}}
      .channel-ident h2{{font-size:22px;margin:2px 0}}
      .channel-label-meta{{justify-content:center}}
      .channel-stats-bar{{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:6px;width:100%;max-width:400px;margin:10px 0}}
      .channel-stat-item{{flex-direction:column;align-items:center;justify-content:center;gap:1px;padding:8px 4px;border-radius:12px;background:#f1f5f9;border:1px solid #e2e8f0}}
      .channel-stat-item strong{{font-size:15px}}
      .channel-stat-item span{{font-size:11px;color:#64748b}}
      .channel-desc{{max-width:100%;display:-webkit-box;-webkit-line-clamp:3;-webkit-box-orient:vertical;overflow:hidden;font-size:13.5px}}
      .channel-bio-links{{justify-content:center}}
      .channel-actions{{width:100%;justify-content:center;gap:7px}}
      .channel-actions .button,.channel-actions button{{flex:1 1 135px;text-align:center;justify-content:center;padding:9px 12px!important;font-size:13px!important;border-radius:999px!important}}
      .channel-tabs{{gap:16px;position:sticky;top:0;z-index:5;background:#f8fafc;margin:0 -6px;padding:0 6px!important}}
      #videos .channel-grid{{grid-template-columns:1fr;gap:16px}}
      #shorts .channel-grid{{grid-template-columns:repeat(2,minmax(0,1fr));gap:10px}}
      #shorts .channel-video img,#shorts .channel-video-placeholder{{aspect-ratio:9/16}}
    }}
    </style><div class="channel-header">{banner}<div class="channel-ident">{avatar}<div class="channel-ident-info">{artist_badge}<h2>{escape(entry['title'])}{owner_member_badge}</h2>{label_subline}<div class="channel-handle-line">@{escape(entry['name'])}</div><div class="channel-stats-bar"><div class="channel-stat-item"><strong>{len(videos)}</strong><span>Videos</span></div><div class="channel-stat-item"><strong>{subscribers}</strong><span>Abos</span></div><div class="channel-stat-item"><strong>{followers}</strong><span>Follower</span></div><div class="channel-stat-item"><strong>{channel_views}</strong><span>Aufrufe</span></div></div>{desc_block}{bio_links_block}<div class="channel-actions">{owner_link}</div></div></div><nav class="channel-tabs" aria-label="Kanalbereiche">{tabs}</nav>{content}</div>'''
    body += f'''<style>.channel-video-heading{{display:flex;align-items:start;gap:4px}}.channel-video-heading a{{flex:1;min-width:0}}.channel-video-heading strong{{overflow-wrap:anywhere}}.channel-video-menu-button{{padding:4px 10px!important;font-size:20px}}.channel-video-meta{{color:#475569;font-size:14px;line-height:1.55}}#channel-video-menu{{width:min(320px,90vw);padding:16px}}#channel-video-menu a,#channel-video-menu button{{display:block;width:100%;margin:6px 0;text-align:left}}</style><dialog id="channel-video-menu" aria-label="Videooptionen"><a id="channel-menu-open" class="button" href="#">Video öffnen</a><button type="button" id="channel-menu-share">Teilen / Link kopieren</button><button type="button" id="channel-menu-close">Schließen</button><p id="channel-menu-status" role="status"></p></dialog><script src="{PREFIX}/watch.js" defer></script>'''
    suite_origin = os.environ.get('SAL_SUITE_URL', 'https://sal-sys.de').rstrip('/')
    parsed = urlsplit(suite_origin)
    if parsed.scheme not in {'http', 'https'} or not parsed.netloc:
        suite_origin = 'https://sal-sys.de'
    if request.headers.get('x-sal-direct-alias') == 'video':
        host = request.headers.get('host', '')
        protocol = request.headers.get('x-forwarded-proto', request.url.scheme).lower()
        if protocol not in {'http', 'https'} or not re.fullmatch(r'[A-Za-z0-9.-]+(?::[0-9]{1,5})?', host):
            origin, video_prefix = suite_origin, PREFIX
        else:
            origin, video_prefix = protocol + '://' + host, ''
    else:
        origin, video_prefix = suite_origin, PREFIX
    canonical = f'{origin}{video_prefix}/@{quote(entry["name"], safe="")}'
    if re.fullmatch(r'[0-9a-f]{32}\.webp', music_avatar):
        image_url = f'{suite_origin}/SALMusic/media/{music_avatar}'
    elif re.fullmatch(r'[a-f0-9]{32}\.jpg', entry['avatar'] or '') and (DATA / 'images' / entry['avatar']).is_file():
        image_url = f'{origin}{video_prefix}/channels/{entry["id"]}/avatar'
    else:
        image_url = f'{origin}{video_prefix}/social-logo.png'
    description = ' '.join((entry['description'] or '').split())[:220] or f'Entdecke den Kanal {entry["title"]} auf SAL Videos.'
    social = {'title': f'{entry["title"]} - SAL Videos', 'description': description,
              'url': canonical, 'image': image_url, 'type': 'website', 'card': 'summary'}
    response = page(entry['title'], body, user['username'] if user else None, social=social)
    if visibility != 'public':
        response.headers['Cache-Control'] = 'private, no-store'
        response.headers['X-Robots-Tag'] = 'noindex'
    return response

from interactions import install_interactions
install_interactions(app, database, current, active_channel, migrate_channel_subscriptions, video_access, page, PREFIX)

from ads import install_ads
install_ads(app, database, current, page, PREFIX)

from youtube_oauth import install_youtube
install_youtube(app, database, current, active_channel, require_channel_role, PREFIX)

from admin import install_admin
install_admin(app, database, current, page, passwords, PREFIX, get_data_dir=lambda: DATA, save_image=save_image, generate_thumbnails=generate_thumbnails)

from modules.channel_home import install_channel_home_routes
install_channel_home_routes(app, database, current, active_channel, require_channel_role, studio_tabs, page, PREFIX)

from modules.subscriptions import install_subscription_routes
install_subscription_routes(app, database, current, active_channel, require_channel_role, studio_tabs, page, PREFIX)

def _require_admin_actor(request: Request):
    actor = current(request)
    if not actor or request.session.get('impersonator_id') or (not actor['is_admin'] and request.session.get('admin_until', 0) <= time.time()):
        raise HTTPException(403, 'Administratoranmeldung erforderlich.')
    return actor

from modules.monetization import install_monetization_routes
install_monetization_routes(app, database, current, _require_admin_actor, active_channel, require_channel_role, studio_tabs, page, PREFIX)

from modules.live_gifts import install_live_gifts_routes
install_live_gifts_routes(app, database, current, active_channel, _require_admin_actor, PREFIX)

from modules.live_stage import install_live_stage_routes
install_live_stage_routes(app, database, current, require_live_channel, lambda m, p, payload=None: restream_request(m, p, payload), PREFIX)
install_co_stream(app, database, current, require_live_channel, channel_role, page, PREFIX, live_ready_paths)
install_direct_messages(app, database, current, page, PREFIX)

from modules.live_chat_bridge import install_live_chat_bridge_routes
from youtube_oauth import cipher as youtube_cipher
install_live_chat_bridge_routes(app, database, require_live_channel, youtube_cipher, PREFIX)

from modules.packages import install_package_routes
install_package_routes(app, database, current, _require_admin_actor, require_live_channel, PREFIX)
from modules.karaoke import install_karaoke
install_karaoke(app, database, current, _require_admin_actor, PREFIX, DATA / 'videos', run_youtube_import, channel_role)
from modules.video_subtitles import install_video_subtitles
install_video_subtitles(app, database, current, _require_admin_actor, video_access, DATA / 'videos', PREFIX)
from modules.sing_live import install_sing_live
install_sing_live(app, database, current, PREFIX, DATA / 'videos')
from modules.artist_music_studio import install_artist_music_studio
install_artist_music_studio(app, database, current, active_channel, require_channel_role, page, PREFIX, lambda: DATA, generate_thumbnails)
from modules.ad_pass import install_ad_pass_routes
install_ad_pass_routes(app, database, current, _require_admin_actor, PREFIX)
from modules.channel_club import install_channel_club
install_channel_club(app, database, current, active_channel, channel_role, page, PREFIX, lambda: DATA, live_ready_paths)
install_live_control(app, database, current, require_live_channel, channel_role, page, PREFIX)

from module_manager import install_video_module_guard, scan_and_load_video_plugins
from modules.features import FEATURES, render_features
install_video_module_guard(app, database, PREFIX)
for feature in FEATURES:
    feature.install(app, database, current, page, PREFIX)
scan_and_load_video_plugins(app, database, current, page, PREFIX)

live_private_chat.install(app, database, current, active_channel, _get_or_create_live_guest, live_chat_access, _active_live_moderation, SECRET)


@app.get('/internal/chat/owned-profiles/{suite_id}')
def chat_owned_profiles(suite_id: int, request: Request):
    with database() as db:
        if not chat_profile_key_valid(request, db):
            raise HTTPException(401)
        rows = db.execute('SELECT c.id,c.title FROM channels c JOIN agency_accounts a ON a.video_user_id=c.user_id WHERE a.agency_user_id=? ORDER BY c.id', (suite_id,)).fetchall()
    return JSONResponse({'profiles':[{'id':r['id'],'name':r['title']} for r in rows]}, headers={'Cache-Control':'no-store'})


def chat_profile_key_valid(request, db):
    auth = request.headers.get('authorization', '')
    token = auth[7:] if auth.startswith('Bearer ') else ''
    if not token:
        return False
    digest = hashlib.sha256(token.encode()).hexdigest()
    keys = db.execute("SELECT value FROM video_settings WHERE key LIKE 'profile_api_key:%'").fetchall()
    return any(hmac.compare_digest(str(r['value']), digest) for r in keys)


@app.get('/api/profile/v1/{agency_user_id}')
def chat_profile_api(agency_user_id: int, request: Request):
    with database() as db:
        if not chat_profile_key_valid(request, db):
            raise HTTPException(401)
        rows = db.execute('SELECT c.id,c.name,c.title,c.avatar,c.banner FROM channels c JOIN agency_accounts a ON a.video_user_id=c.user_id WHERE a.agency_user_id=? ORDER BY c.id', (agency_user_id,)).fetchall()
        return JSONResponse({'channels':[dict(r) for r in rows]}, headers={'Cache-Control':'no-store'})


@app.post('/internal/sso/profile-sync')
async def internal_sso_profile_sync(request: Request):
    auth = request.headers.get('authorization', '')
    token = auth[7:] if auth.startswith('Bearer ') else ''
    expected = (os.environ.get('SAL_VIDEO_SSO_SECRET') or os.environ.get('SAL_VIDEO_SESSION_SECRET') or '').strip()
    if not expected or not token or not hmac.compare_digest(token, expected):
        raise HTTPException(401)
    data = await request.json()
    agency_uid = int(data.get('agency_user_id') or 0)
    if agency_uid < 1:
        raise HTTPException(422)
    with database() as db:
        link = db.execute('SELECT video_user_id FROM agency_accounts WHERE agency_user_id=?', (agency_uid,)).fetchone()
        if not link:
            raise HTTPException(404)
        ch = ensure_user_profile_channel(db, int(link['video_user_id']))
        if not ch:
            raise HTTPException(404)
        display_name = str(data.get('display_name') or '').strip()
        desc_parts = [str(data.get(k) or '').strip() for k in ('short_bio', 'about_me', 'my_story')]
        social_links = str(data.get('social_links') or '').strip()[:2000]
        if social_links:
            desc_parts.append('Social Media & Links:\n' + social_links)
        desc = '\n\n'.join(p for p in desc_parts if p)[:4000]
        about_parts = [str(data.get(k) or '').strip() for k in ('about_me', 'my_story')]
        if social_links:
            about_parts.append('Social Media & Links:\n' + social_links)
        about_txt = '\n\n'.join(p for p in about_parts if p)[:10000]
        if display_name:
            db.execute('UPDATE channels SET title=? WHERE id=?', (display_name[:80], int(ch['id'])))
        if desc:
            db.execute('UPDATE channels SET description=? WHERE id=?', (desc, int(ch['id'])))
        if about_txt:
            db.execute('UPDATE channels SET about=? WHERE id=?', (about_txt, int(ch['id'])))
        for field_key, col in (('avatar_url', 'avatar'), ('cover_url', 'banner')):
            img_url = str(data.get(field_key) or '').strip()
            if img_url.startswith(('http://', 'https://')):
                try:
                    with httpx.Client(timeout=6.0, verify=False) as client:
                        r = client.get(img_url, headers={'Authorization': f'Bearer {expected}'})
                    if r.status_code == 200 and r.content and len(r.content) <= 4 * 1024 * 1024:
                        ext = os.path.splitext(urlsplit(img_url).path)[1].lower()
                        if ext in {'.jpg', '.jpeg', '.png', '.webp', '.gif'}:
                            img_dir = get_data_dir() / 'images'
                            img_dir.mkdir(parents=True, exist_ok=True)
                            fname = f'sso-{col}-{int(ch["id"])}-{secrets.token_hex(8)}{ext}'
                            (img_dir / fname).write_bytes(r.content)
                            db.execute(f'UPDATE channels SET {col}=? WHERE id=?', (fname, int(ch['id'])))
                except Exception:
                    pass
    return JSONResponse({'ok': True, 'detail': 'Profil-Kanal synchronisiert'}, headers={'Cache-Control': 'no-store'})


# ==============================================================================
# SAL Suite - Lizenzgesteuerter Pflicht-Footer & Sicherheits-Wartungsmodus
# ==============================================================================
def _sal_read_suite_version(fallback: str = "2.0.0") -> str:
    for _p in ("/workspace/VERSION", "/app/VERSION"):
        try:
            _fp = Path(_p)
            if _fp.is_file():
                _v = _fp.read_text(encoding="utf-8").strip().lstrip("vV")
                if _v:
                    return _v[:32]
        except Exception:
            continue
    return fallback


_SAL_SUITE_VERSION = _sal_read_suite_version()
_SAL_FOOTER_CACHE = {"ts": 0.0, "show": True, "maint": False, "maint_msg": "", "min_ver": "", "html": (
    '<div class="sal-official-footer" style="margin-top:16px;padding:12px 16px;'
    'border-top:1px solid rgba(148,163,184,0.28);display:flex;flex-wrap:wrap;'
    'gap:12px 18px;align-items:center;justify-content:center;font-size:12.5px;color:#94a3b8">'
    f'<span>Powered by <strong>SAL Suite</strong> v{escape(_SAL_SUITE_VERSION)}</span>'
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


@app.middleware("http")
async def _sal_official_footer_middleware(request, call_next):
    st = _sal_refresh_license_cache()
    if st["maint"] and not request.url.path.startswith(("/internal/", "/api/agency/", "/static/")):
        from starlette.responses import HTMLResponse as _StarHTML
        from html import escape as _esc
        msg = _esc(st["maint_msg"] or "Aus Sicherheitsgründen ist diese veraltete Instanz im Wartungsmodus. Bitte ./update.sh ausführen.")
        return _StarHTML(
            f"<!doctype html><html lang='de'><head><meta charset='utf-8'><meta name='viewport' content='width=device-width,initial-scale=1'><title>Sicherheits-Wartungsmodus · SAL Suite</title></head>"
            f"<body style='font-family:system-ui,sans-serif;background:#0f172a;color:#f8fafc;display:grid;place-items:center;min-height:100vh;margin:0;padding:24px'>"
            f"<div style='max-width:520px;background:#1e293b;border:1px solid #f59e0b;border-radius:14px;padding:26px'>"
            f"<h1 style='margin-top:0;color:#fcd34d'>🛠️ Sicherheits-Wartungsmodus</h1><p>{msg}</p>"
            f"<p style='font-size:13px;color:#94a3b8'>Bitte führe <code>./update.sh</code> auf dem Server aus.</p></div></body></html>",
            status_code=503,
        )
    response = await call_next(request)
    ctype = (response.headers.get("content-type") or "").lower()
    if response.status_code == 200 and "text/html" in ctype and not request.url.path.startswith("/internal/"):
        footer_html = st["html"] if st["show"] else ""
        if footer_html:
            from starlette.responses import Response as _StarResp
            chunks = [c async for c in response.body_iterator]
            body = b"".join(chunks).decode("utf-8", errors="replace")
            if "sal-official-footer" not in body and "</body>" in body.lower():
                idx = body.lower().rfind("</body>")
                body = body[:idx] + footer_html + body[idx:]
            headers = {k: v for k, v in response.headers.items() if k.lower() != "content-length"}
            return _StarResp(content=body.encode("utf-8"), status_code=response.status_code, headers=headers, media_type="text/html")
    return response
