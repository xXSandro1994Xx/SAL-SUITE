"""PostgreSQL + SQLite Kompatibilitätsschicht & automatische SQLite→PostgreSQL-Migration für SAL Videos."""
import logging
import os
import re
import sqlite3
import threading
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Set, Tuple
from urllib.parse import urlsplit, urlunsplit

logger = logging.getLogger(__name__)

try:
    import psycopg2
    import psycopg2.extras
    import psycopg2.pool
except ImportError:
    psycopg2 = None  # type: ignore[assignment]


class CompatIntegrityError(sqlite3.IntegrityError):
    """Wrapt psycopg2.IntegrityError als sqlite3.IntegrityError für nahtlose Kompatibilität."""


class CompatDatabaseError(sqlite3.Error):
    """Wrapt psycopg2.Error als sqlite3.Error für nahtlose Kompatibilität."""


_PG_NOOP_PRAGMAS = {
    "journal_mode",
    "synchronous",
    "busy_timeout",
    "cache_size",
    "temp_store",
    "foreign_keys",
}

_pool_lock = threading.Lock()
_pg_pools: Dict[str, Any] = {}
_serial_id_tables_lock = threading.Lock()
_serial_id_tables: Optional[Set[str]] = None


def normalize_postgres_dsn(raw_url: str) -> str:
    """Normalisiert SQLAlchemy-URLs wie postgresql+psycopg2://... zu psycopg2-kompatiblem DSN."""
    url = (raw_url or "").strip()
    if url.startswith("postgresql+psycopg2://"):
        return "postgresql://" + url[len("postgresql+psycopg2://"):]
    if url.startswith("postgres://"):
        return "postgresql://" + url[len("postgres://"):]
    return url


def is_postgres_url(raw_url: str) -> bool:
    u = (raw_url or "").strip().lower()
    return u.startswith(("postgresql://", "postgres://", "postgresql+psycopg2://"))


def ensure_pg_database(database_url: str) -> None:
    """Erstellt die Ziel-Datenbank (z. B. sal_videos) automatisch, falls sie auf dem Postgres-Server noch fehlt."""
    if psycopg2 is None:
        raise RuntimeError("psycopg2 ist nicht installiert (bitte psycopg2-binary in requirements.txt installieren).")
    dsn = normalize_postgres_dsn(database_url)
    parts = urlsplit(dsn)
    target_db = (parts.path or "").lstrip("/")
    if not target_db or not re.fullmatch(r"[A-Za-z0-9_]+", target_db):
        return
    try:
        test_conn = psycopg2.connect(dsn, connect_timeout=5)
        test_conn.close()
        return
    except psycopg2.OperationalError as exc:
        msg = str(exc).lower()
        if "does not exist" not in msg:
            raise
    # Über Wartungsdatenbank (postgres oder agency) anlegen
    for maint_db in ("postgres", "agency"):
        maint_dsn = urlunsplit((parts.scheme, parts.netloc, "/" + maint_db, parts.query, parts.fragment))
        try:
            conn = psycopg2.connect(maint_dsn, connect_timeout=5)
            conn.autocommit = True
            try:
                with conn.cursor() as cur:
                    cur.execute("SELECT 1 FROM pg_database WHERE datname = %s", (target_db,))
                    if not cur.fetchone():
                        cur.execute(f'CREATE DATABASE "{target_db}"')
                        logger.info("PostgreSQL-Datenbank '%s' automatisch erstellt.", target_db)
            finally:
                conn.close()
            return
        except psycopg2.Error:
            continue


def _convert_quotes_and_placeholders(sql: str, has_params: bool) -> str:
    """Wandelt SQLite-Doppelanführungszeichen-Literale und ?-Platzhalter token-sicher für PostgreSQL um."""
    out: List[str] = []
    i = 0
    n = len(sql)
    while i < n:
        ch = sql[i]
        if ch == "'":
            # Single-quoted SQL-String unverändert kopieren (nur % escapen falls Params aktiv)
            out.append("'")
            i += 1
            while i < n:
                c = sql[i]
                if c == "'":
                    out.append("'")
                    i += 1
                    if i < n and sql[i] == "'":
                        out.append("'")
                        i += 1
                        continue
                    break
                if c == "%" and has_params:
                    out.append("%%")
                else:
                    out.append(c)
                i += 1
        elif ch == '"':
            # SQLite nutzt "..." im Projekt ausschließlich für String-Literale -> '...'
            out.append("'")
            i += 1
            while i < n:
                c = sql[i]
                if c == '"':
                    if i + 1 < n and sql[i + 1] == '"':
                        out.append('"')
                        i += 2
                        continue
                    out.append("'")
                    i += 1
                    break
                if c == "'":
                    out.append("''")
                elif c == "%" and has_params:
                    out.append("%%")
                else:
                    out.append(c)
                i += 1
        elif ch == "?":
            out.append("%s")
            i += 1
        elif ch == "%" and has_params:
            out.append("%%")
            i += 1
        else:
            out.append(ch)
            i += 1
    return "".join(out)


def translate_sqlite_to_pg(sql: str, has_params: bool = False) -> Tuple[str, Optional[str]]:
    """
    Übersetzt eine SQLite-Abfrage sauber nach PostgreSQL.
    Gibt (pg_sql, special_kind) zurück. special_kind ist None für normales SQL,
    oder 'noop' / 'table_info:<tbl>' / 'empty' / 'begin'.
    """
    stripped = (sql or "").strip()
    if not stripped:
        return "", "noop"

    low = stripped.lower()
    if low.startswith("pragma "):
        m_ti = re.match(r"pragma\s+table_info\s*\(\s*['\"]?([A-Za-z0-9_]+)['\"]?\s*\)", stripped, re.I)
        if m_ti:
            return m_ti.group(1).lower(), "table_info"
        m_il = re.match(r"pragma\s+(?:index_list|index_info)\s*\(", stripped, re.I)
        if m_il:
            return "", "empty"
        m_key = re.match(r"pragma\s+([A-Za-z0-9_]+)", stripped, re.I)
        if m_key and m_key.group(1).lower() in _PG_NOOP_PRAGMAS:
            return "", "noop"
        return "", "noop"

    if re.fullmatch(r"begin(?:\s+immediate|\s+deferred|\s+exclusive)?", low):
        return "", "begin"

    text = _convert_quotes_and_placeholders(stripped, has_params=has_params)

    # SQLite-spezifische Funktionen & Ausdrücke
    text = re.sub(r"\bchar\s*\(\s*112\s*,\s*117\s*,\s*98\s*,\s*108\s*,\s*105\s*,\s*99\s*\)", "'public'", text, flags=re.I)
    text = re.sub(r"\bdate\s*\(\s*'now'\s*\)", "CURRENT_DATE::text", text, flags=re.I)

    # CREATE TABLE Anpassungen
    if re.match(r"create\s+table\b", text, re.I):
        text = re.sub(r"\bINTEGER\s+PRIMARY\s+KEY\s+AUTOINCREMENT\b", "SERIAL PRIMARY KEY", text, flags=re.I)
        text = re.sub(r"\bINTEGER\s+PRIMARY\s+KEY\b", "SERIAL PRIMARY KEY", text, flags=re.I)
        text = re.sub(r"\bCOLLATE\s+NOCASE\b", "", text, flags=re.I)
        text = re.sub(
            r"\bDEFAULT\s+CURRENT_TIMESTAMP\b",
            "DEFAULT (to_char(CURRENT_TIMESTAMP AT TIME ZONE 'UTC', 'YYYY-MM-DD HH24:MI:SS'))",
            text,
            flags=re.I,
        )
    else:
        # Standalone CURRENT_TIMESTAMP (z. B. in UPDATE / CASE WHEN ... ELSE text_col END) als TEXT formatieren
        text = re.sub(
            r"\bCURRENT_TIMESTAMP\b",
            "to_char(CURRENT_TIMESTAMP AT TIME ZONE 'UTC', 'YYYY-MM-DD HH24:MI:SS')",
            text,
            flags=re.I,
        )
        text = re.sub(
            r"\bdatetime\s*\(\s*'now'\s*\)",
            "to_char(CURRENT_TIMESTAMP AT TIME ZONE 'UTC', 'YYYY-MM-DD HH24:MI:SS')",
            text,
            flags=re.I,
        )
        # ORDER BY col COLLATE NOCASE -> ORDER BY LOWER(col)
        text = re.sub(r"([A-Za-z0-9_.]+)\s+COLLATE\s+NOCASE\b", r"LOWER(\1)", text, flags=re.I)
        text = re.sub(r"\bCOLLATE\s+NOCASE\b", "", text, flags=re.I)

    # INSERT OR IGNORE INTO -> INSERT INTO ... ON CONFLICT DO NOTHING
    if re.match(r"insert\s+or\s+ignore\s+into\b", text, re.I):
        text = re.sub(r"^insert\s+or\s+ignore\s+into\b", "INSERT INTO", text, count=1, flags=re.I)
        if not re.search(r"\bon\s+conflict\b", text, re.I):
            text = text.rstrip(";") + " ON CONFLICT DO NOTHING"

    return text, None


class _DummyCursor:
    def __init__(self, rows: Optional[List[Dict[str, Any]]] = None, rowcount: int = 0, lastrowid: Any = None):
        self._rows = list(rows or [])
        self._idx = 0
        self.rowcount = rowcount
        self.lastrowid = lastrowid

    def fetchone(self):
        if self._idx >= len(self._rows):
            return None
        row = self._rows[self._idx]
        self._idx += 1
        return row

    def fetchall(self):
        rest = self._rows[self._idx:]
        self._idx = len(self._rows)
        return rest

    def __iter__(self):
        return iter(self.fetchall())


class PgCursorWrapper:
    def __init__(self, raw_cursor, lastrowid: Any = None):
        self._cur = raw_cursor
        self.lastrowid = lastrowid
        self.rowcount = raw_cursor.rowcount

    def fetchone(self):
        return self._cur.fetchone()

    def fetchall(self):
        return self._cur.fetchall()

    def __iter__(self):
        return iter(self._cur)


class PgConnectionWrapper:
    """Wrapper um eine psycopg2-Verbindung mit identischer API zu sqlite3.Connection."""

    def __init__(self, pool, raw_conn):
        self._pool = pool
        self._conn = raw_conn
        self._closed = False

    def _get_serial_id_tables(self) -> Set[str]:
        global _serial_id_tables
        with _serial_id_tables_lock:
            if _serial_id_tables is not None:
                return _serial_id_tables
        with self._conn.cursor() as cur:
            cur.execute(
                """
                SELECT table_name
                FROM information_schema.columns
                WHERE table_schema = 'public'
                  AND column_name = 'id'
                  AND data_type IN ('integer', 'bigint', 'smallint')
                """
            )
            found = {str(r[0]).lower() for r in cur.fetchall()}
        with _serial_id_tables_lock:
            _serial_id_tables = found
            return found

    def _invalidate_schema_cache(self) -> None:
        global _serial_id_tables
        with _serial_id_tables_lock:
            _serial_id_tables = None

    def execute(self, sql: str, params: Any = None):
        has_params = params is not None and (not isinstance(params, (list, tuple)) or len(params) > 0)
        pg_sql, special = translate_sqlite_to_pg(sql, has_params=has_params)
        if special == "noop" or special == "begin":
            return _DummyCursor()
        if special == "empty":
            return _DummyCursor([])
        if special == "table_info":
            with self._conn.cursor(cursor_factory=psycopg2.extras.DictCursor) as cur:
                cur.execute(
                    """
                    SELECT column_name AS name, data_type AS type
                    FROM information_schema.columns
                    WHERE table_schema = 'public' AND table_name = %s
                    ORDER BY ordinal_position
                    """,
                    (pg_sql,),
                )
                return _DummyCursor(cur.fetchall())

        if re.match(r"(?:create|alter|drop)\s+table\b", pg_sql, re.I):
            self._invalidate_schema_cache()

        # Automatisch RETURNING id anhängen für INSERT in Tabellen mit integer id (für .lastrowid)
        auto_returning = False
        m_ins = re.match(r"insert\s+into\s+([A-Za-z0-9_]+)\b", pg_sql, re.I)
        if m_ins and not re.search(r"\breturning\b", pg_sql, re.I):
            tbl = m_ins.group(1).lower()
            if tbl in self._get_serial_id_tables():
                pg_sql = pg_sql.rstrip(";") + " RETURNING id"
                auto_returning = True

        cur = self._conn.cursor(cursor_factory=psycopg2.extras.DictCursor)
        try:
            if has_params:
                cur.execute(pg_sql, tuple(params) if not isinstance(params, dict) else params)
            else:
                cur.execute(pg_sql)
            lastrowid = None
            if auto_returning:
                row = cur.fetchone()
                if row is not None:
                    lastrowid = row[0]
            return PgCursorWrapper(cur, lastrowid=lastrowid)
        except psycopg2.IntegrityError as exc:
            raise CompatIntegrityError(str(exc)) from exc
        except psycopg2.Error as exc:
            raise CompatDatabaseError(str(exc)) from exc

    def executemany(self, sql: str, seq_of_params: Iterable[Sequence[Any]]):
        pg_sql, special = translate_sqlite_to_pg(sql, has_params=True)
        if special:
            return _DummyCursor()
        cur = self._conn.cursor(cursor_factory=psycopg2.extras.DictCursor)
        try:
            cur.executemany(pg_sql, [tuple(p) for p in seq_of_params])
            return PgCursorWrapper(cur)
        except psycopg2.IntegrityError as exc:
            raise CompatIntegrityError(str(exc)) from exc
        except psycopg2.Error as exc:
            raise CompatDatabaseError(str(exc)) from exc

    def commit(self) -> None:
        if not self._closed:
            self._conn.commit()

    def rollback(self) -> None:
        if not self._closed:
            self._conn.rollback()

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        broken = False
        try:
            if not self._conn.closed:
                if getattr(self._conn, "status", 0) == getattr(psycopg2, "STATUS_IN_TRANSACTION", 2):
                    self._conn.commit()
            else:
                broken = True
        except Exception:
            broken = True
            try:
                if not self._conn.closed:
                    self._conn.rollback()
            except Exception:
                pass
        try:
            self._pool.putconn(self._conn, close=broken)
        except Exception:
            pass

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        if exc_type is None:
            self.commit()
        else:
            self.rollback()
        self.close()
        return False


def open_postgres_connection(database_url: str) -> PgConnectionWrapper:
    if psycopg2 is None:
        raise RuntimeError("psycopg2-binary fehlt.")
    dsn = normalize_postgres_dsn(database_url)
    with _pool_lock:
        pool = _pg_pools.get(dsn)
        if pool is None:
            ensure_pg_database(dsn)
            pool = psycopg2.pool.ThreadedConnectionPool(
                minconn=4,
                maxconn=40,
                dsn=dsn,
                connect_timeout=5,
                options="-c lock_timeout=5000 -c statement_timeout=15000",
            )
            _pg_pools[dsn] = pool
    import time as _t
    raw_conn = None
    deadline = _t.monotonic() + 3.0
    while True:
        try:
            raw_conn = pool.getconn()
            break
        except psycopg2.pool.PoolError:
            if _t.monotonic() >= deadline:
                raise
            _t.sleep(0.05)
    if raw_conn.closed:
        pool.putconn(raw_conn, close=True)
        raw_conn = pool.getconn()
    return PgConnectionWrapper(pool, raw_conn)


def migrate_sqlite_to_postgres(
    database_fn,
    sqlite_path: Path,
    marker_path: Path,
) -> Dict[str, Any]:
    """
    Überträgt einmalig alle vorhandenen Tabellen & Daten aus videos.sqlite3 verlustfrei nach PostgreSQL,
    falls PostgreSQL noch leer ist und die Migration noch nicht gelaufen ist.
    """
    if not sqlite_path.is_file():
        return {"migrated": False, "reason": "no_sqlite_file"}
    if marker_path.is_file():
        return {"migrated": False, "reason": "already_migrated"}

    with database_fn() as pg_db:
        try:
            existing_users = int(pg_db.execute("SELECT COUNT(*) FROM users").fetchone()[0])
        except Exception:
            existing_users = 0
        if existing_users > 0:
            marker_path.write_text("skipped: postgres already populated\n", encoding="utf-8")
            return {"migrated": False, "reason": "postgres_not_empty"}

    src = sqlite3.connect(sqlite_path)
    src.row_factory = sqlite3.Row
    migrated_tables: Dict[str, int] = {}
    try:
        sqlite_tables = [
            r[0]
            for r in src.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
            ).fetchall()
        ]
        # Sichere Reihenfolge für Foreign Keys (Eltern-Tabellen zuerst)
        priority_order = [
            "users",
            "channels",
            "video_settings",
            "videos",
            "playlists",
            "podcasts",
            "agency_accounts",
            "agency_artist_channels",
            "music_artist_channels",
            "channel_members",
            "channel_links",
            "channel_live_settings",
            "membership_plans",
            "creator_addon_plans",
            "channel_membership_tiers",
            "ad_campaigns",
        ]
        ordered = [t for t in priority_order if t in sqlite_tables] + [
            t for t in sqlite_tables if t not in priority_order
        ]

        with database_fn() as pg_db:
            for tbl in ordered:
                if not re.fullmatch(r"[A-Za-z0-9_]+", tbl):
                    continue
                pg_cols = [r["name"] for r in pg_db.execute(f"PRAGMA table_info({tbl})").fetchall()]
                if not pg_cols:
                    continue
                sq_cols = [r["name"] for r in src.execute(f"PRAGMA table_info({tbl})").fetchall()]
                common = [c for c in sq_cols if c in pg_cols]
                if not common:
                    continue
                rows = src.execute(f"SELECT {','.join(common)} FROM {tbl}").fetchall()
                if not rows:
                    continue
                marks = ",".join("?" for _ in common)
                ins_sql = f"INSERT OR IGNORE INTO {tbl} ({','.join(common)}) VALUES ({marks})"
                copied = 0
                raw_conn = getattr(pg_db, "_conn", None)
                for row in rows:
                    try:
                        if raw_conn is not None:
                            with raw_conn.cursor() as sp_cur:
                                sp_cur.execute("SAVEPOINT mig_row")
                        pg_db.execute(ins_sql, tuple(row[c] for c in common))
                        if raw_conn is not None:
                            with raw_conn.cursor() as sp_cur:
                                sp_cur.execute("RELEASE SAVEPOINT mig_row")
                        copied += 1
                    except Exception as exc:
                        if raw_conn is not None:
                            with raw_conn.cursor() as sp_cur:
                                sp_cur.execute("ROLLBACK TO SAVEPOINT mig_row")
                        logger.warning("Migration Zeile in %s übersprungen: %s", tbl, exc)
                migrated_tables[tbl] = copied

            # Alle PostgreSQL SERIAL-Sequenzen auf MAX(id) synchronisieren
            raw_conn = getattr(pg_db, "_conn", None)
            if raw_conn is not None:
                with raw_conn.cursor() as cur:
                    cur.execute(
                        """
                        SELECT table_name, column_name
                        FROM information_schema.columns
                        WHERE table_schema = 'public'
                          AND column_default LIKE 'nextval(%'
                        """
                    )
                    for tbl_name, col_name in cur.fetchall():
                        cur.execute(
                            f"SELECT setval(pg_get_serial_sequence(%s, %s), "
                            f"COALESCE((SELECT MAX({col_name}) FROM {tbl_name}), 1), "
                            f"(SELECT COUNT(*) > 0 FROM {tbl_name}))",
                            (tbl_name, col_name),
                        )

        marker_lines = [f"{k}={v}" for k, v in migrated_tables.items()]
        marker_path.write_text("migrated_ok\n" + "\n".join(marker_lines) + "\n", encoding="utf-8")
        logger.info("SQLite → PostgreSQL Migration abgeschlossen: %s", migrated_tables)
        return {"migrated": True, "tables": migrated_tables}
    finally:
        src.close()


def repair_channels_unique_and_resync(
    database_fn,
    sqlite_path: Path,
    repair_marker_path: Path,
) -> Dict[str, Any]:
    """
    Entfernt das historische UNIQUE-Constraint auf channels.user_id in PostgreSQL
    und überträgt einmalig fehlende Kanäle & abhängige Zeilen sicher aus videos.sqlite3 nach.
    """
    # 1. Altes UNIQUE-Constraint auf channels(user_id) immer sicher entfernen
    with database_fn() as pg_db:
        raw_conn = getattr(pg_db, "_conn", None)
        if raw_conn is not None:
            with raw_conn.cursor() as cur:
                cur.execute("ALTER TABLE channels DROP CONSTRAINT IF EXISTS channels_user_id_key")
                # Auch falls ein anders benannter UNIQUE-Constraint allein auf user_id liegt
                cur.execute(
                    """
                    SELECT conname FROM pg_constraint c
                    JOIN pg_class t ON t.oid = c.conrelid
                    WHERE t.relname = 'channels' AND c.contype = 'u'
                      AND array_length(c.conkey, 1) = 1
                      AND (SELECT a.attname FROM pg_attribute a WHERE a.attrelid = t.oid AND a.attnum = c.conkey[1]) = 'user_id'
                    """
                )
                for (conname,) in cur.fetchall():
                    if re.fullmatch(r"[A-Za-z0-9_]+", conname):
                        cur.execute(f'ALTER TABLE channels DROP CONSTRAINT IF EXISTS "{conname}"')

    if not sqlite_path.is_file():
        return {"repaired": False, "reason": "no_sqlite_file"}
    if repair_marker_path.is_file():
        return {"repaired": False, "reason": "already_repaired"}

    src = sqlite3.connect(sqlite_path)
    src.row_factory = sqlite3.Row
    restored: Dict[str, int] = {}
    try:
        sqlite_tables = [
            r[0]
            for r in src.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
            ).fetchall()
        ]
        # Kanäle zuerst nachziehen, danach alle potenziell kanalbezogenen Tabellen (ON CONFLICT DO NOTHING)
        ordered = [
            t
            for t in (
                "channels",
                "agency_artist_channels",
                "music_artist_channels",
                "channel_members",
                "channel_links",
                "channel_live_settings",
                "channel_restream_targets",
                "channel_home_sections",
                "channel_membership_tiers",
                "channel_memberships",
                "channel_subscriptions",
                "channel_profile_subscriptions",
                "channel_followers",
                "channel_posts",
                "youtube_channel_connections",
                "videos",
                "playlists",
                "playlist_videos",
                "podcasts",
                "podcast_episodes",
                "video_compression_jobs",
            )
            if t in sqlite_tables
        ]
        with database_fn() as pg_db:
            raw_conn = getattr(pg_db, "_conn", None)
            for tbl in ordered:
                pg_cols = [r["name"] for r in pg_db.execute(f"PRAGMA table_info({tbl})").fetchall()]
                if not pg_cols:
                    continue
                sq_cols = [r["name"] for r in src.execute(f"PRAGMA table_info({tbl})").fetchall()]
                common = [c for c in sq_cols if c in pg_cols]
                if not common:
                    continue
                rows = src.execute(f"SELECT {','.join(common)} FROM {tbl}").fetchall()
                if not rows:
                    continue
                marks = ",".join("?" for _ in common)
                ins_sql = f"INSERT OR IGNORE INTO {tbl} ({','.join(common)}) VALUES ({marks})"
                added = 0
                for row in rows:
                    try:
                        if raw_conn is not None:
                            with raw_conn.cursor() as sp_cur:
                                sp_cur.execute("SAVEPOINT rep_row")
                        cur_res = pg_db.execute(ins_sql, tuple(row[c] for c in common))
                        if raw_conn is not None:
                            with raw_conn.cursor() as sp_cur:
                                sp_cur.execute("RELEASE SAVEPOINT rep_row")
                        if getattr(cur_res, "rowcount", 0) and cur_res.rowcount > 0:
                            added += 1
                    except Exception as exc:
                        if raw_conn is not None:
                            with raw_conn.cursor() as sp_cur:
                                sp_cur.execute("ROLLBACK TO SAVEPOINT rep_row")
                        logger.warning("Repair Zeile in %s übersprungen: %s", tbl, exc)
                if added:
                    restored[tbl] = added

            if raw_conn is not None:
                with raw_conn.cursor() as cur:
                    cur.execute(
                        """
                        SELECT table_name, column_name
                        FROM information_schema.columns
                        WHERE table_schema = 'public'
                          AND column_default LIKE 'nextval(%'
                        """
                    )
                    for tbl_name, col_name in cur.fetchall():
                        cur.execute(
                            f"SELECT setval(pg_get_serial_sequence(%s, %s), "
                            f"COALESCE((SELECT MAX({col_name}) FROM {tbl_name}), 1), "
                            f"(SELECT COUNT(*) > 0 FROM {tbl_name}))",
                            (tbl_name, col_name),
                        )

        repair_marker_path.write_text(
            "repaired_ok\n" + "\n".join(f"{k}={v}" for k, v in restored.items()) + "\n",
            encoding="utf-8",
        )
        logger.info("PostgreSQL Kanal-Resync abgeschlossen: %s", restored)
        return {"repaired": True, "restored": restored}
    finally:
        src.close()
