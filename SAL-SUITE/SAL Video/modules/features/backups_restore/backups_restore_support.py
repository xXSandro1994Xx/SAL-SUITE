"""Backup-, Restore- und Server-Sync-Engine für SAL Videos (PostgreSQL via pg_dump ODER psycopg2 + SQLite + /data)."""
import base64
import contextlib
import decimal
import hashlib
import json
import os
import re
import shutil
import sqlite3
import ssl
import subprocess
import tempfile
import threading
import urllib.error
import urllib.request
import zipfile
from datetime import date, datetime, time as dt_time, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Set
from urllib.parse import urlsplit

CHUNK_SIZE = 1024 * 1024
MAX_BACKUP_BYTES = 1024 * 1024 * 1024  # 1 GiB
DIGEST = re.compile(r"^[a-f0-9]{64}$")
IDENTIFIER = re.compile(r"^[A-Za-z0-9_-]{8,64}$")
RECEIVE_PATH = "/internal/sal-video-backups/receive"
ARCHIVE_NAME_RE = re.compile(
    r"^(manual|upload|received|before-restore)-\d{8}T\d{6}\d{6}Z-[a-f0-9]{8}\.(zip|dump|sqlite3|pgjson)$"
)

DATA_DIR = Path(os.environ.get("SAL_VIDEO_DATA_DIR", "/data")).resolve()
BACKUP_DIR = DATA_DIR / "backups"
STATE_FILE = BACKUP_DIR / "state.json"

EXCLUDED_TOP_DIRS = {"backups", "tmp", "cache", "__pycache__"}


class BackupError(Exception):
    """Fachlicher Fehler bei Sicherung, Wiederherstellung oder Transfer."""


def _is_postgres_url(raw_url: str) -> bool:
    u = (raw_url or "").strip().lower()
    return u.startswith(("postgresql://", "postgres://", "postgresql+psycopg2://"))


def _normalize_pg_dsn(raw_url: str) -> str:
    u = (raw_url or "").strip()
    if u.startswith("postgresql+psycopg2://"):
        return "postgresql://" + u[len("postgresql+psycopg2://"):]
    if u.startswith("postgres://"):
        return "postgresql://" + u[len("postgres://"):]
    return u


def _encode_cell(val: Any) -> Any:
    if val is None or isinstance(val, (bool, int, float, str)):
        return val
    if isinstance(val, (bytes, bytearray, memoryview)):
        return {"__b64__": base64.b64encode(bytes(val)).decode("ascii")}
    if isinstance(val, datetime):
        return {"__dt__": val.isoformat()}
    if isinstance(val, date):
        return {"__date__": val.isoformat()}
    if isinstance(val, dt_time):
        return {"__time__": val.isoformat()}
    if isinstance(val, decimal.Decimal):
        return {"__dec__": str(val)}
    return str(val)


def _decode_cell(val: Any) -> Any:
    if isinstance(val, dict) and len(val) == 1:
        if "__b64__" in val:
            return base64.b64decode(val["__b64__"])
        if "__dt__" in val:
            return datetime.fromisoformat(val["__dt__"])
        if "__date__" in val:
            return date.fromisoformat(val["__date__"])
        if "__time__" in val:
            return dt_time.fromisoformat(val["__time__"])
        if "__dec__" in val:
            return decimal.Decimal(val["__dec__"])
    return val


def backup_endpoint(raw_url: str) -> str:
    url = (raw_url or "").strip().rstrip("/")
    if not url:
        raise BackupError("Bitte eine gültige Zieladresse (https://…) eintragen.")
    parsed = urlsplit(url)
    if parsed.scheme != "https" or not parsed.netloc:
        raise BackupError("Die Zieladresse muss mit https:// beginnen.")
    if not parsed.path or parsed.path == "/":
        return url + RECEIVE_PATH
    return url


def tls_context(pem_text: str = "") -> ssl.SSLContext:
    pem = (pem_text or "").strip()
    ctx = ssl.create_default_context()
    if pem:
        try:
            ctx.load_verify_locations(cadata=pem)
        except ssl.SSLError as exc:
            raise BackupError(f"Ungültiges Zielzertifikat (PEM): {exc}") from None
    return ctx


class BackupManager:
    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._op_lock = threading.Lock()

    def _ensure_dir(self) -> None:
        BACKUP_DIR.mkdir(parents=True, exist_ok=True)

    @contextlib.contextmanager
    def operation(self):
        if not self._op_lock.acquire(blocking=False):
            raise BackupError("Es läuft bereits ein Backup- oder Restore-Vorgang. Bitte kurz warten.")
        try:
            self._ensure_dir()
            yield
        finally:
            self._op_lock.release()

    @contextlib.contextmanager
    def staging_file(self, suffix: str = ".zip"):
        self._ensure_dir()
        fd, raw_path = tempfile.mkstemp(prefix=".staging-", suffix=suffix, dir=str(BACKUP_DIR))
        os.close(fd)
        path = Path(raw_path)
        try:
            yield path
        finally:
            with contextlib.suppress(OSError):
                path.unlink(missing_ok=True)

    def state(self, **updates: Any) -> Dict[str, Any]:
        with self._lock:
            self._ensure_dir()
            data: Dict[str, Any] = {}
            if STATE_FILE.is_file():
                try:
                    data = json.loads(STATE_FILE.read_text(encoding="utf-8"))
                except Exception:
                    data = {}
            changed = False
            defaults = {
                "instance": hashlib.sha256(os.urandom(32)).hexdigest()[:24],
                "mode": "local",
                "target": "",
                "send_token": "",
                "receive_token": hashlib.sha256(os.urandom(32)).hexdigest()[:43],
                "target_ca": "",
                "interval": 60,
                "next_run": 0.0,
                "last_run": "Noch kein Lauf",
                "status": "Bereit",
                "source": "",
                "last_digest": "",
            }
            for k, v in defaults.items():
                if k not in data:
                    data[k] = v
                    changed = True
            if updates:
                data.update(updates)
                changed = True
            if changed:
                tmp = STATE_FILE.with_suffix(".tmp")
                tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
                os.replace(tmp, STATE_FILE)
            return dict(data)

    def ensure_space(self, needed_bytes: int = 0) -> None:
        self._ensure_dir()
        usage = shutil.disk_usage(BACKUP_DIR)
        required = max(needed_bytes, 16 * 1024 * 1024) + 64 * 1024 * 1024
        if usage.free < required:
            raise BackupError("Nicht genügend freier Speicherplatz für das Backup-Archiv.")

    def archives(self) -> List[Path]:
        self._ensure_dir()
        found = [
            p for p in BACKUP_DIR.iterdir()
            if p.is_file() and ARCHIVE_NAME_RE.fullmatch(p.name)
        ]
        found.sort(key=lambda p: p.stat().st_mtime, reverse=True)
        return found

    def archive(self, name: str) -> Optional[Path]:
        if not name or not ARCHIVE_NAME_RE.fullmatch(name):
            return None
        candidate = (BACKUP_DIR / name).resolve()
        if BACKUP_DIR.resolve() not in candidate.parents or not candidate.is_file():
            return None
        return candidate

    def publish(self, staged_path: Path, category: str, suffix: Optional[str] = None) -> Path:
        if category not in ("manual", "upload", "received", "before-restore"):
            category = "manual"
        ext = suffix or staged_path.suffix or ".zip"
        if ext not in (".zip", ".dump", ".sqlite3", ".pgjson"):
            ext = ".zip"
        ts = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
        rand = hashlib.sha256(os.urandom(16)).hexdigest()[:8]
        dest = BACKUP_DIR / f"{category}-{ts}-{rand}{ext}"
        shutil.copy2(staged_path, dest)
        for old in self.archives()[25:]:
            with contextlib.suppress(OSError):
                old.unlink(missing_ok=True)
        return dest

    def inspect(self, path: Path) -> str:
        if not path.is_file() or path.stat().st_size == 0:
            raise BackupError("Backup-Datei ist leer.")
        if path.stat().st_size > MAX_BACKUP_BYTES:
            raise BackupError("Die Backup-Datei darf höchstens 1 GiB groß sein.")
        head = path.read_bytes()[:32]
        if head.startswith(b"PK\x03\x04"):
            try:
                with zipfile.ZipFile(path, "r") as zf:
                    names = zf.namelist()
                    if not names:
                        raise BackupError("Backup-ZIP ist leer.")
                    for zi in zf.infolist():
                        fn = zi.filename.replace("\\", "/")
                        if fn.startswith("/") or ".." in fn.split("/"):
                            raise BackupError("Unsicherer Pfad im Backup-ZIP erkannt.")
                        if ((zi.external_attr >> 16) & 0o170000) == 0o120000:
                            raise BackupError("Symlinks im Backup-ZIP sind nicht erlaubt.")
            except zipfile.BadZipFile:
                raise BackupError("Ungültiges ZIP-Archiv.") from None
            return ".zip"
        if head.startswith(b"PGDMP"):
            return ".dump"
        if head.startswith(b"SQLite format 3\x00"):
            return ".sqlite3"
        if head.lstrip().startswith(b"{"):
            return ".pgjson"
        raise BackupError("Unbekanntes Backup-Format (erwartet .zip, .dump, .pgjson oder .sqlite3).")

    def _dump_postgres_python(self, dsn: str, out: Path) -> Path:
        try:
            import psycopg2
        except ImportError:
            raise BackupError("Weder pg_dump noch psycopg2 sind im Container verfügbar.") from None
        conn = psycopg2.connect(dsn, connect_timeout=15)
        try:
            tables_data: Dict[str, Any] = {}
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT tablename FROM pg_tables WHERE schemaname = 'public' ORDER BY tablename"
                )
                tables = [r[0] for r in cur.fetchall()]
                for tbl in tables:
                    quoted = '"' + tbl.replace('"', '""') + '"'
                    cur.execute(f"SELECT * FROM public.{quoted}")
                    cols = [desc[0] for desc in cur.description] if cur.description else []
                    rows = [[_encode_cell(v) for v in row] for row in cur.fetchall()]
                    tables_data[tbl] = {"columns": cols, "rows": rows}
            payload = {
                "format": "sal_pgjson_v1",
                "created_at": datetime.now(timezone.utc).isoformat(),
                "tables": tables_data,
            }
            out.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
            return out
        finally:
            conn.close()

    def _restore_postgres_python(self, dsn: str, json_file: Path) -> None:
        try:
            import psycopg2
            from psycopg2.extras import execute_values
        except ImportError:
            raise BackupError("psycopg2 ist im Container nicht installiert.") from None
        payload = json.loads(json_file.read_text(encoding="utf-8"))
        tables_data = payload.get("tables") or {}
        conn = psycopg2.connect(dsn, connect_timeout=15)
        try:
            with conn:
                with conn.cursor() as cur:
                    # Bestehende Tabellen in public ermitteln
                    cur.execute("SELECT tablename FROM pg_tables WHERE schemaname = 'public'")
                    existing_tables = {r[0] for r in cur.fetchall()}
                    target_tables = [t for t in tables_data.keys() if t in existing_tables]
                    if target_tables:
                        quoted_list = ", ".join('public."' + t.replace('"', '""') + '"' for t in target_tables)
                        cur.execute(f"TRUNCATE TABLE {quoted_list} RESTART IDENTITY CASCADE")
                    for tbl in target_tables:
                        info = tables_data[tbl]
                        cols = info.get("columns") or []
                        rows = info.get("rows") or []
                        if not cols or not rows:
                            continue
                        q_tbl = 'public."' + tbl.replace('"', '""') + '"'
                        q_cols = ", ".join('"' + c.replace('"', '""') + '"' for c in cols)
                        decoded_rows = [tuple(_decode_cell(v) for v in r) for r in rows]
                        execute_values(cur, f"INSERT INTO {q_tbl} ({q_cols}) VALUES %s", decoded_rows, page_size=500)
                    # Sequenzen nach Restore synchronisieren
                    cur.execute(
                        """SELECT table_name, column_name, pg_get_serial_sequence(format('public.%I', table_name), column_name) AS seq
                           FROM information_schema.columns
                           WHERE table_schema = 'public'"""
                    )
                    for tbl, col, seq in cur.fetchall():
                        if seq and tbl in existing_tables:
                            q_tbl = 'public."' + tbl.replace('"', '""') + '"'
                            q_col = '"' + col.replace('"', '""') + '"'
                            cur.execute(f"SELECT setval(%s, COALESCE((SELECT MAX({q_col}) FROM {q_tbl}), 1), true)", (seq,))
        finally:
            conn.close()

    def _dump_database(self, db_url: str, target_dir: Path) -> Path:
        if _is_postgres_url(db_url):
            dsn = _normalize_pg_dsn(db_url)
            pg_dump = shutil.which("pg_dump")
            if pg_dump:
                out = target_dir / "database.dump"
                res = subprocess.run(
                    [pg_dump, "--format=custom", "--no-owner", "--no-privileges", "-f", str(out), dsn],
                    capture_output=True,
                    text=True,
                    timeout=600,
                )
                if res.returncode == 0:
                    return out
            # Automatischer Python/psycopg2-Fallback (kein pg_dump nötig!)
            return self._dump_postgres_python(dsn, target_dir / "database.pgjson")
        sqlite_path = DATA_DIR / "videos.sqlite3"
        if not sqlite_path.is_file():
            raise BackupError("SQLite-Datenbank /data/videos.sqlite3 nicht gefunden.")
        out = target_dir / "videos.sqlite3"
        src = sqlite3.connect(str(sqlite_path), timeout=20)
        dst = sqlite3.connect(str(out))
        try:
            src.backup(dst)
        finally:
            dst.close()
            src.close()
        return out

    def create(
        self,
        db_url: str,
        dest_zip: Path,
        video_mode: str = "all",
        allowed_video_files: Optional[Set[str]] = None,
    ) -> None:
        self.ensure_space()
        if video_mode not in ("none", "all", "channels"):
            video_mode = "all"
        allowed_set = set(allowed_video_files or set())

        with tempfile.TemporaryDirectory(prefix="sal-vid-bkp-") as tmp_str:
            tmp_dir = Path(tmp_str)
            db_file = self._dump_database(db_url, tmp_dir)
            meta = {
                "product": "SAL Videos",
                "created_at": datetime.now(timezone.utc).isoformat(),
                "db_kind": "postgres" if _is_postgres_url(db_url) else "sqlite",
                "db_file": db_file.name,
                "video_mode": video_mode,
            }
            total_written = 0
            with zipfile.ZipFile(dest_zip, "w", compression=zipfile.ZIP_DEFLATED, allowZip64=True) as zf:
                zf.writestr("manifest.json", json.dumps(meta, ensure_ascii=False, indent=2))
                zf.write(db_file, arcname=f"db/{db_file.name}")
                total_written += db_file.stat().st_size

                if DATA_DIR.is_dir():
                    for entry in sorted(DATA_DIR.iterdir()):
                        if entry.name in EXCLUDED_TOP_DIRS:
                            continue
                        if entry.name.startswith("videos.sqlite3"):
                            continue
                        if entry.is_dir() and entry.name == "videos" and video_mode == "none":
                            continue
                        if entry.is_file():
                            if total_written + entry.stat().st_size > MAX_BACKUP_BYTES:
                                raise BackupError("Backup überschreitet das Limit von 1 GiB.")
                            zf.write(entry, arcname=f"data/{entry.name}")
                            total_written += entry.stat().st_size
                        elif entry.is_dir():
                            is_videos_dir = entry.name == "videos"
                            for fp in sorted(entry.rglob("*")):
                                if not fp.is_file() or fp.is_symlink():
                                    continue
                                if is_videos_dir and video_mode == "channels" and fp.name not in allowed_set:
                                    continue
                                rel = fp.relative_to(DATA_DIR).as_posix()
                                fsize = fp.stat().st_size
                                if total_written + fsize > MAX_BACKUP_BYTES:
                                    raise BackupError("Backup überschreitet das Limit von 1 GiB.")
                                zf.write(fp, arcname=f"data/{rel}")
                                total_written += fsize

    def _restore_database(self, db_url: str, db_file: Path) -> None:
        if _is_postgres_url(db_url):
            dsn = _normalize_pg_dsn(db_url)
            if db_file.suffix == ".pgjson":
                self._restore_postgres_python(dsn, db_file)
                return
            if db_file.suffix != ".dump":
                raise BackupError("PostgreSQL-Instanz benötigt eine .pgjson- oder .dump-Datenbanksicherung.")
            pg_restore = shutil.which("pg_restore")
            if not pg_restore:
                raise BackupError("pg_restore ist im Container nicht installiert (für .dump-Dateien erforderlich).")
            res = subprocess.run(
                [pg_restore, "--clean", "--if-exists", "--no-owner", "--no-privileges", "-d", dsn, str(db_file)],
                capture_output=True,
                text=True,
                timeout=900,
            )
            if res.returncode != 0:
                raise BackupError(f"pg_restore fehlgeschlagen: {(res.stderr or '').strip()[:240]}")
        else:
            if db_file.suffix != ".sqlite3":
                raise BackupError("SQLite-Instanz benötigt eine .sqlite3-Datenbanksicherung.")
            target = DATA_DIR / "videos.sqlite3"
            tmp_target = DATA_DIR / "videos.sqlite3.restore"
            shutil.copy2(db_file, tmp_target)
            os.replace(tmp_target, target)

    def restore(self, db_url: str, archive_path: Path, preserve_network: bool = False) -> None:
        ext = self.inspect(archive_path)
        try:
            with self.staging_file(".zip") as pre_path:
                self.create(db_url, pre_path)
                self.publish(pre_path, "before-restore", suffix=".zip")
        except Exception:
            pass

        if ext in (".dump", ".sqlite3", ".pgjson"):
            self._restore_database(db_url, archive_path)
            return

        with tempfile.TemporaryDirectory(prefix="sal-vid-rst-") as tmp_str:
            tmp_dir = Path(tmp_str)
            with zipfile.ZipFile(archive_path, "r") as zf:
                zf.extractall(tmp_dir)
            db_dir = tmp_dir / "db"
            db_candidates = (
                list(db_dir.glob("*.pgjson")) + list(db_dir.glob("*.dump")) + list(db_dir.glob("*.sqlite3"))
                if db_dir.is_dir() else []
            )
            if db_candidates:
                self._restore_database(db_url, db_candidates[0])
            extracted_data = tmp_dir / "data"
            if extracted_data.is_dir():
                for fp in extracted_data.rglob("*"):
                    if not fp.is_file() or fp.is_symlink():
                        continue
                    rel = fp.relative_to(extracted_data)
                    if rel.parts and rel.parts[0] in EXCLUDED_TOP_DIRS:
                        continue
                    dest = (DATA_DIR / rel).resolve()
                    if DATA_DIR not in dest.parents:
                        continue
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(fp, dest)

    def send(self, db_url: str, state: Dict[str, Any]) -> None:
        target = backup_endpoint(state.get("target", ""))
        token = (state.get("send_token") or "").strip()
        if not token:
            raise BackupError("Kein Empfangsschlüssel für das Ziel konfiguriert.")
        ctx = tls_context(state.get("target_ca", ""))
        with self.staging_file(".zip") as path:
            self.create(db_url, path)
            raw = path.read_bytes()
            digest = hashlib.sha256(raw).hexdigest()
            req = urllib.request.Request(
                target,
                data=raw,
                method="POST",
                headers={
                    "Authorization": "Bearer " + token,
                    "Content-Type": "application/octet-stream",
                    "Content-Length": str(len(raw)),
                    "X-SAL-Backup-Source": state["instance"],
                    "X-SAL-Backup-SHA256": digest,
                },
            )
            try:
                with urllib.request.urlopen(req, context=ctx, timeout=180) as resp:
                    if resp.status >= 300:
                        raise BackupError(f"Zielserver meldete HTTP {resp.status}.")
            except urllib.error.HTTPError as exc:
                detail = exc.read().decode("utf-8", errors="ignore")[:200]
                raise BackupError(f"Zielserver lehnte Backup ab (HTTP {exc.code}): {detail}") from None
            except Exception as exc:
                raise BackupError(f"Übertragung fehlgeschlagen: {exc}") from None


backups = BackupManager()
