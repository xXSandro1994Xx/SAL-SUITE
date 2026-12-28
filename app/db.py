"""Datenbankschicht für SAL AI (PostgreSQL primär über DATABASE_URL, SQLite-Fallback)."""
from __future__ import annotations

import json
import logging
import os
import re
import sqlite3
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from . import branding

log = logging.getLogger("uvicorn.error")

ROOT = branding.ROOT
DATA = branding.resolve_data_dir()
SONGS_DIR = branding.resolve_songs_dir(DATA)
MODELS_DIR = ROOT / "engine" / "acestep.cpp" / "models"
DB_PATH = branding.resolve_db_path(DATA)
STUDIO_MEDIA_DIR = DATA / "studio-media"
REMIXES_DIR = DATA / "remixes"
VOICE_DIR = DATA / "voice-profiles"
TRAINING_DIR = DATA / "artist-training"
VISUAL_DIR = DATA / "visual-training"

DATABASE_URL = (
    os.environ.get("DATABASE_URL")
    or os.environ.get("SAL_AI_DATABASE_URL")
    or ""
).strip()

_PG_DRIVER = None
_PG_INTEGRITY_ERRORS: tuple[type[BaseException], ...] = ()

if DATABASE_URL.startswith(("postgresql://", "postgres://", "postgresql+psycopg://", "postgresql+psycopg2://")):
    _norm_url = DATABASE_URL
    if _norm_url.startswith("postgres://"):
        _norm_url = "postgresql://" + _norm_url[len("postgres://"):]
    elif _norm_url.startswith("postgresql+psycopg://"):
        _norm_url = "postgresql://" + _norm_url[len("postgresql+psycopg://"):]
    elif _norm_url.startswith("postgresql+psycopg2://"):
        _norm_url = "postgresql://" + _norm_url[len("postgresql+psycopg2://"):]
    DATABASE_URL = _norm_url
    try:
        import psycopg  # type: ignore
        from psycopg.rows import dict_row  # type: ignore

        _PG_DRIVER = "psycopg"
        _PG_INTEGRITY_ERRORS = (psycopg.IntegrityError,)
    except ImportError:
        try:
            import psycopg2  # type: ignore
            import psycopg2.extras  # type: ignore

            _PG_DRIVER = "psycopg2"
            _PG_INTEGRITY_ERRORS = (psycopg2.IntegrityError,)
        except ImportError as exc:
            raise RuntimeError(
                "DATABASE_URL ist auf PostgreSQL gesetzt, aber weder 'psycopg' noch 'psycopg2' ist installiert. "
                "Bitte installiere 'pip install psycopg[binary]'."
            ) from exc
    BACKEND = "postgresql"
else:
    BACKEND = "sqlite"

IntegrityError: tuple[type[BaseException], ...] = (sqlite3.IntegrityError, *_PG_INTEGRITY_ERRORS)


def is_postgres() -> bool:
    return BACKEND == "postgresql"


def _engine_conf() -> dict:
    """Vom Installer geschrieben (data/engine.conf): MODE=single|split, LM_FILE=…"""
    conf = {}
    try:
        for line in (DATA / "engine.conf").read_text().splitlines():
            if "=" in line:
                k, v = line.split("=", 1)
                conf[k.strip()] = v.strip()
    except OSError:
        pass
    return conf


_conf = _engine_conf()
if _conf.get("LM_DEVICE") == "cpu":
    _conf["MODE"] = "split"


def lm_device() -> str:
    """„cpu“ = Sprachmodell erzwungen auf der CPU, sonst „auto“."""
    return "cpu" if _engine_conf().get("LM_DEVICE") == "cpu" else "auto"


def set_lm_device(value: str) -> None:
    """Schreibt LM_DEVICE in data/engine.conf (alle anderen Zeilen bleiben)."""
    path = DATA / "engine.conf"
    try:
        lines = [l for l in path.read_text().splitlines() if not l.startswith("LM_DEVICE=")]
    except OSError:
        lines = []
    if value == "cpu":
        lines.append("LM_DEVICE=cpu")
    DATA.mkdir(exist_ok=True)
    path.write_text("\n".join(lines) + ("\n" if lines else ""))


DEFAULT_SETTINGS = {
    "server_url": "http://127.0.0.1:8085",
    "lm_url": "" if _conf.get("MODE") == "single" else "http://127.0.0.1:8086",
    "lm_model": _conf.get("LM_FILE", ""),
    "poll_interval": 1.5,
    "timeout_minutes": 30,
    "dit": "standard",
    "highs": "on",
    "export_format": "wav",
    "songs_dir": "",
    "image_mode": "both",
    "image_api_key": "",
    "image_profile": "balanced",
    "image_fp8": "off",
    "image_fast_disk": "off",
    "image_fallback_cover": "on",
    "image_quality": "high",           # fast | balanced | high
    "sal_music_url": "",               # z. B. https://music.s-sal.de oder http://sal-music:8000
    "sal_suite_url": "",               # z. B. https://sal-sys.de
    "sal_sso_secret": "",              # SAL_MUSIC_SSO_SECRET / SAL_AGENCY_API_KEY
    "sal_agency_api_key": "",          # API-Key für SAL Music /api/agency/v1/sso/...
}

_lock = threading.RLock()
_tx_depth = 0


# ---------------------------------------------------------------- SQL-Übersetzung SQLite -> PostgreSQL

def _replace_qmarks(sql: str) -> str:
    """Ersetzt SQLite-Platzhalter '?' durch PostgreSQL '%s' außerhalb von String-Literalen."""
    out: list[str] = []
    in_single = False
    in_double = False
    i = 0
    n = len(sql)
    while i < n:
        ch = sql[i]
        if ch == "'" and not in_double:
            in_single = not in_single
            out.append(ch)
        elif ch == '"' and not in_single:
            in_double = not in_double
            out.append(ch)
        elif ch == "%" and not in_single and not in_double:
            out.append("%%")
        elif ch == "?" and not in_single and not in_double:
            out.append("%s")
        else:
            out.append(ch)
        i += 1
    return "".join(out)


def _translate_sql_pg(sql: str) -> str:
    """Übersetzt einfache SQLite-Dialekt-Konstrukte sauber nach PostgreSQL."""
    s = sql
    s = re.sub(r"\bINTEGER\s+PRIMARY\s+KEY\s+AUTOINCREMENT\b", "SERIAL PRIMARY KEY", s, flags=re.IGNORECASE)
    s = re.sub(r"\bBLOB\b", "BYTEA", s)
    s = re.sub(r"\bCOLLATE\s+NOCASE\b", "", s, flags=re.IGNORECASE)
    s = re.sub(
        r"lower\s*\(\s*hex\s*\(\s*randomblob\s*\(\s*16\s*\)\s*\)\s*\)",
        "md5(random()::text || clock_timestamp()::text)",
        s,
        flags=re.IGNORECASE,
    )
    # SQLite-Kompatibilität: INSERT OR IGNORE -> ON CONFLICT DO NOTHING (einfache Fälle)
    if re.search(r"\bINSERT\s+OR\s+IGNORE\s+INTO\b", s, flags=re.IGNORECASE):
        s = re.sub(r"\bINSERT\s+OR\s+IGNORE\s+INTO\b", "INSERT INTO", s, flags=re.IGNORECASE)
        if "ON CONFLICT" not in s.upper():
            s = s.rstrip().rstrip(";") + " ON CONFLICT DO NOTHING"
    return _replace_qmarks(s)


def _split_sql_script(script: str) -> list[str]:
    """Teilt ein SQL-Skript an ';' außerhalb von Strings und Kommentaren."""
    stmts: list[str] = []
    buf: list[str] = []
    in_single = False
    in_double = False
    in_line_comment = False
    i = 0
    n = len(script)
    while i < n:
        ch = script[i]
        nxt = script[i + 1] if i + 1 < n else ""
        if in_line_comment:
            if ch == "\n":
                in_line_comment = False
                buf.append(ch)
            i += 1
            continue
        if not in_single and not in_double and ch == "-" and nxt == "-":
            in_line_comment = True
            i += 2
            continue
        if ch == "'" and not in_double:
            in_single = not in_single
            buf.append(ch)
        elif ch == '"' and not in_single:
            in_double = not in_double
            buf.append(ch)
        elif ch == ";" and not in_single and not in_double:
            stmt = "".join(buf).strip()
            if stmt:
                stmts.append(stmt)
            buf = []
        else:
            buf.append(ch)
        i += 1
    tail = "".join(buf).strip()
    if tail:
        stmts.append(tail)
    return stmts


def _normalize_row(row: Any) -> dict | None:
    if row is None:
        return None
    d = dict(row)
    for k, v in d.items():
        if isinstance(v, memoryview):
            d[k] = bytes(v)
    return d


class _PgCursorProxy:
    def __init__(self, cur):
        self._cur = cur
        self.rowcount = cur.rowcount

    def fetchone(self):
        return _normalize_row(self._cur.fetchone())

    def fetchall(self):
        return [_normalize_row(r) for r in self._cur.fetchall()]

    def __iter__(self):
        return iter(self.fetchall())


class _PgConnectionWrapper:
    """Wrapper um psycopg/psycopg2 mit derselben API wie sqlite3.Connection."""

    def __init__(self, dsn: str):
        self._dsn = dsn
        self._raw = self._open()

    def _open(self):
        last_err: Exception | None = None
        for attempt in range(8):
            try:
                if _PG_DRIVER == "psycopg":
                    import psycopg  # type: ignore
                    from psycopg.rows import dict_row  # type: ignore

                    con = psycopg.connect(
                        self._dsn,
                        row_factory=dict_row,
                        autocommit=False,
                        client_encoding="utf8",
                    )
                    return con
                import psycopg2  # type: ignore
                import psycopg2.extras  # type: ignore

                con = psycopg2.connect(self._dsn)
                con.set_client_encoding("UTF8")
                con.autocommit = False
                return con
            except Exception as exc:  # noqa: BLE001
                last_err = exc
                if attempt < 7:
                    log.warning("[SAL AI DB] PostgreSQL noch nicht bereit (Versuch %d/8): %s", attempt + 1, exc)
                    time.sleep(1.0)
        assert last_err is not None
        raise last_err

    def _ensure_alive(self):
        if getattr(self._raw, "closed", False) or getattr(self._raw, "broken", False):
            self._raw = self._open()

    def _cursor(self):
        self._ensure_alive()
        if _PG_DRIVER == "psycopg":
            return self._raw.cursor()
        import psycopg2.extras  # type: ignore

        return self._raw.cursor(cursor_factory=psycopg2.extras.RealDictCursor)

    def execute(self, sql: str, args: tuple | list = ()):
        pg_sql = _translate_sql_pg(sql)
        try:
            cur = self._cursor()
            cur.execute(pg_sql, tuple(args) if args else None)
            return _PgCursorProxy(cur)
        except Exception as exc:  # noqa: BLE001
            # Bei abgebrochener Verbindung außerhalb expliziter Transaktion einmal neu verbinden
            if _tx_depth == 0 and any(k in type(exc).__name__.lower() for k in ("operational", "interface")):
                try:
                    self._raw.close()
                except Exception:  # noqa: BLE001
                    pass
                self._raw = self._open()
                cur = self._cursor()
                cur.execute(pg_sql, tuple(args) if args else None)
                return _PgCursorProxy(cur)
            raise

    def executemany(self, sql: str, seq):
        pg_sql = _translate_sql_pg(sql)
        cur = self._cursor()
        cur.executemany(pg_sql, [tuple(a) for a in seq])
        return _PgCursorProxy(cur)

    def executescript(self, script: str):
        for stmt in _split_sql_script(script):
            self.execute(stmt)

    def commit(self):
        self._raw.commit()

    def rollback(self):
        self._raw.rollback()

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        if exc_type is None:
            self.commit()
        else:
            self.rollback()
        return False


def songs_dir() -> Path:
    """Ordner für die fertigen Songs: Einstellung oder data/songs."""
    custom = ""
    try:
        r = one("SELECT value FROM settings WHERE key='songs_dir'")
        custom = json.loads(r["value"]) if r else ""
    except Exception:  # noqa: BLE001
        custom = ""
    d = Path(custom).expanduser() if custom else SONGS_DIR
    d.mkdir(parents=True, exist_ok=True)
    return d


def studio_media_dir() -> Path:
    STUDIO_MEDIA_DIR.mkdir(parents=True, exist_ok=True)
    return STUDIO_MEDIA_DIR


def remixes_dir() -> Path:
    REMIXES_DIR.mkdir(parents=True, exist_ok=True)
    return REMIXES_DIR


def voice_dir() -> Path:
    VOICE_DIR.mkdir(parents=True, exist_ok=True)
    return VOICE_DIR


def training_dir() -> Path:
    TRAINING_DIR.mkdir(parents=True, exist_ok=True)
    return TRAINING_DIR


def visual_dir() -> Path:
    VISUAL_DIR.mkdir(parents=True, exist_ok=True)
    return VISUAL_DIR


def connect():
    DATA.mkdir(exist_ok=True)
    SONGS_DIR.mkdir(exist_ok=True)
    if is_postgres():
        log.info("[SAL AI DB] Verbinde mit PostgreSQL-Datenbank …")
        return _PgConnectionWrapper(DATABASE_URL)
    con = sqlite3.connect(DB_PATH, check_same_thread=False)
    con.execute("PRAGMA foreign_keys = ON")
    con.row_factory = sqlite3.Row
    return con


_con = None


def _get_con():
    """Lazy-Verbindung: verhindert Absturz beim Modul-Import, falls PostgreSQL noch startet."""
    global _con
    if _con is None:
        with _lock:
            if _con is None:
                _con = connect()
    return _con


def db_info() -> dict:
    """Liefert Statusinformationen zur aktiven Datenbank (für Admin/Einstellungen)."""
    safe_target = str(DB_PATH)
    if is_postgres():
        # Passwort aus DSN maskieren
        safe_target = re.sub(r"://([^:@]+):[^@]+@", r"://\1:***@", DATABASE_URL)
    return {
        "backend": BACKEND,
        "driver": _PG_DRIVER or "sqlite3",
        "target": safe_target,
        "is_postgres": is_postgres(),
    }


def table_columns(table: str, con=None) -> set[str]:
    """Liefert die Spaltennamen einer Tabelle (PostgreSQL & SQLite kompatibel)."""
    c = con or _get_con()
    if is_postgres():
        rows = c.execute(
            "SELECT a.attname::text AS name "
            "FROM pg_attribute a "
            "JOIN pg_class c ON a.attrelid = c.oid "
            "JOIN pg_namespace n ON c.relnamespace = n.oid "
            "WHERE n.nspname = current_schema() AND c.relname = ? "
            "AND a.attnum > 0 AND NOT a.attisdropped",
            (table,),
        ).fetchall()
        return {
            r["name"].decode("utf-8") if isinstance(r["name"], (bytes, bytearray)) else str(r["name"])
            for r in rows
        }
    return {str(r["name"]) for r in c.execute(f"PRAGMA table_info({table})").fetchall()}


def ensure_column(table: str, column: str, col_type: str = "TEXT", con=None) -> bool:
    """Fügt eine Spalte idempotent hinzu, falls sie noch nicht existiert."""
    c = con or _get_con()
    if is_postgres():
        c.execute(f"ALTER TABLE {table} ADD COLUMN IF NOT EXISTS {column} {col_type}")
        return True
    if column not in table_columns(table, c):
        c.execute(f"ALTER TABLE {table} ADD COLUMN {column} {col_type}")
        return True
    return False


def init():
    with _lock:
        c = _get_con()
        c.executescript(
            """
            CREATE TABLE IF NOT EXISTS songs (
                id          TEXT PRIMARY KEY,
                group_id    TEXT NOT NULL,
                created_at  TEXT NOT NULL,
                finished_at TEXT,
                status      TEXT NOT NULL,
                message     TEXT,
                title       TEXT,
                caption     TEXT NOT NULL,
                lyrics      TEXT,
                seed        INTEGER NOT NULL,
                params      TEXT NOT NULL,
                result_meta TEXT,
                engine      TEXT,
                file        TEXT,
                favorite    INTEGER NOT NULL DEFAULT 0
            );
            CREATE TABLE IF NOT EXISTS song_covers (
                song_id TEXT PRIMARY KEY REFERENCES songs(id) ON DELETE CASCADE,
                png BLOB NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_songs_status ON songs(status);
            CREATE INDEX IF NOT EXISTS idx_songs_group ON songs(group_id);
            CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS folders (id TEXT PRIMARY KEY, name TEXT NOT NULL, created_at TEXT NOT NULL);
            """
        )
        ensure_column("songs", "folder_id", "TEXT", c)
        ensure_column("songs", "started_at", "TEXT", c)
        for col in ("parent_song_id", "remix_mode", "reference_beat_path", "vocal_take_path"):
            ensure_column("songs", col, "TEXT", c)
        c.execute("CREATE INDEX IF NOT EXISTS idx_songs_parent ON songs(parent_song_id)")
        for table in ("songs", "folders"):
            ensure_column(table, "owner", "TEXT", c)
            c.execute(f"CREATE INDEX IF NOT EXISTS idx_{table}_owner ON {table}(owner)")
        c.executescript(
            """
            CREATE TABLE IF NOT EXISTS song_shares (
                song_id TEXT NOT NULL REFERENCES songs(id) ON DELETE CASCADE,
                recipient TEXT NOT NULL REFERENCES users(username) ON UPDATE CASCADE ON DELETE CASCADE,
                PRIMARY KEY (song_id, recipient)
            );
            CREATE TABLE IF NOT EXISTS public_shares (
                song_id TEXT PRIMARY KEY REFERENCES songs(id) ON DELETE CASCADE,
                token TEXT UNIQUE NOT NULL
            );
            """
        )
        admin = c.execute("SELECT account_id FROM users WHERE role='admin' ORDER BY username LIMIT 1").fetchone()
        if admin:
            for table in ("songs", "folders"):
                c.execute(f"UPDATE {table} SET owner=? WHERE owner IS NULL", (admin["account_id"],))
        c.execute("UPDATE songs SET status=CASE WHEN owner='' THEN 'cancelled' ELSE 'queued' END, message=NULL WHERE status='running'")
        c.commit()


@contextmanager
def transaction():
    global _tx_depth
    with _lock:
        c = _get_con()
        _tx_depth += 1
        try:
            yield c
            if _tx_depth == 1:
                c.commit()
        except Exception:
            if _tx_depth == 1:
                c.rollback()
            raise
        finally:
            _tx_depth -= 1


def execute(sql: str, args: tuple = ()) -> int:
    with _lock:
        c = _get_con()
        try:
            cursor = c.execute(sql, args)
            if _tx_depth == 0:
                c.commit()
            return cursor.rowcount
        except Exception:
            if _tx_depth == 0:
                c.rollback()
            raise


def query(sql: str, args: tuple = ()) -> list[dict]:
    with _lock:
        c = _get_con()
        try:
            rows = c.execute(sql, args).fetchall()
            if is_postgres() and _tx_depth == 0:
                c.commit()
            if is_postgres():
                return rows
            return [_normalize_row(r) for r in rows]
        except Exception:
            if _tx_depth == 0:
                c.rollback()
            raise


def one(sql: str, args: tuple = ()) -> dict | None:
    rows = query(sql, args)
    return rows[0] if rows else None


def get_settings() -> dict:
    s = dict(DEFAULT_SETTINGS)
    for r in query("SELECT key, value FROM settings"):
        if r["key"] in DEFAULT_SETTINGS:
            s[r["key"]] = json.loads(r["value"])
    if _conf.get("MODE") == "single" and s["lm_url"].rstrip("/") == "http://127.0.0.1:8086":
        s["lm_url"] = ""
    return s


def save_settings(values: dict) -> dict:
    for k, v in values.items():
        if k not in DEFAULT_SETTINGS:
            continue
        if v == DEFAULT_SETTINGS[k]:
            execute("DELETE FROM settings WHERE key=?", (k,))
        else:
            execute(
                "INSERT INTO settings(key, value) VALUES(?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (k, json.dumps(v)),
            )
    return get_settings()
