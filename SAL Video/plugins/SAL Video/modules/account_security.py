"""2-Faktor-Authentifizierung (TOTP Authenticator & E-Mail-2FA) sowie Display-Badge-Auswahl für SAL Videos."""
import base64
import hashlib
import hmac
import json
import os
import secrets
import struct
import time
from html import escape
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import quote

from cryptography.fernet import Fernet, InvalidToken


def _sec_fernet() -> Fernet:
    raw = os.environ.get("SAL_VIDEO_SESSION_SECRET", "sal-video-dev-secret")
    key = base64.urlsafe_b64encode(hashlib.sha256(("sal-video-2fa:" + raw).encode()).digest())
    return Fernet(key)


def encrypt_2fa_secret(secret_b32: str) -> str:
    return _sec_fernet().encrypt(secret_b32.encode("ascii")).decode("ascii")


def decrypt_2fa_secret(token: str) -> str:
    if not token:
        return ""
    try:
        return _sec_fernet().decrypt(token.encode("ascii")).decode("ascii")
    except (InvalidToken, ValueError, TypeError):
        return ""


_PG_ACC_SEC_READY = False
_PG_ACC_SEC_LOCK = __import__("threading").Lock()


def ensure_account_security_tables(db) -> None:
    global _PG_ACC_SEC_READY
    is_pg = hasattr(db, "_pool")
    if is_pg and _PG_ACC_SEC_READY:
        return
    if is_pg:
        _PG_ACC_SEC_LOCK.acquire()
        if _PG_ACC_SEC_READY:
            _PG_ACC_SEC_LOCK.release()
            return
    try:
        _ensure_account_security_tables_inner(db)
        if is_pg:
            _PG_ACC_SEC_READY = True
    finally:
        if is_pg:
            _PG_ACC_SEC_LOCK.release()


def _ensure_account_security_tables_inner(db) -> None:
    user_cols = {r["name"] for r in db.execute("PRAGMA table_info(users)").fetchall()}
    additions = [
        ("display_badge", "TEXT NOT NULL DEFAULT 'auto'"),
        ("twofa_enabled", "INTEGER NOT NULL DEFAULT 0"),
        ("twofa_method", "TEXT NOT NULL DEFAULT ''"),
        ("twofa_secret", "TEXT NOT NULL DEFAULT ''"),
        ("twofa_pending_secret", "TEXT NOT NULL DEFAULT ''"),
        ("twofa_backup_hashes", "TEXT NOT NULL DEFAULT '[]'"),
    ]
    for col, col_def in additions:
        if col not in user_cols:
            db.execute(f"ALTER TABLE users ADD COLUMN {col} {col_def}")
    ch_cols = {r["name"] for r in db.execute("PRAGMA table_info(channels)").fetchall()}
    for col, col_def in (
        ("display_badge", "TEXT NOT NULL DEFAULT 'inherit'"),
        ("channel_type", "TEXT NOT NULL DEFAULT 'auto'"),
    ):
        if col not in ch_cols:
            db.execute(f"ALTER TABLE channels ADD COLUMN {col} {col_def}")
    db.execute(
        """
        CREATE TABLE IF NOT EXISTS user_2fa_codes (
            user_id INTEGER PRIMARY KEY,
            code_hash TEXT NOT NULL,
            expires_at INTEGER NOT NULL
        )
        """
    )


# --- RFC 6238 TOTP (ohne externe Zusatzpakete) ---

def generate_totp_secret() -> str:
    return base64.b32encode(secrets.token_bytes(20)).decode("ascii").rstrip("=")


def _b32_decode_padded(secret_b32: str) -> bytes:
    clean = "".join(ch for ch in (secret_b32 or "").upper() if ch in "ABCDEFGHIJKLMNOPQRSTUVWXYZ234567")
    pad = "=" * ((8 - len(clean) % 8) % 8)
    return base64.b32decode(clean + pad, casefold=True)


def totp_code(secret_b32: str, *, for_time: Optional[int] = None, step: int = 30, digits: int = 6) -> str:
    key = _b32_decode_padded(secret_b32)
    counter = int((for_time if for_time is not None else time.time()) // step)
    msg = struct.pack(">Q", counter)
    digest = hmac.new(key, msg, hashlib.sha1).digest()
    offset = digest[-1] & 0x0F
    code_int = (struct.unpack(">I", digest[offset:offset + 4])[0] & 0x7FFFFFFF) % (10 ** digits)
    return str(code_int).zfill(digits)


def verify_totp(secret_b32: str, user_code: str, *, window: int = 1, for_time: Optional[int] = None) -> bool:
    clean = "".join(ch for ch in (user_code or "") if ch.isdigit())
    if len(clean) != 6 or not secret_b32:
        return False
    now_t = int(for_time if for_time is not None else time.time())
    for delta in range(-window, window + 1):
        expected = totp_code(secret_b32, for_time=now_t + delta * 30)
        if hmac.compare_digest(expected, clean):
            return True
    return False


def build_otpauth_uri(username: str, secret_b32: str, issuer: str = "SAL Videos") -> str:
    label = quote(f"{issuer}:{username}", safe=":")
    return f"otpauth://totp/{label}?secret={secret_b32}&issuer={quote(issuer)}&algorithm=SHA1&digits=6&period=30"


def generate_backup_codes(count: int = 8) -> Tuple[List[str], List[str]]:
    plain_codes: List[str] = []
    hashed_codes: List[str] = []
    for _ in range(count):
        raw = secrets.token_hex(4).upper()
        formatted = f"{raw[:4]}-{raw[4:]}"
        plain_codes.append(formatted)
        hashed_codes.append(hashlib.sha256(formatted.replace("-", "").encode("ascii")).hexdigest())
    return plain_codes, hashed_codes


def consume_backup_code(db, user_id: int, raw_hashes_json: str, entered_code: str) -> bool:
    clean = "".join(ch for ch in (entered_code or "").upper() if ch.isalnum())
    if len(clean) < 6:
        return False
    digest = hashlib.sha256(clean.encode("ascii")).hexdigest()
    try:
        hashes = list(json.loads(raw_hashes_json or "[]"))
    except (ValueError, TypeError):
        hashes = []
    for idx, h in enumerate(hashes):
        if isinstance(h, str) and hmac.compare_digest(h, digest):
            hashes.pop(idx)
            db.execute("UPDATE users SET twofa_backup_hashes=? WHERE id=?", (json.dumps(hashes), user_id))
            return True
    return False


def create_email_2fa_code(db, user_id: int) -> str:
    ensure_account_security_tables(db)
    code = f"{secrets.randbelow(1_000_000):06d}"
    code_hash = hashlib.sha256(code.encode("ascii")).hexdigest()
    expires = int(time.time()) + 600
    db.execute(
        "INSERT INTO user_2fa_codes(user_id, code_hash, expires_at) VALUES (?, ?, ?) "
        "ON CONFLICT(user_id) DO UPDATE SET code_hash=excluded.code_hash, expires_at=excluded.expires_at",
        (user_id, code_hash, expires),
    )
    return code


def verify_email_2fa_code(db, user_id: int, entered_code: str) -> bool:
    ensure_account_security_tables(db)
    clean = "".join(ch for ch in (entered_code or "") if ch.isdigit())
    if len(clean) != 6:
        return False
    row = db.execute("SELECT code_hash, expires_at FROM user_2fa_codes WHERE user_id=?", (user_id,)).fetchone()
    if not row or int(row["expires_at"]) < int(time.time()):
        return False
    digest = hashlib.sha256(clean.encode("ascii")).hexdigest()
    if hmac.compare_digest(str(row["code_hash"]), digest):
        db.execute("DELETE FROM user_2fa_codes WHERE user_id=?", (user_id,))
        return True
    return False


# --- Kanal-Typen (z. B. Artist, Creator, Streamer) & einzelnes auswählbares Display-Label ---

CHANNEL_TYPE_OPTIONS: List[Dict[str, str]] = [
    {"key": "auto", "label": "Automatisch (Artist-Profil bei SAL Music, sonst neutral)", "badge_text": "", "short": ""},
    {"key": "none", "label": "Keinen Kanal-Typ anzeigen", "badge_text": "", "short": ""},
    {"key": "artist", "label": "🎵 Artist-Profil", "badge_text": "Artist-Profil", "short": "Artist"},
    {"key": "creator", "label": "🎬 Creator", "badge_text": "Creator", "short": "Creator"},
    {"key": "musician", "label": "🎧 Musiker / Band", "badge_text": "Musiker", "short": "Musiker"},
    {"key": "streamer", "label": "🔴 Live-Streamer", "badge_text": "Streamer", "short": "Streamer"},
    {"key": "podcaster", "label": "🎙️ Podcaster", "badge_text": "Podcaster", "short": "Podcaster"},
    {"key": "gaming", "label": "🎮 Gaming", "badge_text": "Gaming", "short": "Gaming"},
    {"key": "label", "label": "🏷️ Musiklabel / Studio", "badge_text": "Label", "short": "Label"},
    {"key": "influencer", "label": "✨ Influencer / Lifestyle", "badge_text": "Influencer", "short": "Influencer"},
    {"key": "business", "label": "🏢 Unternehmen / Marke", "badge_text": "Unternehmen", "short": "Unternehmen"},
    {"key": "community", "label": "👥 Community / Verein", "badge_text": "Community", "short": "Community"},
    {"key": "personal", "label": "👤 Persönliches Profil", "badge_text": "Profil", "short": "Profil"},
]

CHANNEL_TYPE_BY_KEY: Dict[str, Dict[str, str]] = {item["key"]: item for item in CHANNEL_TYPE_OPTIONS}


def normalize_channel_type(raw: Optional[str]) -> str:
    key = (raw or "auto").strip().lower()
    return key if key in CHANNEL_TYPE_BY_KEY else "auto"


def resolve_channel_type_badge_html(channel_row, has_artist_link: bool = False) -> str:
    """Rendert den gewählten Kanal-Typ-Button (z. B. Artist-Profil, Creator, Streamer) über dem Kanalnamen."""
    raw_type = "auto"
    if channel_row is not None:
        try:
            raw_type = channel_row["channel_type"] or "auto"
        except (KeyError, IndexError, TypeError):
            raw_type = "auto"
    key = normalize_channel_type(raw_type)
    if key == "none":
        return ""
    if key == "auto":
        return '<span class="artist-label-badge">Artist-Profil</span>' if has_artist_link else ""
    text = CHANNEL_TYPE_BY_KEY[key]["badge_text"]
    return f'<span class="artist-label-badge">{escape(text)}</span>' if text else ""


def get_user_unlocked_badges(db, user_id: int, channel_id: Optional[int] = None) -> List[Dict[str, str]]:
    """Liefert alle freigeschalteten Labels/Badges, zwischen denen Account oder Kanal wählen können."""
    from modules.subscriptions import effective_membership
    ensure_account_security_tables(db)
    badges: List[Dict[str, str]] = []
    eff = effective_membership(db, user_id)
    if eff.get("is_vip"):
        badges.append({"key": "vip", "label": "VIP", "style": "rose"})
    if eff.get("is_premium"):
        badges.append({"key": "premium", "label": "Premium", "style": "rose"})
    u_row = db.execute("SELECT is_community_partner FROM users WHERE id=?", (user_id,)).fetchone()
    if u_row and u_row["is_community_partner"]:
        badges.append({"key": "community_partner", "label": "Community Partner", "style": "teal"})

    artist_row = db.execute(
        """
        SELECT 1 FROM channels c
        WHERE c.user_id=? AND (
            c.channel_type = 'artist'
            OR EXISTS(SELECT 1 FROM music_artist_channels m WHERE m.channel_id=c.id)
            OR EXISTS(SELECT 1 FROM agency_artist_channels a WHERE a.channel_id=c.id)
        ) LIMIT 1
        """,
        (user_id,),
    ).fetchone()
    if artist_row:
        badges.append({"key": "artist", "label": "Artist", "style": "purple"})

    if channel_id is not None:
        ch_type_row = db.execute("SELECT channel_type FROM channels WHERE id=?", (int(channel_id),)).fetchone()
        if ch_type_row:
            ctype = normalize_channel_type(ch_type_row["channel_type"])
            if ctype not in ("auto", "none", "artist") and CHANNEL_TYPE_BY_KEY[ctype]["short"]:
                badges.append(
                    {
                        "key": f"type:{ctype}",
                        "label": CHANNEL_TYPE_BY_KEY[ctype]["short"],
                        "style": "purple",
                    }
                )

    # Aktive Kanal-Mitgliedschaften des Benutzers
    ch_rows = db.execute(
        """
        SELECT m.channel_id, c.title AS channel_title, t.title AS tier_name, t.badge_label
        FROM channel_memberships m
        JOIN channel_membership_tiers t ON t.id = m.tier_id
        JOIN channels c ON c.id = m.channel_id
        WHERE m.user_id = ? AND m.status = 'active'
        ORDER BY t.price_cents DESC, m.id DESC
        """,
        (user_id,),
    ).fetchall()
    seen_ch = set()
    for r in ch_rows:
        cid = int(r["channel_id"])
        if cid in seen_ch:
            continue
        seen_ch.add(cid)
        lbl = (r["badge_label"] or r["tier_name"] or "Mitglied").strip()
        badges.append(
            {
                "key": f"channel_member:{cid}",
                "label": f"★ {lbl}",
                "channel_title": str(r["channel_title"] or ""),
                "channel_id": str(cid),
                "style": "gold",
            }
        )
    return badges


def resolve_user_display_badge(
    db,
    user_id: int,
    *,
    context_channel_id: Optional[int] = None,
    author_channel_id: Optional[int] = None,
) -> Optional[Dict[str, str]]:
    """Gibt GENAU EIN Badge zurück, das neben dem Namen angezeigt wird (Kanal-Auswahl hat Vorrang vor Account-Auswahl)."""
    if not user_id:
        return None
    ensure_account_security_tables(db)
    pref = "inherit"
    if author_channel_id is not None and int(author_channel_id) > 0:
        ch_pref_row = db.execute("SELECT display_badge FROM channels WHERE id=?", (int(author_channel_id),)).fetchone()
        if ch_pref_row and (ch_pref_row["display_badge"] or "").strip():
            pref = ch_pref_row["display_badge"].strip()
    if pref == "inherit":
        pref_row = db.execute("SELECT display_badge FROM users WHERE id=?", (user_id,)).fetchone()
        pref = (pref_row["display_badge"] if pref_row else "auto") or "auto"
    if pref == "none":
        return None

    unlocked = get_user_unlocked_badges(db, user_id, channel_id=author_channel_id)
    if not unlocked:
        return None

    by_key = {b["key"]: b for b in unlocked}
    if pref != "auto" and pref in by_key:
        return by_key[pref]

    # Automatische Auswahl: genau 1 höchstes Label
    if context_channel_id is not None:
        ctx_key = f"channel_member:{int(context_channel_id)}"
        if ctx_key in by_key:
            return by_key[ctx_key]
    for priority in ("vip", "community_partner", "premium", "artist"):
        if priority in by_key:
            return by_key[priority]
    return unlocked[0]


def render_badge_html(badge: Optional[Dict[str, str]], *, compact: bool = False) -> str:
    if not badge:
        return ""
    style = badge.get("style", "rose")
    colors = {
        "gold": ("#fef3c7", "#92400e", "#fcd34d"),
        "teal": ("#ccfbf1", "#115e59", "#5eead4"),
        "purple": ("#ede9fe", "#5b21b6", "#c4b5fd"),
        "rose": ("#ffe5ed", "#a00037", "#f5a5bb"),
    }.get(style, ("#ffe5ed", "#a00037", "#f5a5bb"))
    pad = "2px 7px" if compact else "4px 10px"
    fsize = "11px" if compact else "13px"
    from html import escape
    return (
        f'<span class="membership-badge" style="display:inline-flex;align-items:center;'
        f'padding:{pad};border:1px solid {colors[2]};border-radius:999px;'
        f'background:{colors[0]};color:{colors[1]};font-size:{fsize};font-weight:750;'
        f'line-height:1.2;white-space:nowrap;vertical-align:middle">{escape(badge["label"])}</span>'
    )
