import base64
import datetime as dt
import hashlib
import hmac
import html
import json
import os
import re
import secrets
import shutil
import subprocess
import threading
import time
import urllib.parse
from pathlib import Path
from typing import Any, Optional

import bcrypt
import httpx
import jwt
from fastapi import FastAPI, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, PlainTextResponse, RedirectResponse, Response
from sqlalchemy import Boolean, Column, DateTime, ForeignKey, Integer, String, Text, create_engine
from sqlalchemy.orm import Session, declarative_base, relationship, sessionmaker

# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------
APP_TITLE = "SAL GitHub"
VERSION_FILE = Path(os.getenv("SAL_VERSION_FILE", "/app/VERSION"))
try:
    APP_VERSION = VERSION_FILE.read_text(encoding="utf-8").strip() or "2.0.0"
except Exception:
    APP_VERSION = "2.0.0"

DATABASE_URL = os.getenv(
    "DATABASE_URL",
    "postgresql+psycopg2://salgit:salgit@sal-git-db:5432/salgit",
)
REPOS_ROOT = Path(os.getenv("SAL_GIT_REPOS_DIR", "/data/repos"))
REPOS_ROOT.mkdir(parents=True, exist_ok=True)

GIT_HTTP_BACKEND = os.getenv("GIT_HTTP_BACKEND", "/usr/lib/git-core/git-http-backend")
if not Path(GIT_HTTP_BACKEND).exists():
    for candidate in ("/usr/libexec/git-core/git-http-backend", "/usr/lib/git-core/git-http-backend"):
        if Path(candidate).exists():
            GIT_HTTP_BACKEND = candidate
            break

SESSION_SECRET = os.getenv("SAL_SESSION_SECRET") or os.getenv("SAL_SUITE_SSO_SECRET") or "sal-git-dev-secret-change-me"
SSO_SECRET = os.getenv("SAL_SUITE_SSO_SECRET") or SESSION_SECRET
SESSION_COOKIE = "sal_git_session"

SUITE_INTERNAL_URL = os.getenv("SAL_SUITE_INTERNAL_URL", "http://suite:8081").rstrip("/")
SAL_PUBLIC_URL = os.getenv("SAL_PUBLIC_URL", "").rstrip("/")
GIT_PUBLIC_URL = os.getenv("SAL_GIT_PUBLIC_URL", "").rstrip("/")
CHAT_PUBLIC_URL = os.getenv("CHAT_PUBLIC_URL", "").rstrip("/")
BACKEND_PUBLIC_URL = os.getenv("SAL_BACKEND_PUBLIC_URL", "").rstrip("/")
ARTIST_PUBLIC_URL = os.getenv("SAL_ARTIST_PUBLIC_URL", "").rstrip("/")

DEFAULT_ADMIN_USER = os.getenv("SAL_ADMIN_USERNAME", "admin").strip() or "admin"
DEFAULT_ADMIN_PASS = os.getenv("SAL_INITIAL_ADMIN_PASSWORD", "admin").strip() or "admin"

# ---------------------------------------------------------------------------
# Database Setup (PostgreSQL)
# ---------------------------------------------------------------------------
engine = create_engine(
    DATABASE_URL,
    pool_size=3,
    max_overflow=5,
    pool_recycle=300,
    pool_pre_ping=True,
    future=True,
)
SessionLocal = sessionmaker(bind=engine, autocommit=False, autoflush=False, expire_on_commit=False)
Base = declarative_base()


class GitUser(Base):
    __tablename__ = "git_users"

    id = Column(Integer, primary_key=True, index=True)
    username = Column(String(80), unique=True, nullable=False, index=True)
    display_name = Column(String(120), nullable=False, default="")
    email = Column(String(180), nullable=False, default="")
    password_hash = Column(String(255), nullable=False, default="")
    role = Column(String(32), nullable=False, default="user")  # admin | user
    status = Column(String(32), nullable=False, default="active")  # active | paused | banned
    api_token = Column(String(128), nullable=False, default="")
    sso_sub = Column(String(120), nullable=False, default="", index=True)
    created_at = Column(DateTime, default=dt.datetime.utcnow, nullable=False)

    repos = relationship("GitRepo", back_populates="owner", cascade="all, delete-orphan")


class GitRepo(Base):
    __tablename__ = "git_repos"

    id = Column(Integer, primary_key=True, index=True)
    owner_id = Column(Integer, ForeignKey("git_users.id", ondelete="CASCADE"), nullable=False, index=True)
    name = Column(String(120), nullable=False)
    slug = Column(String(120), nullable=False, index=True)
    description = Column(Text, nullable=False, default="")
    is_private = Column(Boolean, nullable=False, default=False)
    default_branch = Column(String(64), nullable=False, default="main")

    # GitHub Mirroring
    mirror_url = Column(String(500), nullable=False, default="")
    mirror_token = Column(String(500), nullable=False, default="")
    mirror_auto_push = Column(Boolean, nullable=False, default=False)
    mirror_last_sync = Column(String(64), nullable=False, default="")
    mirror_last_status = Column(Text, nullable=False, default="")

    created_at = Column(DateTime, default=dt.datetime.utcnow, nullable=False)

    owner = relationship("GitUser", back_populates="repos")
    issues = relationship("GitIssue", back_populates="repo", cascade="all, delete-orphan")


class GitIssue(Base):
    __tablename__ = "git_issues"

    id = Column(Integer, primary_key=True, index=True)
    repo_id = Column(Integer, ForeignKey("git_repos.id", ondelete="CASCADE"), nullable=False, index=True)
    author_username = Column(String(80), nullable=False, default="")
    title = Column(String(240), nullable=False)
    body = Column(Text, nullable=False, default="")
    status = Column(String(24), nullable=False, default="open")  # open | closed
    created_at = Column(DateTime, default=dt.datetime.utcnow, nullable=False)

    repo = relationship("GitRepo", back_populates="issues")


def hash_password(raw: str) -> str:
    return bcrypt.hashpw(raw.encode("utf-8"), bcrypt.gensalt()).decode("utf-8")


def verify_password(raw: str, hashed: str) -> bool:
    if not raw or not hashed:
        return False
    try:
        return bcrypt.checkpw(raw.encode("utf-8"), hashed.encode("utf-8"))
    except Exception:
        return False


def slugify(value: str) -> str:
    s = re.sub(r"[^a-zA-Z0-9._-]+", "-", (value or "").strip()).strip("-.")
    return s[:100] or "repo"


def _ensure_postgres_database() -> None:
    """Erstellt die eigene PostgreSQL-Datenbank (z. B. 'salgit') automatisch, falls sie noch nicht existiert."""
    if not DATABASE_URL.startswith("postgresql"):
        return
    try:
        from sqlalchemy.engine import make_url
        from sqlalchemy import text as _sql_text

        url_obj = make_url(DATABASE_URL)
        target_db = (url_obj.database or "").strip()
        if not target_db or not re.fullmatch(r"[A-Za-z0-9_]+", target_db):
            return
        for admin_db in ("postgres", "agency"):
            try:
                admin_url = url_obj.set(database=admin_db)
                tmp_eng = create_engine(admin_url, isolation_level="AUTOCOMMIT", pool_pre_ping=True)
                with tmp_eng.connect() as conn:
                    exists = conn.execute(
                        _sql_text("SELECT 1 FROM pg_database WHERE datname = :d"),
                        {"d": target_db},
                    ).scalar()
                    if not exists:
                        conn.execute(_sql_text(f'CREATE DATABASE "{target_db}"'))
                tmp_eng.dispose()
                return
            except Exception:
                continue
    except Exception:
        pass


def init_db() -> None:
    for _ in range(15):
        try:
            _ensure_postgres_database()
            Base.metadata.create_all(bind=engine)
            break
        except Exception:
            time.sleep(1.5)
    with SessionLocal() as db:
        admin = db.query(GitUser).filter(GitUser.username == DEFAULT_ADMIN_USER).first()
        if not admin:
            admin = GitUser(
                username=DEFAULT_ADMIN_USER,
                display_name=DEFAULT_ADMIN_USER,
                email=f"{DEFAULT_ADMIN_USER}@sal-suite.local",
                password_hash=hash_password(DEFAULT_ADMIN_PASS),
                role="admin",
                status="active",
                api_token=secrets.token_hex(24),
            )
            db.add(admin)
            db.commit()


# ---------------------------------------------------------------------------
# URL & Proxy Prefix Helpers
# ---------------------------------------------------------------------------
def get_prefix(request: Request) -> str:
    prefix = (request.headers.get("x-forwarded-prefix") or "").strip().rstrip("/")
    if prefix in ("/GIT", "/SALGit"):
        return prefix
    return ""


def u(request: Request, path: str) -> str:
    pref = get_prefix(request)
    if not path.startswith("/"):
        path = "/" + path
    return f"{pref}{path}" if pref else path


def get_public_base(request: Request) -> str:
    pref = get_prefix(request)
    if GIT_PUBLIC_URL and not pref:
        return GIT_PUBLIC_URL
    scheme = (request.headers.get("x-forwarded-proto") or request.url.scheme or "http").split(",")[0].strip()
    host = (request.headers.get("x-forwarded-host") or request.headers.get("host") or "localhost").split(",")[0].strip()
    return f"{scheme}://{host}{pref}"


def get_suite_public_base(request: Request) -> str:
    if SAL_PUBLIC_URL:
        return SAL_PUBLIC_URL
    scheme = (request.headers.get("x-forwarded-proto") or request.url.scheme or "http").split(",")[0].strip()
    host = (request.headers.get("x-forwarded-host") or request.headers.get("host") or "localhost").split(",")[0].strip()
    if host.lower().startswith("git."):
        host = host[4:]
    return f"{scheme}://{host}"


def get_chat_url(request: Request) -> str:
    if CHAT_PUBLIC_URL:
        return CHAT_PUBLIC_URL
    base = get_suite_public_base(request)
    pref = get_prefix(request)
    if pref:
        return f"{base}/SALChat/"
    parsed = urllib.parse.urlparse(base)
    host = parsed.netloc
    if host.startswith("www."):
        host = host[4:]
    if "." in host and not host.replace(".", "").replace(":", "").isdigit():
        return f"{parsed.scheme}://chat.{host}"
    return f"{base}/SALChat/"


def get_backend_url(request: Request) -> str:
    if BACKEND_PUBLIC_URL:
        return BACKEND_PUBLIC_URL
    base = get_suite_public_base(request)
    pref = get_prefix(request)
    if pref:
        return f"{base}/SALBackend/"
    parsed = urllib.parse.urlparse(base)
    host = parsed.netloc
    if "." in host and not host.replace(".", "").replace(":", "").isdigit():
        return f"{parsed.scheme}://backend.{host}"
    return f"{base}/SALBackend/"


def get_artist_url(request: Request) -> str:
    if ARTIST_PUBLIC_URL:
        return ARTIST_PUBLIC_URL
    base = get_suite_public_base(request)
    pref = get_prefix(request)
    if pref:
        return f"{base}/SALArtist/"
    parsed = urllib.parse.urlparse(base)
    host = parsed.netloc
    if "." in host and not host.replace(".", "").replace(":", "").isdigit():
        return f"{parsed.scheme}://artist.{host}"
    return f"{base}/SALArtist/"


# ---------------------------------------------------------------------------
# Session & Auth Helpers
# ---------------------------------------------------------------------------
def make_session_token(user: GitUser) -> str:
    payload = {
        "uid": user.id,
        "username": user.username,
        "role": user.role,
        "exp": dt.datetime.utcnow() + dt.timedelta(days=7),
    }
    return jwt.encode(payload, SESSION_SECRET, algorithm="HS256")


def get_current_user(request: Request, db: Session) -> Optional[GitUser]:
    token = request.cookies.get(SESSION_COOKIE)
    if not token:
        return None
    try:
        data = jwt.decode(token, SESSION_SECRET, algorithms=["HS256"])
        uid = int(data.get("uid", 0))
    except Exception:
        return None
    user = db.query(GitUser).filter(GitUser.id == uid).first()
    if not user or user.status != "active":
        return None
    return user


def authenticate_basic(request: Request, db: Session) -> Optional[GitUser]:
    auth = request.headers.get("authorization") or ""
    if not auth.lower().startswith("basic "):
        return None
    try:
        decoded = base64.b64decode(auth.split(" ", 1)[1].strip()).decode("utf-8", errors="ignore")
        username, secret = decoded.split(":", 1)
    except Exception:
        return None
    user = db.query(GitUser).filter(GitUser.username == username.strip()).first()
    if not user or user.status != "active":
        return None
    if user.api_token and hmac.compare_digest(user.api_token, secret):
        return user
    if verify_password(secret, user.password_hash):
        return user
    return None


def verify_internal_admin(request: Request) -> bool:
    auth = request.headers.get("authorization") or ""
    if auth.lower().startswith("bearer "):
        tok = auth.split(" ", 1)[1].strip()
        if hmac.compare_digest(tok, SSO_SECRET):
            return True
        try:
            jwt.decode(tok, SSO_SECRET, algorithms=["HS256"], audience="sal-git-admin")
            return True
        except Exception:
            pass
    hdr = request.headers.get("x-sal-sso-secret") or ""
    if hdr and hmac.compare_digest(hdr, SSO_SECRET):
        return True
    return False


# ---------------------------------------------------------------------------
# Git Repository & GitHub Mirroring Helpers
# ---------------------------------------------------------------------------
def repo_disk_path(owner_username: str, repo_slug: str) -> Path:
    safe_owner = slugify(owner_username)
    safe_repo = slugify(repo_slug)
    return REPOS_ROOT / safe_owner / f"{safe_repo}.git"


def init_bare_repo(owner_username: str, repo_slug: str, default_branch: str = "main", readme_title: str = "") -> Path:
    path = repo_disk_path(owner_username, repo_slug)
    path.parent.mkdir(parents=True, exist_ok=True)
    if not path.exists():
        subprocess.run(
            ["git", "init", "--bare", f"--initial-branch={default_branch}", str(path)],
            check=True,
            capture_output=True,
            text=True,
        )
        subprocess.run(["git", "-C", str(path), "config", "http.receivepack", "true"], check=False, capture_output=True)
        subprocess.run(["git", "-C", str(path), "config", "http.uploadpack", "true"], check=False, capture_output=True)
        # Seed initial README commit so the repository is immediately browsable
        if readme_title:
            tmp_work = REPOS_ROOT / ".tmp_init" / f"{slugify(owner_username)}_{slugify(repo_slug)}_{secrets.token_hex(4)}"
            try:
                tmp_work.mkdir(parents=True, exist_ok=True)
                subprocess.run(["git", "init", f"--initial-branch={default_branch}"], cwd=str(tmp_work), check=True, capture_output=True)
                subprocess.run(["git", "config", "user.name", owner_username], cwd=str(tmp_work), check=True, capture_output=True)
                subprocess.run(["git", "config", "user.email", f"{owner_username}@sal-git.local"], cwd=str(tmp_work), check=True, capture_output=True)
                (tmp_work / "README.md").write_text(f"# {readme_title}\n\nHosted with SAL GitHub (v{APP_VERSION}).\n", encoding="utf-8")
                subprocess.run(["git", "add", "README.md"], cwd=str(tmp_work), check=True, capture_output=True)
                subprocess.run(["git", "commit", "-m", "Initial commit"], cwd=str(tmp_work), check=True, capture_output=True)
                subprocess.run(["git", "remote", "add", "origin", str(path)], cwd=str(tmp_work), check=True, capture_output=True)
                subprocess.run(["git", "push", "-u", "origin", default_branch], cwd=str(tmp_work), check=True, capture_output=True)
            except Exception:
                pass
            finally:
                shutil.rmtree(tmp_work, ignore_errors=True)
    return path


def _build_authenticated_mirror_url(mirror_url: str, mirror_token: str) -> str:
    url = (mirror_url or "").strip()
    token = (mirror_token or "").strip()
    if not url:
        return ""
    if not token:
        return url
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme not in ("http", "https"):
        return url
    host = parsed.hostname or ""
    port = f":{parsed.port}" if parsed.port else ""
    safe_tok = urllib.parse.quote(token, safe="")
    netloc = f"x-access-token:{safe_tok}@{host}{port}"
    return urllib.parse.urlunparse((parsed.scheme, netloc, parsed.path, parsed.params, parsed.query, parsed.fragment))


def _sanitize_git_output(text: str, secret: str) -> str:
    out = (text or "").strip()
    if secret:
        out = out.replace(secret, "***")
        out = out.replace(urllib.parse.quote(secret, safe=""), "***")
    return out[:600]


def run_mirror_push(repo_id: int) -> tuple[bool, str]:
    with SessionLocal() as db:
        repo = db.query(GitRepo).filter(GitRepo.id == repo_id).first()
        if not repo or not repo.owner:
            return False, "Repository nicht gefunden."
        if not repo.mirror_url:
            return False, "Keine GitHub-Spiegelungs-URL hinterlegt."
        path = repo_disk_path(repo.owner.username, repo.slug)
        if not path.exists():
            return False, "Git-Repository-Verzeichnis existiert nicht."
        auth_url = _build_authenticated_mirror_url(repo.mirror_url, repo.mirror_token)
        env = os.environ.copy()
        env["GIT_TERMINAL_PROMPT"] = "0"
        proc = subprocess.run(
            ["git", "-C", str(path), "push", "--mirror", auth_url],
            capture_output=True,
            text=True,
            timeout=180,
            env=env,
        )
        now_str = dt.datetime.utcnow().strftime("%Y-%m-%d %H:%M:%S UTC")
        if proc.returncode == 0:
            msg = "✅ Push-Spiegelung zu GitHub erfolgreich."
            repo.mirror_last_sync = now_str
            repo.mirror_last_status = msg
            db.commit()
            return True, msg
        err = _sanitize_git_output(proc.stderr or proc.stdout or "Unbekannter Git-Fehler", repo.mirror_token)
        msg = f"❌ Push-Fehler: {err}"
        repo.mirror_last_sync = now_str
        repo.mirror_last_status = msg
        db.commit()
        return False, msg


def run_mirror_pull(repo_id: int) -> tuple[bool, str]:
    with SessionLocal() as db:
        repo = db.query(GitRepo).filter(GitRepo.id == repo_id).first()
        if not repo or not repo.owner:
            return False, "Repository nicht gefunden."
        if not repo.mirror_url:
            return False, "Keine GitHub-Spiegelungs-URL hinterlegt."
        path = repo_disk_path(repo.owner.username, repo.slug)
        if not path.exists():
            init_bare_repo(repo.owner.username, repo.slug, repo.default_branch)
        auth_url = _build_authenticated_mirror_url(repo.mirror_url, repo.mirror_token)
        env = os.environ.copy()
        env["GIT_TERMINAL_PROMPT"] = "0"
        proc = subprocess.run(
            ["git", "-C", str(path), "fetch", "--prune", auth_url, "+refs/heads/*:refs/heads/*", "+refs/tags/*:refs/tags/*"],
            capture_output=True,
            text=True,
            timeout=180,
            env=env,
        )
        now_str = dt.datetime.utcnow().strftime("%Y-%m-%d %H:%M:%S UTC")
        if proc.returncode == 0:
            msg = "✅ Pull-Spiegelung von GitHub erfolgreich."
            repo.mirror_last_sync = now_str
            repo.mirror_last_status = msg
            db.commit()
            return True, msg
        err = _sanitize_git_output(proc.stderr or proc.stdout or "Unbekannter Git-Fehler", repo.mirror_token)
        msg = f"❌ Pull-Fehler: {err}"
        repo.mirror_last_sync = now_str
        repo.mirror_last_status = msg
        db.commit()
        return False, msg


def git_list_branches(path: Path) -> list[str]:
    if not path.exists():
        return []
    proc = subprocess.run(
        ["git", "-C", str(path), "for-each-ref", "--format=%(refname:short)", "refs/heads"],
        capture_output=True,
        text=True,
    )
    if proc.returncode != 0:
        return []
    return [line.strip() for line in proc.stdout.splitlines() if line.strip()]


def git_list_tree(path: Path, ref: str, subpath: str = "") -> list[dict[str, str]]:
    if not path.exists():
        return []
    target = f"{ref}:{subpath}" if subpath else ref
    proc = subprocess.run(
        ["git", "-C", str(path), "ls-tree", "-l", target],
        capture_output=True,
        text=True,
    )
    if proc.returncode != 0:
        return []
    items: list[dict[str, str]] = []
    for line in proc.stdout.splitlines():
        parts = line.split("\t", 1)
        if len(parts) != 2:
            continue
        meta = parts[0].split()
        if len(meta) < 4:
            continue
        items.append({
            "mode": meta[0],
            "type": meta[1],  # tree | blob
            "sha": meta[2],
            "size": meta[3],
            "name": parts[1],
        })
    items.sort(key=lambda x: (0 if x["type"] == "tree" else 1, x["name"].lower()))
    return items


def git_read_blob(path: Path, ref: str, filepath: str) -> Optional[str]:
    if not path.exists():
        return None
    proc = subprocess.run(
        ["git", "-C", str(path), "show", f"{ref}:{filepath}"],
        capture_output=True,
    )
    if proc.returncode != 0:
        return None
    raw = proc.stdout
    if len(raw) > 512_000:
        return "(Datei ist größer als 500 KB und wird nicht inline angezeigt.)"
    if b"\x00" in raw[:4096]:
        return "(Binärdatei – Vorschau nicht verfügbar.)"
    return raw.decode("utf-8", errors="replace")


def git_list_commits(path: Path, ref: str, limit: int = 30) -> list[dict[str, str]]:
    if not path.exists():
        return []
    proc = subprocess.run(
        ["git", "-C", str(path), "log", ref, f"-n{limit}", "--pretty=format:%H%x1f%h%x1f%an%x1f%ar%x1f%s"],
        capture_output=True,
        text=True,
    )
    if proc.returncode != 0:
        return []
    commits: list[dict[str, str]] = []
    for line in proc.stdout.splitlines():
        cols = line.split("\x1f")
        if len(cols) >= 5:
            commits.append({
                "sha": cols[0],
                "short": cols[1],
                "author": cols[2],
                "date": cols[3],
                "subject": cols[4],
            })
    return commits


# ---------------------------------------------------------------------------
# Footer & License / Maintenance Integration
# ---------------------------------------------------------------------------
_FOOTER_CACHE: dict[str, Any] = {"ts": 0.0, "html": ""}


def fetch_suite_footer_html() -> str:
    now = time.time()
    if now - _FOOTER_CACHE["ts"] < 60 and _FOOTER_CACHE["html"]:
        return _FOOTER_CACHE["html"]
    fallback = (
        f'<footer class="sal-footer">Powered by <strong>SAL Suite v{html.escape(APP_VERSION)}</strong> · '
        f'<a href="https://github.com/xXSandro1994Xx/SAL-SUITE/" target="_blank" rel="noopener">GitHub (SAL-SUITE)</a> · '
        f'<a href="https://www.paypal.com/donate/?hosted_button_id=GWA378XM5ZQDY" target="_blank" rel="noopener" class="sal-donate-btn">❤️ Spenden (PayPal)</a></footer>'
    )
    try:
        r = httpx.get(f"{SUITE_INTERNAL_URL}/internal/license/footer", timeout=2.0)
        if r.status_code == 200:
            data = r.json()
            if data.get("footer_html"):
                _FOOTER_CACHE["ts"] = now
                _FOOTER_CACHE["html"] = data["footer_html"]
                return data["footer_html"]
    except Exception:
        pass
    _FOOTER_CACHE["ts"] = now
    _FOOTER_CACHE["html"] = fallback
    return fallback


# ---------------------------------------------------------------------------
# HTML Layout (Modern SAL Suite Design + Dark Profile Menu + SAL Chat Tab)
# ---------------------------------------------------------------------------
def render_page(
    request: Request,
    title: str,
    body_html: str,
    user: Optional[GitUser],
    active_nav: str = "repos",
    flash: str = "",
    flash_type: str = "ok",
) -> HTMLResponse:
    suite_url = get_suite_public_base(request)
    chat_url = get_chat_url(request)
    backend_url = get_backend_url(request)
    artist_url = get_artist_url(request)
    footer_html = fetch_suite_footer_html()

    if user:
        initial = html.escape((user.display_name or user.username or "U")[0].upper())
        uname = html.escape(user.username)
        role_badge = "Admin" if user.role == "admin" else "Benutzer"
        admin_link = (
            f'<a href="{u(request, "/admin")}">🛡️ Git-Admin & Benutzer</a>'
            if user.role == "admin"
            else ""
        )
        backend_link = (
            f'<a href="{html.escape(backend_url)}" target="_blank">⚙️ SAL Backend</a>'
            if user.role == "admin"
            else ""
        )
        profile_html = f"""
        <div class="sal-profile-wrap">
          <button type="button" class="sal-profile-pill" onclick="toggleSalProfileMenu(event)">
            <span class="sal-avatar">{initial}</span>
            <span>{uname}</span>
            <span style="opacity:.7">▾</span>
          </button>
          <div id="salProfileMenu" class="sal-profile-dropdown">
            <div class="sal-pd-head">
              <div class="sal-pd-name">{html.escape(user.display_name or user.username)}</div>
              <div class="sal-pd-sub">🐙 SAL GitHub · {role_badge}</div>
            </div>
            <div class="sal-pd-group">
              <a href="{u(request, '/')}">📚 Meine Repositories</a>
              <a href="{u(request, '/settings/token')}">🔑 Git-Token & Einstellungen</a>
              {admin_link}
            </div>
            <div class="sal-pd-label">SAL SUITE PLATTFORMEN</div>
            <div class="sal-pd-group">
              <a href="{html.escape(suite_url)}/sso" target="_blank">🏠 SAL SSO Portal</a>
              {backend_link}
              <a href="{html.escape(artist_url)}" target="_blank">🎤 SAL Artist</a>
              <a href="{html.escape(chat_url)}" target="_blank">💬 SAL Chat</a>
            </div>
            <div class="sal-pd-foot">
              <a href="{u(request, '/logout')}" class="sal-pd-logout">⏻ Abmelden</a>
            </div>
          </div>
        </div>
        """
    else:
        profile_html = f"""
        <div style="display:flex;gap:8px;align-items:center;">
          <a class="btn btn-primary" href="{u(request, '/sso/start')}">🔐 Mit SAL SSO anmelden</a>
          <a class="btn btn-ghost" href="{u(request, '/login')}">Lokaler Login</a>
        </div>
        """

    nav_admin = (
        f'<a class="nav-link {"active" if active_nav == "admin" else ""}" href="{u(request, "/admin")}">🛡️ Verwaltung</a>'
        if user and user.role == "admin"
        else ""
    )
    nav_token = (
        f'<a class="nav-link {"active" if active_nav == "token" else ""}" href="{u(request, "/settings/token")}">🔑 Git-Token</a>'
        if user
        else ""
    )

    flash_block = ""
    if flash:
        cls = "alert-ok" if flash_type == "ok" else "alert-err"
        flash_block = f'<div class="alert {cls}">{html.escape(flash)}</div>'

    page = f"""<!doctype html>
<html lang="de">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width,initial-scale=1">
  <title>{html.escape(title)} · SAL GitHub</title>
  <style>
    :root {{
      --bg:#f4f6fb; --card:#ffffff; --text:#0f172a; --muted:#64748b;
      --border:#e2e8f0; --primary:#2563eb; --primary-h:#1d4ed8;
      --ok:#16a34a; --err:#dc2626; --dark:#0f172a;
    }}
    * {{ box-sizing:border-box; }}
    body {{ margin:0; font-family:Inter,system-ui,-apple-system,Segoe UI,Roboto,sans-serif; background:var(--bg); color:var(--text); min-height:100vh; display:flex; flex-direction:column; }}
    a {{ color:var(--primary); text-decoration:none; }}
    a:hover {{ text-decoration:underline; }}
    .topbar {{ background:#0f172a; color:#f8fafc; padding:0 24px; height:60px; display:flex; align-items:center; justify-content:space-between; gap:16px; position:sticky; top:0; z-index:40; box-shadow:0 2px 10px rgba(15,23,42,.18); }}
    .brand {{ display:flex; align-items:center; gap:10px; font-weight:700; font-size:17px; color:#fff; }}
    .brand:hover {{ text-decoration:none; }}
    .nav {{ display:flex; align-items:center; gap:8px; }}
    .nav-link {{ color:#cbd5e1; padding:8px 12px; border-radius:8px; font-size:14px; font-weight:500; }}
    .nav-link:hover, .nav-link.active {{ background:rgba(255,255,255,.12); color:#fff; text-decoration:none; }}
    .container {{ max-width:1180px; width:100%; margin:24px auto; padding:0 20px; flex:1; }}
    .card {{ background:var(--card); border:1px solid var(--border); border-radius:14px; padding:20px; box-shadow:0 1px 3px rgba(15,23,42,.04); margin-bottom:18px; }}
    .card-head {{ display:flex; align-items:center; justify-content:space-between; gap:12px; flex-wrap:wrap; margin-bottom:14px; }}
    h1,h2,h3 {{ margin:0 0 8px 0; }}
    .muted {{ color:var(--muted); font-size:13px; }}
    .btn {{ display:inline-flex; align-items:center; gap:6px; padding:8px 14px; border-radius:9px; border:1px solid var(--border); background:#fff; color:var(--text); font-size:13px; font-weight:600; cursor:pointer; text-decoration:none; }}
    .btn:hover {{ background:#f8fafc; text-decoration:none; }}
    .btn-primary {{ background:var(--primary); border-color:var(--primary); color:#fff; }}
    .btn-primary:hover {{ background:var(--primary-h); color:#fff; }}
    .btn-danger {{ background:#ef4444; border-color:#ef4444; color:#fff; }}
    .btn-danger:hover {{ background:#dc2626; color:#fff; }}
    .btn-ghost {{ background:rgba(255,255,255,.1); border-color:rgba(255,255,255,.22); color:#fff; }}
    .btn-ghost:hover {{ background:rgba(255,255,255,.2); color:#fff; }}
    .badge {{ display:inline-block; padding:2px 9px; border-radius:999px; font-size:12px; font-weight:600; background:#e2e8f0; color:#334155; }}
    .badge-priv {{ background:#fef3c7; color:#92400e; }}
    .badge-pub {{ background:#dcfce7; color:#166534; }}
    .badge-mir {{ background:#dbeafe; color:#1e40af; }}
    input[type=text], input[type=password], input[type=email], input[type=url], select, textarea {{
      width:100%; padding:9px 12px; border:1px solid var(--border); border-radius:9px; font-size:14px; font-family:inherit; background:#fff; color:var(--text);
    }}
    label {{ display:block; font-size:13px; font-weight:600; margin-bottom:5px; color:#334155; }}
    .grid-2 {{ display:grid; grid-template-columns:repeat(auto-fit,minmax(260px,1fr)); gap:14px; }}
    table {{ width:100%; border-collapse:collapse; font-size:14px; }}
    th, td {{ padding:10px 12px; border-bottom:1px solid var(--border); text-align:left; vertical-align:middle; }}
    th {{ font-size:12px; text-transform:uppercase; color:var(--muted); letter-spacing:.03em; }}
    tr:last-child td {{ border-bottom:none; }}
    pre.code-view {{ background:#0f172a; color:#e2e8f0; padding:16px; border-radius:10px; overflow:auto; font-size:13px; line-height:1.5; margin:0; }}
    .tabs {{ display:flex; gap:6px; border-bottom:1px solid var(--border); margin-bottom:16px; flex-wrap:wrap; }}
    .tab {{ padding:9px 14px; font-size:14px; font-weight:600; color:var(--muted); border-bottom:2px solid transparent; }}
    .tab.active {{ color:var(--primary); border-bottom-color:var(--primary); }}
    .alert {{ padding:12px 16px; border-radius:10px; margin-bottom:16px; font-size:14px; font-weight:500; }}
    .alert-ok {{ background:#dcfce7; color:#166534; border:1px solid #86efac; }}
    .alert-err {{ background:#fee2e2; color:#991b1b; border:1px solid #fca5a5; }}
    .clone-box {{ display:flex; gap:8px; align-items:center; background:#f8fafc; border:1px solid var(--border); padding:8px 12px; border-radius:10px; font-family:monospace; font-size:13px; }}
    /* Dark Profile Dropdown */
    .sal-profile-wrap {{ position:relative; }}
    .sal-profile-pill {{ display:flex; align-items:center; gap:8px; background:rgba(255,255,255,.1); border:1px solid rgba(255,255,255,.18); color:#fff; padding:5px 12px 5px 6px; border-radius:999px; cursor:pointer; font-size:13px; font-weight:600; }}
    .sal-avatar {{ width:26px; height:26px; border-radius:50%; background:linear-gradient(135deg,#3b82f6,#8b5cf6); display:inline-flex; align-items:center; justify-content:center; font-weight:700; font-size:12px; color:#fff; }}
    .sal-profile-dropdown {{ display:none; position:absolute; right:0; top:44px; width:260px; background:#0f172a; border:1px solid #334155; border-radius:14px; box-shadow:0 16px 40px rgba(0,0,0,.45); color:#f8fafc; overflow:hidden; z-index:90; }}
    .sal-profile-dropdown.open {{ display:block; }}
    .sal-pd-head {{ padding:14px 16px; border-bottom:1px solid #1e293b; }}
    .sal-pd-name {{ font-weight:700; font-size:15px; }}
    .sal-pd-sub {{ font-size:12px; color:#94a3b8; margin-top:2px; }}
    .sal-pd-label {{ font-size:11px; font-weight:700; color:#64748b; padding:10px 16px 4px; letter-spacing:.06em; }}
    .sal-pd-group a {{ display:block; padding:9px 16px; color:#e2e8f0; font-size:13px; font-weight:500; }}
    .sal-pd-group a:hover {{ background:#1e293b; text-decoration:none; }}
    .sal-pd-foot {{ border-top:1px solid #1e293b; padding:6px 0; }}
    .sal-pd-logout {{ display:block; padding:9px 16px; color:#f87171 !important; font-size:13px; font-weight:600; }}
    .sal-pd-logout:hover {{ background:rgba(239,68,68,.12); text-decoration:none; }}
    /* Footer */
    .sal-footer {{ text-align:center; padding:18px 16px; color:var(--muted); font-size:13px; border-top:1px solid var(--border); background:#fff; margin-top:32px; display:flex; align-items:center; justify-content:center; gap:14px; flex-wrap:wrap; }}
    .sal-donate-btn {{ background:#0070ba; color:#fff !important; padding:5px 12px; border-radius:999px; font-weight:600; font-size:12px; }}
    /* Right-edge SAL Chat Drawer */
    .sal-chat-tab {{ position:fixed; right:0; top:50%; transform:translateY(-50%); background:#0f172a; color:#fff; border:1px solid #334155; border-right:none; border-radius:12px 0 0 12px; padding:12px 10px; cursor:pointer; z-index:80; font-size:13px; font-weight:700; writing-mode:vertical-rl; box-shadow:-4px 0 16px rgba(15,23,42,.2); }}
    .sal-chat-drawer {{ position:fixed; right:-420px; top:60px; bottom:0; width:400px; max-width:95vw; background:#0f172a; border-left:1px solid #334155; z-index:85; transition:right .25s ease; display:flex; flex-direction:column; box-shadow:-8px 0 30px rgba(0,0,0,.35); }}
    .sal-chat-drawer.open {{ right:0; }}
    .sal-chat-head {{ padding:10px 14px; color:#fff; display:flex; align-items:center; justify-content:space-between; border-bottom:1px solid #1e293b; font-weight:700; font-size:14px; }}
    .sal-chat-drawer iframe {{ flex:1; border:none; width:100%; background:#0f172a; }}
  </style>
</head>
<body>
  <header class="topbar">
    <div style="display:flex;align-items:center;gap:18px;">
      <a class="brand" href="{u(request, '/')}">🐙 SAL GitHub <span style="font-size:11px;opacity:.65;font-weight:500;">v{html.escape(APP_VERSION)}</span></a>
      <nav class="nav">
        <a class="nav-link {'active' if active_nav == 'repos' else ''}" href="{u(request, '/')}">📚 Repositories</a>
        {nav_token}
        {nav_admin}
      </nav>
    </div>
    {profile_html}
  </header>

  <main class="container">
    {flash_block}
    {body_html}
  </main>

  {footer_html}

  <button type="button" class="sal-chat-tab" onclick="toggleSalChatDrawer()">💬 SAL Chat</button>
  <aside id="salChatDrawer" class="sal-chat-drawer" data-src="{html.escape(chat_url)}">
    <div class="sal-chat-head">
      <span>💬 SAL Chat</span>
      <button type="button" class="btn btn-ghost" style="padding:3px 9px;" onclick="toggleSalChatDrawer()">✕</button>
    </div>
    <iframe id="salChatFrame" src="about:blank"></iframe>
  </aside>

  <script>
    function toggleSalProfileMenu(ev) {{
      ev.stopPropagation();
      var el = document.getElementById('salProfileMenu');
      if (el) el.classList.toggle('open');
    }}
    document.addEventListener('click', function() {{
      var el = document.getElementById('salProfileMenu');
      if (el) el.classList.remove('open');
    }});
    function toggleSalChatDrawer() {{
      var d = document.getElementById('salChatDrawer');
      var f = document.getElementById('salChatFrame');
      if (!d) return;
      d.classList.toggle('open');
      if (d.classList.contains('open') && f && f.src === 'about:blank') {{
        f.src = d.getAttribute('data-src');
      }}
    }}
    function copyCloneUrl(id) {{
      var el = document.getElementById(id);
      if (!el) return;
      navigator.clipboard.writeText(el.textContent.trim());
    }}
  </script>
</body>
</html>"""
    return HTMLResponse(page)


# ---------------------------------------------------------------------------
# FastAPI App & Lifecycle
# ---------------------------------------------------------------------------
app = FastAPI(title=APP_TITLE, version=APP_VERSION)


@app.on_event("startup")
def on_startup() -> None:
    init_db()


@app.get("/health")
def health() -> JSONResponse:
    db_ok = True
    try:
        with SessionLocal() as db:
            db.query(GitUser.id).limit(1).all()
    except Exception:
        db_ok = False
    return JSONResponse({
        "status": "ok" if db_ok else "degraded",
        "service": "sal-git",
        "version": APP_VERSION,
        "db": db_ok,
    })


# ---------------------------------------------------------------------------
# SAL SSO & Local Login
# ---------------------------------------------------------------------------
@app.get("/sso/start")
def sso_start(request: Request, next: str = "/"):
    suite_base = get_suite_public_base(request)
    pub_base = get_public_base(request)
    callback = f"{pub_base}/sso/callback?next={urllib.parse.quote(next or '/')}"
    target = f"{suite_base}/agency/git-login?next={urllib.parse.quote(callback)}"
    return RedirectResponse(target, status_code=302)


@app.get("/sso/callback")
def sso_callback(request: Request, token: str = "", next: str = "/"):
    if not token:
        return RedirectResponse(u(request, "/login?err=Kein+SSO-Token+erhalten"), status_code=302)
    try:
        payload = jwt.decode(token, SSO_SECRET, algorithms=["HS256"], audience="sal-git")
    except Exception:
        return RedirectResponse(u(request, "/login?err=Ungültiges+oder+abgelaufenes+SSO-Token"), status_code=302)

    username = slugify(str(payload.get("username") or payload.get("preferred_username") or f"user-{payload.get('sub', '1')}"))
    email = str(payload.get("email") or "")
    display_name = str(payload.get("display_name") or payload.get("username") or username)
    raw_role = str(payload.get("role") or "user").lower()
    role = "admin" if raw_role in ("admin", "superadmin", "owner") else "user"
    sso_sub = str(payload.get("sub") or "")

    with SessionLocal() as db:
        user = None
        if sso_sub:
            user = db.query(GitUser).filter(GitUser.sso_sub == sso_sub).first()
        if not user:
            user = db.query(GitUser).filter(GitUser.username == username).first()
        if not user:
            user = GitUser(
                username=username,
                display_name=display_name,
                email=email,
                password_hash=hash_password(secrets.token_urlsafe(24)),
                role=role,
                status="active",
                api_token=secrets.token_hex(24),
                sso_sub=sso_sub,
            )
            db.add(user)
            db.commit()
            db.refresh(user)
        else:
            if email and not user.email:
                user.email = email
            if sso_sub and not user.sso_sub:
                user.sso_sub = sso_sub
            if role == "admin" and user.role != "admin":
                user.role = "admin"
            if not user.api_token:
                user.api_token = secrets.token_hex(24)
            db.commit()

        if user.status != "active":
            return RedirectResponse(u(request, "/login?err=Account+ist+gesperrt+oder+pausiert"), status_code=302)

        sess_tok = make_session_token(user)

    dest = next if next.startswith("/") else "/"
    resp = RedirectResponse(u(request, dest), status_code=302)
    resp.set_cookie(SESSION_COOKIE, sess_tok, httponly=True, samesite="lax", max_age=7 * 86400, path="/")
    return resp


@app.get("/login", response_class=HTMLResponse)
def login_page(request: Request, err: str = ""):
    body = f"""
    <div class="card" style="max-width:460px;margin:40px auto;">
      <h2>🐙 Anmelden bei SAL GitHub</h2>
      <p class="muted" style="margin-bottom:16px;">Nutze dein zentrales SAL SSO Konto oder melde dich lokal an.</p>
      <a class="btn btn-primary" style="width:100%;justify-content:center;padding:11px;" href="{u(request, '/sso/start')}">🔐 Mit SAL SSO anmelden (Empfohlen)</a>
      <hr style="border:none;border-top:1px solid var(--border);margin:20px 0;">
      <form method="post" action="{u(request, '/login')}">
        <div style="margin-bottom:12px;">
          <label>Benutzername</label>
          <input type="text" name="username" required autofocus>
        </div>
        <div style="margin-bottom:16px;">
          <label>Passwort</label>
          <input type="password" name="password" required>
        </div>
        <button class="btn" type="submit" style="width:100%;justify-content:center;">Lokal anmelden</button>
      </form>
    </div>
    """
    return render_page(request, "Anmelden", body, None, flash=err, flash_type="err" if err else "ok")


@app.post("/login")
def login_submit(request: Request, username: str = Form(...), password: str = Form(...)):
    with SessionLocal() as db:
        user = db.query(GitUser).filter(GitUser.username == username.strip()).first()
        if not user or user.status != "active" or not verify_password(password, user.password_hash):
            return RedirectResponse(u(request, "/login?err=Ungültige+Zugangsdaten"), status_code=302)
        tok = make_session_token(user)
    resp = RedirectResponse(u(request, "/"), status_code=302)
    resp.set_cookie(SESSION_COOKIE, tok, httponly=True, samesite="lax", max_age=7 * 86400, path="/")
    return resp


@app.get("/logout")
def logout(request: Request):
    resp = RedirectResponse(u(request, "/login"), status_code=302)
    resp.delete_cookie(SESSION_COOKIE, path="/")
    return resp


# ---------------------------------------------------------------------------
# Main Dashboard: Repositories List & Creation
# ---------------------------------------------------------------------------
@app.get("/", response_class=HTMLResponse)
def index(request: Request, q: str = "", msg: str = "", err: str = ""):
    with SessionLocal() as db:
        user = get_current_user(request, db)
        query = db.query(GitRepo).join(GitUser)
        if not user:
            query = query.filter(GitRepo.is_private.is_(False))
        elif user.role != "admin":
            query = query.filter((GitRepo.is_private.is_(False)) | (GitRepo.owner_id == user.id))
        if q.strip():
            like = f"%{q.strip()}%"
            query = query.filter((GitRepo.name.ilike(like)) | (GitRepo.description.ilike(like)))
        repos = query.order_by(GitRepo.created_at.desc()).all()

        rows_html = []
        for r in repos:
            owner_name = r.owner.username if r.owner else "unknown"
            vis_badge = '<span class="badge badge-priv">🔒 Privat</span>' if r.is_private else '<span class="badge badge-pub">🌐 Öffentlich</span>'
            mir_badge = '<span class="badge badge-mir">🔄 GitHub-Spiegel</span>' if r.mirror_url else ""
            rows_html.append(f"""
            <tr data-search="{html.escape((owner_name + ' ' + r.name + ' ' + r.description).lower())}">
              <td>
                <a href="{u(request, f'/{owner_name}/{r.slug}')}" style="font-weight:700;font-size:15px;">{html.escape(owner_name)} / {html.escape(r.name)}</a>
                <div class="muted">{html.escape(r.description or 'Keine Beschreibung')}</div>
              </td>
              <td>{vis_badge} {mir_badge}</td>
              <td class="muted">{html.escape(r.mirror_last_sync or '—')}</td>
              <td style="text-align:right;">
                <a class="btn" href="{u(request, f'/{owner_name}/{r.slug}')}">Öffnen →</a>
              </td>
            </tr>
            """)

        create_card = ""
        if user:
            create_card = f"""
            <div class="card">
              <div class="card-head">
                <h3>➕ Neues Repository erstellen</h3>
                <span class="muted">Optional direkt mit GitHub.com-Spiegelung verknüpfen</span>
              </div>
              <form method="post" action="{u(request, '/repos/create')}">
                <div class="grid-2" style="margin-bottom:12px;">
                  <div>
                    <label>Repository-Name</label>
                    <input type="text" name="name" placeholder="z. B. SAL-SUITE" required>
                  </div>
                  <div>
                    <label>Sichtbarkeit</label>
                    <select name="is_private">
                      <option value="0">🌐 Öffentlich (lesbar ohne Login)</option>
                      <option value="1">🔒 Privat (nur Besitzer & Admins)</option>
                    </select>
                  </div>
                </div>
                <div style="margin-bottom:12px;">
                  <label>Beschreibung</label>
                  <input type="text" name="description" placeholder="Kurze Beschreibung des Projekts">
                </div>
                <div class="grid-2" style="margin-bottom:12px;">
                  <div>
                    <label>GitHub-Spiegelungs-URL (optional)</label>
                    <input type="url" name="mirror_url" placeholder="https://github.com/benutzer/repo.git">
                  </div>
                  <div>
                    <label>GitHub Personal Access Token (optional)</label>
                    <input type="password" name="mirror_token" placeholder="ghp_... (wird sicher gespeichert)">
                  </div>
                </div>
                <div style="display:flex;align-items:center;justify-content:space-between;flex-wrap:wrap;gap:12px;">
                  <label style="display:flex;align-items:center;gap:8px;margin:0;cursor:pointer;">
                    <input type="checkbox" name="mirror_auto_push" value="1"> Automatisch nach jedem Git-Push zu GitHub spiegeln
                  </label>
                  <button class="btn btn-primary" type="submit">Repository anlegen</button>
                </div>
              </form>
            </div>
            """

        table_body = "".join(rows_html) or '<tr><td colspan="4" class="muted" style="text-align:center;padding:26px;">Noch keine Repositories vorhanden.</td></tr>'
        body = f"""
        {create_card}
        <div class="card">
          <div class="card-head">
            <div>
              <h2>📚 Repositories ({len(repos)})</h2>
              <div class="muted">Eigener Git-Server mit HTTPS Smart-HTTP & GitHub-Spiegelung</div>
            </div>
            <div style="min-width:260px;">
              <input type="text" id="repoFilter" placeholder="🔍 Repositories live filtern..." value="{html.escape(q)}" oninput="filterRepos(this.value)">
            </div>
          </div>
          <table>
            <thead>
              <tr><th>Repository</th><th>Status</th><th>Letzter GitHub-Sync</th><th></th></tr>
            </thead>
            <tbody id="repoTableBody">{table_body}</tbody>
          </table>
        </div>
        <script>
          function filterRepos(val) {{
            var q = (val || '').toLowerCase();
            document.querySelectorAll('#repoTableBody tr[data-search]').forEach(function(tr) {{
              tr.style.display = tr.getAttribute('data-search').indexOf(q) !== -1 ? '' : 'none';
            }});
          }}
        </script>
        """
        return render_page(request, "Repositories", body, user, active_nav="repos", flash=err or msg, flash_type="err" if err else "ok")


@app.post("/repos/create")
def create_repo(
    request: Request,
    name: str = Form(...),
    description: str = Form(""),
    is_private: str = Form("0"),
    mirror_url: str = Form(""),
    mirror_token: str = Form(""),
    mirror_auto_push: str = Form("0"),
):
    with SessionLocal() as db:
        user = get_current_user(request, db)
        if not user:
            return RedirectResponse(u(request, "/login"), status_code=302)
        slug = slugify(name)
        exists = db.query(GitRepo).filter(GitRepo.owner_id == user.id, GitRepo.slug == slug).first()
        if exists:
            return RedirectResponse(u(request, f"/?err=Repository+'{slug}'+existiert+bereits"), status_code=302)
        repo = GitRepo(
            owner_id=user.id,
            name=name.strip(),
            slug=slug,
            description=description.strip(),
            is_private=(is_private == "1"),
            default_branch="main",
            mirror_url=mirror_url.strip(),
            mirror_token=mirror_token.strip(),
            mirror_auto_push=(mirror_auto_push == "1"),
        )
        db.add(repo)
        db.commit()
        init_bare_repo(user.username, slug, "main", readme_title=repo.name)
        return RedirectResponse(u(request, f"/{user.username}/{slug}?msg=Repository+erfolgreich+erstellt"), status_code=302)


# ---------------------------------------------------------------------------
# User Token & Settings
# ---------------------------------------------------------------------------
@app.get("/settings/token", response_class=HTMLResponse)
def user_token_page(request: Request, msg: str = ""):
    with SessionLocal() as db:
        user = get_current_user(request, db)
        if not user:
            return RedirectResponse(u(request, "/login"), status_code=302)
        if not user.api_token:
            user.api_token = secrets.token_hex(24)
            db.commit()
        pub_base = get_public_base(request)
        body = f"""
        <div class="card">
          <h2>🔑 Persönliches Git-Token & Zugangsdaten</h2>
          <p class="muted" style="margin-bottom:16px;">Verwende dieses Token als Passwort für <code>git clone</code>, <code>git pull</code> und <code>git push</code> über HTTPS (besonders praktisch bei SSO-Accounts).</p>
          <div style="margin-bottom:14px;">
            <label>Dein Git-Benutzername</label>
            <div class="clone-box"><span>{html.escape(user.username)}</span></div>
          </div>
          <div style="margin-bottom:14px;">
            <label>Persönliches Access-Token</label>
            <div class="clone-box">
              <span id="gitTokVal" style="flex:1;word-break:break-all;">{html.escape(user.api_token)}</span>
              <button type="button" class="btn" onclick="copyCloneUrl('gitTokVal')">📋 Kopieren</button>
            </div>
          </div>
          <div style="margin-bottom:18px;">
            <label>Beispiel für git clone mit Token</label>
            <pre class="code-view">git clone {html.escape(pub_base.replace('://', f'://{user.username}:DEIN_TOKEN@'))}/{html.escape(user.username)}/mein-repo.git</pre>
          </div>
          <form method="post" action="{u(request, '/settings/token/rotate')}">
            <button class="btn btn-danger" type="submit" onclick="return confirm('Neues Token generieren? Das alte Token wird ungültig.');">🔄 Neues Token generieren</button>
          </form>
        </div>
        """
        return render_page(request, "Git-Token", body, user, active_nav="token", flash=msg)


@app.post("/settings/token/rotate")
def user_token_rotate(request: Request):
    with SessionLocal() as db:
        user = get_current_user(request, db)
        if not user:
            return RedirectResponse(u(request, "/login"), status_code=302)
        user.api_token = secrets.token_hex(24)
        db.commit()
    return RedirectResponse(u(request, "/settings/token?msg=Neues+Git-Token+wurde+erstellt"), status_code=302)


# ---------------------------------------------------------------------------
# Own Admin Interface (/admin)
# ---------------------------------------------------------------------------
@app.get("/admin", response_class=HTMLResponse)
def admin_dashboard(request: Request, msg: str = "", err: str = ""):
    with SessionLocal() as db:
        user = get_current_user(request, db)
        if not user or user.role != "admin":
            return RedirectResponse(u(request, "/login?err=Admin-Rechte+erforderlich"), status_code=302)

        users = db.query(GitUser).order_by(GitUser.id.asc()).all()
        repos = db.query(GitRepo).join(GitUser).order_by(GitRepo.created_at.desc()).all()

        user_rows = []
        for usr in users:
            st_badge = '<span class="badge badge-pub">Aktiv</span>' if usr.status == "active" else f'<span class="badge badge-priv">{html.escape(usr.status)}</span>'
            user_rows.append(f"""
            <tr>
              <td><strong>{html.escape(usr.username)}</strong><div class="muted">{html.escape(usr.email or 'keine E-Mail')}</div></td>
              <td><span class="badge">{html.escape(usr.role)}</span></td>
              <td>{st_badge}</td>
              <td>{len(usr.repos)}</td>
              <td style="text-align:right;white-space:nowrap;">
                <form method="post" action="{u(request, f'/admin/users/{usr.id}/toggle')}" style="display:inline;">
                  <button class="btn" type="submit">{'⏸️ Pausieren' if usr.status == 'active' else '▶️ Aktivieren'}</button>
                </form>
                <form method="post" action="{u(request, f'/admin/users/{usr.id}/role')}" style="display:inline;">
                  <button class="btn" type="submit">{'⬇️ User' if usr.role == 'admin' else '⬆️ Admin'}</button>
                </form>
              </td>
            </tr>
            """)

        repo_rows = []
        for r in repos:
            oname = r.owner.username if r.owner else "?"
            repo_rows.append(f"""
            <tr>
              <td><a href="{u(request, f'/{oname}/{r.slug}')}"><strong>{html.escape(oname)}/{html.escape(r.name)}</strong></a></td>
              <td>{'🔒 Privat' if r.is_private else '🌐 Öffentlich'}</td>
              <td class="muted">{html.escape(r.mirror_url or '—')}</td>
              <td style="text-align:right;">
                <a class="btn" href="{u(request, f'/{oname}/{r.slug}/settings')}">⚙️ Einstellungen</a>
              </td>
            </tr>
            """)

        body = f"""
        <div class="card">
          <div class="card-head">
            <div>
              <h2>🛡️ SAL GitHub Administration</h2>
              <div class="muted">Eigene Benutzer- & Repository-Verwaltung (zusätzlich zentral über SAL Backend steuerbar)</div>
            </div>
            <a class="btn btn-primary" href="{html.escape(get_backend_url(request))}" target="_blank">⚙️ Zentrales SAL Backend öffnen</a>
          </div>
          <div class="grid-2">
            <div class="card" style="margin:0;background:#f8fafc;">
              <div class="muted">Benutzer gesamt</div>
              <div style="font-size:28px;font-weight:800;">{len(users)}</div>
            </div>
            <div class="card" style="margin:0;background:#f8fafc;">
              <div class="muted">Repositories gesamt</div>
              <div style="font-size:28px;font-weight:800;">{len(repos)}</div>
            </div>
          </div>
        </div>

        <div class="card">
          <h3>➕ Neuen Git-Benutzer anlegen</h3>
          <form method="post" action="{u(request, '/admin/users/create')}" style="margin-top:12px;">
            <div class="grid-2" style="margin-bottom:12px;">
              <div><label>Benutzername</label><input type="text" name="username" required></div>
              <div><label>E-Mail</label><input type="email" name="email" placeholder="name@domain.de"></div>
              <div><label>Passwort</label><input type="password" name="password" required></div>
              <div>
                <label>Rolle</label>
                <select name="role"><option value="user">Benutzer</option><option value="admin">Administrator</option></select>
              </div>
            </div>
            <button class="btn btn-primary" type="submit">Benutzer erstellen</button>
          </form>
        </div>

        <div class="card">
          <h3>👥 Benutzer ({len(users)})</h3>
          <table>
            <thead><tr><th>Benutzer</th><th>Rolle</th><th>Status</th><th>Repos</th><th></th></tr></thead>
            <tbody>{"".join(user_rows)}</tbody>
          </table>
        </div>

        <div class="card">
          <h3>📚 Alle Repositories ({len(repos)})</h3>
          <table>
            <thead><tr><th>Repository</th><th>Sichtbarkeit</th><th>GitHub-Spiegel</th><th></th></tr></thead>
            <tbody>{"".join(repo_rows) or '<tr><td colspan="4" class="muted">Keine Repositories vorhanden.</td></tr>'}</tbody>
          </table>
        </div>
        """
        return render_page(request, "Admin", body, user, active_nav="admin", flash=err or msg, flash_type="err" if err else "ok")


@app.post("/admin/users/create")
def admin_create_user(
    request: Request,
    username: str = Form(...),
    email: str = Form(""),
    password: str = Form(...),
    role: str = Form("user"),
):
    with SessionLocal() as db:
        me = get_current_user(request, db)
        if not me or me.role != "admin":
            return RedirectResponse(u(request, "/login"), status_code=302)
        uname = slugify(username)
        if db.query(GitUser).filter(GitUser.username == uname).first():
            return RedirectResponse(u(request, f"/admin?err=Benutzer+'{uname}'+existiert+bereits"), status_code=302)
        usr = GitUser(
            username=uname,
            display_name=username.strip(),
            email=email.strip(),
            password_hash=hash_password(password),
            role="admin" if role == "admin" else "user",
            status="active",
            api_token=secrets.token_hex(24),
        )
        db.add(usr)
        db.commit()
    return RedirectResponse(u(request, "/admin?msg=Benutzer+erfolgreich+angelegt"), status_code=302)


@app.post("/admin/users/{user_id}/toggle")
def admin_toggle_user(request: Request, user_id: int):
    with SessionLocal() as db:
        me = get_current_user(request, db)
        if not me or me.role != "admin":
            return RedirectResponse(u(request, "/login"), status_code=302)
        usr = db.query(GitUser).filter(GitUser.id == user_id).first()
        if usr and usr.id != me.id:
            usr.status = "paused" if usr.status == "active" else "active"
            db.commit()
    return RedirectResponse(u(request, "/admin?msg=Benutzerstatus+aktualisiert"), status_code=302)


@app.post("/admin/users/{user_id}/role")
def admin_toggle_role(request: Request, user_id: int):
    with SessionLocal() as db:
        me = get_current_user(request, db)
        if not me or me.role != "admin":
            return RedirectResponse(u(request, "/login"), status_code=302)
        usr = db.query(GitUser).filter(GitUser.id == user_id).first()
        if usr and usr.id != me.id:
            usr.role = "user" if usr.role == "admin" else "admin"
            db.commit()
    return RedirectResponse(u(request, "/admin?msg=Benutzerrolle+aktualisiert"), status_code=302)


# ---------------------------------------------------------------------------
# Internal API for SAL Backend Central Management
# ---------------------------------------------------------------------------
@app.get("/internal/agency/overview")
def internal_overview(request: Request):
    if not verify_internal_admin(request):
        raise HTTPException(status_code=403, detail="Forbidden")
    with SessionLocal() as db:
        users = db.query(GitUser).order_by(GitUser.id.asc()).all()
        repos = db.query(GitRepo).all()
        return JSONResponse({
            "service": "sal-git",
            "version": APP_VERSION,
            "user_count": len(users),
            "repo_count": len(repos),
            "users": [
                {
                    "id": usr.id,
                    "username": usr.username,
                    "email": usr.email,
                    "role": usr.role,
                    "status": usr.status,
                    "platform": "SAL GitHub",
                }
                for usr in users
            ],
        })


@app.post("/internal/agency/users")
async def internal_create_user(request: Request):
    if not verify_internal_admin(request):
        raise HTTPException(status_code=403, detail="Forbidden")
    data = await request.json()
    uname = slugify(str(data.get("username") or ""))
    if not uname:
        raise HTTPException(status_code=400, detail="username required")
    with SessionLocal() as db:
        existing = db.query(GitUser).filter(GitUser.username == uname).first()
        if existing:
            return JSONResponse({"ok": True, "id": existing.id, "existed": True})
        usr = GitUser(
            username=uname,
            display_name=str(data.get("username") or uname),
            email=str(data.get("email") or ""),
            password_hash=hash_password(str(data.get("password") or secrets.token_urlsafe(16))),
            role="admin" if str(data.get("role") or "").lower() in ("admin", "superadmin") else "user",
            status="active",
            api_token=secrets.token_hex(24),
        )
        db.add(usr)
        db.commit()
        db.refresh(usr)
        return JSONResponse({"ok": True, "id": usr.id})


@app.post("/internal/agency/users/{user_id}")
async def internal_update_user(request: Request, user_id: int):
    if not verify_internal_admin(request):
        raise HTTPException(status_code=403, detail="Forbidden")
    data = await request.json()
    with SessionLocal() as db:
        usr = db.query(GitUser).filter(GitUser.id == user_id).first()
        if not usr:
            raise HTTPException(status_code=404, detail="User not found")
        if data.get("action") == "delete":
            db.delete(usr)
            db.commit()
            return JSONResponse({"ok": True, "deleted": True})
        if data.get("username"):
            usr.username = slugify(str(data["username"]))
        if "email" in data:
            usr.email = str(data["email"] or "")
        if data.get("role"):
            usr.role = "admin" if str(data["role"]).lower() in ("admin", "superadmin") else "user"
        if data.get("status") in ("active", "paused", "banned"):
            usr.status = str(data["status"])
        if data.get("password"):
            usr.password_hash = hash_password(str(data["password"]))
        db.commit()
        return JSONResponse({"ok": True})


# ---------------------------------------------------------------------------
# Git Smart-HTTP Protocol (git clone / pull / push)
# ---------------------------------------------------------------------------
@app.api_route("/{owner}/{repo_slug}.git/{git_path:path}", methods=["GET", "POST"])
@app.api_route("/{owner}/{repo_slug}.git", methods=["GET", "POST"])
async def git_smart_http(request: Request, owner: str, repo_slug: str, git_path: str = ""):
    with SessionLocal() as db:
        owner_u = db.query(GitUser).filter(GitUser.username == owner).first()
        if not owner_u:
            return PlainTextResponse("Repository not found", status_code=404)
        repo = db.query(GitRepo).filter(GitRepo.owner_id == owner_u.id, GitRepo.slug == repo_slug).first()
        if not repo:
            return PlainTextResponse("Repository not found", status_code=404)

        service = request.query_params.get("service", "")
        is_push = ("git-receive-pack" in git_path) or (service == "git-receive-pack")

        auth_user = authenticate_basic(request, db)
        if is_push or repo.is_private:
            if not auth_user:
                return Response(
                    content="Authentication required",
                    status_code=401,
                    headers={"WWW-Authenticate": 'Basic realm="SAL GitHub"'},
                )
            if is_push and auth_user.id != owner_u.id and auth_user.role != "admin":
                return PlainTextResponse("Forbidden: Nur Besitzer oder Admins dürfen pushen.", status_code=403)
            if repo.is_private and auth_user.id != owner_u.id and auth_user.role != "admin":
                return PlainTextResponse("Forbidden", status_code=403)

        repo_id = repo.id
        auto_push = bool(repo.mirror_auto_push and repo.mirror_url)
        disk_path = repo_disk_path(owner_u.username, repo.slug)
        if not disk_path.exists():
            init_bare_repo(owner_u.username, repo.slug, repo.default_branch)

    body_bytes = await request.body()
    env = os.environ.copy()
    env["GIT_PROJECT_ROOT"] = str(REPOS_ROOT)
    env["GIT_HTTP_EXPORT_ALL"] = "1"
    env["PATH_INFO"] = f"/{slugify(owner)}/{slugify(repo_slug)}.git/{git_path}".rstrip("/")
    env["REQUEST_METHOD"] = request.method
    env["QUERY_STRING"] = request.url.query
    env["CONTENT_TYPE"] = request.headers.get("content-type", "")
    env["CONTENT_LENGTH"] = str(len(body_bytes))
    env["REMOTE_USER"] = auth_user.username if auth_user else ""
    env["REMOTE_ADDR"] = request.client.host if request.client else "127.0.0.1"

    proc = subprocess.run(
        [GIT_HTTP_BACKEND],
        input=body_bytes,
        capture_output=True,
        env=env,
        timeout=300,
    )

    raw_out = proc.stdout
    sep = b"\r\n\r\n" if b"\r\n\r\n" in raw_out else b"\n\n"
    if sep in raw_out:
        hdr_raw, payload = raw_out.split(sep, 1)
    else:
        hdr_raw, payload = b"", raw_out

    status_code = 200
    resp_headers: dict[str, str] = {}
    for line in hdr_raw.decode("iso-8859-1", errors="ignore").splitlines():
        if ":" not in line:
            continue
        k, v = line.split(":", 1)
        k_low = k.strip().lower()
        v_val = v.strip()
        if k_low == "status":
            try:
                status_code = int(v_val.split()[0])
            except Exception:
                pass
        else:
            resp_headers[k.strip()] = v_val

    if is_push and request.method == "POST" and status_code == 200 and auto_push:
        threading.Thread(target=run_mirror_push, args=(repo_id,), daemon=True).start()

    return Response(content=payload, status_code=status_code, headers=resp_headers)


# ---------------------------------------------------------------------------
# Repository Views (Code, Blob, Commits, Issues, Mirror/Settings)
# ---------------------------------------------------------------------------
def _load_repo_for_view(request: Request, db: Session, owner: str, repo_slug: str):
    user = get_current_user(request, db)
    owner_u = db.query(GitUser).filter(GitUser.username == owner).first()
    if not owner_u:
        return user, None, False
    repo = db.query(GitRepo).filter(GitRepo.owner_id == owner_u.id, GitRepo.slug == repo_slug).first()
    if not repo:
        return user, None, False
    can_manage = bool(user and (user.id == owner_u.id or user.role == "admin"))
    if repo.is_private and not can_manage:
        return user, None, False
    return user, repo, can_manage


def _repo_header_html(request: Request, repo: GitRepo, can_manage: bool, active_tab: str) -> str:
    oname = repo.owner.username
    base_path = u(request, f"/{oname}/{repo.slug}")
    clone_url = f"{get_public_base(request)}/{oname}/{repo.slug}.git"
    vis = '<span class="badge badge-priv">🔒 Privat</span>' if repo.is_private else '<span class="badge badge-pub">🌐 Öffentlich</span>'
    mir = '<span class="badge badge-mir">🔄 GitHub-Spiegel aktiv</span>' if repo.mirror_url else ""
    settings_tab = f'<a class="tab {"active" if active_tab == "settings" else ""}" href="{base_path}/settings">🔄 GitHub-Spiegelung & Einstellungen</a>' if can_manage else ""
    return f"""
    <div class="card" style="padding-bottom:14px;">
      <div class="card-head">
        <div>
          <h2 style="display:flex;align-items:center;gap:10px;flex-wrap:wrap;">
            <span>🐙 {html.escape(oname)} / {html.escape(repo.name)}</span>
            {vis} {mir}
          </h2>
          <div class="muted">{html.escape(repo.description or 'Keine Beschreibung')}</div>
        </div>
        <div class="clone-box">
          <span id="repoCloneUrl">{html.escape(clone_url)}</span>
          <button type="button" class="btn" onclick="copyCloneUrl('repoCloneUrl')">📋 Clone-URL</button>
        </div>
      </div>
      <div class="tabs" style="margin-bottom:0;">
        <a class="tab {'active' if active_tab == 'code' else ''}" href="{base_path}">📁 Code</a>
        <a class="tab {'active' if active_tab == 'commits' else ''}" href="{base_path}/commits">🕒 Commits</a>
        <a class="tab {'active' if active_tab == 'issues' else ''}" href="{base_path}/issues">🐞 Issues</a>
        {settings_tab}
      </div>
    </div>
    """


@app.get("/{owner}/{repo_slug}", response_class=HTMLResponse)
@app.get("/{owner}/{repo_slug}/tree/{ref}/{subpath:path}", response_class=HTMLResponse)
def repo_code_view(request: Request, owner: str, repo_slug: str, ref: str = "", subpath: str = "", msg: str = "", err: str = ""):
    with SessionLocal() as db:
        user, repo, can_manage = _load_repo_for_view(request, db, owner, repo_slug)
        if not repo:
            return render_page(request, "Nicht gefunden", '<div class="card"><h2>404 – Repository nicht gefunden oder privat.</h2></div>', user)

        disk_path = repo_disk_path(repo.owner.username, repo.slug)
        branches = git_list_branches(disk_path)
        current_ref = ref or (repo.default_branch if repo.default_branch in branches else (branches[0] if branches else repo.default_branch))
        items = git_list_tree(disk_path, current_ref, subpath.strip("/")) if branches else []

        branch_opts = "".join(
            f'<option value="{html.escape(b)}" {"selected" if b == current_ref else ""}>{html.escape(b)}</option>'
            for b in (branches or [current_ref])
        )

        rows = []
        if subpath.strip("/"):
            parent = "/".join(subpath.strip("/").split("/")[:-1])
            up_url = u(request, f"/{owner}/{repo_slug}/tree/{current_ref}/{parent}") if parent else u(request, f"/{owner}/{repo_slug}")
            rows.append(f'<tr><td colspan="3"><a href="{up_url}">⬆️ ..</a></td></tr>')

        readme_content = ""
        for it in items:
            full_p = f"{subpath.strip('/')}/{it['name']}" if subpath.strip("/") else it["name"]
            if it["type"] == "tree":
                href = u(request, f"/{owner}/{repo_slug}/tree/{current_ref}/{full_p}")
                icon = "📁"
            else:
                href = u(request, f"/{owner}/{repo_slug}/blob/{current_ref}/{full_p}")
                icon = "📄"
                if it["name"].lower() == "readme.md" and not subpath.strip("/"):
                    readme_content = git_read_blob(disk_path, current_ref, full_p) or ""
            rows.append(f"""
            <tr>
              <td><a href="{href}">{icon} {html.escape(it['name'])}</a></td>
              <td class="muted">{html.escape(it['type'])}</td>
              <td class="muted" style="text-align:right;">{html.escape(it['size'])}</td>
            </tr>
            """)

        empty_hint = ""
        if not branches:
            clone_url = f"{get_public_base(request)}/{owner}/{repo_slug}.git"
            empty_hint = f"""
            <div style="padding:16px;">
              <p class="muted">Dieses Repository ist noch leer. Push deinen ersten Commit:</p>
              <pre class="code-view">git init -b main
git remote add origin {html.escape(clone_url)}
git add .
git commit -m "Initial commit"
git push -u origin main</pre>
            </div>
            """

        readme_card = ""
        if readme_content:
            readme_card = f"""
            <div class="card">
              <h3>📖 README.md</h3>
              <pre class="code-view" style="margin-top:10px;white-space:pre-wrap;">{html.escape(readme_content)}</pre>
            </div>
            """

        body = f"""
        {_repo_header_html(request, repo, can_manage, 'code')}
        <div class="card">
          <div class="card-head">
            <div style="display:flex;align-items:center;gap:10px;">
              <strong>Branch:</strong>
              <select style="width:auto;" onchange="location.href='{u(request, f'/{owner}/{repo_slug}/tree/')}' + this.value + '/'">{branch_opts}</select>
              <span class="muted">/{html.escape(subpath.strip('/'))}</span>
            </div>
          </div>
          {empty_hint if not branches else f'<table><thead><tr><th>Name</th><th>Typ</th><th style="text-align:right;">Größe</th></tr></thead><tbody>{"".join(rows)}</tbody></table>'}
        </div>
        {readme_card}
        """
        return render_page(request, f"{owner}/{repo.name}", body, user, flash=err or msg, flash_type="err" if err else "ok")


@app.get("/{owner}/{repo_slug}/blob/{ref}/{filepath:path}", response_class=HTMLResponse)
def repo_blob_view(request: Request, owner: str, repo_slug: str, ref: str, filepath: str):
    with SessionLocal() as db:
        user, repo, can_manage = _load_repo_for_view(request, db, owner, repo_slug)
        if not repo:
            return render_page(request, "Nicht gefunden", '<div class="card"><h2>404 – Nicht gefunden.</h2></div>', user)
        disk_path = repo_disk_path(repo.owner.username, repo.slug)
        content = git_read_blob(disk_path, ref, filepath)
        if content is None:
            return render_page(request, "Datei nicht gefunden", '<div class="card"><h2>Datei nicht gefunden.</h2></div>', user)
        body = f"""
        {_repo_header_html(request, repo, can_manage, 'code')}
        <div class="card">
          <div class="card-head">
            <strong>📄 {html.escape(filepath)} <span class="muted">({html.escape(ref)})</span></strong>
            <a class="btn" href="{u(request, f'/{owner}/{repo_slug}')}">← Zurück zum Code</a>
          </div>
          <pre class="code-view">{html.escape(content)}</pre>
        </div>
        """
        return render_page(request, f"{filepath} · {repo.name}", body, user)


@app.get("/{owner}/{repo_slug}/commits", response_class=HTMLResponse)
def repo_commits_view(request: Request, owner: str, repo_slug: str, ref: str = ""):
    with SessionLocal() as db:
        user, repo, can_manage = _load_repo_for_view(request, db, owner, repo_slug)
        if not repo:
            return render_page(request, "Nicht gefunden", '<div class="card"><h2>404 – Nicht gefunden.</h2></div>', user)
        disk_path = repo_disk_path(repo.owner.username, repo.slug)
        branches = git_list_branches(disk_path)
        current_ref = ref or (repo.default_branch if repo.default_branch in branches else (branches[0] if branches else repo.default_branch))
        commits = git_list_commits(disk_path, current_ref) if branches else []
        rows = "".join(
            f"<tr><td><code>{html.escape(c['short'])}</code></td><td><strong>{html.escape(c['subject'])}</strong></td><td class='muted'>{html.escape(c['author'])}</td><td class='muted'>{html.escape(c['date'])}</td></tr>"
            for c in commits
        ) or '<tr><td colspan="4" class="muted">Noch keine Commits vorhanden.</td></tr>'
        body = f"""
        {_repo_header_html(request, repo, can_manage, 'commits')}
        <div class="card">
          <h3>🕒 Letzte Commits ({html.escape(current_ref)})</h3>
          <table><thead><tr><th>Hash</th><th>Nachricht</th><th>Autor</th><th>Zeit</th></tr></thead><tbody>{rows}</tbody></table>
        </div>
        """
        return render_page(request, f"Commits · {repo.name}", body, user)


@app.get("/{owner}/{repo_slug}/issues", response_class=HTMLResponse)
def repo_issues_view(request: Request, owner: str, repo_slug: str, msg: str = ""):
    with SessionLocal() as db:
        user, repo, can_manage = _load_repo_for_view(request, db, owner, repo_slug)
        if not repo:
            return render_page(request, "Nicht gefunden", '<div class="card"><h2>404 – Nicht gefunden.</h2></div>', user)
        issues = db.query(GitIssue).filter(GitIssue.repo_id == repo.id).order_by(GitIssue.id.desc()).all()
        rows = []
        for iss in issues:
            badge = '<span class="badge badge-pub">Offen</span>' if iss.status == "open" else '<span class="badge">Geschlossen</span>'
            toggle_btn = ""
            if user and (can_manage or user.username == iss.author_username):
                toggle_btn = f'<form method="post" action="{u(request, f"/{owner}/{repo_slug}/issues/{iss.id}/toggle")}" style="display:inline;"><button class="btn" type="submit">{"Schließen" if iss.status == "open" else "Wieder öffnen"}</button></form>'
            rows.append(f"""
            <tr>
              <td>#{iss.id} {badge} <strong>{html.escape(iss.title)}</strong><div class="muted">{html.escape(iss.body)}</div></td>
              <td class="muted">{html.escape(iss.author_username)}</td>
              <td style="text-align:right;">{toggle_btn}</td>
            </tr>
            """)
        new_form = ""
        if user:
            new_form = f"""
            <div class="card">
              <h3>➕ Neues Issue erstellen</h3>
              <form method="post" action="{u(request, f'/{owner}/{repo_slug}/issues/create')}" style="margin-top:10px;">
                <div style="margin-bottom:10px;"><label>Titel</label><input type="text" name="title" required></div>
                <div style="margin-bottom:12px;"><label>Beschreibung</label><textarea name="body" rows="3"></textarea></div>
                <button class="btn btn-primary" type="submit">Issue anlegen</button>
              </form>
            </div>
            """
        body = f"""
        {_repo_header_html(request, repo, can_manage, 'issues')}
        {new_form}
        <div class="card">
          <h3>🐞 Issues ({len(issues)})</h3>
          <table><thead><tr><th>Issue</th><th>Autor</th><th></th></tr></thead><tbody>{"".join(rows) or '<tr><td colspan="3" class="muted">Keine Issues vorhanden.</td></tr>'}</tbody></table>
        </div>
        """
        return render_page(request, f"Issues · {repo.name}", body, user, flash=msg)


@app.post("/{owner}/{repo_slug}/issues/create")
def repo_issue_create(request: Request, owner: str, repo_slug: str, title: str = Form(...), body: str = Form("")):
    with SessionLocal() as db:
        user, repo, _ = _load_repo_for_view(request, db, owner, repo_slug)
        if not user or not repo:
            return RedirectResponse(u(request, "/login"), status_code=302)
        db.add(GitIssue(repo_id=repo.id, author_username=user.username, title=title.strip(), body=body.strip(), status="open"))
        db.commit()
    return RedirectResponse(u(request, f"/{owner}/{repo_slug}/issues?msg=Issue+erstellt"), status_code=302)


@app.post("/{owner}/{repo_slug}/issues/{issue_id}/toggle")
def repo_issue_toggle(request: Request, owner: str, repo_slug: str, issue_id: int):
    with SessionLocal() as db:
        user, repo, can_manage = _load_repo_for_view(request, db, owner, repo_slug)
        if not user or not repo:
            return RedirectResponse(u(request, "/login"), status_code=302)
        iss = db.query(GitIssue).filter(GitIssue.id == issue_id, GitIssue.repo_id == repo.id).first()
        if iss and (can_manage or iss.author_username == user.username):
            iss.status = "closed" if iss.status == "open" else "open"
            db.commit()
    return RedirectResponse(u(request, f"/{owner}/{repo_slug}/issues?msg=Status+geändert"), status_code=302)


@app.get("/{owner}/{repo_slug}/settings", response_class=HTMLResponse)
def repo_settings_view(request: Request, owner: str, repo_slug: str, msg: str = "", err: str = ""):
    with SessionLocal() as db:
        user, repo, can_manage = _load_repo_for_view(request, db, owner, repo_slug)
        if not repo or not can_manage:
            return RedirectResponse(u(request, f"/{owner}/{repo_slug}"), status_code=302)
        tok_placeholder = "•••••••• (gespeichert – leer lassen zum Behalten)" if repo.mirror_token else "ghp_... GitHub Personal Access Token"
        body = f"""
        {_repo_header_html(request, repo, can_manage, 'settings')}
        <div class="card">
          <h3>🔄 GitHub.com-Spiegelung & Repository-Einstellungen</h3>
          <p class="muted" style="margin-bottom:14px;">Spiegele dieses Repository per 1-Klick oder vollautomatisch nach jedem Push direkt zu GitHub.com (oder hole Änderungen von GitHub herein).</p>
          <form method="post" action="{u(request, f'/{owner}/{repo_slug}/settings')}">
            <div class="grid-2" style="margin-bottom:12px;">
              <div>
                <label>Beschreibung</label>
                <input type="text" name="description" value="{html.escape(repo.description)}">
              </div>
              <div>
                <label>Sichtbarkeit</label>
                <select name="is_private">
                  <option value="0" {'selected' if not repo.is_private else ''}>🌐 Öffentlich</option>
                  <option value="1" {'selected' if repo.is_private else ''}>🔒 Privat</option>
                </select>
              </div>
            </div>
            <div class="grid-2" style="margin-bottom:12px;">
              <div>
                <label>GitHub-Ziel-URL (HTTPS)</label>
                <input type="url" name="mirror_url" value="{html.escape(repo.mirror_url)}" placeholder="https://github.com/xXSandro1994Xx/SAL-SUITE.git">
              </div>
              <div>
                <label>GitHub Personal Access Token (PAT)</label>
                <input type="password" name="mirror_token" placeholder="{tok_placeholder}">
              </div>
            </div>
            <div style="margin-bottom:14px;">
              <label style="display:flex;align-items:center;gap:8px;cursor:pointer;">
                <input type="checkbox" name="mirror_auto_push" value="1" {'checked' if repo.mirror_auto_push else ''}>
                Automatisch nach jedem <code>git push</code> zu GitHub spiegeln
              </label>
            </div>
            <button class="btn btn-primary" type="submit">💾 Einstellungen speichern</button>
          </form>
        </div>

        <div class="card">
          <h3>⚡ Sofortige Synchronisation mit GitHub</h3>
          <div class="muted" style="margin-bottom:12px;">
            Letzter Sync: <strong>{html.escape(repo.mirror_last_sync or 'Noch nie')}</strong> ·
            Status: <strong>{html.escape(repo.mirror_last_status or '—')}</strong>
          </div>
          <div style="display:flex;gap:10px;flex-wrap:wrap;">
            <form method="post" action="{u(request, f'/{owner}/{repo_slug}/mirror/push')}">
              <button class="btn btn-primary" type="submit">⬆️ Jetzt zu GitHub spiegeln (Push-Mirror)</button>
            </form>
            <form method="post" action="{u(request, f'/{owner}/{repo_slug}/mirror/pull')}">
              <button class="btn" type="submit">⬇️ Jetzt von GitHub laden (Pull-Mirror)</button>
            </form>
          </div>
        </div>

        <div class="card" style="border-color:#fca5a5;">
          <h3 style="color:#991b1b;">⚠️ Gefahrenzone</h3>
          <p class="muted">Löscht das Repository und alle Git-Daten unwiderruflich aus <code>SAL DATA/SAL GitHub/repos</code>.</p>
          <form method="post" action="{u(request, f'/{owner}/{repo_slug}/delete')}">
            <button class="btn btn-danger" type="submit" onclick="return confirm('Repository wirklich dauerhaft löschen?');">🗑️ Repository löschen</button>
          </form>
        </div>
        """
        return render_page(request, f"Einstellungen · {repo.name}", body, user, flash=err or msg, flash_type="err" if err else "ok")


@app.post("/{owner}/{repo_slug}/settings")
def repo_settings_save(
    request: Request,
    owner: str,
    repo_slug: str,
    description: str = Form(""),
    is_private: str = Form("0"),
    mirror_url: str = Form(""),
    mirror_token: str = Form(""),
    mirror_auto_push: str = Form("0"),
):
    with SessionLocal() as db:
        _, repo, can_manage = _load_repo_for_view(request, db, owner, repo_slug)
        if not repo or not can_manage:
            return RedirectResponse(u(request, f"/{owner}/{repo_slug}"), status_code=302)
        repo.description = description.strip()
        repo.is_private = (is_private == "1")
        repo.mirror_url = mirror_url.strip()
        if mirror_token.strip():
            repo.mirror_token = mirror_token.strip()
        repo.mirror_auto_push = (mirror_auto_push == "1")
        db.commit()
    return RedirectResponse(u(request, f"/{owner}/{repo_slug}/settings?msg=Einstellungen+gespeichert"), status_code=302)


@app.post("/{owner}/{repo_slug}/mirror/push")
def repo_mirror_push_action(request: Request, owner: str, repo_slug: str):
    with SessionLocal() as db:
        _, repo, can_manage = _load_repo_for_view(request, db, owner, repo_slug)
        if not repo or not can_manage:
            return RedirectResponse(u(request, f"/{owner}/{repo_slug}"), status_code=302)
        rid = repo.id
    ok, msg = run_mirror_push(rid)
    param = "msg" if ok else "err"
    return RedirectResponse(u(request, f"/{owner}/{repo_slug}/settings?{param}={urllib.parse.quote(msg)}"), status_code=302)


@app.post("/{owner}/{repo_slug}/mirror/pull")
def repo_mirror_pull_action(request: Request, owner: str, repo_slug: str):
    with SessionLocal() as db:
        _, repo, can_manage = _load_repo_for_view(request, db, owner, repo_slug)
        if not repo or not can_manage:
            return RedirectResponse(u(request, f"/{owner}/{repo_slug}"), status_code=302)
        rid = repo.id
    ok, msg = run_mirror_pull(rid)
    param = "msg" if ok else "err"
    return RedirectResponse(u(request, f"/{owner}/{repo_slug}/settings?{param}={urllib.parse.quote(msg)}"), status_code=302)


@app.post("/{owner}/{repo_slug}/delete")
def repo_delete_action(request: Request, owner: str, repo_slug: str):
    with SessionLocal() as db:
        _, repo, can_manage = _load_repo_for_view(request, db, owner, repo_slug)
        if not repo or not can_manage:
            return RedirectResponse(u(request, f"/{owner}/{repo_slug}"), status_code=302)
        disk_path = repo_disk_path(repo.owner.username, repo.slug)
        db.delete(repo)
        db.commit()
        shutil.rmtree(disk_path, ignore_errors=True)
    return RedirectResponse(u(request, "/?msg=Repository+gelöscht"), status_code=302)
