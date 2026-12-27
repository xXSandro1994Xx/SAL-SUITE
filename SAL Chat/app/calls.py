"""WebRTC Audio & Video Call Signaling for 1:1 Direct Chats and Group Rooms."""
from __future__ import annotations

import json
import os
import secrets
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Dict, List, Optional

from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import BaseModel

from .db import DBAdapter, get_db, json_loads, utc_now_iso
from .platform_sync import load_settings
from .realtime import hub


class StartCallPayload(BaseModel):
    scope_type: str  # 'direct' | 'room'
    target_id: int
    call_type: str = "audio"  # 'audio' | 'video'


class JoinCallPayload(BaseModel):
    video_enabled: bool = False
    muted: bool = False


class SignalCallPayload(BaseModel):
    to_id: int
    kind: str  # 'offer' | 'answer' | 'ice' | 'renegotiate'
    payload: Dict[str, Any]


class StateCallPayload(BaseModel):
    muted: bool = False
    video_enabled: bool = False
    screen_sharing: bool = False


def _parse_dt(val: Any) -> Optional[datetime]:
    if not val:
        return None
    if isinstance(val, datetime):
        return val if val.tzinfo else val.replace(tzinfo=timezone.utc)
    try:
        dt = datetime.fromisoformat(str(val).replace("Z", "+00:00"))
        return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def _format_duration(seconds: int) -> str:
    seconds = max(0, int(seconds))
    mins, secs = divmod(seconds, 60)
    hrs, mins = divmod(mins, 60)
    if hrs:
        return f"{hrs:02d}:{mins:02d}:{secs:02d}"
    return f"{mins:02d}:{secs:02d}"


def _ice_servers(db: DBAdapter) -> List[Dict[str, Any]]:
    cfg = load_settings(db)
    servers: List[Dict[str, Any]] = [
        {"urls": ["stun:stun.l.google.com:19302", "stun:stun1.l.google.com:19302"]},
    ]
    turn_url = (cfg.get("turn_url") or os.environ.get("SAL_CHAT_TURN_URL") or "").strip()
    if turn_url:
        entry: Dict[str, Any] = {"urls": [turn_url]}
        turn_user = (cfg.get("turn_user") or os.environ.get("SAL_CHAT_TURN_USER") or "").strip()
        turn_pass = (cfg.get("turn_password") or os.environ.get("SAL_CHAT_TURN_PASSWORD") or "").strip()
        if turn_user:
            entry["username"] = turn_user
        if turn_pass:
            entry["credential"] = turn_pass
        servers.append(entry)
    return servers


def _account_mini(db: DBAdapter, account_id: int) -> Dict[str, Any]:
    row = db.fetch_one(
        "SELECT id, coalesce(suite_name, name) AS name, handle, channel, badges FROM accounts WHERE id = %s",
        (account_id,),
    )
    if not row:
        return {"id": account_id, "name": f"User #{account_id}", "avatar": ""}
    ch = json_loads(row.get("channel"), {})
    has_av = db.fetch_one(
        "SELECT 1 AS ok FROM chat_images WHERE account_id = %s AND slot = 'avatar'",
        (account_id,),
    )
    imported = ch.get("imported") if isinstance(ch, dict) else {}
    remote_av = imported.get("avatar") if isinstance(imported, dict) else ""
    avatar = f"./api/profile/picture/{account_id}?slot=avatar" if has_av else (remote_av or "")
    return {
        "id": int(row["id"]),
        "name": (ch.get("title") if isinstance(ch, dict) and ch.get("title") else None) or row["name"],
        "handle": row.get("handle") or "",
        "avatar": avatar,
        "badges": json_loads(row.get("badges"), []),
    }


def _call_targets(db: DBAdapter, call_row: Dict[str, Any]) -> List[int]:
    if call_row["scope_type"] == "direct":
        return [int(call_row["peer_a"]), int(call_row["peer_b"])]
    rows = db.fetch_all(
        "SELECT account_id FROM chat_room_members WHERE room_id = %s",
        (call_row["room_id"],),
    )
    return [int(r["account_id"]) for r in rows]


def _user_can_access_call(db: DBAdapter, call_row: Dict[str, Any], me_id: int) -> bool:
    return int(me_id) in _call_targets(db, call_row)


def _active_participants(db: DBAdapter, call_id: str) -> List[Dict[str, Any]]:
    rows = db.fetch_all(
        """SELECT account_id, joined_at, muted, video_enabled, screen_sharing, last_seen
           FROM chat_call_participants
           WHERE call_id = %s AND left_at IS NULL
           ORDER BY joined_at ASC""",
        (call_id,),
    )
    now = datetime.now(timezone.utc)
    active: List[Dict[str, Any]] = []
    for r in rows:
        seen = _parse_dt(r.get("last_seen"))
        if seen and (now - seen) > timedelta(seconds=40):
            db.execute(
                "UPDATE chat_call_participants SET left_at = %s WHERE call_id = %s AND account_id = %s",
                (utc_now_iso(), call_id, r["account_id"]),
            )
            continue
        info = _account_mini(db, int(r["account_id"]))
        active.append(
            {
                **info,
                "muted": bool(r["muted"]),
                "video_enabled": bool(r["video_enabled"]),
                "screen_sharing": bool(r["screen_sharing"]),
                "joined_at": str(r["joined_at"]),
            }
        )
    return active


def _serialize_call(db: DBAdapter, call_row: Dict[str, Any]) -> Dict[str, Any]:
    participants = _active_participants(db, call_row["id"])
    room_name = ""
    if call_row["scope_type"] == "room" and call_row.get("room_id"):
        rm = db.fetch_one("SELECT name FROM chat_rooms WHERE id = %s", (call_row["room_id"],))
        room_name = rm["name"] if rm else f"Gruppe #{call_row['room_id']}"
    initiator = _account_mini(db, int(call_row["initiator_id"]))
    return {
        "id": call_row["id"],
        "call_type": call_row["call_type"],
        "scope_type": call_row["scope_type"],
        "peer_a": int(call_row["peer_a"]) if call_row.get("peer_a") else None,
        "peer_b": int(call_row["peer_b"]) if call_row.get("peer_b") else None,
        "room_id": int(call_row["room_id"]) if call_row.get("room_id") else None,
        "room_name": room_name,
        "initiator_id": int(call_row["initiator_id"]),
        "initiator": initiator,
        "status": call_row["status"],
        "started_at": str(call_row["started_at"]),
        "answered_at": str(call_row["answered_at"]) if call_row.get("answered_at") else None,
        "participants": participants,
    }


def _update_call_chat_message(db: DBAdapter, call_row: Dict[str, Any], summary_text: str, final_status: str) -> None:
    call_id = call_row["id"]
    if call_row["scope_type"] == "room":
        rows = db.fetch_all(
            "SELECT id, metadata FROM messages WHERE room_id = %s AND msg_type = 'call' ORDER BY id DESC LIMIT 15",
            (call_row["room_id"],),
        )
    else:
        pa, pb = int(call_row["peer_a"]), int(call_row["peer_b"])
        rows = db.fetch_all(
            """SELECT id, metadata FROM messages
               WHERE room_id IS NULL AND msg_type = 'call'
                 AND ((sender = %s AND recipient = %s) OR (sender = %s AND recipient = %s))
               ORDER BY id DESC LIMIT 15""",
            (pa, pb, pb, pa),
        )
    for r in rows:
        meta = json_loads(r.get("metadata"), {})
        if meta.get("call_id") == call_id:
            meta["status"] = final_status
            db.execute(
                "UPDATE messages SET body = %s, metadata = %s WHERE id = %s",
                (summary_text, json.dumps(meta), r["id"]),
            )
            hub.push_sync(
                _call_targets(db, call_row),
                "message:edit",
                {"message_id": int(r["id"]), "body": summary_text, "metadata": meta},
            )
            break


def _finish_call(db: DBAdapter, call_row: Dict[str, Any], reason: str = "ended") -> None:
    now_iso = utc_now_iso()
    db.execute(
        "UPDATE chat_calls SET status = 'ended', ended_at = %s WHERE id = %s",
        (now_iso, call_row["id"]),
    )
    db.execute(
        "UPDATE chat_call_participants SET left_at = %s WHERE call_id = %s AND left_at IS NULL",
        (now_iso, call_row["id"]),
    )
    icon = "🎥" if call_row["call_type"] == "video" else "📞"
    label = "Video-Anruf" if call_row["call_type"] == "video" else "Audio-Anruf"
    if call_row["scope_type"] == "room":
        label = "Gruppen-" + label

    answered = _parse_dt(call_row.get("answered_at"))
    if answered:
        dur = _format_duration(int((datetime.now(timezone.utc) - answered).total_seconds()))
        summary = f"{icon} {label} beendet · {dur}"
    elif reason == "declined":
        summary = f"{icon} {label} abgelehnt"
    elif reason == "missed":
        summary = f"{icon} Verpasster {label}"
    else:
        summary = f"{icon} {label} beendet"

    _update_call_chat_message(db, call_row, summary, reason)
    targets = _call_targets(db, call_row)
    hub.push_sync(
        targets,
        "call:ended",
        {"call_id": call_row["id"], "reason": reason, "summary": summary},
    )


def cleanup_stale_calls(db: DBAdapter) -> None:
    open_calls = db.fetch_all("SELECT * FROM chat_calls WHERE status IN ('ringing', 'active')")
    now = datetime.now(timezone.utc)
    for c in open_calls:
        started = _parse_dt(c.get("started_at"))
        parts = _active_participants(db, c["id"])
        if c["status"] == "ringing" and started and (now - started) > timedelta(seconds=65):
            _finish_call(db, c, reason="missed")
        elif len(parts) == 0:
            _finish_call(db, c, reason="ended")


def build_calls_router(require_auth: Callable[[Request, DBAdapter], Dict[str, Any]]) -> APIRouter:
    router = APIRouter(prefix="/api/calls", tags=["calls"])

    @router.post("/start")
    def start_call(payload: StartCallPayload, request: Request):
        if payload.scope_type not in ("direct", "room"):
            raise HTTPException(400, "Ungültiger Anruftyp.")
        if payload.call_type not in ("audio", "video"):
            raise HTTPException(400, "call_type muss 'audio' oder 'video' sein.")

        with get_db() as db:
            me = require_auth(request, db)
            me_id = int(me["id"])
            cleanup_stale_calls(db)

            if payload.scope_type == "direct":
                peer_id = int(payload.target_id)
                if peer_id == me_id:
                    raise HTTPException(400, "Du kannst dich nicht selbst anrufen.")
                peer = db.fetch_one("SELECT id FROM accounts WHERE id = %s", (peer_id,))
                if not peer:
                    raise HTTPException(404, "Kontakt nicht gefunden.")
                pa, pb = min(me_id, peer_id), max(me_id, peer_id)
                existing = db.fetch_one(
                    """SELECT * FROM chat_calls
                       WHERE scope_type = 'direct' AND peer_a = %s AND peer_b = %s
                         AND status IN ('ringing', 'active')
                       ORDER BY started_at DESC LIMIT 1""",
                    (pa, pb),
                )
                room_id = None
            else:
                room_id = int(payload.target_id)
                member = db.fetch_one(
                    "SELECT 1 AS ok FROM chat_room_members WHERE room_id = %s AND account_id = %s",
                    (room_id, me_id),
                )
                if not member:
                    raise HTTPException(403, "Kein Mitglied dieser Gruppe.")
                pa, pb = None, None
                existing = db.fetch_one(
                    """SELECT * FROM chat_calls
                       WHERE scope_type = 'room' AND room_id = %s
                         AND status IN ('ringing', 'active')
                       ORDER BY started_at DESC LIMIT 1""",
                    (room_id,),
                )

            now_iso = utc_now_iso()
            video_on = payload.call_type == "video"

            if existing:
                call_id = existing["id"]
                part = db.fetch_one(
                    "SELECT 1 AS ok FROM chat_call_participants WHERE call_id = %s AND account_id = %s",
                    (call_id, me_id),
                )
                if part:
                    db.execute(
                        """UPDATE chat_call_participants
                           SET left_at = NULL, muted = %s, video_enabled = %s, screen_sharing = %s, last_seen = %s
                           WHERE call_id = %s AND account_id = %s""",
                        (False, video_on, False, now_iso, call_id, me_id),
                    )
                else:
                    db.execute(
                        """INSERT INTO chat_call_participants(call_id, account_id, joined_at, muted, video_enabled, screen_sharing, last_seen)
                           VALUES (%s, %s, %s, %s, %s, %s, %s)""",
                        (call_id, me_id, now_iso, False, video_on, False, now_iso),
                    )
                if existing["status"] == "ringing" and int(existing["initiator_id"]) != me_id:
                    db.execute(
                        "UPDATE chat_calls SET status = 'active', answered_at = %s WHERE id = %s",
                        (now_iso, call_id),
                    )
                call_row = db.fetch_one("SELECT * FROM chat_calls WHERE id = %s", (call_id,))
                serialized = _serialize_call(db, call_row)
                hub.push_sync(
                    _call_targets(db, call_row),
                    "call:participant_joined",
                    {"call": serialized, "account_id": me_id},
                )
                return {"call": serialized, "ice_servers": _ice_servers(db), "joined_existing": True}

            call_id = secrets.token_hex(16)
            initial_status = "ringing"
            db.execute(
                """INSERT INTO chat_calls(id, call_type, scope_type, peer_a, peer_b, room_id, initiator_id, status, started_at)
                   VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)""",
                (call_id, payload.call_type, payload.scope_type, pa, pb, room_id, me_id, initial_status, now_iso),
            )
            db.execute(
                """INSERT INTO chat_call_participants(call_id, account_id, joined_at, muted, video_enabled, screen_sharing, last_seen)
                   VALUES (%s, %s, %s, %s, %s, %s, %s)""",
                (call_id, me_id, now_iso, False, video_on, False, now_iso),
            )

            call_row = db.fetch_one("SELECT * FROM chat_calls WHERE id = %s", (call_id,))
            serialized = _serialize_call(db, call_row)
            targets = _call_targets(db, call_row)

            # Log live call message in conversation stream
            icon = "🎥" if video_on else "📞"
            label = "Video-Anruf" if video_on else "Audio-Anruf"
            if payload.scope_type == "room":
                label = "Gruppen-" + label
            msg_body = f"{icon} {label} läuft …"
            meta_json = json.dumps(
                {
                    "call_id": call_id,
                    "call_type": payload.call_type,
                    "scope_type": payload.scope_type,
                    "status": "ringing",
                }
            )
            msg_recipient = int(payload.target_id) if payload.scope_type == "direct" else None
            msg_id = db.insert_id(
                """INSERT INTO messages(sender, recipient, room_id, body, sent_at, msg_type, source_platform, metadata)
                   VALUES (%s, %s, %s, %s, %s, 'call', 'sal-chat', %s)""",
                (me_id, msg_recipient, room_id, msg_body, now_iso, meta_json),
            )

            hub.push_sync(
                targets,
                "message:new",
                {
                    "scope_type": payload.scope_type,
                    "peer_id": int(payload.target_id) if payload.scope_type == "direct" else None,
                    "room_id": room_id,
                    "message_id": int(msg_id),
                },
            )
            ring_targets = [t for t in targets if t != me_id]
            hub.push_sync(ring_targets, "call:incoming", {"call": serialized})

            return {"call": serialized, "ice_servers": _ice_servers(db), "joined_existing": False}

    @router.post("/{call_id}/join")
    def join_call(call_id: str, payload: JoinCallPayload, request: Request):
        with get_db() as db:
            me = require_auth(request, db)
            me_id = int(me["id"])
            call_row = db.fetch_one("SELECT * FROM chat_calls WHERE id = %s", (call_id,))
            if not call_row or call_row["status"] == "ended":
                raise HTTPException(404, "Anruf ist bereits beendet.")
            if not _user_can_access_call(db, call_row, me_id):
                raise HTTPException(403, "Kein Zugriff auf diesen Anruf.")

            now_iso = utc_now_iso()
            if call_row["status"] == "ringing":
                db.execute(
                    "UPDATE chat_calls SET status = 'active', answered_at = coalesce(answered_at, %s) WHERE id = %s",
                    (now_iso, call_id),
                )
                icon = "🎥" if call_row["call_type"] == "video" else "📞"
                label = "Video-Anruf" if call_row["call_type"] == "video" else "Audio-Anruf"
                if call_row["scope_type"] == "room":
                    label = "Gruppen-" + label
                _update_call_chat_message(db, call_row, f"{icon} {label} aktiv", "active")

            existing_part = db.fetch_one(
                "SELECT 1 AS ok FROM chat_call_participants WHERE call_id = %s AND account_id = %s",
                (call_id, me_id),
            )
            if existing_part:
                db.execute(
                    """UPDATE chat_call_participants
                       SET left_at = NULL, muted = %s, video_enabled = %s, last_seen = %s
                       WHERE call_id = %s AND account_id = %s""",
                    (payload.muted, payload.video_enabled, now_iso, call_id, me_id),
                )
            else:
                db.execute(
                    """INSERT INTO chat_call_participants(call_id, account_id, joined_at, muted, video_enabled, screen_sharing, last_seen)
                       VALUES (%s, %s, %s, %s, %s, %s, %s)""",
                    (call_id, me_id, now_iso, payload.muted, payload.video_enabled, False, now_iso),
                )

            call_row = db.fetch_one("SELECT * FROM chat_calls WHERE id = %s", (call_id,))
            serialized = _serialize_call(db, call_row)
            hub.push_sync(
                _call_targets(db, call_row),
                "call:participant_joined",
                {"call": serialized, "account_id": me_id},
            )
            return {"call": serialized, "ice_servers": _ice_servers(db)}

    @router.post("/{call_id}/signal")
    def signal_call(call_id: str, payload: SignalCallPayload, request: Request):
        if payload.kind not in ("offer", "answer", "ice", "renegotiate"):
            raise HTTPException(400, "Ungültiges Signal.")
        with get_db() as db:
            me = require_auth(request, db)
            me_id = int(me["id"])
            call_row = db.fetch_one("SELECT * FROM chat_calls WHERE id = %s", (call_id,))
            if not call_row or call_row["status"] == "ended":
                raise HTTPException(404, "Anruf beendet.")
            targets = _call_targets(db, call_row)
            if me_id not in targets or int(payload.to_id) not in targets:
                raise HTTPException(403, "Teilnehmer nicht im Anruf.")

            now_iso = utc_now_iso()
            sig_id = db.insert_id(
                """INSERT INTO chat_call_signals(call_id, from_id, to_id, kind, payload, created_at)
                   VALUES (%s, %s, %s, %s, %s, %s)""",
                (call_id, me_id, int(payload.to_id), payload.kind, json.dumps(payload.payload), now_iso),
            )
            db.execute(
                "UPDATE chat_call_participants SET last_seen = %s WHERE call_id = %s AND account_id = %s",
                (now_iso, call_id, me_id),
            )
            sig_obj = {
                "id": int(sig_id),
                "call_id": call_id,
                "from_id": me_id,
                "to_id": int(payload.to_id),
                "kind": payload.kind,
                "payload": payload.payload,
            }
            hub.push_sync([int(payload.to_id)], "call:signal", {"signal": sig_obj})
            return {"ok": True, "signal_id": int(sig_id)}

    @router.post("/{call_id}/state")
    def update_call_state(call_id: str, payload: StateCallPayload, request: Request):
        with get_db() as db:
            me = require_auth(request, db)
            me_id = int(me["id"])
            call_row = db.fetch_one("SELECT * FROM chat_calls WHERE id = %s", (call_id,))
            if not call_row or call_row["status"] == "ended":
                raise HTTPException(404, "Anruf beendet.")
            now_iso = utc_now_iso()
            db.execute(
                """UPDATE chat_call_participants
                   SET muted = %s, video_enabled = %s, screen_sharing = %s, last_seen = %s
                   WHERE call_id = %s AND account_id = %s AND left_at IS NULL""",
                (payload.muted, payload.video_enabled, payload.screen_sharing, now_iso, call_id, me_id),
            )
            serialized = _serialize_call(db, call_row)
            hub.push_sync(
                _call_targets(db, call_row),
                "call:state",
                {
                    "call_id": call_id,
                    "account_id": me_id,
                    "muted": payload.muted,
                    "video_enabled": payload.video_enabled,
                    "screen_sharing": payload.screen_sharing,
                    "participants": serialized["participants"],
                },
            )
            return {"ok": True, "call": serialized}

    @router.post("/{call_id}/decline")
    def decline_call(call_id: str, request: Request):
        with get_db() as db:
            me = require_auth(request, db)
            me_id = int(me["id"])
            call_row = db.fetch_one("SELECT * FROM chat_calls WHERE id = %s", (call_id,))
            if not call_row or call_row["status"] == "ended":
                return {"ok": True}
            if not _user_can_access_call(db, call_row, me_id):
                raise HTTPException(403, "Kein Zugriff.")
            if call_row["scope_type"] == "direct":
                _finish_call(db, call_row, reason="declined")
            else:
                hub.push_sync(
                    _call_targets(db, call_row),
                    "call:declined_member",
                    {"call_id": call_id, "account_id": me_id},
                )
            return {"ok": True}

    @router.post("/{call_id}/leave")
    def leave_call(call_id: str, request: Request):
        with get_db() as db:
            me = require_auth(request, db)
            me_id = int(me["id"])
            call_row = db.fetch_one("SELECT * FROM chat_calls WHERE id = %s", (call_id,))
            if not call_row or call_row["status"] == "ended":
                return {"ok": True}
            if not _user_can_access_call(db, call_row, me_id):
                raise HTTPException(403, "Kein Zugriff.")

            now_iso = utc_now_iso()
            db.execute(
                "UPDATE chat_call_participants SET left_at = %s WHERE call_id = %s AND account_id = %s",
                (now_iso, call_id, me_id),
            )
            remaining = _active_participants(db, call_id)
            if call_row["scope_type"] == "direct" or len(remaining) == 0:
                _finish_call(db, call_row, reason="ended")
            else:
                serialized = _serialize_call(db, call_row)
                hub.push_sync(
                    _call_targets(db, call_row),
                    "call:participant_left",
                    {"call": serialized, "account_id": me_id},
                )
            return {"ok": True}

    @router.get("/poll")
    def poll_calls(request: Request, after_signal_id: int = Query(0, ge=0)):
        with get_db() as db:
            me = require_auth(request, db)
            me_id = int(me["id"])
            cleanup_stale_calls(db)

            # Find all active/ringing calls involving me
            direct_calls = db.fetch_all(
                """SELECT * FROM chat_calls
                   WHERE scope_type = 'direct' AND (peer_a = %s OR peer_b = %s)
                     AND status IN ('ringing', 'active')""",
                (me_id, me_id),
            )
            room_calls = db.fetch_all(
                """SELECT c.* FROM chat_calls c
                   JOIN chat_room_members m ON m.room_id = c.room_id
                   WHERE c.scope_type = 'room' AND m.account_id = %s
                     AND c.status IN ('ringing', 'active')""",
                (me_id,),
            )
            calls = [_serialize_call(db, c) for c in (direct_calls + room_calls)]
            signals_raw = db.fetch_all(
                """SELECT id, call_id, from_id, to_id, kind, payload
                   FROM chat_call_signals
                   WHERE to_id = %s AND id > %s
                   ORDER BY id ASC LIMIT 120""",
                (me_id, after_signal_id),
            )
            signals = [
                {
                    "id": int(s["id"]),
                    "call_id": s["call_id"],
                    "from_id": int(s["from_id"]),
                    "to_id": int(s["to_id"]),
                    "kind": s["kind"],
                    "payload": json_loads(s["payload"], {}),
                }
                for s in signals_raw
            ]
            return {"calls": calls, "signals": signals, "ice_servers": _ice_servers(db)}

    return router
