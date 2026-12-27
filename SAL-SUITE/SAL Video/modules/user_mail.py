"""Benutzer-E-Mail-Adressen, externes E-Mail-Messaging (Outbound/Inbound) und Missbrauchsschutz für SAL Videos.

Konfigurierbare Domain (Startwert: example.local), automatische Localpart-Normalisierung,
getrennte Versand-Queue für User-Outbound-Mails (Reputationstrennung von Systemmails),
Inbound-Webhook & optionaler IMAP-Catch-All-Poller sowie Admin-Steuerung.
"""
from __future__ import annotations

import email
import email.header
import email.policy
import email.utils
import hashlib
import hmac
import html as _html
import imaplib
import json
import logging
import os
import re
import secrets
import smtplib
import ssl
import threading
import time
import unicodedata
import uuid
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage
from email.utils import formataddr, getaddresses, parseaddr
from html import escape
from html.parser import HTMLParser
from typing import Any, Callable, Dict, Iterable, List, Optional, Tuple
from urllib.parse import quote

from fastapi import Form, HTTPException, Request
from fastapi.responses import JSONResponse

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Zentrale Konfiguration (Env-Defaults, überschreibbar via video_settings)
# ---------------------------------------------------------------------------

DEFAULT_MAIL_DOMAIN = "example.local"
DEFAULT_LOCALPART_MAX_LEN = 32
DEFAULT_RATE_LIMIT_PER_DAY = 50
DEFAULT_MAX_ATTACHMENTS = 5
DEFAULT_MAX_ATTACHMENT_BYTES = 10 * 1024 * 1024  # 10 MB

DEFAULT_RESERVED_NAMES = (
    "admin",
    "administrator",
    "support",
    "info",
    "postmaster",
    "abuse",
    "noreply",
    "no-reply",
    "mail",
    "root",
    "hostmaster",
    "sal",
    "system",
    "security",
    "billing",
    "webmaster",
    "mailer-daemon",
    "help",
    "contact",
    "kontakt",
    "team",
    "office",
    "studio",
    "tv",
    "videos",
    "catchall",
)

_EMAIL_RE = re.compile(r"^[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+$")
_DOMAIN_RE = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)+$")
_HEADER_INJECT_RE = re.compile(r"[\r\n\x00]")
_UMLAUT_MAP = str.maketrans({
    "ä": "ae",
    "ö": "oe",
    "ü": "ue",
    "ß": "ss",
    "Ä": "ae",
    "Ö": "oe",
    "Ü": "ue",
})

_PG_USER_MAIL_READY = False
_PG_USER_MAIL_LOCK = threading.Lock()
_OUTBOX_WORKER_STARTED = False
_IMAP_WORKER_STARTED = False
_WORKER_LOCK = threading.Lock()


def _bool_val(raw: Any, default: bool = False) -> bool:
    if raw is None:
        return default
    s = str(raw).strip().lower()
    if not s:
        return default
    return s in ("1", "true", "yes", "on", "ja")


def _int_val(raw: Any, default: int, lo: int, hi: int) -> int:
    try:
        v = int(str(raw).strip())
    except (ValueError, TypeError, AttributeError):
        return default
    return max(lo, min(hi, v))


def normalize_domain(raw: str) -> str:
    dom = (raw or "").strip().lower().rstrip(".")
    if not dom or len(dom) > 253 or not _DOMAIN_RE.match(dom):
        return ""
    return dom


def get_user_mail_config(db=None) -> Dict[str, Any]:
    """Lädt zentrale Mail-Konfiguration aus Env-Variablen + DB-Overrides (video_settings)."""
    env_domain = normalize_domain(os.environ.get("SAL_MAIL_DOMAIN", DEFAULT_MAIL_DOMAIN)) or DEFAULT_MAIL_DOMAIN
    env_max_len = _int_val(os.environ.get("SAL_MAIL_LOCALPART_MAX_LEN"), DEFAULT_LOCALPART_MAX_LEN, 8, 64)
    env_ext_enabled = _bool_val(os.environ.get("SAL_MAIL_EXTERNAL_ENABLED"), True)
    env_rate_day = _int_val(os.environ.get("SAL_MAIL_RATE_LIMIT_PER_DAY"), DEFAULT_RATE_LIMIT_PER_DAY, 1, 5000)
    env_req_verified = _bool_val(os.environ.get("SAL_MAIL_REQUIRE_VERIFIED"), True)
    env_reserved_raw = os.environ.get("SAL_MAIL_RESERVED_NAMES", "")
    env_inbound_secret = (os.environ.get("SAL_MAIL_INBOUND_SECRET") or "").strip()

    rows: Dict[str, str] = {}
    if db is not None:
        try:
            keys = (
                "user_mail_domain",
                "user_mail_localpart_max_len",
                "user_mail_reserved_names",
                "user_mail_external_enabled",
                "user_mail_rate_limit_per_day",
                "user_mail_require_verified",
                "user_mail_inbound_secret",
                # Separates User-Outbound-SMTP-Profil (Reputationstrennung)
                "user_mail_smtp_host",
                "user_mail_smtp_port",
                "user_mail_smtp_security",
                "user_mail_smtp_username",
                "user_mail_smtp_password",
                # Optionaler IMAP-Catch-All-Abruf
                "user_mail_imap_enabled",
                "user_mail_imap_host",
                "user_mail_imap_port",
                "user_mail_imap_username",
                "user_mail_imap_password",
                "user_mail_imap_folder",
            )
            marks = ",".join("?" for _ in keys)
            rows = {
                r["key"]: (r["value"] or "")
                for r in db.execute(f"SELECT key, value FROM video_settings WHERE key IN ({marks})", keys).fetchall()
            }
        except Exception:
            rows = {}

    domain = normalize_domain(rows.get("user_mail_domain") or "") or env_domain
    max_len = _int_val(rows.get("user_mail_localpart_max_len"), env_max_len, 8, 64)
    external_enabled = _bool_val(rows.get("user_mail_external_enabled"), env_ext_enabled) if rows.get("user_mail_external_enabled") != "" and "user_mail_external_enabled" in rows else env_ext_enabled
    rate_limit_per_day = _int_val(rows.get("user_mail_rate_limit_per_day"), env_rate_day, 1, 5000)
    require_verified = _bool_val(rows.get("user_mail_require_verified"), env_req_verified) if rows.get("user_mail_require_verified") != "" and "user_mail_require_verified" in rows else env_req_verified

    reserved = set(DEFAULT_RESERVED_NAMES)
    for source in (env_reserved_raw, rows.get("user_mail_reserved_names", "")):
        for part in re.split(r"[,;\s]+", source or ""):
            p = part.strip().lower()
            if p:
                reserved.add(p)

    inbound_secret = (rows.get("user_mail_inbound_secret") or "").strip() or env_inbound_secret
    if not inbound_secret:
        base_sec = os.environ.get("SAL_VIDEO_SESSION_SECRET", "")
        if base_sec:
            inbound_secret = hashlib.sha256(("sal-video-mail-inbound:" + base_sec).encode("utf-8")).hexdigest()[:40]

    from modules.mail_service import decrypt_mail_password

    smtp_host = (rows.get("user_mail_smtp_host") or os.environ.get("SAL_USER_MAIL_SMTP_HOST") or "").strip()
    smtp_port = _int_val(rows.get("user_mail_smtp_port") or os.environ.get("SAL_USER_MAIL_SMTP_PORT"), 587, 1, 65535)
    smtp_sec = (rows.get("user_mail_smtp_security") or os.environ.get("SAL_USER_MAIL_SMTP_SECURITY") or "starttls").strip().lower()
    if smtp_sec not in ("starttls", "ssl", "none"):
        smtp_sec = "starttls"
    smtp_user = (rows.get("user_mail_smtp_username") or os.environ.get("SAL_USER_MAIL_SMTP_USERNAME") or "").strip()
    enc_smtp_pw = (rows.get("user_mail_smtp_password") or "").strip()
    smtp_pw = decrypt_mail_password(enc_smtp_pw) if enc_smtp_pw else (os.environ.get("SAL_USER_MAIL_SMTP_PASSWORD") or "").strip()

    imap_enabled = _bool_val(rows.get("user_mail_imap_enabled"), _bool_val(os.environ.get("SAL_MAIL_INBOUND_IMAP_ENABLED"), False))
    imap_host = (rows.get("user_mail_imap_host") or os.environ.get("SAL_MAIL_INBOUND_IMAP_HOST") or "").strip()
    imap_port = _int_val(rows.get("user_mail_imap_port") or os.environ.get("SAL_MAIL_INBOUND_IMAP_PORT"), 993, 1, 65535)
    imap_user = (rows.get("user_mail_imap_username") or os.environ.get("SAL_MAIL_INBOUND_IMAP_USER") or "").strip()
    enc_imap_pw = (rows.get("user_mail_imap_password") or "").strip()
    imap_pw = decrypt_mail_password(enc_imap_pw) if enc_imap_pw else (os.environ.get("SAL_MAIL_INBOUND_IMAP_PASSWORD") or "").strip()
    imap_folder = (rows.get("user_mail_imap_folder") or os.environ.get("SAL_MAIL_INBOUND_IMAP_FOLDER") or "INBOX").strip() or "INBOX"

    return {
        "domain": domain,
        "localpart_max_len": max_len,
        "reserved_names": sorted(reserved),
        "reserved_set": reserved,
        "external_enabled": external_enabled,
        "rate_limit_per_day": rate_limit_per_day,
        "require_verified": require_verified,
        "inbound_secret": inbound_secret,
        "smtp": {
            "host": smtp_host,
            "port": smtp_port,
            "security": smtp_sec,
            "username": smtp_user,
            "password": smtp_pw,
            "has_password": bool(smtp_pw),
            "dedicated": bool(smtp_host),
        },
        "imap": {
            "enabled": imap_enabled and bool(imap_host and imap_user and imap_pw),
            "flag": imap_enabled,
            "host": imap_host,
            "port": imap_port,
            "username": imap_user,
            "password": imap_pw,
            "has_password": bool(imap_pw),
            "folder": imap_folder,
        },
    }


# ---------------------------------------------------------------------------
# Normalisierung & Validierung von Localparts
# ---------------------------------------------------------------------------


def normalize_localpart(
    raw_name: str,
    *,
    max_len: int = DEFAULT_LOCALPART_MAX_LEN,
    reserved: Optional[Iterable[str]] = None,
    fallback_id: Optional[int] = None,
) -> str:
    """Erzeugt einen RFC-kompatiblen, ASCII-normalisierten Localpart aus einem Benutzernamen."""
    reserved_set = {str(x).strip().lower() for x in (reserved if reserved is not None else DEFAULT_RESERVED_NAMES) if str(x).strip()}
    text = (raw_name or "").strip().translate(_UMLAUT_MAP)
    text = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode("ascii")
    text = text.lower()
    text = re.sub(r"[^a-z0-9._-]+", ".", text)
    text = re.sub(r"[.]{2,}", ".", text)
    text = text.strip(".-_")

    max_len = max(8, min(64, int(max_len or DEFAULT_LOCALPART_MAX_LEN)))
    if len(text) > max_len:
        text = text[:max_len].strip(".-_")

    if not text or len(text) < 2 or not re.match(r"^[a-z0-9]", text):
        text = f"user-{int(fallback_id)}" if fallback_id else "user"

    if text in reserved_set:
        candidate = f"u-{text}"
        if len(candidate) > max_len:
            candidate = candidate[:max_len].strip(".-_")
        if candidate in reserved_set or len(candidate) < 3:
            candidate = f"user-{int(fallback_id) if fallback_id else secrets.token_hex(3)}"
        text = candidate

    return text


def is_valid_email(value: str) -> bool:
    addr = (value or "").strip()
    if not addr or len(addr) > 254 or _HEADER_INJECT_RE.search(addr):
        return False
    return bool(_EMAIL_RE.match(addr))


# ---------------------------------------------------------------------------
# Datenbank-Schema & Migration (SQLite + PostgreSQL kompatibel)
# ---------------------------------------------------------------------------


def ensure_user_mail_tables(db) -> None:
    global _PG_USER_MAIL_READY
    is_pg = hasattr(db, "_pool")
    if is_pg and _PG_USER_MAIL_READY:
        return
    if is_pg:
        _PG_USER_MAIL_LOCK.acquire()
        if _PG_USER_MAIL_READY:
            _PG_USER_MAIL_LOCK.release()
            return
    try:
        _ensure_user_mail_tables_inner(db)
        if is_pg:
            _PG_USER_MAIL_READY = True
    finally:
        if is_pg:
            _PG_USER_MAIL_LOCK.release()


def _ensure_user_mail_tables_inner(db) -> None:
    db.execute(
        """
        CREATE TABLE IF NOT EXISTS user_mail_addresses (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL UNIQUE REFERENCES users(id) ON DELETE CASCADE,
            localpart TEXT NOT NULL,
            domain TEXT NOT NULL,
            address TEXT NOT NULL UNIQUE,
            status TEXT NOT NULL DEFAULT 'active',
            suspended_reason TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        )
        """
    )
    db.execute("CREATE INDEX IF NOT EXISTS idx_user_mail_addr_lower ON user_mail_addresses(LOWER(address))")
    db.execute("CREATE INDEX IF NOT EXISTS idx_user_mail_local_dom ON user_mail_addresses(LOWER(localpart), LOWER(domain))")

    db.execute(
        """
        CREATE TABLE IF NOT EXISTS user_mail_address_history (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            localpart TEXT NOT NULL,
            domain TEXT NOT NULL,
            address TEXT NOT NULL,
            active_from TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            replaced_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        )
        """
    )
    db.execute("CREATE INDEX IF NOT EXISTS idx_user_mail_hist_addr ON user_mail_address_history(LOWER(address))")
    db.execute("CREATE INDEX IF NOT EXISTS idx_user_mail_hist_user ON user_mail_address_history(user_id)")

    # Erweiterung der bestehenden direct_messages-Tabelle ohne Datenverlust
    dm_cols = {row["name"] for row in db.execute("PRAGMA table_info(direct_messages)").fetchall()}
    migrations = [
        ("direction", "TEXT NOT NULL DEFAULT 'internal'"),
        ("subject", "TEXT NOT NULL DEFAULT ''"),
        ("external_email", "TEXT NOT NULL DEFAULT ''"),
        ("external_name", "TEXT NOT NULL DEFAULT ''"),
        ("from_address", "TEXT NOT NULL DEFAULT ''"),
        ("to_address", "TEXT NOT NULL DEFAULT ''"),
        ("message_id", "TEXT NOT NULL DEFAULT ''"),
        ("in_reply_to", "TEXT NOT NULL DEFAULT ''"),
        ("references_hdr", "TEXT NOT NULL DEFAULT ''"),
        ("delivery_status", "TEXT NOT NULL DEFAULT 'delivered'"),
        ("delivery_error", "TEXT NOT NULL DEFAULT ''"),
        ("body_html_safe", "TEXT NOT NULL DEFAULT ''"),
        ("attachments_json", "TEXT NOT NULL DEFAULT '[]'"),
    ]
    for col, col_def in migrations:
        if col not in dm_cols:
            db.execute(f"ALTER TABLE direct_messages ADD COLUMN {col} {col_def}")

    db.execute("CREATE INDEX IF NOT EXISTS idx_dm_direction_ext ON direct_messages(recipient_id, direction, LOWER(external_email), id)")
    db.execute("CREATE INDEX IF NOT EXISTS idx_dm_message_id ON direct_messages(message_id)")

    db.execute(
        """
        CREATE TABLE IF NOT EXISTS user_mail_outbox (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            dm_id INTEGER NOT NULL REFERENCES direct_messages(id) ON DELETE CASCADE,
            user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            from_address TEXT NOT NULL,
            from_name TEXT NOT NULL DEFAULT '',
            to_address TEXT NOT NULL,
            subject TEXT NOT NULL DEFAULT '',
            body_text TEXT NOT NULL,
            rfc_message_id TEXT NOT NULL,
            in_reply_to TEXT NOT NULL DEFAULT '',
            references_hdr TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL DEFAULT 'queued',
            attempts INTEGER NOT NULL DEFAULT 0,
            last_error TEXT NOT NULL DEFAULT '',
            next_attempt_at INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            sent_at TEXT NOT NULL DEFAULT ''
        )
        """
    )
    db.execute("CREATE INDEX IF NOT EXISTS idx_user_mail_outbox_status ON user_mail_outbox(status, next_attempt_at)")
    db.execute("CREATE INDEX IF NOT EXISTS idx_user_mail_outbox_user ON user_mail_outbox(user_id, created_at)")


def _localpart_in_use(db, localpart: str, domain: str, *, exclude_user_id: Optional[int] = None) -> bool:
    lp = localpart.lower()
    dom = domain.lower()
    addr = f"{lp}@{dom}"
    if exclude_user_id is not None:
        row = db.execute(
            "SELECT 1 FROM user_mail_addresses WHERE (LOWER(address)=? OR LOWER(localpart)=?) AND user_id<>? LIMIT 1",
            (addr, lp, int(exclude_user_id)),
        ).fetchone()
    else:
        row = db.execute(
            "SELECT 1 FROM user_mail_addresses WHERE LOWER(address)=? OR LOWER(localpart)=? LIMIT 1",
            (addr, lp),
        ).fetchone()
    if row:
        return True
    if exclude_user_id is not None:
        hrow = db.execute(
            "SELECT 1 FROM user_mail_address_history WHERE LOWER(address)=? AND user_id<>? LIMIT 1",
            (addr, int(exclude_user_id)),
        ).fetchone()
    else:
        hrow = db.execute(
            "SELECT 1 FROM user_mail_address_history WHERE LOWER(address)=? LIMIT 1",
            (addr,),
        ).fetchone()
    return bool(hrow)


def assign_user_mail_address(db, user_id: int, username: Optional[str] = None) -> Dict[str, Any]:
    """Weist einem User eine eindeutige E-Mail-Adresse unter der aktuellen Domain zu (idempotent)."""
    ensure_user_mail_tables(db)
    existing = db.execute("SELECT * FROM user_mail_addresses WHERE user_id=?", (int(user_id),)).fetchone()
    if existing:
        return dict(existing)

    if not username:
        urow = db.execute("SELECT username FROM users WHERE id=?", (int(user_id),)).fetchone()
        username = (urow["username"] if urow else f"user-{user_id}") or f"user-{user_id}"

    cfg = get_user_mail_config(db)
    domain = cfg["domain"]
    max_len = cfg["localpart_max_len"]
    reserved = cfg["reserved_set"]

    base = normalize_localpart(username, max_len=max_len, reserved=reserved, fallback_id=int(user_id))
    candidate = base
    suffix = 2
    while candidate in reserved or _localpart_in_use(db, candidate, domain, exclude_user_id=int(user_id)):
        tag = f"-{suffix}"
        trimmed = base[: max(1, max_len - len(tag))].rstrip(".-_")
        candidate = f"{trimmed}{tag}"
        suffix += 1
        if suffix > 9999:
            candidate = f"u-{int(user_id)}-{secrets.token_hex(2)}"[:max_len]
            break

    address = f"{candidate}@{domain}"
    now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
    db.execute(
        """
        INSERT INTO user_mail_addresses (user_id, localpart, domain, address, status, suspended_reason, created_at, updated_at)
        VALUES (?, ?, ?, ?, 'active', '', ?, ?)
        ON CONFLICT(user_id) DO NOTHING
        """,
        (int(user_id), candidate, domain, address, now_iso, now_iso),
    )
    row = db.execute("SELECT * FROM user_mail_addresses WHERE user_id=?", (int(user_id),)).fetchone()
    return dict(row) if row else {
        "user_id": int(user_id),
        "localpart": candidate,
        "domain": domain,
        "address": address,
        "status": "active",
        "suspended_reason": "",
    }


def get_user_mail_address(db, user_id: int) -> Dict[str, Any]:
    ensure_user_mail_tables(db)
    row = db.execute("SELECT * FROM user_mail_addresses WHERE user_id=?", (int(user_id),)).fetchone()
    if row:
        return dict(row)
    return assign_user_mail_address(db, int(user_id))


def backfill_user_mail_addresses(db) -> int:
    """Weist allen bestehenden Usern ohne Adresse automatisch eine eindeutige Mail-Adresse zu."""
    ensure_user_mail_tables(db)
    missing = db.execute(
        """
        SELECT u.id, u.username
        FROM users u
        LEFT JOIN user_mail_addresses m ON m.user_id = u.id
        WHERE m.user_id IS NULL
        ORDER BY u.id ASC
        """
    ).fetchall()
    created = 0
    for row in missing:
        assign_user_mail_address(db, int(row["id"]), row["username"])
        created += 1
    return created


def switch_mail_domain(db, new_domain: str) -> Tuple[bool, str, int]:
    """Wechselt die konfigurierte Mail-Domain, archiviert alte Adressen in der Historie und aktualisiert alle User."""
    ensure_user_mail_tables(db)
    clean_dom = normalize_domain(new_domain)
    if not clean_dom:
        return False, "Ungültige Domain (z. B. example.local).", 0

    now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
    db.execute(
        "INSERT INTO video_settings(key, value) VALUES ('user_mail_domain', ?) "
        "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
        (clean_dom,),
    )
    rows = db.execute("SELECT * FROM user_mail_addresses WHERE LOWER(domain)<>?", (clean_dom,)).fetchall()
    migrated = 0
    for r in rows:
        old_addr = r["address"]
        old_dom = r["domain"]
        lp = r["localpart"]
        uid = int(r["user_id"])
        db.execute(
            """
            INSERT INTO user_mail_address_history (user_id, localpart, domain, address, active_from, replaced_at)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (uid, lp, old_dom, old_addr, r["updated_at"] or r["created_at"] or now_iso, now_iso),
        )
        new_addr = f"{lp}@{clean_dom}"
        db.execute(
            "UPDATE user_mail_addresses SET domain=?, address=?, updated_at=? WHERE user_id=?",
            (clean_dom, new_addr, now_iso, uid),
        )
        migrated += 1

    try:
        from modules.cache_layer import invalidate_settings_cache
        invalidate_settings_cache()
    except Exception:
        pass
    return True, f"Mail-Domain auf {clean_dom} umgestellt ({migrated} Adressen migriert, alte Adressen in Historie archiviert).", migrated


def resolve_user_by_mail_address(db, address: str) -> Optional[Dict[str, Any]]:
    """Findet einen User anhand seiner aktuellen oder historischen SAL-Videos-E-Mail-Adresse."""
    ensure_user_mail_tables(db)
    clean = (address or "").strip().lower()
    if not clean or "@" not in clean:
        return None
    row = db.execute(
        """
        SELECT m.*, u.username, u.status AS user_status
        FROM user_mail_addresses m
        JOIN users u ON u.id = m.user_id
        WHERE LOWER(m.address)=?
        LIMIT 1
        """,
        (clean,),
    ).fetchone()
    if row:
        return dict(row)
    # Fallback auf Domain-Historie (falls nach Domain-Wechsel Antworten an alte Adresse kommen)
    hrow = db.execute(
        """
        SELECT m.*, u.username, u.status AS user_status
        FROM user_mail_address_history h
        JOIN user_mail_addresses m ON m.user_id = h.user_id
        JOIN users u ON u.id = h.user_id
        WHERE LOWER(h.address)=?
        ORDER BY h.id DESC
        LIMIT 1
        """,
        (clean,),
    ).fetchone()
    return dict(hrow) if hrow else None


# ---------------------------------------------------------------------------
# HTML-Sanitizing (XSS-Schutz für eingehende E-Mails)
# ---------------------------------------------------------------------------

_ALLOWED_TAGS = {
    "p", "br", "div", "span", "strong", "b", "em", "i", "u", "s",
    "ul", "ol", "li", "blockquote", "pre", "code", "hr", "a",
    "h1", "h2", "h3", "h4", "table", "thead", "tbody", "tr", "td", "th",
}
_VOID_TAGS = {"br", "hr"}
_DROP_CONTENT_TAGS = {"script", "style", "iframe", "object", "embed", "form", "svg", "math"}


class _SafeEmailHTMLSanitizer(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.out: List[str] = []
        self._drop_depth = 0
        self._stack: List[str] = []

    def handle_starttag(self, tag: str, attrs: List[Tuple[str, Optional[str]]]) -> None:
        t = (tag or "").lower()
        if t in _DROP_CONTENT_TAGS:
            self._drop_depth += 1
            return
        if self._drop_depth > 0 or t not in _ALLOWED_TAGS:
            return
        attr_str = ""
        if t == "a":
            href = ""
            for k, v in attrs:
                if (k or "").lower() == "href" and v:
                    cand = v.strip()
                    if cand.lower().startswith(("http://", "https://", "mailto:")):
                        href = cand
                    break
            if href:
                attr_str = f' href="{escape(href, quote=True)}" target="_blank" rel="noopener noreferrer nofollow"'
        self.out.append(f"<{t}{attr_str}>")
        if t not in _VOID_TAGS:
            self._stack.append(t)

    def handle_endtag(self, tag: str) -> None:
        t = (tag or "").lower()
        if t in _DROP_CONTENT_TAGS:
            if self._drop_depth > 0:
                self._drop_depth -= 1
            return
        if self._drop_depth > 0 or t not in _ALLOWED_TAGS or t in _VOID_TAGS:
            return
        if t in self._stack:
            while self._stack:
                top = self._stack.pop()
                self.out.append(f"</{top}>")
                if top == t:
                    break

    def handle_data(self, data: str) -> None:
        if self._drop_depth == 0 and data:
            self.out.append(escape(data))

    def get_html(self) -> str:
        while self._stack:
            self.out.append(f"</{self._stack.pop()}>")
        return "".join(self.out)


def sanitize_email_html(raw_html: str) -> str:
    if not raw_html:
        return ""
    parser = _SafeEmailHTMLSanitizer()
    try:
        parser.feed(raw_html[:100_000])
        parser.close()
        return parser.get_html()
    except Exception:
        return ""


def html_to_plain_text(raw_html: str) -> str:
    if not raw_html:
        return ""
    cleaned = re.sub(r"(?is)<(script|style)[^>]*>.*?</\1>", " ", raw_html)
    cleaned = re.sub(r"(?i)<br\s*/?>", "\n", cleaned)
    cleaned = re.sub(r"(?i)</(p|div|li|tr|h[1-6]|blockquote)>", "\n", cleaned)
    cleaned = re.sub(r"<[^>]+>", "", cleaned)
    cleaned = _html.unescape(cleaned)
    cleaned = re.sub(r"\n{3,}", "\n\n", cleaned)
    return cleaned.strip()


# ---------------------------------------------------------------------------
# Outbound: Validierung, Rate-Limit, Queueing & SMTP-Versand
# ---------------------------------------------------------------------------


def _effective_outbound_smtp(db) -> Dict[str, Any]:
    """Liefert das User-Outbound-SMTP-Profil (bevorzugt getrenntes Profil; Fallback auf System-SMTP)."""
    cfg = get_user_mail_config(db)
    if cfg["smtp"]["dedicated"]:
        return {
            "host": cfg["smtp"]["host"],
            "port": cfg["smtp"]["port"],
            "security": cfg["smtp"]["security"],
            "username": cfg["smtp"]["username"],
            "password": cfg["smtp"]["password"],
            "dedicated": True,
        }
    from modules.mail_service import get_mail_config
    sys_cfg = get_mail_config(db)
    return {
        "host": sys_cfg["host"],
        "port": sys_cfg["port"],
        "security": sys_cfg["security"],
        "username": sys_cfg["username"],
        "password": sys_cfg["password"],
        "dedicated": False,
    }


def _send_via_smtp(
    smtp_cfg: Dict[str, Any],
    *,
    from_address: str,
    from_name: str,
    to_address: str,
    subject: str,
    body_text: str,
    rfc_message_id: str,
    in_reply_to: str = "",
    references_hdr: str = "",
    user_id: int = 0,
) -> Tuple[bool, str, bool]:
    """Versendet eine User-Outbound-E-Mail via SMTP.

    Rückgabe: (ok, message_or_error, permanent_bounce)
    """
    if not smtp_cfg.get("host"):
        return False, "Kein Outbound-SMTP-Server konfiguriert.", False

    if any(_HEADER_INJECT_RE.search(v or "") for v in (from_address, from_name, to_address, subject, rfc_message_id, in_reply_to, references_hdr)):
        return False, "Ungültige Steuerzeichen in E-Mail-Headern erkannt.", True

    msg = EmailMessage()
    msg["From"] = formataddr((from_name or from_address.split("@")[0], from_address))
    msg["To"] = to_address
    msg["Reply-To"] = from_address
    msg["Subject"] = subject or "Nachricht über SAL Videos"
    msg["Date"] = email.utils.formatdate(localtime=True)
    msg["Message-ID"] = rfc_message_id
    if in_reply_to:
        msg["In-Reply-To"] = in_reply_to
    if references_hdr:
        msg["References"] = references_hdr
    msg["Auto-Submitted"] = "no"
    msg["X-Mailer"] = "SAL-Videos-Messaging"
    if user_id:
        msg["X-SAL-Sender-ID"] = str(int(user_id))
    msg.set_content(body_text, subtype="plain", charset="utf-8")

    try:
        ctx = ssl.create_default_context()
        if smtp_cfg["security"] == "ssl":
            with smtplib.SMTP_SSL(smtp_cfg["host"], int(smtp_cfg["port"]), timeout=20, context=ctx) as server:
                if smtp_cfg.get("username"):
                    server.login(smtp_cfg["username"], smtp_cfg.get("password") or "")
                server.send_message(msg, from_addr=from_address, to_addrs=[to_address])
        else:
            with smtplib.SMTP(smtp_cfg["host"], int(smtp_cfg["port"]), timeout=20) as server:
                server.ehlo()
                if smtp_cfg["security"] == "starttls":
                    server.starttls(context=ctx)
                    server.ehlo()
                if smtp_cfg.get("username"):
                    server.login(smtp_cfg["username"], smtp_cfg.get("password") or "")
                server.send_message(msg, from_addr=from_address, to_addrs=[to_address])
        return True, "Gesendet", False
    except smtplib.SMTPRecipientsRefused as exc:
        detail = str(exc)[:240]
        # 5xx = permanent bounce
        is_5xx = any(isinstance(v, tuple) and int(v[0]) >= 500 for v in (exc.recipients or {}).values())
        return False, f"Empfänger abgelehnt: {detail}", is_5xx
    except smtplib.SMTPDataError as exc:
        return False, f"SMTP-Daten-Fehler ({exc.smtp_code}): {str(exc.smtp_error)[:200]}", int(exc.smtp_code or 0) >= 500
    except smtplib.SMTPAuthenticationError:
        return False, "SMTP-Anmeldung fehlgeschlagen.", False
    except (smtplib.SMTPException, OSError, ssl.SSLError) as exc:
        return False, f"SMTP-Fehler: {str(exc)[:240]}", False


def queue_outbound_email(
    db,
    user: Dict[str, Any],
    *,
    to_email: str,
    subject: str,
    body: str,
    in_reply_to: str = "",
    references_hdr: str = "",
) -> Dict[str, Any]:
    """Validiert und stellt eine ausgehende externe E-Mail in direct_messages + user_mail_outbox ein."""
    ensure_user_mail_tables(db)
    cfg = get_user_mail_config(db)
    if not cfg["external_enabled"]:
        raise HTTPException(403, "Der Versand externer E-Mails ist derzeit deaktiviert.")

    uid = int(user["id"])
    mail_rec = get_user_mail_address(db, uid)
    if mail_rec.get("status") != "active":
        reason = mail_rec.get("suspended_reason") or "Deine E-Mail-Adresse wurde von einem Administrator gesperrt."
        raise HTTPException(403, f"Externer E-Mail-Versand gesperrt: {reason}")

    if cfg["require_verified"] and not bool(user.get("is_admin")):
        urow = db.execute("SELECT email_verified FROM users WHERE id=?", (uid,)).fetchone()
        if urow is not None and not int(urow["email_verified"] or 0):
            raise HTTPException(403, "Bitte bestätige zuerst deine Account-E-Mail-Adresse, um externe E-Mails zu senden.")

    recipient = (to_email or "").strip().lower()
    if not is_valid_email(recipient):
        raise HTTPException(422, "Bitte eine gültige externe E-Mail-Adresse eingeben.")

    clean_subject = _HEADER_INJECT_RE.sub(" ", (subject or "").strip())[:200] or "Nachricht über SAL Videos"
    clean_body = (body or "").strip()
    if not clean_body:
        raise HTTPException(422, "Die Nachricht darf nicht leer sein.")
    if len(clean_body) > 10000:
        raise HTTPException(422, "Die Nachricht ist zu lang (max. 10.000 Zeichen).")

    # Tages-Rate-Limit prüfen
    day_cutoff = (datetime.now(timezone.utc) - timedelta(hours=24)).strftime("%Y-%m-%d %H:%M:%S")
    sent_24h = int(
        db.execute(
            "SELECT COUNT(*) FROM user_mail_outbox WHERE user_id=? AND created_at>=?",
            (uid, day_cutoff),
        ).fetchone()[0]
    )
    if sent_24h >= cfg["rate_limit_per_day"] and not bool(user.get("is_admin")):
        raise HTTPException(
            429,
            f"Tageslimit für externe E-Mails erreicht ({cfg['rate_limit_per_day']} / 24h). Bitte versuche es morgen erneut.",
        )

    # Falls kein explizites In-Reply-To übergeben wurde, letztes Message-ID im selben Thread suchen
    clean_reply_to = _HEADER_INJECT_RE.sub("", (in_reply_to or "").strip())[:300]
    clean_refs = _HEADER_INJECT_RE.sub("", (references_hdr or "").strip())[:1000]
    if not clean_reply_to:
        prev = db.execute(
            """
            SELECT message_id, references_hdr
            FROM direct_messages
            WHERE recipient_id=? AND direction IN ('outbound_email', 'inbound_email')
              AND LOWER(external_email)=? AND message_id<>''
            ORDER BY id DESC LIMIT 1
            """,
            (uid, recipient),
        ).fetchone()
        if prev and prev["message_id"]:
            clean_reply_to = prev["message_id"]
            prev_refs = (prev["references_hdr"] or "").strip()
            clean_refs = (f"{prev_refs} {clean_reply_to}").strip()[:1000]

    rfc_msg_id = f"<{uuid.uuid4().hex}.{uid}@{mail_rec['domain']}>"
    from_addr = mail_rec["address"]
    from_name = _HEADER_INJECT_RE.sub(" ", str(user.get("username") or mail_rec["localpart"])).strip()[:80]
    now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")

    cur = db.execute(
        """
        INSERT INTO direct_messages (
            sender_id, recipient_id, body, created_at, is_read,
            direction, subject, external_email, external_name,
            from_address, to_address, message_id, in_reply_to, references_hdr,
            delivery_status, delivery_error
        ) VALUES (?, ?, ?, ?, 1, 'outbound_email', ?, ?, '', ?, ?, ?, ?, ?, 'queued', '')
        """,
        (
            uid,
            uid,
            clean_body,
            now_iso,
            clean_subject,
            recipient,
            from_addr,
            recipient,
            rfc_msg_id,
            clean_reply_to,
            clean_refs,
        ),
    )
    dm_id = int(cur.lastrowid)
    out_cur = db.execute(
        """
        INSERT INTO user_mail_outbox (
            dm_id, user_id, from_address, from_name, to_address, subject, body_text,
            rfc_message_id, in_reply_to, references_hdr, status, attempts, next_attempt_at, created_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'queued', 0, 0, ?)
        """,
        (
            dm_id,
            uid,
            from_addr,
            from_name,
            recipient,
            clean_subject,
            clean_body,
            rfc_msg_id,
            clean_reply_to,
            clean_refs,
            now_iso,
        ),
    )
    return {
        "dm_id": dm_id,
        "outbox_id": int(out_cur.lastrowid),
        "from_address": from_addr,
        "to_address": recipient,
        "message_id": rfc_msg_id,
        "status": "queued",
    }


def process_outbox_once(database_fn: Callable, *, limit: int = 20) -> int:
    """Verarbeitet fällige Einträge aus der getrennten user_mail_outbox-Queue."""
    now_ts = int(time.time())
    processed = 0
    with database_fn() as db:
        ensure_user_mail_tables(db)
        jobs = db.execute(
            """
            SELECT * FROM user_mail_outbox
            WHERE status='queued' AND next_attempt_at<=?
            ORDER BY id ASC LIMIT ?
            """,
            (now_ts, int(limit)),
        ).fetchall()
        if not jobs:
            return 0
        smtp_cfg = _effective_outbound_smtp(db)

    for job in jobs:
        job_id = int(job["id"])
        dm_id = int(job["dm_id"])
        attempts = int(job["attempts"] or 0) + 1
        ok, info, is_bounce = _send_via_smtp(
            smtp_cfg,
            from_address=job["from_address"],
            from_name=job["from_name"],
            to_address=job["to_address"],
            subject=job["subject"],
            body_text=job["body_text"],
            rfc_message_id=job["rfc_message_id"],
            in_reply_to=job["in_reply_to"] or "",
            references_hdr=job["references_hdr"] or "",
            user_id=int(job["user_id"]),
        )
        now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
        with database_fn() as db:
            if ok:
                db.execute(
                    "UPDATE user_mail_outbox SET status='sent', attempts=?, last_error='', sent_at=? WHERE id=?",
                    (attempts, now_iso, job_id),
                )
                db.execute(
                    "UPDATE direct_messages SET delivery_status='sent', delivery_error='' WHERE id=?",
                    (dm_id,),
                )
            elif is_bounce:
                db.execute(
                    "UPDATE user_mail_outbox SET status='bounced', attempts=?, last_error=? WHERE id=?",
                    (attempts, info[:400], job_id),
                )
                db.execute(
                    "UPDATE direct_messages SET delivery_status='bounced', delivery_error=? WHERE id=?",
                    (info[:400], dm_id),
                )
            elif attempts < 3:
                backoff = now_ts + (60 * (2 ** attempts))
                db.execute(
                    "UPDATE user_mail_outbox SET status='queued', attempts=?, last_error=?, next_attempt_at=? WHERE id=?",
                    (attempts, info[:400], backoff, job_id),
                )
                db.execute(
                    "UPDATE direct_messages SET delivery_status='queued', delivery_error=? WHERE id=?",
                    (info[:400], dm_id),
                )
            else:
                db.execute(
                    "UPDATE user_mail_outbox SET status='failed', attempts=?, last_error=? WHERE id=?",
                    (attempts, info[:400], job_id),
                )
                db.execute(
                    "UPDATE direct_messages SET delivery_status='failed', delivery_error=? WHERE id=?",
                    (info[:400], dm_id),
                )
        processed += 1
    return processed


# ---------------------------------------------------------------------------
# Inbound: Eingehende E-Mails parsen, zuordnen, sanitizen & zustellen
# ---------------------------------------------------------------------------


def _decode_mime_header(raw: str) -> str:
    if not raw:
        return ""
    try:
        return str(email.header.make_header(email.header.decode_header(raw))).strip()
    except Exception:
        return str(raw).strip()


def parse_raw_rfc822(raw_bytes: bytes) -> Dict[str, Any]:
    msg = email.message_from_bytes(raw_bytes, policy=email.policy.default)
    from_raw = _decode_mime_header(msg.get("From", ""))
    from_name, from_addr = parseaddr(from_raw)
    to_candidates: List[str] = []
    for hdr in ("Delivered-To", "X-Original-To", "Envelope-To", "To", "Cc"):
        for val in msg.get_all(hdr, []):
            for _, addr in getaddresses([val]):
                clean = (addr or "").strip().lower()
                if clean and clean not in to_candidates:
                    to_candidates.append(clean)

    subject = _decode_mime_header(msg.get("Subject", ""))
    message_id = (msg.get("Message-ID") or "").strip()
    in_reply_to = (msg.get("In-Reply-To") or "").strip()
    references = (msg.get("References") or "").strip()

    text_parts: List[str] = []
    html_parts: List[str] = []
    attachments: List[Dict[str, Any]] = []
    is_dsn = (msg.get_content_type() or "").lower() == "multipart/report" or "mailer-daemon" in from_addr.lower()

    if msg.is_multipart():
        for part in msg.walk():
            ctype = (part.get_content_type() or "").lower()
            disp = (part.get_content_disposition() or "").lower()
            if ctype == "message/delivery-status":
                is_dsn = True
            if disp == "attachment" or (part.get_filename() and ctype not in ("text/plain", "text/html")):
                fname = _decode_mime_header(part.get_filename() or "anhang")[:140]
                payload = part.get_payload(decode=True) or b""
                size = len(payload)
                if len(attachments) < DEFAULT_MAX_ATTACHMENTS:
                    attachments.append({
                        "filename": fname,
                        "content_type": ctype[:80],
                        "size": size,
                        "blocked": size > DEFAULT_MAX_ATTACHMENT_BYTES,
                    })
                continue
            if ctype == "text/plain":
                try:
                    text_parts.append(part.get_content())
                except Exception:
                    payload = part.get_payload(decode=True) or b""
                    text_parts.append(payload.decode("utf-8", errors="replace"))
            elif ctype == "text/html":
                try:
                    html_parts.append(part.get_content())
                except Exception:
                    payload = part.get_payload(decode=True) or b""
                    html_parts.append(payload.decode("utf-8", errors="replace"))
    else:
        ctype = (msg.get_content_type() or "text/plain").lower()
        try:
            content = msg.get_content()
        except Exception:
            content = (msg.get_payload(decode=True) or b"").decode("utf-8", errors="replace")
        if ctype == "text/html":
            html_parts.append(str(content))
        else:
            text_parts.append(str(content))

    return {
        "from_email": from_addr.strip().lower(),
        "from_name": from_name.strip()[:120],
        "to_candidates": to_candidates,
        "subject": subject[:200],
        "text": "\n".join(text_parts).strip(),
        "html": "\n".join(html_parts).strip(),
        "message_id": message_id[:300],
        "in_reply_to": in_reply_to[:300],
        "references": references[:1000],
        "attachments": attachments,
        "is_dsn": is_dsn,
    }


def ingest_inbound_email(db, payload: Dict[str, Any]) -> Dict[str, Any]:
    """Verarbeitet eine eingehende E-Mail, ordnet sie dem passenden User-Thread zu und speichert sie."""
    ensure_user_mail_tables(db)
    from_email = (payload.get("from_email") or "").strip().lower()
    from_name = _HEADER_INJECT_RE.sub(" ", str(payload.get("from_name") or "")).strip()[:120]
    to_candidates = [str(x).strip().lower() for x in (payload.get("to_candidates") or []) if str(x).strip()]
    if payload.get("to_email"):
        te = str(payload["to_email"]).strip().lower()
        if te not in to_candidates:
            to_candidates.insert(0, te)

    subject = _HEADER_INJECT_RE.sub(" ", str(payload.get("subject") or "")).strip()[:200] or "(Kein Betreff)"
    msg_id = _HEADER_INJECT_RE.sub("", str(payload.get("message_id") or "")).strip()[:300]
    in_reply_to = _HEADER_INJECT_RE.sub("", str(payload.get("in_reply_to") or "")).strip()[:300]
    references = _HEADER_INJECT_RE.sub("", str(payload.get("references") or "")).strip()[:1000]
    raw_html = str(payload.get("html") or "")
    raw_text = str(payload.get("text") or "").strip()
    attachments = list(payload.get("attachments") or [])[:DEFAULT_MAX_ATTACHMENTS]
    is_dsn = bool(payload.get("is_dsn"))

    # Duplikat-Schutz über Message-ID
    if msg_id:
        dup = db.execute(
            "SELECT id, recipient_id FROM direct_messages WHERE message_id=? AND direction='inbound_email' LIMIT 1",
            (msg_id,),
        ).fetchone()
        if dup:
            return {"ok": True, "duplicate": True, "dm_id": int(dup["id"]), "user_id": int(dup["recipient_id"])}

    # Bounce / DSN-Erkennung -> passende Outbound-Nachricht als bounced markieren
    if is_dsn and (in_reply_to or references):
        ref_ids = [t for t in re.split(r"\s+", f"{in_reply_to} {references}".strip()) if t]
        for ref in ref_ids:
            row = db.execute(
                "SELECT id, dm_id FROM user_mail_outbox WHERE rfc_message_id=? LIMIT 1",
                (ref,),
            ).fetchone()
            if row:
                err_txt = (raw_text or subject)[:350] or "Unzustellbar (Bounce erhalten)"
                db.execute("UPDATE user_mail_outbox SET status='bounced', last_error=? WHERE id=?", (err_txt, int(row["id"])))
                db.execute("UPDATE direct_messages SET delivery_status='bounced', delivery_error=? WHERE id=?", (err_txt, int(row["dm_id"])))
                return {"ok": True, "bounced_dm_id": int(row["dm_id"])}

    # Ziel-User anhand der Empfänger-Adressen auflösen
    target_rec = None
    matched_to = ""
    for cand in to_candidates:
        rec = resolve_user_by_mail_address(db, cand)
        if rec:
            target_rec = rec
            matched_to = cand
            break

    # Fallback: Thread-Matching über In-Reply-To / References
    if not target_rec and (in_reply_to or references):
        for ref in re.split(r"\s+", f"{in_reply_to} {references}".strip()):
            if not ref:
                continue
            orig = db.execute(
                "SELECT recipient_id, from_address FROM direct_messages WHERE message_id=? LIMIT 1",
                (ref,),
            ).fetchone()
            if orig:
                target_rec = get_user_mail_address(db, int(orig["recipient_id"]))
                matched_to = orig["from_address"] or target_rec["address"]
                break

    if not target_rec:
        return {"ok": False, "error": "Kein passender Benutzer für Empfänger gefunden."}

    if target_rec.get("status") != "active":
        return {"ok": False, "error": "Empfänger-Adresse ist gesperrt."}

    uid = int(target_rec["user_id"])
    safe_html = sanitize_email_html(raw_html) if raw_html else ""
    body_text = raw_text or html_to_plain_text(raw_html) or "(Leere E-Mail)"
    body_text = body_text[:12000]

    if not from_email:
        from_email = "unbekannt@external.invalid"

    now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
    cur = db.execute(
        """
        INSERT INTO direct_messages (
            sender_id, recipient_id, body, created_at, is_read,
            direction, subject, external_email, external_name,
            from_address, to_address, message_id, in_reply_to, references_hdr,
            delivery_status, delivery_error, body_html_safe, attachments_json
        ) VALUES (?, ?, ?, ?, 0, 'inbound_email', ?, ?, ?, ?, ?, ?, ?, ?, 'delivered', '', ?, ?)
        """,
        (
            uid,
            uid,
            body_text,
            now_iso,
            subject,
            from_email,
            from_name,
            from_email,
            matched_to or target_rec["address"],
            msg_id or f"<in-{uuid.uuid4().hex}@{target_rec['domain']}>",
            in_reply_to,
            references,
            safe_html[:40000],
            json.dumps(attachments, ensure_ascii=False),
        ),
    )
    return {"ok": True, "dm_id": int(cur.lastrowid), "user_id": uid, "to_address": matched_to or target_rec["address"]}


def poll_imap_catchall_once(database_fn: Callable) -> int:
    """Ruft optional ungelesene E-Mails aus einem Catch-All-IMAP-Postfach ab (ideal für docker-mailserver)."""
    with database_fn() as db:
        cfg = get_user_mail_config(db)
    imap_cfg = cfg["imap"]
    if not imap_cfg["enabled"]:
        return 0

    imported = 0
    try:
        ctx = ssl.create_default_context()
        if os.environ.get("SAL_MAIL_TLS_VERIFY", "true").strip().lower() in ("0", "false", "no"):
            ctx.check_hostname = False
            ctx.verify_mode = ssl.CERT_NONE
        with imaplib.IMAP4_SSL(imap_cfg["host"], int(imap_cfg["port"]), ssl_context=ctx) as client:
            client.login(imap_cfg["username"], imap_cfg["password"])
            status, _ = client.select(imap_cfg["folder"])
            if status != "OK":
                return 0
            status, data = client.search(None, "UNSEEN")
            if status != "OK" or not data or not data[0]:
                return 0
            msg_nums = data[0].split()[:25]
            for num in msg_nums:
                st, fetched = client.fetch(num, "(RFC822)")
                if st != "OK" or not fetched:
                    continue
                raw_bytes = b""
                for part in fetched:
                    if isinstance(part, tuple) and isinstance(part[1], (bytes, bytearray)):
                        raw_bytes = bytes(part[1])
                        break
                if not raw_bytes:
                    continue
                parsed = parse_raw_rfc822(raw_bytes)
                with database_fn() as db:
                    res = ingest_inbound_email(db, parsed)
                if res.get("ok"):
                    imported += 1
                client.store(num, "+FLAGS", "\\Seen")
    except Exception as exc:
        logger.warning("IMAP Catch-All-Abruf fehlgeschlagen: %s", exc)
    return imported


def start_user_mail_workers(database_fn: Callable) -> None:
    """Startet die getrennte User-Outbound-Queue und den optionalen IMAP-Inbound-Poller."""
    global _OUTBOX_WORKER_STARTED, _IMAP_WORKER_STARTED
    with _WORKER_LOCK:
        if not _OUTBOX_WORKER_STARTED:
            _OUTBOX_WORKER_STARTED = True

            def _outbox_loop():
                while True:
                    try:
                        process_outbox_once(database_fn, limit=20)
                    except Exception:
                        logger.exception("Fehler im User-Mail-Outbox-Worker")
                    time.sleep(5)

            threading.Thread(target=_outbox_loop, name="sal-user-mail-outbox", daemon=True).start()

        if not _IMAP_WORKER_STARTED:
            _IMAP_WORKER_STARTED = True
            poll_sec = _int_val(os.environ.get("SAL_MAIL_INBOUND_IMAP_POLL_SECONDS"), 25, 10, 600)

            def _imap_loop():
                time.sleep(8)
                while True:
                    try:
                        poll_imap_catchall_once(database_fn)
                    except Exception:
                        logger.exception("Fehler im User-Mail-IMAP-Poller")
                    time.sleep(poll_sec)

            threading.Thread(target=_imap_loop, name="sal-user-mail-imap", daemon=True).start()


# ---------------------------------------------------------------------------
# Admin-Panel & API-Routen (Domain-Wechsel, Sperren, Failed-Deliveries, Inbound-Webhook)
# ---------------------------------------------------------------------------


def render_user_mail_admin_panel(db, prefix: str = "/SALVideos") -> str:
    ensure_user_mail_tables(db)
    cfg = get_user_mail_config(db)
    total_addrs = int(db.execute("SELECT COUNT(*) FROM user_mail_addresses").fetchone()[0])
    suspended_addrs = int(db.execute("SELECT COUNT(*) FROM user_mail_addresses WHERE status<>'active'").fetchone()[0])
    failed_cnt = int(db.execute("SELECT COUNT(*) FROM user_mail_outbox WHERE status IN ('failed','bounced')").fetchone()[0])
    queued_cnt = int(db.execute("SELECT COUNT(*) FROM user_mail_outbox WHERE status='queued'").fetchone()[0])

    user_rows = db.execute(
        """
        SELECT m.*, u.username, u.email_verified,
               (SELECT COUNT(*) FROM user_mail_outbox o WHERE o.user_id=m.user_id AND o.created_at>=?) AS sent_24h
        FROM user_mail_addresses m
        JOIN users u ON u.id = m.user_id
        ORDER BY CASE WHEN m.status<>'active' THEN 0 ELSE 1 END, m.id DESC
        LIMIT 80
        """,
        ((datetime.now(timezone.utc) - timedelta(hours=24)).strftime("%Y-%m-%d %H:%M:%S"),),
    ).fetchall()

    failed_rows = db.execute(
        """
        SELECT o.*, u.username
        FROM user_mail_outbox o
        JOIN users u ON u.id = o.user_id
        WHERE o.status IN ('failed', 'bounced', 'queued')
        ORDER BY o.id DESC
        LIMIT 40
        """
    ).fetchall()

    sec_opts = "".join(
        f'<option value="{val}" {"selected" if cfg["smtp"]["security"] == val else ""}>{lbl}</option>'
        for val, lbl in [
            ("starttls", "STARTTLS (Port 587)"),
            ("ssl", "SSL / TLS direkt (Port 465)"),
            ("none", "Unverschlüsselt (lokales Netz · Port 25)"),
        ]
    )

    user_table_rows = []
    for r in user_rows:
        is_act = r["status"] == "active"
        badge = '<span class="status status-active">Aktiv</span>' if is_act else '<span class="status status-blocked">Gesperrt</span>'
        reason_txt = f'<small style="color:#b91c1c">{escape(r["suspended_reason"])}</small>' if r["suspended_reason"] else ""
        toggle_action = "suspend" if is_act else "activate"
        toggle_label = "🔒 Sperren" if is_act else "🔓 Freigeben"
        btn_cls = ' class="danger"' if is_act else ""
        user_table_rows.append(
            f"<tr>"
            f"<td><strong>{escape(r['username'])}</strong><small>ID #{r['user_id']}</small></td>"
            f"<td><code>{escape(r['address'])}</code></td>"
            f"<td>{badge}{reason_txt}</td>"
            f"<td>{int(r['sent_24h'] or 0)} / {cfg['rate_limit_per_day']}</td>"
            f"<td><form method=\"post\" action=\"{escape(prefix)}/admin/user-mail/address/{int(r['user_id'])}\" data-admin-ajax>"
            f"<input type=\"hidden\" name=\"action\" value=\"{toggle_action}\">"
            + (f'<input type="text" name="reason" placeholder="Sperrgrund (optional)" maxlength="180" style="max-width:170px">' if is_act else "")
            + f"<button type=\"submit\"{btn_cls}>{toggle_label}</button><output data-admin-status></output></form></td>"
            f"</tr>"
        )

    failed_table_rows = []
    for frow in failed_rows:
        st = frow["status"]
        st_badge = (
            '<span class="status status-blocked">Bounce</span>' if st == "bounced"
            else '<span class="status status-blocked">Fehlgeschlagen</span>' if st == "failed"
            else '<span class="status status-inactive">Warteschlange</span>'
        )
        retry_btn = (
            f'<form method="post" action="{escape(prefix)}/admin/user-mail/outbox/{int(frow["id"])}/retry" data-admin-ajax>'
            '<button type="submit">↻ Erneut senden</button><output data-admin-status></output></form>'
            if st in ("failed", "bounced") else ""
        )
        failed_table_rows.append(
            f"<tr>"
            f"<td><strong>{escape(frow['username'])}</strong><small>{escape(frow['from_address'])}</small></td>"
            f"<td><code>{escape(frow['to_address'])}</code><small>{escape(frow['subject'][:60])}</small></td>"
            f"<td>{st_badge}<small>Versuche: {int(frow['attempts'] or 0)}</small></td>"
            f"<td><small style=\"color:#991b1b\">{escape((frow['last_error'] or '—')[:180])}</small></td>"
            f"<td>{retry_btn}</td>"
            f"</tr>"
        )

    return (
        '<div class="admin-panel-box">'
        '<div style="display:flex;justify-content:space-between;align-items:center;gap:10px;flex-wrap:wrap;margin-bottom:10px">'
        '<h3 style="margin:0">📬 Benutzer-E-Mail-Adressen &amp; Externes Nachrichtensystem</h3>'
        f'<span class="status {"status-active" if cfg["external_enabled"] else "status-inactive"}">'
        f'{"Externes Senden aktiv" if cfg["external_enabled"] else "Externes Senden pausiert"} · @{escape(cfg["domain"])}</span></div>'
        f'<p style="margin:0 0 12px;font-size:13.5px;color:#475569">Zugewiesene Adressen: <strong>{total_addrs}</strong> '
        f'· Gesperrt: <strong>{suspended_addrs}</strong> · In Warteschlange: <strong>{queued_cnt}</strong> '
        f'· Fehlgeschlagen/Bounce: <strong>{failed_cnt}</strong></p>'
        f'<form method="post" action="{escape(prefix)}/admin/user-mail/settings" data-admin-ajax style="display:grid;gap:12px">'
        '<div class="admin-form-grid">'
        f'<label>Aktive Mail-Domain (z. B. example.local)<input type="text" name="domain" maxlength="253" value="{escape(cfg["domain"], quote=True)}" required></label>'
        f'<label>Max. Localpart-Länge<input type="number" name="localpart_max_len" min="8" max="64" value="{cfg["localpart_max_len"]}" required></label>'
        f'<label>Tageslimit pro User (externe Mails / 24h)<input type="number" name="rate_limit_per_day" min="1" max="5000" value="{cfg["rate_limit_per_day"]}" required></label>'
        f'<label>Inbound-Webhook-Secret (Bearer / X-SAL-Mail-Secret)<input type="text" name="inbound_secret" maxlength="160" value="{escape(cfg["inbound_secret"], quote=True)}" autocomplete="off"></label>'
        '</div>'
        f'<label>Zusätzliche gesperrte Namen (kommagetrennt)<input type="text" name="reserved_names" maxlength="1000" value="{escape(", ".join(cfg["reserved_names"]), quote=True)}"></label>'
        '<div style="display:flex;gap:18px;flex-wrap:wrap">'
        f'<label style="display:inline-flex;align-items:center;gap:8px;font-weight:700"><input type="checkbox" name="external_enabled" value="1" {"checked" if cfg["external_enabled"] else ""} style="width:auto;margin:0"> Externen E-Mail-Versand erlauben</label>'
        f'<label style="display:inline-flex;align-items:center;gap:8px;font-weight:700"><input type="checkbox" name="require_verified" value="1" {"checked" if cfg["require_verified"] else ""} style="width:auto;margin:0"> Verifizierten Account für externe Mails verlangen</label>'
        '</div>'
        '<details style="border:1px solid #cbd5e1;border-radius:10px;padding:12px 14px;background:#f8fafc">'
        '<summary style="cursor:pointer;font-weight:700">🔀 Getrenntes User-Outbound-SMTP-Profil (Reputationstrennung · optional)</summary>'
        '<p style="font-size:12.5px;color:#475569;margin:8px 0">Leer lassen, um den allgemeinen System-SMTP-Server zu nutzen. Für optimale Zustellbarkeit empfiehlt sich ein separates SMTP-Relay/Konto für User-Mails.</p>'
        '<div class="admin-form-grid">'
        f'<label>User-SMTP-Host<input type="text" name="user_smtp_host" maxlength="255" value="{escape(cfg["smtp"]["host"], quote=True)}" placeholder="z. B. example.local"></label>'
        f'<label>User-SMTP-Port<input type="number" name="user_smtp_port" min="1" max="65535" value="{cfg["smtp"]["port"]}"></label>'
        f'<label>Verschlüsselung<select name="user_smtp_security">{sec_opts}</select></label>'
        f'<label>User-SMTP-Benutzername<input type="text" name="user_smtp_username" maxlength="255" value="{escape(cfg["smtp"]["username"], quote=True)}" autocomplete="off"></label>'
        f'<label>User-SMTP-Passwort <small>({"gespeichert ✓" if cfg["smtp"]["has_password"] else "nicht gesetzt"})</small><input type="password" name="user_smtp_password" maxlength="500" autocomplete="new-password" placeholder="Leer lassen zum Behalten"></label>'
        '</div></details>'
        '<details style="border:1px solid #cbd5e1;border-radius:10px;padding:12px 14px;background:#f8fafc">'
        '<summary style="cursor:pointer;font-weight:700">📥 Inbound-Empfang: Webhook &amp; Optionaler IMAP-Catch-All-Abruf</summary>'
        f'<p style="font-size:12.5px;color:#475569;margin:8px 0">Webhook-Endpunkt: <code>POST {escape(prefix)}/api/mail/inbound</code> (Header: <code>Authorization: Bearer &lt;Secret&gt;</code>). '
        'Alternativ kann direkt ein Catch-All-Postfach (z. B. <code>admin@example.local</code>) per IMAP abgeholt werden:</p>'
        f'<label style="display:inline-flex;align-items:center;gap:8px;font-weight:700;margin-bottom:8px"><input type="checkbox" name="imap_enabled" value="1" {"checked" if cfg["imap"]["flag"] else ""} style="width:auto;margin:0"> Automatischen IMAP-Catch-All-Abruf aktivieren</label>'
        '<div class="admin-form-grid">'
        f'<label>IMAP-Host<input type="text" name="imap_host" maxlength="255" value="{escape(cfg["imap"]["host"], quote=True)}" placeholder="example.local"></label>'
        f'<label>IMAP-Port<input type="number" name="imap_port" min="1" max="65535" value="{cfg["imap"]["port"]}"></label>'
        f'<label>IMAP-Benutzername<input type="text" name="imap_username" maxlength="255" value="{escape(cfg["imap"]["username"], quote=True)}" placeholder="admin@example.local" autocomplete="off"></label>'
        f'<label>IMAP-Passwort <small>({"gespeichert ✓" if cfg["imap"]["has_password"] else "nicht gesetzt"})</small><input type="password" name="imap_password" maxlength="500" autocomplete="new-password" placeholder="Leer lassen zum Behalten"></label>'
        f'<label>IMAP-Ordner<input type="text" name="imap_folder" maxlength="100" value="{escape(cfg["imap"]["folder"], quote=True)}"></label>'
        '</div></details>'
        '<div style="display:flex;gap:10px;align-items:center;flex-wrap:wrap">'
        '<button type="submit">💾 Benutzer-Mail-Einstellungen speichern</button>'
        '<output data-admin-status></output></div></form>'
        f'<form method="post" action="{escape(prefix)}/admin/user-mail/backfill" data-admin-ajax style="margin-top:10px">'
        '<button type="submit">🔄 Fehlende User-Adressen jetzt nacherzeugen (Backfill)</button>'
        '<output data-admin-status></output></form></div>'
        '<div class="admin-panel-box">'
        f'<h3>⚠️ Fehlgeschlagene &amp; offene Zustellungen ({len(failed_rows)})</h3>'
        + (
            '<table><thead><tr><th>Absender</th><th>Empfänger / Betreff</th><th>Status</th><th>Fehler</th><th>Aktion</th></tr></thead>'
            f'<tbody>{"".join(failed_table_rows)}</tbody></table>'
            if failed_table_rows else '<p style="color:#64748b;margin:0">Keine fehlgeschlagenen oder ausstehenden Zustellungen.</p>'
        )
        + '</div>'
        '<div class="admin-panel-box">'
        f'<h3>👤 Benutzer-Mail-Adressen verwalten ({total_addrs})</h3>'
        '<table><thead><tr><th>Benutzer</th><th>E-Mail-Adresse</th><th>Status</th><th>24h-Limit</th><th>Aktion</th></tr></thead>'
        f'<tbody>{"".join(user_table_rows) or "<tr><td colspan=5>Noch keine Adressen vorhanden.</td></tr>"}</tbody></table>'
        '</div>'
    )


def install_user_mail_routes(app, database: Callable, require_admin: Callable, prefix: str = "/SALVideos") -> None:
    from modules.mail_service import encrypt_mail_password

    @app.post("/admin/user-mail/settings")
    def admin_save_user_mail_settings(
        request: Request,
        domain: str = Form(...),
        localpart_max_len: int = Form(DEFAULT_LOCALPART_MAX_LEN),
        rate_limit_per_day: int = Form(DEFAULT_RATE_LIMIT_PER_DAY),
        reserved_names: str = Form(""),
        inbound_secret: str = Form(""),
        external_enabled: str = Form("0"),
        require_verified: str = Form("0"),
        user_smtp_host: str = Form(""),
        user_smtp_port: int = Form(587),
        user_smtp_security: str = Form("starttls"),
        user_smtp_username: str = Form(""),
        user_smtp_password: str = Form(""),
        imap_enabled: str = Form("0"),
        imap_host: str = Form(""),
        imap_port: int = Form(993),
        imap_username: str = Form(""),
        imap_password: str = Form(""),
        imap_folder: str = Form("INBOX"),
    ):
        require_admin(request)
        clean_dom = normalize_domain(domain)
        if not clean_dom:
            raise HTTPException(422, "Bitte eine gültige Domain eingeben (z. B. example.local).")
        clean_sec = (user_smtp_security or "starttls").strip().lower()
        if clean_sec not in ("starttls", "ssl", "none"):
            clean_sec = "starttls"

        with database() as db:
            ensure_user_mail_tables(db)
            old_cfg = get_user_mail_config(db)
            migrated_msg = ""
            if clean_dom != old_cfg["domain"]:
                _, migrated_msg, _ = switch_mail_domain(db, clean_dom)

            updates = [
                ("user_mail_domain", clean_dom),
                ("user_mail_localpart_max_len", str(_int_val(localpart_max_len, DEFAULT_LOCALPART_MAX_LEN, 8, 64))),
                ("user_mail_rate_limit_per_day", str(_int_val(rate_limit_per_day, DEFAULT_RATE_LIMIT_PER_DAY, 1, 5000))),
                ("user_mail_reserved_names", reserved_names.strip()[:1000]),
                ("user_mail_external_enabled", "1" if _bool_val(external_enabled, False) else "0"),
                ("user_mail_require_verified", "1" if _bool_val(require_verified, False) else "0"),
                ("user_mail_smtp_host", user_smtp_host.strip()[:255]),
                ("user_mail_smtp_port", str(_int_val(user_smtp_port, 587, 1, 65535))),
                ("user_mail_smtp_security", clean_sec),
                ("user_mail_smtp_username", user_smtp_username.strip()[:255]),
                ("user_mail_imap_enabled", "1" if _bool_val(imap_enabled, False) else "0"),
                ("user_mail_imap_host", imap_host.strip()[:255]),
                ("user_mail_imap_port", str(_int_val(imap_port, 993, 1, 65535))),
                ("user_mail_imap_username", imap_username.strip()[:255]),
                ("user_mail_imap_folder", (imap_folder.strip() or "INBOX")[:100]),
            ]
            if inbound_secret.strip():
                updates.append(("user_mail_inbound_secret", inbound_secret.strip()[:160]))
            if user_smtp_password.strip():
                updates.append(("user_mail_smtp_password", encrypt_mail_password(user_smtp_password.strip())))
            if imap_password.strip():
                updates.append(("user_mail_imap_password", encrypt_mail_password(imap_password.strip())))

            for k, v in updates:
                db.execute(
                    "INSERT INTO video_settings(key, value) VALUES (?, ?) "
                    "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                    (k, v),
                )
        try:
            from modules.cache_layer import invalidate_settings_cache
            invalidate_settings_cache()
        except Exception:
            pass
        msg = "Benutzer-Mail-Einstellungen gespeichert."
        if migrated_msg:
            msg = f"{msg} {migrated_msg}"
        return JSONResponse({"ok": True, "message": msg})

    @app.post("/admin/user-mail/backfill")
    def admin_backfill_user_mail(request: Request):
        require_admin(request)
        with database() as db:
            created = backfill_user_mail_addresses(db)
        return JSONResponse({"ok": True, "created": created, "message": f"Backfill abgeschlossen: {created} neue Adresse(n) zugewiesen."})

    @app.post("/admin/user-mail/address/{target_user_id}")
    def admin_toggle_user_mail_address(
        target_user_id: int,
        request: Request,
        action: str = Form(...),
        reason: str = Form(""),
    ):
        require_admin(request)
        if action not in ("suspend", "activate"):
            raise HTTPException(422, "Ungültige Aktion.")
        now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
        with database() as db:
            ensure_user_mail_tables(db)
            row = db.execute("SELECT user_id FROM user_mail_addresses WHERE user_id=?", (int(target_user_id),)).fetchone()
            if not row:
                raise HTTPException(404, "Mail-Adresse nicht gefunden.")
            if action == "suspend":
                db.execute(
                    "UPDATE user_mail_addresses SET status='suspended', suspended_reason=?, updated_at=? WHERE user_id=?",
                    (reason.strip()[:200], now_iso, int(target_user_id)),
                )
                msg = "Benutzer-Mail-Adresse wurde gesperrt."
            else:
                db.execute(
                    "UPDATE user_mail_addresses SET status='active', suspended_reason='', updated_at=? WHERE user_id=?",
                    (now_iso, int(target_user_id)),
                )
                msg = "Benutzer-Mail-Adresse wurde wieder freigegeben."
        return JSONResponse({"ok": True, "message": msg})

    @app.post("/admin/user-mail/outbox/{outbox_id}/retry")
    def admin_retry_outbox(outbox_id: int, request: Request):
        require_admin(request)
        with database() as db:
            ensure_user_mail_tables(db)
            row = db.execute("SELECT id, dm_id FROM user_mail_outbox WHERE id=?", (int(outbox_id),)).fetchone()
            if not row:
                raise HTTPException(404, "Outbox-Eintrag nicht gefunden.")
            db.execute(
                "UPDATE user_mail_outbox SET status='queued', attempts=0, last_error='', next_attempt_at=0 WHERE id=?",
                (int(outbox_id),),
            )
            db.execute(
                "UPDATE direct_messages SET delivery_status='queued', delivery_error='' WHERE id=?",
                (int(row["dm_id"]),),
            )
        return JSONResponse({"ok": True, "message": "Zustellung erneut in die Warteschlange gestellt."})

    @app.post("/api/mail/inbound")
    async def api_mail_inbound(request: Request):
        """Inbound-Webhook für eingehende E-Mails (Postfix-Pipe, Milter, Forwarder oder Mail-Gateway)."""
        with database() as db:
            cfg = get_user_mail_config(db)
        expected = cfg["inbound_secret"]
        auth_hdr = (request.headers.get("authorization") or "").strip()
        token = auth_hdr[7:].strip() if auth_hdr.lower().startswith("bearer ") else (request.headers.get("x-sal-mail-secret") or "").strip()
        if not expected or not token or not hmac.compare_digest(token, expected):
            raise HTTPException(401, "Ungültiges Inbound-Secret.")

        ctype = (request.headers.get("content-type") or "").lower()
        body_bytes = await request.body()
        if len(body_bytes) > 25 * 1024 * 1024:
            raise HTTPException(413, "E-Mail zu groß (max. 25 MB).")

        if "message/rfc822" in ctype or "text/plain" in ctype:
            parsed = parse_raw_rfc822(body_bytes)
        else:
            try:
                data = json.loads(body_bytes.decode("utf-8"))
            except Exception as exc:
                raise HTTPException(400, "Ungültiges JSON-Format.") from exc
            if isinstance(data, dict) and data.get("raw_rfc822"):
                parsed = parse_raw_rfc822(str(data["raw_rfc822"]).encode("utf-8", errors="replace"))
            elif isinstance(data, dict):
                to_list = data.get("to_candidates") or data.get("recipients") or []
                if isinstance(to_list, str):
                    to_list = [to_list]
                if data.get("to"):
                    to_list = [data["to"], *to_list]
                parsed = {
                    "from_email": str(data.get("from_email") or data.get("from") or "").strip().lower(),
                    "from_name": str(data.get("from_name") or "").strip(),
                    "to_candidates": to_list,
                    "subject": str(data.get("subject") or ""),
                    "text": str(data.get("text") or data.get("body") or ""),
                    "html": str(data.get("html") or ""),
                    "message_id": str(data.get("message_id") or ""),
                    "in_reply_to": str(data.get("in_reply_to") or ""),
                    "references": str(data.get("references") or ""),
                    "attachments": data.get("attachments") or [],
                    "is_dsn": bool(data.get("is_dsn")),
                }
            else:
                raise HTTPException(400, "Ungültige Payload-Struktur.")

        with database() as db:
            result = ingest_inbound_email(db, parsed)
        if not result.get("ok"):
            raise HTTPException(404, result.get("error") or "Empfänger nicht gefunden.")
        return JSONResponse(result, headers={"Cache-Control": "no-store"})
