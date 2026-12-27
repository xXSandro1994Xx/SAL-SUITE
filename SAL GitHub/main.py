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
from fastapi import FastAPI, File, Form, HTTPException, Request, UploadFile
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
    bio = Column(Text, nullable=False, default="")
    location = Column(String(120), nullable=False, default="")
    website = Column(String(240), nullable=False, default="")
    company = Column(String(120), nullable=False, default="")
    github_handle = Column(String(120), nullable=False, default="")
    avatar_file = Column(String(240), nullable=False, default="")
    cover_file = Column(String(240), nullable=False, default="")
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
    wiki_enabled = Column(Boolean, nullable=False, default=False)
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
    wiki_pages = relationship("GitWikiPage", back_populates="repo", cascade="all, delete-orphan")


class GitWikiPage(Base):
    __tablename__ = "git_wiki_pages"

    id = Column(Integer, primary_key=True, index=True)
    repo_id = Column(Integer, ForeignKey("git_repos.id", ondelete="CASCADE"), nullable=False, index=True)
    slug = Column(String(140), nullable=False, index=True)
    title = Column(String(240), nullable=False)
    content = Column(Text, nullable=False, default="")
    author_username = Column(String(80), nullable=False, default="")
    updated_at = Column(DateTime, default=dt.datetime.utcnow, nullable=False)

    repo = relationship("GitRepo", back_populates="wiki_pages")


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
            # Bestehende git_users-Tabellen automatisch um Entwickler-Profil-Spalten erweitern
            from sqlalchemy import text as _sql_text
            with engine.begin() as conn:
                for col_def in (
                    "bio TEXT NOT NULL DEFAULT ''",
                    "location VARCHAR(120) NOT NULL DEFAULT ''",
                    "website VARCHAR(240) NOT NULL DEFAULT ''",
                    "company VARCHAR(120) NOT NULL DEFAULT ''",
                    "github_handle VARCHAR(120) NOT NULL DEFAULT ''",
                    "avatar_file VARCHAR(240) NOT NULL DEFAULT ''",
                    "cover_file VARCHAR(240) NOT NULL DEFAULT ''",
                ):
                    try:
                        conn.execute(_sql_text(f"ALTER TABLE git_users ADD COLUMN IF NOT EXISTS {col_def}"))
                    except Exception:
                        pass
                try:
                    conn.execute(_sql_text("ALTER TABLE git_repos ADD COLUMN IF NOT EXISTS wiki_enabled BOOLEAN NOT NULL DEFAULT FALSE"))
                except Exception:
                    pass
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


def git_read_blob_bytes(path: Path, ref: str, filepath: str) -> Optional[bytes]:
    if not path.exists():
        return None
    proc = subprocess.run(
        ["git", "-C", str(path), "show", f"{ref}:{filepath}"],
        capture_output=True,
    )
    if proc.returncode != 0:
        return None
    return proc.stdout


def _safe_url(url: str, blob_base: str = "", raw_base: str = "", is_image: bool = False) -> str:
    u_val = (url or "").strip()
    low = u_val.lower()
    if low.startswith(("javascript:", "vbscript:", "data:text/html")):
        return "#"
    if u_val.startswith(("http://", "https://", "mailto:", "#", "/")):
        return u_val
    base = raw_base if is_image else blob_base
    if base:
        return f"{base.rstrip('/')}/{u_val.lstrip('./')}"
    return u_val


def _render_md_inline(text: str, blob_base: str = "", raw_base: str = "") -> str:
    # Preserve safe inline <img ...> tags while escaping everything else
    tokens: list[str] = []

    def _stash(val: str) -> str:
        idx = len(tokens)
        tokens.append(val)
        return f"\x00MDTOK{idx}\x00"

    # 1. Inline code `...`
    def _code_repl(m: re.Match) -> str:
        return _stash(f"<code>{html.escape(m.group(1))}</code>")

    s = re.sub(r"`([^`]+)`", _code_repl, text)

    # 2. Safe HTML <img ...> tags
    def _html_img_repl(m: re.Match) -> str:
        tag = m.group(0)
        src_m = re.search(r'src=["\']([^"\']+)["\']', tag, re.I)
        if not src_m:
            return ""
        src = _safe_url(src_m.group(1), blob_base, raw_base, is_image=True)
        alt_m = re.search(r'alt=["\']([^"\']*)["\']', tag, re.I)
        w_m = re.search(r'width=["\']?(\d+%?)["\']?', tag, re.I)
        h_m = re.search(r'height=["\']?(\d+%?)["\']?', tag, re.I)
        attrs = [f'src="{html.escape(src, quote=True)}"', f'alt="{html.escape(alt_m.group(1) if alt_m else "", quote=True)}"']
        if w_m:
            attrs.append(f'style="max-width:100%;width:{html.escape(w_m.group(1))}px;height:auto;"')
        elif h_m:
            attrs.append(f'style="max-width:100%;height:auto;"')
        return _stash(f"<img {' '.join(attrs)} loading=\"lazy\">")

    s = re.sub(r"<img\b[^>]*>", _html_img_repl, s, flags=re.I)

    # 3. Markdown images ![alt](url)
    def _md_img_repl(m: re.Match) -> str:
        alt = html.escape(m.group(1), quote=True)
        src = html.escape(_safe_url(m.group(2), blob_base, raw_base, is_image=True), quote=True)
        return _stash(f'<img src="{src}" alt="{alt}" loading="lazy">')

    s = re.sub(r"!\[([^\]]*)\]\(([^)\s]+)(?:\s+\"[^\"]*\")?\)", _md_img_repl, s)

    # 4. Markdown links [label](url)
    def _md_link_repl(m: re.Match) -> str:
        lbl = _render_md_inline(m.group(1), blob_base, raw_base)
        href = html.escape(_safe_url(m.group(2), blob_base, raw_base, is_image=False), quote=True)
        ext = ' target="_blank" rel="noopener"' if href.startswith(("http://", "https://")) else ""
        return _stash(f'<a href="{href}"{ext}>{lbl}</a>')

    s = re.sub(r"\[([^\]]+)\]\(([^)\s]+)(?:\s+\"[^\"]*\")?\)", _md_link_repl, s)

    # Escape remaining HTML
    s = html.escape(s)

    # Bold, italic, strikethrough
    s = re.sub(r"\*\*([^*]+)\*\*", r"<strong>\1</strong>", s)
    s = re.sub(r"__([^_]+)__", r"<strong>\1</strong>", s)
    s = re.sub(r"~~([^~]+)~~", r"<del>\1</del>", s)
    s = re.sub(r"(?<!\*)\*([^*]+)\*(?!\*)", r"<em>\1</em>", s)

    # Restore stashed tokens
    for idx, val in enumerate(tokens):
        s = s.replace(f"\x00MDTOK{idx}\x00", val)
    return s


def _sanitize_html_block(raw_html: str, blob_base: str = "", raw_base: str = "") -> str:
    """Erlaubt sichere GitHub-HTML-Blöcke (z. B. <table>, <details>, <p>, <img>, <a>) ohne XSS."""
    # Remove dangerous tag blocks completely
    cleaned = re.sub(r"<\s*(script|style|iframe|object|embed|form)\b[^>]*>.*?<\s*/\s*\1\s*>", "", raw_html, flags=re.I | re.S)
    cleaned = re.sub(r"<\s*(script|style|iframe|object|embed|form)\b[^>]*/?>", "", cleaned, flags=re.I)

    allowed_tags = {
        "table", "thead", "tbody", "tfoot", "tr", "th", "td",
        "h1", "h2", "h3", "h4", "h5", "h6",
        "p", "div", "span", "strong", "b", "em", "i", "u", "s", "del", "br", "hr",
        "a", "img", "ul", "ol", "li", "code", "pre", "blockquote", "details", "summary", "sub", "sup",
    }

    def _clean_tag(m: re.Match) -> str:
        closing = bool(m.group(1))
        tag = m.group(2).lower()
        attrs_raw = m.group(3) or ""
        if tag not in allowed_tags:
            return ""
        if closing:
            return f"</{tag}>"
        safe_attrs: list[str] = []
        for am in re.finditer(r'([a-zA-Z0-9_-]+)\s*=\s*(?:"([^"]*)"|\'([^\']*)\'|([^\s>]+))', attrs_raw):
            k = am.group(1).lower()
            v = am.group(2) if am.group(2) is not None else (am.group(3) if am.group(3) is not None else (am.group(4) or ""))
            if k.startswith("on") or k == "style":
                continue
            if k == "src" and tag == "img":
                safe_attrs.append(f'src="{html.escape(_safe_url(v, blob_base, raw_base, is_image=True), quote=True)}"')
                safe_attrs.append('loading="lazy"')
            elif k == "href" and tag == "a":
                href = _safe_url(v, blob_base, raw_base, is_image=False)
                safe_attrs.append(f'href="{html.escape(href, quote=True)}"')
                if href.startswith(("http://", "https://")):
                    safe_attrs.append('target="_blank" rel="noopener"')
            elif k in ("alt", "title", "width", "height", "align", "valign", "colspan", "rowspan"):
                safe_attrs.append(f'{k}="{html.escape(v, quote=True)}"')
        self_close = " /" if tag in ("img", "br", "hr") else ""
        attr_str = (" " + " ".join(safe_attrs)) if safe_attrs else ""
        return f"<{tag}{attr_str}{self_close}>"

    return re.sub(r"<\s*(/?)\s*([a-zA-Z0-9]+)\b([^>]*)>", _clean_tag, cleaned)


def render_markdown(md_text: str, blob_base: str = "", raw_base: str = "") -> str:
    lines = (md_text or "").replace("\r\n", "\n").split("\n")
    out: list[str] = []
    i = 0
    n = len(lines)

    while i < n:
        line = lines[i]
        stripped = line.strip()

        if not stripped:
            i += 1
            continue

        # Safe raw HTML <table>...</table> or <details>...</details> blocks (e.g. Author box)
        html_blk = re.match(r"^<(table|details)\b[^>]*>$", stripped, re.I)
        if html_blk:
            tag_name = html_blk.group(1).lower()
            blk_lines = [line]
            i += 1
            depth = 1
            while i < n and depth > 0:
                cur_l = lines[i]
                if re.search(rf"<{tag_name}\b", cur_l, re.I):
                    depth += 1
                if re.search(rf"</{tag_name}\s*>", cur_l, re.I):
                    depth -= 1
                blk_lines.append(cur_l)
                i += 1
            out.append(_sanitize_html_block("\n".join(blk_lines), blob_base, raw_base))
            continue

        # Safe centered block <p align="center"> ... </p>
        if re.match(r'^<p\s+align=["\']center["\']\s*>$', stripped, re.I):
            out.append('<div style="text-align:center;margin:12px 0;">')
            i += 1
            while i < n and not re.match(r'^</p>$', lines[i].strip(), re.I):
                inner = lines[i].strip()
                if inner:
                    hm = re.match(r"^(#{1,6})\s+(.*)$", inner)
                    if hm:
                        lvl = len(hm.group(1))
                        out.append(f"<h{lvl} style=\"border:none;\">{_render_md_inline(hm.group(2), blob_base, raw_base)}</h{lvl}>")
                    else:
                        out.append(f"<div>{_render_md_inline(inner, blob_base, raw_base)}</div>")
                i += 1
            out.append("</div>")
            i += 1
            continue

        # Fenced code block ```
        if stripped.startswith("```"):
            code_lines: list[str] = []
            i += 1
            while i < n and not lines[i].strip().startswith("```"):
                code_lines.append(lines[i])
                i += 1
            out.append(f"<pre><code>{html.escape(chr(10).join(code_lines))}</code></pre>")
            i += 1
            continue

        # Horizontal rule --- / ***
        if re.match(r"^([-*_])\1{2,}$", stripped):
            out.append("<hr>")
            i += 1
            continue

        # Headings #..######
        hm = re.match(r"^(#{1,6})\s+(.*)$", stripped)
        if hm:
            lvl = len(hm.group(1))
            out.append(f"<h{lvl}>{_render_md_inline(hm.group(2), blob_base, raw_base)}</h{lvl}>")
            i += 1
            continue

        # Blockquote >
        if stripped.startswith(">"):
            bq_lines: list[str] = []
            while i < n and lines[i].strip().startswith(">"):
                bq_lines.append(re.sub(r"^>\s?", "", lines[i].strip()))
                i += 1
            bq_html = "<br>".join(_render_md_inline(b, blob_base, raw_base) for b in bq_lines)
            out.append(f"<blockquote>{bq_html}</blockquote>")
            continue

        # GFM Table
        if "|" in stripped and i + 1 < n and re.match(r"^\|?[\s:|-]+\|[\s:|-]*$", lines[i + 1].strip()):
            def _split_row(r: str) -> list[str]:
                r = r.strip().strip("|")
                return [c.strip() for c in r.split("|")]

            headers = _split_row(stripped)
            i += 2
            body_rows: list[list[str]] = []
            while i < n and "|" in lines[i] and lines[i].strip():
                body_rows.append(_split_row(lines[i]))
                i += 1
            th_html = "".join(f"<th>{_render_md_inline(h, blob_base, raw_base)}</th>" for h in headers)
            tr_html = "".join(
                "<tr>" + "".join(f"<td>{_render_md_inline(c, blob_base, raw_base)}</td>" for c in row) + "</tr>"
                for row in body_rows
            )
            out.append(f"<table><thead><tr>{th_html}</tr></thead><tbody>{tr_html}</tbody></table>")
            continue

        # Unordered list
        if re.match(r"^[-*+]\s+", stripped):
            li_items: list[str] = []
            while i < n and re.match(r"^\s*[-*+]\s+", lines[i]):
                item_txt = re.sub(r"^\s*[-*+]\s+", "", lines[i])
                li_items.append(f"<li>{_render_md_inline(item_txt, blob_base, raw_base)}</li>")
                i += 1
            out.append(f"<ul>{''.join(li_items)}</ul>")
            continue

        # Ordered list
        if re.match(r"^\d+\.\s+", stripped):
            li_items = []
            while i < n and re.match(r"^\s*\d+\.\s+", lines[i]):
                item_txt = re.sub(r"^\s*\d+\.\s+", "", lines[i])
                li_items.append(f"<li>{_render_md_inline(item_txt, blob_base, raw_base)}</li>")
                i += 1
            out.append(f"<ol>{''.join(li_items)}</ol>")
            continue

        # Paragraph
        para_lines: list[str] = [stripped]
        i += 1
        while (
            i < n
            and lines[i].strip()
            and not lines[i].strip().startswith(("#", "```", ">", "---", "<p "))
            and not re.match(r"^[-*+]\s+", lines[i].strip())
            and not re.match(r"^\d+\.\s+", lines[i].strip())
            and not ("|" in lines[i] and i + 1 < n and re.match(r"^\|?[\s:|-]+\|[\s:|-]*$", lines[i + 1].strip()))
        ):
            para_lines.append(lines[i].strip())
            i += 1
        out.append(f"<p>{_render_md_inline(' '.join(para_lines), blob_base, raw_base)}</p>")

    return f'<div class="md-body">{"".join(out)}</div>'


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


def _fmt_relative_de(ts_unix: int) -> str:
    if not ts_unix:
        return "—"
    diff = max(0, int(time.time()) - int(ts_unix))
    if diff < 60:
        return "gerade eben"
    if diff < 3600:
        m = diff // 60
        return f"vor {m} Min."
    if diff < 86400:
        h = diff // 3600
        return f"vor {h} Std."
    if diff < 86400 * 30:
        d = diff // 86400
        return f"vor {d} Tag{'en' if d != 1 else ''}"
    if diff < 86400 * 365:
        mo = diff // (86400 * 30)
        return f"vor {mo} Monat{'en' if mo != 1 else ''}"
    yr = diff // (86400 * 365)
    return f"vor {yr} Jahr{'en' if yr != 1 else ''}"


def git_last_commits_for_items(path: Path, ref: str, subpath: str, items: list[dict[str, str]]) -> dict[str, tuple[str, str]]:
    """Liefert für jede Datei / jeden Ordner die letzte Commit-Nachricht und relative Zeit (wie auf GitHub)."""
    result: dict[str, tuple[str, str]] = {}
    if not path.exists() or not items:
        return result
    prefix = subpath.strip("/")
    for it in items[:120]:
        name = it["name"]
        rel = f"{prefix}/{name}" if prefix else name
        proc = subprocess.run(
            ["git", "-C", str(path), "log", "-1", "--pretty=format:%s%x1f%ct", ref, "--", rel],
            capture_output=True,
            text=True,
            timeout=5,
        )
        if proc.returncode == 0 and "\x1f" in proc.stdout:
            subj, ts_s = proc.stdout.strip().split("\x1f", 1)
            try:
                ts_i = int(ts_s.strip())
            except Exception:
                ts_i = 0
            result[name] = (subj.strip()[:60], _fmt_relative_de(ts_i))
        else:
            result[name] = ("", "—")
    return result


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
    ver = _read_central_version() if "_read_central_version" in globals() else APP_VERSION
    fallback = (
        f'<footer class="sal-footer">Powered by <strong>SAL Suite v{html.escape(ver)}</strong> · '
        f'<a href="https://github.com/xXSandro1994Xx/SAL-SUITE/" target="_blank" rel="noopener">GitHub (SAL-SUITE)</a> · '
        f'<a href="https://www.paypal.com/donate/?hosted_button_id=GWA378XM5ZQDY" target="_blank" rel="noopener" class="sal-donate-btn">❤️ Spenden (PayPal)</a></footer>'
    )
    try:
        r = httpx.get(f"{SUITE_INTERNAL_URL}/internal/license/footer", timeout=2.0)
        if r.status_code == 200:
            data = r.json()
            fhtml = data.get("html") or data.get("footer_html")
            if fhtml:
                _FOOTER_CACHE["ts"] = now
                _FOOTER_CACHE["html"] = fhtml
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
    .container {{ max-width:1340px; width:100%; margin:24px auto; padding:0 20px; flex:1; }}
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
    /* Multi-File & Folder Drag & Drop Upload */
    .git-dropzone {{ border:2px dashed #94a3b8; border-radius:12px; padding:26px 18px; text-align:center; background:#f8fafc; transition:all .15s ease; cursor:pointer; }}
    .git-dropzone.dragover {{ border-color:var(--primary); background:#eff6ff; box-shadow:0 0 0 4px rgba(37,99,235,.12); }}
    .git-upload-list {{ max-height:220px; overflow:auto; border:1px solid var(--border); border-radius:10px; margin-top:12px; background:#fff; }}
    .git-upload-item {{ display:flex; align-items:center; justify-content:space-between; gap:10px; padding:7px 12px; border-bottom:1px solid var(--border); font-size:13px; }}
    .git-upload-item:last-child {{ border-bottom:none; }}
    /* File Manager: Checkboxes & Drag-and-Drop Move */
    tr.git-row-draggable {{ cursor:grab; transition:background .12s ease, outline .12s ease; }}
    tr.git-row-draggable:active {{ cursor:grabbing; }}
    tr.git-row-dragging {{ opacity:.45; background:#f1f5f9; }}
    tr.git-drop-target.git-drop-hover {{ background:#dbeafe !important; outline:2px dashed var(--primary); outline-offset:-2px; }}
    .git-bulk-bar {{ display:none; align-items:center; justify-content:space-between; gap:12px; flex-wrap:wrap; padding:10px 14px; margin-bottom:12px; border-radius:10px; background:#fef2f2; border:1px solid #fecaca; }}
    .git-bulk-bar.open {{ display:flex; }}
    /* GitHub-Style Markdown Renderer & Doc Tabs */
    .md-body {{ font-size:15px; line-height:1.65; color:#1e293b; word-wrap:break-word; }}
    .md-body h1 {{ font-size:28px; padding-bottom:8px; border-bottom:1px solid var(--border); margin:20px 0 14px; }}
    .md-body h2 {{ font-size:21px; padding-bottom:6px; border-bottom:1px solid var(--border); margin:22px 0 12px; }}
    .md-body h3 {{ font-size:17px; margin:18px 0 10px; }}
    .md-body h4, .md-body h5, .md-body h6 {{ font-size:15px; margin:14px 0 8px; }}
    .md-body p {{ margin:0 0 12px; }}
    .md-body img {{ max-width:100%; height:auto; border-radius:10px; }}
    .md-body blockquote {{ margin:12px 0; padding:10px 16px; border-left:4px solid #3b82f6; background:#f8fafc; color:#475569; border-radius:0 8px 8px 0; }}
    .md-body code {{ background:#f1f5f9; color:#0f172a; padding:2px 6px; border-radius:6px; font-size:13px; font-family:ui-monospace,SFMono-Regular,Consolas,monospace; }}
    .md-body pre {{ background:#0f172a; color:#e2e8f0; padding:14px 16px; border-radius:10px; overflow:auto; margin:12px 0; }}
    .md-body pre code {{ background:transparent; color:inherit; padding:0; font-size:13px; }}
    .md-body ul, .md-body ol {{ margin:0 0 12px; padding-left:24px; }}
    .md-body li {{ margin:4px 0; }}
    .md-body hr {{ border:none; border-top:1px solid var(--border); margin:20px 0; }}
    .md-body table {{ width:100%; border-collapse:collapse; margin:14px 0; font-size:14px; display:block; overflow-x:auto; }}
    .md-body table th, .md-body table td {{ border:1px solid var(--border); padding:8px 12px; text-align:left; }}
    .md-body table th {{ background:#f8fafc; color:#0f172a; font-weight:700; text-transform:none; letter-spacing:0; }}
    .md-body table tr:nth-child(even) td {{ background:#fcfdff; }}
    .doc-tabs {{ display:flex; gap:4px; border-bottom:1px solid var(--border); margin:-6px -20px 18px; padding:0 16px; flex-wrap:wrap; background:#f8fafc; border-radius:14px 14px 0 0; }}
    .doc-tab-btn {{ background:none; border:none; border-bottom:2px solid transparent; padding:12px 16px; font-size:14px; font-weight:600; color:var(--muted); cursor:pointer; display:inline-flex; align-items:center; gap:6px; }}
    .doc-tab-btn:hover {{ color:var(--text); }}
    .doc-tab-btn.active {{ color:var(--primary); border-bottom-color:var(--primary); background:#fff; }}
    .md-body img {{ cursor:zoom-in; }}
    /* Image Lightbox & Markdown Editor Modals */
    .sal-modal-backdrop {{ display:none; position:fixed; inset:0; background:rgba(15,23,42,.78); backdrop-filter:blur(4px); z-index:120; align-items:center; justify-content:center; padding:20px; }}
    .sal-modal-backdrop.open {{ display:flex; }}
    .sal-img-modal-box {{ background:#0f172a; color:#f8fafc; border:1px solid #334155; border-radius:16px; max-width:94vw; max-height:92vh; display:flex; flex-direction:column; overflow:hidden; box-shadow:0 24px 60px rgba(0,0,0,.55); }}
    .sal-img-modal-head {{ padding:12px 16px; display:flex; align-items:center; justify-content:space-between; gap:14px; border-bottom:1px solid #1e293b; font-size:14px; font-weight:600; }}
    .sal-img-modal-body {{ padding:16px; display:flex; align-items:center; justify-content:center; overflow:auto; max-height:calc(92vh - 60px); background:#020617; }}
    .sal-img-modal-body img {{ max-width:88vw; max-height:78vh; object-fit:contain; border-radius:8px; }}
    .sal-ed-modal-box {{ background:#fff; color:var(--text); border:1px solid var(--border); border-radius:16px; width:min(1120px,96vw); max-height:92vh; display:flex; flex-direction:column; overflow:hidden; box-shadow:0 24px 60px rgba(0,0,0,.35); }}
    .sal-ed-head {{ padding:14px 20px; background:#0f172a; color:#fff; display:flex; align-items:center; justify-content:space-between; gap:12px; }}
    .sal-ed-toolbar {{ display:flex; gap:6px; flex-wrap:wrap; padding:10px 16px; background:#f8fafc; border-bottom:1px solid var(--border); align-items:center; }}
    .sal-ed-btn {{ padding:5px 10px; border:1px solid var(--border); background:#fff; border-radius:7px; font-size:12px; font-weight:700; cursor:pointer; color:#1e293b; }}
    .sal-ed-btn:hover {{ background:#eff6ff; border-color:#93c5fd; color:var(--primary); }}
    .sal-ed-body {{ flex:1; overflow:auto; padding:14px 18px; display:flex; flex-direction:column; gap:12px; }}
    .sal-ed-textarea {{ width:100%; min-height:420px; font-family:ui-monospace,SFMono-Regular,Consolas,monospace; font-size:13px; line-height:1.55; padding:12px; border:1px solid var(--border); border-radius:10px; resize:vertical; }}
    .sal-ed-foot {{ padding:12px 18px; background:#f8fafc; border-top:1px solid var(--border); display:flex; align-items:center; justify-content:space-between; gap:12px; flex-wrap:wrap; }}
    /* Modernized SAL GitHub Theme & Developer Profile Sidebar */
    body {{ background:radial-gradient(circle at top right, #e0f2fe 0%, #f4f6fb 38%, #f8fafc 100%); }}
    .topbar {{ background:linear-gradient(90deg,#090f1d 0%,#0f172a 60%,#111c33 100%); border-bottom:1px solid rgba(56,189,248,.18); }}
    .card {{ border-radius:16px; border:1px solid rgba(203,213,225,.85); box-shadow:0 4px 20px rgba(15,23,42,.04); }}
    .dev-layout {{ display:grid; grid-template-columns:305px minmax(0,1fr); gap:22px; align-items:start; }}
    .repo-page-layout {{ display:grid; grid-template-columns:minmax(0,1fr) 295px; gap:22px; align-items:start; }}
    .dev-profile-card {{ position:sticky; top:82px; padding:0; overflow:hidden; }}
    .dev-banner {{ height:96px; background:linear-gradient(135deg,#0f172a 0%,#1d4ed8 55%,#0ea5e9 100%); background-size:cover; background-position:center; position:relative; z-index:1; }}
    .dev-profile-inner {{ padding:0 20px 20px; position:relative; z-index:2; }}
    .dev-avatar-wrap {{ margin-top:-46px; margin-bottom:12px; display:flex; align-items:flex-end; justify-content:space-between; position:relative; z-index:3; }}
    .dev-avatar {{ width:88px; height:88px; border-radius:50%; border:4px solid #fff; background:linear-gradient(135deg,#2563eb,#7c3aed); color:#fff; font-size:32px; font-weight:800; display:grid; place-items:center; object-fit:cover; box-shadow:0 8px 24px rgba(15,23,42,.22); position:relative; z-index:4; }}
    .dev-name {{ font-size:20px; font-weight:800; color:#0f172a; line-height:1.2; }}
    .dev-handle {{ font-size:13.5px; color:#64748b; margin-top:2px; font-weight:500; }}
    .dev-bio {{ margin:12px 0; font-size:13.5px; line-height:1.55; color:#334155; white-space:pre-wrap; }}
    .dev-stats {{ display:grid; grid-template-columns:repeat(3,1fr); gap:8px; margin:14px 0; }}
    .dev-stat {{ background:#f8fafc; border:1px solid #e2e8f0; border-radius:11px; padding:8px 6px; text-align:center; }}
    .dev-stat strong {{ display:block; font-size:17px; color:#0f172a; }}
    .dev-stat span {{ font-size:11px; color:#64748b; font-weight:600; }}
    .dev-meta {{ display:grid; gap:7px; margin:12px 0 16px; font-size:13px; color:#334155; }}
    .dev-meta-row {{ display:flex; align-items:center; gap:8px; word-break:break-word; }}
    .repo-grid {{ display:grid; grid-template-columns:repeat(auto-fill,minmax(310px,1fr)); gap:14px; }}
    .repo-card {{ background:#fff; border:1px solid #e2e8f0; border-radius:14px; padding:16px 18px; display:flex; flex-direction:column; gap:10px; transition:transform .14s ease, border-color .14s ease, box-shadow .14s ease; }}
    .repo-card:hover {{ transform:translateY(-2px); border-color:#93c5fd; box-shadow:0 10px 28px rgba(37,99,235,.09); }}
    .repo-card-title {{ display:flex; align-items:center; justify-content:space-between; gap:8px; }}
    .repo-card-title a {{ font-weight:800; font-size:15.5px; color:#0f172a; }}
    .repo-card-title a:hover {{ color:var(--primary); text-decoration:none; }}
    .repo-card-desc {{ font-size:13.5px; color:#475569; line-height:1.45; flex:1; display:-webkit-box; -webkit-line-clamp:2; -webkit-box-orient:vertical; overflow:hidden; }}
    .repo-card-foot {{ display:flex; align-items:center; justify-content:space-between; gap:8px; flex-wrap:wrap; padding-top:8px; border-top:1px solid #f1f5f9; font-size:12px; color:#64748b; }}
    .filter-pills {{ display:flex; gap:6px; flex-wrap:wrap; }}
    .filter-pill {{ padding:6px 12px; border-radius:999px; border:1px solid #cbd5e1; background:#fff; color:#334155; font-size:12.5px; font-weight:600; cursor:pointer; }}
    .filter-pill.active {{ background:#0f172a; color:#38bdf8; border-color:#0f172a; }}
    @media(max-width:920px) {{
      .dev-layout, .repo-page-layout {{ grid-template-columns:1fr; }}
      .dev-profile-card {{ position:static; }}
    }}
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

  <!-- Image Lightbox AJAX Popup -->
  <div id="gitImgModal" class="sal-modal-backdrop" onclick="if(event.target===this) closeGitImageModal()">
    <div class="sal-img-modal-box">
      <div class="sal-img-modal-head">
        <span id="gitImgModalTitle">🖼️ Bildvorschau</span>
        <div style="display:flex;gap:8px;align-items:center;">
          <a id="gitImgModalDownload" class="btn btn-ghost" style="padding:4px 10px;font-size:12px;" href="#" target="_blank" download>⬇️ Download</a>
          <button type="button" class="btn btn-ghost" style="padding:4px 10px;font-size:12px;" onclick="closeGitImageModal()">✕ Schließen</button>
        </div>
      </div>
      <div class="sal-img-modal-body">
        <img id="gitImgModalEl" src="" alt="Vorschau">
      </div>
    </div>
  </div>

  <script>
    function openGitImageModal(src, title) {{
      var m = document.getElementById('gitImgModal');
      var img = document.getElementById('gitImgModalEl');
      var ttl = document.getElementById('gitImgModalTitle');
      var dl = document.getElementById('gitImgModalDownload');
      if (!m || !img) return true;
      img.src = src;
      if (ttl) ttl.textContent = '🖼️ ' + (title || 'Bildvorschau');
      if (dl) dl.href = src;
      m.classList.add('open');
      return false;
    }}
    function closeGitImageModal() {{
      var m = document.getElementById('gitImgModal');
      var img = document.getElementById('gitImgModalEl');
      if (m) m.classList.remove('open');
      if (img) img.src = '';
    }}
    document.addEventListener('keydown', function(e) {{
      if (e.key === 'Escape') closeGitImageModal();
    }});
    document.addEventListener('click', function(e) {{
      if (e.target && e.target.tagName === 'IMG' && e.target.closest('.md-body')) {{
        e.preventDefault();
        openGitImageModal(e.target.src, e.target.alt || 'Bild');
      }}
    }});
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


_SAL_SSO_POLICY_CACHE: dict = {"ts": 0.0, "enforced": False, "allow_fallback": True}


def _get_sso_policy() -> tuple[bool, bool]:
    now = time.time()
    if now - float(_SAL_SSO_POLICY_CACHE["ts"]) < 5.0:
        return bool(_SAL_SSO_POLICY_CACHE["enforced"]), bool(_SAL_SSO_POLICY_CACHE["allow_fallback"])
    base = (os.environ.get("SAL_BACKEND_INTERNAL_URL") or "http://sal-backend:8000").strip().rstrip("/")
    enforced, allow_fallback = False, True
    try:
        import urllib.request as _ureq
        with _ureq.urlopen(f"{base}/internal/backend/policy", timeout=1.5) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        pol = (data or {}).get("sso_policy") or {}
        enforced = bool(pol.get("enforce_all")) or bool((pol.get("platforms") or {}).get("git"))
        allow_fallback = bool(pol.get("allow_local_admin_fallback", True))
    except Exception:
        pass
    _SAL_SSO_POLICY_CACHE.update({"ts": now, "enforced": enforced, "allow_fallback": allow_fallback})
    return enforced, allow_fallback


@app.get("/login", response_class=HTMLResponse)
def login_page(request: Request, err: str = ""):
    sso_enforced, allow_fallback = _get_sso_policy()
    if sso_enforced and not err and (not allow_fallback or request.query_params.get("local_admin") != "1"):
        return RedirectResponse(u(request, "/sso/start"), status_code=302)
    local_form = ""
    if not sso_enforced or allow_fallback:
        local_form = f"""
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
      </form>"""
    body = f"""
    <div class="card" style="max-width:460px;margin:40px auto;">
      <h2>🐙 Anmelden bei SAL GitHub</h2>
      <p class="muted" style="margin-bottom:16px;">{'Anmeldung ist nur über das zentrale SAL SSO Konto erlaubt.' if sso_enforced else 'Nutze dein zentrales SAL SSO Konto oder melde dich lokal an.'}</p>
      <a class="btn btn-primary" style="width:100%;justify-content:center;padding:11px;" href="{u(request, '/sso/start')}">🔐 Mit SAL SSO anmelden (Empfohlen)</a>{local_form}
    </div>
    """
    return render_page(request, "Anmelden", body, None, flash=err, flash_type="err" if err else "ok")


@app.post("/login")
def login_submit(request: Request, username: str = Form(...), password: str = Form(...)):
    sso_enforced, allow_fallback = _get_sso_policy()
    if sso_enforced and not allow_fallback:
        return RedirectResponse(u(request, "/login?err=Anmeldung+nur+über+SAL+Login+(SSO)+erlaubt."), status_code=302)
    with SessionLocal() as db:
        user = db.query(GitUser).filter(GitUser.username == username.strip()).first()
        if not user or user.status != "active" or not verify_password(password, user.password_hash):
            return RedirectResponse(u(request, "/login?err=Ungültige+Zugangsdaten"), status_code=302)
        if sso_enforced and allow_fallback and user.role != "admin":
            return RedirectResponse(u(request, "/login?err=Anmeldung+nur+über+SAL+Login+(SSO)+erlaubt."), status_code=302)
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
# Developer Profile Helpers & Avatar Serving
# ---------------------------------------------------------------------------
AVATARS_DIR = REPOS_ROOT / ".avatars"
AVATARS_DIR.mkdir(parents=True, exist_ok=True)


@app.get("/avatars/{filename}")
def serve_avatar(filename: str):
    import mimetypes
    safe = Path(filename).name
    fp = (AVATARS_DIR / safe).resolve()
    if AVATARS_DIR.resolve() not in fp.parents or not fp.is_file():
        return PlainTextResponse("Not found", status_code=404)
    ctype = mimetypes.guess_type(str(fp))[0] or "image/png"
    return Response(content=fp.read_bytes(), media_type=ctype, headers={"Cache-Control": "public, max-age=86400"})


@app.post("/profile/update")
async def update_dev_profile(
    request: Request,
    display_name: str = Form(""),
    bio: str = Form(""),
    company: str = Form(""),
    location: str = Form(""),
    website: str = Form(""),
    github_handle: str = Form(""),
    avatar: Optional[UploadFile] = File(None),
    cover: Optional[UploadFile] = File(None),
):
    with SessionLocal() as db:
        user = get_current_user(request, db)
        if not user:
            return RedirectResponse(u(request, "/login"), status_code=302)
        user.display_name = (display_name or user.username).strip()[:120]
        user.bio = (bio or "").strip()[:1000]
        user.company = (company or "").strip()[:120]
        user.location = (location or "").strip()[:120]
        user.website = (website or "").strip()[:240]
        user.github_handle = (github_handle or "").strip().lstrip("@")[:120]
        if avatar and avatar.filename:
            ext = Path(avatar.filename).suffix.lower()
            if ext in {".png", ".jpg", ".jpeg", ".webp", ".gif"}:
                raw = await avatar.read()
                if raw and len(raw) <= 5 * 1024 * 1024:
                    fname = f"u{user.id}_av_{secrets.token_hex(4)}{ext}"
                    (AVATARS_DIR / fname).write_bytes(raw)
                    user.avatar_file = fname
        if cover and cover.filename:
            ext = Path(cover.filename).suffix.lower()
            if ext in {".png", ".jpg", ".jpeg", ".webp", ".gif"}:
                raw = await cover.read()
                if raw and len(raw) <= 8 * 1024 * 1024:
                    cname = f"u{user.id}_cov_{secrets.token_hex(4)}{ext}"
                    (AVATARS_DIR / cname).write_bytes(raw)
                    user.cover_file = cname
        db.commit()
    ref = request.headers.get("referer") or u(request, "/")
    sep = "&" if "?" in ref else "?"
    return RedirectResponse(f"{ref}{sep}msg=Entwickler-Profil+gespeichert" if "msg=" not in ref else ref, status_code=302)


def _render_dev_profile_sidebar(
    request: Request,
    profile_user: Optional[GitUser],
    repos: list[GitRepo],
    can_edit: bool,
) -> str:
    if not profile_user:
        return ""
    uname = profile_user.username
    dname = profile_user.display_name or uname
    initial = html.escape(dname[:1].upper())
    if profile_user.avatar_file:
        av_url = u(request, f"/avatars/{profile_user.avatar_file}")
        avatar_el = f'<img class="dev-avatar" src="{html.escape(av_url)}" alt="{html.escape(dname)}">'
    else:
        avatar_el = f'<div class="dev-avatar">{initial}</div>'

    role_pill = '<span class="badge" style="background:#0f172a;color:#38bdf8;">🛡️ Admin · Dev</span>' if profile_user.role == "admin" else '<span class="badge badge-mir">💻 Developer</span>'
    pub_cnt = sum(1 for r in repos if not r.is_private)
    mir_cnt = sum(1 for r in repos if r.mirror_url)

    meta_rows = []
    if profile_user.company:
        meta_rows.append(f'<div class="dev-meta-row"><span>🏢</span><span>{html.escape(profile_user.company)}</span></div>')
    if profile_user.location:
        meta_rows.append(f'<div class="dev-meta-row"><span>📍</span><span>{html.escape(profile_user.location)}</span></div>')
    if profile_user.website:
        ws = profile_user.website
        ws_href = ws if ws.startswith(("http://", "https://")) else f"https://{ws}"
        meta_rows.append(f'<div class="dev-meta-row"><span>🌐</span><a href="{html.escape(ws_href)}" target="_blank" rel="noopener">{html.escape(ws)}</a></div>')
    if profile_user.github_handle:
        gh = profile_user.github_handle.strip().lstrip("@")
        gh_href = gh if gh.startswith(("http://", "https://")) else f"https://github.com/{gh}"
        meta_rows.append(f'<div class="dev-meta-row"><span>🐙</span><a href="{html.escape(gh_href)}" target="_blank" rel="noopener">GitHub: {html.escape(gh)}</a></div>')
    if profile_user.email:
        meta_rows.append(f'<div class="dev-meta-row"><span>✉️</span><span class="muted">{html.escape(profile_user.email)}</span></div>')

    bio_html = f'<div class="dev-bio">{html.escape(profile_user.bio)}</div>' if profile_user.bio else '<div class="dev-bio muted">Noch keine Entwickler-Bio hinterlegt.</div>'
    edit_btn = '<button type="button" class="btn" style="width:100%;justify-content:center;" onclick="document.getElementById(\'devProfileModal\').classList.add(\'open\')">✏️ Profil bearbeiten</button>' if can_edit else ""

    edit_modal = ""
    if can_edit:
        edit_modal = f"""
        <div id="devProfileModal" class="sal-modal-backdrop" onclick="if(event.target===this) this.classList.remove('open')">
          <div class="sal-ed-modal-box" style="width:min(560px,95vw);">
            <div class="sal-ed-head">
              <span style="font-weight:700;font-size:15px;">✏️ Entwickler-Profil bearbeiten</span>
              <button type="button" class="btn btn-ghost" style="padding:4px 10px;" onclick="document.getElementById('devProfileModal').classList.remove('open')">✕</button>
            </div>
            <form method="post" action="{u(request, '/profile/update')}" enctype="multipart/form-data">
              <div class="sal-ed-body">
                <div class="grid-2">
                  <div><label>Anzeigename</label><input type="text" name="display_name" value="{html.escape(dname)}" required></div>
                  <div><label>Profilbild (Vordergrund)</label><input type="file" name="avatar" accept="image/*" style="padding:6px;font-size:12px;"></div>
                </div>
                <div><label>Titelbild / Banner (Hintergrund hinter dem Profilbild)</label><input type="file" name="cover" accept="image/*" style="padding:6px;font-size:12px;"></div>
                <div><label>Bio / Über mich</label><textarea name="bio" rows="3" placeholder="IT-Systemelektroniker, Open-Source-Entwickler ...">{html.escape(profile_user.bio)}</textarea></div>
                <div class="grid-2">
                  <div><label>Firma / Projekt</label><input type="text" name="company" value="{html.escape(profile_user.company)}" placeholder="z. B. SAL Unternehmensgruppe"></div>
                  <div><label>Standort</label><input type="text" name="location" value="{html.escape(profile_user.location)}" placeholder="z. B. Deutschland"></div>
                </div>
                <div class="grid-2">
                  <div><label>Website</label><input type="text" name="website" value="{html.escape(profile_user.website)}" placeholder="https://sal-sys.de"></div>
                  <div><label>GitHub-Benutzername</label><input type="text" name="github_handle" value="{html.escape(profile_user.github_handle)}" placeholder="xXSandro1994Xx"></div>
                </div>
              </div>
              <div class="sal-ed-foot">
                <button type="button" class="btn" onclick="document.getElementById('devProfileModal').classList.remove('open')">Abbrechen</button>
                <button type="submit" class="btn btn-primary">💾 Profil speichern</button>
              </div>
            </form>
          </div>
        </div>
        """

    banner_style = ""
    if getattr(profile_user, "cover_file", ""):
        cov_url = u(request, f"/avatars/{profile_user.cover_file}")
        banner_style = f' style="background-image:url(\'{html.escape(cov_url)}\');"'

    return f"""
    <aside class="card dev-profile-card">
      <div class="dev-banner"{banner_style}></div>
      <div class="dev-profile-inner">
        <div class="dev-avatar-wrap">
          {avatar_el}
          {role_pill}
        </div>
        <div class="dev-name">{html.escape(dname)}</div>
        <div class="dev-handle"><a href="{u(request, f'/{uname}')}" style="color:inherit;">@{html.escape(uname)}</a></div>
        {bio_html}
        <div class="dev-stats">
          <div class="dev-stat"><strong>{len(repos)}</strong><span>Repos</span></div>
          <div class="dev-stat"><strong>{pub_cnt}</strong><span>Öffentlich</span></div>
          <div class="dev-stat"><strong>{mir_cnt}</strong><span>Spiegel</span></div>
        </div>
        <div class="dev-meta">{''.join(meta_rows)}</div>
        {edit_btn}
      </div>
    </aside>
    {edit_modal}
    """


def _render_repos_and_profile_page(
    request: Request,
    viewer: Optional[GitUser],
    profile_user: Optional[GitUser],
    repos: list[GitRepo],
    q: str = "",
    msg: str = "",
    err: str = "",
    page_title: str = "Repositories",
) -> HTMLResponse:
    can_edit_profile = bool(viewer and profile_user and (viewer.id == profile_user.id or viewer.role == "admin"))
    sidebar_html = _render_dev_profile_sidebar(request, profile_user, repos, can_edit_profile)

    cards_html = []
    for r in repos:
        owner_name = r.owner.username if r.owner else "unknown"
        vis_badge = '<span class="badge badge-priv">🔒 Privat</span>' if r.is_private else '<span class="badge badge-pub">🌐 Öffentlich</span>'
        mir_badge = '<span class="badge badge-mir">🔄 GitHub</span>' if r.mirror_url else ""
        vis_key = "private" if r.is_private else "public"
        mir_key = "1" if r.mirror_url else "0"
        cards_html.append(f"""
        <article class="repo-card" data-search="{html.escape((owner_name + ' ' + r.name + ' ' + r.description).lower())}" data-vis="{vis_key}" data-mir="{mir_key}">
          <div class="repo-card-title">
            <a href="{u(request, f'/{owner_name}/{r.slug}')}">📦 {html.escape(owner_name)} / {html.escape(r.name)}</a>
            <div style="display:flex;gap:4px;flex-shrink:0;">{vis_badge} {mir_badge}</div>
          </div>
          <div class="repo-card-desc">{html.escape(r.description or 'Keine Beschreibung hinterlegt.')}</div>
          <div class="repo-card-foot">
            <span>Branch: <code>{html.escape(r.default_branch or 'main')}</code>{(' · Sync: ' + html.escape(r.mirror_last_sync)) if r.mirror_last_sync else ''}</span>
            <a class="btn" style="padding:5px 11px;font-size:12px;" href="{u(request, f'/{owner_name}/{r.slug}')}">Öffnen →</a>
          </div>
        </article>
        """)

    create_toggle = '<button type="button" class="btn btn-primary" onclick="var p=document.getElementById(\'createRepoPanel\');p.style.display=p.style.display===\'none\'?\'block\':\'none\';">➕ Neues Repository</button>' if viewer else ""
    create_card = ""
    if viewer:
        create_card = f"""
        <div id="createRepoPanel" class="card" style="display:none;border-color:#93c5fd;background:#f8fbff;">
          <div class="card-head">
            <h3>➕ Neues Repository erstellen</h3>
            <button type="button" class="btn" onclick="document.getElementById('createRepoPanel').style.display='none'">✕</button>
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

    grid_inner = "".join(cards_html) or '<div class="card muted" style="text-align:center;padding:34px;">Noch keine Repositories vorhanden.</div>'
    main_col = f"""
    <section>
      {create_card}
      <div class="card" style="padding:16px 18px;margin-bottom:16px;">
        <div class="card-head" style="margin-bottom:12px;">
          <div>
            <h2 style="margin:0;">📚 Repositories ({len(repos)})</h2>
            <div class="muted">Veröffentlichungen, Quellcode &amp; GitHub-Spiegelungen</div>
          </div>
          {create_toggle}
        </div>
        <div style="display:flex;gap:10px;flex-wrap:wrap;align-items:center;justify-content:space-between;">
          <div style="flex:1;min-width:220px;">
            <input type="text" id="repoFilter" placeholder="🔍 Repositories live filtern..." value="{html.escape(q)}" oninput="applyRepoFilters()">
          </div>
          <div class="filter-pills">
            <button type="button" class="filter-pill active" data-rf="all" onclick="setRepoPill(this,'all')">Alle</button>
            <button type="button" class="filter-pill" data-rf="public" onclick="setRepoPill(this,'public')">🌐 Öffentlich</button>
            <button type="button" class="filter-pill" data-rf="private" onclick="setRepoPill(this,'private')">🔒 Privat</button>
            <button type="button" class="filter-pill" data-rf="mirror" onclick="setRepoPill(this,'mirror')">🔄 Gespiegelt</button>
          </div>
        </div>
      </div>
      <div id="repoGrid" class="repo-grid">{grid_inner}</div>
    </section>
    <script>
      (function() {{
        var activeFilter = 'all';
        window.setRepoPill = function(btn, f) {{
          activeFilter = f;
          document.querySelectorAll('.filter-pill').forEach(function(b) {{ b.classList.toggle('active', b === btn); }});
          applyRepoFilters();
        }};
        window.applyRepoFilters = function() {{
          var q = (document.getElementById('repoFilter')?.value || '').toLowerCase();
          document.querySelectorAll('#repoGrid .repo-card').forEach(function(card) {{
            var matchQ = (card.getAttribute('data-search') || '').indexOf(q) !== -1;
            var matchF = activeFilter === 'all'
              || (activeFilter === 'public' && card.getAttribute('data-vis') === 'public')
              || (activeFilter === 'private' && card.getAttribute('data-vis') === 'private')
              || (activeFilter === 'mirror' && card.getAttribute('data-mir') === '1');
            card.style.display = (matchQ && matchF) ? '' : 'none';
          }});
        }};
      }})();
    </script>
    """

    body = f'<div class="dev-layout">{sidebar_html}{main_col}</div>' if sidebar_html else main_col
    return render_page(request, page_title, body, viewer, active_nav="repos", flash=err or msg, flash_type="err" if err else "ok")


# ---------------------------------------------------------------------------
# Main Dashboard: Developer Profile + Repositories Grid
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

        profile_user = user
        if not profile_user:
            profile_user = repos[0].owner if repos and repos[0].owner else db.query(GitUser).order_by(GitUser.id.asc()).first()

        return _render_repos_and_profile_page(request, user, profile_user, repos, q=q, msg=msg, err=err, page_title="Repositories")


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


@app.get("/internal/agency/repos")
def internal_list_repos(request: Request):
    if not verify_internal_admin(request):
        raise HTTPException(status_code=403, detail="Forbidden")
    with SessionLocal() as db:
        repos = db.query(GitRepo).join(GitUser).order_by(GitRepo.created_at.desc()).all()
        return JSONResponse({
            "ok": True,
            "repos": [
                {
                    "id": r.id,
                    "owner": r.owner.username if r.owner else "",
                    "name": r.name,
                    "slug": r.slug,
                    "description": r.description,
                    "is_private": bool(r.is_private),
                    "default_branch": r.default_branch or "main",
                    "mirror_url": r.mirror_url or "",
                    "mirror_auto_push": bool(r.mirror_auto_push),
                    "mirror_last_sync": r.mirror_last_sync or "",
                    "mirror_last_status": r.mirror_last_status or "",
                }
                for r in repos
            ],
        })


@app.post("/internal/agency/repos/{repo_id}/mirror")
def internal_mirror_repo(request: Request, repo_id: int):
    if not verify_internal_admin(request):
        raise HTTPException(status_code=403, detail="Forbidden")
    ok, msg = run_mirror_push(repo_id)
    return JSONResponse({"ok": ok, "message": msg})


@app.post("/internal/agency/repos/{repo_id}/upload")
async def internal_upload_repo_patch(
    request: Request,
    repo_id: int,
    files: list[UploadFile] = File(...),
    relative_paths: list[str] = Form(default=[]),
    branch: str = Form(""),
    target_dir: str = Form(""),
    commit_message: str = Form("Patch-Update über SAL Backend"),
    new_version: str = Form(""),
    mirror_now: str = Form("0"),
):
    if not verify_internal_admin(request):
        raise HTTPException(status_code=403, detail="Forbidden")
    with SessionLocal() as db:
        repo = db.query(GitRepo).filter(GitRepo.id == repo_id).first()
        if not repo or not repo.owner:
            return JSONResponse({"ok": False, "error": "Repository nicht gefunden."}, status_code=404)
        owner_username = repo.owner.username
        slug = repo.slug
        default_branch = repo.default_branch or "main"
        has_mirror = bool(repo.mirror_url)
        auto_push = bool(repo.mirror_auto_push and repo.mirror_url)

    target_branch = re.sub(r"[^A-Za-z0-9._/-]+", "", (branch or default_branch).strip()) or default_branch
    disk_path = repo_disk_path(owner_username, slug)
    if not disk_path.exists():
        init_bare_repo(owner_username, slug, target_branch)

    clean_prefix_parts = [p for p in (target_dir or "").replace("\\", "/").split("/") if p and p not in (".", "..", ".git")]
    tmp_work = REPOS_ROOT / ".tmp_patch" / f"{slugify(owner_username)}_{slugify(slug)}_{secrets.token_hex(6)}"
    try:
        tmp_work.mkdir(parents=True, exist_ok=True)
        branches = git_list_branches(disk_path)
        if target_branch in branches:
            subprocess.run(["git", "clone", "--branch", target_branch, "--single-branch", str(disk_path), str(tmp_work)], check=True, capture_output=True, text=True)
        elif branches:
            subprocess.run(["git", "clone", str(disk_path), str(tmp_work)], check=True, capture_output=True, text=True)
            subprocess.run(["git", "checkout", "-b", target_branch], cwd=str(tmp_work), check=True, capture_output=True, text=True)
        else:
            subprocess.run(["git", "init", f"--initial-branch={target_branch}"], cwd=str(tmp_work), check=True, capture_output=True, text=True)
            subprocess.run(["git", "remote", "add", "origin", str(disk_path)], cwd=str(tmp_work), check=True, capture_output=True, text=True)

        subprocess.run(["git", "config", "user.name", owner_username], cwd=str(tmp_work), check=True, capture_output=True)
        subprocess.run(["git", "config", "user.email", f"{owner_username}@sal-git.local"], cwd=str(tmp_work), check=True, capture_output=True)

        written = 0
        work_resolved = tmp_work.resolve()
        for idx, up in enumerate(files):
            raw_rel = relative_paths[idx] if idx < len(relative_paths) and relative_paths[idx] else (up.filename or "")
            rel_parts = [p for p in raw_rel.replace("\\", "/").split("/") if p and p not in (".", "..")]
            if not rel_parts or ".git" in rel_parts or "__pycache__" in rel_parts:
                continue
            dest = (tmp_work.joinpath(*(clean_prefix_parts + rel_parts))).resolve()
            if work_resolved not in dest.parents:
                continue
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(await up.read())
            written += 1

        ver_clean = (new_version or "").strip()
        if ver_clean:
            (tmp_work / "VERSION").write_text(ver_clean + "\n", encoding="utf-8")

        if written == 0 and not ver_clean:
            return JSONResponse({"ok": False, "error": "Keine gültigen Dateien erhalten."}, status_code=400)

        subprocess.run(["git", "add", "-A"], cwd=str(tmp_work), check=True, capture_output=True, text=True)
        st = subprocess.run(["git", "status", "--porcelain"], cwd=str(tmp_work), check=True, capture_output=True, text=True)
        if st.stdout.strip():
            subprocess.run(["git", "commit", "-m", (commit_message or "Patch-Update").strip()[:300]], cwd=str(tmp_work), check=True, capture_output=True, text=True)
            subprocess.run(["git", "push", "-u", "origin", target_branch], cwd=str(tmp_work), check=True, capture_output=True, text=True)

        mirror_msg = ""
        if has_mirror and (mirror_now == "1" or auto_push):
            m_ok, mirror_msg = run_mirror_push(repo_id)

        return JSONResponse({
            "ok": True,
            "written": written,
            "message": f"{written} Datei(en) als Patch in {owner_username}/{slug} ({target_branch}) eingespielt." + (f" {mirror_msg}" if mirror_msg else ""),
        })
    except subprocess.CalledProcessError as exc:
        return JSONResponse({"ok": False, "error": f"Git-Fehler: {(exc.stderr or exc.stdout or str(exc))[:400]}"}, status_code=500)
    finally:
        shutil.rmtree(tmp_work, ignore_errors=True)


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
    content_enc = (request.headers.get("content-encoding") or "").strip().lower()
    if content_enc == "gzip" and body_bytes:
        try:
            import gzip as _gzip
            body_bytes = _gzip.decompress(body_bytes)
        except Exception:
            pass
    env = os.environ.copy()
    env["GIT_PROJECT_ROOT"] = str(REPOS_ROOT)
    env["GIT_HTTP_EXPORT_ALL"] = "1"
    env["PATH_INFO"] = f"/{slugify(owner)}/{slugify(repo_slug)}.git/{git_path}".rstrip("/")
    env["REQUEST_METHOD"] = request.method
    env["QUERY_STRING"] = request.url.query
    env["CONTENT_TYPE"] = request.headers.get("content-type", "")
    env["CONTENT_LENGTH"] = str(len(body_bytes))
    if request.headers.get("git-protocol"):
        env["HTTP_GIT_PROTOCOL"] = request.headers.get("git-protocol", "")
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


def _wrap_repo_with_profile(
    request: Request,
    db: Session,
    viewer: Optional[GitUser],
    repo: GitRepo,
    main_html: str,
) -> str:
    owner_u = repo.owner
    if not owner_u:
        return main_html
    q = db.query(GitRepo).filter(GitRepo.owner_id == owner_u.id)
    if not viewer or (viewer.id != owner_u.id and viewer.role != "admin"):
        q = q.filter(GitRepo.is_private.is_(False))
    owner_repos = q.all()
    can_edit = bool(viewer and (viewer.id == owner_u.id or viewer.role == "admin"))
    sidebar = _render_dev_profile_sidebar(request, owner_u, owner_repos, can_edit)
    return f'<div class="repo-page-layout"><section style="min-width:0;">{main_html}</section>{sidebar}</div>'


def _repo_header_html(request: Request, repo: GitRepo, can_manage: bool, active_tab: str) -> str:
    oname = repo.owner.username
    base_path = u(request, f"/{oname}/{repo.slug}")
    clone_url = f"{get_public_base(request)}/{oname}/{repo.slug}.git"
    vis = '<span class="badge badge-priv">🔒 Privat</span>' if repo.is_private else '<span class="badge badge-pub">🌐 Öffentlich</span>'
    mir = '<span class="badge badge-mir">🔄 GitHub-Spiegel aktiv</span>' if repo.mirror_url else ""
    wiki_tab = f'<a class="tab {"active" if active_tab == "wiki" else ""}" href="{base_path}/wiki">📖 Wiki</a>' if repo.wiki_enabled else ""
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
        {wiki_tab}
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
            if can_manage:
                rows.append(
                    f'<tr class="git-drop-target" data-drop-dir="{html.escape(parent)}">'
                    f'<td></td>'
                    f'<td colspan="4"><a href="{up_url}" style="font-weight:600;">⬆️ ..</a> '
                    f'<span class="muted" style="font-size:12px;margin-left:8px;">(Dateien/Ordner hierher ziehen zum Verschieben nach oben)</span></td>'
                    f'</tr>'
                )
            else:
                rows.append(f'<tr><td colspan="4"><a href="{up_url}">⬆️ ..</a></td></tr>')

        IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg", ".bmp", ".ico"}
        last_commits = git_last_commits_for_items(disk_path, current_ref, subpath, items) if branches else {}
        doc_files: dict[str, tuple[str, str]] = {}
        for it in items:
            full_p = f"{subpath.strip('/')}/{it['name']}" if subpath.strip("/") else it["name"]
            is_dir = it["type"] == "tree"
            is_img = (not is_dir) and (Path(it["name"]).suffix.lower() in IMAGE_EXTS)
            c_subj, c_age = last_commits.get(it["name"], ("", "—"))
            if is_dir:
                href = u(request, f"/{owner}/{repo_slug}/tree/{current_ref}/{full_p}")
                icon = "📁"
                link_html = f'<a href="{href}" style="font-weight:600;">{icon} {html.escape(it["name"])}</a>'
            elif is_img:
                href = u(request, f"/{owner}/{repo_slug}/blob/{current_ref}/{full_p}")
                raw_href = u(request, f"/{owner}/{repo_slug}/raw/{current_ref}/{full_p}")
                icon = "🖼️"
                link_html = (
                    f'<a href="{href}" data-raw="{html.escape(raw_href)}" data-name="{html.escape(it["name"])}" '
                    f'onclick="return openGitImageModal(this.dataset.raw, this.dataset.name)">{icon} {html.escape(it["name"])}</a>'
                )
            else:
                href = u(request, f"/{owner}/{repo_slug}/blob/{current_ref}/{full_p}")
                icon = "📄"
                link_html = f'<a href="{href}">{icon} {html.escape(it["name"])}</a>'
                low_name = it["name"].lower()
                if not subpath.strip("/"):
                    if low_name in ("readme.md", "readme.txt", "readme") and "readme" not in doc_files:
                        doc_files["readme"] = (it["name"], git_read_blob(disk_path, current_ref, full_p) or "")
                    elif low_name in ("license", "license.md", "license.txt") and "license" not in doc_files:
                        doc_files["license"] = (it["name"], git_read_blob(disk_path, current_ref, full_p) or "")
                    elif low_name in ("changelog.md", "changelog.txt", "changelog") and "changelog" not in doc_files:
                        doc_files["changelog"] = (it["name"], git_read_blob(disk_path, current_ref, full_p) or "")
                    elif low_name in ("roadmap.md", "roadmap.txt", "roadmap") and "roadmap" not in doc_files:
                        doc_files["roadmap"] = (it["name"], git_read_blob(disk_path, current_ref, full_p) or "")
            if can_manage:
                tr_cls = "git-row-draggable git-drop-target" if is_dir else "git-row-draggable"
                drop_attr = f' data-drop-dir="{html.escape(full_p)}"' if is_dir else ""
                rows.append(f"""
                <tr class="{tr_cls}" draggable="true" data-path="{html.escape(full_p)}"{drop_attr}>
                  <td style="width:36px;"><input type="checkbox" class="git-item-chk" value="{html.escape(full_p)}" onchange="updateGitBulkBar()"></td>
                  <td style="white-space:nowrap;">{link_html}</td>
                  <td class="muted" style="max-width:340px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;" title="{html.escape(c_subj)}">{html.escape(c_subj or '—')}</td>
                  <td class="muted" style="text-align:right;white-space:nowrap;">{html.escape(c_age)}</td>
                  <td class="muted" style="text-align:right;white-space:nowrap;">{html.escape(it['size'])}</td>
                </tr>
                """)
            else:
                rows.append(f"""
                <tr>
                  <td style="white-space:nowrap;">{link_html}</td>
                  <td class="muted" style="max-width:340px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;" title="{html.escape(c_subj)}">{html.escape(c_subj or '—')}</td>
                  <td class="muted" style="text-align:right;white-space:nowrap;">{html.escape(c_age)}</td>
                  <td class="muted" style="text-align:right;white-space:nowrap;">{html.escape(it['size'])}</td>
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
        if doc_files:
            blob_base = u(request, f"/{owner}/{repo_slug}/blob/{current_ref}")
            raw_base = u(request, f"/{owner}/{repo_slug}/raw/{current_ref}")
            tab_meta = [
                ("readme", "📖", "README"),
                ("license", "⚖️", "LICENSE"),
                ("changelog", "📜", "CHANGELOG"),
                ("roadmap", "🗺️", "ROADMAP"),
            ]
            tab_btns: list[str] = []
            tab_panes: list[str] = []
            first_key = next((k for k, _, _ in tab_meta if k in doc_files), "")
            for k, ic, lbl in tab_meta:
                if k not in doc_files:
                    continue
                fname, content_txt = doc_files[k]
                is_act = (k == first_key)
                tab_btns.append(
                    f'<button type="button" class="doc-tab-btn {"active" if is_act else ""}" '
                    f'data-doc-tab="{k}" onclick="switchRepoDocTab(\'{k}\')">{ic} {lbl} '
                    f'<span class="muted" style="font-size:11px;font-weight:500;">({html.escape(fname)})</span></button>'
                )
                if fname.lower().endswith(".md"):
                    rendered = render_markdown(content_txt, blob_base=blob_base, raw_base=raw_base)
                else:
                    rendered = f'<pre class="code-view" style="white-space:pre-wrap;background:#f8fafc;color:#1e293b;border:1px solid var(--border);">{html.escape(content_txt)}</pre>'
                tab_panes.append(
                    f'<div class="doc-tab-pane" data-doc-pane="{k}" style="display:{"block" if is_act else "none"};">{rendered}</div>'
                )
            edit_doc_btn = (
                '<button type="button" class="btn" style="margin-left:auto;margin-top:6px;margin-bottom:6px;padding:5px 12px;font-size:12px;" onclick="openActiveDocEditor()">✏️ Bearbeiten</button>'
                if can_manage
                else ""
            )
            doc_raw_map = {k: {"file": doc_files[k][0], "content": doc_files[k][1]} for k in doc_files}
            save_file_url = u(request, f"/{owner}/{repo_slug}/save-file")
            preview_md_url = u(request, f"/{owner}/{repo_slug}/preview-md")
            upload_img_url = u(request, f"/{owner}/{repo_slug}/upload-image")
            editor_modal_html = ""
            if can_manage:
                editor_modal_html = f"""
                <div id="gitMdEditorModal" class="sal-modal-backdrop" onclick="if(event.target===this) closeGitMdEditor()">
                  <div class="sal-ed-modal-box">
                    <div class="sal-ed-head">
                      <span id="gitEdTitle" style="font-weight:700;font-size:15px;">✏️ Bearbeiten</span>
                      <div style="display:flex;gap:8px;align-items:center;">
                        <button type="button" id="gitEdTabWrite" class="btn btn-primary" style="padding:5px 11px;font-size:12px;" onclick="setGitEdMode('write')">✏️ Editor</button>
                        <button type="button" id="gitEdTabPrev" class="btn btn-ghost" style="padding:5px 11px;font-size:12px;" onclick="setGitEdMode('preview')">👁️ Live-Vorschau</button>
                        <button type="button" class="btn btn-ghost" style="padding:5px 10px;font-size:12px;" onclick="closeGitMdEditor()">✕</button>
                      </div>
                    </div>
                    <div id="gitEdToolbar" class="sal-ed-toolbar">
                      <button type="button" class="sal-ed-btn" title="Überschrift 1" onclick="mdWrap('# ', '')">H1</button>
                      <button type="button" class="sal-ed-btn" title="Überschrift 2" onclick="mdWrap('## ', '')">H2</button>
                      <button type="button" class="sal-ed-btn" title="Überschrift 3" onclick="mdWrap('### ', '')">H3</button>
                      <button type="button" class="sal-ed-btn" title="Fett" onclick="mdWrap('**', '**')"><b>B</b></button>
                      <button type="button" class="sal-ed-btn" title="Kursiv" onclick="mdWrap('*', '*')"><i>I</i></button>
                      <button type="button" class="sal-ed-btn" title="Inline-Code" onclick="mdWrap('`', '`')">&lt;/&gt;</button>
                      <button type="button" class="sal-ed-btn" title="Code-Block" onclick="mdWrap('\\n```\\n', '\\n```\\n')">Code-Block</button>
                      <button type="button" class="sal-ed-btn" title="Liste" onclick="mdWrap('- ', '')">• Liste</button>
                      <button type="button" class="sal-ed-btn" title="Zitat" onclick="mdWrap('> ', '')">❝ Zitat</button>
                      <button type="button" class="sal-ed-btn" title="Tabelle" onclick="mdInsert('\\n| Spalte 1 | Spalte 2 |\\n| :--- | :--- |\\n| Wert 1 | Wert 2 |\\n')">⊞ Tabelle</button>
                      <button type="button" class="sal-ed-btn" title="Link" onclick="mdWrap('[', '](https://)')">🔗 Link</button>
                      <button type="button" class="sal-ed-btn" style="background:#eff6ff;border-color:#93c5fd;color:#1d4ed8;" title="Zentrieren" onclick="mdWrap('<p align=\"center\">\\n', '\\n</p>')">↔️ Zentrieren</button>
                      <button type="button" class="sal-ed-btn" style="background:#f0fdf4;border-color:#86efac;color:#166534;" title="Bild einfügen oder hochladen" onclick="toggleGitEdImgBar()">🖼️ Bild einfügen</button>
                    </div>
                    <div id="gitEdImgBar" style="display:none;padding:10px 16px;background:#f0fdf4;border-bottom:1px solid #bbf7d0;">
                      <div style="display:flex;gap:10px;flex-wrap:wrap;align-items:flex-end;">
                        <div style="flex:1;min-width:220px;">
                          <label style="font-size:12px;">Bild hochladen (landet in <code>assets/</code>)</label>
                          <input type="file" id="gitEdImgFile" accept="image/*" style="font-size:12px;padding:5px;">
                        </div>
                        <div style="flex:1;min-width:200px;">
                          <label style="font-size:12px;">Oder Bild-URL / Pfad</label>
                          <input type="text" id="gitEdImgUrl" placeholder="assets/bild.png oder https://..." style="padding:6px 10px;font-size:13px;">
                        </div>
                        <div style="width:95px;">
                          <label style="font-size:12px;">Breite (px)</label>
                          <input type="text" id="gitEdImgWidth" placeholder="z. B. 600" style="padding:6px 8px;font-size:13px;">
                        </div>
                        <label style="display:flex;align-items:center;gap:6px;margin:0 0 6px 0;font-size:12px;cursor:pointer;">
                          <input type="checkbox" id="gitEdImgCenter" checked> Zentriert
                        </label>
                        <button type="button" id="gitEdImgInsertBtn" class="btn btn-primary" style="padding:6px 12px;font-size:12px;" onclick="insertGitEdImage()">✅ Einfügen</button>
                      </div>
                      <div id="gitEdImgStatus" class="muted" style="margin-top:6px;font-size:12px;"></div>
                    </div>
                    <div class="sal-ed-body">
                      <textarea id="gitEdTextarea" class="sal-ed-textarea"></textarea>
                      <div id="gitEdPreviewPane" style="display:none;padding:8px 4px;"></div>
                    </div>
                    <div class="sal-ed-foot">
                      <div style="flex:1;min-width:220px;">
                        <input type="text" id="gitEdCommitMsg" value="Dokumentation über Web-Editor aktualisiert" placeholder="Commit-Nachricht">
                      </div>
                      <div style="display:flex;gap:10px;align-items:center;">
                        <span id="gitEdStatus" class="muted"></span>
                        <button type="button" class="btn" onclick="closeGitMdEditor()">Abbrechen</button>
                        <button type="button" id="gitEdSaveBtn" class="btn btn-primary" onclick="saveGitMdEditor()">💾 Speichern &amp; Committen</button>
                      </div>
                    </div>
                  </div>
                </div>
                """
            readme_card = f"""
            <div class="card">
              <div class="doc-tabs">{''.join(tab_btns)}{edit_doc_btn}</div>
              {''.join(tab_panes)}
            </div>
            {editor_modal_html}
            <script>
              (function() {{
                var DOC_MAP = {json.dumps(doc_raw_map)};
                var ACTIVE_DOC_KEY = {json.dumps(first_key)};
                var SAVE_URL = {json.dumps(save_file_url)};
                var PREV_URL = {json.dumps(preview_md_url)};
                var IMG_UP_URL = {json.dumps(upload_img_url)};
                var ED_BRANCH = {json.dumps(current_ref)};
                var editingFile = '';

                window.switchRepoDocTab = function(key) {{
                  ACTIVE_DOC_KEY = key;
                  document.querySelectorAll('.doc-tab-btn').forEach(function(b) {{
                    b.classList.toggle('active', b.getAttribute('data-doc-tab') === key);
                  }});
                  document.querySelectorAll('.doc-tab-pane').forEach(function(p) {{
                    p.style.display = p.getAttribute('data-doc-pane') === key ? 'block' : 'none';
                  }});
                }};

                window.openActiveDocEditor = function() {{
                  var info = DOC_MAP[ACTIVE_DOC_KEY];
                  if (!info) return;
                  editingFile = info.file;
                  document.getElementById('gitEdTitle').textContent = '✏️ Bearbeiten: ' + editingFile + ' (' + ED_BRANCH + ')';
                  document.getElementById('gitEdTextarea').value = info.content || '';
                  document.getElementById('gitEdCommitMsg').value = editingFile + ' aktualisiert';
                  document.getElementById('gitEdStatus').textContent = '';
                  setGitEdMode('write');
                  document.getElementById('gitMdEditorModal').classList.add('open');
                }};

                window.closeGitMdEditor = function() {{
                  var m = document.getElementById('gitMdEditorModal');
                  if (m) m.classList.remove('open');
                }};

                window.setGitEdMode = async function(mode) {{
                  var ta = document.getElementById('gitEdTextarea');
                  var pv = document.getElementById('gitEdPreviewPane');
                  var tb = document.getElementById('gitEdToolbar');
                  var bw = document.getElementById('gitEdTabWrite');
                  var bp = document.getElementById('gitEdTabPrev');
                  if (mode === 'preview') {{
                    ta.style.display = 'none';
                    tb.style.display = 'none';
                    document.getElementById('gitEdImgBar').style.display = 'none';
                    pv.style.display = 'block';
                    pv.innerHTML = '<div class="muted">Lade Vorschau...</div>';
                    bw.className = 'btn btn-ghost';
                    bp.className = 'btn btn-primary';
                    try {{
                      var r = await fetch(PREV_URL, {{
                        method: 'POST',
                        headers: {{ 'Content-Type': 'application/json' }},
                        body: JSON.stringify({{ content: ta.value, branch: ED_BRANCH }})
                      }});
                      var d = await r.json();
                      pv.innerHTML = d.html || '';
                    }} catch (err) {{
                      pv.innerHTML = '<div style="color:#dc2626;">Vorschau-Fehler: ' + err + '</div>';
                    }}
                  }} else {{
                    ta.style.display = 'block';
                    tb.style.display = 'flex';
                    pv.style.display = 'none';
                    bw.className = 'btn btn-primary';
                    bp.className = 'btn btn-ghost';
                  }}
                }};

                window.mdWrap = function(before, after) {{
                  var ta = document.getElementById('gitEdTextarea');
                  var s = ta.selectionStart || 0, e = ta.selectionEnd || 0;
                  var sel = ta.value.substring(s, e) || 'Text';
                  ta.value = ta.value.substring(0, s) + before + sel + after + ta.value.substring(e);
                  ta.focus();
                  ta.setSelectionRange(s + before.length, s + before.length + sel.length);
                }};

                window.mdInsert = function(snippet) {{
                  var ta = document.getElementById('gitEdTextarea');
                  var s = ta.selectionStart || ta.value.length;
                  ta.value = ta.value.substring(0, s) + snippet + ta.value.substring(s);
                  ta.focus();
                  ta.setSelectionRange(s + snippet.length, s + snippet.length);
                }};

                window.toggleGitEdImgBar = function() {{
                  var b = document.getElementById('gitEdImgBar');
                  b.style.display = (b.style.display === 'none' || !b.style.display) ? 'block' : 'none';
                }};

                window.insertGitEdImage = async function() {{
                  var fIn = document.getElementById('gitEdImgFile');
                  var uIn = document.getElementById('gitEdImgUrl');
                  var wIn = document.getElementById('gitEdImgWidth');
                  var ctr = document.getElementById('gitEdImgCenter').checked;
                  var st = document.getElementById('gitEdImgStatus');
                  var btn = document.getElementById('gitEdImgInsertBtn');
                  var imgSrc = (uIn.value || '').trim();
                  var alt = 'Bild';

                  if (fIn && fIn.files && fIn.files.length) {{
                    btn.disabled = true;
                    st.textContent = '⏳ Lade Bild in assets/ hoch...';
                    try {{
                      var fd = new FormData();
                      fd.append('file', fIn.files[0]);
                      fd.append('branch', ED_BRANCH);
                      var resp = await fetch(IMG_UP_URL, {{ method: 'POST', body: fd }});
                      var data = await resp.json();
                      if (!resp.ok || !data.ok) throw new Error((data && data.error) || 'Upload fehlgeschlagen');
                      imgSrc = data.path;
                      alt = fIn.files[0].name;
                      fIn.value = '';
                      st.innerHTML = '<span style="color:#166534;">✅ Hochgeladen nach ' + imgSrc + '</span>';
                    }} catch (err) {{
                      st.innerHTML = '<span style="color:#dc2626;">❌ ' + (err.message || err) + '</span>';
                      btn.disabled = false;
                      return;
                    }}
                    btn.disabled = false;
                  }}

                  if (!imgSrc) {{
                    st.innerHTML = '<span style="color:#dc2626;">Bitte Bild-Datei auswählen oder URL eingeben.</span>';
                    return;
                  }}
                  var w = (wIn.value || '').replace(/[^0-9]/g, '');
                  var imgTag = w ? ('<img src="' + imgSrc + '" width="' + w + '" alt="' + alt + '" />') : ('<img src="' + imgSrc + '" alt="' + alt + '" />');
                  var snippet = ctr ? ('\\n<p align="center">\\n  ' + imgTag + '\\n</p>\\n') : ('\\n' + imgTag + '\\n');
                  mdInsert(snippet);
                  uIn.value = '';
                  document.getElementById('gitEdImgBar').style.display = 'none';
                }};

                window.saveGitMdEditor = async function() {{
                  var ta = document.getElementById('gitEdTextarea');
                  var msg = document.getElementById('gitEdCommitMsg').value || (editingFile + ' aktualisiert');
                  var st = document.getElementById('gitEdStatus');
                  var btn = document.getElementById('gitEdSaveBtn');
                  btn.disabled = true;
                  btn.textContent = '⏳ Speichere...';
                  st.textContent = '';
                  try {{
                    var resp = await fetch(SAVE_URL, {{
                      method: 'POST',
                      headers: {{ 'Content-Type': 'application/json' }},
                      body: JSON.stringify({{ filepath: editingFile, content: ta.value, branch: ED_BRANCH, commit_message: msg }})
                    }});
                    var data = await resp.json();
                    if (!resp.ok || !data.ok) throw new Error((data && (data.error || data.detail)) || ('HTTP ' + resp.status));
                    window.location.href = data.redirect || window.location.pathname;
                  }} catch (err) {{
                    st.innerHTML = '<span style="color:#dc2626;font-weight:700;">❌ ' + (err.message || err) + '</span>';
                    btn.disabled = false;
                    btn.textContent = '💾 Speichern & Committen';
                  }}
                }};
              }})();
            </script>
            """

        upload_btn_html = ""
        upload_panel_html = ""
        if can_manage:
            upload_action = u(request, f"/{owner}/{repo_slug}/upload")
            cur_sub = subpath.strip("/")
            upload_btn_html = '<button type="button" class="btn btn-primary" onclick="toggleGitUploadPanel()">📤 Dateien / Ordner hochladen</button>'
            upload_panel_html = f"""
            <div id="gitUploadPanel" class="card" style="display:none;border-color:#93c5fd;background:#f8fbff;">
              <div class="card-head" style="margin-bottom:10px;">
                <div>
                  <h3 style="margin:0;">📤 Mehrere Dateien &amp; Ordner hochladen</h3>
                  <div class="muted">Ziehe beliebige Dateien oder ganze Ordner per Drag &amp; Drop hierher oder wähle sie per Button aus.</div>
                </div>
                <button type="button" class="btn" onclick="toggleGitUploadPanel()">✕ Schließen</button>
              </div>
              <div id="gitDropZone" class="git-dropzone">
                <div style="font-size:28px;margin-bottom:6px;">📂⬆️</div>
                <div style="font-weight:700;margin-bottom:4px;">Dateien oder Ordner hier ablegen (Drag &amp; Drop)</div>
                <div class="muted" style="margin-bottom:12px;">Ordnerstrukturen werden automatisch übernommen (.git wird übersprungen).</div>
                <div style="display:flex;gap:10px;justify-content:center;flex-wrap:wrap;margin-bottom:8px;">
                  <button type="button" class="btn btn-primary" onclick="document.getElementById('gitFolderInput').click()">📁 Ordner zur Liste hinzufügen</button>
                  <button type="button" class="btn" onclick="document.getElementById('gitFilesInput').click()">📄 Dateien zur Liste hinzufügen</button>
                </div>
                <div class="muted" style="font-size:12px;margin-bottom:6px;">💡 Tipp: Beide Buttons sammeln in derselben Liste — oder <strong>Dateien &amp; Ordner im Explorer zusammen markieren und per Drag &amp; Drop hier reinziehen</strong>!</div>
                <label style="display:inline-flex;align-items:center;gap:6px;font-size:12px;color:#475569;cursor:pointer;">
                  <input type="checkbox" id="gitKeepRootFolder" checked style="width:auto;"> Obersten ausgewählten Ordnernamen beibehalten
                </label>
                <input id="gitFilesInput" type="file" multiple style="display:none;">
                <input id="gitFolderInput" type="file" webkitdirectory directory multiple style="display:none;">
              </div>

              <div id="gitQueueWrap" style="display:none;margin-top:14px;">
                <div style="display:flex;align-items:center;justify-content:space-between;margin-bottom:6px;">
                  <strong id="gitQueueSummary">0 Dateien ausgewählt</strong>
                  <button type="button" class="btn" style="padding:4px 10px;font-size:12px;" onclick="clearGitUploadQueue()">🗑️ Liste leeren</button>
                </div>
                <div id="gitUploadList" class="git-upload-list"></div>
              </div>

              <div class="grid-2" style="margin-top:14px;">
                <div>
                  <label>Ziel-Unterordner im Repository (optional)</label>
                  <input type="text" id="gitTargetDir" value="{html.escape(cur_sub)}" placeholder="z. B. src/components (leer = Hauptverzeichnis)">
                </div>
                <div>
                  <label>Commit-Nachricht</label>
                  <input type="text" id="gitCommitMsg" value="Dateien über Web-UI hochgeladen" placeholder="Commit-Nachricht">
                </div>
              </div>
              <div style="display:flex;align-items:center;justify-content:space-between;gap:12px;margin-top:14px;flex-wrap:wrap;">
                <div id="gitUploadStatus" class="muted">Branch: <strong>{html.escape(current_ref)}</strong></div>
                <button type="button" id="gitUploadSubmitBtn" class="btn btn-primary" onclick="submitGitUpload('{html.escape(upload_action)}', '{html.escape(current_ref)}')">🚀 Hochladen &amp; Committen</button>
              </div>
            </div>
            <script>
              (function() {{
                var queue = [];
                function fmtSize(b) {{
                  if (b < 1024) return b + ' B';
                  if (b < 1048576) return (b / 1024).toFixed(1) + ' KB';
                  return (b / 1048576).toFixed(2) + ' MB';
                }}
                function renderQueue() {{
                  var wrap = document.getElementById('gitQueueWrap');
                  var list = document.getElementById('gitUploadList');
                  var sum = document.getElementById('gitQueueSummary');
                  if (!queue.length) {{ wrap.style.display = 'none'; list.innerHTML = ''; return; }}
                  wrap.style.display = 'block';
                  var totalBytes = queue.reduce(function(a, x) {{ return a + (x.file.size || 0); }}, 0);
                  sum.textContent = queue.length + ' Datei(en) ausgewählt (' + fmtSize(totalBytes) + ')';
                  list.innerHTML = queue.map(function(item, idx) {{
                    return '<div class="git-upload-item"><span>📄 ' + item.relPath.replace(/</g, '&lt;') + '</span><span class="muted">' + fmtSize(item.file.size || 0) + ' <button type="button" style="border:none;background:none;color:#dc2626;cursor:pointer;font-weight:700;margin-left:6px;" onclick="removeGitQueueItem(' + idx + ')">✕</button></span></div>';
                  }}).join('');
                }}
                window.toggleGitUploadPanel = function() {{
                  var p = document.getElementById('gitUploadPanel');
                  if (p) p.style.display = (p.style.display === 'none' || !p.style.display) ? 'block' : 'none';
                }};
                window.clearGitUploadQueue = function() {{ queue = []; renderQueue(); }};
                window.removeGitQueueItem = function(idx) {{ queue.splice(idx, 1); renderQueue(); }};

                function addFileWithPath(file, relPath) {{
                  var clean = (relPath || file.webkitRelativePath || file.name || '').replace(/\\\\/g, '/').replace(/^\\/+/, '');
                  if (!clean || clean.indexOf('/.git/') !== -1 || clean.indexOf('.git/') === 0) return;
                  if (!queue.some(function(x) {{ return x.relPath === clean; }})) {{
                    queue.push({{ file: file, relPath: clean }});
                  }}
                }}

                function traverseEntry(entry, prefix) {{
                  return new Promise(function(resolve) {{
                    if (!entry) return resolve();
                    if (entry.isFile) {{
                      entry.file(function(f) {{
                        addFileWithPath(f, (prefix ? prefix + '/' : '') + f.name);
                        resolve();
                      }}, function() {{ resolve(); }});
                    }} else if (entry.isDirectory) {{
                      if (entry.name === '.git' || entry.name === '__pycache__') return resolve();
                      var reader = entry.createReader();
                      var allEntries = [];
                      function readBatch() {{
                        reader.readEntries(function(batch) {{
                          if (!batch.length) {{
                            Promise.all(allEntries.map(function(e) {{
                              return traverseEntry(e, (prefix ? prefix + '/' : '') + entry.name);
                            }})).then(resolve);
                          }} else {{
                            allEntries = allEntries.concat(Array.prototype.slice.call(batch));
                            readBatch();
                          }}
                        }}, function() {{ resolve(); }});
                      }}
                      readBatch();
                    }} else {{
                      resolve();
                    }}
                  }});
                }}

                var dz = document.getElementById('gitDropZone');
                var fIn = document.getElementById('gitFilesInput');
                var dIn = document.getElementById('gitFolderInput');
                if (fIn) fIn.addEventListener('change', function(e) {{
                  Array.prototype.forEach.call(e.target.files || [], function(f) {{ addFileWithPath(f, f.name); }});
                  renderQueue();
                  e.target.value = '';
                }});
                if (dIn) dIn.addEventListener('change', function(e) {{
                  var keepRoot = !!(document.getElementById('gitKeepRootFolder') && document.getElementById('gitKeepRootFolder').checked);
                  Array.prototype.forEach.call(e.target.files || [], function(f) {{
                    var rp = f.webkitRelativePath || f.name;
                    if (!keepRoot && rp.indexOf('/') !== -1) rp = rp.slice(rp.indexOf('/') + 1);
                    addFileWithPath(f, rp);
                  }});
                  renderQueue();
                  e.target.value = '';
                }});
                if (dz) {{
                  ['dragenter', 'dragover'].forEach(function(ev) {{
                    dz.addEventListener(ev, function(e) {{ e.preventDefault(); e.stopPropagation(); dz.classList.add('dragover'); }});
                  }});
                  ['dragleave', 'drop'].forEach(function(ev) {{
                    dz.addEventListener(ev, function(e) {{ e.preventDefault(); e.stopPropagation(); dz.classList.remove('dragover'); }});
                  }});
                  dz.addEventListener('drop', function(e) {{
                    var items = e.dataTransfer && e.dataTransfer.items;
                    if (items && items.length && items[0].webkitGetAsEntry) {{
                      var jobs = [];
                      for (var i = 0; i < items.length; i++) {{
                        var ent = items[i].webkitGetAsEntry();
                        if (ent) jobs.push(traverseEntry(ent, ''));
                      }}
                      Promise.all(jobs).then(renderQueue);
                    }} else {{
                      Array.prototype.forEach.call((e.dataTransfer && e.dataTransfer.files) || [], function(f) {{
                        addFileWithPath(f, f.name);
                      }});
                      renderQueue();
                    }}
                  }});
                }}

                window.submitGitUpload = async function(url, branch) {{
                  var st = document.getElementById('gitUploadStatus');
                  var btn = document.getElementById('gitUploadSubmitBtn');
                  if (!queue.length) {{
                    st.innerHTML = '<span style="color:#dc2626;">Bitte zuerst mindestens eine Datei oder einen Ordner auswählen.</span>';
                    return;
                  }}
                  btn.disabled = true;
                  btn.textContent = '⏳ Wird hochgeladen...';
                  st.textContent = 'Lade ' + queue.length + ' Datei(en) hoch und erstelle Git-Commit...';
                  try {{
                    var fd = new FormData();
                    fd.append('branch', branch);
                    fd.append('target_dir', (document.getElementById('gitTargetDir').value || '').trim());
                    fd.append('commit_message', (document.getElementById('gitCommitMsg').value || 'Dateien über Web-UI hochgeladen').trim());
                    queue.forEach(function(item) {{
                      fd.append('files', item.file, item.file.name);
                      fd.append('relative_paths', item.relPath);
                    }});
                    var resp = await fetch(url, {{ method: 'POST', body: fd }});
                    var data = await resp.json();
                    if (!resp.ok || !data.ok) {{
                      throw new Error((data && (data.error || data.detail)) || ('HTTP ' + resp.status));
                    }}
                    st.innerHTML = '<span style="color:#16a34a;font-weight:700;">✅ ' + data.message + '</span>';
                    window.location.href = data.redirect || window.location.pathname;
                  }} catch (err) {{
                    st.innerHTML = '<span style="color:#dc2626;font-weight:700;">❌ Fehler: ' + (err.message || err) + '</span>';
                    btn.disabled = false;
                    btn.textContent = '🚀 Hochladen & Committen';
                  }}
                }};
              }})();
            </script>
            """

        bulk_bar_html = ""
        file_mgr_js = ""
        if can_manage:
            del_url = u(request, f"/{owner}/{repo_slug}/delete-paths")
            mov_url = u(request, f"/{owner}/{repo_slug}/move-paths")
            bulk_bar_html = """
            <div id="gitBulkBar" class="git-bulk-bar">
              <div>
                <strong id="gitBulkCount" style="color:#991b1b;">0 ausgewählt</strong>
                <span class="muted" style="margin-left:8px;">Tipp: Ziehe ausgewählte Zeilen per Drag &amp; Drop auf einen Ordner oder <code>⬆️ ..</code> zum Verschieben.</span>
              </div>
              <div style="display:flex;gap:8px;align-items:center;">
                <span id="gitBulkStatus" class="muted"></span>
                <button type="button" id="gitBulkDeleteBtn" class="btn btn-danger" onclick="deleteSelectedGitPaths()">🗑️ Ausgewählte löschen</button>
              </div>
            </div>
            """
            file_mgr_js = f"""
            <script>
              (function() {{
                var DEL_URL = {json.dumps(del_url)};
                var MOV_URL = {json.dumps(mov_url)};
                var CUR_BRANCH = {json.dumps(current_ref)};
                var draggedPaths = [];

                function getSelectedPaths() {{
                  return Array.prototype.slice.call(document.querySelectorAll('.git-item-chk:checked')).map(function(c) {{ return c.value; }});
                }}

                window.toggleAllGitItems = function(master) {{
                  document.querySelectorAll('.git-item-chk').forEach(function(c) {{ c.checked = !!master.checked; }});
                  updateGitBulkBar();
                }};

                window.updateGitBulkBar = function() {{
                  var sel = getSelectedPaths();
                  var bar = document.getElementById('gitBulkBar');
                  var cnt = document.getElementById('gitBulkCount');
                  if (!bar || !cnt) return;
                  if (sel.length) {{
                    bar.classList.add('open');
                    cnt.textContent = sel.length + ' Element(e) ausgewählt';
                  }} else {{
                    bar.classList.remove('open');
                  }}
                }};

                window.deleteSelectedGitPaths = async function() {{
                  var sel = getSelectedPaths();
                  if (!sel.length) return;
                  if (!confirm(sel.length + ' ausgewählte Datei(en)/Ordner dauerhaft aus Branch "' + CUR_BRANCH + '" löschen?')) return;
                  var btn = document.getElementById('gitBulkDeleteBtn');
                  var st = document.getElementById('gitBulkStatus');
                  btn.disabled = true;
                  btn.textContent = '⏳ Lösche...';
                  if (st) st.textContent = '';
                  try {{
                    var resp = await fetch(DEL_URL, {{
                      method: 'POST',
                      headers: {{ 'Content-Type': 'application/json' }},
                      body: JSON.stringify({{ paths: sel, branch: CUR_BRANCH, commit_message: 'Dateien/Ordner über Web-UI gelöscht' }})
                    }});
                    var data = await resp.json();
                    if (!resp.ok || !data.ok) throw new Error((data && (data.error || data.detail)) || ('HTTP ' + resp.status));
                    window.location.href = data.redirect || window.location.pathname;
                  }} catch (err) {{
                    if (st) st.innerHTML = '<span style="color:#dc2626;font-weight:700;">❌ ' + (err.message || err) + '</span>';
                    btn.disabled = false;
                    btn.textContent = '🗑️ Ausgewählte löschen';
                  }}
                }};

                async function movePathsToDir(paths, destDir) {{
                  if (!paths.length) return;
                  var targetLabel = destDir ? ('/' + destDir) : 'Hauptverzeichnis (/)';
                  try {{
                    var resp = await fetch(MOV_URL, {{
                      method: 'POST',
                      headers: {{ 'Content-Type': 'application/json' }},
                      body: JSON.stringify({{ paths: paths, dest_dir: destDir, branch: CUR_BRANCH, commit_message: 'Verschoben nach ' + targetLabel }})
                    }});
                    var data = await resp.json();
                    if (!resp.ok || !data.ok) throw new Error((data && (data.error || data.detail)) || ('HTTP ' + resp.status));
                    window.location.href = data.redirect || window.location.pathname;
                  }} catch (err) {{
                    alert('Verschieben fehlgeschlagen: ' + (err.message || err));
                  }}
                }}

                document.querySelectorAll('tr.git-row-draggable').forEach(function(tr) {{
                  tr.addEventListener('dragstart', function(e) {{
                    var p = tr.getAttribute('data-path');
                    var sel = getSelectedPaths();
                    draggedPaths = (sel.length && sel.indexOf(p) !== -1) ? sel : [p];
                    tr.classList.add('git-row-dragging');
                    try {{ e.dataTransfer.setData('text/plain', JSON.stringify(draggedPaths)); }} catch (_) {{}}
                    e.dataTransfer.effectAllowed = 'move';
                  }});
                  tr.addEventListener('dragend', function() {{
                    tr.classList.remove('git-row-dragging');
                    document.querySelectorAll('.git-drop-hover').forEach(function(el) {{ el.classList.remove('git-drop-hover'); }});
                    draggedPaths = [];
                  }});
                }});

                document.querySelectorAll('tr.git-drop-target').forEach(function(tr) {{
                  tr.addEventListener('dragover', function(e) {{
                    if (!draggedPaths.length) return;
                    e.preventDefault();
                    e.dataTransfer.dropEffect = 'move';
                    tr.classList.add('git-drop-hover');
                  }});
                  tr.addEventListener('dragleave', function() {{
                    tr.classList.remove('git-drop-hover');
                  }});
                  tr.addEventListener('drop', function(e) {{
                    if (!draggedPaths.length) return;
                    e.preventDefault();
                    e.stopPropagation();
                    tr.classList.remove('git-drop-hover');
                    var destDir = tr.getAttribute('data-drop-dir') || '';
                    var toMove = draggedPaths.slice();
                    draggedPaths = [];
                    movePathsToDir(toMove, destDir);
                  }});
                }});
              }})();
            </script>
            """

        table_head = (
            '<thead><tr><th style="width:36px;"><input type="checkbox" title="Alle auswählen" onchange="toggleAllGitItems(this)"></th><th>Name</th><th>Letzte Änderung</th><th style="text-align:right;">Geändert</th><th style="text-align:right;">Größe</th></tr></thead>'
            if can_manage
            else '<thead><tr><th>Name</th><th>Letzte Änderung</th><th style="text-align:right;">Geändert</th><th style="text-align:right;">Größe</th></tr></thead>'
        )

        body = _wrap_repo_with_profile(request, db, user, repo, f"""
        {_repo_header_html(request, repo, can_manage, 'code')}
        {upload_panel_html}
        <div class="card">
          <div class="card-head">
            <div style="display:flex;align-items:center;gap:10px;">
              <strong>Branch:</strong>
              <select style="width:auto;" onchange="location.href='{u(request, f'/{owner}/{repo_slug}/tree/')}' + this.value + '/'">{branch_opts}</select>
              <span class="muted">/{html.escape(subpath.strip('/'))}</span>
            </div>
            {upload_btn_html}
          </div>
          {bulk_bar_html}
          {empty_hint if not branches else f'<table>{table_head}<tbody>{"".join(rows)}</tbody></table>'}
        </div>
        {file_mgr_js}
        {readme_card}
        """)
        return render_page(request, f"{owner}/{repo.name}", body, user, flash=err or msg, flash_type="err" if err else "ok")


@app.post("/{owner}/{repo_slug}/delete-paths")
async def repo_delete_paths(request: Request, owner: str, repo_slug: str):
    payload = await request.json()
    raw_paths = payload.get("paths") or []
    branch = str(payload.get("branch") or "main")
    commit_message = str(payload.get("commit_message") or "Dateien/Ordner über Web-UI gelöscht")

    with SessionLocal() as db:
        user, repo, can_manage = _load_repo_for_view(request, db, owner, repo_slug)
        if not user or not repo or not can_manage:
            return JSONResponse({"ok": False, "error": "Keine Berechtigung."}, status_code=403)
        repo_id = repo.id
        owner_username = repo.owner.username
        slug = repo.slug
        default_branch = repo.default_branch or "main"
        auto_push = bool(repo.mirror_auto_push and repo.mirror_url)
        author_name = user.display_name or user.username
        author_email = user.email or f"{user.username}@sal-git.local"

    target_branch = re.sub(r"[^A-Za-z0-9._/-]+", "", (branch or default_branch).strip()) or default_branch
    disk_path = repo_disk_path(owner_username, slug)
    tmp_work = REPOS_ROOT / ".tmp_del" / f"{slugify(owner_username)}_{slugify(slug)}_{secrets.token_hex(6)}"
    try:
        tmp_work.mkdir(parents=True, exist_ok=True)
        subprocess.run(["git", "clone", "--branch", target_branch, "--single-branch", str(disk_path), str(tmp_work)], check=True, capture_output=True, text=True)
        subprocess.run(["git", "config", "user.name", author_name], cwd=str(tmp_work), check=True, capture_output=True)
        subprocess.run(["git", "config", "user.email", author_email], cwd=str(tmp_work), check=True, capture_output=True)

        work_resolved = tmp_work.resolve()
        removed = 0
        for rp in raw_paths:
            parts = [p for p in str(rp or "").replace("\\", "/").split("/") if p and p not in (".", "..")]
            if not parts or ".git" in parts:
                continue
            target = (tmp_work.joinpath(*parts)).resolve()
            if work_resolved not in target.parents or not target.exists():
                continue
            if target.is_dir():
                shutil.rmtree(target)
            else:
                target.unlink()
            removed += 1

        if removed == 0:
            return JSONResponse({"ok": False, "error": "Keine gültigen Dateien/Ordner gefunden."}, status_code=400)

        subprocess.run(["git", "add", "-A"], cwd=str(tmp_work), check=True, capture_output=True, text=True)
        subprocess.run(["git", "commit", "-m", commit_message.strip()[:300]], cwd=str(tmp_work), check=True, capture_output=True, text=True)
        subprocess.run(["git", "push", "origin", target_branch], cwd=str(tmp_work), check=True, capture_output=True, text=True)
        if auto_push:
            threading.Thread(target=run_mirror_push, args=(repo_id,), daemon=True).start()

        redir = u(request, f"/{owner}/{repo_slug}")
        return JSONResponse({
            "ok": True,
            "message": f"{removed} Element(e) gelöscht.",
            "redirect": f"{redir}?msg={urllib.parse.quote(f'{removed} Element(e) erfolgreich gelöscht')}",
        })
    except subprocess.CalledProcessError as exc:
        return JSONResponse({"ok": False, "error": f"Git-Fehler: {(exc.stderr or exc.stdout or str(exc))[:400]}"}, status_code=500)
    finally:
        shutil.rmtree(tmp_work, ignore_errors=True)


@app.post("/{owner}/{repo_slug}/move-paths")
async def repo_move_paths(request: Request, owner: str, repo_slug: str):
    payload = await request.json()
    raw_paths = payload.get("paths") or []
    dest_dir = str(payload.get("dest_dir") or "")
    branch = str(payload.get("branch") or "main")
    commit_message = str(payload.get("commit_message") or "Dateien/Ordner verschoben")

    with SessionLocal() as db:
        user, repo, can_manage = _load_repo_for_view(request, db, owner, repo_slug)
        if not user or not repo or not can_manage:
            return JSONResponse({"ok": False, "error": "Keine Berechtigung."}, status_code=403)
        repo_id = repo.id
        owner_username = repo.owner.username
        slug = repo.slug
        default_branch = repo.default_branch or "main"
        auto_push = bool(repo.mirror_auto_push and repo.mirror_url)
        author_name = user.display_name or user.username
        author_email = user.email or f"{user.username}@sal-git.local"

    target_branch = re.sub(r"[^A-Za-z0-9._/-]+", "", (branch or default_branch).strip()) or default_branch
    disk_path = repo_disk_path(owner_username, slug)
    dest_parts = [p for p in dest_dir.replace("\\", "/").split("/") if p and p not in (".", "..", ".git")]
    tmp_work = REPOS_ROOT / ".tmp_mov" / f"{slugify(owner_username)}_{slugify(slug)}_{secrets.token_hex(6)}"
    try:
        tmp_work.mkdir(parents=True, exist_ok=True)
        subprocess.run(["git", "clone", "--branch", target_branch, "--single-branch", str(disk_path), str(tmp_work)], check=True, capture_output=True, text=True)
        subprocess.run(["git", "config", "user.name", author_name], cwd=str(tmp_work), check=True, capture_output=True)
        subprocess.run(["git", "config", "user.email", author_email], cwd=str(tmp_work), check=True, capture_output=True)

        work_resolved = tmp_work.resolve()
        dest_folder = (tmp_work.joinpath(*dest_parts)).resolve() if dest_parts else work_resolved
        if dest_folder != work_resolved and work_resolved not in dest_folder.parents:
            return JSONResponse({"ok": False, "error": "Ungültiger Zielordner."}, status_code=400)
        dest_folder.mkdir(parents=True, exist_ok=True)

        moved = 0
        for rp in raw_paths:
            parts = [p for p in str(rp or "").replace("\\", "/").split("/") if p and p not in (".", "..")]
            if not parts or ".git" in parts:
                continue
            src_p = (tmp_work.joinpath(*parts)).resolve()
            if work_resolved not in src_p.parents or not src_p.exists():
                continue
            dst_p = (dest_folder / src_p.name).resolve()
            if dst_p == src_p:
                continue
            if src_p.is_dir() and (dst_p == src_p or src_p in dst_p.parents):
                continue
            if dst_p.exists():
                if dst_p.is_dir():
                    shutil.rmtree(dst_p)
                else:
                    dst_p.unlink()
            shutil.move(str(src_p), str(dst_p))
            moved += 1

        if moved == 0:
            return JSONResponse({"ok": False, "error": "Keine Elemente verschoben (Quelle und Ziel identisch oder ungültig)."}, status_code=400)

        subprocess.run(["git", "add", "-A"], cwd=str(tmp_work), check=True, capture_output=True, text=True)
        subprocess.run(["git", "commit", "-m", commit_message.strip()[:300]], cwd=str(tmp_work), check=True, capture_output=True, text=True)
        subprocess.run(["git", "push", "origin", target_branch], cwd=str(tmp_work), check=True, capture_output=True, text=True)
        if auto_push:
            threading.Thread(target=run_mirror_push, args=(repo_id,), daemon=True).start()

        redir = u(request, f"/{owner}/{repo_slug}/tree/{target_branch}/{'/'.join(dest_parts)}") if dest_parts else u(request, f"/{owner}/{repo_slug}")
        return JSONResponse({
            "ok": True,
            "message": f"{moved} Element(e) verschoben.",
            "redirect": f"{redir}?msg={urllib.parse.quote(f'{moved} Element(e) erfolgreich verschoben')}",
        })
    except subprocess.CalledProcessError as exc:
        return JSONResponse({"ok": False, "error": f"Git-Fehler: {(exc.stderr or exc.stdout or str(exc))[:400]}"}, status_code=500)
    finally:
        shutil.rmtree(tmp_work, ignore_errors=True)


@app.post("/{owner}/{repo_slug}/upload")
async def repo_upload_files(
    request: Request,
    owner: str,
    repo_slug: str,
    files: list[UploadFile] = File(...),
    relative_paths: list[str] = Form(default=[]),
    branch: str = Form("main"),
    target_dir: str = Form(""),
    commit_message: str = Form("Dateien über Web-UI hochgeladen"),
):
    with SessionLocal() as db:
        user, repo, can_manage = _load_repo_for_view(request, db, owner, repo_slug)
        if not user or not repo or not can_manage:
            return JSONResponse({"ok": False, "error": "Keine Berechtigung zum Hochladen."}, status_code=403)
        repo_id = repo.id
        owner_username = repo.owner.username
        slug = repo.slug
        default_branch = repo.default_branch or "main"
        auto_push = bool(repo.mirror_auto_push and repo.mirror_url)
        author_name = user.display_name or user.username
        author_email = user.email or f"{user.username}@sal-git.local"

    target_branch = re.sub(r"[^A-Za-z0-9._/-]+", "", (branch or default_branch).strip()) or default_branch
    disk_path = repo_disk_path(owner_username, slug)
    if not disk_path.exists():
        init_bare_repo(owner_username, slug, target_branch)

    clean_prefix_parts = [p for p in (target_dir or "").replace("\\", "/").split("/") if p and p not in (".", "..", ".git")]
    tmp_work = REPOS_ROOT / ".tmp_upload" / f"{slugify(owner_username)}_{slugify(slug)}_{secrets.token_hex(6)}"
    try:
        tmp_work.mkdir(parents=True, exist_ok=True)
        branches = git_list_branches(disk_path)
        if target_branch in branches:
            subprocess.run(["git", "clone", "--branch", target_branch, "--single-branch", str(disk_path), str(tmp_work)], check=True, capture_output=True, text=True)
        elif branches:
            subprocess.run(["git", "clone", str(disk_path), str(tmp_work)], check=True, capture_output=True, text=True)
            subprocess.run(["git", "checkout", "-b", target_branch], cwd=str(tmp_work), check=True, capture_output=True, text=True)
        else:
            subprocess.run(["git", "init", f"--initial-branch={target_branch}"], cwd=str(tmp_work), check=True, capture_output=True, text=True)
            subprocess.run(["git", "remote", "add", "origin", str(disk_path)], cwd=str(tmp_work), check=True, capture_output=True, text=True)

        subprocess.run(["git", "config", "user.name", author_name], cwd=str(tmp_work), check=True, capture_output=True)
        subprocess.run(["git", "config", "user.email", author_email], cwd=str(tmp_work), check=True, capture_output=True)

        written = 0
        work_resolved = tmp_work.resolve()
        for idx, up in enumerate(files):
            raw_rel = relative_paths[idx] if idx < len(relative_paths) and relative_paths[idx] else (up.filename or "")
            rel_parts = [p for p in raw_rel.replace("\\", "/").split("/") if p and p not in (".", "..")]
            if not rel_parts or ".git" in rel_parts:
                continue
            dest = (tmp_work.joinpath(*(clean_prefix_parts + rel_parts))).resolve()
            if work_resolved not in dest.parents:
                continue
            dest.parent.mkdir(parents=True, exist_ok=True)
            content = await up.read()
            dest.write_bytes(content)
            written += 1

        if written == 0:
            return JSONResponse({"ok": False, "error": "Keine gültigen Dateien zum Hochladen gefunden."}, status_code=400)

        subprocess.run(["git", "add", "-A"], cwd=str(tmp_work), check=True, capture_output=True, text=True)
        st = subprocess.run(["git", "status", "--porcelain"], cwd=str(tmp_work), check=True, capture_output=True, text=True)
        if not st.stdout.strip():
            return JSONResponse({
                "ok": True,
                "message": "Dateien sind bereits unverändert im Repository vorhanden.",
                "redirect": u(request, f"/{owner}/{repo_slug}"),
            })

        msg_clean = (commit_message or "Dateien über Web-UI hochgeladen").strip()[:300]
        subprocess.run(["git", "commit", "-m", msg_clean], cwd=str(tmp_work), check=True, capture_output=True, text=True)
        subprocess.run(["git", "push", "-u", "origin", target_branch], cwd=str(tmp_work), check=True, capture_output=True, text=True)

        if auto_push:
            threading.Thread(target=run_mirror_push, args=(repo_id,), daemon=True).start()

        redir = u(request, f"/{owner}/{repo_slug}/tree/{target_branch}/{'/'.join(clean_prefix_parts)}") if clean_prefix_parts else u(request, f"/{owner}/{repo_slug}")
        return JSONResponse({
            "ok": True,
            "message": f"{written} Datei(en) erfolgreich hochgeladen & committet!",
            "redirect": f"{redir}?msg={urllib.parse.quote(f'{written} Datei(en) hochgeladen & committet!')}",
        })
    except subprocess.CalledProcessError as exc:
        err_msg = (exc.stderr or exc.stdout or str(exc))[:400]
        return JSONResponse({"ok": False, "error": f"Git-Fehler: {err_msg}"}, status_code=500)
    finally:
        shutil.rmtree(tmp_work, ignore_errors=True)


@app.post("/{owner}/{repo_slug}/preview-md")
async def repo_preview_md(request: Request, owner: str, repo_slug: str):
    payload = await request.json()
    content = str(payload.get("content") or "")
    branch = str(payload.get("branch") or "main")
    with SessionLocal() as db:
        _, repo, _ = _load_repo_for_view(request, db, owner, repo_slug)
        if not repo:
            return JSONResponse({"ok": False, "error": "Nicht gefunden"}, status_code=404)
    blob_base = u(request, f"/{owner}/{repo_slug}/blob/{branch}")
    raw_base = u(request, f"/{owner}/{repo_slug}/raw/{branch}")
    return JSONResponse({"ok": True, "html": render_markdown(content, blob_base=blob_base, raw_base=raw_base)})


@app.post("/{owner}/{repo_slug}/upload-image")
async def repo_upload_editor_image(
    request: Request,
    owner: str,
    repo_slug: str,
    file: UploadFile = File(...),
    branch: str = Form("main"),
):
    with SessionLocal() as db:
        user, repo, can_manage = _load_repo_for_view(request, db, owner, repo_slug)
        if not user or not repo or not can_manage:
            return JSONResponse({"ok": False, "error": "Keine Berechtigung."}, status_code=403)
        repo_id = repo.id
        owner_username = repo.owner.username
        slug = repo.slug
        default_branch = repo.default_branch or "main"
        auto_push = bool(repo.mirror_auto_push and repo.mirror_url)
        author_name = user.display_name or user.username
        author_email = user.email or f"{user.username}@sal-git.local"

    ext = Path(file.filename or "image.png").suffix.lower()
    if ext not in {".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg", ".bmp"}:
        return JSONResponse({"ok": False, "error": "Nur Bilddateien (.png, .jpg, .gif, .webp, .svg) erlaubt."}, status_code=400)
    safe_stem = slugify(Path(file.filename or "image").stem)
    rel_path = f"assets/{safe_stem}{ext}"
    target_branch = re.sub(r"[^A-Za-z0-9._/-]+", "", (branch or default_branch).strip()) or default_branch
    disk_path = repo_disk_path(owner_username, slug)
    tmp_work = REPOS_ROOT / ".tmp_img" / f"{slugify(owner_username)}_{slugify(slug)}_{secrets.token_hex(6)}"
    try:
        tmp_work.mkdir(parents=True, exist_ok=True)
        branches = git_list_branches(disk_path)
        if target_branch in branches:
            subprocess.run(["git", "clone", "--branch", target_branch, "--single-branch", str(disk_path), str(tmp_work)], check=True, capture_output=True, text=True)
        else:
            subprocess.run(["git", "init", f"--initial-branch={target_branch}"], cwd=str(tmp_work), check=True, capture_output=True, text=True)
            subprocess.run(["git", "remote", "add", "origin", str(disk_path)], cwd=str(tmp_work), check=True, capture_output=True, text=True)
        subprocess.run(["git", "config", "user.name", author_name], cwd=str(tmp_work), check=True, capture_output=True)
        subprocess.run(["git", "config", "user.email", author_email], cwd=str(tmp_work), check=True, capture_output=True)

        dest = tmp_work / rel_path
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(await file.read())
        subprocess.run(["git", "add", rel_path], cwd=str(tmp_work), check=True, capture_output=True, text=True)
        st = subprocess.run(["git", "status", "--porcelain"], cwd=str(tmp_work), check=True, capture_output=True, text=True)
        if st.stdout.strip():
            subprocess.run(["git", "commit", "-m", f"Bild hochgeladen: {rel_path}"], cwd=str(tmp_work), check=True, capture_output=True, text=True)
            subprocess.run(["git", "push", "-u", "origin", target_branch], cwd=str(tmp_work), check=True, capture_output=True, text=True)
            if auto_push:
                threading.Thread(target=run_mirror_push, args=(repo_id,), daemon=True).start()
        return JSONResponse({"ok": True, "path": rel_path})
    except subprocess.CalledProcessError as exc:
        return JSONResponse({"ok": False, "error": f"Git-Fehler: {(exc.stderr or exc.stdout or str(exc))[:300]}"}, status_code=500)
    finally:
        shutil.rmtree(tmp_work, ignore_errors=True)


@app.post("/{owner}/{repo_slug}/save-file")
async def repo_save_file(request: Request, owner: str, repo_slug: str):
    payload = await request.json()
    filepath = str(payload.get("filepath") or "").strip()
    content = str(payload.get("content") or "")
    branch = str(payload.get("branch") or "main")
    commit_message = str(payload.get("commit_message") or f"{filepath} aktualisiert")

    with SessionLocal() as db:
        user, repo, can_manage = _load_repo_for_view(request, db, owner, repo_slug)
        if not user or not repo or not can_manage:
            return JSONResponse({"ok": False, "error": "Keine Berechtigung."}, status_code=403)
        repo_id = repo.id
        owner_username = repo.owner.username
        slug = repo.slug
        default_branch = repo.default_branch or "main"
        auto_push = bool(repo.mirror_auto_push and repo.mirror_url)
        author_name = user.display_name or user.username
        author_email = user.email or f"{user.username}@sal-git.local"

    parts = [p for p in filepath.replace("\\", "/").split("/") if p and p not in (".", "..")]
    if not parts or ".git" in parts:
        return JSONResponse({"ok": False, "error": "Ungültiger Dateipfad."}, status_code=400)

    target_branch = re.sub(r"[^A-Za-z0-9._/-]+", "", (branch or default_branch).strip()) or default_branch
    disk_path = repo_disk_path(owner_username, slug)
    tmp_work = REPOS_ROOT / ".tmp_save" / f"{slugify(owner_username)}_{slugify(slug)}_{secrets.token_hex(6)}"
    try:
        tmp_work.mkdir(parents=True, exist_ok=True)
        subprocess.run(["git", "clone", "--branch", target_branch, "--single-branch", str(disk_path), str(tmp_work)], check=True, capture_output=True, text=True)
        subprocess.run(["git", "config", "user.name", author_name], cwd=str(tmp_work), check=True, capture_output=True)
        subprocess.run(["git", "config", "user.email", author_email], cwd=str(tmp_work), check=True, capture_output=True)

        work_resolved = tmp_work.resolve()
        dest = (tmp_work.joinpath(*parts)).resolve()
        if work_resolved not in dest.parents:
            return JSONResponse({"ok": False, "error": "Ungültiger Dateipfad."}, status_code=400)
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(content, encoding="utf-8")

        subprocess.run(["git", "add", "-A"], cwd=str(tmp_work), check=True, capture_output=True, text=True)
        st = subprocess.run(["git", "status", "--porcelain"], cwd=str(tmp_work), check=True, capture_output=True, text=True)
        if st.stdout.strip():
            subprocess.run(["git", "commit", "-m", commit_message.strip()[:300]], cwd=str(tmp_work), check=True, capture_output=True, text=True)
            subprocess.run(["git", "push", "origin", target_branch], cwd=str(tmp_work), check=True, capture_output=True, text=True)
            if auto_push:
                threading.Thread(target=run_mirror_push, args=(repo_id,), daemon=True).start()

        redir = u(request, f"/{owner}/{repo_slug}")
        return JSONResponse({
            "ok": True,
            "redirect": f"{redir}?msg={urllib.parse.quote(f'{filepath} erfolgreich gespeichert & committet!')}",
        })
    except subprocess.CalledProcessError as exc:
        return JSONResponse({"ok": False, "error": f"Git-Fehler: {(exc.stderr or exc.stdout or str(exc))[:400]}"}, status_code=500)
    finally:
        shutil.rmtree(tmp_work, ignore_errors=True)


@app.get("/{owner}/{repo_slug}/raw/{ref}/{filepath:path}")
def repo_raw_view(request: Request, owner: str, repo_slug: str, ref: str, filepath: str):
    import mimetypes
    with SessionLocal() as db:
        _, repo, _ = _load_repo_for_view(request, db, owner, repo_slug)
        if not repo:
            return PlainTextResponse("Not found", status_code=404)
        disk_path = repo_disk_path(repo.owner.username, repo.slug)
        raw = git_read_blob_bytes(disk_path, ref, filepath)
        if raw is None:
            return PlainTextResponse("Not found", status_code=404)
        ctype = mimetypes.guess_type(filepath)[0] or "application/octet-stream"
        return Response(content=raw, media_type=ctype)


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
        is_md = filepath.lower().endswith(".md")
        if is_md:
            blob_base = u(request, f"/{owner}/{repo_slug}/blob/{ref}")
            raw_base = u(request, f"/{owner}/{repo_slug}/raw/{ref}")
            view_html = f"""
            <div id="blobMdPreview">{render_markdown(content, blob_base=blob_base, raw_base=raw_base)}</div>
            <pre id="blobRawCode" class="code-view" style="display:none;">{html.escape(content)}</pre>
            """
            toggle_btn = '<button type="button" class="btn" onclick="var p=document.getElementById(\'blobMdPreview\'),c=document.getElementById(\'blobRawCode\');var showCode=c.style.display===\'none\';c.style.display=showCode?\'block\':\'none\';p.style.display=showCode?\'none\':\'block\';">💻 Code / 📖 Vorschau</button>'
        else:
            view_html = f'<pre class="code-view">{html.escape(content)}</pre>'
            toggle_btn = ""
        body = _wrap_repo_with_profile(request, db, user, repo, f"""
        {_repo_header_html(request, repo, can_manage, 'code')}
        <div class="card">
          <div class="card-head">
            <strong>📄 {html.escape(filepath)} <span class="muted">({html.escape(ref)})</span></strong>
            <div style="display:flex;gap:8px;">
              {toggle_btn}
              <a class="btn" href="{u(request, f'/{owner}/{repo_slug}')}">← Zurück zum Code</a>
            </div>
          </div>
          {view_html}
        </div>
        """)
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
        body = _wrap_repo_with_profile(request, db, user, repo, f"""
        {_repo_header_html(request, repo, can_manage, 'commits')}
        <div class="card">
          <h3>🕒 Letzte Commits ({html.escape(current_ref)})</h3>
          <table><thead><tr><th>Hash</th><th>Nachricht</th><th>Autor</th><th>Zeit</th></tr></thead><tbody>{rows}</tbody></table>
        </div>
        """)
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
        body = _wrap_repo_with_profile(request, db, user, repo, f"""
        {_repo_header_html(request, repo, can_manage, 'issues')}
        {new_form}
        <div class="card">
          <h3>🐞 Issues ({len(issues)})</h3>
          <table><thead><tr><th>Issue</th><th>Autor</th><th></th></tr></thead><tbody>{"".join(rows) or '<tr><td colspan="3" class="muted">Keine Issues vorhanden.</td></tr>'}</tbody></table>
        </div>
        """)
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
            <div style="margin-bottom:10px;">
              <label style="display:flex;align-items:center;gap:8px;cursor:pointer;">
                <input type="checkbox" name="wiki_enabled" value="1" {'checked' if repo.wiki_enabled else ''}>
                📖 <strong>Wiki für dieses Repository aktivieren</strong> (Dokumentationsseiten mit Markdown-Editor)
              </label>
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
    wiki_enabled: str = Form("0"),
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
        repo.wiki_enabled = (wiki_enabled == "1")
        repo.mirror_url = mirror_url.strip()
        if mirror_token.strip():
            repo.mirror_token = mirror_token.strip()
        repo.mirror_auto_push = (mirror_auto_push == "1")
        db.commit()
    return RedirectResponse(u(request, f"/{owner}/{repo_slug}/settings?msg=Einstellungen+gespeichert"), status_code=302)


@app.get("/{owner}/{repo_slug}/wiki", response_class=HTMLResponse)
@app.get("/{owner}/{repo_slug}/wiki/{page_slug}", response_class=HTMLResponse)
def repo_wiki_view(request: Request, owner: str, repo_slug: str, page_slug: str = "", edit: int = 0, new: int = 0, msg: str = "", err: str = ""):
    with SessionLocal() as db:
        user, repo, can_manage = _load_repo_for_view(request, db, owner, repo_slug)
        if not repo:
            return render_page(request, "Nicht gefunden", '<div class="card"><h2>404 – Repository nicht gefunden.</h2></div>', user)
        if not repo.wiki_enabled:
            hint = f'<a class="btn btn-primary" href="{u(request, f"/{owner}/{repo_slug}/settings")}">⚙️ Wiki in den Einstellungen aktivieren</a>' if can_manage else ""
            body = f"""
            {_repo_header_html(request, repo, can_manage, 'wiki')}
            <div class="card" style="text-align:center;padding:36px;">
              <h2>📖 Wiki ist für dieses Repository noch nicht aktiviert</h2>
              <p class="muted" style="margin-bottom:16px;">Aktiviere das Wiki in den Repository-Einstellungen, um Dokumentationsseiten anzulegen.</p>
              {hint}
            </div>
            """
            return render_page(request, f"Wiki · {repo.name}", body, user)

        pages = db.query(GitWikiPage).filter(GitWikiPage.repo_id == repo.id).order_by(GitWikiPage.id.asc()).all()
        active_page: Optional[GitWikiPage] = None
        if not new:
            if page_slug:
                active_page = next((p for p in pages if p.slug == page_slug), None)
            elif pages:
                active_page = next((p for p in pages if p.slug == "home"), pages[0])

        nav_items = []
        for pg in pages:
            is_act = bool(active_page and active_page.id == pg.id and not new)
            nav_items.append(
                f'<a href="{u(request, f"/{owner}/{repo_slug}/wiki/{pg.slug}")}" '
                f'style="display:block;padding:8px 12px;border-radius:9px;font-size:13.5px;font-weight:{"700" if is_act else "500"};'
                f'background:{"#eff6ff" if is_act else "transparent"};color:{"#1d4ed8" if is_act else "#334155"};">'
                f'📄 {html.escape(pg.title)}</a>'
            )

        new_btn = (
            f'<a class="btn btn-primary" style="width:100%;justify-content:center;margin-top:10px;" href="{u(request, f"/{owner}/{repo_slug}/wiki?new=1")}">➕ Neue Wiki-Seite</a>'
            if can_manage
            else ""
        )
        sidebar = f"""
        <aside class="card" style="padding:16px;position:sticky;top:82px;">
          <h3 style="margin:0 0 10px;">📖 Wiki-Seiten ({len(pages)})</h3>
          <div style="display:grid;gap:4px;">{"".join(nav_items) or '<div class="muted">Noch keine Seiten angelegt.</div>'}</div>
          {new_btn}
        </aside>
        """

        blob_base = u(request, f"/{owner}/{repo_slug}/blob/{repo.default_branch or 'main'}")
        raw_base = u(request, f"/{owner}/{repo_slug}/raw/{repo.default_branch or 'main'}")
        show_editor = bool(can_manage and (edit or new or not pages))

        if show_editor:
            ed_title = "" if new else (active_page.title if active_page else "Home")
            ed_slug = "" if new else (active_page.slug if active_page else "home")
            ed_content = "" if new else (active_page.content if active_page else f"# Willkommen im {repo.name} Wiki\n\nHier kannst du Anleitungen, Architektur-Infos und Dokumentation pflegen.")
            main_card = f"""
            <div class="card">
              <div class="card-head">
                <h2>{'➕ Neue Wiki-Seite erstellen' if (new or not active_page) else f'✏️ Wiki bearbeiten: {html.escape(ed_title)}'}</h2>
                <a class="btn" href="{u(request, f'/{owner}/{repo_slug}/wiki' + (f'/{ed_slug}' if ed_slug and not new else ''))}">← Abbrechen</a>
              </div>
              <form method="post" action="{u(request, f'/{owner}/{repo_slug}/wiki/save')}">
                <input type="hidden" name="orig_slug" value="{html.escape('' if new else ed_slug)}">
                <div class="grid-2" style="margin-bottom:12px;">
                  <div><label>Seitentitel</label><input type="text" name="title" value="{html.escape(ed_title)}" placeholder="z. B. Installation" required></div>
                  <div><label>URL-Slug (optional)</label><input type="text" name="slug" value="{html.escape(ed_slug)}" placeholder="wird automatisch erzeugt"></div>
                </div>
                <div class="sal-ed-toolbar" style="border:1px solid var(--border);border-bottom:none;border-radius:10px 10px 0 0;">
                  <button type="button" class="sal-ed-btn" onclick="wikiWrap('# ', '')">H1</button>
                  <button type="button" class="sal-ed-btn" onclick="wikiWrap('## ', '')">H2</button>
                  <button type="button" class="sal-ed-btn" onclick="wikiWrap('**', '**')"><b>B</b></button>
                  <button type="button" class="sal-ed-btn" onclick="wikiWrap('*', '*')"><i>I</i></button>
                  <button type="button" class="sal-ed-btn" onclick="wikiWrap('`', '`')">&lt;/&gt;</button>
                  <button type="button" class="sal-ed-btn" onclick="wikiWrap('\\n```\\n', '\\n```\\n')">Code-Block</button>
                  <button type="button" class="sal-ed-btn" onclick="wikiWrap('- ', '')">• Liste</button>
                  <button type="button" class="sal-ed-btn" onclick="wikiWrap('<p align=\"center\">\\n', '\\n</p>')">↔️ Zentrieren</button>
                  <button type="button" class="sal-ed-btn" onclick="wikiWrap('![Bild](', ')')">🖼️ Bild-URL</button>
                </div>
                <textarea id="wikiTextarea" name="content" class="sal-ed-textarea" style="border-radius:0 0 10px 10px;margin-bottom:14px;">{html.escape(ed_content)}</textarea>
                <button class="btn btn-primary" type="submit">💾 Wiki-Seite speichern</button>
              </form>
            </div>
            <script>
              window.wikiWrap = function(before, after) {{
                var ta = document.getElementById('wikiTextarea');
                var s = ta.selectionStart || 0, e = ta.selectionEnd || 0;
                var sel = ta.value.substring(s, e) || 'Text';
                ta.value = ta.value.substring(0, s) + before + sel + after + ta.value.substring(e);
                ta.focus();
                ta.setSelectionRange(s + before.length, s + before.length + sel.length);
              }};
            </script>
            """
        elif active_page:
            ed_btns = ""
            if can_manage:
                ed_btns = (
                    f'<div style="display:flex;gap:8px;">'
                    f'<a class="btn btn-primary" href="{u(request, f"/{owner}/{repo_slug}/wiki/{active_page.slug}?edit=1")}">✏️ Bearbeiten</a>'
                    f'<form method="post" action="{u(request, f"/{owner}/{repo_slug}/wiki/{active_page.slug}/delete")}" style="display:inline;">'
                    f'<button class="btn btn-danger" type="submit" onclick="return confirm(\'Wiki-Seite wirklich löschen?\');">🗑️</button></form></div>'
                )
            main_card = f"""
            <div class="card">
              <div class="card-head">
                <div>
                  <h2 style="margin:0;">{html.escape(active_page.title)}</h2>
                  <div class="muted">Zuletzt bearbeitet von {html.escape(active_page.author_username or owner)} · {active_page.updated_at.strftime('%d.%m.%Y %H:%M UTC')}</div>
                </div>
                {ed_btns}
              </div>
              {render_markdown(active_page.content, blob_base=blob_base, raw_base=raw_base)}
            </div>
            """
        else:
            main_card = '<div class="card muted" style="text-align:center;padding:32px;">Noch keine Wiki-Seiten vorhanden.</div>'

        body = _wrap_repo_with_profile(request, db, user, repo, f"""
        {_repo_header_html(request, repo, can_manage, 'wiki')}
        <div class="dev-layout" style="grid-template-columns:230px minmax(0,1fr);">
          {sidebar}
          <section>{main_card}</section>
        </div>
        """)
        return render_page(request, f"Wiki · {repo.name}", body, user, flash=err or msg, flash_type="err" if err else "ok")


@app.post("/{owner}/{repo_slug}/wiki/save")
def repo_wiki_save(
    request: Request,
    owner: str,
    repo_slug: str,
    title: str = Form(...),
    slug: str = Form(""),
    orig_slug: str = Form(""),
    content: str = Form(""),
):
    with SessionLocal() as db:
        user, repo, can_manage = _load_repo_for_view(request, db, owner, repo_slug)
        if not user or not repo or not can_manage:
            return RedirectResponse(u(request, f"/{owner}/{repo_slug}/wiki"), status_code=302)
        clean_slug = slugify(slug or title).lower()
        pg = None
        if orig_slug:
            pg = db.query(GitWikiPage).filter(GitWikiPage.repo_id == repo.id, GitWikiPage.slug == orig_slug).first()
        if not pg:
            pg = db.query(GitWikiPage).filter(GitWikiPage.repo_id == repo.id, GitWikiPage.slug == clean_slug).first()
        if pg:
            pg.title = title.strip()[:240]
            pg.slug = clean_slug
            pg.content = content
            pg.author_username = user.username
            pg.updated_at = dt.datetime.utcnow()
        else:
            pg = GitWikiPage(
                repo_id=repo.id,
                slug=clean_slug,
                title=title.strip()[:240],
                content=content,
                author_username=user.username,
                updated_at=dt.datetime.utcnow(),
            )
            db.add(pg)
        db.commit()
    return RedirectResponse(u(request, f"/{owner}/{repo_slug}/wiki/{clean_slug}?msg=Wiki-Seite+gespeichert"), status_code=302)


@app.post("/{owner}/{repo_slug}/wiki/{page_slug}/delete")
def repo_wiki_delete(request: Request, owner: str, repo_slug: str, page_slug: str):
    with SessionLocal() as db:
        user, repo, can_manage = _load_repo_for_view(request, db, owner, repo_slug)
        if not user or not repo or not can_manage:
            return RedirectResponse(u(request, f"/{owner}/{repo_slug}/wiki"), status_code=302)
        pg = db.query(GitWikiPage).filter(GitWikiPage.repo_id == repo.id, GitWikiPage.slug == page_slug).first()
        if pg:
            db.delete(pg)
            db.commit()
    return RedirectResponse(u(request, f"/{owner}/{repo_slug}/wiki?msg=Wiki-Seite+gelöscht"), status_code=302)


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


@app.get("/VERSION", response_class=PlainTextResponse)
def git_version_plain():
    try:
        v = VERSION_FILE.read_text(encoding="utf-8").strip() or APP_VERSION
    except Exception:
        v = APP_VERSION
    return PlainTextResponse(v + "\n")


@app.get("/api/v1/version")
def git_version_json():
    try:
        v = VERSION_FILE.read_text(encoding="utf-8").strip() or APP_VERSION
    except Exception:
        v = APP_VERSION
    return JSONResponse({"ok": True, "service": "sal-git", "version": v})


@app.get("/{owner}/{repo_slug}/archive/{ref}.zip")
def repo_archive_zip(request: Request, owner: str, repo_slug: str, ref: str = "main"):
    """Bietet jedes Repository (Branch/Tag/Commit) direkt als ZIP-Datei zum Download an."""
    safe_ref = re.sub(r"[^a-zA-Z0-9._/\-]", "", (ref or "main").strip())[:120] or "main"
    with SessionLocal() as db:
        _, repo, _ = _load_repo_for_view(request, db, owner, repo_slug)
        if not repo:
            raise HTTPException(404, "Repository nicht gefunden.")
        disk_path = repo_disk_path(repo.owner.username, repo.slug)
        fallback_branch = repo.default_branch or "main"
        repo_name = repo.slug
    if not disk_path.exists():
        raise HTTPException(404, "Repository-Daten nicht gefunden.")
    proc = None
    for candidate_ref in (safe_ref, f"v{safe_ref}", fallback_branch, "HEAD"):
        try:
            res = subprocess.run(
                ["git", "--git-dir", str(disk_path), "archive", "--format=zip", f"--prefix={repo_name}-{candidate_ref}/", candidate_ref],
                capture_output=True,
                timeout=30,
            )
            if res.returncode == 0 and res.stdout:
                proc = res
                safe_ref = candidate_ref
                break
        except Exception:
            continue
    if not proc:
        raise HTTPException(404, "Keine Commits oder ungültige Referenz für ZIP-Archiv.")
    filename = f"{repo_name}-{re.sub(r'[^a-zA-Z0-9._-]', '_', safe_ref)}.zip"
    return Response(
        content=proc.stdout,
        media_type="application/zip",
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"',
            "Content-Length": str(len(proc.stdout)),
            "X-Content-Type-Options": "nosniff",
        },
    )


@app.get("/{owner}", response_class=HTMLResponse)
def developer_profile_page(request: Request, owner: str, q: str = "", msg: str = "", err: str = ""):
    with SessionLocal() as db:
        viewer = get_current_user(request, db)
        profile_user = db.query(GitUser).filter(GitUser.username == owner).first()
        if not profile_user:
            return render_page(request, "Nicht gefunden", '<div class="card"><h2>404 – Entwickler-Profil nicht gefunden.</h2></div>', viewer)
        query = db.query(GitRepo).filter(GitRepo.owner_id == profile_user.id)
        if not viewer or (viewer.id != profile_user.id and viewer.role != "admin"):
            query = query.filter(GitRepo.is_private.is_(False))
        repos = query.order_by(GitRepo.created_at.desc()).all()
        return _render_repos_and_profile_page(
            request,
            viewer,
            profile_user,
            repos,
            q=q,
            msg=msg,
            err=err,
            page_title=profile_user.display_name or profile_user.username,
        )


try:
    import wiki_portal as _sal_wiki_portal

    class _SalWikiHostRouterMiddleware:
        """Routes wiki.<domain> and /SALWiki requests directly to the embedded SAL Wiki ASGI app (no extra container)."""
        def __init__(self, asgi_app):
            self.asgi_app = asgi_app

        async def __call__(self, scope, receive, send):
            if scope.get("type") == "http":
                host = ""
                prefix = ""
                for hk, hv in scope.get("headers") or ():
                    kl = hk.lower()
                    if kl == b"host":
                        host = hv.decode("latin-1", errors="ignore").split(":", 1)[0].strip().lower()
                    elif kl == b"x-forwarded-prefix":
                        prefix = hv.decode("latin-1", errors="ignore").strip().rstrip("/")
                if host.startswith("wiki.") or prefix == "/SALWiki":
                    await _sal_wiki_portal.app(scope, receive, send)
                    return
            await self.asgi_app(scope, receive, send)

    app.add_middleware(_SalWikiHostRouterMiddleware)

    @app.on_event("startup")
    def _init_embedded_wiki_db():
        try:
            _sal_wiki_portal.init_db()
        except Exception:
            pass
except Exception:
    pass
