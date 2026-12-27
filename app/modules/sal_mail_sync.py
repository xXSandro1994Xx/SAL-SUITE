"""Persistent, admin-only IMAP migration queue; one worker per shared volume."""
import base64
import hashlib
import ipaddress
import json
import os
import re
import secrets
import shutil
import subprocess
import tempfile
import threading
import time
import uuid
from contextlib import contextmanager
from html import escape
from pathlib import Path

try:
    import fcntl
except ImportError:  # pragma: no cover - Windows local test fallback
    fcntl = None

try:
    import crypt
except ImportError:  # pragma: no cover - Python 3.13+/Windows fallback
    crypt = None

from cryptography.fernet import Fernet
from fastapi import Depends, Form, HTTPException, Request
from fastapi.responses import RedirectResponse

MAIL_CONFIG = Path('/mail-config')
ROOT = MAIL_CONFIG / 'sal-sync'
BASE = '/agency/sal-mail'
DEFAULT_LOCAL_MASTER_USER = 'sal-sync-master'
CA_BUNDLE = '/etc/ssl/certs/ca-certificates.crt'
VALID_AUTH_MODES = ('direct', 'dovecot_master', 'sasl_plain')
VALID_INTERVALS = (0, 15, 30, 60, 1440)
VALID_PORTS = (993, 143)
_WORKER_LOCK = threading.Lock()
_WORKER_STARTED = False


@contextmanager
def _file_lock(path: Path, nonblocking: bool = False):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with path.open('a') as lock:
        if fcntl is not None:
            flags = fcntl.LOCK_EX | (fcntl.LOCK_NB if nonblocking else 0)
            fcntl.flock(lock, flags)
        yield


@contextmanager
def queue_lock():
    ROOT.mkdir(mode=0o700, parents=True, exist_ok=True)
    with _file_lock(ROOT / 'queue.lock'):
        yield


def _atomic_write(path: Path, text: str, mode: int | None = None):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(dir=path.parent)
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        if mode is not None:
            os.chmod(name, mode)
        os.replace(name, path)
    except Exception:
        try:
            os.unlink(name)
        except OSError:
            pass
        raise


def _sync_key_bytes() -> bytes:
    env_key = os.getenv('SAL_MAIL_SYNC_KEY', '').strip()
    if env_key:
        return env_key.encode('ascii')
    key_file = ROOT / '.sync.key'
    with _file_lock(ROOT / 'key.lock'):
        if key_file.exists():
            stored = key_file.read_text(encoding='utf-8').strip()
            if stored:
                return stored.encode('ascii')
        generated = Fernet.generate_key().decode('ascii')
        _atomic_write(key_file, generated + '\n', mode=0o600)
        return generated.encode('ascii')


def cipher():
    return Fernet(_sync_key_bytes())


def save(p: Path, data: dict):
    _atomic_write(p, json.dumps(data), mode=0o600)


def read(p: Path) -> dict:
    return json.loads(p.read_text(encoding='utf-8'))


def _job_files():
    if not ROOT.exists():
        return []
    return sorted(p for p in ROOT.glob('*.json') if re.fullmatch(r'[a-f0-9]{32}', p.stem))


def hosts():
    return {x.strip().lower() for x in os.getenv('SAL_MAIL_MIGRATION_HOSTS', '').split(',') if x.strip()}


def target():
    return (os.getenv('SAL_MAIL_IMAP_HOST') or os.getenv('SAL_MAIL_HOST') or 'example.local').strip()


def target_port():
    raw = (os.getenv('SAL_MAIL_IMAP_PORT') or '993').strip()
    try:
        port = int(raw)
        return port if 1 <= port <= 65535 else 993
    except ValueError:
        return 993


def target_tls_verify() -> bool:
    return os.getenv('SAL_MAIL_TLS_VERIFY', 'true').strip().lower() not in {'0', 'false', 'no'}


def _valid_hostname(host: str) -> bool:
    if not host or len(host) > 253 or '.' not in host:
        return False
    if host in {'localhost', 'localhost.localdomain', 'sal-mail'}:
        return False
    try:
        ipaddress.ip_address(host)
        return False
    except ValueError:
        pass
    return all(re.fullmatch(r'[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?', label) for label in host.split('.'))


def host_allowed(host: str) -> bool:
    host = (host or '').strip().lower()
    if not host or host == target().lower():
        return False
    allowed = hosts()
    if allowed:
        return host in allowed
    return _valid_hostname(host)


def _hash_sha512_crypt(password: str) -> str:
    if crypt is None:
        raise RuntimeError('crypt module unavailable for SHA512-CRYPT')
    hashed = crypt.crypt(password, crypt.mksalt(crypt.METHOD_SHA512))
    if not hashed or not hashed.startswith('$6$'):
        raise RuntimeError('SHA512-CRYPT hash generation failed')
    return '{SHA512-CRYPT}' + hashed


def _ensure_dovecot_master_entry(username: str, password: str) -> bool:
    """Ensure username exists in /mail-config/dovecot-masters.cf. Returns True if file was modified."""
    masters_file = MAIL_CONFIG / 'dovecot-masters.cf'
    with _file_lock(MAIL_CONFIG / 'dovecot-masters.lock'):
        existing_lines = masters_file.read_text(encoding='utf-8').splitlines() if masters_file.exists() else []
        for line in existing_lines:
            stripped = line.strip()
            if not stripped or stripped.startswith('#') or '|' not in stripped:
                continue
            entry_user, _, entry_hash = stripped.partition('|')
            if entry_user.strip().lower() == username.lower():
                if crypt is not None and entry_hash.startswith('{SHA512-CRYPT}'):
                    stored = entry_hash[len('{SHA512-CRYPT}'):]
                    check = crypt.crypt(password, stored)
                    if check and secrets.compare_digest(check, stored):
                        return False
                break
        hashed = _hash_sha512_crypt(password)
        updated = [
            line for line in existing_lines
            if not ('|' in line and not line.lstrip().startswith('#') and line.partition('|')[0].strip().lower() == username.lower())
        ]
        updated.append(f'{username}|{hashed}')
        _atomic_write(masters_file, '\n'.join(updated) + '\n', mode=0o600)
        return True


def ensure_local_master() -> tuple[str, str, bool]:
    """Return (master_user, master_password, newly_written) for local Dovecot IMAP sync."""
    env_user = os.getenv('SAL_MAIL_SYNC_MASTER_USER', '').strip()
    env_pass = os.getenv('SAL_MAIL_SYNC_MASTER_PASSWORD', '')
    if env_user and env_pass:
        if any(c in env_user + env_pass for c in '\r\n\x00'):
            raise HTTPException(503, 'Ungültiger lokaler Sync-Master-Zugang')
        return env_user, env_pass, False

    master_user = DEFAULT_LOCAL_MASTER_USER
    store_file = ROOT / '.local-master.enc'
    with _file_lock(ROOT / 'master.lock'):
        password = ''
        if store_file.exists():
            try:
                data = json.loads(cipher().decrypt(store_file.read_bytes()).decode('utf-8'))
                if data.get('user') == master_user and data.get('password'):
                    password = str(data['password'])
            except Exception:
                password = ''
        if not password:
            password = secrets.token_urlsafe(32)
            token = cipher().encrypt(json.dumps({'user': master_user, 'password': password}).encode('utf-8'))
            _atomic_write(store_file, token.decode('ascii'), mode=0o600)
        changed = _ensure_dovecot_master_entry(master_user, password)
        return master_user, password, changed


def local_master_status() -> tuple[bool, str]:
    env_user = os.getenv('SAL_MAIL_SYNC_MASTER_USER', '').strip()
    env_pass = os.getenv('SAL_MAIL_SYNC_MASTER_PASSWORD', '')
    if env_user and env_pass:
        return True, f'Umgebungsvariable ({env_user})'
    masters_file = MAIL_CONFIG / 'dovecot-masters.cf'
    if masters_file.exists():
        try:
            for line in masters_file.read_text(encoding='utf-8').splitlines():
                if '|' in line and line.partition('|')[0].strip().lower() == DEFAULT_LOCAL_MASTER_USER:
                    return True, f'Automatischer Dovecot-Master ({DEFAULT_LOCAL_MASTER_USER})'
        except OSError:
            pass
    return False, f'Wird beim ersten Auftrag automatisch eingerichtet ({DEFAULT_LOCAL_MASTER_USER})'


def event(j: dict, message: str):
    j['history'] = (j.get('history', []) + [{'time': int(time.time()), 'message': message}])[-30:]


def finish(p: Path, status: str, code, detail: str = ''):
    with queue_lock():
        if not p.exists():
            return
        j = read(p)
        j.update(
            status='paused' if j.get('pause_requested') else status,
            exit_code=code,
            finished=int(time.time()),
            last_error=detail if status == 'failed' else '',
        )
        j.pop('pause_requested', None)
        msg = f'Synchronisation beendet: {status} (Exit-Code {code})'
        if detail:
            msg += ' – ' + detail
        event(j, msg)
        save(p, j)


def sanitize_output(text: str, secrets_to_mask: list[str]) -> str:
    cleaned = text or ''
    for item in secrets_to_mask:
        if item:
            cleaned = cleaned.replace(item, '***')
    return cleaned


def extract_error_summary(stdout: str, stderr: str, secrets_to_mask: list[str]) -> str:
    combined = sanitize_output((stdout or '') + '\n' + (stderr or ''), secrets_to_mask)
    lines = [line.strip() for line in combined.splitlines() if line.strip()]
    interesting = [
        line for line in lines
        if re.search(r'(?i)(err\s+\d|error|failed|cannot|unable|authentication|login|ssl|tls|certificate|refused|timed?\s*out|no\s+\[|bad\s+)', line)
    ]
    picked = interesting[-3:] if interesting else lines[-3:]
    summary = ' | '.join(picked)
    return summary[:400]


def _ssl_args(flag_name: str, verify: bool) -> list[str]:
    if not verify:
        return [flag_name, 'SSL_verify_mode=0']
    args = [flag_name, 'SSL_verify_mode=1']
    if Path(CA_BUNDLE).exists():
        args.extend([flag_name, f'SSL_ca_file={CA_BUNDLE}'])
    return args


def build_imapsync_args(
    address: str,
    source_host: str,
    source_port: int,
    source_user: str,
    source_auth_mode: str,
    source_passfile: str,
    target_host: str,
    target_port_num: int,
    target_user: str,
    target_passfile: str,
    tmp_dir: str,
    verify_target_tls: bool = True,
    target_is_master: bool = True,
) -> list[str]:
    args = [
        'imapsync',
        '--host1', source_host,
        '--port1', str(source_port),
        '--host2', target_host,
        '--port2', str(target_port_num),
    ]
    if source_port == 143:
        args.append('--tls1')
    else:
        args.append('--ssl1')
    args.extend(_ssl_args('--sslargs1', True))

    if target_port_num == 143:
        args.append('--tls2')
    else:
        args.append('--ssl2')
    args.extend(_ssl_args('--sslargs2', verify_target_tls))

    if source_auth_mode == 'dovecot_master':
        login1 = source_user if '*' in source_user else f'{address}*{source_user}'
        args.extend(['--user1', login1])
    elif source_auth_mode == 'sasl_plain':
        args.extend(['--user1', address, '--authuser1', source_user, '--authmech1', 'PLAIN'])
    else:
        login1 = source_user or address
        args.extend(['--user1', login1])
    args.extend(['--passfile1', source_passfile])

    if target_is_master and target_user and target_user.lower() != address.lower():
        login2 = target_user if '*' in target_user else f'{address}*{target_user}'
        args.extend(['--user2', login2])
    else:
        args.extend(['--user2', target_user or address])
    args.extend(['--passfile2', target_passfile])

    args.extend([
        '--syncinternaldates',
        '--automap',
        '--nolog',
        '--noreleasecheck',
        '--tmpdir', tmp_dir,
    ])
    return args


def _resolve_target_credentials(secret: dict) -> tuple[str, str, bool, bool]:
    """Return (target_user, target_password, is_master, newly_written)."""
    if secret.get('use_local_master') or not secret.get('target_user') or not secret.get('target_password'):
        user, password, changed = ensure_local_master()
        return user, password, True, changed
    return secret['target_user'], secret['target_password'], True, False


def _resolve_source_auth_mode(address: str, secret: dict) -> str:
    mode = secret.get('source_auth_mode')
    if mode in VALID_AUTH_MODES:
        return mode
    src = (secret.get('source_user') or '').strip()
    if not src or src.lower() == address.lower():
        return 'direct'
    return 'dovecot_master'


def run_job(p: Path, j: dict):
    secrets_to_mask: list[str] = []
    try:
        secret = json.loads(cipher().decrypt(j['secret'].encode('ascii')).decode('utf-8'))
        if not host_allowed(j['host']):
            raise ValueError('Quellhost nicht erlaubt')
        source_user = (secret.get('source_user') or '').strip()
        source_password = secret['source_password']
        source_auth_mode = _resolve_source_auth_mode(j['address'], secret)
        source_port = int(j.get('source_port', 993))
        if source_port not in VALID_PORTS:
            source_port = 993

        target_user, target_password, target_is_master, master_changed = _resolve_target_credentials(secret)
        secrets_to_mask = [source_password, target_password]

        if master_changed:
            # Give docker-mailserver's check-for-changes.sh a moment to reload Dovecot masterdb.
            time.sleep(4)

        with tempfile.TemporaryDirectory() as tmp:
            p1 = Path(tmp) / '1'
            p2 = Path(tmp) / '2'
            p1.write_text(source_password + '\n', encoding='utf-8')
            p1.chmod(0o600)
            p2.write_text(target_password + '\n', encoding='utf-8')
            p2.chmod(0o600)

            args = build_imapsync_args(
                address=j['address'],
                source_host=j['host'],
                source_port=source_port,
                source_user=source_user,
                source_auth_mode=source_auth_mode,
                source_passfile=str(p1),
                target_host=target(),
                target_port_num=target_port(),
                target_user=target_user,
                target_passfile=str(p2),
                tmp_dir=tmp,
                verify_target_tls=target_tls_verify(),
                target_is_master=target_is_master,
            )
            result = subprocess.run(
                args,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                errors='replace',
                timeout=86400,
                cwd=tmp,
            )
            if result.returncode != 0 and master_changed:
                # Retry once in case DMS needed a few more seconds to reload Dovecot.
                time.sleep(6)
                result = subprocess.run(
                    args,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    text=True,
                    errors='replace',
                    timeout=86400,
                    cwd=tmp,
                )
        if result.returncode == 0:
            finish(p, 'done', 0)
        else:
            detail = extract_error_summary(result.stdout, result.stderr, secrets_to_mask)
            finish(p, 'failed', result.returncode, detail)
    except Exception as exc:
        detail = sanitize_output(f'{type(exc).__name__}: {exc}', secrets_to_mask)[:400]
        finish(p, 'failed', None, detail)


def worker():
    while True:
        try:
            ROOT.mkdir(mode=0o700, parents=True, exist_ok=True)
            with _file_lock(ROOT / 'worker.lock', nonblocking=True):
                for p in _job_files():
                    due = False
                    j = None
                    with queue_lock():
                        if not p.exists():
                            continue
                        j = read(p)
                        if j['status'] == 'running':
                            j.update(
                                status='paused' if j.pop('pause_requested', False) else 'failed',
                                exit_code=None,
                            )
                            event(j, 'Unterbrochener Worker erkannt')
                            save(p, j)
                        due = (
                            (j['status'] == 'queued' and time.time() >= j.get('not_before', 0))
                            or (j['status'] == 'done' and j['interval'] and time.time() >= j['finished'] + j['interval'] * 60)
                        )
                        if due:
                            j.update(status='running', started=int(time.time()))
                            event(j, 'Synchronisation gestartet')
                            save(p, j)
                    if due and j is not None:
                        run_job(p, j)
        except Exception:
            pass
        time.sleep(10)


def ensure_worker():
    global _WORKER_STARTED
    if not shutil.which('imapsync'):
        return False
    with _WORKER_LOCK:
        if not _WORKER_STARTED:
            threading.Thread(target=worker, daemon=True, name='sal-mail-sync-worker').start()
            _WORKER_STARTED = True
    return True


def prepare(
    host: str,
    source_user: str,
    source_password: str,
    target_user: str = '',
    target_password: str = '',
    interval: int = 0,
    source_auth_mode: str = 'direct',
    source_port: int = 993,
):
    host = (host or '').strip().lower()
    source_user = (source_user or '').strip()
    target_user = (target_user or '').strip()
    if not host_allowed(host):
        raise HTTPException(422, 'Quellhost nicht erlaubt oder ungültig')
    if not shutil.which('imapsync'):
        raise HTTPException(503, 'imapsync fehlt im Container')
    if interval not in VALID_INTERVALS:
        raise HTTPException(422, 'Intervall ungültig')
    if source_auth_mode not in VALID_AUTH_MODES:
        raise HTTPException(422, 'Externe Anmeldeart ungültig')
    if source_port not in VALID_PORTS:
        raise HTTPException(422, 'Quellport ungültig (nur 993 oder 143)')
    if not source_password or len(source_password) > 1024 or any(c in source_password for c in '\r\n\x00'):
        raise HTTPException(422, 'Ungültiges externes Passwort')
    if source_auth_mode != 'direct' and not source_user:
        raise HTTPException(422, 'Für Master-Anmeldung ist ein externer Benutzername erforderlich')
    if source_user and (len(source_user) > 1024 or any(c in source_user for c in '\r\n\x00')):
        raise HTTPException(422, 'Ungültiger externer Benutzername')

    use_local_master = not (target_user and target_password)
    if not use_local_master:
        if any(len(x) > 1024 or any(c in x for c in '\r\n\x00') for x in (target_user, target_password)):
            raise HTTPException(422, 'Ungültige lokale Zugangsdaten')
    else:
        try:
            ensure_local_master()
        except HTTPException:
            raise
        except Exception as exc:
            raise HTTPException(503, f'Lokaler Dovecot-Master konnte nicht eingerichtet werden: {exc}')

    payload = {
        'source_user': source_user,
        'source_password': source_password,
        'source_auth_mode': source_auth_mode,
        'use_local_master': use_local_master,
    }
    if not use_local_master:
        payload['target_user'] = target_user
        payload['target_password'] = target_password
    try:
        return cipher().encrypt(json.dumps(payload).encode('utf-8')).decode('ascii')
    except Exception:
        raise HTTPException(503, 'SAL_MAIL_SYNC_KEY fehlt oder ungültig')


def enqueue(names, host, secret, interval, delay=0, source_port: int = 993):
    with queue_lock():
        existing = {(j['host'], j['address']) for j in (read(p) for p in _job_files())}
        for address in names:
            if (host, address) in existing:
                continue
            j = dict(
                address=address,
                host=host,
                source_port=source_port,
                secret=secret,
                interval=interval,
                status='queued',
                not_before=time.time() + delay,
                last_error='',
            )
            event(j, 'Auftrag angelegt')
            save(ROOT / (uuid.uuid4().hex + '.json'), j)
            existing.add((host, address))
    ensure_worker()


def install(app, admin, origin, configured):
    @app.on_event('startup')
    def start():
        try:
            if MAIL_CONFIG.exists():
                ensure_local_master()
        except Exception:
            pass
        ensure_worker()

    @app.post(BASE + '/sync/create')
    def create(
        request: Request,
        host: str = Form(...),
        addresses: str = Form(...),
        source_user: str = Form(''),
        source_password: str = Form(...),
        source_auth_mode: str = Form('direct'),
        source_port: int = Form(993),
        target_user: str = Form(''),
        target_password: str = Form(''),
        interval: int = Form(0),
        user=Depends(admin),
    ):
        origin(request)
        host = host.strip().lower()
        names = sorted(set(x.strip().lower() for x in re.split(r'[\s,;]+', addresses) if x.strip()))
        if not names or len(names) > 500 or not set(names) <= set(configured()):
            raise HTTPException(422, 'Nur vorhandene Zielmailboxen zulässig (max. 500)')
        secret = prepare(
            host=host,
            source_user=source_user,
            source_password=source_password,
            target_user=target_user,
            target_password=target_password,
            interval=interval,
            source_auth_mode=source_auth_mode,
            source_port=source_port,
        )
        enqueue(names, host, secret, interval, source_port=source_port)
        return RedirectResponse(BASE + '?section=sync', 303)

    @app.post(BASE + '/sync/control')
    def control(request: Request, job: str = Form(...), action: str = Form(...), user=Depends(admin)):
        origin(request)
        if not re.fullmatch(r'[a-f0-9]{32}', job):
            raise HTTPException(422, 'Ungültiger Auftrag')
        with queue_lock():
            p = ROOT / (job + '.json')
            if not p.exists():
                raise HTTPException(404, 'Auftrag fehlt')
            j = read(p)
            status = j['status']
            if action == 'pause' and status == 'running':
                j['pause_requested'] = True
            elif action == 'pause' and status in ('queued', 'done'):
                j['status'] = 'paused'
            elif action == 'resume' and status == 'running' and j.get('pause_requested'):
                j.pop('pause_requested')
            elif action in ('resume', 'retry') and status in ('paused', 'failed', 'done'):
                j.update(status='queued', not_before=0, last_error='')
            elif action == 'delete' and status != 'running':
                p.unlink()
                return RedirectResponse(BASE + '?section=sync', 303)
            else:
                raise HTTPException(409, 'Aktion für diesen Status nicht zulässig')
            event(j, 'Admin: ' + action)
            save(p, j)
        if action in ('resume', 'retry'):
            ensure_worker()
        return RedirectResponse(BASE + '?section=sync', 303)

    @app.post(BASE + '/sync/bulk')
    def bulk(
        request: Request,
        host: str = Form(...),
        action: str = Form(...),
        interval: int = Form(0),
        user=Depends(admin),
    ):
        origin(request)
        host = host.strip().lower()
        if not host_allowed(host) or action not in ('retry', 'pause', 'interval') or interval not in VALID_INTERVALS:
            raise HTTPException(422, 'Ungültige Aktion')
        with queue_lock():
            for p in _job_files():
                j = read(p)
                if j['host'] != host:
                    continue
                if action == 'retry' and j['status'] == 'failed':
                    j.update(status='queued', not_before=0, last_error='')
                elif action == 'pause' and j['status'] == 'running':
                    j['pause_requested'] = True
                elif action == 'pause' and j['status'] in ('queued', 'done'):
                    j['status'] = 'paused'
                elif action == 'interval':
                    j['interval'] = interval
                else:
                    continue
                event(j, 'Admin Sammelaktion: ' + action)
                save(p, j)
        if action == 'retry':
            ensure_worker()
        return RedirectResponse(BASE + '?section=sync', 303)

    def page():
        rows = ''
        counts = {}
        allowed_hosts = sorted(hosts())
        job_hosts = set()
        with queue_lock():
            for p in _job_files():
                j = read(p)
                status = j['status']
                job_hosts.add(j['host'])
                counts.setdefault(j['host'], {})
                counts[j['host']][status] = counts[j['host']].get(status, 0) + 1
                actions = ({
                    'running': ['resume'] if j.get('pause_requested') else ['pause'],
                    'queued': ['pause', 'delete'],
                    'done': ['pause', 'retry', 'delete'],
                    'failed': ['retry', 'delete'],
                    'paused': ['resume', 'delete'],
                }).get(status, [])
                labels = {
                    'pause': 'Pausieren',
                    'resume': 'Fortsetzen',
                    'retry': 'Erneut starten',
                    'delete': 'Entfernen',
                }
                buttons = ''.join(f'<button name="action" value="{a}">{labels[a]}</button>' for a in actions)
                history = ''.join(
                    '<li>' + escape(time.strftime('%Y-%m-%d %H:%M:%S UTC', time.gmtime(h['time'])) + ' ' + h['message']) + '</li>'
                    for h in j.get('history', [])
                )
                err_note = f'<p style="color:#b42318;margin:4px 0">{escape(j["last_error"])}</p>' if j.get('last_error') else ''
                rows += (
                    '<tr>'
                    + ''.join('<td>' + escape(str(j.get(k, ''))) + '</td>' for k in ('address', 'host', 'status', 'interval', 'exit_code'))
                    + f'<td>{err_note}<form method="post" action="{BASE}/sync/control"><input type="hidden" name="job" value="{p.stem}">{buttons}</form>'
                    + ('Pause nach aktuellem Lauf' if j.get('pause_requested') else '')
                    + f'<details><summary>Verlauf</summary><ul>{history}</ul></details></td></tr>'
                )

        if allowed_hosts:
            host_field = (
                '<label>Externer Quellhost<select name="host" required>'
                + ''.join(f'<option value="{escape(h)}">{escape(h)}</option>' for h in allowed_hosts)
                + '</select></label>'
            )
        else:
            host_field = '<label>Externer Quellhost<input name="host" required placeholder="imap.externer-anbieter.de"></label>'

        bulk_hosts = sorted(set(allowed_hosts) | job_hosts)
        bulk_options = ''.join(f'<option value="{escape(h)}">{escape(h)}</option>' for h in bulk_hosts)
        master_ready, master_info = local_master_status()
        local_mailboxes = configured()
        mailbox_hint = (
            '<details><summary>Vorhandene lokale Zielmailboxen (' + str(len(local_mailboxes)) + ')</summary><pre>'
            + escape('\n'.join(local_mailboxes))
            + '</pre></details>'
            if local_mailboxes else '<p>Noch keine lokalen Zielmailboxen vorhanden. Bitte zuerst unter <strong>Mailboxen</strong> anlegen.</p>'
        )
        summary = ''.join(
            '<li>' + escape(h) + ': ' + escape(', '.join(f'{k}: {v}' for k, v in sorted(c.items()))) + '</li>'
            for h, c in sorted(counts.items())
        )
        imapsync_warn = '' if shutil.which('imapsync') else '<p style="color:#b42318"><strong>Warnung:</strong> <code>imapsync</code> ist im Container nicht installiert.</p>'
        return f'''<h2>IMAP-Synchronisation</h2>
<p>Synchronisiert E-Mails von einem externen IMAP-Server in vorhandene lokale Zielmailboxen. Der lokale Zielserver (<code>{escape(target())}</code>) wird automatisch authentifiziert ({escape(master_info)}) – es müssen keine lokalen Zugangsdaten eingegeben werden. Keine Löschung auf Quelle oder Ziel.</p>
{imapsync_warn}
{mailbox_hint}
<form method="post" action="{BASE}/sync/create">
  {host_field}
  <label>Externer Port<select name="source_port"><option value="993" selected>993 (IMAPS / SSL)</option><option value="143">143 (IMAP / STARTTLS)</option></select></label>
  <label>Lokale Ziel-Mailboxen (eine pro Zeile)<textarea name="addresses" required placeholder="admin@example.local"></textarea></label>
  <label>Externe Anmeldeart<select name="source_auth_mode"><option value="direct" selected>Direkter externer Benutzer (Standard)</option><option value="dovecot_master">Externer Master-Benutzer (Dovecot / Mailcow: mailbox*master)</option><option value="sasl_plain">Externer Master-Benutzer (SASL PLAIN Proxy-Auth)</option></select></label>
  <label>Externer Benutzername (bei direkter Anmeldung optional, sonst Zieladresse)<input name="source_user" placeholder="extern@anbieter.de"></label>
  <label>Externes Passwort<input type="password" name="source_password" autocomplete="new-password" required></label>
  <label>Intervall<select name="interval"><option value="0">Einmalig</option><option value="15">15 Minuten</option><option value="30">30 Minuten</option><option value="60">Stündlich</option><option value="1440">Täglich</option></select></label>
  <button>Aufträge anlegen</button>
</form>
<h3>Übersicht je Quellserver</h3>
<ul>{summary or '<li>Keine Aufträge vorhanden.</li>'}</ul>
<form method="post" action="{BASE}/sync/bulk">
  <label>Quellserver<select name="host" required>{bulk_options}</select></label>
  <label>Neues Intervall<select name="interval"><option value="0">Einmalig</option><option value="15">15 Minuten</option><option value="30">30 Minuten</option><option value="60">Stündlich</option><option value="1440">Täglich</option></select></label>
  <button name="action" value="interval">Intervall ändern</button>
  <button name="action" value="retry">Fehlgeschlagene erneut starten</button>
  <button name="action" value="pause">Alle pausieren</button>
</form>
<p><a href="{BASE}?section=sync">Status aktualisieren</a></p>
<table><tr><th>Mailbox</th><th>Quelle</th><th>Status</th><th>Minuten</th><th>Exit-Code</th><th>Verwaltung</th></tr>{rows}</table>'''

    return page
