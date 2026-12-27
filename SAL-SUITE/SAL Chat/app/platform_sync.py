"""Cross-Platform Integration (SAL Suite SSO, SAL Music, SAL Videos, SAL Social & SMTP)."""
from __future__ import annotations

import json
import os
import smtplib
import ssl
from email.message import EmailMessage
from typing import Any, Dict, List, Optional, Tuple

import httpx

from .db import DBAdapter, json_loads


DEFAULT_PLATFORM_URLS = {
    "music": os.environ.get("SAL_MUSIC_API_URL", "http://sal-music:8000"),
    "video": os.environ.get("SAL_VIDEO_INTERNAL_URL", "http://sal-videos:8000"),
    "social": os.environ.get("SAL_SOCIAL_INTERNAL_URL", "http://sal-social:5000"),
}


def load_settings(db: DBAdapter) -> Dict[str, str]:
    rows = db.fetch_all("SELECT key, value FROM chat_settings")
    return {str(r["key"]): str(r["value"]) for r in rows}


def mail_ready(cfg: Dict[str, str]) -> bool:
    return bool(cfg.get("smtp_host") and cfg.get("from") and cfg.get("public_url"))


def send_mail(cfg: Dict[str, str], to_addr: str, subject: str, body: str) -> None:
    msg = EmailMessage()
    msg["From"] = f"SAL Chat <{cfg['from']}>"
    msg["To"] = to_addr
    msg["Subject"] = subject
    msg.set_content(body)

    host = cfg["smtp_host"]
    port = int(cfg.get("port") or 587)
    tls_mode = cfg.get("tls") or "tls"
    user = cfg.get("smtp_user") or ""
    password = cfg.get("smtp_password") or ""
    ctx = ssl.create_default_context()

    if tls_mode == "ssl":
        with smtplib.SMTP_SSL(host, port, timeout=6, context=ctx) as server:
            if user:
                server.login(user, password)
            server.send_message(msg)
    else:
        with smtplib.SMTP(host, port, timeout=6) as server:
            server.ehlo()
            server.starttls(context=ctx)
            if user:
                server.login(user, password)
            server.send_message(msg)


def platform_config(db: DBAdapter, platform: str, cfg: Optional[Dict[str, str]] = None) -> Dict[str, str]:
    if platform not in ("music", "video", "social"):
        raise ValueError("Unbekannte Plattform.")
    if cfg is None:
        cfg = load_settings(db)
    env_keys = {
        "music": os.environ.get("SAL_MUSIC_API_KEY") or os.environ.get("SAL_CHAT_MUSIC_KEY") or "",
        "video": os.environ.get("SAL_MUSIC_API_KEY") or os.environ.get("SAL_CHAT_VIDEO_KEY") or "",
        "social": os.environ.get("SAL_CHAT_SOCIAL_KEY") or os.environ.get("SAL_MUSIC_API_KEY") or "",
    }
    url = (cfg.get(f"platform_{platform}_url") or DEFAULT_PLATFORM_URLS[platform]).rstrip("/")
    key = cfg.get(f"platform_{platform}_key") or env_keys[platform]
    return {"url": url, "key": key}


def platform_get(db: DBAdapter, platform: str, path: str, cfg: Optional[Dict[str, str]] = None, auth_required: bool = True) -> Any:
    c = platform_config(db, platform, cfg)
    urls = [c["url"]]
    internal_default = DEFAULT_PLATFORM_URLS[platform].rstrip("/")
    if internal_default and internal_default not in urls:
        urls.append(internal_default)

    keys = []
    for cand in (
        c["key"],
        os.environ.get("SAL_MUSIC_API_KEY", ""),
        os.environ.get(f"SAL_CHAT_{platform.upper()}_KEY", ""),
        os.environ.get("SAL_SESSION_SECRET", ""),
    ):
        cand = (cand or "").strip()
        if cand and cand not in keys:
            keys.append(cand)

    if auth_required and not keys:
        raise RuntimeError(f"API-Key für {platform} fehlt.")

    last_err = None
    for base_url in urls:
        for key in (keys or [""]):
            headers = {"Accept": "application/json"}
            if key:
                headers["Authorization"] = f"Bearer {key}"
            try:
                resp = httpx.get(base_url + path, headers=headers, timeout=4.0, follow_redirects=False)
                if resp.status_code == 200:
                    return resp.json()
                last_err = RuntimeError(f"Plattform {platform} antwortete mit HTTP {resp.status_code}.")
            except Exception as exc:
                last_err = exc
    raise last_err or RuntimeError(f"Plattform {platform} nicht erreichbar.")


def verify_suite_ticket(ticket: str) -> Dict[str, Any]:
    suite_internal = os.environ.get("SAL_SUITE_INTERNAL_URL", "http://suite:8081").rstrip("/")
    resp = httpx.post(
        f"{suite_internal}/agency/chat-identity",
        data={"ticket": ticket},
        timeout=5.0,
        follow_redirects=False,
    )
    if resp.status_code != 200:
        raise RuntimeError("Suite-Anmeldung ungültig oder abgelaufen.")
    data = resp.json()
    if not isinstance(data, dict) or not str(data.get("id", "")).isdigit():
        raise RuntimeError("Ungültige Antwort vom Suite-Dienst.")
    return data


def fetch_suite_identities(db: DBAdapter, owner_id: int) -> Tuple[List[Dict[str, Any]], List[str]]:
    """Discover & upsert linked Artist (Music), Channel (Videos), and Fanpage (Social) identities."""
    owner = db.fetch_one(
        "SELECT id, coalesce(suite_name, name) AS display_name, suite_subject, badges, is_admin FROM accounts WHERE id = %s",
        (owner_id,),
    )
    if not owner:
        return [], []

    seen_ids: set[int] = {int(owner["id"])}
    profiles: List[Dict[str, Any]] = [
        {
            "id": int(owner["id"]),
            "name": owner["display_name"],
            "type": "Profil",
            "badges": json_loads(owner.get("badges"), []) or ["Benutzer"],
            "platform": "suite" if owner.get("suite_subject") else "local",
        }
    ]
    errors: List[str] = []
    subject = owner.get("suite_subject")
    is_owner_admin = bool(owner.get("is_admin")) or bool(subject and str(owner["display_name"] or "").strip().lower() == "admin")

    cfg = load_settings(db)
    if subject and str(subject).isdigit():
        specs = [
            ("music", "Artist", f"/api/agency/v1/social-profile/{subject}", "artists"),
            ("video", "Channel", f"/internal/social-profile/{subject}", "channels"),
            ("social", "Fanpage", f"/internal/social-profile/{subject}", "pages"),
        ]

        for platform, badge_label, path, key_field in specs:
            try:
                payload = platform_get(db, platform, path, cfg)
                rows = payload.get(key_field) if isinstance(payload, dict) else None
                if not isinstance(rows, list):
                    continue
                live_ident_ids: set[int] = set()
                for item in rows:
                    ext_id = item.get("id")
                    if not isinstance(ext_id, int) or ext_id < 1:
                        continue
                    display = str(item.get("title") or item.get("name") or "").strip()
                    if not display:
                        continue
                    extra_badges = [badge_label]
                    if item.get("is_label"):
                        extra_badges.append("Label")
                    existing = db.fetch_one(
                        "SELECT id, badges, channel, merged_into FROM accounts WHERE external_platform = %s AND external_id = %s",
                        (platform, ext_id),
                    )
                    if existing:
                        ident_id = int(existing["id"])
                        merged_badges = list(dict.fromkeys((json_loads(existing.get("badges"), []) or []) + extra_badges))
                        db.execute(
                            "UPDATE accounts SET suite_name = %s, badges = %s WHERE id = %s",
                            (display, json.dumps(merged_badges), ident_id),
                        )
                    else:
                        ident_id = int(
                            db.insert_id(
                                "INSERT INTO accounts(name, password_hash, suite_name, external_platform, external_id, badges) VALUES (%s, '!', %s, %s, %s, %s)",
                                (f"identity:{platform}:{ext_id}", display, platform, ext_id, json.dumps(extra_badges)),
                            )
                        )
                    live_ident_ids.add(ident_id)
                    if not db.fetch_one("SELECT 1 AS ok FROM chat_identity_access WHERE owner = %s AND identity = %s", (owner_id, ident_id)):
                        db.execute("INSERT INTO chat_identity_access(owner, identity) VALUES (%s, %s)", (owner_id, ident_id))
                # Remove stale access entries for identities no longer owned on this platform (e.g. transferred channels)
                stale_rows = db.fetch_all(
                    """SELECT ia.identity
                       FROM chat_identity_access ia
                       JOIN accounts a ON a.id = ia.identity
                       WHERE ia.owner = %s AND a.external_platform = %s""",
                    (owner_id, platform),
                )
                for sr in stale_rows:
                    sid = int(sr["identity"])
                    if sid not in live_ident_ids:
                        db.execute(
                            "DELETE FROM chat_identity_access WHERE owner = %s AND identity = %s",
                            (owner_id, sid),
                        )
            except Exception:
                errors.append(platform)

    # Always build switcher list from DB granted identities (resolving merged unified profiles!)
    access_rows = db.fetch_all(
        """SELECT a.id, coalesce(a.suite_name, a.name) AS display_name, a.external_platform,
                  a.external_id, a.badges, a.channel, a.merged_into
           FROM chat_identity_access ia
           JOIN accounts a ON a.id = ia.identity
           WHERE ia.owner = %s
           ORDER BY lower(coalesce(a.suite_name, a.name)), a.id""",
        (owner_id,),
    )
    if is_owner_admin and not access_rows and errors:
        # Fallback for Suite admin (sandro) when external profiles were synced before chat_identity_access
        access_rows = db.fetch_all(
            """SELECT id, coalesce(suite_name, name) AS display_name, external_platform,
                      external_id, badges, channel, merged_into
               FROM accounts
               WHERE external_platform IS NOT NULL AND merged_into IS NULL
               ORDER BY lower(coalesce(suite_name, name)), id"""
        )

    badge_for_plat = {"music": "Artist", "video": "Channel", "social": "Fanpage"}
    for ar in access_rows:
        target_id = int(ar["merged_into"]) if ar.get("merged_into") else int(ar["id"])
        if target_id in seen_ids:
            continue
        prim = db.fetch_one(
            "SELECT id, coalesce(suite_name, name) AS display_name, external_platform, external_id, badges, channel FROM accounts WHERE id = %s",
            (target_id,),
        )
        if not prim:
            continue
        seen_ids.add(target_id)
        ch = json_loads(prim.get("channel"), {})
        title = (ch.get("title") if isinstance(ch, dict) and ch.get("title") else None) or prim["display_name"]
        badges = list(json_loads(prim.get("badges"), []) or [])
        plat = prim.get("external_platform") or ""
        if plat in badge_for_plat and badge_for_plat[plat] not in badges:
            badges.append(badge_for_plat[plat])
        # Collect merged child badges too
        children = db.fetch_all("SELECT external_platform, badges FROM accounts WHERE merged_into = %s", (target_id,))
        for ch_row in children:
            cp = ch_row.get("external_platform") or ""
            if cp in badge_for_plat and badge_for_plat[cp] not in badges:
                badges.append(badge_for_plat[cp])
            for cb in json_loads(ch_row.get("badges"), []) or []:
                if cb not in badges and cb != "Benutzer":
                    badges.append(cb)
        type_label = " · ".join([b for b in badges if b != "Benutzer"]) or badge_for_plat.get(plat, "Kanal")
        profiles.append(
            {
                "id": target_id,
                "name": title,
                "type": type_label,
                "badges": badges,
                "platform": plat,
                "external_id": prim.get("external_id"),
            }
        )

    return profiles, errors


def identity_allowed(db: DBAdapter, owner_id: int, identity_id: int) -> bool:
    if int(owner_id) == int(identity_id):
        return True
    row = db.fetch_one(
        """SELECT 1 AS ok FROM chat_identity_access ia
           JOIN accounts a ON a.id = ia.identity
           WHERE ia.owner = %s AND (ia.identity = %s OR a.merged_into = %s)""",
        (owner_id, identity_id, identity_id),
    )
    if row:
        return True
    owner = db.fetch_one(
        "SELECT coalesce(suite_name, name) AS display_name, suite_subject, is_admin FROM accounts WHERE id = %s",
        (owner_id,),
    )
    if owner and (bool(owner.get("is_admin")) or (owner.get("suite_subject") and str(owner["display_name"] or "").strip().lower() == "admin")):
        target = db.fetch_one("SELECT external_platform FROM accounts WHERE id = %s", (identity_id,))
        if target and target.get("external_platform"):
            return True
    return False
