"""SAL Chat — Modern FastAPI Application (SPA REST API, WebSockets, Cross-Platform Sync & WebRTC Calls)."""
from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import json
import logging
import time
import os
import re
import secrets
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional
from urllib.parse import urlencode

import httpx
import psycopg2
from fastapi import BackgroundTasks, FastAPI, HTTPException, Query, Request, Response, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse
from pydantic import BaseModel

from .crypto_devices import SCHEMA as CRYPTO_SCHEMA, EXCHANGE_SCHEMA, build_crypto_router, validate_room_envelope, REVOKED_SCHEMA, PAIR_SCHEMA, validate_direct_envelope
from .calls import build_calls_router, cleanup_stale_calls
from .contact_links import matches, invite_code, record_referral
from .carddav_sync import build_addressbook_router
from .db import DBAdapter, get_db, hash_password, init_db, json_loads, utc_now_iso, verify_password
from .mail_client import build_mail_router
from .phone import build_phone_router
from .platform_sync import (
    fetch_suite_identities,
    identity_allowed,
    load_settings,
    mail_ready,
    platform_config,
    platform_get,
    send_mail,
    verify_suite_ticket,
)
from .realtime import hub
from . import push
from .large_files import SCHEMA as LARGE_SCHEMA, build_router as build_large_router, cleanup as cleanup_large, owned as large_owned, count as large_count, chunk_size as large_chunk_size

PUBLIC_DIR = Path(__file__).resolve().parent.parent / "public"
ALLOWED_REACTIONS = {"👍", "❤️", "😂", "😮", "😢", "🎉", "🔥", "👏"}


@asynccontextmanager
async def lifespan(_app: FastAPI):
    hub.set_loop(asyncio.get_running_loop())
    init_db()
    with get_db() as db:
        db.execute(push.SCHEMA)
        db.execute(CRYPTO_SCHEMA)
        db.execute(EXCHANGE_SCHEMA)
        db.execute(REVOKED_SCHEMA)
        db.execute(PAIR_SCHEMA)
        for statement in LARGE_SCHEMA:
            db.execute(statement)
        cleanup_large(db)
        db.execute("""CREATE TABLE IF NOT EXISTS sal_session_details (
            token CHAR(64) PRIMARY KEY REFERENCES sessions(token) ON DELETE CASCADE,
            platform TEXT NOT NULL, agent TEXT NOT NULL, created TEXT NOT NULL,
            crypto_version TEXT, crypto_seen TEXT
        )""")
        db.execute("""CREATE TABLE IF NOT EXISTS sal_message_pins (
            message_id BIGINT PRIMARY KEY REFERENCES messages(id) ON DELETE CASCADE,
            account_id INTEGER NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
            pinned_at TEXT NOT NULL
        )""")
        db.execute("""CREATE TABLE IF NOT EXISTS sal_native_suite_grants (
            challenge TEXT PRIMARY KEY, account_id INTEGER NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
            is_admin BOOLEAN NOT NULL, expires BIGINT NOT NULL, consumed BOOLEAN NOT NULL DEFAULT FALSE
        )""")
    yield


app = FastAPI(title="SAL Chat", docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)


# ---------------------------------------------------------------------------
# Helpers & Session Management
# ---------------------------------------------------------------------------

def _is_https(request: Request) -> bool:
    proto = (request.headers.get("x-forwarded-proto") or request.url.scheme or "").lower()
    return proto == "https"


def _set_session_cookie(response: Response, request: Request, token: str, ttl: int) -> None:
    https = _is_https(request)
    response.set_cookie(
        key="sal_chat",
        value=token,
        max_age=ttl,
        httponly=True,
        secure=https,
        samesite="none" if https else "lax",
        path="/",
    )


def _issue_session(db: DBAdapter, account_id: int, is_admin: bool = False, request: Optional[Request] = None, platform: str = "chat") -> tuple[str, int]:
    token = secrets.token_hex(32)
    digest = hashlib.sha256(token.encode("utf-8")).hexdigest()
    ttl = 43200 if is_admin else 2592000
    now = datetime.now(timezone.utc)
    expires = (now + timedelta(seconds=ttl)).isoformat()
    if db.sqlite:
        db.execute("DELETE FROM sessions WHERE expires <= %s", (now.isoformat(),))
    else:
        db.execute("DELETE FROM sessions WHERE expires <= now()")
    db.execute(
        "INSERT INTO sessions(token, account_id, chat_admin, expires) VALUES (%s, %s, %s, %s)",
        (digest, int(account_id), bool(is_admin), expires),
    )
    db.execute("INSERT INTO sal_session_details(token, platform, agent, created) VALUES (%s,%s,%s,%s)",
               (digest, platform, (request.headers.get("user-agent", "")[:300] if request else ""), now.isoformat()))
    return token, ttl


def _resolve_session(token_raw: str, db: DBAdapter) -> Optional[Dict[str, Any]]:
    if not token_raw:
        return None
    digest = hashlib.sha256(token_raw.encode("utf-8")).hexdigest()
    now_iso = utc_now_iso()
    if db.sqlite:
        row = db.fetch_one(
            """SELECT s.token, s.account_id AS owner_id, s.chat_admin, s.active_identity,
                      a.id, coalesce(a.suite_name, a.name) AS name, a.name AS login_name,
                      a.suite_subject, a.verified, a.notify, a.handle, a.bio, a.badges, a.channel,
                      a.external_platform, a.external_id, a.is_admin, a.phone, a.contact_email, a.email, a.former_names
               FROM sessions s
               JOIN accounts a ON a.id = s.account_id
               WHERE s.token = %s AND s.expires > %s""",
            (digest, now_iso),
        )
    else:
        row = db.fetch_one(
            """SELECT s.token, s.account_id AS owner_id, s.chat_admin, s.active_identity,
                      a.id, coalesce(a.suite_name, a.name) AS name, a.name AS login_name,
                      a.suite_subject, a.verified, a.notify, a.handle, a.bio, a.badges, a.channel,
                      a.external_platform, a.external_id, a.is_admin, a.phone, a.contact_email, a.email, a.former_names
               FROM sessions s
               JOIN accounts a ON a.id = s.account_id
               WHERE s.token = %s AND s.expires > now()""",
            (digest,),
        )
    if not row:
        return None

    owner_id = int(row["owner_id"])
    owner_name_lower = str(row.get("name") or "").strip().lower()
    is_sandro_suite = bool(row.get("suite_subject") and owner_name_lower == "sandro")
    is_chat_admin = bool(row["chat_admin"]) or bool(row.get("is_admin")) or is_sandro_suite
    effective_id = owner_id
    active_ident = row.get("active_identity")
    if active_ident and identity_allowed(db, owner_id, int(active_ident)):
        ident_row = db.fetch_one(
            """SELECT id, coalesce(suite_name, name) AS name, name AS login_name,
                      handle, bio, badges, channel, external_platform, external_id,
                      phone, contact_email, email, former_names
               FROM accounts WHERE id = %s""",
            (int(active_ident),),
        )
        if ident_row:
            effective_id = int(ident_row["id"])
            row["id"] = effective_id
            row["name"] = ident_row["name"]
            row["login_name"] = ident_row["login_name"]
            row["handle"] = ident_row.get("handle")
            row["bio"] = ident_row.get("bio") or ""
            row["badges"] = ident_row.get("badges")
            row["channel"] = ident_row.get("channel")
            row["external_platform"] = ident_row.get("external_platform")
            row["external_id"] = ident_row.get("external_id")
            row["phone"] = ident_row.get("phone")
            row["contact_email"] = ident_row.get("contact_email")
            row["email"] = ident_row.get("email")
            row["former_names"] = ident_row.get("former_names")

    db.execute("UPDATE accounts SET last_seen = %s WHERE id = %s", (now_iso, effective_id))
    return _format_account(db, row, owner_id=owner_id, chat_admin=is_chat_admin)


def require_auth(request: Request, db: DBAdapter) -> Dict[str, Any]:
    token_raw = request.cookies.get("sal_chat") or ""
    me = _resolve_session(token_raw, db)
    if not me:
        raise HTTPException(401, "Bitte anmelden.")
    expected = request.headers.get("x-sal-profile-context")
    if expected is not None and expected != f'{me["owner_id"]}:{me["id"]}':
        raise HTTPException(409, "SAL_PROFILE_CONTEXT_CHANGED")
    return me


def _account_avatar_banner(db: DBAdapter, account_id: int, channel_data: Dict[str, Any]) -> tuple[str, str]:
    slots = {
        r["slot"]
        for r in db.fetch_all("SELECT slot FROM chat_images WHERE account_id = %s", (account_id,))
    }
    imported = channel_data.get("imported") if isinstance(channel_data, dict) else {}
    if not isinstance(imported, dict):
        imported = {}
    avatar = f"./api/profile/picture/{account_id}?slot=avatar" if "avatar" in slots else (imported.get("avatar") or "")
    banner = f"./api/profile/picture/{account_id}?slot=banner" if "banner" in slots else (imported.get("banner") or "")
    return avatar, banner


def _derive_badges(row: Dict[str, Any], channel_data: Dict[str, Any]) -> List[str]:
    badges = list(json_loads(row.get("badges"), []) or [])
    ext = row.get("external_platform")
    if ext == "music" and "Artist" not in badges:
        badges.append("Artist")
    elif ext == "video" and "Channel" not in badges:
        badges.append("Channel")
    elif ext == "social" and "Fanpage" not in badges:
        badges.append("Fanpage")
    links = channel_data.get("platform_links") if isinstance(channel_data, dict) else {}
    if isinstance(links, dict):
        if links.get("music") and "Artist" not in badges:
            badges.append("Artist")
        if links.get("video") and "Channel" not in badges:
            badges.append("Channel")
        if links.get("social") and "Fanpage" not in badges:
            badges.append("Fanpage")
    if not badges:
        badges.append("SAL Suite" if row.get("suite_subject") else "Benutzer")
    return badges


def _canonical_id(db: DBAdapter, account_id: int) -> int:
    """Resolve an external/merged account to its unified primary profile ID."""
    aid = int(account_id)
    for _ in range(4):
        row = db.fetch_one("SELECT merged_into FROM accounts WHERE id = %s", (aid,))
        if not row or not row.get("merged_into") or int(row["merged_into"]) == aid:
            break
        aid = int(row["merged_into"])
    return aid


def _cluster_ids(db: DBAdapter, account_id: int) -> List[int]:
    """Return canonical account ID plus all external accounts merged into it."""
    root = _canonical_id(db, account_id)
    rows = db.fetch_all("SELECT id FROM accounts WHERE merged_into = %s", (root,))
    return [root] + [int(r["id"]) for r in rows if int(r["id"]) != root]


def _format_account(db: DBAdapter, row: Dict[str, Any], owner_id: Optional[int] = None, chat_admin: bool = False) -> Dict[str, Any]:
    aid = int(row["id"])
    ch = json_loads(row.get("channel"), {})
    if not isinstance(ch, dict):
        ch = {}
    imported = ch.get("imported") if isinstance(ch.get("imported"), dict) else {}
    avatar, banner = _account_avatar_banner(db, aid, ch)
    display_title = (ch.get("title") or "").strip() or (imported.get("title") or "").strip() or row["name"]
    links = ch.get("links") if isinstance(ch.get("links"), list) and ch.get("links") else (imported.get("links") or [])
    badges = _derive_badges(row, ch)
    merged_children = db.fetch_all(
        "SELECT id, coalesce(suite_name, name) AS name, external_platform, external_id, badges, channel FROM accounts WHERE merged_into = %s",
        (aid,),
    )
    platform_links = dict(ch.get("platform_links") if isinstance(ch.get("platform_links"), dict) else {})
    if row.get("external_platform") and row.get("external_id"):
        platform_links.setdefault(str(row["external_platform"]), int(row["external_id"]))
    linked_profiles: List[Dict[str, Any]] = []
    for child in merged_children:
        c_badges = _derive_badges(child, json_loads(child.get("channel"), {}))
        for b in c_badges:
            if b not in badges and b != "Benutzer":
                badges.append(b)
        if child.get("external_platform") and child.get("external_id"):
            platform_links.setdefault(str(child["external_platform"]), int(child["external_id"]))
        linked_profiles.append(
            {
                "id": int(child["id"]),
                "name": child["name"],
                "platform": child.get("external_platform") or "local",
                "external_id": child.get("external_id"),
                "badges": c_badges,
            }
        )
    if len(badges) > 1 and "Benutzer" in badges:
        badges = [b for b in badges if b != "Benutzer"]
    raw_former = json_loads(row.get("former_names"), [])
    if not isinstance(raw_former, list):
        raw_former = []
    former_names = [str(x).strip() for x in raw_former if str(x).strip() and str(x).strip() != display_title][:5]
    return {
        "id": aid,
        "owner_id": int(owner_id) if owner_id is not None else aid,
        "name": display_title,
        "former_name": former_names[0] if former_names else "",
        "former_names": former_names,
        "phone": (row.get("phone") or "").strip(),
        "contact_email": (row.get("contact_email") or row.get("email") or "").strip(),
        "suite_subject": str(row.get("suite_subject") or ""),
        "account_name": row["name"],
        "handle": row.get("handle") or "",
        "bio": (row.get("bio") or "").strip(),
        "badges": badges,
        "avatar": avatar,
        "banner": banner,
        "links": links if isinstance(links, list) else [],
        "suite_linked": bool(row.get("suite_subject")),
        "verified": bool(row.get("verified")),
        "notify": bool(row.get("notify")),
        "chat_admin": chat_admin,
        "online": hub.is_online(aid),
        "last_seen": str(row["last_seen"]) if row.get("last_seen") else None,
        "external_platform": row.get("external_platform") or "",
        "external_id": row.get("external_id"),
        "platform_links": platform_links,
        "linked_profiles": linked_profiles,
        "sync_source": ch.get("source") or "",
    }


def _can_owner_send(db: DBAdapter, owner_id: int) -> bool:
    blocked = db.fetch_one(
        """SELECT 1 AS blocked FROM accounts a
           JOIN chat_groups g ON g.id = a.group_id
           WHERE a.id = %s AND NOT g.can_send""",
        (owner_id,),
    )
    return not bool(blocked)


def _list_contacts(db: DBAdapter, me_id: int, owner_id: int) -> List[Dict[str, Any]]:
    owned_identities = {
        _canonical_id(db, int(r["identity"]))
        for r in db.fetch_all("SELECT identity FROM chat_identity_access WHERE owner = %s", (owner_id,))
    }
    owned_identities.add(_canonical_id(db, int(owner_id)))
    my_cluster = _cluster_ids(db, me_id)
    my_ph = ",".join(["%s"] * len(my_cluster))

    accounts = db.fetch_all(
        """SELECT id, coalesce(suite_name, name) AS name, suite_subject, handle, bio, badges,
                  channel, external_platform, external_id, merged_into, last_seen,
                  phone, contact_email, email, former_names
           FROM accounts
           WHERE id <> %s AND merged_into IS NULL
           ORDER BY lower(coalesce(suite_name, name)), id""",
        (me_id,),
    )
    favs = {
        int(r["target_id"])
        for r in db.fetch_all(
            "SELECT target_id FROM chat_favorites WHERE owner_id = %s AND target_type = 'direct'",
            (me_id,),
        )
    }

    out: List[Dict[str, Any]] = []
    for a in accounts:
        aid = int(a["id"])
        peer_cluster = _cluster_ids(db, aid)
        peer_ph = ",".join(["%s"] * len(peer_cluster))
        last = db.fetch_one(
            f"""SELECT id, sender, body, sent_at, msg_type, deleted_at
                FROM messages
                WHERE room_id IS NULL AND thread_id IS NULL
                  AND ((sender IN ({my_ph}) AND recipient IN ({peer_ph}))
                    OR (sender IN ({peer_ph}) AND recipient IN ({my_ph})))
                ORDER BY id DESC LIMIT 1""",
            [*my_cluster, *peer_cluster, *peer_cluster, *my_cluster],
        )
        unread = db.fetch_val(
            f"""SELECT count(*) AS cnt FROM messages
                WHERE room_id IS NULL AND thread_id IS NULL
                  AND sender IN ({peer_ph}) AND recipient IN ({my_ph})
                  AND read_at IS NULL AND deleted_at IS NULL""",
            [*peer_cluster, *my_cluster],
        ) or 0
        formatted = _format_account(db, a)
        preview = ""
        last_at = ""
        last_id = 0
        last_mine = False
        if last:
            last_id = int(last["id"])
            last_at = str(last["sent_at"])
            last_mine = int(last["sender"]) in my_cluster
            if last.get("deleted_at"):
                preview = "Nachricht gelöscht"
            else:
                preview = str(last["body"] or "")[:100]
        out.append(
            {
                **formatted,
                "is_own_channel": aid in owned_identities,
                "is_favorite": aid in favs,
                "preview": preview,
                "last_at": last_at,
                "last_id": last_id,
                "last_mine": last_mine,
                "unread": int(unread),
            }
        )
    out.sort(key=lambda c: (-int(c["unread"] > 0), -c["last_id"], c["name"].lower()))
    return out


def _format_room(db: DBAdapter, room_row: Dict[str, Any], me_id: int, fav_rooms: set[int]) -> Dict[str, Any]:
    rid = int(room_row["id"])
    members_raw = db.fetch_all(
        """SELECT m.account_id, m.role, m.last_read_id,
                  a.id, coalesce(a.suite_name, a.name) AS name, a.suite_subject,
                  a.handle, a.bio, a.badges, a.channel, a.external_platform, a.external_id
           FROM chat_room_members m
           JOIN accounts a ON a.id = m.account_id
           WHERE m.room_id = %s
           ORDER BY CASE WHEN m.role = 'admin' THEN 0 ELSE 1 END, lower(coalesce(a.suite_name, a.name))""",
        (rid,),
    )
    my_last_read = 0
    my_role = "member"
    members: List[Dict[str, Any]] = []
    for mr in members_raw:
        acc = _format_account(db, mr)
        acc["role"] = mr["role"]
        members.append(acc)
        if int(mr["account_id"]) == me_id:
            my_last_read = int(mr["last_read_id"] or 0)
            my_role = mr["role"]

    last = db.fetch_one(
        """SELECT m.id, m.sender, m.body, m.sent_at, m.deleted_at, coalesce(a.suite_name, a.name) AS sender_name
           FROM messages m
           JOIN accounts a ON a.id = m.sender
           WHERE m.room_id = %s AND m.thread_id IS NULL
           ORDER BY m.id DESC LIMIT 1""",
        (rid,),
    )
    unread = db.fetch_val(
        """SELECT count(*) AS cnt FROM messages
           WHERE room_id = %s AND thread_id IS NULL AND id > %s AND sender <> %s AND deleted_at IS NULL""",
        (rid, my_last_read, me_id),
    ) or 0

    preview = ""
    last_at = str(room_row.get("updated_at") or room_row.get("created_at") or "")
    last_id = 0
    if last:
        last_id = int(last["id"])
        last_at = str(last["sent_at"])
        body_txt = "Nachricht gelöscht" if last.get("deleted_at") else str(last["body"] or "")[:90]
        if body_txt.startswith("SALENC3:"):
            body_txt = "🔒 Verschlüsselte Nachricht"
        prefix = "Du" if int(last["sender"]) == me_id else str(last["sender_name"])
        preview = f"{prefix}: {body_txt}"

    has_avatar = bool(room_row.get("avatar_content"))
    return {
        "id": rid,
        "name": room_row["name"],
        "description": room_row.get("description") or "",
        "creator_id": int(room_row["creator_id"]) if room_row.get("creator_id") else None,
        "avatar": f"./api/rooms/{rid}/avatar" if has_avatar else "",
        "member_count": len(members),
        "members": members,
        "my_role": my_role,
        "is_favorite": rid in fav_rooms,
        "preview": preview,
        "last_at": last_at,
        "last_id": last_id,
        "unread": int(unread),
    }


def _list_rooms(db: DBAdapter, me_id: int) -> List[Dict[str, Any]]:
    rows = db.fetch_all(
        """SELECT r.* FROM chat_rooms r
           JOIN chat_room_members m ON m.room_id = r.id
           WHERE m.account_id = %s
           ORDER BY r.updated_at DESC, r.id DESC""",
        (me_id,),
    )
    fav_rooms = {
        int(r["target_id"])
        for r in db.fetch_all(
            "SELECT target_id FROM chat_favorites WHERE owner_id = %s AND target_type = 'room'",
            (me_id,),
        )
    }
    rooms = [_format_room(db, r, me_id, fav_rooms) for r in rows]
    rooms.sort(key=lambda x: (-int(x["unread"] > 0), -x["last_id"], x["name"].lower()))
    return rooms


def _list_spaces(db: DBAdapter, me_id: int) -> List[Dict[str, Any]]:
    spaces = db.fetch_all("SELECT id, name FROM chat_spaces WHERE owner = %s ORDER BY id ASC", (me_id,))
    out: List[Dict[str, Any]] = []
    for sp in spaces:
        sid = int(sp["id"])
        peers = [
            int(r["peer"])
            for r in db.fetch_all("SELECT peer FROM chat_space_members WHERE space_id = %s", (sid,))
        ]
        rooms = [
            int(r["room_id"])
            for r in db.fetch_all("SELECT room_id FROM chat_space_rooms WHERE space_id = %s", (sid,))
        ]
        out.append({"id": sid, "name": sp["name"], "peers": peers, "rooms": rooms})
    return out


def _enrich_messages(db: DBAdapter, rows: List[Dict[str, Any]], me_id: int) -> List[Dict[str, Any]]:
    if not rows:
        return []
    msg_ids = [int(r["id"]) for r in rows]
    sender_ids = list({int(r["sender"]) for r in rows})
    parent_ids = list({int(r["parent_id"]) for r in rows if r.get("parent_id")})

    # Cache sender profiles
    senders: Dict[int, Dict[str, Any]] = {}
    for sid in sender_ids:
        acc_row = db.fetch_one(
            """SELECT id, coalesce(suite_name, name) AS name, suite_subject, handle, bio, badges,
                      channel, external_platform, external_id
               FROM accounts WHERE id = %s""",
            (sid,),
        )
        if acc_row:
            senders[sid] = _format_account(db, acc_row)

    # Parent message quotes
    parents: Dict[int, Dict[str, Any]] = {}
    for pid in parent_ids:
        prow = db.fetch_one(
            """SELECT m.id, m.sender, m.body, m.deleted_at, coalesce(a.suite_name, a.name) AS sender_name
               FROM messages m JOIN accounts a ON a.id = m.sender WHERE m.id = %s""",
            (pid,),
        )
        if prow:
            parents[pid] = {
                "id": int(prow["id"]),
                "sender_id": int(prow["sender"]),
                "sender_name": prow["sender_name"],
                "body": "Nachricht gelöscht" if prow.get("deleted_at") else str(prow["body"] or "")[:140],
            }

    # Reactions per message (defensive savepoint in case of legacy table schema)
    placeholders = ",".join(["%s"] * len(msg_ids))
    react_map: Dict[int, Dict[str, Dict[str, Any]]] = {}
    try:
        if not db.sqlite:
            db.execute("SAVEPOINT sp_react")
        react_rows = db.fetch_all(
            f"SELECT r.message_id, r.account_id, r.emoji, coalesce(a.suite_name,a.name) AS reactor_name FROM chat_message_reactions r JOIN accounts a ON a.id=r.account_id WHERE r.message_id IN ({placeholders})",
            msg_ids,
        )
        for rr in react_rows:
            if rr.get("message_id") is None or rr.get("account_id") is None or not rr.get("emoji"):
                continue
            mid = int(rr["message_id"])
            em = rr["emoji"]
            bucket = react_map.setdefault(mid, {}).setdefault(em, {"emoji": em, "count": 0, "mine": False})
            bucket["count"] += 1
            bucket.setdefault("names", []).append(rr["reactor_name"])
            if int(rr["account_id"]) == me_id:
                bucket["mine"] = True
        if not db.sqlite:
            db.execute("RELEASE SAVEPOINT sp_react")
    except Exception:
        if not db.sqlite:
            db.execute("ROLLBACK TO SAVEPOINT sp_react")

    # Thread counts for root messages
    thread_map: Dict[int, Dict[str, Any]] = {}
    try:
        if not db.sqlite:
            db.execute("SAVEPOINT sp_threads")
        thread_rows = db.fetch_all(
            f"SELECT id, root_message_id, title FROM chat_conv_threads WHERE root_message_id IN ({placeholders})",
            msg_ids,
        )
        for tr in thread_rows:
            if tr.get("root_message_id") is None:
                continue
            rmid = int(tr["root_message_id"])
            tid = int(tr["id"])
            cnt = db.fetch_val(
                "SELECT count(*) AS cnt FROM messages WHERE thread_id = %s AND deleted_at IS NULL",
                (tid,),
            ) or 0
            thread_map[rmid] = {"id": tid, "title": tr.get("title") or "Thread", "reply_count": int(cnt)}
        if not db.sqlite:
            db.execute("RELEASE SAVEPOINT sp_threads")
    except Exception:
        if not db.sqlite:
            db.execute("ROLLBACK TO SAVEPOINT sp_threads")

    # Attachments
    att_ids = list({int(r["attachment_id"]) for r in rows if r.get("attachment_id")})
    att_map: Dict[int, Dict[str, Any]] = {}
    for aid in att_ids:
        ar = db.fetch_one(
            "SELECT id, filename, mime, size_bytes FROM chat_attachments WHERE id = %s",
            (aid,),
        )
        if ar:
            att_map[aid] = {
                "id": int(ar["id"]),
                "filename": ar["filename"],
                "mime": ar["mime"],
                "size_bytes": int(ar["size_bytes"] or 0),
                "url": f"./api/attachments/{ar['id']}",
            }

    pins = {int(x["message_id"]): x for x in db.fetch_all(
        f"SELECT message_id, account_id, pinned_at FROM sal_message_pins WHERE message_id IN ({placeholders})", msg_ids)}
    enriched: List[Dict[str, Any]] = []
    for r in rows:
        mid = int(r["id"])
        sid = int(r["sender"])
        deleted = bool(r.get("deleted_at"))
        s_info = senders.get(sid, {"id": sid, "name": f"User #{sid}", "avatar": "", "badges": []})
        enriched.append(
            {
                "id": mid,
                "sender_id": sid,
                "sender": {
                    "id": s_info["id"],
                    "name": s_info["name"],
                    "avatar": s_info["avatar"],
                    "badges": s_info["badges"],
                    "handle": s_info.get("handle") or "",
                },
                "is_mine": sid == me_id,
                "room_id": int(r["room_id"]) if r.get("room_id") else None,
                "recipient_id": int(r["recipient"]) if r.get("recipient") else None,
                "thread_id": int(r["thread_id"]) if r.get("thread_id") else None,
                "body": "" if deleted else r["body"],
                "deleted": deleted,
                "pinned": not deleted and mid in pins,
                "sent_at": str(r["sent_at"]),
                "edited_at": str(r["edited_at"]) if r.get("edited_at") else None,
                "read_at": str(r["read_at"]) if r.get("read_at") else None,
                "msg_type": r.get("msg_type") or "text",
                "source_platform": r.get("source_platform") or "sal-chat",
                "metadata": json_loads(r.get("metadata"), {}),
                "parent": parents.get(int(r["parent_id"])) if r.get("parent_id") else None,
                "reactions": list(react_map.get(mid, {}).values()),
                "thread": thread_map.get(mid),
                "attachment": att_map.get(int(r["attachment_id"])) if r.get("attachment_id") and not deleted else None,
            }
        )
    return enriched


# ---------------------------------------------------------------------------
# Request Models
# ---------------------------------------------------------------------------

class AuthLoginPayload(BaseModel):
    name: str
    password: str


class AuthRegisterPayload(BaseModel):
    name: str
    password: str
    invite: str = ""
    referral: str = ""
    email: Optional[str] = None


class SuiteFinishPayload(BaseModel):
    ticket: str
    state: str = ""


class IdentitySwitchPayload(BaseModel):
    identity_id: int


class ProfileUpdatePayload(BaseModel):
    title: Optional[str] = None
    handle: Optional[str] = None
    bio: Optional[str] = None
    links: Optional[List[str]] = None
    notify: Optional[bool] = None
    phone: Optional[str] = None
    contact_email: Optional[str] = None


class ProfileImagePayload(BaseModel):
    slot: str  # 'avatar' | 'banner'
    image: str = ""
    remove: bool = False


class FavoriteTogglePayload(BaseModel):
    target_type: str  # 'direct' | 'room'
    target_id: int


class SpaceCreatePayload(BaseModel):
    name: str


class SpaceUpdatePayload(BaseModel):
    name: Optional[str] = None
    peers: Optional[List[int]] = None
    rooms: Optional[List[int]] = None


class RoomCreatePayload(BaseModel):
    name: str
    description: str = ""
    member_ids: List[int] = []


class RoomUpdatePayload(BaseModel):
    name: Optional[str] = None
    description: Optional[str] = None
    avatar_image: Optional[str] = None
    remove_avatar: bool = False


class RoomMembersAddPayload(BaseModel):
    account_ids: List[int]


class AttachmentInline(BaseModel):
    filename: str
    mime: str
    content_b64: str = ""
    upload_id: Optional[str] = None


class SendMessagePayload(BaseModel):
    scope: str = "direct"  # 'direct' | 'room'
    target_id: int
    body: str = ""
    parent_id: Optional[int] = None
    thread_id: Optional[int] = None
    msg_type: str = "text"
    attachment: Optional[AttachmentInline] = None


class EditMessagePayload(BaseModel):
    body: str


class ReactionPayload(BaseModel):
    emoji: str


class ThreadCreatePayload(BaseModel):
    scope: str  # 'direct' | 'room'
    target_id: int
    title: str
    root_message_id: Optional[int] = None


class ThreadUpdatePayload(BaseModel):
    title: str


class TypingPayload(BaseModel):
    scope: str
    target_id: int


# ---------------------------------------------------------------------------
# Bootstrap & Auth Endpoints (100% AJAX, Zero Reload)
# ---------------------------------------------------------------------------

@app.get("/api/federation/users")
async def federation_chat_users(q: str = ""):
    """Findet Chat-Nutzer über verbundene SAL-Suite-Instanzen im Format benutzername@instanz-adresse."""
    try:
        async with httpx.AsyncClient(timeout=4.0, trust_env=False) as client:
            r = await client.get("http://sal-backend:8000/internal/federation/remote-catalog")
            if r.status_code == 200:
                d = r.json()
                ql = (q or "").strip().lower()
                users = [
                    u for u in d.get("chat_users", [])
                    if not ql or ql in str(u.get("federated_address", "")).lower() or ql in str(u.get("username", "")).lower()
                ]
                return {"ok": True, "users": users}
    except Exception:
        pass
    return {"ok": False, "users": []}


@app.get("/api/session-context")
def api_session_context(request: Request):
    raw = request.cookies.get("sal_chat") or ""
    with get_db() as db:
        me = _resolve_session(raw, db)
        response = JSONResponse({"authenticated": bool(me), "id": int(me["id"]) if me else None,
                                 "owner_id": int(me["owner_id"]) if me else None},
                                headers={"Cache-Control": "no-store"})
        if me and _is_https(request):
            digest = hashlib.sha256(raw.encode("utf-8")).hexdigest()
            row = db.fetch_one("SELECT s.expires, s.chat_admin, a.is_admin, d.platform FROM sessions s JOIN accounts a ON a.id=s.account_id JOIN sal_session_details d ON d.token=s.token WHERE s.token=%s", (digest,))
            if row and row["platform"] in ("chat", "suite_web"):
                now = datetime.now(timezone.utc)
                expires = row["expires"]
                if isinstance(expires, str):
                    expires = datetime.fromisoformat(expires)
                if expires.tzinfo is None:
                    expires = expires.replace(tzinfo=timezone.utc)
                ttl = 43200 if (row["chat_admin"] or row["is_admin"]) else 2592000
                remaining = (expires - now).total_seconds()
                if 0 < remaining < ttl * 0.75:
                    db.execute("UPDATE sessions SET expires=%s WHERE token=%s AND expires>%s", ((now + timedelta(seconds=ttl)).isoformat(), digest, now.isoformat()))
                    _set_session_cookie(response, request, raw, ttl)
        return response


_SAL_SSO_POLICY_CACHE: dict = {"ts": 0.0, "enforced": False, "allow_fallback": True}


def _get_sso_policy() -> tuple[bool, bool]:
    import time as _time
    now = _time.time()
    if now - float(_SAL_SSO_POLICY_CACHE["ts"]) < 5.0:
        return bool(_SAL_SSO_POLICY_CACHE["enforced"]), bool(_SAL_SSO_POLICY_CACHE["allow_fallback"])
    base = (os.environ.get("SAL_BACKEND_INTERNAL_URL") or "http://sal-backend:8000").strip().rstrip("/")
    enforced, allow_fallback = False, True
    try:
        import urllib.request as _ureq
        with _ureq.urlopen(f"{base}/internal/backend/policy", timeout=1.5) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        pol = (data or {}).get("sso_policy") or {}
        enforced = bool(pol.get("enforce_all")) or bool((pol.get("platforms") or {}).get("chat"))
        allow_fallback = bool(pol.get("allow_local_admin_fallback", True))
    except Exception:
        pass
    _SAL_SSO_POLICY_CACHE.update({"ts": now, "enforced": enforced, "allow_fallback": allow_fallback})
    return enforced, allow_fallback


@app.get("/api/bootstrap")
def api_bootstrap(request: Request):
    sso_enforced, sso_allow_local_admin = _get_sso_policy()
    with get_db() as db:
        cfg = load_settings(db)
        pub = {
            "app_name": cfg.get("app_name") or "SAL Chat",
            "logo": cfg.get("logo", ""),
            "contact": cfg.get("contact", ""),
            "imprint": cfg.get("imprint", ""),
            "mail_enabled": mail_ready(cfg),
            "suite_enabled": bool(os.environ.get("SUITE_PUBLIC_URL", "").strip()),
            "open_registration": (cfg.get("open_registration") == "true") and not sso_enforced,
            "sso_enforced": sso_enforced,
            "sso_allow_local_admin": sso_allow_local_admin,
        }
        token_raw = request.cookies.get("sal_chat") or ""
        me = _resolve_session(token_raw, db)
        if not me:
            return JSONResponse(
                {"authenticated": False, "public_settings": pub, "seq": hub.current_seq},
                headers={"Cache-Control": "no-store"},
            )

        me_id = int(me["id"])
        owner_id = int(me["owner_id"])
        cleanup_stale_calls(db)
        identities, identity_errors = fetch_suite_identities(db, owner_id)
        # Attach avatar URLs to identities
        for ident in identities:
            iid = int(ident["id"])
            i_row = db.fetch_one("SELECT channel FROM accounts WHERE id = %s", (iid,))
            ch = json_loads(i_row.get("channel") if i_row else "{}", {})
            av, _ = _account_avatar_banner(db, iid, ch)
            ident["avatar"] = av
            ident["active"] = iid == me_id

        contacts = _list_contacts(db, me_id, owner_id)
        rooms = _list_rooms(db, me_id)
        spaces = _list_spaces(db, me_id)
        inboxes = db.fetch_all(
            "SELECT id, provider FROM chat_inboxes WHERE owner = %s ORDER BY provider",
            (me_id,),
        )
        owner_ch_row = db.fetch_one("SELECT channel FROM accounts WHERE id = %s", (owner_id,))
        owner_ch = json_loads(owner_ch_row.get("channel") if owner_ch_row else "{}", {})
        ui_prefs = owner_ch.get("ui_prefs") if isinstance(owner_ch, dict) and isinstance(owner_ch.get("ui_prefs"), dict) else {}
        return JSONResponse(
            {
                "authenticated": True,
                "public_settings": pub,
                "me": me,
                "ui_prefs": ui_prefs,
                "identities": identities,
                "identity_errors": identity_errors,
                "contacts": contacts,
                "rooms": rooms,
                "spaces": spaces,
                "inboxes": inboxes,
                "seq": hub.current_seq,
            },
            headers={"Cache-Control": "no-store"},
        )


@app.post("/api/auth/login")
def api_login(payload: AuthLoginPayload, request: Request):
    sso_enforced, allow_fallback = _get_sso_policy()
    if sso_enforced and not allow_fallback:
        raise HTTPException(403, "Anmeldung nur über SAL Login (SSO) erlaubt.")
    name = payload.name.strip().lower()
    if not re.fullmatch(r"[a-z0-9._-]{3,32}", name) or not payload.password or len(payload.password) > 72:
        raise HTTPException(400, "Benutzername oder Passwort ungültig.")
    with get_db() as db:
        acc = db.fetch_one("SELECT * FROM accounts WHERE name = %s", (name,))
        if not acc or not verify_password(payload.password, acc["password_hash"]):
            raise HTTPException(401, "Anmeldung fehlgeschlagen.")
        if sso_enforced and allow_fallback and not acc.get("is_admin"):
            raise HTTPException(403, "Anmeldung nur über SAL Login (SSO) erlaubt.")
        if acc.get("email") and not acc.get("verified"):
            raise HTTPException(403, "Bitte zuerst die E-Mail-Adresse bestätigen.")
        token, ttl = _issue_session(db, int(acc["id"]), False, request)
    resp = JSONResponse({"ok": True, "name": name})
    _set_session_cookie(resp, request, token, ttl)
    return resp


@app.post("/api/auth/register")
def api_register(payload: AuthRegisterPayload, request: Request):
    sso_enforced, _ = _get_sso_policy()
    if sso_enforced:
        raise HTTPException(403, "Registrierung deaktiviert – Anmeldung nur über SAL Login (SSO) erlaubt.")
    name = payload.name.strip().lower()
    if not re.fullmatch(r"[a-z0-9._-]{3,32}", name):
        raise HTTPException(400, "Benutzername: 3–32 Zeichen (a-z, 0-9, Punkt, Unter- oder Bindestrich).")
    if len(payload.password) < 8 or len(payload.password) > 72:
        raise HTTPException(400, "Mindestens 8 Zeichen für das Passwort verwenden.")

    with get_db() as db:
        cfg = load_settings(db)
        open_reg = cfg.get("open_registration") == "true"
        expected_invite = (cfg.get("invite_code") or os.environ.get("CHAT_INVITE") or "").strip()
        if not open_reg:
            if not expected_invite or not hmac.compare_digest(expected_invite, payload.invite.strip()):
                raise HTTPException(403, "Einladungscode ungültig.")
        email = payload.email.strip().lower() if (payload.email and mail_ready(cfg)) else None
        exists = db.fetch_one("SELECT 1 AS ok FROM accounts WHERE name = %s", (name,))
        if exists:
            raise HTTPException(409, "Benutzername bereits vergeben.")
        if email:
            e_exists = db.fetch_one("SELECT 1 AS ok FROM accounts WHERE lower(email) = lower(%s)", (email,))
            if e_exists:
                raise HTTPException(409, "E-Mail-Adresse bereits vergeben.")

        pw_hash = hash_password(payload.password)
        acc_id = int(
            db.insert_id(
                "INSERT INTO accounts(name, password_hash, email, verified) VALUES (%s, %s, %s, %s)",
                (name, pw_hash, email, not bool(email)),
            )
        )
        record_referral(db, payload.referral, acc_id)
        if email:
            raw_tok = secrets.token_hex(32)
            dig = hashlib.sha256(raw_tok.encode()).hexdigest()
            db.execute(
                "INSERT INTO chat_mail_tokens(account_id, purpose, digest, created) VALUES (%s, 'activate', %s, %s)",
                (acc_id, dig, utc_now_iso()),
            )
            try:
                link = cfg["public_url"].rstrip("/") + "/#activate=" + raw_tok
                send_mail(cfg, email, "E-Mail-Adresse bestätigen", f"Aktivierungslink (30 Min. gültig):\n{link}")
            except Exception:
                pass
            return JSONResponse({"ok": True, "activation": True})

        token, ttl = _issue_session(db, acc_id, False, request)
    resp = JSONResponse({"ok": True, "activation": False, "name": name})
    _set_session_cookie(resp, request, token, ttl)
    return resp


@app.post("/api/auth/logout")
def api_logout(request: Request):
    token_raw = request.cookies.get("sal_chat") or ""
    if token_raw:
        digest = hashlib.sha256(token_raw.encode("utf-8")).hexdigest()
        with get_db() as db:
            db.execute("DELETE FROM sessions WHERE token = %s", (digest,))
    resp = JSONResponse({"ok": True})
    resp.delete_cookie("sal_chat", path="/")
    return resp


@app.get("/api/auth/suite-start")
def api_suite_start(request: Request, link: int = 0, native_challenge: str = ""):
    if native_challenge and (link or not re.fullmatch(r"[a-f0-9]{64}", native_challenge)):
        raise HTTPException(400, "Ungültige native Anmeldung.")
    base = os.environ.get("SUITE_PUBLIC_URL", "").strip().rstrip("/")
    if not base.startswith("https://"):
        raise HTTPException(503, "Suite-Login nicht eingerichtet: SAL_PUBLIC_URL setzen.")
    state = secrets.token_hex(32)
    prefix_flag = "p" if request.headers.get("x-forwarded-prefix") == "/SALChat" else ""
    cookie_payload = json.dumps(
        {
            "state": state,
            "native_challenge": native_challenge,
            "until": int(datetime.now(timezone.utc).timestamp()) + 600,
            "link_session": hashlib.sha256((request.cookies.get("sal_chat") or "").encode()).hexdigest() if link == 1 else "",
        }
    )
    encoded = base64.urlsafe_b64encode(cookie_payload.encode()).decode()
    resp = RedirectResponse(f"{base}/agency/chat-login?state={prefix_flag}{state}", status_code=303)
    resp.set_cookie(
        "sal_chat_login",
        encoded,
        max_age=600,
        httponly=True,
        secure=_is_https(request),
        samesite="lax",
        path="/",
    )
    return resp


@app.post("/api/auth/suite-finish")
def api_suite_finish(payload: SuiteFinishPayload, request: Request):
    raw_cookie = request.cookies.get("sal_chat_login") or ""
    login_data: Dict[str, Any] = {}
    if raw_cookie:
        try:
            login_data = json.loads(base64.urlsafe_b64decode(raw_cookie.encode()).decode())
        except Exception:
            login_data = {}

    now_ts = int(datetime.now(timezone.utc).timestamp())
    expected_state = login_data.get("state") or ""
    if not expected_state or int(login_data.get("until") or 0) < now_ts:
        raise HTTPException(401, "Bitte die Suite-Anmeldung erneut starten.")

    try:
        identity = verify_suite_ticket(payload.ticket)
    except httpx.RequestError:
        raise HTTPException(503, "SAL Suite ist derzeit nicht erreichbar. Bitte Anmeldung erneut starten.")
    except RuntimeError as exc:
        raise HTTPException(401, str(exc))

    if not hmac.compare_digest(expected_state, str(identity.get("state") or "")):
        raise HTTPException(401, "Suite-Status stimmt nicht überein.")

    subj = str(identity["id"])
    suite_name = str(identity.get("name") or f"user-{subj}")
    is_admin = bool(identity.get("admin") is True) or suite_name.strip().lower() == "sandro"
    link_hash = login_data.get("link_session") or ""

    stage = "database"
    started = time.monotonic()
    try:
        with get_db() as db:
            if not db.sqlite:
                db.execute("SET LOCAL statement_timeout = '8s'")
                db.execute("SET LOCAL lock_timeout = '3s'")
                db.execute("SELECT pg_advisory_xact_lock(hashtext(%s)::bigint)", ("sal-suite:" + subj,))
            existing = db.fetch_one("SELECT id FROM accounts WHERE suite_subject = %s", (subj,))
            acc_id = int(existing["id"]) if existing else None
    
            if link_hash:
                current_hash = hashlib.sha256((request.cookies.get("sal_chat") or "").encode()).hexdigest()
                sess = db.fetch_one("SELECT account_id FROM sessions WHERE token = %s", (link_hash,))
                if not sess or not hmac.compare_digest(link_hash, current_hash):
                    raise HTTPException(409, "Verknüpfung nicht möglich: Sitzung abgelaufen.")
                local_id = int(sess["account_id"])
                if acc_id and acc_id != local_id:
                    raise HTTPException(409, "Suite-Konto ist bereits mit einem anderen Chat-Konto verknüpft.")
                acc_id = local_id
    
            stage = "account"
            if acc_id:
                db.execute(
                    "UPDATE accounts SET suite_subject = %s, suite_name = %s WHERE id = %s",
                    (subj, suite_name, acc_id),
                )
            else:
                acc_id = int(
                    db.insert_id(
                        "INSERT INTO accounts(name, password_hash, suite_name, suite_subject, badges) VALUES (%s, '!', %s, %s, %s)",
                        (f"suite:{subj}", suite_name, subj, json.dumps(["SAL Suite"])),
                    )
                )
            challenge = login_data.get("native_challenge") or ""
            if challenge and not link_hash and re.fullmatch(r"[a-f0-9]{64}", challenge):
                db.execute("DELETE FROM sal_native_suite_grants WHERE expires < %s", (now_ts,))
                db.execute("INSERT INTO sal_native_suite_grants(challenge,account_id,is_admin,expires) VALUES (%s,%s,%s,%s) ON CONFLICT(challenge) DO NOTHING", (challenge, acc_id, is_admin, int(login_data["until"])))
            stage = "session"
            token, ttl = _issue_session(db, acc_id, is_admin, request, "native_pending" if challenge else "suite_web")
    except psycopg2.Error as exc:
        logging.getLogger("uvicorn.error").error("[SSO 0.25.4] stage=%s sqlstate=%s elapsed=%.2fs", stage, exc.pgcode, time.monotonic()-started)
        if exc.pgcode == "23505":
            raise HTTPException(409, "Kontokonflikt: Bitte bestehendes Chat-Konto prüfen.") from exc
        raise HTTPException(503, "Chat-Datenbank nicht verfügbar oder blockiert. Bitte erneut anmelden.") from exc
    logging.getLogger("uvicorn.error").info("[SSO 0.25.4] session committed in %.2fs", time.monotonic()-started)

    resp = JSONResponse({"ok": True, "native_return": bool(challenge and not link_hash and re.fullmatch(r"[a-f0-9]{64}", challenge))})
    resp.delete_cookie("sal_chat_login", path="/")
    _set_session_cookie(resp, request, token, ttl)
    return resp


class NativeSuiteRedeemPayload(BaseModel):
    verifier: str


@app.post("/api/auth/native-suite-redeem")
def native_suite_redeem(payload: NativeSuiteRedeemPayload, request: Request):
    if not re.fullmatch(r"[a-f0-9]{64}", payload.verifier):
        raise HTTPException(400, "Ungültige Anmeldung.")
    challenge = hashlib.sha256(payload.verifier.encode()).hexdigest()
    now = int(datetime.now(timezone.utc).timestamp())
    with get_db() as db:
        grant = db.fetch_one("UPDATE sal_native_suite_grants SET consumed = TRUE WHERE challenge = %s AND consumed = FALSE AND expires >= %s RETURNING account_id,is_admin", (challenge, now))
        if not grant:
            return JSONResponse({"ok": False}, headers={"Cache-Control": "no-store"})
        token, ttl = _issue_session(db, int(grant["account_id"]), bool(grant["is_admin"]), request, "native")
    resp = JSONResponse({"ok": True}, headers={"Cache-Control": "no-store"})
    _set_session_cookie(resp, request, token, ttl)
    return resp


def _verify_platform_sso_token(db: DBAdapter, token_str: str) -> Dict[str, Any]:
    if not token_str or "." not in token_str:
        raise HTTPException(401, "Ungültiges Plattform-Token.")
    b64_part, sig_part = token_str.rsplit(".", 1)
    cfg = load_settings(db)
    candidate_keys = [
        os.environ.get("SAL_MUSIC_API_KEY", ""),
        os.environ.get("SAL_CHAT_VIDEO_KEY", ""),
        os.environ.get("SAL_CHAT_SOCIAL_KEY", ""),
        os.environ.get("SAL_SESSION_SECRET", ""),
        cfg.get("platform_music_key", ""),
        cfg.get("platform_video_key", ""),
        cfg.get("platform_social_key", ""),
    ]
    valid = False
    for key in candidate_keys:
        key = (key or "").strip()
        if not key:
            continue
        expected = hmac.new(key.encode("utf-8"), b64_part.encode("utf-8"), hashlib.sha256).hexdigest()
        if hmac.compare_digest(expected, sig_part):
            valid = True
            break
    if not valid:
        raise HTTPException(401, "Plattform-Token Signatur ungültig.")
    try:
        padded = b64_part + "=" * (-len(b64_part) % 4)
        data = json.loads(base64.urlsafe_b64decode(padded.encode("ascii")).decode("utf-8"))
    except Exception:
        raise HTTPException(400, "Plattform-Token beschädigt.")
    if int(data.get("exp") or 0) < int(datetime.now(timezone.utc).timestamp()):
        raise HTTPException(401, "Plattform-Token abgelaufen.")
    return data


@app.get("/embed-sso")
def api_embed_sso(request: Request, token: str = Query(""), platform: str = Query(""), theme: str = Query("light")):
    """Automatic cross-platform SSO entry for embedded docks in SAL Videos, SAL Music, and SAL Social."""
    target_qs = urlencode({"embed": "1", "platform": platform, "theme": theme})
    if not token:
        return RedirectResponse(f"./?{target_qs}", status_code=303)

    with get_db() as db:
        try:
            claims = _verify_platform_sso_token(db, token)
        except HTTPException:
            if platform != 'music':
                return RedirectResponse(f"./?{target_qs}", status_code=303)
            raise HTTPException(401, "Chat-Anmeldung fehlgeschlagen. Bitte das Portalprofil erneut öffnen.")

        plat = str(claims.get("platform") or platform or "")
        subj = str(claims.get("suite_subject") or "").strip()
        username = re.sub(r"[^a-z0-9._-]", "", str(claims.get("username") or "").strip().lower())
        display_name = str(claims.get("display_name") or username or "Benutzer").strip()[:80]
        ext_id = int(claims.get("external_id") or 0)
        ext_name = str(claims.get("external_name") or display_name).strip()[:80]
        is_admin = bool(claims.get("is_admin")) or (bool(subj) and username == "sandro")

        acc_id: Optional[int] = None
        if subj and subj.isdigit():
            if not db.sqlite:
                db.execute("SELECT pg_advisory_xact_lock(hashtext(%s)::bigint)", ("sal-suite:" + subj,))
            row = db.fetch_one("SELECT id FROM accounts WHERE suite_subject = %s", (subj,))
            if row:
                acc_id = int(row["id"])
            else:
                acc_id = int(
                    db.insert_id(
                        "INSERT INTO accounts(name, password_hash, suite_name, suite_subject, badges) VALUES (%s, '!', %s, %s, %s)",
                        (f"suite:{subj}", display_name, subj, json.dumps(["SAL Suite"])),
                    )
                )
        else:
            login_key = username if (username and len(username) >= 3) else f"{plat}_{secrets.token_hex(4)}"
            row = db.fetch_one("SELECT id FROM accounts WHERE name = %s", (login_key,))
            if row:
                acc_id = int(row["id"])
            else:
                acc_id = int(
                    db.insert_id(
                        "INSERT INTO accounts(name, password_hash, suite_name, verified, badges) VALUES (%s, '!', %s, %s, %s)",
                        (login_key, display_name, True, json.dumps(["Benutzer"])),
                    )
                )

        # Resolve active platform channel/artist/fanpage if provided
        active_ident: Optional[int] = None
        badge_map = {"video": "Channel", "music": "Artist", "social": "Fanpage"}
        if plat in badge_map and ext_id > 0:
            label = plat == 'music' and claims.get('profile_kind') == 'label'
            ident_id = _ensure_external_account(db, 'music_label' if label else plat, ext_id, ext_name, 'Label' if label else badge_map[plat])
            if not db.fetch_one("SELECT 1 AS ok FROM chat_identity_access WHERE owner = %s AND identity = %s", (acc_id, ident_id)):
                db.execute("INSERT INTO chat_identity_access(owner, identity) VALUES (%s, %s)", (acc_id, ident_id))
            if ident_id != acc_id:
                active_ident = ident_id

        sess_token, ttl = _issue_session(db, acc_id, is_admin, request, plat if plat in ("video", "music", "social") else "unknown")
        if active_ident:
            digest = hashlib.sha256(sess_token.encode("utf-8")).hexdigest()
            db.execute("UPDATE sessions SET active_identity = %s WHERE token = %s", (active_ident, digest))

    resp = RedirectResponse(f"./?{target_qs}", status_code=303)
    _set_session_cookie(resp, request, sess_token, ttl)
    return resp


# ---------------------------------------------------------------------------
# Identities & Inline Profile Editing (Zero Reload)
# ---------------------------------------------------------------------------

@app.get("/api/security/sessions")
def security_sessions(request: Request):
    with get_db() as db:
        me = require_auth(request, db)
        digest = hashlib.sha256((request.cookies.get("sal_chat") or "").encode()).hexdigest()
        rows = db.fetch_all("""SELECT s.token, s.expires, d.platform, d.agent, d.created, d.crypto_version, d.crypto_seen
            FROM sessions s LEFT JOIN sal_session_details d ON d.token=s.token
            WHERE s.account_id=%s AND s.expires > %s ORDER BY s.expires DESC""", (int(me["owner_id"]), utc_now_iso()))
        return {"sessions": [{"session_id": hashlib.sha256(("session-id:"+r["token"]).encode()).hexdigest(), "current": r["token"] == digest, "platform": r.get("platform") or "unknown",
            "agent": r.get("agent") or "", "created": r.get("created"), "expires": str(r["expires"]),
            "crypto_version": r.get("crypto_version"), "crypto_seen": r.get("crypto_seen")} for r in rows]}

@app.post("/api/security/sessions/{session_id}/revoke")
def security_revoke_session(session_id: str, request: Request):
    with get_db() as db:
        me = require_auth(request, db)
        digest = hashlib.sha256((request.cookies.get("sal_chat") or "").encode()).hexdigest()
        rows = db.fetch_all("SELECT s.token FROM sessions s JOIN sal_session_details d ON d.token=s.token WHERE s.account_id=%s AND d.platform IN ('chat','suite_web','native','native_pending')", (int(me['owner_id']),))
        for r in rows:
            token = r['token']
            if hashlib.sha256(("session-id:"+token).encode()).hexdigest() == session_id and token != digest:
                db.execute("DELETE FROM sessions WHERE token=%s AND account_id=%s AND EXISTS (SELECT 1 FROM sal_session_details d WHERE d.token=sessions.token AND d.platform IN ('chat','suite_web','native','native_pending'))", (token,int(me['owner_id'])))
                return {"ok":True}
        raise HTTPException(403,"Sitzung nicht entfernbar.")

@app.post("/api/security/client-status")
def security_client_status(request: Request):
    with get_db() as db:
        require_auth(request, db)
        digest = hashlib.sha256((request.cookies.get("sal_chat") or "").encode()).hexdigest()
        db.execute("UPDATE sal_session_details SET crypto_version=%s, crypto_seen=%s WHERE token=%s",
                   ("5B4/6A" if request.headers.get("x-sal-crypto-client") == "5B4/6A" else "5B1 (legacy)", utc_now_iso(), digest))
        return {"ok": True}


@app.get("/api/identities")
def api_identities(request: Request):
    with get_db() as db:
        me = require_auth(request, db)
        profiles, errors = fetch_suite_identities(db, int(me["owner_id"]))
        for ident in profiles:
            iid = int(ident["id"])
            i_row = db.fetch_one("SELECT channel FROM accounts WHERE id = %s", (iid,))
            ch = json_loads(i_row.get("channel") if i_row else "{}", {})
            av, _ = _account_avatar_banner(db, iid, ch)
            ident["avatar"] = av
            ident["active"] = iid == int(me["id"])
        return {"profiles": profiles, "errors": errors}


@app.post("/api/identities/switch")
def api_identity_switch(payload: IdentitySwitchPayload, request: Request):
    token_raw = request.cookies.get("sal_chat") or ""
    digest = hashlib.sha256(token_raw.encode("utf-8")).hexdigest()
    with get_db() as db:
        me = require_auth(request, db)
        owner_id = int(me["owner_id"])
        target = int(payload.identity_id)
        if not identity_allowed(db, owner_id, target):
            raise HTTPException(403, "Profil nicht berechtigt.")
        active_val = None if target == owner_id else target
        db.execute("UPDATE sessions SET active_identity = %s WHERE token = %s", (active_val, digest))
    return {"ok": True, "active_id": target}


@app.get("/api/profile")
def api_get_profile(request: Request, account: Optional[int] = None, handle: Optional[str] = None):
    with get_db() as db:
        me = require_auth(request, db)
        if handle:
            row = db.fetch_one(
                """SELECT id, coalesce(suite_name, name) AS name, suite_subject, handle, bio, badges,
                          channel, external_platform, external_id, verified, notify
                   FROM accounts WHERE lower(handle) = lower(%s)""",
                (handle.lstrip("@"),),
            )
        else:
            target_id = int(account) if account else int(me["id"])
            row = db.fetch_one(
                """SELECT id, coalesce(suite_name, name) AS name, suite_subject, handle, bio, badges,
                          channel, external_platform, external_id, verified, notify
                   FROM accounts WHERE id = %s""",
                (target_id,),
            )
        if not row:
            raise HTTPException(404, "Profil nicht gefunden.")
        return _format_account(db, row)


@app.patch("/api/profile")
def api_update_profile(payload: ProfileUpdatePayload, request: Request):
    with get_db() as db:
        me = require_auth(request, db)
        me_id = int(me["id"])
        row = db.fetch_one(
            """SELECT id, coalesce(suite_name, name) AS cur_name, name AS raw_name, suite_name,
                      channel, handle, bio, notify, verified, phone, contact_email, email, former_names
               FROM accounts WHERE id = %s""",
            (me_id,),
        )
        if not row:
            raise HTTPException(404, "Konto nicht gefunden.")
        ch = json_loads(row.get("channel"), {})
        if not isinstance(ch, dict):
            ch = {}
        imported = ch.get("imported") if isinstance(ch.get("imported"), dict) else {}
        old_display_name = (ch.get("title") or "").strip() or (imported.get("title") or "").strip() or str(row["cur_name"])

        new_handle = row.get("handle")
        if payload.handle is not None:
            h = payload.handle.strip().lstrip("@").lower()
            if h and not re.fullmatch(r"[a-z0-9_][a-z0-9_.-]{2,31}", h):
                raise HTTPException(400, "@Name: 3–32 Zeichen (a-z, 0-9, _, ., -).")
            if h:
                clash = db.fetch_one("SELECT id FROM accounts WHERE lower(handle) = %s AND id <> %s", (h, me_id))
                if clash:
                    raise HTTPException(409, "Dieser @Name ist bereits vergeben.")
            new_handle = h or None

        new_bio = row.get("bio") or ""
        if payload.bio is not None:
            new_bio = payload.bio.strip()[:600]

        new_suite_name = row.get("suite_name")
        if payload.title is not None:
            t = payload.title.strip()
            if len(t) > 120:
                raise HTTPException(400, "Titel zu lang (max. 120 Zeichen).")
            ch["title"] = t
            if t:
                new_suite_name = t

        new_display_name = (ch.get("title") or "").strip() or (imported.get("title") or "").strip() or str(new_suite_name or row["raw_name"])
        former_list = json_loads(row.get("former_names"), [])
        if not isinstance(former_list, list):
            former_list = []
        former_list = [str(x).strip() for x in former_list if str(x).strip()]
        name_changed = bool(old_display_name and new_display_name and old_display_name != new_display_name)
        if name_changed:
            former_list = [old_display_name] + [x for x in former_list if x not in (old_display_name, new_display_name)]
            former_list = former_list[:5]

        new_phone = row.get("phone") or ""
        if payload.phone is not None:
            p_clean = re.sub(r"[^0-9+() \-./]", "", payload.phone.strip())[:40]
            new_phone = p_clean

        new_contact_email = row.get("contact_email") or ""
        if payload.contact_email is not None:
            em_clean = payload.contact_email.strip()[:160]
            if em_clean and ("@" not in em_clean or "." not in em_clean.split("@")[-1]):
                raise HTTPException(400, "Ungültige E-Mail-Adresse.")
            new_contact_email = em_clean

        if payload.links is not None:
            clean_links: List[str] = []
            for u in payload.links[:8]:
                u = u.strip()
                if not u:
                    continue
                if not u.startswith(("http://", "https://")) or len(u) > 1000:
                    raise HTTPException(400, f"Ungültige Website-Adresse: {u}")
                if u not in clean_links:
                    clean_links.append(u)
            ch["links"] = clean_links

        new_notify = bool(row.get("notify"))
        if payload.notify is not None:
            new_notify = bool(payload.notify)

        db.execute(
            """UPDATE accounts
               SET handle = %s, bio = %s, channel = %s, notify = %s,
                   suite_name = %s, phone = %s, contact_email = %s, former_names = %s
               WHERE id = %s""",
            (new_handle, new_bio, json.dumps(ch), new_notify, new_suite_name, new_phone or None, new_contact_email or None, json.dumps(former_list), me_id),
        )

        if name_changed:
            now_iso = utc_now_iso()
            notice_body = f"✏️ Profilname geändert: „{old_display_name}“ heißt jetzt „{new_display_name}“"
            peer_rows = db.fetch_all(
                """SELECT DISTINCT CASE WHEN sender = %s THEN recipient ELSE sender END AS peer_id
                   FROM messages
                   WHERE room_id IS NULL AND recipient IS NOT NULL AND (sender = %s OR recipient = %s)""",
                (me_id, me_id, me_id),
            )
            for pr in peer_rows:
                pid = int(pr["peer_id"] or 0)
                if pid > 0 and pid != me_id:
                    mid = db.insert_id(
                        """INSERT INTO messages(sender, recipient, body, sent_at, msg_type, source_platform, metadata)
                           VALUES (%s, %s, %s, %s, 'system', 'sal-chat', %s)""",
                        (me_id, pid, notice_body, now_iso, json.dumps({"kind": "rename", "old_name": old_display_name, "new_name": new_display_name})),
                    )
                    sys_row = db.fetch_one("SELECT * FROM messages WHERE id = %s", (mid,))
                    if sys_row:
                        hub.push_sync([me_id, pid], "message:new", {"scope_type": "direct", "peer_id": me_id, "message_id": int(mid)})

            all_acc_ids = [int(r["id"]) for r in db.fetch_all("SELECT id FROM accounts WHERE merged_into IS NULL", ())]
            hub.push_sync(
                all_acc_ids,
                "profile:updated",
                {
                    "account_id": me_id,
                    "name": new_display_name,
                    "old_name": old_display_name,
                    "former_name": former_list[0] if former_list else "",
                    "former_names": former_list,
                },
            )

        updated = db.fetch_one(
            """SELECT id, coalesce(suite_name, name) AS name, suite_subject, handle, bio, badges,
                      channel, external_platform, external_id, verified, notify,
                      phone, contact_email, email, former_names
               FROM accounts WHERE id = %s""",
            (me_id,),
        )
        return _format_account(db, updated, owner_id=int(me["owner_id"]), chat_admin=bool(me["chat_admin"]))


@app.get("/api/contact-links")
def api_contact_links(request: Request):
    with get_db() as db:
        me = require_auth(request, db)
        contacts = db.fetch_all("SELECT id, display_name, email, phone FROM chat_address_contacts WHERE owner_id = %s ORDER BY lower(display_name)", (me["id"],))
        accounts = db.fetch_all("SELECT id, email, contact_email, phone FROM accounts WHERE merged_into IS NULL")
        for c in contacts:
            c["account_ids"] = [a["id"] for a in accounts if matches(c, a)]
        return {"profile_id": me["id"], "contacts": contacts}


@app.post("/api/contact-links/invite")
def api_contact_invite(request: Request):
    with get_db() as db:
        me = require_auth(request, db)
        return {"code": invite_code(db, me["owner_id"])}


@app.get("/api/users/search")
def api_search_users(request: Request, q: str = Query("")):
    needle = (q or "").strip().lower()
    if not needle:
        return {"users": []}
    digits = re.sub(r"\D+", "", needle)
    if digits.startswith("00"):
        digits = digits[2:]
    elif digits.startswith("0") and len(digits) >= 6:
        digits = digits.lstrip("0")

    with get_db() as db:
        me = require_auth(request, db)
        me_id = int(me["id"])
        rows = db.fetch_all(
            """SELECT id, coalesce(suite_name, name) AS name, suite_subject, handle, bio, badges,
                      channel, external_platform, external_id, verified, notify,
                      phone, contact_email, email, former_names
               FROM accounts
               WHERE id <> %s AND merged_into IS NULL""",
            (me_id,),
        )
        matches: List[Dict[str, Any]] = []
        for r in rows:
            fmt = _format_account(db, r)
            hay_parts = [
                fmt["name"].lower(),
                (fmt["handle"] or "").lower(),
                (fmt["contact_email"] or "").lower(),
                (r.get("email") or "").lower(),
                *(fn.lower() for fn in fmt.get("former_names", [])),
            ]
            phone_digits = re.sub(r"\D+", "", fmt.get("phone") or "")
            matched = any(needle in hp for hp in hay_parts if hp)
            if not matched and len(digits) >= 4 and phone_digits:
                matched = digits in phone_digits or phone_digits.endswith(digits)
            if matched:
                matches.append(fmt)
        return {"users": matches[:40]}


@app.post("/api/profile/image")
def api_upload_profile_image(payload: ProfileImagePayload, request: Request):
    if payload.slot not in ("avatar", "banner"):
        raise HTTPException(400, "Ungültiger Bildslot.")
    with get_db() as db:
        me = require_auth(request, db)
        me_id = int(me["id"])
        if payload.remove:
            db.execute("DELETE FROM chat_images WHERE account_id = %s AND slot = %s", (me_id, payload.slot))
            return {"ok": True, "url": ""}

        b64 = payload.image.split(",")[-1].strip()
        try:
            raw = base64.b64decode(b64, validate=True)
        except Exception:
            raise HTTPException(400, "Ungültige Bilddaten.")
        if len(raw) > 2_500_000:
            raise HTTPException(400, "Bild darf maximal 2,5 MB groß sein.")

        mime = ""
        if raw.startswith(b"\x89PNG\r\n\x1a\n"):
            mime = "image/png"
        elif raw.startswith(b"\xff\xd8\xff"):
            mime = "image/jpeg"
        elif raw[:4] == b"RIFF" and raw[8:12] == b"WEBP":
            mime = "image/webp"
        if not mime:
            raise HTTPException(400, "Nur PNG, JPEG oder WebP erlaubt.")

        existing = db.fetch_one(
            "SELECT 1 AS ok FROM chat_images WHERE account_id = %s AND slot = %s",
            (me_id, payload.slot),
        )
        clean_b64 = base64.b64encode(raw).decode("ascii")
        if existing:
            db.execute(
                "UPDATE chat_images SET mime = %s, content = %s WHERE account_id = %s AND slot = %s",
                (mime, clean_b64, me_id, payload.slot),
            )
        else:
            db.execute(
                "INSERT INTO chat_images(account_id, slot, mime, content) VALUES (%s, %s, %s, %s)",
                (me_id, payload.slot, mime, clean_b64),
            )
        return {"ok": True, "url": f"./api/profile/picture/{me_id}?slot={payload.slot}&t={secrets.token_hex(4)}"}


@app.get("/api/profile/picture/{account_id}")
def api_profile_picture(account_id: int, slot: str = "avatar"):
    if slot not in ("avatar", "banner"):
        raise HTTPException(400)
    with get_db() as db:
        pic = db.fetch_one(
            "SELECT mime, content FROM chat_images WHERE account_id = %s AND slot = %s",
            (account_id, slot),
        )
        if not pic:
            raise HTTPException(404)
        raw = base64.b64decode(pic["content"])
        return Response(
            content=raw,
            media_type=pic["mime"],
            headers={"Cache-Control": "public, max-age=60", "X-Content-Type-Options": "nosniff"},
        )


@app.get("/api/profile/platform-choices")
def api_profile_platform_choices(request: Request, platform: str = Query(...)):
    if platform not in ("music", "video", "social"):
        raise HTTPException(400, "Unbekannte Plattform.")
    with get_db() as db:
        me = require_auth(request, db)
        owner_id = int(me["owner_id"])
        owner = db.fetch_one("SELECT suite_subject FROM accounts WHERE id = %s", (owner_id,))
        subject = owner.get("suite_subject") if owner else None
        choices: List[Dict[str, Any]] = []
        seen_ids: set[int] = set()

        if subject and str(subject).isdigit():
            path_map = {
                "music": (f"/api/agency/v1/social-profile/{subject}", "artists"),
                "video": (f"/internal/social-profile/{subject}", "channels"),
                "social": (f"/internal/social-profile/{subject}", "pages"),
            }
            path, field = path_map[platform]
            try:
                payload = platform_get(db, platform, path)
                for row in payload.get(field) or []:
                    rid = int(row.get("id") or 0)
                    if rid > 0 and rid not in seen_ids:
                        seen_ids.add(rid)
                        choices.append(
                            {
                                "id": rid,
                                "title": str(row.get("title") or row.get("name") or f"#{rid}"),
                                "platform": platform,
                            }
                        )
            except Exception:
                pass

        # Also include already-synced local external accounts accessible to this user
        local_rows = db.fetch_all(
            """SELECT a.id AS acc_id, a.external_id, coalesce(a.suite_name, a.name) AS title
               FROM accounts a
               LEFT JOIN chat_identity_access ia ON ia.identity = a.id
               WHERE a.external_platform = %s AND a.external_id IS NOT NULL
                 AND (ia.owner = %s OR %s = 1)""",
            (platform, owner_id, 1 if me["chat_admin"] else 0),
        )
        for lr in local_rows:
            eid = int(lr["external_id"])
            if eid not in seen_ids:
                seen_ids.add(eid)
                choices.append({"id": eid, "title": lr["title"], "platform": platform, "account_id": int(lr["acc_id"])})

        return {"platform": platform, "choices": choices}


@app.post("/api/profile/platform-link")
def api_profile_platform_link(payload: Dict[str, Any], request: Request):
    platform = str(payload.get("platform") or "")
    ext_id = int(payload.get("external_id") or 0)
    if platform not in ("music", "video", "social") or ext_id < 1:
        raise HTTPException(400, "Ungültige Plattform oder Profil-ID.")
    badge_map = {"music": "Artist", "video": "Channel", "social": "Fanpage"}
    with get_db() as db:
        me = require_auth(request, db)
        me_id = _canonical_id(db, int(me["id"]))
        row = db.fetch_one("SELECT channel, badges FROM accounts WHERE id = %s", (me_id,))
        ch = json_loads(row.get("channel") if row else "{}", {})
        if not isinstance(ch, dict):
            ch = {}
        links = dict(ch.get("platform_links") if isinstance(ch.get("platform_links"), dict) else {})
        links[platform] = ext_id
        ch["platform_links"] = links

        badges = list(json_loads(row.get("badges") if row else "[]", []) or [])
        if badge_map[platform] not in badges:
            badges.append(badge_map[platform])
        db.execute(
            "UPDATE accounts SET channel = %s, badges = %s WHERE id = %s",
            (json.dumps(ch), json.dumps(badges), me_id),
        )

        # Merge existing separate external account into this unified profile
        ext_acc = db.fetch_one(
            "SELECT id FROM accounts WHERE external_platform = %s AND external_id = %s AND id <> %s",
            (platform, ext_id, me_id),
        )
        if ext_acc:
            db.execute("UPDATE accounts SET merged_into = %s WHERE id = %s", (me_id, int(ext_acc["id"])))
        return {"ok": True, "platform_links": links, "badges": badges}


@app.post("/api/profile/platform-unlink")
def api_profile_platform_unlink(payload: Dict[str, Any], request: Request):
    platform = str(payload.get("platform") or "")
    if platform not in ("music", "video", "social"):
        raise HTTPException(400, "Ungültige Plattform.")
    with get_db() as db:
        me = require_auth(request, db)
        me_id = _canonical_id(db, int(me["id"]))
        row = db.fetch_one("SELECT channel FROM accounts WHERE id = %s", (me_id,))
        ch = json_loads(row.get("channel") if row else "{}", {})
        if not isinstance(ch, dict):
            ch = {}
        links = dict(ch.get("platform_links") if isinstance(ch.get("platform_links"), dict) else {})
        old_ext = links.pop(platform, None)
        ch["platform_links"] = links
        if ch.get("source") == platform:
            ch["source"] = ""
            ch["imported"] = {}
        db.execute("UPDATE accounts SET channel = %s WHERE id = %s", (json.dumps(ch), me_id))
        if old_ext:
            db.execute(
                "UPDATE accounts SET merged_into = NULL WHERE merged_into = %s AND external_platform = %s AND external_id = %s",
                (me_id, platform, int(old_ext)),
            )
        return {"ok": True, "platform_links": links}


@app.post("/api/profile/merge")
def api_profile_merge(payload: Dict[str, Any], request: Request):
    source_id = int(payload.get("source_account_id") or 0)
    unmerge = bool(payload.get("unmerge"))
    with get_db() as db:
        me = require_auth(request, db)
        me_id = _canonical_id(db, int(me["id"]))
        if source_id < 1 or source_id == me_id:
            raise HTTPException(400, "Ungültiges Profil zum Verknüpfen.")
        if unmerge:
            db.execute("UPDATE accounts SET merged_into = NULL WHERE id = %s AND merged_into = %s", (source_id, me_id))
            return {"ok": True}
        src = db.fetch_one("SELECT id, external_platform, external_id FROM accounts WHERE id = %s", (source_id,))
        if not src:
            raise HTTPException(404, "Profil nicht gefunden.")
        if not me["chat_admin"] and not identity_allowed(db, int(me["owner_id"]), source_id):
            raise HTTPException(403, "Keine Berechtigung für dieses Profil.")
        db.execute("UPDATE accounts SET merged_into = %s WHERE id = %s", (me_id, source_id))
        if src.get("external_platform") and src.get("external_id"):
            row = db.fetch_one("SELECT channel FROM accounts WHERE id = %s", (me_id,))
            ch = json_loads(row.get("channel") if row else "{}", {})
            if not isinstance(ch, dict):
                ch = {}
            links = dict(ch.get("platform_links") if isinstance(ch.get("platform_links"), dict) else {})
            links[str(src["external_platform"])] = int(src["external_id"])
            ch["platform_links"] = links
            db.execute("UPDATE accounts SET channel = %s WHERE id = %s", (json.dumps(ch), me_id))
        return {"ok": True}


@app.post("/api/profile/auto-merge")
def api_profile_auto_merge(request: Request):
    """Automatically merge duplicate Artist / Channel / Fanpage accounts sharing the same normalized name."""
    with get_db() as db:
        me = require_auth(request, db)
        owner_id = int(me["owner_id"])
        if me["chat_admin"]:
            rows = db.fetch_all(
                "SELECT id, coalesce(suite_name, name) AS display_name, external_platform, external_id FROM accounts WHERE merged_into IS NULL AND external_platform IS NOT NULL ORDER BY id ASC"
            )
        else:
            rows = db.fetch_all(
                """SELECT a.id, coalesce(a.suite_name, a.name) AS display_name, a.external_platform, a.external_id
                   FROM accounts a
                   JOIN chat_identity_access ia ON ia.identity = a.id
                   WHERE ia.owner = %s AND a.merged_into IS NULL AND a.external_platform IS NOT NULL
                   ORDER BY a.id ASC""",
                (owner_id,),
            )

        buckets: Dict[str, List[Dict[str, Any]]] = {}
        for r in rows:
            norm = re.sub(r"[^a-z0-9]+", "", str(r["display_name"] or "").lower())
            if norm:
                buckets.setdefault(norm, []).append(r)

        merged_count = 0
        for group in buckets.values():
            if len(group) < 2:
                continue
            # Prefer video channel or music artist as primary
            group.sort(key=lambda x: (0 if x["external_platform"] == "video" else 1 if x["external_platform"] == "music" else 2, int(x["id"])))
            primary = group[0]
            pid = int(primary["id"])
            p_row = db.fetch_one("SELECT channel FROM accounts WHERE id = %s", (pid,))
            ch = json_loads(p_row.get("channel") if p_row else "{}", {})
            if not isinstance(ch, dict):
                ch = {}
            links = dict(ch.get("platform_links") if isinstance(ch.get("platform_links"), dict) else {})
            if primary.get("external_platform") and primary.get("external_id"):
                links[str(primary["external_platform"])] = int(primary["external_id"])
            for dup in group[1:]:
                did = int(dup["id"])
                db.execute("UPDATE accounts SET merged_into = %s WHERE id = %s", (pid, did))
                if dup.get("external_platform") and dup.get("external_id"):
                    links[str(dup["external_platform"])] = int(dup["external_id"])
                merged_count += 1
            ch["platform_links"] = links
            db.execute("UPDATE accounts SET channel = %s WHERE id = %s", (json.dumps(ch), pid))

        return {"ok": True, "merged_count": merged_count}


@app.post("/api/profile/platform-sync")
def api_profile_platform_sync(payload: Dict[str, Any], request: Request):
    source = str(payload.get("source") or "")
    if source not in ("", "music", "video", "social"):
        raise HTTPException(400, "Ungültige Synchronisationsquelle.")
    with get_db() as db:
        me = require_auth(request, db)
        me_id = _canonical_id(db, int(me["id"]))
        row = db.fetch_one("SELECT channel, external_platform, external_id FROM accounts WHERE id = %s", (me_id,))
        ch = json_loads(row.get("channel") if row else "{}", {})
        if not isinstance(ch, dict):
            ch = {}
        links = dict(ch.get("platform_links") if isinstance(ch.get("platform_links"), dict) else {})
        if row and row.get("external_platform") and row.get("external_id"):
            links.setdefault(str(row["external_platform"]), int(row["external_id"]))

        imported: Dict[str, Any] = {}
        if source:
            ext_id = int(links.get(source) or 0)
            if not ext_id:
                raise HTTPException(400, f"Bitte zuerst ein {source}-Profil verknüpfen.")
            try:
                if source == "video":
                    src: Optional[Dict[str, Any]] = None
                    try:
                        src = platform_get(db, "video", f"/internal/public/channel-summary/{ext_id}", auth_required=False)
                    except Exception:
                        src = None
                    if not isinstance(src, dict):
                        owner_row = db.fetch_one("SELECT suite_subject FROM accounts WHERE id = %s", (int(me["owner_id"]),))
                        subj = str(owner_row.get("suite_subject") or "").strip() if owner_row else ""
                        if subj and subj.isdigit():
                            prof = platform_get(db, "video", f"/internal/social-profile/{subj}")
                            for ch_item in (prof.get("channels") or []) if isinstance(prof, dict) else []:
                                if int(ch_item.get("id") or 0) == ext_id:
                                    src = ch_item
                                    break
                    if not isinstance(src, dict):
                        raise HTTPException(404, f"SAL Videos Kanal #{ext_id} wurde nicht gefunden.")
                    video_base = (os.environ.get("SAL_VIDEO_PUBLIC_URL") or "https://videos.sal-sys.de").strip().rstrip("/")
                    imported["title"] = src.get("title") or src.get("name") or ""
                    if src.get("avatar") or src.get("avatar_url"):
                        imported["avatar"] = f"{video_base}/channels/{ext_id}/avatar"
                    if src.get("banner") or src.get("banner_url"):
                        imported["banner"] = f"{video_base}/channels/{ext_id}/banner"
                    if src.get("description"):
                        db.execute("UPDATE accounts SET bio = %s WHERE id = %s", (str(src["description"])[:600], me_id))
                elif source == "music":
                    src = platform_get(db, "music", f"/api/agency/v1/public-artists/{ext_id}")
                    if not isinstance(src, dict):
                        raise HTTPException(404, f"SAL Music Artist #{ext_id} wurde nicht gefunden.")
                    music_base = (os.environ.get("SAL_MUSIC_PUBLIC_URL") or "https://music.sal-sys.de").strip().rstrip("/")
                    imported["title"] = src.get("name") or ""
                    if src.get("links"):
                        imported["links"] = [u for u in src["links"] if isinstance(u, str) and u.startswith(("http://", "https://"))][:8]
                    if src.get("profile_image_filename"):
                        imported["avatar"] = f"{music_base}/media/{src['profile_image_filename']}"
                    if src.get("banner_image_filename"):
                        imported["banner"] = f"{music_base}/media/{src['banner_image_filename']}"
                    if src.get("about_text"):
                        db.execute("UPDATE accounts SET bio = %s WHERE id = %s", (str(src["about_text"])[:600], me_id))
                elif source == "social":
                    imported["title"] = me["name"]
            except HTTPException:
                raise
            except Exception as exc:
                raise HTTPException(502, f"Synchronisierung mit {source} fehlgeschlagen: {exc}")
        ch["source"] = source
        ch["imported"] = imported
        db.execute("UPDATE accounts SET channel = %s WHERE id = %s", (json.dumps(ch), me_id))
        return {"ok": True, "imported": imported}


@app.patch("/api/profile/ui-prefs")
def api_save_ui_prefs(payload: Dict[str, Any], request: Request):
    allowed_keys = {"theme", "font_scale", "sidebar_width", "density", "accent", "bubble_style", "chat_background", "bubble_color"}
    clean: Dict[str, Any] = {}
    for k, v in payload.items():
        if k in allowed_keys:
            if k == "chat_background" and v not in ("plain", "dots", "grid", "waves"):
                continue
            if k == "bubble_color" and v not in ("accent", "neutral"):
                continue
            clean[k] = v
    with get_db() as db:
        me = require_auth(request, db)
        owner_id = int(me["owner_id"])
        row = db.fetch_one("SELECT channel FROM accounts WHERE id = %s", (owner_id,))
        ch = json_loads(row.get("channel") if row else "{}", {})
        if not isinstance(ch, dict):
            ch = {}
        prefs = dict(ch.get("ui_prefs") if isinstance(ch.get("ui_prefs"), dict) else {})
        prefs.update(clean)
        ch["ui_prefs"] = prefs
        db.execute("UPDATE accounts SET channel = %s WHERE id = %s", (json.dumps(ch), owner_id))
        return {"ok": True, "ui_prefs": prefs}


# ---------------------------------------------------------------------------
# Favorites & Spaces (Folders) — 100% AJAX Inline CRUD
# ---------------------------------------------------------------------------

@app.post("/api/favorites/toggle")
def api_toggle_favorite(payload: FavoriteTogglePayload, request: Request):
    if payload.target_type not in ("direct", "room"):
        raise HTTPException(400, "Ungültiger Favoritentyp.")
    with get_db() as db:
        me = require_auth(request, db)
        me_id = int(me["id"])
        existing = db.fetch_one(
            "SELECT 1 AS ok FROM chat_favorites WHERE owner_id = %s AND target_type = %s AND target_id = %s",
            (me_id, payload.target_type, int(payload.target_id)),
        )
        if existing:
            db.execute(
                "DELETE FROM chat_favorites WHERE owner_id = %s AND target_type = %s AND target_id = %s",
                (me_id, payload.target_type, int(payload.target_id)),
            )
            return {"ok": True, "is_favorite": False}
        db.execute(
            "INSERT INTO chat_favorites(owner_id, target_type, target_id, created_at) VALUES (%s, %s, %s, %s)",
            (me_id, payload.target_type, int(payload.target_id), utc_now_iso()),
        )
        return {"ok": True, "is_favorite": True}


@app.post("/api/spaces")
def api_create_space(payload: SpaceCreatePayload, request: Request):
    name = payload.name.strip()
    if not name or len(name) > 60:
        raise HTTPException(400, "Ordnername fehlt oder ist zu lang.")
    with get_db() as db:
        me = require_auth(request, db)
        me_id = int(me["id"])
        dup = db.fetch_one("SELECT 1 AS ok FROM chat_spaces WHERE owner = %s AND lower(name) = lower(%s)", (me_id, name))
        if dup:
            raise HTTPException(409, "Ordner existiert bereits.")
        sid = int(db.insert_id("INSERT INTO chat_spaces(owner, name) VALUES (%s, %s)", (me_id, name)))
        return {"id": sid, "name": name, "peers": [], "rooms": []}


@app.patch("/api/spaces/{space_id}")
def api_update_space(space_id: int, payload: SpaceUpdatePayload, request: Request):
    with get_db() as db:
        me = require_auth(request, db)
        me_id = int(me["id"])
        sp = db.fetch_one("SELECT * FROM chat_spaces WHERE id = %s AND owner = %s", (space_id, me_id))
        if not sp:
            raise HTTPException(404, "Ordner nicht gefunden.")
        if payload.name is not None:
            nm = payload.name.strip()
            if not nm or len(nm) > 60:
                raise HTTPException(400, "Ordnername ungültig.")
            db.execute("UPDATE chat_spaces SET name = %s WHERE id = %s", (nm, space_id))
        if payload.peers is not None:
            db.execute("DELETE FROM chat_space_members WHERE space_id = %s", (space_id,))
            for pid in sorted(set(int(x) for x in payload.peers if int(x) != me_id)):
                if db.fetch_one("SELECT 1 AS ok FROM accounts WHERE id = %s", (pid,)):
                    db.execute("INSERT INTO chat_space_members(space_id, peer) VALUES (%s, %s)", (space_id, pid))
        if payload.rooms is not None:
            db.execute("DELETE FROM chat_space_rooms WHERE space_id = %s", (space_id,))
            for rid in sorted(set(int(x) for x in payload.rooms)):
                if db.fetch_one("SELECT 1 AS ok FROM chat_room_members WHERE room_id = %s AND account_id = %s", (rid, me_id)):
                    db.execute("INSERT INTO chat_space_rooms(space_id, room_id) VALUES (%s, %s)", (space_id, rid))
        return {"spaces": _list_spaces(db, me_id)}


@app.delete("/api/spaces/{space_id}")
def api_delete_space(space_id: int, request: Request):
    with get_db() as db:
        me = require_auth(request, db)
        me_id = int(me["id"])
        db.execute("DELETE FROM chat_spaces WHERE id = %s AND owner = %s", (space_id, me_id))
        return {"ok": True}


# ---------------------------------------------------------------------------
# Group Chats (chat_rooms) — Creation, Inline Edit & Member Management
# ---------------------------------------------------------------------------

@app.post("/api/rooms")
def api_create_room(payload: RoomCreatePayload, request: Request):
    name = payload.name.strip()
    if not name or len(name) > 80:
        raise HTTPException(400, "Gruppenname erforderlich (max. 80 Zeichen).")
    desc = payload.description.strip()[:400]
    with get_db() as db:
        me = require_auth(request, db)
        me_id = int(me["id"])
        now_iso = utc_now_iso()
        rid = int(
            db.insert_id(
                """INSERT INTO chat_rooms(name, description, creator_id, created_at, updated_at)
                   VALUES (%s, %s, %s, %s, %s)""",
                (name, desc, me_id, now_iso, now_iso),
            )
        )
        db.execute(
            "INSERT INTO chat_room_members(room_id, account_id, role, joined_at) VALUES (%s, %s, 'admin', %s)",
            (rid, me_id, now_iso),
        )
        member_ids = {me_id}
        for mid in payload.member_ids:
            mid_int = int(mid)
            if mid_int != me_id and db.fetch_one("SELECT 1 AS ok FROM accounts WHERE id = %s", (mid_int,)):
                db.execute(
                    "INSERT INTO chat_room_members(room_id, account_id, role, joined_at) VALUES (%s, %s, 'member', %s)",
                    (rid, mid_int, now_iso),
                )
                member_ids.add(mid_int)

        room_row = db.fetch_one("SELECT * FROM chat_rooms WHERE id = %s", (rid,))
        formatted = _format_room(db, room_row, me_id, set())
        hub.push_sync(member_ids, "room:update", {"room_id": rid})
        return formatted


@app.get("/api/rooms/{room_id}")
def api_get_room(room_id: int, request: Request):
    with get_db() as db:
        me = require_auth(request, db)
        me_id = int(me["id"])
        mem = db.fetch_one("SELECT 1 AS ok FROM chat_room_members WHERE room_id = %s AND account_id = %s", (room_id, me_id))
        if not mem:
            raise HTTPException(403, "Kein Mitglied dieser Gruppe.")
        room_row = db.fetch_one("SELECT * FROM chat_rooms WHERE id = %s", (room_id,))
        if not room_row:
            raise HTTPException(404, "Gruppe nicht gefunden.")
        favs = {
            int(r["target_id"])
            for r in db.fetch_all("SELECT target_id FROM chat_favorites WHERE owner_id = %s AND target_type = 'room'", (me_id,))
        }
        return _format_room(db, room_row, me_id, favs)


@app.patch("/api/rooms/{room_id}")
def api_update_room(room_id: int, payload: RoomUpdatePayload, request: Request):
    with get_db() as db:
        me = require_auth(request, db)
        me_id = int(me["id"])
        mem = db.fetch_one(
            "SELECT role FROM chat_room_members WHERE room_id = %s AND account_id = %s",
            (room_id, me_id),
        )
        if not mem:
            raise HTTPException(403, "Kein Mitglied dieser Gruppe.")
        room_row = db.fetch_one("SELECT * FROM chat_rooms WHERE id = %s", (room_id,))
        if not room_row:
            raise HTTPException(404, "Gruppe nicht gefunden.")

        new_name = room_row["name"]
        if payload.name is not None:
            nm = payload.name.strip()
            if not nm or len(nm) > 80:
                raise HTTPException(400, "Gruppenname ungültig.")
            new_name = nm

        new_desc = room_row.get("description") or ""
        if payload.description is not None:
            new_desc = payload.description.strip()[:400]

        av_mime = room_row.get("avatar_mime")
        av_content = room_row.get("avatar_content")
        if payload.remove_avatar:
            av_mime, av_content = None, None
        elif payload.avatar_image:
            b64 = payload.avatar_image.split(",")[-1].strip()
            raw = base64.b64decode(b64)
            if len(raw) > 2_000_000:
                raise HTTPException(400, "Bild max. 2 MB.")
            if raw.startswith(b"\x89PNG\r\n\x1a\n"):
                av_mime = "image/png"
            elif raw.startswith(b"\xff\xd8\xff"):
                av_mime = "image/jpeg"
            elif raw[:4] == b"RIFF" and raw[8:12] == b"WEBP":
                av_mime = "image/webp"
            else:
                raise HTTPException(400, "Nur PNG, JPEG oder WebP.")
            av_content = base64.b64encode(raw).decode("ascii")

        now_iso = utc_now_iso()
        db.execute(
            """UPDATE chat_rooms
               SET name = %s, description = %s, avatar_mime = %s, avatar_content = %s, updated_at = %s
               WHERE id = %s""",
            (new_name, new_desc, av_mime, av_content, now_iso, room_id),
        )
        updated = db.fetch_one("SELECT * FROM chat_rooms WHERE id = %s", (room_id,))
        member_ids = [
            int(r["account_id"])
            for r in db.fetch_all("SELECT account_id FROM chat_room_members WHERE room_id = %s", (room_id,))
        ]
        hub.push_sync(member_ids, "room:update", {"room_id": room_id})
        favs = {
            int(r["target_id"])
            for r in db.fetch_all("SELECT target_id FROM chat_favorites WHERE owner_id = %s AND target_type = 'room'", (me_id,))
        }
        return _format_room(db, updated, me_id, favs)


@app.get("/api/rooms/{room_id}/avatar")
def api_room_avatar(room_id: int):
    with get_db() as db:
        r = db.fetch_one("SELECT avatar_mime, avatar_content FROM chat_rooms WHERE id = %s", (room_id,))
        if not r or not r.get("avatar_content"):
            raise HTTPException(404)
        return Response(
            content=base64.b64decode(r["avatar_content"]),
            media_type=r["avatar_mime"] or "image/png",
            headers={"Cache-Control": "public, max-age=60"},
        )


@app.post("/api/rooms/{room_id}/members")
def api_add_room_members(room_id: int, payload: RoomMembersAddPayload, request: Request):
    with get_db() as db:
        me = require_auth(request, db)
        me_id = int(me["id"])
        db.fetch_one("SELECT id FROM chat_rooms WHERE id=%s FOR UPDATE", (room_id,))
        mem = db.fetch_one("SELECT role FROM chat_room_members WHERE room_id = %s AND account_id = %s", (room_id, me_id))
        if not mem:
            raise HTTPException(403, "Kein Zugriff auf diese Gruppe.")
        now_iso = utc_now_iso()
        for aid in payload.account_ids:
            aid_int = int(aid)
            if not db.fetch_one("SELECT 1 AS ok FROM accounts WHERE id = %s", (aid_int,)):
                continue
            exists = db.fetch_one(
                "SELECT 1 AS ok FROM chat_room_members WHERE room_id = %s AND account_id = %s",
                (room_id, aid_int),
            )
            if not exists:
                db.execute(
                    "INSERT INTO chat_room_members(room_id, account_id, role, joined_at) VALUES (%s, %s, 'member', %s)",
                    (room_id, aid_int, now_iso),
                )
        member_ids = [
            int(r["account_id"])
            for r in db.fetch_all("SELECT account_id FROM chat_room_members WHERE room_id = %s", (room_id,))
        ]
        hub.push_sync(member_ids, "room:update", {"room_id": room_id})
        room_row = db.fetch_one("SELECT * FROM chat_rooms WHERE id = %s", (room_id,))
        return _format_room(db, room_row, me_id, set())


@app.delete("/api/rooms/{room_id}/members/{member_id}")
def api_remove_room_member(room_id: int, member_id: int, request: Request):
    with get_db() as db:
        me = require_auth(request, db)
        me_id = int(me["id"])
        db.fetch_one("SELECT id FROM chat_rooms WHERE id=%s FOR UPDATE", (room_id,))
        my_mem = db.fetch_one(
            "SELECT role FROM chat_room_members WHERE room_id = %s AND account_id = %s",
            (room_id, me_id),
        )
        if not my_mem:
            raise HTTPException(403, "Kein Mitglied.")
        if member_id != me_id and my_mem["role"] != "admin" and not me["chat_admin"]:
            raise HTTPException(403, "Nur Gruppen-Admins können Mitglieder entfernen.")
        all_before = [
            int(r["account_id"])
            for r in db.fetch_all("SELECT account_id FROM chat_room_members WHERE room_id = %s", (room_id,))
        ]
        db.execute("DELETE FROM chat_room_members WHERE room_id = %s AND account_id = %s", (room_id, member_id))
        remaining = db.fetch_all("SELECT account_id FROM chat_room_members WHERE room_id = %s", (room_id,))
        if not remaining:
            db.execute("DELETE FROM chat_rooms WHERE id = %s", (room_id,))
        hub.push_sync(all_before, "room:update", {"room_id": room_id})
        return {"ok": True}


_LINK_PREVIEW_CACHE: Dict[str, tuple[float, Dict[str, str]]] = {}


def _extract_meta(html_text: str, prop: str) -> str:
    import html as _html
    patterns = [
        rf'<meta[^>]+(?:property|name)=["\']{re.escape(prop)}["\'][^>]+content=["\']([^"\']+)["\']',
        rf'<meta[^>]+content=["\']([^"\']+)["\'][^>]+(?:property|name)=["\']{re.escape(prop)}["\']',
    ]
    for pat in patterns:
        m = re.search(pat, html_text, re.IGNORECASE)
        if m:
            return _html.unescape(m.group(1)).strip()
    return ""


@app.get("/api/link-preview")
def api_link_preview(request: Request, url: str = Query(...)):
    import ipaddress
    import socket
    from urllib.parse import urljoin, urlsplit
    import httpx

    with get_db() as db:
        require_auth(request, db)

    raw_url = (url or "").strip()
    parts = urlsplit(raw_url)
    if parts.scheme not in ("http", "https") or not parts.netloc:
        raise HTTPException(400, "Ungültige URL.")

    host = (parts.hostname or "").lower()
    if host in ("localhost", "127.0.0.1", "::1") or host.endswith(".local"):
        raise HTTPException(400, "Lokale URL nicht erlaubt.")
    try:
        ip = ipaddress.ip_address(socket.gethostbyname(host))
        if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved or ip.is_multicast:
            raise HTTPException(400, "Private IP nicht erlaubt.")
    except HTTPException:
        raise
    except Exception:
        pass

    now = datetime.now(timezone.utc).timestamp()
    cached = _LINK_PREVIEW_CACHE.get(raw_url)
    if cached and (now - cached[0]) < 1800:
        return cached[1]

    out = {"url": raw_url, "domain": host, "title": "", "description": "", "image": ""}
    try:
        with httpx.Client(follow_redirects=True, timeout=4.0, headers={"User-Agent": "SALChatBot/1.0 (+https://chat.sal-sys.de)"}) as client:
            r = client.get(raw_url)
            if r.status_code == 200 and "text/html" in (r.headers.get("content-type") or "").lower():
                snippet = r.text[:200000]
                title = _extract_meta(snippet, "og:title") or _extract_meta(snippet, "twitter:title")
                if not title:
                    import html as _html
                    tm = re.search(r"<title[^>]*>([^<]+)</title>", snippet, re.IGNORECASE)
                    if tm:
                        title = _html.unescape(tm.group(1)).strip()
                desc = _extract_meta(snippet, "og:description") or _extract_meta(snippet, "description") or _extract_meta(snippet, "twitter:description")
                img = _extract_meta(snippet, "og:image") or _extract_meta(snippet, "twitter:image")
                if img:
                    img = urljoin(str(r.url), img)
                    if not img.startswith(("http://", "https://")):
                        img = ""
                out["title"] = title[:160]
                out["description"] = desc[:260]
                out["image"] = img[:600]
                out["domain"] = (urlsplit(str(r.url)).hostname or host).lower()
    except Exception:
        pass

    if len(_LINK_PREVIEW_CACHE) > 400:
        _LINK_PREVIEW_CACHE.clear()
    _LINK_PREVIEW_CACHE[raw_url] = (now, out)
    return out


# ---------------------------------------------------------------------------
# Messages, Inline Editing, Deleting, Reactions & Attachments
# ---------------------------------------------------------------------------

@app.get("/api/messages")
def api_get_messages(
    request: Request,
    scope: str = "direct",
    target_id: int = Query(0),
    thread_id: Optional[int] = None,
    before: int = Query(0, ge=0),
    mark_read: bool = True,
    pinned_only: bool = False,
):
    with get_db() as db:
        me = require_auth(request, db)
        me_id = int(me["id"])
        before_clause = "AND id < %s" if before > 0 else ""
        if pinned_only:
            mark_read = False
            before_clause += " AND deleted_at IS NULL AND id IN (SELECT message_id FROM sal_message_pins)"

        if thread_id:
            tr = db.fetch_one("SELECT * FROM chat_conv_threads WHERE id = %s", (thread_id,))
            if not tr:
                raise HTTPException(404, "Thread nicht gefunden.")
            if tr.get("room_id"):
                if not db.fetch_one(
                    "SELECT 1 AS ok FROM chat_room_members WHERE room_id = %s AND account_id = %s",
                    (tr["room_id"], me_id),
                ):
                    raise HTTPException(403)
            elif me_id not in (int(tr["peer_a"]), int(tr["peer_b"])):
                raise HTTPException(403)
            params: List[Any] = [thread_id]
            if before > 0:
                params.append(before)
            rows = db.fetch_all(
                f"SELECT * FROM messages WHERE thread_id = %s {before_clause} ORDER BY id DESC LIMIT 100",
                params,
            )
            rows.reverse()
            root_msg = None
            if tr.get("root_message_id"):
                rm = db.fetch_one("SELECT * FROM messages WHERE id = %s", (tr["root_message_id"],))
                if rm:
                    root_msg = _enrich_messages(db, [rm], me_id)[0]
            return {"thread": tr, "root_message": root_msg, "messages": _enrich_messages(db, rows, me_id)}

        if scope == "room":
            mem = db.fetch_one(
                "SELECT 1 AS ok FROM chat_room_members WHERE room_id = %s AND account_id = %s",
                (target_id, me_id),
            )
            if not mem:
                raise HTTPException(403, "Kein Zugriff auf diese Gruppe.")
            params = [target_id]
            if before > 0:
                params.append(before)
            rows = db.fetch_all(
                f"SELECT * FROM messages WHERE room_id = %s AND thread_id IS NULL {before_clause} ORDER BY id DESC LIMIT 100",
                params,
            )
            rows.reverse()
            if rows and before == 0 and mark_read:
                max_id = max(int(r["id"]) for r in rows)
                db.execute(
                    "UPDATE chat_room_members SET last_read_id = %s WHERE room_id = %s AND account_id = %s AND last_read_id < %s",
                    (max_id, target_id, me_id, max_id),
                )
            return {"messages": _enrich_messages(db, rows, me_id), "has_more": len(rows) == 100}

        # Direct 1:1 chat (cluster-aware across all linked platform profiles!)
        peer_root = _canonical_id(db, target_id)
        peer = db.fetch_one("SELECT id FROM accounts WHERE id = %s", (peer_root,))
        if not peer:
            raise HTTPException(404, "Kontakt nicht gefunden.")
        my_cluster = _cluster_ids(db, me_id)
        peer_cluster = _cluster_ids(db, peer_root)
        my_ph = ",".join(["%s"] * len(my_cluster))
        peer_ph = ",".join(["%s"] * len(peer_cluster))
        params = [*my_cluster, *peer_cluster, *peer_cluster, *my_cluster]
        if before > 0:
            params.append(before)
        rows = db.fetch_all(
            f"""SELECT * FROM messages
                WHERE room_id IS NULL AND thread_id IS NULL
                  AND ((sender IN ({my_ph}) AND recipient IN ({peer_ph}))
                    OR (sender IN ({peer_ph}) AND recipient IN ({my_ph})))
                  {before_clause}
                ORDER BY id DESC LIMIT 100""",
            params,
        )
        rows.reverse()
        if before == 0 and mark_read:
            now_iso = utc_now_iso()
            unread_ids = [int(r["id"]) for r in rows if not r.get("read_at") and int(r["sender"]) in peer_cluster and int(r["recipient"]) in my_cluster]
            if unread_ids:
                read_ph = ",".join(["%s"] * len(unread_ids))
                db.execute(f"UPDATE messages SET read_at = %s WHERE id IN ({read_ph}) AND read_at IS NULL", [now_iso, *unread_ids])
                db.commit()
                for row in rows:
                    if int(row["id"]) in unread_ids:
                        row["read_at"] = now_iso
                hub.push_sync(peer_cluster, "message:read", {"message_ids": unread_ids, "read_at": now_iso})
        return {"messages": _enrich_messages(db, rows, me_id), "has_more": len(rows) == 100}


@app.get("/api/chat-presence/{target_id}")
def api_chat_presence(target_id: int, request: Request):
    with get_db() as db:
        require_auth(request, db)
        ids = _cluster_ids(db, target_id)
        ph = ",".join(["%s"] * len(ids))
        rows = db.fetch_all(f"SELECT id,last_seen FROM accounts WHERE id IN ({ph})", ids)
        if not rows:
            raise HTTPException(404)
        seen = max((str(x["last_seen"]) for x in rows if x.get("last_seen")), default=None)
        return {"online": any(hub.is_online(int(x["id"])) for x in rows), "last_seen": seen}


@app.put("/api/messages/{message_id}/pin")
def api_pin_message(message_id: int, request: Request, pinned: bool = True):
    with get_db() as db:
        me = require_auth(request, db)
        me_id = int(me["id"])
        msg = db.fetch_one("SELECT * FROM messages WHERE id = %s AND deleted_at IS NULL AND thread_id IS NULL", (message_id,))
        if not msg:
            raise HTTPException(404, "Nachricht nicht gefunden.")
        if msg.get("room_id"):
            members = db.fetch_all("SELECT account_id FROM chat_room_members WHERE room_id = %s", (msg["room_id"],))
            targets = [int(x["account_id"]) for x in members]
            if me_id not in targets:
                raise HTTPException(403)
        else:
            targets = list(set(_cluster_ids(db, int(msg["sender"])) + _cluster_ids(db, int(msg["recipient"]))))
            if me_id not in targets:
                raise HTTPException(403)
        if pinned:
            db.execute("INSERT INTO sal_message_pins(message_id, account_id, pinned_at) VALUES (%s,%s,%s) ON CONFLICT(message_id) DO NOTHING", (message_id, me_id, utc_now_iso()))
        else:
            db.execute("DELETE FROM sal_message_pins WHERE message_id = %s", (message_id,))
        db.commit()
        hub.push_sync(targets, "message:pin", {"message_id": message_id, "pinned": pinned})
        return {"ok": True, "pinned": pinned}


@app.get("/api/crypto/preview")
def api_crypto_preview(request: Request, message_id: int = Query(..., gt=0)):
    # Read-only: never update read receipts when displaying a sidebar preview.
    with get_db() as db:
        me = require_auth(request, db)
        me_id = int(me["id"])
        row = db.fetch_one("SELECT * FROM messages WHERE id = %s AND thread_id IS NULL AND deleted_at IS NULL AND ((room_id IS NULL AND (sender = %s OR recipient = %s)) OR room_id IN (SELECT room_id FROM chat_room_members WHERE account_id = %s))", (message_id, me_id, me_id, me_id))
        if not row or not str(row.get("body") or "").startswith(("SALENC2:", "SALENC3:")):
            raise HTTPException(404, "Vorschau nicht verfügbar.")
        return {"message": _enrich_messages(db, [row], me_id)[0]}


@app.post("/api/messages")
def api_send_message(payload: SendMessagePayload, request: Request, background_tasks: BackgroundTasks):
    body = payload.body.strip()
    if not body and not payload.attachment:
        raise HTTPException(400, "Nachricht darf nicht leer sein.")
    if len(body) > (2000000 if body.startswith("SALENC3:") else 120000 if body.startswith("SALENC2:") else 16000):
        raise HTTPException(400, "Nachricht ist zu lang.")

    with get_db() as db:
        me = require_auth(request, db)
        me_id = int(me["id"])
        if not _can_owner_send(db, int(me["owner_id"])):
            raise HTTPException(403, "Deine Benutzergruppe hat nur Leserechte.")

        now_iso = utc_now_iso()
        room_id: Optional[int] = None
        recipient_id: Optional[int] = None
        targets: List[int] = []

        if payload.scope == "room":
            room_id = int(payload.target_id)
            db.fetch_one("SELECT id FROM chat_rooms WHERE id=%s FOR UPDATE", (room_id,))
            mem = db.fetch_one(
                "SELECT 1 AS ok FROM chat_room_members WHERE room_id = %s AND account_id = %s",
                (room_id, me_id),
            )
            if not mem:
                raise HTTPException(403, "Kein Mitglied dieser Gruppe.")
            targets = [
                int(r["account_id"])
                for r in db.fetch_all("SELECT account_id FROM chat_room_members WHERE room_id = %s", (room_id,))
            ]
            if body.startswith("SALENC3:"):
                if (payload.attachment and payload.attachment.mime != "application/x-sal-encrypted") or payload.thread_id or payload.parent_id or payload.msg_type != "text":
                    raise HTTPException(400, "Phase 3B unterstützt nur Gruppentext.")
                validate_room_envelope(db, body, me_id, room_id)
            elif body.startswith("SALENC2:") or (not payload.attachment and payload.msg_type == "text" and not payload.thread_id):
                raise HTTPException(409, "Gruppentext benötigt Phase 3B.")
        else:
            if body.startswith("SALENC3:"):
                raise HTTPException(400, "Gruppennachricht im Einzelchat.")
            recipient_id = _canonical_id(db, int(payload.target_id))
            if recipient_id == me_id or not db.fetch_one("SELECT 1 AS ok FROM accounts WHERE id = %s", (recipient_id,)):
                raise HTTPException(404, "Empfänger nicht gefunden.")
            if body.startswith("SALENC2:") and ((payload.attachment and payload.attachment.mime != "application/x-sal-encrypted") or payload.thread_id or payload.parent_id or payload.msg_type != "text"):
                raise HTTPException(400, "Phase 2 unterstützt nur direkte Textnachrichten.")
            if not body.startswith("SALENC2:") and not payload.attachment and payload.msg_type == "text" and not payload.thread_id:
                raise HTTPException(409, "Direkttext benötigt den Phase-2-Client.")
            if body.startswith("SALENC2:"):
                validate_direct_envelope(db, body, me_id, recipient_id)
            targets = list(set(_cluster_ids(db, me_id) + _cluster_ids(db, recipient_id)))
            # Include Suite owners of linked identities so WS pushes arrive even across switched profiles
            for tid in list(targets):
                for own in db.fetch_all("SELECT owner FROM chat_identity_access WHERE identity = %s", (tid,)):
                    targets.append(int(own["owner"]))

        attachment_id: Optional[int] = None
        msg_type = payload.msg_type or "text"
        if payload.attachment:
            if payload.attachment.mime != "application/x-sal-encrypted" or not body.startswith("SALENC3:" if room_id else "SALENC2:") or payload.attachment.filename != "encrypted.sal":
                raise HTTPException(409, "Dateianhänge benötigen Phase 4.")
            if payload.attachment.upload_id:
                if payload.attachment.content_b64 or payload.parent_id or payload.thread_id or payload.msg_type != "text":
                    raise HTTPException(400, "Ungültiger großer Anhang.")
                uid = payload.attachment.upload_id
                staged = large_owned(db, uid, me_id, True)
                size = int(staged["plain_size"])
                if db.fetch_val("SELECT COUNT(*) FROM sal_large_chunks WHERE upload_id=%s", (uid,)) != large_count(size):
                    raise HTTPException(409, "Upload unvollständig.")
                attachment_id = int(db.insert_id("INSERT INTO chat_attachments(uploader_id,filename,mime,size_bytes,content,created_at) VALUES (%s,%s,%s,%s,%s,%s)", (me_id,"encrypted.sal","application/x-sal-encrypted",size,"",now_iso)))
                db.execute("INSERT INTO sal_large_committed(upload_id,attachment_id) VALUES (%s,%s)", (uid,attachment_id))
                msg_type = "file"
            else:
                b64 = payload.attachment.content_b64.split(",")[-1].strip()
                try:
                    raw_bytes = base64.b64decode(b64, validate=True)
                except Exception:
                    raise HTTPException(400, "Ungültiger Dateianhang.")
                if len(raw_bytes) > 8_000_016:
                    raise HTTPException(413, "Anhang maximal 8 MB.")
                mime = payload.attachment.mime.strip() or "application/octet-stream"
                fname = re.sub(r"[^\w.\- ()]", "_", payload.attachment.filename.strip())[:160] or "datei"
                attachment_id = int(
                    db.insert_id(
                        """INSERT INTO chat_attachments(uploader_id, filename, mime, size_bytes, content, created_at)
                           VALUES (%s, %s, %s, %s, %s, %s)""",
                        (me_id, fname, mime, len(raw_bytes), base64.b64encode(raw_bytes).decode("ascii"), now_iso),
                    )
                )
                if mime.startswith("image/"):
                    msg_type = "image"
                elif mime.startswith("audio/"):
                    msg_type = "audio"
                else:
                    msg_type = "file"
                if not body:
                    body = f"📎 {fname}"

        msg_id = int(
            db.insert_id(
                """INSERT INTO messages(sender, recipient, room_id, parent_id, thread_id, body, sent_at, msg_type, attachment_id, source_platform)
                   VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, 'sal-chat')""",
                (me_id, recipient_id, room_id, payload.parent_id, payload.thread_id, body, now_iso, msg_type, attachment_id),
            )
        )
        if room_id:
            db.execute("UPDATE chat_rooms SET updated_at = %s WHERE id = %s", (now_iso, room_id))
            db.execute(
                "UPDATE chat_room_members SET last_read_id = %s WHERE room_id = %s AND account_id = %s",
                (msg_id, room_id, me_id),
            )
        if payload.thread_id:
            db.execute("UPDATE chat_conv_threads SET updated_at = %s WHERE id = %s", (now_iso, payload.thread_id))

        msg_row = db.fetch_one("SELECT * FROM messages WHERE id = %s", (msg_id,))
        enriched = _enrich_messages(db, [msg_row], me_id)[0]

        hub.push_sync(
            targets,
            "message:new",
            {
                "scope": payload.scope,
                "target_id": int(payload.target_id),
                "thread_id": payload.thread_id,
                "message": enriched,
            },
        )
        db.commit()
        background_tasks.add_task(push.deliver, sorted(set(targets) - set(_cluster_ids(db, me_id)) - {int(me["owner_id"])}))
        return {"message": enriched}


@app.patch("/api/messages/{message_id}")
def api_edit_message(message_id: int, payload: EditMessagePayload, request: Request):
    body = payload.body.strip()
    if not body or len(body) > 16000:
        raise HTTPException(400, "Nachricht darf nicht leer sein.")
    with get_db() as db:
        me = require_auth(request, db)
        me_id = int(me["id"])
        msg = db.fetch_one("SELECT * FROM messages WHERE id = %s", (message_id,))
        if not msg or msg.get("deleted_at"):
            raise HTTPException(404, "Nachricht nicht gefunden.")
        if int(msg["sender"]) != me_id:
            raise HTTPException(403, "Nur eigene Nachrichten können bearbeitet werden.")
        if str(msg.get("body") or "").startswith(("SALENC2:", "SALENC3:")) or body.startswith(("SALENC2:", "SALENC3:")):
            raise HTTPException(400, "Bearbeiten verschlüsselter Nachrichten folgt später.")
        if msg.get("msg_type") == "call":
            raise HTTPException(400, "Systemnachrichten können nicht bearbeitet werden.")

        now_iso = utc_now_iso()
        db.execute("UPDATE messages SET body = %s, edited_at = %s WHERE id = %s", (body, now_iso, message_id))
        updated = db.fetch_one("SELECT * FROM messages WHERE id = %s", (message_id,))
        enriched = _enrich_messages(db, [updated], me_id)[0]

        if msg.get("room_id"):
            targets = [
                int(r["account_id"])
                for r in db.fetch_all("SELECT account_id FROM chat_room_members WHERE room_id = %s", (msg["room_id"],))
            ]
        else:
            targets = [int(msg["sender"]), int(msg["recipient"])]
        hub.push_sync(
            targets,
            "message:edit",
            {"message_id": message_id, "body": body, "edited_at": now_iso, "thread_id": msg.get("thread_id")},
        )
        return {"message": enriched}


@app.delete("/api/messages/{message_id}")
def api_delete_message(message_id: int, request: Request):
    with get_db() as db:
        me = require_auth(request, db)
        me_id = int(me["id"])
        msg = db.fetch_one("SELECT * FROM messages WHERE id = %s", (message_id,))
        if not msg:
            raise HTTPException(404, "Nachricht nicht gefunden.")

        can_delete = int(msg["sender"]) == me_id or bool(me["chat_admin"])
        if not can_delete and msg.get("room_id"):
            role_row = db.fetch_one(
                "SELECT role FROM chat_room_members WHERE room_id = %s AND account_id = %s",
                (msg["room_id"], me_id),
            )
            can_delete = bool(role_row and role_row["role"] == "admin")
        if not can_delete:
            raise HTTPException(403, "Keine Berechtigung zum Löschen.")

        now_iso = utc_now_iso()
        db.execute("UPDATE messages SET deleted_at = %s, body = '' WHERE id = %s", (now_iso, message_id))
        if msg.get("room_id"):
            targets = [
                int(r["account_id"])
                for r in db.fetch_all("SELECT account_id FROM chat_room_members WHERE room_id = %s", (msg["room_id"],))
            ]
        else:
            targets = [int(msg["sender"]), int(msg["recipient"])]
        hub.push_sync(targets, "message:delete", {"message_id": message_id, "thread_id": msg.get("thread_id")})
        return {"ok": True}


@app.post("/api/messages/{message_id}/react")
def api_react_message(message_id: int, payload: ReactionPayload, request: Request):
    emoji = payload.emoji.strip()
    if emoji not in ALLOWED_REACTIONS:
        raise HTTPException(400, "Ungültige Reaktion.")
    with get_db() as db:
        me = require_auth(request, db)
        me_id = int(me["id"])
        msg = db.fetch_one("SELECT * FROM messages WHERE id = %s", (message_id,))
        if not msg or msg.get("deleted_at"):
            raise HTTPException(404, "Nachricht nicht gefunden.")
        if msg.get("room_id"):
            if not db.fetch_one(
                "SELECT 1 AS ok FROM chat_room_members WHERE room_id = %s AND account_id = %s",
                (msg["room_id"], me_id),
            ):
                raise HTTPException(403)
            targets = [
                int(r["account_id"])
                for r in db.fetch_all("SELECT account_id FROM chat_room_members WHERE room_id = %s", (msg["room_id"],))
            ]
        else:
            if me_id not in (int(msg["sender"]), int(msg["recipient"])):
                raise HTTPException(403)
            targets = [int(msg["sender"]), int(msg["recipient"])]

        existing = db.fetch_one(
            "SELECT 1 AS ok FROM chat_message_reactions WHERE message_id = %s AND account_id = %s AND emoji = %s",
            (message_id, me_id, emoji),
        )
        if existing:
            db.execute(
                "DELETE FROM chat_message_reactions WHERE message_id = %s AND account_id = %s AND emoji = %s",
                (message_id, me_id, emoji),
            )
        else:
            db.execute(
                "INSERT INTO chat_message_reactions(message_id, account_id, emoji, created_at) VALUES (%s, %s, %s, %s)",
                (message_id, me_id, emoji, utc_now_iso()),
            )

        all_r = db.fetch_all("SELECT r.account_id, r.emoji, coalesce(a.suite_name,a.name) AS reactor_name FROM chat_message_reactions r JOIN accounts a ON a.id=r.account_id WHERE r.message_id = %s", (message_id,))
        summary: Dict[str, Dict[str, Any]] = {}
        for r in all_r:
            b = summary.setdefault(r["emoji"], {"emoji": r["emoji"], "count": 0, "mine": False})
            b["count"] += 1
            b.setdefault("names", []).append(r["reactor_name"])
            if int(r["account_id"]) == me_id:
                b["mine"] = True

        hub.push_sync(targets, "reaction:update", {"message_id": message_id})
        return {"reactions": list(summary.values())}


@app.get("/api/attachments/{attachment_id}/chunks/{idx}")
def api_large_chunk(attachment_id: int, idx: int, request: Request):
    with get_db() as db:
        mid = int(require_auth(request, db)["id"])
        if not db.fetch_one("""SELECT 1 FROM messages m WHERE m.attachment_id=%s AND m.deleted_at IS NULL AND (m.sender=%s OR m.recipient=%s OR EXISTS (SELECT 1 FROM chat_room_members r WHERE r.room_id=m.room_id AND r.account_id=%s))""", (attachment_id,mid,mid,mid)):
            raise HTTPException(404)
        row = db.fetch_one("SELECT k.data FROM sal_large_committed c JOIN sal_large_chunks k ON k.upload_id=c.upload_id WHERE c.attachment_id=%s AND k.idx=%s", (attachment_id,idx))
        if not row:
            raise HTTPException(404)
        return Response(content=bytes(row["data"]), media_type="application/octet-stream", headers={"Cache-Control":"no-store","X-Content-Type-Options":"nosniff"})


@app.get("/api/attachments/{attachment_id}")
def api_get_attachment(attachment_id: int, request: Request):
    with get_db() as db:
        me = require_auth(request, db)
        mid = int(me["id"])
        if not db.fetch_one("""SELECT 1 AS ok FROM messages m WHERE m.attachment_id=%s AND m.deleted_at IS NULL AND (m.sender=%s OR m.recipient=%s OR EXISTS (SELECT 1 FROM chat_room_members r WHERE r.room_id=m.room_id AND r.account_id=%s))""", (attachment_id,mid,mid,mid)):
            raise HTTPException(404)
        att = db.fetch_one("SELECT filename, mime, content FROM chat_attachments WHERE id = %s", (attachment_id,))
        if not att:
            raise HTTPException(404)
        if db.fetch_one("SELECT 1 FROM sal_large_committed WHERE attachment_id=%s", (attachment_id,)):
            raise HTTPException(409, "Blockweiser Download erforderlich.")
        raw = base64.b64decode(att["content"])
        disp = "inline" if att["mime"].startswith(("image/", "audio/", "application/pdf")) else "attachment"
        return Response(
            content=raw,
            media_type=att["mime"],
            headers={
                "Content-Disposition": f'{disp}; filename="{att["filename"]}"',
                "X-Content-Type-Options": "nosniff",
                "Cache-Control": "private, max-age=3600",
            },
        )


# ---------------------------------------------------------------------------
# Threads (Right Drawer)
# ---------------------------------------------------------------------------

@app.get("/api/threads")
def api_list_threads(request: Request, scope: str = "direct", target_id: int = Query(...)):
    with get_db() as db:
        me = require_auth(request, db)
        me_id = int(me["id"])
        if scope == "room":
            if not db.fetch_one(
                "SELECT 1 AS ok FROM chat_room_members WHERE room_id = %s AND account_id = %s",
                (target_id, me_id),
            ):
                raise HTTPException(403)
            rows = db.fetch_all(
                "SELECT * FROM chat_conv_threads WHERE room_id = %s ORDER BY updated_at DESC, id DESC",
                (target_id,),
            )
        else:
            pa, pb = min(me_id, target_id), max(me_id, target_id)
            rows = db.fetch_all(
                "SELECT * FROM chat_conv_threads WHERE peer_a = %s AND peer_b = %s ORDER BY updated_at DESC, id DESC",
                (pa, pb),
            )
        out: List[Dict[str, Any]] = []
        for tr in rows:
            tid = int(tr["id"])
            cnt = db.fetch_val(
                "SELECT count(*) AS cnt FROM messages WHERE thread_id = %s AND deleted_at IS NULL",
                (tid,),
            ) or 0
            out.append({**tr, "id": tid, "reply_count": int(cnt)})
        return {"threads": out}


@app.post("/api/threads")
def api_create_thread(payload: ThreadCreatePayload, request: Request):
    title = payload.title.strip()
    if not title or len(title) > 120:
        raise HTTPException(400, "Thread-Titel erforderlich (max. 120 Zeichen).")
    with get_db() as db:
        me = require_auth(request, db)
        me_id = int(me["id"])
        now_iso = utc_now_iso()

        if payload.root_message_id:
            existing = db.fetch_one(
                "SELECT * FROM chat_conv_threads WHERE root_message_id = %s",
                (payload.root_message_id,),
            )
            if existing:
                return {"thread": existing}

        if payload.scope == "room":
            if not db.fetch_one(
                "SELECT 1 AS ok FROM chat_room_members WHERE room_id = %s AND account_id = %s",
                (payload.target_id, me_id),
            ):
                raise HTTPException(403)
            pa, pb, rid = None, None, int(payload.target_id)
            targets = [
                int(r["account_id"])
                for r in db.fetch_all("SELECT account_id FROM chat_room_members WHERE room_id = %s", (rid,))
            ]
        else:
            pa, pb = min(me_id, int(payload.target_id)), max(me_id, int(payload.target_id))
            rid = None
            targets = [pa, pb]

        tid = int(
            db.insert_id(
                """INSERT INTO chat_conv_threads(peer_a, peer_b, room_id, root_message_id, title, creator_id, created_at, updated_at)
                   VALUES (%s, %s, %s, %s, %s, %s, %s, %s)""",
                (pa, pb, rid, payload.root_message_id, title, me_id, now_iso, now_iso),
            )
        )
        tr = db.fetch_one("SELECT * FROM chat_conv_threads WHERE id = %s", (tid,))
        hub.push_sync(targets, "thread:new", {"thread": tr, "scope": payload.scope, "target_id": payload.target_id})
        return {"thread": {**tr, "id": tid, "reply_count": 0}}


@app.patch("/api/threads/{thread_id}")
def api_rename_thread(thread_id: int, payload: ThreadUpdatePayload, request: Request):
    title = payload.title.strip()
    if not title or len(title) > 120:
        raise HTTPException(400, "Ungültiger Titel.")
    with get_db() as db:
        me = require_auth(request, db)
        me_id = int(me["id"])
        tr = db.fetch_one("SELECT * FROM chat_conv_threads WHERE id = %s", (thread_id,))
        if not tr:
            raise HTTPException(404)
        if tr.get("room_id"):
            if not db.fetch_one(
                "SELECT 1 AS ok FROM chat_room_members WHERE room_id = %s AND account_id = %s",
                (tr["room_id"], me_id),
            ):
                raise HTTPException(403)
        elif me_id not in (int(tr["peer_a"]), int(tr["peer_b"])):
            raise HTTPException(403)
        db.execute("UPDATE chat_conv_threads SET title = %s, updated_at = %s WHERE id = %s", (title, utc_now_iso(), thread_id))
        return {"ok": True, "title": title}


# ---------------------------------------------------------------------------
# Typing, Live Events Polling & WebSocket
# ---------------------------------------------------------------------------

@app.post("/api/typing")
def api_typing(payload: TypingPayload, request: Request):
    with get_db() as db:
        me = require_auth(request, db)
        me_id = int(me["id"])
        if payload.scope == "room":
            targets = [
                int(r["account_id"])
                for r in db.fetch_all(
                    "SELECT account_id FROM chat_room_members WHERE room_id = %s AND account_id <> %s",
                    (payload.target_id, me_id),
                )
            ]
        else:
            targets = [int(payload.target_id)]
        hub.push_sync(
            targets,
            "typing",
            {"scope": payload.scope, "target_id": payload.target_id, "sender_id": me_id, "sender_name": me["name"]},
        )
        return {"ok": True}


@app.get("/api/events")
def api_poll_events(request: Request, since: int = Query(0, ge=0)):
    with get_db() as db:
        me = require_auth(request, db)
        events = hub.poll_since(since, [int(me["id"]), int(me["owner_id"])])
        return {"seq": hub.current_seq, "events": events}


@app.websocket("/ws")
async def websocket_endpoint(ws: WebSocket):
    token_raw = ws.cookies.get("sal_chat") or ""
    with get_db() as db:
        me = _resolve_session(token_raw, db)
    if not me:
        await ws.close(code=4401)
        return

    me_id = int(me["id"])
    owner_id = int(me["owner_id"])
    await hub.connect(ws, me_id, owner_id)
    try:
        while True:
            msg = await ws.receive_json()
            if not isinstance(msg, dict):
                continue
            kind = msg.get("type")
            if kind == "ping":
                await ws.send_json({"type": "pong", "seq": hub.current_seq})
            elif kind == "rebind":
                with get_db() as db:
                    refreshed = _resolve_session(token_raw, db)
                if refreshed and int(refreshed["id"]) != me_id:
                    await hub.rebind_identity(ws, me_id, int(refreshed["id"]))
                    me_id = int(refreshed["id"])
    except WebSocketDisconnect:
        pass
    except Exception:
        pass
    finally:
        await hub.disconnect(ws, me_id, owner_id)


# ---------------------------------------------------------------------------
# Inline Administration Endpoints (/api/admin/...)
# ---------------------------------------------------------------------------

def _require_admin(request: Request, db: DBAdapter) -> Dict[str, Any]:
    me = require_auth(request, db)
    if not me["chat_admin"]:
        raise HTTPException(403, "Keine Adminrechte.")
    return me


@app.get("/api/admin/overview")
def api_admin_overview(request: Request):
    with get_db() as db:
        _require_admin(request, db)
        cfg = load_settings(db)
        for p in ("music", "video", "social"):
            pc = platform_config(db, p, cfg)
            cfg[f"platform_{p}_url"] = pc["url"]
            cfg[f"platform_{p}_has_key"] = bool(pc["key"])
            cfg.pop(f"platform_{p}_key", None)
        cfg["has_smtp_password"] = bool(cfg.get("smtp_password"))
        cfg.pop("smtp_password", None)
        cfg["has_turn_password"] = bool(cfg.get("turn_password"))
        cfg.pop("turn_password", None)
        cfg["invite_code"] = cfg.get("invite_code") or os.environ.get("CHAT_INVITE", "")
        cfg["open_registration"] = cfg.get("open_registration", "false")
        cfg["app_name"] = cfg.get("app_name") or "SAL Chat"
        cfg["wa_bridge_url"] = cfg.get("wa_bridge_url") or os.environ.get("SAL_WA_BRIDGE_URL", "http://sal-chat-wa:3001")

        groups = db.fetch_all("SELECT * FROM chat_groups ORDER BY name")
        now_iso = utc_now_iso()
        if db.sqlite:
            users = db.fetch_all(
                """SELECT a.id, a.group_id, coalesce(a.suite_name, a.name) AS name, a.name AS login_name,
                          a.email, a.is_admin, (a.suite_subject IS NOT NULL AND lower(coalesce(a.suite_name, a.name)) = 'sandro') AS suite_admin,
                          CASE WHEN a.suite_subject IS NULL THEN 'Lokal' ELSE 'SAL Suite' END AS source,
                          (SELECT count(*) FROM sessions s WHERE s.account_id = a.id AND s.expires > %s) AS sessions
                   FROM accounts a WHERE a.external_platform IS NULL
                   ORDER BY lower(coalesce(a.suite_name, a.name))""",
                (now_iso,),
            )
            stats = {
                "users": int(db.fetch_val("SELECT count(*) FROM accounts WHERE external_platform IS NULL") or 0),
                "sessions": int(db.fetch_val("SELECT count(*) FROM sessions WHERE expires > %s", (now_iso,)) or 0),
                "messages": int(db.fetch_val("SELECT count(*) FROM messages WHERE deleted_at IS NULL") or 0),
                "rooms": int(db.fetch_val("SELECT count(*) FROM chat_rooms") or 0),
                "active_calls": int(db.fetch_val("SELECT count(*) FROM chat_calls WHERE status IN ('ringing','active')") or 0),
                "active_statuses": int(db.fetch_val("SELECT count(*) FROM chat_statuses WHERE expires_at > %s", (now_iso,)) or 0),
            }
        else:
            users = db.fetch_all(
                """SELECT a.id, a.group_id, coalesce(a.suite_name, a.name) AS name, a.name AS login_name,
                          a.email, a.is_admin, (a.suite_subject IS NOT NULL AND lower(coalesce(a.suite_name, a.name)) = 'sandro') AS suite_admin,
                          CASE WHEN a.suite_subject IS NULL THEN 'Lokal' ELSE 'SAL Suite' END AS source,
                          count(s.token) AS sessions
                   FROM accounts a
                   LEFT JOIN sessions s ON s.account_id = a.id AND s.expires > now()
                   WHERE a.external_platform IS NULL
                   GROUP BY a.id
                   ORDER BY lower(coalesce(a.suite_name, a.name))"""
            )
            stats = {
                "users": int(db.fetch_val("SELECT count(*) FROM accounts WHERE external_platform IS NULL") or 0),
                "sessions": int(db.fetch_val("SELECT count(*) FROM sessions WHERE expires > now()") or 0),
                "messages": int(db.fetch_val("SELECT count(*) FROM messages WHERE deleted_at IS NULL") or 0),
                "rooms": int(db.fetch_val("SELECT count(*) FROM chat_rooms") or 0),
                "active_calls": int(db.fetch_val("SELECT count(*) FROM chat_calls WHERE status IN ('ringing','active')") or 0),
                "active_statuses": int(db.fetch_val("SELECT count(*) FROM chat_statuses WHERE expires_at > now()") or 0),
            }
        referrals = {int(r["account_id"]): r for r in db.fetch_all("SELECT r.account_id, r.owner_id, r.created_at, coalesce(a.suite_name, a.name) AS referrer FROM chat_referrals r LEFT JOIN accounts a ON a.id = r.owner_id")}
        for user in users:
            user["referral"] = referrals.get(int(user["id"]))
        return {
            "settings": cfg,
            "stats": stats,
            "groups": groups,
            "users": users,
            "suite_url": os.environ.get("SUITE_PUBLIC_URL", "").rstrip("/"),
        }


@app.patch("/api/admin/settings")
def api_admin_save_settings(payload: Dict[str, Any], request: Request):
    allowed = {
        "app_name", "logo", "contact", "imprint", "public_url",
        "invite_code", "open_registration", "wa_bridge_url",
        "smtp_host", "port", "tls", "smtp_user", "smtp_password", "from",
        "turn_url", "turn_user", "turn_password",
    }
    with get_db() as db:
        _require_admin(request, db)
        for k, v in payload.items():
            if k not in allowed or not isinstance(v, str):
                continue
            if k in ("smtp_password", "turn_password") and v == "":
                continue
            val = v if k in ("smtp_password", "turn_password") else v.strip()
            exists = db.fetch_one("SELECT 1 AS ok FROM chat_settings WHERE key = %s", (k,))
            if exists:
                db.execute("UPDATE chat_settings SET value = %s WHERE key = %s", (val, k))
            else:
                db.execute("INSERT INTO chat_settings(key, value) VALUES (%s, %s)", (k, val))
        return {"ok": True}


@app.post("/api/admin/platforms")
def api_admin_save_platform(payload: Dict[str, Any], request: Request):
    plat = str(payload.get("platform") or "")
    if plat not in ("music", "video", "social"):
        raise HTTPException(400, "Unbekannte Plattform.")
    url = str(payload.get("url") or "").strip().rstrip("/")
    key = str(payload.get("key") or "").strip()
    clear = bool(payload.get("clear"))
    with get_db() as db:
        _require_admin(request, db)
        pairs = [(f"platform_{plat}_url", url)]
        if key or clear:
            pairs.append((f"platform_{plat}_key", "" if clear else key))
        for k, v in pairs:
            if db.fetch_one("SELECT 1 AS ok FROM chat_settings WHERE key = %s", (k,)):
                db.execute("UPDATE chat_settings SET value = %s WHERE key = %s", (v, k))
            else:
                db.execute("INSERT INTO chat_settings(key, value) VALUES (%s, %s)", (k, v))
        return {"ok": True}


@app.post("/api/admin/groups")
def api_admin_create_group(payload: Dict[str, Any], request: Request):
    name = str(payload.get("name") or "").strip()
    if not name or len(name) > 80:
        raise HTTPException(400, "Gruppenname ungültig.")
    with get_db() as db:
        _require_admin(request, db)
        if db.fetch_one("SELECT 1 AS ok FROM chat_groups WHERE lower(name) = lower(%s)", (name,)):
            raise HTTPException(409, "Gruppe existiert bereits.")
        gid = int(db.insert_id("INSERT INTO chat_groups(name, can_send) VALUES (%s, %s)", (name, True)))
        return {"id": gid, "name": name, "can_send": True}


@app.patch("/api/admin/groups/{group_id}")
def api_admin_update_group(group_id: int, payload: Dict[str, Any], request: Request):
    with get_db() as db:
        _require_admin(request, db)
        if "name" in payload:
            nm = str(payload["name"]).strip()
            if not nm:
                raise HTTPException(400, "Name fehlt.")
            db.execute("UPDATE chat_groups SET name = %s WHERE id = %s", (nm, group_id))
        if "can_send" in payload:
            db.execute("UPDATE chat_groups SET can_send = %s WHERE id = %s", (bool(payload["can_send"]), group_id))
        return {"ok": True}


@app.post("/api/admin/users")
def api_admin_create_user(payload: Dict[str, Any], request: Request):
    name = str(payload.get("name") or "").strip().lower()
    password = str(payload.get("password") or "")
    display_name = str(payload.get("display_name") or "").strip()
    email = str(payload.get("email") or "").strip().lower() or None
    group_id = payload.get("group_id")
    make_admin = bool(payload.get("is_admin"))

    if not re.fullmatch(r"[a-z0-9._-]{3,32}", name):
        raise HTTPException(400, "Benutzername: 3–32 Zeichen (a-z, 0-9, Punkt, Unter- oder Bindestrich).")
    if len(password) < 6 or len(password) > 72:
        raise HTTPException(400, "Passwort muss 6–72 Zeichen lang sein.")

    with get_db() as db:
        _require_admin(request, db)
        if db.fetch_one("SELECT 1 AS ok FROM accounts WHERE name = %s", (name,)):
            raise HTTPException(409, "Benutzername existiert bereits.")
        if email and db.fetch_one("SELECT 1 AS ok FROM accounts WHERE lower(email) = lower(%s)", (email,)):
            raise HTTPException(409, "E-Mail-Adresse existiert bereits.")

        pw_hash = hash_password(password)
        ch = {"title": display_name} if display_name else {}
        uid = int(
            db.insert_id(
                """INSERT INTO accounts(name, password_hash, email, verified, group_id, is_admin, channel)
                   VALUES (%s, %s, %s, %s, %s, %s, %s)""",
                (name, pw_hash, email, True, int(group_id) if group_id else None, make_admin, json.dumps(ch)),
            )
        )
        return {"ok": True, "id": uid, "name": name}


@app.patch("/api/admin/users/{user_id}")
def api_admin_update_user(user_id: int, payload: Dict[str, Any], request: Request):
    with get_db() as db:
        me = _require_admin(request, db)
        acc = db.fetch_one("SELECT id, name, suite_subject FROM accounts WHERE id = %s", (user_id,))
        if not acc:
            raise HTTPException(404, "Benutzer nicht gefunden.")
        if "password" in payload and str(payload["password"]).strip():
            pw = str(payload["password"])
            if len(pw) < 6 or len(pw) > 72:
                raise HTTPException(400, "Passwort muss 6–72 Zeichen lang sein.")
            db.execute("UPDATE accounts SET password_hash = %s WHERE id = %s", (hash_password(pw), user_id))
        if "is_admin" in payload:
            if int(me["owner_id"]) == user_id and not bool(payload["is_admin"]):
                raise HTTPException(400, "Eigene Adminrechte können nicht entfernt werden.")
            db.execute("UPDATE accounts SET is_admin = %s WHERE id = %s", (bool(payload["is_admin"]), user_id))
        if "group_id" in payload:
            gid = payload["group_id"]
            db.execute("UPDATE accounts SET group_id = %s WHERE id = %s", (int(gid) if gid else None, user_id))
        return {"ok": True}


@app.delete("/api/admin/users/{user_id}")
def api_admin_delete_user(user_id: int, request: Request):
    with get_db() as db:
        me = _require_admin(request, db)
        if int(me["owner_id"]) == user_id:
            raise HTTPException(400, "Eigenes Konto kann nicht gelöscht werden.")
        acc = db.fetch_one("SELECT id, suite_subject, name FROM accounts WHERE id = %s", (user_id,))
        if not acc:
            raise HTTPException(404, "Benutzer nicht gefunden.")
        db.execute("DELETE FROM sessions WHERE account_id = %s", (user_id,))
        db.execute("DELETE FROM messages WHERE sender = %s OR recipient = %s", (user_id, user_id))
        db.execute("DELETE FROM accounts WHERE id = %s", (user_id,))
        return {"ok": True}


@app.post("/api/admin/users/{user_id}/group")
def api_admin_assign_user_group(user_id: int, payload: Dict[str, Any], request: Request):
    gid = payload.get("group_id")
    with get_db() as db:
        _require_admin(request, db)
        db.execute("UPDATE accounts SET group_id = %s WHERE id = %s", (int(gid) if gid else None, user_id))
        return {"ok": True}


@app.post("/api/admin/users/{user_id}/revoke")
def api_admin_revoke_sessions(user_id: int, request: Request):
    with get_db() as db:
        me = _require_admin(request, db)
        if int(me["owner_id"]) == user_id:
            raise HTTPException(400, "Eigene Sitzung nicht hierüber widerrufen.")
        db.execute("DELETE FROM sessions WHERE account_id = %s", (user_id,))
        return {"ok": True}


# ---------------------------------------------------------------------------
# Cross-Platform Internal APIs (SAL Videos, SAL Music, SAL Social)
# ---------------------------------------------------------------------------

def _verify_internal_platform_token(request: Request, db: DBAdapter, platform: str) -> None:
    auth = request.headers.get("authorization") or ""
    if not auth.startswith("Bearer "):
        raise HTTPException(401, "Bearer-Token erforderlich.")
    token = auth[7:].strip()
    candidates = [
        os.environ.get(f"SAL_CHAT_{platform.upper()}_KEY", ""),
        os.environ.get("SAL_CHAT_VIDEO_KEY", ""),
        os.environ.get("SAL_CHAT_SOCIAL_KEY", ""),
        os.environ.get("SAL_MUSIC_API_KEY", ""),
        load_settings(db).get(f"platform_{platform}_key", ""),
    ]
    if not any(c and hmac.compare_digest(c, token) for c in candidates):
        raise HTTPException(401, "Ungültiger Plattform-Key.")


def _ensure_external_account(db: DBAdapter, platform: str, ext_id: int, default_name: str, badge: str) -> int:
    row = db.fetch_one(
        "SELECT id, merged_into FROM accounts WHERE external_platform = %s AND external_id = %s",
        (platform, ext_id),
    )
    if row:
        return _canonical_id(db, int(row["id"]))
    return int(
        db.insert_id(
            "INSERT INTO accounts(name, password_hash, suite_name, external_platform, external_id, badges) VALUES (%s, '!', %s, %s, %s, %s)",
            (f"identity:{platform}:{ext_id}", default_name, platform, ext_id, json.dumps([badge])),
        )
    )


@app.post("/internal/client/{platform}/{operation}")
async def internal_platform_client(platform: str, operation: str, request: Request):
    if platform not in ("video", "music", "social"):
        raise HTTPException(404, "Unbekannte Plattform.")
    payload = await request.json()
    subject = int(payload.get("subject") or 0)
    ext_me_id = int(payload.get("channel") or payload.get("profile_id") or 0)
    ext_peer_id = int(payload.get("peer") or 0)
    body = str(payload.get("body") or "").strip()

    badge_map = {"video": "Channel", "music": "Artist", "social": "Fanpage"}
    badge = badge_map[platform]

    with get_db() as db:
        _verify_internal_platform_token(request, db, platform)
        if ext_me_id < 1:
            raise HTTPException(400, "Kanal-/Profil-ID fehlt.")

        me_acc_id = _ensure_external_account(db, platform, ext_me_id, f"{badge} #{ext_me_id}", badge)
        if subject > 0:
            owner = db.fetch_one("SELECT id FROM accounts WHERE suite_subject = %s", (str(subject),))
            if owner:
                oid = int(owner["id"])
                if not db.fetch_one("SELECT 1 AS ok FROM chat_identity_access WHERE owner = %s AND identity = %s", (oid, me_acc_id)):
                    db.execute("INSERT INTO chat_identity_access(owner, identity) VALUES (%s, %s)", (oid, me_acc_id))

        if operation == "contacts":
            peers = db.fetch_all(
                "SELECT id, external_id FROM accounts WHERE external_platform = %s AND id <> %s",
                (platform, me_acc_id),
            )
            channels_out = []
            for p in peers:
                pid = int(p["id"])
                last = db.fetch_one(
                    """SELECT id, sender, body, sent_at FROM messages
                       WHERE room_id IS NULL AND thread_id IS NULL AND deleted_at IS NULL
                         AND ((sender = %s AND recipient = %s) OR (sender = %s AND recipient = %s))
                       ORDER BY id DESC LIMIT 1""",
                    (me_acc_id, pid, pid, me_acc_id),
                )
                unread = db.fetch_val(
                    """SELECT count(*) AS cnt FROM messages
                       WHERE room_id IS NULL AND thread_id IS NULL AND deleted_at IS NULL
                         AND sender = %s AND recipient = %s AND read_at IS NULL""",
                    (pid, me_acc_id),
                ) or 0
                last_obj = None
                if last:
                    last_obj = {
                        "id": int(last["id"]),
                        "body": last["body"],
                        "time_label": str(last["sent_at"])[11:16],
                        "is_mine": int(last["sender"]) == me_acc_id,
                    }
                channels_out.append({"id": int(p["external_id"]), "last": last_obj, "unread_count": int(unread)})
            return {"channels": channels_out}

        if ext_peer_id < 1:
            raise HTTPException(400, "Ziel-Kanal fehlt.")
        peer_acc_id = _ensure_external_account(db, platform, ext_peer_id, f"{badge} #{ext_peer_id}", badge)

        if operation == "history":
            rows = db.fetch_all(
                """SELECT id, sender, body, sent_at FROM messages
                   WHERE room_id IS NULL AND thread_id IS NULL AND deleted_at IS NULL
                     AND ((sender = %s AND recipient = %s) OR (sender = %s AND recipient = %s))
                   ORDER BY id DESC LIMIT 80""",
                (me_acc_id, peer_acc_id, peer_acc_id, me_acc_id),
            )
            rows.reverse()
            db.execute(
                "UPDATE messages SET read_at = %s WHERE room_id IS NULL AND sender = %s AND recipient = %s AND read_at IS NULL",
                (utc_now_iso(), peer_acc_id, me_acc_id),
            )
            return {
                "messages": [
                    {
                        "id": int(r["id"]),
                        "is_mine": int(r["sender"]) == me_acc_id,
                        "body": r["body"],
                        "time_label": str(r["sent_at"])[11:16],
                    }
                    for r in rows
                ]
            }

        if operation == "send":
            if not body:
                raise HTTPException(400, "Nachricht darf nicht leer sein.")
            now_iso = utc_now_iso()
            mid = int(
                db.insert_id(
                    """INSERT INTO messages(sender, recipient, body, sent_at, msg_type, source_platform)
                       VALUES (%s, %s, %s, %s, 'text', %s)""",
                    (me_acc_id, peer_acc_id, body[:4000], now_iso, platform),
                )
            )
            msg_row = db.fetch_one("SELECT * FROM messages WHERE id = %s", (mid,))
            enriched = _enrich_messages(db, [msg_row], me_acc_id)[0]
            hub.push_sync([me_acc_id, peer_acc_id], "message:new", {"scope": "direct", "target_id": peer_acc_id, "message": enriched})
            return {
                "ok": True,
                "message": {
                    "id": mid,
                    "is_mine": True,
                    "body": body[:4000],
                    "time_label": now_iso[11:16],
                },
            }

    raise HTTPException(404, "Unbekannte Operation.")


@app.get("/v1/connect/chat")
def connect_chat_deeplink(source: str = "", channel: int = 0, target: int = 0):
    params = urlencode({"source": source, "channel": channel, "target": target})
    return RedirectResponse(f"./#connect?{params}", status_code=303)


# Legacy api.php compatibility shim for suite-start & profile-picture
@app.api_route("/api.php", methods=["GET", "POST"])
async def legacy_api_php_shim(request: Request, action: str = ""):
    if action == "suite-start":
        link = int(request.query_params.get("link") or 0)
        return api_suite_start(request, link=link)
    if action == "suite-finish":
        data = await request.json()
        return api_suite_finish(SuiteFinishPayload(ticket=data.get("ticket", "")), request)
    if action == "profile-picture":
        acc = int(request.query_params.get("account") or 0)
        slot = request.query_params.get("slot") or "avatar"
        return api_profile_picture(acc, slot)
    if action == "me":
        with get_db() as db:
            return require_auth(request, db)
    raise HTTPException(404, "Endpunkt wurde durch /api/* ersetzt.")


# Register WebRTC Calls Router
app.include_router(push.router(require_auth))
app.include_router(build_large_router(require_auth, _can_owner_send))
app.include_router(build_crypto_router(require_auth))
app.include_router(build_calls_router(require_auth))
app.include_router(build_addressbook_router(require_auth))
app.include_router(build_mail_router(require_auth))
from .sal_mail_bridge import build_sal_mail_bridge
app.include_router(build_sal_mail_bridge(require_auth))
app.include_router(build_phone_router(require_auth))


# ---------------------------------------------------------------------------
# 24-Hour WhatsApp-Style Status / Stories API
# ---------------------------------------------------------------------------

@app.get("/api/statuses")
def api_list_statuses(request: Request):
    with get_db() as db:
        me = require_auth(request, db)
        me_id = _canonical_id(db, int(me["id"]))
        now_iso = utc_now_iso()
        if db.sqlite:
            rows = db.fetch_all(
                """SELECT s.id, s.account_id, s.kind, s.text, s.bg_color, s.media_mime, s.created_at, s.expires_at
                   FROM chat_statuses s
                   WHERE s.expires_at > %s
                   ORDER BY s.created_at ASC""",
                (now_iso,),
            )
        else:
            rows = db.fetch_all(
                """SELECT s.id, s.account_id, s.kind, s.text, s.bg_color, s.media_mime, s.created_at, s.expires_at
                   FROM chat_statuses s
                   WHERE s.expires_at > now()
                   ORDER BY s.created_at ASC"""
            )

        grouped: Dict[int, Dict[str, Any]] = {}
        for r in rows:
            sid = int(r["id"])
            aid = _canonical_id(db, int(r["account_id"]))
            viewed = bool(
                db.fetch_one(
                    "SELECT 1 AS ok FROM chat_status_views WHERE status_id = %s AND viewer_id = %s",
                    (sid, me_id),
                )
            )
            views_count = int(
                db.fetch_val("SELECT count(*) FROM chat_status_views WHERE status_id = %s", (sid,)) or 0
            )
            if aid not in grouped:
                acc_row = db.fetch_one(
                    """SELECT id, coalesce(suite_name, name) AS name, suite_subject, handle, bio, badges,
                              channel, external_platform, external_id
                       FROM accounts WHERE id = %s""",
                    (aid,),
                )
                acc = _format_account(db, acc_row) if acc_row else {"id": aid, "name": f"User #{aid}", "avatar": ""}
                grouped[aid] = {
                    "account_id": aid,
                    "name": acc["name"],
                    "avatar": acc["avatar"],
                    "is_mine": aid == me_id,
                    "has_unseen": False,
                    "items": [],
                }
            if not viewed and aid != me_id:
                grouped[aid]["has_unseen"] = True
            grouped[aid]["items"].append(
                {
                    "id": sid,
                    "kind": r["kind"],
                    "text": r["text"],
                    "bg_color": r["bg_color"],
                    "media_url": f"./api/statuses/{sid}/media" if r.get("media_mime") else "",
                    "created_at": str(r["created_at"]),
                    "expires_at": str(r["expires_at"]),
                    "viewed": viewed,
                    "views_count": views_count,
                }
            )

        result = list(grouped.values())
        result.sort(key=lambda g: (0 if g["is_mine"] else 1, 0 if g["has_unseen"] else 1, g["name"].lower()))
        return {"groups": result}


@app.post("/api/statuses")
def api_create_status(payload: Dict[str, Any], request: Request):
    kind = str(payload.get("kind") or "text")
    text_val = str(payload.get("text") or "").strip()[:600]
    bg_color = str(payload.get("bg_color") or "#1e40af").strip()[:40]
    image_b64 = str(payload.get("image_b64") or "").strip()

    video_b64 = str(payload.get("video_b64") or "").strip()
    if kind not in ("text", "image", "video"):
        raise HTTPException(400, "Ungültiger Statustyp.")
    if kind == "text" and not text_val:
        raise HTTPException(400, "Bitte Statustext eingeben.")

    media_mime: Optional[str] = None
    media_content: Optional[str] = None
    if kind == "video":
        if image_b64 or not video_b64:
            raise HTTPException(400, "Bitte MP4-Video angeben.")
        if len(video_b64) > 21_333_336:
            raise HTTPException(413, "Statusvideo max. 16 MB.")
        try:
            raw = base64.b64decode(video_b64, validate=True)
        except Exception:
            raise HTTPException(400, "Ungültige Videodaten.")
        if len(raw) > 16_000_000:
            raise HTTPException(413, "Statusvideo max. 16 MB.")
        if len(raw) < 12 or raw[4:8] != b"ftyp":
            raise HTTPException(400, "Nur MP4-Container erlaubt.")
        media_mime = "video/mp4"
        media_content = base64.b64encode(raw).decode("ascii")
    elif image_b64:
        b64 = image_b64.split(",")[-1].strip()
        try:
            raw = base64.b64decode(b64, validate=True)
        except Exception:
            raise HTTPException(400, "Ungültige Bilddaten.")
        if len(raw) > 4_000_000:
            raise HTTPException(413, "Statusbild max. 4 MB.")
        if raw.startswith(b"\x89PNG\r\n\x1a\n"):
            media_mime = "image/png"
        elif raw.startswith(b"\xff\xd8\xff"):
            media_mime = "image/jpeg"
        elif raw[:4] == b"RIFF" and raw[8:12] == b"WEBP":
            media_mime = "image/webp"
        else:
            raise HTTPException(400, "Nur PNG, JPEG oder WebP erlaubt.")
        media_content = base64.b64encode(raw).decode("ascii")
        kind = "image"

    with get_db() as db:
        me = require_auth(request, db)
        me_id = _canonical_id(db, int(me["id"]))
        now = datetime.now(timezone.utc)
        now_iso = now.isoformat()
        exp_iso = (now + timedelta(hours=24)).isoformat()
        sid = int(
            db.insert_id(
                """INSERT INTO chat_statuses(account_id, kind, text, bg_color, media_mime, media_content, created_at, expires_at)
                   VALUES (%s, %s, %s, %s, %s, %s, %s, %s)""",
                (me_id, kind, text_val, bg_color, media_mime, media_content, now_iso, exp_iso),
            )
        )
        hub.push_sync([], "status:new", {"status_id": sid, "account_id": me_id})
        return {"ok": True, "id": sid}


@app.post("/api/statuses/{status_id}/view")
def api_view_status(status_id: int, request: Request):
    with get_db() as db:
        me = require_auth(request, db)
        me_id = _canonical_id(db, int(me["id"]))
        exists = db.fetch_one(
            "SELECT 1 AS ok FROM chat_status_views WHERE status_id = %s AND viewer_id = %s",
            (status_id, me_id),
        )
        if not exists:
            db.execute(
                "INSERT INTO chat_status_views(status_id, viewer_id, viewed_at) VALUES (%s, %s, %s)",
                (status_id, me_id, utc_now_iso()),
            )
        return {"ok": True}


@app.delete("/api/statuses/{status_id}")
def api_delete_status(status_id: int, request: Request):
    with get_db() as db:
        me = require_auth(request, db)
        me_id = _canonical_id(db, int(me["id"]))
        st = db.fetch_one("SELECT account_id FROM chat_statuses WHERE id = %s", (status_id,))
        if not st:
            raise HTTPException(404)
        if _canonical_id(db, int(st["account_id"])) != me_id and not me["chat_admin"]:
            raise HTTPException(403)
        db.execute("DELETE FROM chat_statuses WHERE id = %s", (status_id,))
        hub.push_sync([], "status:new", {"deleted_id": status_id})
        return {"ok": True}


@app.get("/api/statuses/{status_id}/media")
def api_status_media(status_id: int, request: Request):
    with get_db() as db:
        require_auth(request, db)
        st = db.fetch_one("SELECT media_mime, media_content FROM chat_statuses WHERE id = %s AND expires_at > %s", (status_id, utc_now_iso())) if db.sqlite else db.fetch_one("SELECT media_mime, media_content FROM chat_statuses WHERE id = %s AND expires_at > now()", (status_id,))
        if not st or not st.get("media_content"):
            raise HTTPException(404)
        return Response(
            content=base64.b64decode(st["media_content"]),
            media_type=st["media_mime"] or "image/jpeg",
            headers={"Cache-Control": "private, no-store"},
        )


# ---------------------------------------------------------------------------
# WhatsApp Multi-Device Bridge Proxy (QR-Code & Phone Pairing Code)
# ---------------------------------------------------------------------------

def _wa_bridge_base(db: DBAdapter) -> str:
    cfg = load_settings(db)
    return (cfg.get("wa_bridge_url") or os.environ.get("SAL_WA_BRIDGE_URL", "http://sal-chat-wa:3001")).rstrip("/")


@app.get("/api/whatsapp/status")
def api_wa_status(request: Request):
    with get_db() as db:
        me = require_auth(request, db)
        base = _wa_bridge_base(db)
        uid = int(me["owner_id"])
    try:
        r = httpx.get(f"{base}/session/{uid}/status", timeout=4.0)
        return r.json()
    except Exception:
        return {"bridge_available": False, "status": "offline", "error": "WhatsApp-Bridge-Dienst (sal-chat-wa) ist noch nicht gestartet."}


@app.post("/api/whatsapp/connect")
def api_wa_connect(request: Request):
    with get_db() as db:
        me = require_auth(request, db)
        base = _wa_bridge_base(db)
        uid = int(me["owner_id"])
    try:
        r = httpx.post(f"{base}/session/{uid}/start", json={}, timeout=8.0)
        return r.json()
    except Exception:
        raise HTTPException(503, "WhatsApp-Bridge (sal-chat-wa) nicht erreichbar. Bitte mit `docker compose up -d --build sal-chat-wa` starten.")


@app.post("/api/whatsapp/pair-code")
def api_wa_pair_code(payload: Dict[str, Any], request: Request):
    phone = re.sub(r"[^0-9]", "", str(payload.get("phone") or ""))
    if len(phone) < 8 or len(phone) > 16:
        raise HTTPException(400, "Bitte gültige Handynummer mit Ländervorwahl eingeben (z. B. 4917612345678).")
    with get_db() as db:
        me = require_auth(request, db)
        base = _wa_bridge_base(db)
        uid = int(me["owner_id"])
    try:
        r = httpx.post(f"{base}/session/{uid}/pair-code", json={"phone": phone}, timeout=12.0)
        data = r.json()
        if r.status_code >= 400:
            raise HTTPException(r.status_code, data.get("error") or "Kopplungscode konnte nicht angefordert werden.")
        return data
    except HTTPException:
        raise
    except Exception:
        raise HTTPException(503, "WhatsApp-Bridge nicht erreichbar.")


@app.post("/api/whatsapp/logout")
def api_wa_logout(request: Request):
    with get_db() as db:
        me = require_auth(request, db)
        base = _wa_bridge_base(db)
        uid = int(me["owner_id"])
    try:
        r = httpx.post(f"{base}/session/{uid}/logout", json={}, timeout=6.0)
        return r.json()
    except Exception:
        return {"ok": True}


@app.get("/api/whatsapp/chats")
def api_wa_chats(request: Request):
    with get_db() as db:
        me = require_auth(request, db)
        base = _wa_bridge_base(db)
        uid = int(me["owner_id"])
    try:
        r = httpx.get(f"{base}/session/{uid}/chats", timeout=5.0)
        return r.json()
    except Exception:
        return {"chats": []}


@app.get("/api/whatsapp/avatar")
def api_wa_avatar(request: Request, jid: str = Query(...)):
    with get_db() as db:
        me = require_auth(request, db)
        base = _wa_bridge_base(db)
        uid = int(me["owner_id"])
    try:
        r = httpx.get(f"{base}/session/{uid}/avatar", params={"jid": jid}, timeout=6.0)
        if r.status_code == 200 and r.content:
            return Response(
                content=r.content,
                media_type=r.headers.get("content-type") or "image/jpeg",
                headers={"Cache-Control": "private, max-age=1800"},
            )
    except Exception:
        pass
    raise HTTPException(404, "Kein Profilbild verfügbar.")


@app.get("/api/whatsapp/messages")
def api_wa_messages(request: Request, jid: str = Query(...)):
    with get_db() as db:
        me = require_auth(request, db)
        base = _wa_bridge_base(db)
        uid = int(me["owner_id"])
    try:
        r = httpx.get(f"{base}/session/{uid}/messages", params={"jid": jid}, timeout=5.0)
        return r.json()
    except Exception:
        return {"messages": []}


@app.post("/api/whatsapp/send")
def api_wa_send(payload: Dict[str, Any], request: Request):
    jid = str(payload.get("jid") or "").strip()
    body = str(payload.get("body") or "").strip()
    if not jid or not body:
        raise HTTPException(400, "Empfänger und Text erforderlich.")
    with get_db() as db:
        me = require_auth(request, db)
        base = _wa_bridge_base(db)
        uid = int(me["owner_id"])
    try:
        r = httpx.post(f"{base}/session/{uid}/send", json={"jid": jid, "body": body}, timeout=8.0)
        if r.status_code >= 400:
            raise HTTPException(r.status_code, r.json().get("error") or "WhatsApp-Versand fehlgeschlagen.")
        return r.json()
    except HTTPException:
        raise
    except Exception:
        raise HTTPException(503, "WhatsApp-Bridge nicht erreichbar.")


@app.post("/internal/whatsapp/incoming")
def api_wa_incoming_webhook(payload: Dict[str, Any]):
    uid = int(payload.get("owner_id") or 0)
    if uid > 0:
        hub.push_sync([uid], "wa:message", payload)
    return {"ok": True}


@app.post("/api/admin/test-mail")
def api_admin_test_mail(payload: Dict[str, Any], request: Request):
    to_addr = str(payload.get("email") or "").strip()
    if "@" not in to_addr:
        raise HTTPException(400, "Gültige Empfänger-E-Mail angeben.")
    with get_db() as db:
        _require_admin(request, db)
        cfg = load_settings(db)
        if not mail_ready(cfg):
            raise HTTPException(400, "Bitte zuerst SMTP-Host, Absender und Chat-URL speichern.")
        try:
            send_mail(cfg, to_addr, "SAL Chat: Testmail", "Die SMTP-Verbindung von SAL Chat funktioniert einwandfrei.")
        except Exception as exc:
            raise HTTPException(502, f"Mailversand fehlgeschlagen: {exc}")
    return {"ok": True}


# ---------------------------------------------------------------------------
# Static PWA Frontend Serving
# ---------------------------------------------------------------------------

STATIC_FILES = {
    "jssip.js": ("jssip.js", "application/javascript; charset=utf-8"),
    "phone.js": ("phone.js", "application/javascript; charset=utf-8"),
    "phone.css": ("phone.css", "text/css; charset=utf-8"),
    "sal-crypto-recovery.js": ("sal-crypto-recovery.js", "application/javascript; charset=utf-8"),
    "sal-crypto-files.js": ("sal-crypto-files.js", "application/javascript"),
    "sal-crypto-text.js": ("sal-crypto-text.js", "application/javascript; charset=utf-8"),
    "sal-crypto.js": ("sal-crypto.js", "application/javascript; charset=utf-8"),
    "": ("index.html", "text/html; charset=utf-8"),
    "index.html": ("index.html", "text/html; charset=utf-8"),
    "admin.html": ("admin.html", "text/html; charset=utf-8"),
    "style.css": ("style.css", "text/css; charset=utf-8"),
    "app.js": ("app.js", "application/javascript; charset=utf-8"),
    "calls.js": ("calls.js", "application/javascript; charset=utf-8"),
    "contact-links.js": ("contact-links.js", "application/javascript; charset=utf-8"),
    "features.js": ("features.js", "application/javascript; charset=utf-8"),
    "mail-settings.js": ("mail-settings.js", "application/javascript; charset=utf-8"),
    "mail-settings.css": ("mail-settings.css", "text/css; charset=utf-8"),
    "manifest.webmanifest": ("manifest.webmanifest", "application/manifest+json; charset=utf-8"),
    "sw.js": ("sw.js", "application/javascript; charset=utf-8"),
    "icon-192.png": ("icon-192.png", "image/png"),
    "icon-512.png": ("icon-512.png", "image/png"),
}


from app.sal_seo_suite import (
    SEO_SETTING_KEY as _CHAT_SEO_KEY,
    build_jsonld_webapp as _chat_seo_webapp,
    build_jsonld_website as _chat_seo_website,
    build_seo_head_html as _chat_seo_head,
    inject_into_html as _chat_seo_inject,
    install_fastapi_seo_routes as _install_chat_seo_routes,
    resolve_base_url as _chat_seo_resolve_base,
)


def _chat_seo_load() -> Dict[str, Any]:
    try:
        with get_db() as db:
            row = db.query_one("SELECT value FROM chat_settings WHERE key=?", (_CHAT_SEO_KEY,))
            if row and row.get("value"):
                return json.loads(row["value"])
    except Exception:
        pass
    return {}


def _chat_seo_save(cfg: Dict[str, Any]) -> None:
    payload = json.dumps(cfg, ensure_ascii=False)
    with get_db() as db:
        db.execute(
            "INSERT INTO chat_settings (key, value) VALUES (?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (_CHAT_SEO_KEY, payload),
        )
        db.commit()


def _chat_seo_require_admin(request: Request):
    with get_db() as db:
        return _require_admin(request, db)


CHAT_SEO_HANDLE = _install_chat_seo_routes(
    app,
    platform_name="SAL Chat",
    platform_defaults={
        "site_name": "SAL Chat",
        "default_title": "SAL Chat – Messenger, Calls & Community-Räume",
        "default_description": "Sicherer Echtzeit-Messenger mit E2EE, Gruppen, Calls und SAL Suite Integration.",
        "canonical_base_url": os.environ.get("CHAT_PUBLIC_URL", "https://chat.sal-sys.de").strip().rstrip("/"),
        "og_badge_text": "SAL Chat",
        "og_accent_color": "#22c55e",
        "hub_title": "SAL Chat – Link-Hub",
    },
    load_config=_chat_seo_load,
    save_config=_chat_seo_save,
    require_admin=_chat_seo_require_admin,
)


@app.get("/")
def serve_root(request: Request):
    raw = (PUBLIC_DIR / "index.html").read_text(encoding="utf-8")
    cfg = CHAT_SEO_HANDLE["get_config"]()
    if cfg.get("enabled", True):
        base = _chat_seo_resolve_base(cfg, CHAT_SEO_HANDLE["req_base"](request))
        head = _chat_seo_head(
            cfg,
            base,
            page_meta={"path": "/"},
            jsonld_items=[
                _chat_seo_website(cfg, base),
                _chat_seo_webapp(name=cfg.get("site_name", "SAL Chat"), url=base or "/", description=cfg.get("default_description", ""), category="CommunicationApplication"),
            ],
        )
        raw = _chat_seo_inject(raw, head)
    return HTMLResponse(raw, headers={"Cache-Control": "no-cache"})


@app.get("/{asset_name}")
def serve_static_asset(asset_name: str):
    if asset_name not in STATIC_FILES:
        raise HTTPException(404)
    fname, media = STATIC_FILES[asset_name]
    fpath = PUBLIC_DIR / fname
    if not fpath.is_file():
        raise HTTPException(404)
    cache = "public, max-age=3600" if fname.endswith(".png") else "no-cache"
    return FileResponse(fpath, media_type=media, headers={"Cache-Control": cache})


async def _serve_dual_ports() -> None:
    import uvicorn
    print('[SAL Chat] Initializing database once', flush=True)
    async with lifespan(app):
        print('[SAL Chat] Database initialization complete', flush=True)
        configs = [uvicorn.Config(app, host='0.0.0.0', port=port, proxy_headers=True, forwarded_allow_ips='*', lifespan='off') for port in (80, 8000)]
        await asyncio.gather(*(uvicorn.Server(cfg).serve() for cfg in configs))


if __name__ == "__main__":
    import asyncio

    asyncio.run(_serve_dual_ports())

