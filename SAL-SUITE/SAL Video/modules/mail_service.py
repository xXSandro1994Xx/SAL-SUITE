"""SMTP-Mailserver-Konfiguration, Konto-E-Mails (Passwort-Reset & Aktivierung) und Benachrichtigungsregeln für SAL Videos."""
import base64
import hashlib
import logging
import os
import re
import secrets
import smtplib
import ssl
import threading
import time
from email.message import EmailMessage
from email.utils import formataddr
from html import escape
from typing import Any, Callable, Dict, List, Optional, Tuple

from cryptography.fernet import Fernet, InvalidToken
from fastapi import Form, HTTPException, Request
from fastapi.responses import JSONResponse

logger = logging.getLogger(__name__)

_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
_PLACEHOLDER_RE = re.compile(r"\{([a-zA-Z0-9_]+)\}")
_LIVE_MAIL_COOLDOWN: Dict[int, float] = {}
_LIVE_MAIL_LOCK = threading.Lock()

MAIL_EVENT_TYPES: Dict[str, Dict[str, str]] = {
    "new_upload": {
        "label": "🎬 Neues Video / Short (an Abonnenten & Follower)",
        "pref_col": "notify_uploads",
        "placeholders": "{username}, {channel_title}, {video_title}, {kind}, {url}, {site_title}",
    },
    "live_started": {
        "label": "🔴 Kanal geht live (an Abonnenten & Follower)",
        "pref_col": "notify_live",
        "placeholders": "{username}, {channel_title}, {stream_title}, {url}, {site_title}",
    },
    "new_comment": {
        "label": "💬 Neuer Kommentar unter eigenem Video (an Kanalinhaber)",
        "pref_col": "notify_comments",
        "placeholders": "{username}, {channel_title}, {video_title}, {actor}, {comment}, {url}, {site_title}",
    },
    "new_subscriber": {
        "label": "⭐ Neuer Abonnent / Follower (an Kanalinhaber)",
        "pref_col": "notify_community",
        "placeholders": "{username}, {channel_title}, {actor}, {action_label}, {url}, {site_title}",
    },
    "new_channel_member": {
        "label": "🌟 Neue Kanal-Mitgliedschaft (an Kanalinhaber)",
        "pref_col": "notify_community",
        "placeholders": "{username}, {channel_title}, {actor}, {tier_name}, {url}, {site_title}",
    },
    "new_user_registered": {
        "label": "👤 Neue Benutzer-Registrierung (an Admins)",
        "pref_col": "",
        "placeholders": "{username}, {email}, {url}, {site_title}",
    },
}

DEFAULT_MAIL_RULES: List[Tuple[str, str, int, str, str]] = [
    (
        "Neuer Upload von abonniertem Kanal",
        "new_upload",
        1,
        "🎬 {channel_title} hat ein neues {kind} hochgeladen: {video_title}",
        "Hallo {username},\n\n{channel_title} hat gerade ein neues {kind} veröffentlicht:\n\n"
        "Titel: {video_title}\nJetzt ansehen: {url}\n\n"
        "Du kannst deine E-Mail-Benachrichtigungen jederzeit im Benutzer-Portal anpassen.\n\nViele Grüße\n{site_title}",
    ),
    (
        "Abonnierter Kanal ist jetzt live",
        "live_started",
        1,
        "🔴 {channel_title} ist jetzt LIVE: {stream_title}",
        "Hallo {username},\n\n{channel_title} hat gerade einen Livestream gestartet:\n\n"
        "{stream_title}\nDirekt zuschauen: {url}\n\nViele Grüße\n{site_title}",
    ),
    (
        "Neuer Kommentar unter deinem Video",
        "new_comment",
        1,
        "💬 Neuer Kommentar von {actor} zu „{video_title}“",
        "Hallo {username},\n\n{actor} hat einen neuen Kommentar zu deinem Video „{video_title}“ geschrieben:\n\n"
        "„{comment}“\n\nKommentar ansehen: {url}\n\nViele Grüße\n{site_title}",
    ),
    (
        "Neuer Abonnent oder Follower",
        "new_subscriber",
        1,
        "⭐ {actor} {action_label} jetzt deinem Kanal {channel_title}",
        "Hallo {username},\n\n{actor} {action_label} jetzt deinem Kanal {channel_title}!\n\n"
        "Kanal öffnen: {url}\n\nViele Grüße\n{site_title}",
    ),
    (
        "Neue Kanal-Mitgliedschaft",
        "new_channel_member",
        1,
        "🌟 Neues Kanal-Mitglied bei {channel_title}: {actor}",
        "Hallo {username},\n\n{actor} ist deinem Kanal {channel_title} als Mitglied ({tier_name}) beigetreten!\n\n"
        "Zur Übersicht: {url}\n\nViele Grüße\n{site_title}",
    ),
]


def _mail_fernet() -> Fernet:
    raw = os.environ.get("SAL_VIDEO_SESSION_SECRET", "sal-video-dev-secret")
    key = base64.urlsafe_b64encode(hashlib.sha256(("sal-video-mail-smtp:" + raw).encode()).digest())
    return Fernet(key)


def encrypt_mail_password(plain: str) -> str:
    return _mail_fernet().encrypt(plain.encode("utf-8")).decode("ascii")


def decrypt_mail_password(token: str) -> str:
    if not token:
        return ""
    try:
        return _mail_fernet().decrypt(token.encode("ascii")).decode("utf-8")
    except (InvalidToken, ValueError, TypeError):
        return ""


_PG_MAIL_READY = False
_PG_MAIL_LOCK = __import__("threading").Lock()


def ensure_mail_tables(db) -> None:
    global _PG_MAIL_READY
    is_pg = hasattr(db, "_pool")
    if is_pg and _PG_MAIL_READY:
        return
    if is_pg:
        _PG_MAIL_LOCK.acquire()
        if _PG_MAIL_READY:
            _PG_MAIL_LOCK.release()
            return
    try:
        _ensure_mail_tables_inner(db)
        if is_pg:
            _PG_MAIL_READY = True
    finally:
        if is_pg:
            _PG_MAIL_LOCK.release()


def _ensure_mail_tables_inner(db) -> None:
    user_cols = {r["name"] for r in db.execute("PRAGMA table_info(users)").fetchall()}
    if "email_verified" not in user_cols:
        db.execute("ALTER TABLE users ADD COLUMN email_verified INTEGER NOT NULL DEFAULT 1")
    vid_cols = {r["name"] for r in db.execute("PRAGMA table_info(videos)").fetchall()}
    if "mail_notified" not in vid_cols:
        db.execute("ALTER TABLE videos ADD COLUMN mail_notified INTEGER NOT NULL DEFAULT 0")
        db.execute("UPDATE videos SET mail_notified=1 WHERE visibility='public'")
    db.execute(
        """
        CREATE TABLE IF NOT EXISTS user_email_tokens (
            token_hash TEXT PRIMARY KEY,
            user_id INTEGER NOT NULL,
            purpose TEXT NOT NULL,
            expires_at INTEGER NOT NULL,
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        )
        """
    )
    db.execute(
        "CREATE INDEX IF NOT EXISTS idx_user_email_tokens_user ON user_email_tokens(user_id, purpose)"
    )
    db.execute(
        """
        CREATE TABLE IF NOT EXISTS mail_notification_rules (
            id INTEGER PRIMARY KEY,
            name TEXT NOT NULL,
            event_type TEXT NOT NULL,
            enabled INTEGER NOT NULL DEFAULT 1,
            subject_template TEXT NOT NULL,
            body_template TEXT NOT NULL,
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        )
        """
    )
    db.execute(
        """
        CREATE TABLE IF NOT EXISTS user_mail_preferences (
            user_id INTEGER PRIMARY KEY,
            notify_uploads INTEGER NOT NULL DEFAULT 1,
            notify_live INTEGER NOT NULL DEFAULT 1,
            notify_comments INTEGER NOT NULL DEFAULT 1,
            notify_community INTEGER NOT NULL DEFAULT 1
        )
        """
    )
    existing_cnt = int(db.execute("SELECT COUNT(*) FROM mail_notification_rules").fetchone()[0])
    if existing_cnt == 0:
        for name, event_type, enabled, subj, body in DEFAULT_MAIL_RULES:
            db.execute(
                "INSERT INTO mail_notification_rules (name, event_type, enabled, subject_template, body_template) "
                "VALUES (?, ?, ?, ?, ?)",
                (name, event_type, enabled, subj, body),
            )


def get_auth_mail_policies(db) -> Dict[str, bool]:
    rows = {
        r["key"]: r["value"]
        for r in db.execute(
            "SELECT key, value FROM video_settings WHERE key IN ('registration_enabled', 'email_verification_required')"
        ).fetchall()
    }
    reg_raw = rows.get("registration_enabled")
    ver_raw = rows.get("email_verification_required")
    registration_enabled = True if reg_raw is None else (str(reg_raw).strip().lower() in ("1", "true", "yes", "on"))
    email_verification_required = str(ver_raw or "0").strip().lower() in ("1", "true", "yes", "on")
    return {
        "registration_enabled": registration_enabled,
        "email_verification_required": email_verification_required,
    }


def get_user_mail_preferences(db, user_id: int) -> Dict[str, bool]:
    ensure_mail_tables(db)
    row = db.execute("SELECT * FROM user_mail_preferences WHERE user_id=?", (user_id,)).fetchone()
    if not row:
        return {
            "notify_uploads": True,
            "notify_live": True,
            "notify_comments": True,
            "notify_community": True,
        }
    return {
        "notify_uploads": bool(row["notify_uploads"]),
        "notify_live": bool(row["notify_live"]),
        "notify_comments": bool(row["notify_comments"]),
        "notify_community": bool(row["notify_community"]),
    }


def resolve_public_base_url(request: Optional[Request], db, prefix: str = "/SALVideos") -> str:
    """Ermittelt die aktive Hauptdomain (z. B. https://example.local) für Links in E-Mails."""
    try:
        from modules.social_login import resolve_social_base_url
        if request is not None:
            return resolve_social_base_url(request, db, prefix).rstrip("/")
    except Exception:
        pass
    row = db.execute("SELECT value FROM video_settings WHERE key='social_login_base_url'").fetchone()
    if row and (row["value"] or "").strip().startswith(("https://", "http://")):
        return row["value"].strip().rstrip("/")
    try:
        import httpx
        resp = httpx.get("http://suite:8081/api/platform-domains", timeout=1.0, trust_env=False)
        if resp.status_code == 200 and isinstance(resp.json(), dict):
            vid_dom = str(resp.json().get("video") or resp.json().get("videos") or "").strip().rstrip("/")
            if vid_dom.startswith(("https://", "http://")):
                return vid_dom
    except Exception:
        pass
    suite_url = os.environ.get("SAL_SUITE_URL", "https://example.local").strip().rstrip("/")
    return f"{suite_url}{prefix}"


def create_email_token(db, user_id: int, purpose: str, ttl_seconds: int = 3600) -> str:
    ensure_mail_tables(db)
    raw_token = secrets.token_urlsafe(32)
    token_hash = hashlib.sha256(raw_token.encode("ascii")).hexdigest()
    now = int(time.time())
    db.execute("DELETE FROM user_email_tokens WHERE (user_id=? AND purpose=?) OR expires_at < ?", (user_id, purpose, now))
    db.execute(
        "INSERT INTO user_email_tokens (token_hash, user_id, purpose, expires_at) VALUES (?, ?, ?, ?)",
        (token_hash, user_id, purpose, now + int(ttl_seconds)),
    )
    return raw_token


def peek_email_token(db, raw_token: str, purpose: str) -> Optional[int]:
    ensure_mail_tables(db)
    if not raw_token or len(raw_token) < 16:
        return None
    token_hash = hashlib.sha256(raw_token.strip().encode("ascii")).hexdigest()
    row = db.execute(
        "SELECT user_id, expires_at FROM user_email_tokens WHERE token_hash=? AND purpose=?",
        (token_hash, purpose),
    ).fetchone()
    if not row or int(row["expires_at"]) < int(time.time()):
        return None
    return int(row["user_id"])


def consume_email_token(db, raw_token: str, purpose: str) -> Optional[int]:
    ensure_mail_tables(db)
    if not raw_token or len(raw_token) < 16:
        return None
    token_hash = hashlib.sha256(raw_token.strip().encode("ascii")).hexdigest()
    row = db.execute(
        "SELECT user_id, expires_at FROM user_email_tokens WHERE token_hash=? AND purpose=?",
        (token_hash, purpose),
    ).fetchone()
    db.execute("DELETE FROM user_email_tokens WHERE token_hash=? OR expires_at < ?", (token_hash, int(time.time())))
    if not row or int(row["expires_at"]) < int(time.time()):
        return None
    return int(row["user_id"])


def get_mail_config(db) -> Dict[str, Any]:
    keys = (
        "mail_host",
        "mail_port",
        "mail_security",
        "mail_username",
        "mail_password",
        "mail_from_email",
        "mail_from_name",
    )
    marks = ",".join("?" for _ in keys)
    rows = {
        r["key"]: r["value"]
        for r in db.execute(f"SELECT key, value FROM video_settings WHERE key IN ({marks})", keys).fetchall()
    }
    host = (rows.get("mail_host") or "").strip()
    try:
        port = int(rows.get("mail_port") or "587")
    except ValueError:
        port = 587
    if not 1 <= port <= 65535:
        port = 587
    security = (rows.get("mail_security") or "starttls").strip().lower()
    if security not in ("starttls", "ssl", "none"):
        security = "starttls"
    username = (rows.get("mail_username") or "").strip()
    enc_pw = (rows.get("mail_password") or "").strip()
    from_email = (rows.get("mail_from_email") or username).strip()
    from_name = (rows.get("mail_from_name") or "SAL Videos").strip()
    return {
        "host": host,
        "port": port,
        "security": security,
        "username": username,
        "has_password": bool(enc_pw),
        "password": decrypt_mail_password(enc_pw) if enc_pw else "",
        "from_email": from_email,
        "from_name": from_name,
        "configured": bool(host and from_email),
    }


def send_email(db, to_email: str, subject: str, body_text: str) -> Tuple[bool, str]:
    """Sendet eine E-Mail über den im Admin CP konfigurierten SMTP-Server."""
    cfg = get_mail_config(db)
    recipient = (to_email or "").strip()
    if not _EMAIL_RE.match(recipient):
        return False, "Ungültige Empfänger-E-Mail-Adresse."
    if not cfg["host"] or not cfg["from_email"]:
        return False, "Der Mailserver ist noch nicht vollständig konfiguriert (Host und Absender-E-Mail erforderlich)."

    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = formataddr((cfg["from_name"] or "SAL Videos", cfg["from_email"]))
    msg["To"] = recipient
    msg.set_content(body_text, subtype="plain", charset="utf-8")

    try:
        ctx = ssl.create_default_context()
        if cfg["security"] == "ssl":
            with smtplib.SMTP_SSL(cfg["host"], cfg["port"], timeout=15, context=ctx) as server:
                if cfg["username"]:
                    server.login(cfg["username"], cfg["password"])
                server.send_message(msg)
        else:
            with smtplib.SMTP(cfg["host"], cfg["port"], timeout=15) as server:
                server.ehlo()
                if cfg["security"] == "starttls":
                    server.starttls(context=ctx)
                    server.ehlo()
                if cfg["username"]:
                    server.login(cfg["username"], cfg["password"])
                server.send_message(msg)
        return True, f"E-Mail erfolgreich an {recipient} gesendet."
    except smtplib.SMTPAuthenticationError:
        return False, "SMTP-Anmeldung fehlgeschlagen (Benutzername oder Passwort prüfen)."
    except (smtplib.SMTPException, OSError, ssl.SSLError) as exc:
        logger.warning("SMTP-Versand fehlgeschlagen: %s", exc)
        return False, f"SMTP-Fehler: {str(exc)[:240]}"


def render_template_safe(template: str, ctx: Dict[str, Any]) -> str:
    return _PLACEHOLDER_RE.sub(lambda m: str(ctx.get(m.group(1), m.group(0))), template or "")


def dispatch_mail_event_async(
    database_fn: Callable,
    event_type: str,
    *,
    channel_id: Optional[int] = None,
    target_user_id: Optional[int] = None,
    exclude_user_id: Optional[int] = None,
    context: Optional[Dict[str, Any]] = None,
    base_url: str = "",
) -> None:
    """Versendet passende E-Mail-Benachrichtigungsregeln asynchron im Hintergrund."""
    if event_type not in MAIL_EVENT_TYPES:
        return
    if event_type == "live_started" and channel_id is not None:
        now = time.monotonic()
        with _LIVE_MAIL_LOCK:
            last = _LIVE_MAIL_COOLDOWN.get(int(channel_id), 0.0)
            if now - last < 1800:
                return
            _LIVE_MAIL_COOLDOWN[int(channel_id)] = now

    ctx_copy = dict(context or {})

    def _worker():
        try:
            with database_fn() as db:
                ensure_mail_tables(db)
                cfg = get_mail_config(db)
                if not cfg["configured"]:
                    return
                rules = db.execute(
                    "SELECT * FROM mail_notification_rules WHERE event_type=? AND enabled=1 ORDER BY id ASC",
                    (event_type,),
                ).fetchall()
                if not rules:
                    return

                site_row = db.execute("SELECT value FROM video_settings WHERE key='site_title'").fetchone()
                site_title = (site_row["value"] if site_row else "") or "SAL Videos"
                resolved_base = base_url.rstrip("/") if base_url else resolve_public_base_url(None, db)
                if ctx_copy.get("rel_url") and not ctx_copy.get("url"):
                    ctx_copy["url"] = resolved_base + str(ctx_copy["rel_url"])
                ctx_copy.setdefault("site_title", site_title)

                pref_col = MAIL_EVENT_TYPES[event_type]["pref_col"]
                recipients: List[Tuple[str, str]] = []  # (email, username)

                if event_type in ("new_upload", "live_started") and channel_id is not None:
                    rows = db.execute(
                        f"""
                        SELECT DISTINCT u.id, u.username, u.email, COALESCE(p.{pref_col}, 1) AS pref_on
                        FROM users u
                        LEFT JOIN user_mail_preferences p ON p.user_id = u.id
                        WHERE u.status = 'active' AND u.email <> ''
                          AND (
                              EXISTS(SELECT 1 FROM channel_subscriptions s WHERE s.channel_id=? AND s.user_id=u.id)
                              OR EXISTS(
                                  SELECT 1 FROM channel_profile_subscriptions ps
                                  JOIN channels sc ON sc.id = ps.subscriber_channel_id
                                  WHERE ps.channel_id=? AND sc.user_id=u.id
                              )
                              OR EXISTS(SELECT 1 FROM channel_followers f WHERE f.channel_id=? AND f.user_id=u.id)
                          )
                        """,
                        (int(channel_id), int(channel_id), int(channel_id)),
                    ).fetchall()
                    for r in rows:
                        if exclude_user_id and int(r["id"]) == int(exclude_user_id):
                            continue
                        if int(r["pref_on"] or 0) == 1 and _EMAIL_RE.match((r["email"] or "").strip()):
                            recipients.append((r["email"].strip(), r["username"] or "Nutzer"))
                elif event_type == "new_user_registered":
                    rows = db.execute(
                        "SELECT username, email FROM users WHERE is_admin=1 AND status='active' AND email <> ''"
                    ).fetchall()
                    for r in rows:
                        if _EMAIL_RE.match((r["email"] or "").strip()):
                            recipients.append((r["email"].strip(), r["username"] or "Admin"))
                else:
                    uid = target_user_id
                    if uid is None and channel_id is not None:
                        ch_row = db.execute("SELECT user_id FROM channels WHERE id=?", (int(channel_id),)).fetchone()
                        uid = int(ch_row["user_id"]) if ch_row else None
                    if uid is not None and (not exclude_user_id or int(uid) != int(exclude_user_id)):
                        r = db.execute(
                            f"""
                            SELECT u.username, u.email, COALESCE(p.{pref_col}, 1) AS pref_on
                            FROM users u
                            LEFT JOIN user_mail_preferences p ON p.user_id = u.id
                            WHERE u.id=? AND u.status='active' AND u.email <> ''
                            """,
                            (int(uid),),
                        ).fetchone()
                        if r and int(r["pref_on"] or 0) == 1 and _EMAIL_RE.match((r["email"] or "").strip()):
                            recipients.append((r["email"].strip(), r["username"] or "Creator"))

                if not recipients:
                    return

                seen_emails = set()
                for rec_email, rec_name in recipients:
                    low_em = rec_email.lower()
                    if low_em in seen_emails:
                        continue
                    seen_emails.add(low_em)
                    msg_ctx = dict(ctx_copy)
                    msg_ctx.setdefault("username", rec_name)
                    for rule in rules:
                        subj = render_template_safe(rule["subject_template"], msg_ctx)
                        body = render_template_safe(rule["body_template"], msg_ctx)
                        send_email(db, rec_email, subj, body)
        except Exception:
            logger.exception("Hintergrund-Mail-Benachrichtigung für %s fehlgeschlagen", event_type)

    threading.Thread(target=_worker, name=f"sal-mail-{event_type}", daemon=True).start()


def render_mail_admin_panel(db, prefix: str = "/SALVideos", default_recipient: str = "") -> str:
    ensure_mail_tables(db)
    cfg = get_mail_config(db)
    rules = db.execute("SELECT * FROM mail_notification_rules ORDER BY id ASC").fetchall()
    status_pill = (
        '<span class="status status-active">✓ Konfiguriert</span>'
        if cfg["configured"]
        else '<span class="status status-inactive">Noch nicht eingerichtet</span>'
    )
    pw_status = "gespeichert ✓" if cfg["has_password"] else "nicht gespeichert"
    sec_opts = "".join(
        f'<option value="{val}" {"selected" if cfg["security"] == val else ""}>{lbl}</option>'
        for val, lbl in [
            ("starttls", "STARTTLS (Empfohlen · Port 587)"),
            ("ssl", "SSL / TLS direkt (Port 465)"),
            ("none", "Unverschlüsselt (nur lokales Netzwerk · Port 25)"),
        ]
    )

    event_opts_html = "".join(
        f'<option value="{k}">{escape(v["label"])}</option>' for k, v in MAIL_EVENT_TYPES.items()
    )

    rule_cards = []
    for rule in rules:
        rid = int(rule["id"])
        ev = rule["event_type"]
        ev_info = MAIL_EVENT_TYPES.get(ev, {"label": ev, "placeholders": ""})
        ev_select = "".join(
            f'<option value="{k}" {"selected" if k == ev else ""}>{escape(v["label"])}</option>'
            for k, v in MAIL_EVENT_TYPES.items()
        )
        badge = '<span class="status status-active">Aktiv</span>' if rule["enabled"] else '<span class="status status-inactive">Aus</span>'
        rule_cards.append(
            f'<details style="border:1px solid #cbd5e1;border-radius:10px;background:#fff;padding:12px 14px;margin-bottom:10px">'
            f'<summary style="cursor:pointer;display:flex;justify-content:space-between;align-items:center;gap:10px;flex-wrap:wrap;font-weight:700">'
            f'<span>{escape(rule["name"])} <small style="font-weight:500;color:#64748b">· {escape(ev_info["label"])}</small></span>{badge}</summary>'
            f'<form method="post" action="{escape(prefix)}/admin/mail/rules/{rid}" data-admin-ajax style="margin-top:12px;display:grid;gap:10px">'
            '<div class="admin-form-grid">'
            f'<label>Regel-Name<input type="text" name="name" maxlength="120" value="{escape(rule["name"], quote=True)}" required></label>'
            f'<label>Auslöser (Ereignis)<select name="event_type">{ev_select}</select></label>'
            '</div>'
            f'<label style="display:inline-flex;align-items:center;gap:8px;font-weight:700"><input type="checkbox" name="enabled" value="1" {"checked" if rule["enabled"] else ""} style="width:auto;margin:0"> Regel aktivieren</label>'
            f'<label>Betreff-Vorlage<input type="text" name="subject_template" maxlength="250" value="{escape(rule["subject_template"], quote=True)}" required></label>'
            f'<label>Nachrichten-Vorlage<textarea name="body_template" rows="5" maxlength="5000" required>{escape(rule["body_template"])}</textarea></label>'
            f'<small style="color:#64748b">Verfügbare Platzhalter: <code>{escape(ev_info["placeholders"])}</code></small>'
            '<div style="display:flex;gap:8px;flex-wrap:wrap;align-items:center">'
            '<button type="submit" name="action" value="save">💾 Regel speichern</button>'
            '<button type="submit" name="action" value="delete" class="danger" onclick="return confirm(\'Diese Mail-Regel wirklich löschen?\')">🗑 Löschen</button>'
            '<output data-admin-status></output></div></form></details>'
        )

    placeholder_legend = "".join(
        f'<li><strong>{escape(v["label"])}:</strong> <code>{escape(v["placeholders"])}</code></li>'
        for v in MAIL_EVENT_TYPES.values()
    )

    return (
        '<div class="admin-panel-box">'
        f'<div style="display:flex;justify-content:space-between;align-items:center;gap:10px;flex-wrap:wrap;margin-bottom:10px">'
        f'<h3 style="margin:0">📧 SMTP-Mailserver-Konfiguration</h3>{status_pill}</div>'
        '<p style="margin:0 0 14px;font-size:13.5px;color:#475569">Wird für Konto-Aktivierung, Passwort-vergessen, 2FA-Codes, Test-Mails und automatische E-Mail-Benachrichtigungen verwendet.</p>'
        f'<form method="post" action="{escape(prefix)}/admin/mail/settings" data-admin-ajax style="display:grid;gap:12px">'
        '<div class="admin-form-grid">'
        f'<label>SMTP-Host<input type="text" name="host" maxlength="255" value="{escape(cfg["host"], quote=True)}" placeholder="z. B. example.local" required></label>'
        f'<label>SMTP-Port<input type="number" name="port" min="1" max="65535" value="{cfg["port"]}" required></label>'
        f'<label>Verschlüsselung<select name="security">{sec_opts}</select></label>'
        f'<label>SMTP-Benutzername<input type="text" name="username" maxlength="255" value="{escape(cfg["username"], quote=True)}" placeholder="z. B. admin@example.local" autocomplete="off"></label>'
        f'<label>SMTP-Passwort <small style="font-weight:500;color:#64748b">({pw_status})</small><input type="password" name="password" maxlength="500" autocomplete="new-password" placeholder="Leer lassen, um gespeichertes Passwort zu behalten"></label>'
        f'<label>Absender-E-Mail<input type="email" name="from_email" maxlength="255" value="{escape(cfg["from_email"], quote=True)}" placeholder="admin@example.local" required></label>'
        f'<label>Absender-Name<input type="text" name="from_name" maxlength="120" value="{escape(cfg["from_name"], quote=True)}" placeholder="SAL Videos"></label>'
        '</div>'
        '<div style="display:flex;gap:10px;align-items:center;flex-wrap:wrap">'
        '<button type="submit">💾 Mailserver-Einstellungen speichern</button>'
        '<output data-admin-status></output></div></form></div>'
        '<div class="admin-panel-box">'
        '<h3>✉️ Test-E-Mail senden</h3>'
        '<p style="margin:0 0 12px;font-size:13.5px;color:#475569">Prüfe deine gespeicherten SMTP-Zugangsdaten direkt mit einer Test-E-Mail.</p>'
        f'<form method="post" action="{escape(prefix)}/admin/mail/test" data-admin-ajax style="display:flex;gap:10px;flex-wrap:wrap;align-items:end">'
        f'<label style="margin:0;flex:1;min-width:240px">Empfänger-E-Mail<input type="email" name="recipient" maxlength="255" value="{escape(default_recipient, quote=True)}" placeholder="deine@email.de" required></label>'
        '<button type="submit">📨 Test-Mail jetzt senden</button>'
        '<output data-admin-status style="flex-basis:100%"></output></form></div>'
        '<div class="admin-panel-box">'
        f'<h3>🔔 Automatische E-Mail-Benachrichtigungsregeln ({len(rules)})</h3>'
        '<p style="margin:0 0 12px;font-size:13.5px;color:#475569">Steuere, bei welchen Ereignissen (z. B. neuer Upload von abonniertem Kanal, Livestream-Start, neue Kommentare, neue Abos/Mitglieder) automatisch E-Mails versendet werden – oder lege beliebig eigene Regeln an.</p>'
        + ("".join(rule_cards) or '<p style="color:#64748b">Noch keine Mail-Regeln vorhanden.</p>')
        + f'<details style="margin-top:14px;border:1px dashed #94a3b8;border-radius:10px;padding:12px 14px;background:#fff">'
        '<summary style="cursor:pointer;font-weight:750;color:#be123c">＋ Neue Mail-Benachrichtigungsregel erstellen</summary>'
        f'<form method="post" action="{escape(prefix)}/admin/mail/rules/create" data-admin-ajax style="margin-top:12px;display:grid;gap:10px">'
        '<div class="admin-form-grid">'
        '<label>Regel-Name<input type="text" name="name" maxlength="120" placeholder="z. B. Willkommens-Info an Admin" required></label>'
        f'<label>Auslöser (Ereignis)<select name="event_type">{event_opts_html}</select></label>'
        '</div>'
        '<label style="display:inline-flex;align-items:center;gap:8px;font-weight:700"><input type="checkbox" name="enabled" value="1" checked style="width:auto;margin:0"> Sofort aktivieren</label>'
        '<label>Betreff-Vorlage<input type="text" name="subject_template" maxlength="250" placeholder="z. B. 🎬 Neues Video von {channel_title}: {video_title}" required></label>'
        '<label>Nachrichten-Vorlage<textarea name="body_template" rows="4" maxlength="5000" placeholder="Hallo {username},&#10;&#10;es gibt Neuigkeiten: {url}" required></textarea></label>'
        f'<details style="font-size:12px;color:#475569"><summary style="cursor:pointer;font-weight:600">Verfügbare Platzhalter anzeigen</summary><ul style="margin:6px 0 0;padding-left:18px">{placeholder_legend}</ul></details>'
        '<div><button type="submit">＋ Mail-Regel anlegen</button><output data-admin-status></output></div>'
        '</form></details></div>'
    )


def install_mail_routes(app, database: Callable, require_admin: Callable, prefix: str = "/SALVideos") -> None:
    @app.post("/admin/mail/settings")
    def admin_save_mail_settings(
        request: Request,
        host: str = Form(...),
        port: int = Form(587),
        security: str = Form("starttls"),
        username: str = Form(""),
        password: str = Form(""),
        from_email: str = Form(...),
        from_name: str = Form("SAL Videos"),
    ):
        require_admin(request)
        clean_host = host.strip()[:255]
        clean_from = from_email.strip()[:255]
        clean_sec = security.strip().lower()
        if not clean_host or any(c.isspace() for c in clean_host):
            raise HTTPException(422, "Bitte einen gültigen SMTP-Host eingeben.")
        if not 1 <= int(port) <= 65535:
            raise HTTPException(422, "Der Port muss zwischen 1 und 65535 liegen.")
        if clean_sec not in ("starttls", "ssl", "none"):
            raise HTTPException(422, "Ungültige Verschlüsselungsart.")
        if not _EMAIL_RE.match(clean_from):
            raise HTTPException(422, "Bitte eine gültige Absender-E-Mail eingeben.")

        updates = [
            ("mail_host", clean_host),
            ("mail_port", str(int(port))),
            ("mail_security", clean_sec),
            ("mail_username", username.strip()[:255]),
            ("mail_from_email", clean_from),
            ("mail_from_name", (from_name.strip() or "SAL Videos")[:120]),
        ]
        if password.strip():
            updates.append(("mail_password", encrypt_mail_password(password.strip())))

        with database() as db:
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
        return JSONResponse({"ok": True, "message": "Mailserver-Einstellungen gespeichert."})

    @app.post("/admin/mail/test")
    def admin_send_test_mail(request: Request, recipient: str = Form(...)):
        require_admin(request)
        with database() as db:
            ok, msg = send_email(
                db,
                recipient.strip(),
                "SAL Videos – Test-E-Mail erfolgreich",
                "Hallo!\n\nDies ist eine automatische Test-E-Mail aus deinen SAL-Videos-Einstellungen.\n"
                "Dein SMTP-Mailserver funktioniert einwandfrei!\n\nViele Grüße\nSAL Videos",
            )
        if not ok:
            raise HTTPException(502, msg)
        return JSONResponse({"ok": True, "message": msg})

    @app.post("/admin/mail/rules/create")
    def admin_create_mail_rule(
        request: Request,
        name: str = Form(...),
        event_type: str = Form(...),
        enabled: str = Form("0"),
        subject_template: str = Form(...),
        body_template: str = Form(...),
    ):
        require_admin(request)
        clean_name = name.strip()[:120]
        clean_ev = event_type.strip()
        if not clean_name or clean_ev not in MAIL_EVENT_TYPES:
            raise HTTPException(422, "Bitte einen gültigen Regel-Namen und Auslöser wählen.")
        en_val = 1 if enabled.strip().lower() in ("1", "true", "yes", "on") else 0
        with database() as db:
            ensure_mail_tables(db)
            db.execute(
                "INSERT INTO mail_notification_rules (name, event_type, enabled, subject_template, body_template) "
                "VALUES (?, ?, ?, ?, ?)",
                (clean_name, clean_ev, en_val, subject_template.strip()[:250], body_template.strip()[:5000]),
            )
        return JSONResponse({"ok": True, "message": f"Mail-Regel „{clean_name}“ wurde angelegt."})

    @app.post("/admin/mail/rules/{rule_id}")
    def admin_update_mail_rule(
        rule_id: int,
        request: Request,
        action: str = Form("save"),
        name: str = Form(""),
        event_type: str = Form("new_upload"),
        enabled: str = Form("0"),
        subject_template: str = Form(""),
        body_template: str = Form(""),
    ):
        require_admin(request)
        with database() as db:
            ensure_mail_tables(db)
            if action == "delete":
                db.execute("DELETE FROM mail_notification_rules WHERE id=?", (rule_id,))
                return JSONResponse({"ok": True, "message": "Mail-Regel gelöscht."})
            clean_name = name.strip()[:120]
            clean_ev = event_type.strip()
            if not clean_name or clean_ev not in MAIL_EVENT_TYPES:
                raise HTTPException(422, "Ungültiger Name oder Auslöser.")
            en_val = 1 if enabled.strip().lower() in ("1", "true", "yes", "on") else 0
            cur = db.execute(
                "UPDATE mail_notification_rules SET name=?, event_type=?, enabled=?, subject_template=?, body_template=? WHERE id=?",
                (clean_name, clean_ev, en_val, subject_template.strip()[:250], body_template.strip()[:5000], rule_id),
            )
            if not cur.rowcount:
                raise HTTPException(404, "Regel nicht gefunden.")
        return JSONResponse({"ok": True, "message": "Mail-Regel gespeichert."})
