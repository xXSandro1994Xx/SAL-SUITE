import hashlib
import json
import os
import re
import secrets
import shutil
import ssl
import stat
import subprocess
import zipfile
from contextlib import ExitStack, contextmanager
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Lock
from urllib.parse import urlsplit, urlunsplit

import httpx

BACKUP_ROOT = Path(os.getenv("SAL_BACKUP_DIR", "/app/backups"))
RECEIVE_PATH = "/api/backups/v1/receive"
MAX_BACKUP_BYTES = 1024 ** 3
CHUNK_SIZE = 1024 ** 2
ARCHIVE_NAME = re.compile(r"(?:manual|upload|received|before-restore)-\d{8}T\d{12}Z-[0-9a-f]{8}\.(?:dump|zip)")
DATA_FOLDERS = ("uploads", "chat_media", "cloud_files", "camera_recordings")
DATABASE_MEMBER = "database.dump"
IDENTIFIER = re.compile(r"[0-9a-f]{32}")
DIGEST = re.compile(r"[0-9a-f]{64}")
REQUIRED_TABLES = ("users", "settings", "invoice_builds", "return_logs")
RESET_DATABASE = """
SET LOCAL lock_timeout = '10s';
DO $restore$
DECLARE item record;
BEGIN
    FOR item IN SELECT nspname FROM pg_catalog.pg_namespace
        WHERE nspname NOT IN ('pg_catalog', 'information_schema') AND pg_catalog.left(nspname, 3) <> 'pg_'
    LOOP
        EXECUTE pg_catalog.format('DROP SCHEMA IF EXISTS %I CASCADE', item.nspname);
    END LOOP;
    PERFORM pg_catalog.lo_unlink(oid) FROM pg_catalog.pg_largeobject_metadata;
END
$restore$;
"""
PRESERVE_NETWORK = """
CREATE TEMP TABLE sal_restore_network ON COMMIT DROP AS
SELECT key, value FROM public.settings WHERE key IN ('netbios_name', 'server_ip');
"""
RESTORE_NETWORK = """
INSERT INTO public.settings (key, value)
SELECT key, value FROM pg_temp.sal_restore_network
ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value;
"""
CHECK_RESTORED_DATABASE = """
DO $check$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM public.users WHERE role IN ('admin', 'developer')) THEN
        RAISE EXCEPTION 'SAL archive contains no administrator';
    END IF;
END
$check$;
"""


class BackupError(Exception):
    pass


def backup_endpoint(address):
    try:
        url = urlsplit(address.strip())
        if (url.scheme != "https" or not url.hostname or url.username is not None
                or url.password is not None or url.query or url.fragment
                or any(character.isspace() for character in address.strip())):
            raise ValueError
        _ = url.port
    except ValueError:
        raise BackupError("Bitte eine HTTPS-Zieladresse ohne Zugangsdaten oder URL-Parameter eingeben.") from None
    path = url.path.rstrip("/")
    if not path:
        path = RECEIVE_PATH
    return urlunsplit((url.scheme, url.netloc, path, "", ""))


def tls_context(pem):
    context = ssl.create_default_context()
    if pem:
        try:
            context.load_verify_locations(cadata=pem)
        except (ValueError, ssl.SSLError):
            raise BackupError("Das Zielzertifikat muss als gültiges PEM-Zertifikat vorliegen.") from None
    return context


def file_digest(path):
    with path.open("rb") as file:
        return hashlib.file_digest(file, "sha256").hexdigest()


def file_chunks(path):
    with path.open("rb") as file:
        while chunk := file.read(CHUNK_SIZE):
            yield chunk


def raise_walk_error(error):
    raise error


class BackupStore:
    def __init__(self, root=BACKUP_ROOT, data_root=Path("/app")):
        self.root = root
        self.data_root = data_root
        self.operation_lock = Lock()
        self.state_lock = Lock()

    def directory(self):
        self.root.mkdir(mode=0o700, parents=True, exist_ok=True)
        return self.root

    @contextmanager
    def operation(self):
        if not self.operation_lock.acquire(blocking=False):
            raise BackupError("Ein Backup oder eine Wiederherstellung läuft bereits.")
        try:
            yield
        finally:
            self.operation_lock.release()

    @contextmanager
    def staging_file(self):
        path = self.directory() / f".work-{secrets.token_hex(12)}"
        path.touch(mode=0o600, exist_ok=False)
        try:
            yield path
        finally:
            path.unlink(missing_ok=True)

    def state(self, **updates):
        with self.state_lock:
            path = self.directory() / "instance.json"
            if path.exists():
                state = json.loads(path.read_text(encoding="utf-8"))
            else:
                state = {
                    "instance": secrets.token_hex(16), "receive_token": secrets.token_urlsafe(32),
                    "mode": "local", "interval": 60, "next_run": 0,
                }
                updates = state | updates
            if updates:
                state.update(updates)
                with self.staging_file() as staged:
                    staged.write_text(json.dumps(state, ensure_ascii=False), encoding="utf-8")
                    staged.replace(path)
            return state

    def publish(self, staged, category):
        timestamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
        extension = ".zip" if zipfile.is_zipfile(staged) else ".dump"
        destination = self.directory() / f"{category}-{timestamp}-{secrets.token_hex(4)}{extension}"
        staged.replace(destination)
        return destination

    def archives(self):
        return sorted(
            (path for path in self.directory().iterdir() if ARCHIVE_NAME.fullmatch(path.name) and path.is_file() and not path.is_symlink()),
            key=lambda path: path.name.rsplit("-", 2)[-2],
            reverse=True,
        )

    def archive(self, name):
        if ARCHIVE_NAME.fullmatch(name):
            path = self.directory() / name
            if path.is_file() and not path.is_symlink():
                return path
        return None

    def ensure_space(self, extra=0):
        if shutil.disk_usage(self.directory()).free < 256 * 1024 ** 2 + extra:
            raise BackupError("Auf dem Backup-Datenträger ist zu wenig freier Speicher.")

    def run(self, command, db_url=None):
        env = os.environ.copy()
        if db_url is not None:
            if db_url.get_backend_name() != "postgresql":
                raise BackupError("Das Backup-Plugin benötigt PostgreSQL.")
            env.update({
                "PGHOST": db_url.host or "localhost", "PGPORT": str(db_url.port or 5432),
                "PGDATABASE": db_url.database or "", "PGUSER": db_url.username or "",
                "PGPASSWORD": db_url.password or "", "PGCONNECT_TIMEOUT": "10", "PGCLIENTENCODING": "UTF8",
            })
        try:
            return subprocess.run(command, env=env, check=True, capture_output=True, timeout=1800).stdout
        except FileNotFoundError:
            raise BackupError("PostgreSQL-Backup-Werkzeuge fehlen. Bitte den App-Container neu bauen.") from None
        except subprocess.TimeoutExpired:
            raise BackupError(f"{command[0]} hat die maximale Laufzeit überschritten.") from None
        except subprocess.CalledProcessError:
            raise BackupError(f"{command[0]} konnte den Vorgang nicht abschließen.") from None

    def dump(self, db_url, destination):
        self.ensure_space()
        self.run(["pg_dump", "--no-password", "--format=custom", "--file", str(destination)], db_url)

    def create(self, db_url, destination):
        with self.staging_file() as database:
            self.dump(db_url, database)
            with zipfile.ZipFile(destination, "w", compression=zipfile.ZIP_STORED) as archive:
                archive.write(database, DATABASE_MEMBER)
                for folder in DATA_FOLDERS:
                    root = self.data_root / folder
                    if root.is_symlink() or not root.is_dir():
                        raise BackupError(f"Datenordner fehlt oder ist ungültig: {folder}")
                    for directory, subdirs, files in os.walk(root, onerror=raise_walk_error):
                        directory = Path(directory)
                        relative = directory.relative_to(self.data_root).as_posix()
                        archive.write(directory, relative + "/")
                        for name in subdirs + files:
                            source = directory / name
                            mode = source.lstat().st_mode
                            if not (stat.S_ISDIR(mode) or stat.S_ISREG(mode)):
                                raise BackupError(f"Dateityp im Datenordner wird nicht unterstützt: {relative}/{name}")
                            if stat.S_ISREG(mode):
                                archive.write(source, f"{relative}/{name}")

    @contextmanager
    def unpack(self, archive, *, stage_files=False):
        with archive.open("rb") as file:
            if file.read(5) == b"PGDMP":
                yield archive, {}
                return
        try:
            with zipfile.ZipFile(archive) as package, self.staging_file() as database, ExitStack() as cleanup:
                members = {}
                for member in package.infolist():
                    name = member.filename.rstrip("/")
                    parts = name.split("/")
                    kind = stat.S_IFMT(member.external_attr >> 16)
                    if (member.orig_filename != member.filename or name in members
                            or any(part in ("", ".", "..") or "\\" in part or ":" in part for part in parts)
                            or member.filename != name + ("/" if member.is_dir() else "")
                            or (name != DATABASE_MEMBER and parts[0] not in DATA_FOLDERS)
                            or kind not in (0, stat.S_IFDIR if member.is_dir() else stat.S_IFREG)):
                        raise BackupError("Ungültiger Eintrag im SAL-Backup.")
                    members[name] = member
                if (DATABASE_MEMBER not in members or members[DATABASE_MEMBER].is_dir()
                        or any(folder not in members or not members[folder].is_dir() for folder in DATA_FOLDERS)):
                    raise BackupError("Das SAL-Backup enthält nicht alle erforderlichen Datenordner und die Datenbank.")
                for name in members:
                    parent, separator, _ = name.rpartition("/")
                    if separator and (parent not in members or not members[parent].is_dir()):
                        raise BackupError("Ungültige Ordnerstruktur im SAL-Backup.")

                self.ensure_space(members[DATABASE_MEMBER].file_size)
                with package.open(members[DATABASE_MEMBER]) as source, database.open("wb") as target:
                    shutil.copyfileobj(source, target, CHUNK_SIZE)
                staged = {}
                if stage_files:
                    for folder in DATA_FOLDERS:
                        root = self.data_root / folder
                        if root.is_symlink() or not root.is_dir():
                            raise BackupError(f"Datenordner fehlt oder ist ungültig: {folder}")
                        work = Path(cleanup.enter_context(TemporaryDirectory(prefix=".sal-restore-", dir=root)))
                        incoming = work / "incoming"
                        incoming.mkdir()
                        staged[root] = incoming
                    for name, member in sorted(members.items()):
                        folder, separator, relative = name.partition("/")
                        if not separator:
                            continue
                        target = staged[self.data_root / folder] / relative
                        if member.is_dir():
                            target.mkdir()
                        else:
                            with package.open(member) as source, target.open("xb") as output:
                                shutil.copyfileobj(source, output, CHUNK_SIZE)
                yield database, staged
        except (zipfile.BadZipFile, NotImplementedError, RuntimeError):
            raise BackupError("Bitte ein gültiges SAL-Backup (.zip oder .dump) verwenden.") from None

    def inspect(self, archive):
        with self.unpack(archive) as (database, _):
            return self.inspect_database(database)

    def inspect_database(self, archive):
        with archive.open("rb") as file:
            if file.read(5) != b"PGDMP":
                raise BackupError("Bitte ein PostgreSQL-Backup im SAL-.dump-Format hochladen.")
        toc = self.run(["pg_restore", "--list", str(archive)]).decode("utf-8", errors="replace")
        for table in REQUIRED_TABLES:
            if not re.search(rf"^\d+; \d+ \d+ TABLE DATA public {table} ", toc, re.MULTILINE):
                raise BackupError("Das Archiv enthält keine vollständige SAL-Datenbank.")
        return bool(re.search(r"^\d+; \d+ \d+ SCHEMA - public ", toc, re.MULTILINE))

    def restore(self, db_url, archive, *, preserve_network=False):
        self.inspect(archive)
        self.ensure_space(archive.stat().st_size)
        with self.staging_file() as rollback:
            self.create(db_url, rollback)
            recovery = self.publish(rollback, "before-restore")
        with self.unpack(archive, stage_files=True) as (database, staged):
            self.restore_database(db_url, database, staged, preserve_network=preserve_network)
        return recovery

    def restore_database(self, db_url, archive, staged, *, preserve_network):
        has_public_schema = self.inspect_database(archive)
        with self.staging_file() as before, self.staging_file() as sql, self.staging_file() as after:
            before.write_text(
                (PRESERVE_NETWORK if preserve_network else "") + RESET_DATABASE
                + ("" if has_public_schema else "\nCREATE SCHEMA public;\n"), encoding="utf-8",
            )
            after.write_text(
                CHECK_RESTORED_DATABASE + (RESTORE_NETWORK if preserve_network else ""), encoding="utf-8",
            )
            self.run(["pg_restore", "--no-owner", "--no-privileges", "--no-tablespaces", "--file", str(sql), str(archive)])
            with ExitStack() as undo:
                for root, incoming in staged.items():
                    previous = incoming.parent / "previous"
                    previous.mkdir()
                    for path in root.iterdir():
                        if path != incoming.parent:
                            saved = path.rename(previous / path.name)
                            undo.callback(saved.rename, path)
                    for path in incoming.iterdir():
                        restored = path.rename(root / path.name)
                        undo.callback(restored.rename, path)
                self.run([
                    "psql", "--no-psqlrc", "--no-password", "--quiet", "--single-transaction",
                    "--set", "ON_ERROR_STOP=1", "--file", str(before), "--file", str(sql), "--file", str(after),
                ], db_url)
                undo.pop_all()

    def send(self, db_url, state):
        with self.staging_file() as archive:
            self.create(db_url, archive)
            size = archive.stat().st_size
            if size > MAX_BACKUP_BYTES:
                raise BackupError("Das Backup überschreitet das Übertragungslimit von 1 GiB.")
            headers = {
                "Authorization": f"Bearer {state['send_token']}",
                "Content-Type": "application/octet-stream",
                "Content-Length": str(size),
                "X-SAL-Backup-SHA256": file_digest(archive),
                "X-SAL-Backup-Source": state["instance"],
            }
            try:
                with httpx.Client(
                    verify=tls_context(state.get("target_ca", "")),
                    timeout=httpx.Timeout(1860, connect=15),
                    follow_redirects=False, trust_env=False,
                ) as client:
                    response = client.post(state["target"], content=file_chunks(archive), headers=headers)
                    if response.status_code != 200 or response.json().get("status") not in ("restored", "duplicate"):
                        raise BackupError(f"Zielinstanz hat die Übertragung abgelehnt (HTTP {response.status_code}).")
            except (httpx.HTTPError, httpx.InvalidURL):
                raise BackupError("Zielinstanz nicht erreichbar oder TLS-Zertifikat ungültig.") from None
            except (ValueError, AttributeError):
                raise BackupError("Die Zieladresse hat keine gültige Backup-Antwort geliefert.") from None


backups = BackupStore()

