"""Database layer for SAL Chat (PostgreSQL primary with SQLite test/preview compatibility)."""
from __future__ import annotations

import hashlib
import json
import os
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from typing import Any, Dict, Iterable, List, Optional

try:
    import psycopg2
    import psycopg2.extras
except ImportError:  # pragma: no cover
    psycopg2 = None

try:
    import bcrypt as _bcrypt
except ImportError:  # pragma: no cover
    _bcrypt = None

try:
    from argon2 import PasswordHasher
    from argon2.exceptions import VerifyMismatchError
    _argon2 = PasswordHasher()
except ImportError:  # pragma: no cover
    _argon2 = None
    VerifyMismatchError = Exception


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def is_sqlite_mode() -> bool:
    return bool(os.environ.get("SAL_CHAT_SQLITE_PATH", "").strip())


def hash_password(password: str) -> str:
    raw = password.encode("utf-8")
    if _bcrypt is not None:
        return _bcrypt.hashpw(raw, _bcrypt.gensalt()).decode("utf-8")
    if _argon2 is not None:
        return _argon2.hash(password)
    salt = os.urandom(16).hex()
    digest = hashlib.scrypt(raw, salt=bytes.fromhex(salt), n=16384, r=8, p=1).hex()
    return f"scrypt${salt}${digest}"


def verify_password(password: str, stored_hash: str) -> bool:
    if not stored_hash or stored_hash == "!":
        return False
    raw = password.encode("utf-8")
    # Support legacy PHP password_hash() ($2y$...) as well as $2b$/$2a$
    if stored_hash.startswith(("$2y$", "$2b$", "$2a$")):
        if _bcrypt is None:
            return False
        normalized = ("$2b$" + stored_hash[4:]).encode("utf-8")
        try:
            return _bcrypt.checkpw(raw, normalized)
        except ValueError:
            return False
    if stored_hash.startswith("$argon2") and _argon2 is not None:
        try:
            return bool(_argon2.verify(stored_hash, password))
        except Exception:
            return False
    if stored_hash.startswith("scrypt$"):
        parts = stored_hash.split("$")
        if len(parts) != 3:
            return False
        _, salt, expected = parts
        actual = hashlib.scrypt(raw, salt=bytes.fromhex(salt), n=16384, r=8, p=1).hex()
        return hashlib.sha256(actual.encode()).digest() == hashlib.sha256(expected.encode()).digest()
    return False


def json_loads(val: Any, default: Any) -> Any:
    if val is None:
        return default
    if isinstance(val, (dict, list)):
        return val
    if isinstance(val, (bytes, bytearray)):
        val = val.decode("utf-8", errors="replace")
    if isinstance(val, str):
        val = val.strip()
        if not val:
            return default
        try:
            return json.loads(val)
        except ValueError:
            return default
    return default


class DBAdapter:
    """Unified query adapter supporting PostgreSQL (%s) and SQLite (?)."""

    def __init__(self, conn: Any, sqlite_mode: bool = False):
        self._conn = conn
        self.sqlite = sqlite_mode

    def _prepare_sql(self, sql: str) -> str:
        if not self.sqlite:
            return sql
        return sql.replace("%s", "?")

    def execute(self, sql: str, params: Iterable[Any] = ()) -> Any:
        q = self._prepare_sql(sql)
        cur = self._conn.cursor()
        cur.execute(q, tuple(params))
        return cur

    def fetch_one(self, sql: str, params: Iterable[Any] = ()) -> Optional[Dict[str, Any]]:
        cur = self.execute(sql, params)
        row = cur.fetchone()
        cur.close()
        return dict(row) if row is not None else None

    def fetch_val(self, sql: str, params: Iterable[Any] = ()) -> Any:
        row = self.fetch_one(sql, params)
        if row is None:
            return None
        return next(iter(row.values()))

    def fetch_all(self, sql: str, params: Iterable[Any] = ()) -> List[Dict[str, Any]]:
        cur = self.execute(sql, params)
        rows = [dict(r) for r in cur.fetchall()]
        cur.close()
        return rows

    def insert_id(self, sql: str, params: Iterable[Any] = (), id_col: str = "id") -> Any:
        if self.sqlite:
            cur = self.execute(sql, params)
            last_id = cur.lastrowid
            cur.close()
            return last_id
        cur = self.execute(f"{sql} RETURNING {id_col}", params)
        row = cur.fetchone()
        cur.close()
        return dict(row)[id_col] if row else None

    def commit(self) -> None:
        self._conn.commit()

    def rollback(self) -> None:
        self._conn.rollback()


@contextmanager
def get_db():
    sqlite_path = os.environ.get("SAL_CHAT_SQLITE_PATH", "").strip()
    if sqlite_path:
        conn = sqlite3.connect(sqlite_path, timeout=15, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute("PRAGMA journal_mode = WAL")
        adapter = DBAdapter(conn, sqlite_mode=True)
        try:
            yield adapter
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()
        return

    if psycopg2 is None:
        raise RuntimeError("psycopg2 ist nicht installiert.")
    host = os.environ.get("CHAT_DB_HOST", "sal-chat-db")
    port = int(os.environ.get("CHAT_DB_PORT", "5432"))
    dbname = os.environ.get("CHAT_DB_NAME", "salchat")
    user = os.environ.get("CHAT_DB_USER", "salchat")
    password = os.environ.get("CHAT_DB_PASSWORD", "")
    try:
        conn = psycopg2.connect(
            host=host,
            port=port,
            dbname=dbname,
            user=user,
            password=password,
            cursor_factory=psycopg2.extras.RealDictCursor,
            connect_timeout=5,
            options="-c lock_timeout=5000 -c statement_timeout=30000 -c idle_in_transaction_session_timeout=60000",
        )
    except psycopg2.OperationalError as exc:
        if "does not exist" in str(exc) and dbname.replace("_", "").isalnum():
            admin_conn = psycopg2.connect(host=host, port=port, dbname="postgres", user=user, password=password, connect_timeout=5)
            admin_conn.autocommit = True
            with admin_conn.cursor() as acur:
                acur.execute(f'CREATE DATABASE "{dbname}"')
            admin_conn.close()
            conn = psycopg2.connect(
                host=host,
                port=port,
                dbname=dbname,
                user=user,
                password=password,
                cursor_factory=psycopg2.extras.RealDictCursor,
                connect_timeout=5,
                options="-c lock_timeout=5000 -c statement_timeout=30000 -c idle_in_transaction_session_timeout=60000",
            )
        else:
            raise
    adapter = DBAdapter(conn, sqlite_mode=False)
    try:
        yield adapter
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


POSTGRES_SCHEMA_STATEMENTS = [
    """CREATE TABLE IF NOT EXISTS accounts (
        id integer GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY,
        name text UNIQUE NOT NULL,
        password_hash text NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS sessions (
        token char(64) PRIMARY KEY,
        account_id integer NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
        expires timestamptz NOT NULL DEFAULT now() + interval '30 days'
    )""",
    """CREATE TABLE IF NOT EXISTS messages (
        id bigint GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY,
        sender integer NOT NULL REFERENCES accounts(id),
        recipient integer NOT NULL REFERENCES accounts(id),
        body text NOT NULL,
        sent_at timestamptz NOT NULL DEFAULT now(),
        CHECK (sender <> recipient)
    )""",
    "CREATE INDEX IF NOT EXISTS dialog_history ON messages (least(sender,recipient), greatest(sender,recipient), id)",
    "ALTER TABLE accounts ADD COLUMN IF NOT EXISTS suite_name text",
    "ALTER TABLE accounts ADD COLUMN IF NOT EXISTS suite_subject text UNIQUE",
    "ALTER TABLE accounts ADD COLUMN IF NOT EXISTS group_id integer",
    "ALTER TABLE accounts ADD COLUMN IF NOT EXISTS email text",
    "ALTER TABLE accounts ADD COLUMN IF NOT EXISTS verified boolean NOT NULL DEFAULT false",
    "ALTER TABLE accounts ADD COLUMN IF NOT EXISTS notify boolean NOT NULL DEFAULT false",
    "ALTER TABLE accounts ADD COLUMN IF NOT EXISTS handle text UNIQUE",
    "ALTER TABLE accounts ADD COLUMN IF NOT EXISTS channel jsonb NOT NULL DEFAULT '{}'::jsonb",
    "ALTER TABLE accounts ADD COLUMN IF NOT EXISTS bio text NOT NULL DEFAULT ''",
    "ALTER TABLE accounts ADD COLUMN IF NOT EXISTS badges jsonb NOT NULL DEFAULT '[]'::jsonb",
    "ALTER TABLE accounts ADD COLUMN IF NOT EXISTS external_platform text",
    "ALTER TABLE accounts ADD COLUMN IF NOT EXISTS external_id bigint",
    "ALTER TABLE accounts ADD COLUMN IF NOT EXISTS merged_into integer REFERENCES accounts(id) ON DELETE SET NULL",
    "ALTER TABLE accounts ADD COLUMN IF NOT EXISTS is_admin boolean NOT NULL DEFAULT false",
    "ALTER TABLE accounts ADD COLUMN IF NOT EXISTS last_seen timestamptz",
    "CREATE UNIQUE INDEX IF NOT EXISTS chat_email ON accounts(lower(email)) WHERE email IS NOT NULL",
    "CREATE UNIQUE INDEX IF NOT EXISTS chat_external_identity ON accounts(external_platform, external_id)",
    "UPDATE accounts SET suite_subject=substring(name from 7) WHERE suite_subject IS NULL AND name ~ '^suite:[0-9]+$'",

    """CREATE TABLE IF NOT EXISTS chat_settings (
        key text PRIMARY KEY,
        value text NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS chat_groups (
        id integer GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY,
        name text UNIQUE NOT NULL,
        can_send boolean NOT NULL DEFAULT true
    )""",
    """CREATE TABLE IF NOT EXISTS sessions (
        token char(64) PRIMARY KEY,
        account_id integer NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
        chat_admin boolean NOT NULL DEFAULT false,
        active_identity integer REFERENCES accounts(id) ON DELETE SET NULL,
        expires timestamptz NOT NULL DEFAULT now() + interval '30 days'
    )""",
    "ALTER TABLE sessions ADD COLUMN IF NOT EXISTS chat_admin boolean NOT NULL DEFAULT false",
    "ALTER TABLE sessions ADD COLUMN IF NOT EXISTS active_identity integer REFERENCES accounts(id) ON DELETE SET NULL",

    """CREATE TABLE IF NOT EXISTS chat_images (
        account_id integer REFERENCES accounts(id) ON DELETE CASCADE,
        slot text NOT NULL,
        mime text NOT NULL,
        content text NOT NULL,
        PRIMARY KEY(account_id, slot)
    )""",
    """CREATE TABLE IF NOT EXISTS chat_identity_access (
        owner integer REFERENCES accounts(id) ON DELETE CASCADE,
        identity integer REFERENCES accounts(id) ON DELETE CASCADE,
        PRIMARY KEY(owner, identity)
    )""",
    """CREATE TABLE IF NOT EXISTS chat_spaces (
        id integer GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY,
        owner integer NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
        name text NOT NULL,
        UNIQUE(owner, name)
    )""",
    """CREATE TABLE IF NOT EXISTS chat_space_members (
        space_id integer REFERENCES chat_spaces(id) ON DELETE CASCADE,
        peer integer REFERENCES accounts(id) ON DELETE CASCADE,
        PRIMARY KEY(space_id, peer)
    )""",
    """CREATE TABLE IF NOT EXISTS chat_rooms (
        id integer GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY,
        name text NOT NULL,
        description text NOT NULL DEFAULT '',
        creator_id integer REFERENCES accounts(id) ON DELETE SET NULL,
        avatar_mime text,
        avatar_content text,
        created_at timestamptz NOT NULL DEFAULT now(),
        updated_at timestamptz NOT NULL DEFAULT now()
    )""",
    """CREATE TABLE IF NOT EXISTS chat_room_members (
        room_id integer NOT NULL REFERENCES chat_rooms(id) ON DELETE CASCADE,
        account_id integer NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
        role text NOT NULL DEFAULT 'member',
        joined_at timestamptz NOT NULL DEFAULT now(),
        last_read_id bigint NOT NULL DEFAULT 0,
        PRIMARY KEY(room_id, account_id)
    )""",
    """CREATE TABLE IF NOT EXISTS chat_space_rooms (
        space_id integer REFERENCES chat_spaces(id) ON DELETE CASCADE,
        room_id integer REFERENCES chat_rooms(id) ON DELETE CASCADE,
        PRIMARY KEY(space_id, room_id)
    )""",
    """CREATE TABLE IF NOT EXISTS chat_favorites (
        owner_id integer NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
        target_type text NOT NULL CHECK(target_type IN ('direct', 'room')),
        target_id integer NOT NULL,
        created_at timestamptz NOT NULL DEFAULT now(),
        PRIMARY KEY(owner_id, target_type, target_id)
    )""",
    "ALTER TABLE chat_favorites ADD COLUMN IF NOT EXISTS owner_id integer",
    "ALTER TABLE chat_favorites ADD COLUMN IF NOT EXISTS target_type text NOT NULL DEFAULT 'direct'",
    "ALTER TABLE chat_favorites ADD COLUMN IF NOT EXISTS target_id integer",
    "ALTER TABLE chat_favorites ADD COLUMN IF NOT EXISTS created_at timestamptz NOT NULL DEFAULT now()",
    """CREATE TABLE IF NOT EXISTS chat_inboxes (
        id integer GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY,
        owner integer NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
        provider text NOT NULL CHECK(provider IN ('whatsapp','facebook','instagram')),
        UNIQUE(owner, provider)
    )""",
    """CREATE TABLE IF NOT EXISTS chat_inbox_messages (
        id bigint GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY,
        inbox integer NOT NULL REFERENCES chat_inboxes(id) ON DELETE CASCADE,
        sender text NOT NULL,
        body text NOT NULL,
        received timestamptz NOT NULL DEFAULT now()
    )""",
    """CREATE TABLE IF NOT EXISTS chat_mail_tokens (
        account_id integer REFERENCES accounts(id) ON DELETE CASCADE,
        purpose text NOT NULL,
        digest text UNIQUE NOT NULL,
        created timestamptz NOT NULL DEFAULT now(),
        PRIMARY KEY(account_id, purpose)
    )""",
    """CREATE TABLE IF NOT EXISTS chat_attachments (
        id integer GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY,
        uploader_id integer REFERENCES accounts(id) ON DELETE SET NULL,
        filename text NOT NULL,
        mime text NOT NULL,
        size_bytes integer NOT NULL DEFAULT 0,
        content text NOT NULL,
        created_at timestamptz NOT NULL DEFAULT now()
    )""",
    """CREATE TABLE IF NOT EXISTS chat_threads (
        id integer GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY,
        peer_a integer REFERENCES accounts(id) ON DELETE CASCADE,
        peer_b integer REFERENCES accounts(id) ON DELETE CASCADE,
        room_id integer REFERENCES chat_rooms(id) ON DELETE CASCADE,
        root_message_id bigint,
        title text NOT NULL,
        creator_id integer REFERENCES accounts(id) ON DELETE SET NULL,
        created_at timestamptz NOT NULL DEFAULT now(),
        updated_at timestamptz NOT NULL DEFAULT now()
    )""",
    "ALTER TABLE chat_threads ADD COLUMN IF NOT EXISTS peer_a integer REFERENCES accounts(id) ON DELETE CASCADE",
    "ALTER TABLE chat_threads ADD COLUMN IF NOT EXISTS peer_b integer REFERENCES accounts(id) ON DELETE CASCADE",
    "ALTER TABLE chat_threads ADD COLUMN IF NOT EXISTS room_id integer REFERENCES chat_rooms(id) ON DELETE CASCADE",
    "ALTER TABLE chat_threads ADD COLUMN IF NOT EXISTS root_message_id bigint",
    "ALTER TABLE chat_threads ADD COLUMN IF NOT EXISTS title text NOT NULL DEFAULT 'Thread'",
    "ALTER TABLE chat_threads ADD COLUMN IF NOT EXISTS creator_id integer REFERENCES accounts(id) ON DELETE SET NULL",
    "ALTER TABLE chat_threads ADD COLUMN IF NOT EXISTS updated_at timestamptz NOT NULL DEFAULT now()",
    """CREATE TABLE IF NOT EXISTS chat_conv_threads (
        id integer GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY,
        peer_a integer REFERENCES accounts(id) ON DELETE CASCADE,
        peer_b integer REFERENCES accounts(id) ON DELETE CASCADE,
        room_id integer REFERENCES chat_rooms(id) ON DELETE CASCADE,
        root_message_id bigint,
        title text NOT NULL DEFAULT 'Thread',
        creator_id integer REFERENCES accounts(id) ON DELETE SET NULL,
        created_at timestamptz NOT NULL DEFAULT now(),
        updated_at timestamptz NOT NULL DEFAULT now()
    )""",
    "ALTER TABLE messages DROP CONSTRAINT IF EXISTS messages_thread_id_fkey",
    """CREATE TABLE IF NOT EXISTS messages (
        id bigint GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY,
        sender integer NOT NULL REFERENCES accounts(id),
        recipient integer REFERENCES accounts(id),
        body text NOT NULL,
        sent_at timestamptz NOT NULL DEFAULT now()
    )""",
    "ALTER TABLE messages ALTER COLUMN recipient DROP NOT NULL",
    "ALTER TABLE messages DROP CONSTRAINT IF EXISTS messages_check",
    "ALTER TABLE messages ADD COLUMN IF NOT EXISTS room_id integer REFERENCES chat_rooms(id) ON DELETE CASCADE",
    "ALTER TABLE messages ADD COLUMN IF NOT EXISTS parent_id bigint REFERENCES messages(id) ON DELETE SET NULL",
    "ALTER TABLE messages ADD COLUMN IF NOT EXISTS thread_id integer REFERENCES chat_threads(id) ON DELETE CASCADE",
    "ALTER TABLE messages ADD COLUMN IF NOT EXISTS edited_at timestamptz",
    "ALTER TABLE messages ADD COLUMN IF NOT EXISTS deleted_at timestamptz",
    "ALTER TABLE messages ADD COLUMN IF NOT EXISTS msg_type text NOT NULL DEFAULT 'text'",
    "ALTER TABLE messages ADD COLUMN IF NOT EXISTS attachment_id integer REFERENCES chat_attachments(id) ON DELETE SET NULL",
    "ALTER TABLE messages ADD COLUMN IF NOT EXISTS source_platform text NOT NULL DEFAULT 'sal-chat'",
    "ALTER TABLE messages ADD COLUMN IF NOT EXISTS read_at timestamptz",
    "ALTER TABLE messages ADD COLUMN IF NOT EXISTS metadata jsonb NOT NULL DEFAULT '{}'::jsonb",
    "CREATE INDEX IF NOT EXISTS idx_messages_room ON messages(room_id, id)",
    "CREATE INDEX IF NOT EXISTS idx_messages_thread ON messages(thread_id, id)",
    "CREATE INDEX IF NOT EXISTS idx_messages_recipient_unread ON messages(recipient, read_at, id)",

    """CREATE TABLE IF NOT EXISTS chat_reactions (
        message_id bigint NOT NULL REFERENCES messages(id) ON DELETE CASCADE,
        account_id integer NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
        emoji text NOT NULL,
        created_at timestamptz NOT NULL DEFAULT now(),
        PRIMARY KEY(message_id, account_id, emoji)
    )""",
    "ALTER TABLE chat_reactions ADD COLUMN IF NOT EXISTS message_id bigint",
    "ALTER TABLE chat_reactions ADD COLUMN IF NOT EXISTS account_id integer",
    "ALTER TABLE chat_reactions ADD COLUMN IF NOT EXISTS emoji text",
    "ALTER TABLE chat_reactions ADD COLUMN IF NOT EXISTS created_at timestamptz NOT NULL DEFAULT now()",

    """CREATE TABLE IF NOT EXISTS chat_message_reactions (
        message_id bigint NOT NULL REFERENCES messages(id) ON DELETE CASCADE,
        account_id integer NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
        emoji text NOT NULL,
        created_at timestamptz NOT NULL DEFAULT now(),
        PRIMARY KEY(message_id, account_id, emoji)
    )""",

    """CREATE TABLE IF NOT EXISTS chat_calls (
        id text PRIMARY KEY,
        call_type text NOT NULL CHECK(call_type IN ('audio', 'video')),
        scope_type text NOT NULL CHECK(scope_type IN ('direct', 'room')),
        peer_a integer REFERENCES accounts(id) ON DELETE CASCADE,
        peer_b integer REFERENCES accounts(id) ON DELETE CASCADE,
        room_id integer REFERENCES chat_rooms(id) ON DELETE CASCADE,
        initiator_id integer NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
        status text NOT NULL DEFAULT 'ringing' CHECK(status IN ('ringing', 'active', 'ended')),
        started_at timestamptz NOT NULL DEFAULT now(),
        answered_at timestamptz,
        ended_at timestamptz
    )""",
    """CREATE TABLE IF NOT EXISTS chat_call_participants (
        call_id text NOT NULL REFERENCES chat_calls(id) ON DELETE CASCADE,
        account_id integer NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
        joined_at timestamptz NOT NULL DEFAULT now(),
        left_at timestamptz,
        muted boolean NOT NULL DEFAULT false,
        video_enabled boolean NOT NULL DEFAULT false,
        screen_sharing boolean NOT NULL DEFAULT false,
        last_seen timestamptz NOT NULL DEFAULT now(),
        PRIMARY KEY(call_id, account_id)
    )""",
    """CREATE TABLE IF NOT EXISTS chat_call_signals (
        id bigint GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY,
        call_id text NOT NULL REFERENCES chat_calls(id) ON DELETE CASCADE,
        from_id integer NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
        to_id integer NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
        kind text NOT NULL,
        payload jsonb NOT NULL DEFAULT '{}'::jsonb,
        created_at timestamptz NOT NULL DEFAULT now()
    )""",
    "CREATE INDEX IF NOT EXISTS idx_call_signals_target ON chat_call_signals(to_id, id)",
    """CREATE TABLE IF NOT EXISTS chat_statuses (
        id integer GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY,
        account_id integer NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
        kind text NOT NULL DEFAULT 'text',
        text text NOT NULL DEFAULT '',
        bg_color text NOT NULL DEFAULT '#1e40af',
        media_mime text,
        media_content text,
        created_at timestamptz NOT NULL DEFAULT now(),
        expires_at timestamptz NOT NULL DEFAULT now() + interval '24 hours'
    )""",
    """CREATE TABLE IF NOT EXISTS chat_status_views (
        status_id integer NOT NULL REFERENCES chat_statuses(id) ON DELETE CASCADE,
        viewer_id integer NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
        viewed_at timestamptz NOT NULL DEFAULT now(),
        PRIMARY KEY(status_id, viewer_id)
    )""",
    "ALTER TABLE accounts ADD COLUMN IF NOT EXISTS phone text",
    "ALTER TABLE accounts ADD COLUMN IF NOT EXISTS contact_email text",
    "ALTER TABLE accounts ADD COLUMN IF NOT EXISTS former_names text NOT NULL DEFAULT '[]'",
    """CREATE TABLE IF NOT EXISTS chat_address_contacts (
        id integer GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY,
        owner_id integer NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
        uid text NOT NULL,
        display_name text NOT NULL,
        given_name text NOT NULL DEFAULT '',
        family_name text NOT NULL DEFAULT '',
        phone text NOT NULL DEFAULT '',
        email text NOT NULL DEFAULT '',
        organization text NOT NULL DEFAULT '',
        notes text NOT NULL DEFAULT '',
        linked_account_id integer REFERENCES accounts(id) ON DELETE SET NULL,
        carddav_href text NOT NULL DEFAULT '',
        raw_vcard text NOT NULL DEFAULT '',
        updated_at timestamptz NOT NULL DEFAULT now(),
        UNIQUE(owner_id, uid)
    )""",
    """CREATE TABLE IF NOT EXISTS chat_carddav_configs (
        owner_id integer PRIMARY KEY REFERENCES accounts(id) ON DELETE CASCADE,
        mode text NOT NULL DEFAULT 'none',
        server_url text NOT NULL DEFAULT '',
        username text NOT NULL DEFAULT '',
        password text NOT NULL DEFAULT '',
        book_name text NOT NULL DEFAULT 'contacts',
        last_synced_at timestamptz
    )""",
    """CREATE TABLE IF NOT EXISTS chat_mail_accounts (
        id integer GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY,
        owner_id integer NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
        label text NOT NULL DEFAULT 'E-Mail',
        email_address text NOT NULL,
        imap_host text NOT NULL,
        imap_port integer NOT NULL DEFAULT 993,
        imap_ssl boolean NOT NULL DEFAULT true,
        smtp_host text NOT NULL,
        smtp_port integer NOT NULL DEFAULT 587,
        smtp_security text NOT NULL DEFAULT 'starttls',
        username text NOT NULL,
        password text NOT NULL,
        created_at timestamptz NOT NULL DEFAULT now()
    )""",
]


SQLITE_SCHEMA_STATEMENTS = [
    """CREATE TABLE IF NOT EXISTS accounts (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        name TEXT UNIQUE NOT NULL,
        password_hash TEXT NOT NULL,
        suite_name TEXT,
        suite_subject TEXT UNIQUE,
        group_id INTEGER,
        email TEXT,
        verified INTEGER NOT NULL DEFAULT 0,
        notify INTEGER NOT NULL DEFAULT 0,
        handle TEXT UNIQUE,
        channel TEXT NOT NULL DEFAULT '{}',
        bio TEXT NOT NULL DEFAULT '',
        badges TEXT NOT NULL DEFAULT '[]',
        external_platform TEXT,
        external_id INTEGER,
        merged_into INTEGER REFERENCES accounts(id) ON DELETE SET NULL,
        is_admin INTEGER NOT NULL DEFAULT 0,
        phone TEXT,
        contact_email TEXT,
        former_names TEXT NOT NULL DEFAULT '[]',
        last_seen TEXT
    )""",
    "CREATE UNIQUE INDEX IF NOT EXISTS chat_external_identity ON accounts(external_platform, external_id)",
    "CREATE TABLE IF NOT EXISTS chat_settings (key TEXT PRIMARY KEY, value TEXT NOT NULL)",
    "CREATE TABLE IF NOT EXISTS chat_groups (id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT UNIQUE NOT NULL, can_send INTEGER NOT NULL DEFAULT 1)",
    """CREATE TABLE IF NOT EXISTS sessions (
        token TEXT PRIMARY KEY,
        account_id INTEGER NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
        chat_admin INTEGER NOT NULL DEFAULT 0,
        active_identity INTEGER REFERENCES accounts(id) ON DELETE SET NULL,
        expires TEXT NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS chat_images (
        account_id INTEGER REFERENCES accounts(id) ON DELETE CASCADE,
        slot TEXT NOT NULL,
        mime TEXT NOT NULL,
        content TEXT NOT NULL,
        PRIMARY KEY(account_id, slot)
    )""",
    """CREATE TABLE IF NOT EXISTS chat_identity_access (
        owner INTEGER REFERENCES accounts(id) ON DELETE CASCADE,
        identity INTEGER REFERENCES accounts(id) ON DELETE CASCADE,
        PRIMARY KEY(owner, identity)
    )""",
    """CREATE TABLE IF NOT EXISTS chat_spaces (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        owner INTEGER NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
        name TEXT NOT NULL,
        UNIQUE(owner, name)
    )""",
    """CREATE TABLE IF NOT EXISTS chat_space_members (
        space_id INTEGER REFERENCES chat_spaces(id) ON DELETE CASCADE,
        peer INTEGER REFERENCES accounts(id) ON DELETE CASCADE,
        PRIMARY KEY(space_id, peer)
    )""",
    """CREATE TABLE IF NOT EXISTS chat_rooms (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        name TEXT NOT NULL,
        description TEXT NOT NULL DEFAULT '',
        creator_id INTEGER REFERENCES accounts(id) ON DELETE SET NULL,
        avatar_mime TEXT,
        avatar_content TEXT,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS chat_room_members (
        room_id INTEGER NOT NULL REFERENCES chat_rooms(id) ON DELETE CASCADE,
        account_id INTEGER NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
        role TEXT NOT NULL DEFAULT 'member',
        joined_at TEXT NOT NULL,
        last_read_id INTEGER NOT NULL DEFAULT 0,
        PRIMARY KEY(room_id, account_id)
    )""",
    """CREATE TABLE IF NOT EXISTS chat_space_rooms (
        space_id INTEGER REFERENCES chat_spaces(id) ON DELETE CASCADE,
        room_id INTEGER REFERENCES chat_rooms(id) ON DELETE CASCADE,
        PRIMARY KEY(space_id, room_id)
    )""",
    """CREATE TABLE IF NOT EXISTS chat_favorites (
        owner_id INTEGER NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
        target_type TEXT NOT NULL,
        target_id INTEGER NOT NULL,
        created_at TEXT NOT NULL,
        PRIMARY KEY(owner_id, target_type, target_id)
    )""",
    """CREATE TABLE IF NOT EXISTS chat_inboxes (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        owner INTEGER NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
        provider TEXT NOT NULL,
        UNIQUE(owner, provider)
    )""",
    """CREATE TABLE IF NOT EXISTS chat_inbox_messages (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        inbox INTEGER NOT NULL REFERENCES chat_inboxes(id) ON DELETE CASCADE,
        sender TEXT NOT NULL,
        body TEXT NOT NULL,
        received TEXT NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS chat_mail_tokens (
        account_id INTEGER REFERENCES accounts(id) ON DELETE CASCADE,
        purpose TEXT NOT NULL,
        digest TEXT UNIQUE NOT NULL,
        created TEXT NOT NULL,
        PRIMARY KEY(account_id, purpose)
    )""",
    """CREATE TABLE IF NOT EXISTS chat_attachments (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        uploader_id INTEGER REFERENCES accounts(id) ON DELETE SET NULL,
        filename TEXT NOT NULL,
        mime TEXT NOT NULL,
        size_bytes INTEGER NOT NULL DEFAULT 0,
        content TEXT NOT NULL,
        created_at TEXT NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS chat_threads (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        peer_a INTEGER REFERENCES accounts(id) ON DELETE CASCADE,
        peer_b INTEGER REFERENCES accounts(id) ON DELETE CASCADE,
        room_id INTEGER REFERENCES chat_rooms(id) ON DELETE CASCADE,
        root_message_id INTEGER,
        title TEXT NOT NULL,
        creator_id INTEGER REFERENCES accounts(id) ON DELETE SET NULL,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS chat_conv_threads (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        peer_a INTEGER REFERENCES accounts(id) ON DELETE CASCADE,
        peer_b INTEGER REFERENCES accounts(id) ON DELETE CASCADE,
        room_id INTEGER REFERENCES chat_rooms(id) ON DELETE CASCADE,
        root_message_id INTEGER,
        title TEXT NOT NULL DEFAULT 'Thread',
        creator_id INTEGER REFERENCES accounts(id) ON DELETE SET NULL,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS messages (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        sender INTEGER NOT NULL REFERENCES accounts(id),
        recipient INTEGER REFERENCES accounts(id),
        room_id INTEGER REFERENCES chat_rooms(id) ON DELETE CASCADE,
        parent_id INTEGER REFERENCES messages(id) ON DELETE SET NULL,
        thread_id INTEGER,
        body TEXT NOT NULL,
        sent_at TEXT NOT NULL,
        edited_at TEXT,
        deleted_at TEXT,
        msg_type TEXT NOT NULL DEFAULT 'text',
        attachment_id INTEGER REFERENCES chat_attachments(id) ON DELETE SET NULL,
        source_platform TEXT NOT NULL DEFAULT 'sal-chat',
        read_at TEXT,
        metadata TEXT NOT NULL DEFAULT '{}'
    )""",
    """CREATE TABLE IF NOT EXISTS chat_reactions (
        message_id INTEGER NOT NULL REFERENCES messages(id) ON DELETE CASCADE,
        account_id INTEGER NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
        emoji TEXT NOT NULL,
        created_at TEXT NOT NULL,
        PRIMARY KEY(message_id, account_id, emoji)
    )""",
    """CREATE TABLE IF NOT EXISTS chat_message_reactions (
        message_id INTEGER NOT NULL REFERENCES messages(id) ON DELETE CASCADE,
        account_id INTEGER NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
        emoji TEXT NOT NULL,
        created_at TEXT NOT NULL,
        PRIMARY KEY(message_id, account_id, emoji)
    )""",
    """CREATE TABLE IF NOT EXISTS chat_calls (
        id TEXT PRIMARY KEY,
        call_type TEXT NOT NULL,
        scope_type TEXT NOT NULL,
        peer_a INTEGER REFERENCES accounts(id) ON DELETE CASCADE,
        peer_b INTEGER REFERENCES accounts(id) ON DELETE CASCADE,
        room_id INTEGER REFERENCES chat_rooms(id) ON DELETE CASCADE,
        initiator_id INTEGER NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
        status TEXT NOT NULL DEFAULT 'ringing',
        started_at TEXT NOT NULL,
        answered_at TEXT,
        ended_at TEXT
    )""",
    """CREATE TABLE IF NOT EXISTS chat_call_participants (
        call_id TEXT NOT NULL REFERENCES chat_calls(id) ON DELETE CASCADE,
        account_id INTEGER NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
        joined_at TEXT NOT NULL,
        left_at TEXT,
        muted INTEGER NOT NULL DEFAULT 0,
        video_enabled INTEGER NOT NULL DEFAULT 0,
        screen_sharing INTEGER NOT NULL DEFAULT 0,
        last_seen TEXT NOT NULL,
        PRIMARY KEY(call_id, account_id)
    )""",
    """CREATE TABLE IF NOT EXISTS chat_call_signals (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        call_id TEXT NOT NULL REFERENCES chat_calls(id) ON DELETE CASCADE,
        from_id INTEGER NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
        to_id INTEGER NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
        kind TEXT NOT NULL,
        payload TEXT NOT NULL DEFAULT '{}',
        created_at TEXT NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS chat_statuses (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        account_id INTEGER NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
        kind TEXT NOT NULL DEFAULT 'text',
        text TEXT NOT NULL DEFAULT '',
        bg_color TEXT NOT NULL DEFAULT '#1e40af',
        media_mime TEXT,
        media_content TEXT,
        created_at TEXT NOT NULL,
        expires_at TEXT NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS chat_status_views (
        status_id INTEGER NOT NULL REFERENCES chat_statuses(id) ON DELETE CASCADE,
        viewer_id INTEGER NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
        viewed_at TEXT NOT NULL,
        PRIMARY KEY(status_id, viewer_id)
    )""",
    """CREATE TABLE IF NOT EXISTS chat_address_contacts (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        owner_id INTEGER NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
        uid TEXT NOT NULL,
        display_name TEXT NOT NULL,
        given_name TEXT NOT NULL DEFAULT '',
        family_name TEXT NOT NULL DEFAULT '',
        phone TEXT NOT NULL DEFAULT '',
        email TEXT NOT NULL DEFAULT '',
        organization TEXT NOT NULL DEFAULT '',
        notes TEXT NOT NULL DEFAULT '',
        linked_account_id INTEGER REFERENCES accounts(id) ON DELETE SET NULL,
        carddav_href TEXT NOT NULL DEFAULT '',
        raw_vcard TEXT NOT NULL DEFAULT '',
        updated_at TEXT NOT NULL,
        UNIQUE(owner_id, uid)
    )""",
    """CREATE TABLE IF NOT EXISTS chat_carddav_configs (
        owner_id INTEGER PRIMARY KEY REFERENCES accounts(id) ON DELETE CASCADE,
        mode TEXT NOT NULL DEFAULT 'none',
        server_url TEXT NOT NULL DEFAULT '',
        username TEXT NOT NULL DEFAULT '',
        password TEXT NOT NULL DEFAULT '',
        book_name TEXT NOT NULL DEFAULT 'contacts',
        last_synced_at TEXT
    )""",
    """CREATE TABLE IF NOT EXISTS chat_mail_accounts (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        owner_id INTEGER NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
        label TEXT NOT NULL DEFAULT 'E-Mail',
        email_address TEXT NOT NULL,
        imap_host TEXT NOT NULL,
        imap_port INTEGER NOT NULL DEFAULT 993,
        imap_ssl INTEGER NOT NULL DEFAULT 1,
        smtp_host TEXT NOT NULL,
        smtp_port INTEGER NOT NULL DEFAULT 587,
        smtp_security TEXT NOT NULL DEFAULT 'starttls',
        username TEXT NOT NULL,
        password TEXT NOT NULL,
        created_at TEXT NOT NULL
    )""",
]


REFERRAL_SCHEMA = [
    "CREATE TABLE IF NOT EXISTS chat_referral_codes (code TEXT PRIMARY KEY, owner_id INTEGER NOT NULL REFERENCES accounts(id) ON DELETE CASCADE)",
    "CREATE TABLE IF NOT EXISTS chat_referrals (account_id INTEGER PRIMARY KEY REFERENCES accounts(id) ON DELETE CASCADE, owner_id INTEGER REFERENCES accounts(id) ON DELETE SET NULL, created_at TEXT NOT NULL)",
]

def init_db() -> None:
    with get_db() as db:
        stmts = SQLITE_SCHEMA_STATEMENTS if db.sqlite else POSTGRES_SCHEMA_STATEMENTS
        for stmt in [*stmts, *REFERRAL_SCHEMA, "CREATE TABLE IF NOT EXISTS chat_phone_accounts (id TEXT PRIMARY KEY, owner_id INTEGER NOT NULL REFERENCES accounts(id) ON DELETE CASCADE, label TEXT NOT NULL, url TEXT NOT NULL, secret TEXT NOT NULL)"]:
            db.execute(stmt)
