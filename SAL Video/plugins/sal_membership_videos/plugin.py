"""SAL Kanal-Mitgliedschafts-Videos — Vorab-Release, Exklusiv-Countdown & Kanal-Raum."""
import datetime as dt
import html
import mimetypes
import os
import re
import time
from pathlib import Path
from typing import Any, Dict, Optional

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, Response
from pydantic import BaseModel, Field

PLUGIN_DIR = Path(__file__).resolve().parent
DATA_DIR = Path(os.environ.get("SAL_VIDEO_DATA_DIR", "/data")).resolve()

PLUGIN_META = {
    "id": "sal_membership_videos",
    "name": "SAL Kanal-Mitgliedschafts-Videos",
    "version": "1.0.1",
    "description": (
        "Videos für bestimmte Kanal-Mitgliedschaften freigeben, Vorab-Zugang vs. Mitglieder-Countdown "
        "bei geplanten Veröffentlichungen steuern und Mitglieder-Videos im Kanal-Raum anzeigen."
    ),
    "route_prefixes": (
        "/api/membership-videos",
        "/membership-videos/",
    ),
}


class RulePayload(BaseModel):
    enabled: bool = True
    tier_id: int = 0
    release_mode: str = Field("public_early_access", pattern=r"^(public_early_access|members_only_release)$")
    show_in_channel_room: bool = True


class TierPayload(BaseModel):
    name: str = Field(..., min_length=1, max_length=60)
    level: int = Field(1, ge=1, le=99)


def _is_plugin_enabled(database) -> bool:
    try:
        from module_manager import is_module_enabled
        with database() as db:
            return bool(is_module_enabled(db, PLUGIN_META["id"]))
    except Exception:
        return True


def _ensure_tables(db) -> None:
    db.execute(
        """CREATE TABLE IF NOT EXISTS sal_mv_tiers (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            channel_id INTEGER NOT NULL,
            name TEXT NOT NULL,
            level INTEGER NOT NULL DEFAULT 1,
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        )"""
    )
    db.execute(
        """CREATE TABLE IF NOT EXISTS sal_mv_user_tiers (
            channel_id INTEGER NOT NULL,
            user_id INTEGER NOT NULL,
            tier_id INTEGER NOT NULL,
            assigned_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            PRIMARY KEY (channel_id, user_id)
        )"""
    )
    db.execute(
        """CREATE TABLE IF NOT EXISTS sal_mv_video_rules (
            video_id TEXT PRIMARY KEY,
            tier_id INTEGER NOT NULL DEFAULT 0,
            release_mode TEXT NOT NULL DEFAULT 'public_early_access',
            show_in_channel_room INTEGER NOT NULL DEFAULT 1,
            enabled INTEGER NOT NULL DEFAULT 1,
            updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        )"""
    )


def _can_manage_video(db, request: Request, user, video_id: str) -> bool:
    if not user:
        return False
    if bool(user["is_admin"] or request.session.get("admin_until", 0) > time.time()):
        return True
    row = db.execute(
        "SELECT c.user_id AS owner_id, v.channel_id FROM videos v JOIN channels c ON c.id = v.channel_id WHERE v.id = ?",
        (video_id,),
    ).fetchone()
    if not row:
        return False
    if int(row["owner_id"]) == int(user["id"]):
        return True
    try:
        m = db.execute(
            "SELECT 1 FROM channel_members WHERE channel_id = ? AND user_id = ?",
            (int(row["channel_id"]), int(user["id"])),
        ).fetchone()
        if m:
            return True
    except Exception:
        pass
    return False


def _is_video_scheduled_future(vrow: Dict[str, Any]) -> bool:
    for col in ("scheduled_at", "publish_at", "release_at", "premiere_at"):
        val = vrow.get(col)
        if not val:
            continue
        s = str(val).strip().replace("Z", "+00:00")
        try:
            parsed = dt.datetime.fromisoformat(s)
            now = dt.datetime.now(parsed.tzinfo) if parsed.tzinfo else dt.datetime.now()
            if parsed > now:
                return True
        except Exception:
            pass
    return False


def _user_meets_tier(db, user, channel_id: int, required_tier_id: int) -> bool:
    if not user:
        return False
    uid = int(user["id"])
    # Kanal-Inhaber oder Admin hat immer Zugriff
    try:
        crow = db.execute("SELECT user_id FROM channels WHERE id = ?", (channel_id,)).fetchone()
        if crow and int(crow["user_id"]) == uid:
            return True
    except Exception:
        pass
    if bool(user.get("is_admin")):
        return True

    # Prüfen, ob Nutzer Mitglied im Kanal ist (channel_members oder sal_mv_user_tiers)
    is_member = False
    try:
        cm = db.execute(
            "SELECT 1 FROM channel_members WHERE channel_id = ? AND user_id = ?",
            (channel_id, uid),
        ).fetchone()
        if cm:
            is_member = True
    except Exception:
        pass

    ut = db.execute(
        "SELECT tier_id FROM sal_mv_user_tiers WHERE channel_id = ? AND user_id = ?",
        (channel_id, uid),
    ).fetchone()
    if ut:
        is_member = True

    if not is_member:
        return False
    if not required_tier_id:
        return True

    req_t = db.execute("SELECT level FROM sal_mv_tiers WHERE id = ?", (required_tier_id,)).fetchone()
    if not req_t:
        return True
    if not ut:
        return False
    user_t = db.execute("SELECT level FROM sal_mv_tiers WHERE id = ?", (int(ut["tier_id"]),)).fetchone()
    if not user_t:
        return False
    return int(user_t["level"]) >= int(req_t["level"])


def _is_excluded_path(path: str, prefix: str) -> bool:
    norm = path
    if prefix and (norm == prefix or norm.startswith(prefix + "/")):
        norm = norm[len(prefix):] or "/"
    if norm.startswith(("/api/", "/internal/", "/embed/", "/media/", "/membership-videos/")):
        return True
    return False


def _inject_assets(html_text: str, prefix: str) -> str:
    if "/membership-videos/membership.js" in html_text:
        return html_text
    tags = (
        f'<link rel="stylesheet" href="{html.escape(prefix, quote=True)}/membership-videos/membership.css?v=1.0.1">'
        f'<script src="{html.escape(prefix, quote=True)}/membership-videos/membership.js?v=1.0.1" defer></script>'
    )
    if "</body>" in html_text:
        return html_text.replace("</body>", tags + "</body>", 1)
    return html_text + tags


def register_plugin(app, database, current, page, prefix="/SALVideos"):
    router = APIRouter()
    try:
        with database() as db:
            _ensure_tables(db)
    except Exception:
        pass

    for route in list(getattr(app.router, "routes", [])):
        rpath = getattr(route, "path", "")
        methods = getattr(route, "methods", set()) or set()
        if "GET" not in methods or not rpath:
            continue
        if _is_excluded_path(rpath, prefix):
            continue
        if getattr(route, "_sal_membership_videos_hooked", False):
            continue
        orig_app = getattr(route, "app", None)
        if orig_app is None:
            continue

        def _make_wrapped(wrapped_orig):
            async def mv_wrapped(scope, receive, send):
                if scope.get("type") != "http" or not _is_plugin_enabled(database):
                    await wrapped_orig(scope, receive, send)
                    return

                start_message = None
                chunks = []

                async def capture_send(message):
                    nonlocal start_message
                    if message["type"] == "http.response.start":
                        start_message = message
                    elif message["type"] == "http.response.body":
                        chunks.append(message.get("body", b""))
                        if not message.get("more_body", False):
                            raw = b"".join(chunks)
                            status = start_message.get("status", 200) if start_message else 200
                            headers = list(start_message.get("headers", [])) if start_message else []
                            ctype = ""
                            for k, v in headers:
                                if k.lower() == b"content-type":
                                    ctype = v.decode("latin1", errors="ignore").lower()
                                    break

                            if status == 200 and "text/html" in ctype:
                                try:
                                    text = raw.decode("utf-8")
                                    if "</body>" in text or "<main" in text:
                                        patched = _inject_assets(text, prefix)
                                        raw = patched.encode("utf-8")
                                        headers = [(k, v) for k, v in headers if k.lower() != b"content-length"]
                                        headers.append((b"content-length", str(len(raw)).encode("ascii")))
                                        start_message = {**start_message, "headers": headers}
                                except Exception:
                                    pass
                            if start_message is not None:
                                await send(start_message)
                            await send({"type": "http.response.body", "body": raw, "more_body": False})
                    else:
                        await send(message)

                await wrapped_orig(scope, receive, capture_send)

            return mv_wrapped

        route.app = _make_wrapped(orig_app)
        route._sal_membership_videos_hooked = True

    @router.get("/membership-videos/membership.css")
    def mv_css():
        f = PLUGIN_DIR / "membership.css"
        if not f.is_file():
            raise HTTPException(404)
        return Response(content=f.read_text(encoding="utf-8"), media_type="text/css; charset=utf-8")

    @router.get("/membership-videos/membership.js")
    def mv_js():
        f = PLUGIN_DIR / "membership.js"
        if not f.is_file():
            raise HTTPException(404)
        return Response(content=f.read_text(encoding="utf-8"), media_type="application/javascript; charset=utf-8")

    @router.get("/api/membership-videos/status/{video_id}")
    def api_mv_status(video_id: str, request: Request):
        if not re.fullmatch(r"[a-f0-9]{32}", video_id):
            raise HTTPException(404)
        user = current(request)
        with database() as db:
            _ensure_tables(db)
            rule = db.execute("SELECT * FROM sal_mv_video_rules WHERE video_id = ?", (video_id,)).fetchone()
            if not rule or not int(rule["enabled"]):
                return JSONResponse({"ok": True, "enabled": False})
            vrow = db.execute("SELECT * FROM videos WHERE id = ?", (video_id,)).fetchone()
            if not vrow:
                raise HTTPException(404)
            vdict = dict(vrow)
            channel_id = int(vdict["channel_id"])
            req_tier = int(rule["tier_id"] or 0)
            tier_name = "Alle Kanal-Mitglieder"
            if req_tier:
                tr = db.execute("SELECT name FROM sal_mv_tiers WHERE id = ?", (req_tier,)).fetchone()
                if tr:
                    tier_name = str(tr["name"])

            is_future = _is_video_scheduled_future(vdict)
            eligible = _user_meets_tier(db, dict(user) if user else None, channel_id, req_tier)
            mode = str(rule["release_mode"] or "public_early_access")

            if mode == "public_early_access":
                # Öffentlicher Release: Mitglieder dürfen vor Release schauen, Nicht-Mitglieder erst nach Release
                can_watch_now = eligible or (not is_future)
                bypass_countdown = eligible and is_future
                show_countdown_only = (not eligible) and is_future
            else:
                # Mitglieder-Release: Nur für Mitglieder, und vor Release gilt der Countdown auch für sie
                can_watch_now = eligible and (not is_future)
                bypass_countdown = False
                show_countdown_only = eligible and is_future

        return JSONResponse(
            {
                "ok": True,
                "enabled": True,
                "tier_id": req_tier,
                "tier_name": tier_name,
                "release_mode": mode,
                "is_future": is_future,
                "eligible": eligible,
                "can_watch_now": can_watch_now,
                "bypass_countdown": bypass_countdown,
                "show_countdown_only": show_countdown_only,
            },
            headers={"Cache-Control": "no-store"},
        )

    @router.get("/api/membership-videos/media/{video_id}")
    def api_mv_media(video_id: str, request: Request):
        if not re.fullmatch(r"[a-f0-9]{32}", video_id):
            raise HTTPException(404)
        user = current(request)
        with database() as db:
            _ensure_tables(db)
            rule = db.execute("SELECT * FROM sal_mv_video_rules WHERE video_id = ? AND enabled = 1", (video_id,)).fetchone()
            vrow = db.execute("SELECT * FROM videos WHERE id = ?", (video_id,)).fetchone()
            if not rule or not vrow:
                raise HTTPException(404)
            vdict = dict(vrow)
            eligible = _user_meets_tier(db, dict(user) if user else None, int(vdict["channel_id"]), int(rule["tier_id"] or 0))
            is_future = _is_video_scheduled_future(vdict)
            mode = str(rule["release_mode"] or "public_early_access")

            if not eligible:
                raise HTTPException(403, "Kanal-Mitgliedschaft erforderlich.")
            if mode == "members_only_release" and is_future:
                raise HTTPException(403, "Noch nicht veröffentlicht (Mitglieder-Countdown aktiv).")
            fname = str(vdict.get("filename") or "")

        vdir = (DATA_DIR / "videos").resolve()
        fpath = (vdir / fname).resolve()
        if not fname or vdir not in fpath.parents or not fpath.is_file():
            raise HTTPException(404, "Videodatei nicht vorhanden.")
        mime, _ = mimetypes.guess_type(str(fpath))
        return FileResponse(str(fpath), media_type=mime or "video/mp4")

    @router.get("/api/membership-videos/channel/{channel_ref}")
    def api_mv_channel(channel_ref: str):
        with database() as db:
            _ensure_tables(db)
            if channel_ref.isdigit():
                crow = db.execute("SELECT id FROM channels WHERE id = ?", (int(channel_ref),)).fetchone()
            else:
                cols = {r["name"] for r in db.execute("PRAGMA table_info(channels)").fetchall()}
                cand_cols = [c for c in ("slug", "name", "title", "handle") if c in cols]
                clean_ref = channel_ref.lstrip("@").strip()
                crow = None
                if cand_cols:
                    where = " OR ".join(f"lower({c}) = lower(?)" for c in cand_cols)
                    crow = db.execute(f"SELECT id FROM channels WHERE {where}", tuple([clean_ref] * len(cand_cols))).fetchone()
            if not crow:
                return JSONResponse({"ok": True, "videos": []})
            cid = int(crow["id"])
            rows = db.execute(
                """SELECT v.id, v.title, v.thumbnail, r.release_mode, r.tier_id, t.name AS tier_name
                   FROM sal_mv_video_rules r
                   JOIN videos v ON v.id = r.video_id
                   LEFT JOIN sal_mv_tiers t ON t.id = r.tier_id
                   WHERE v.channel_id = ? AND r.enabled = 1 AND r.show_in_channel_room = 1
                   ORDER BY r.updated_at DESC LIMIT 24""",
                (cid,),
            ).fetchall()
        return JSONResponse({"ok": True, "videos": [dict(r) for r in rows]}, headers={"Cache-Control": "no-store"})

    @router.get("/api/membership-videos/rule/{video_id}")
    def api_mv_get_rule(video_id: str, request: Request):
        if not re.fullmatch(r"[a-f0-9]{32}", video_id):
            raise HTTPException(404)
        user = current(request)
        with database() as db:
            if not _can_manage_video(db, request, user, video_id):
                raise HTTPException(403, "Keine Berechtigung.")
            _ensure_tables(db)
            vrow = db.execute("SELECT channel_id FROM videos WHERE id = ?", (video_id,)).fetchone()
            if not vrow:
                raise HTTPException(404)
            rule = db.execute("SELECT * FROM sal_mv_video_rules WHERE video_id = ?", (video_id,)).fetchone()
            tiers = db.execute(
                "SELECT id, name, level FROM sal_mv_tiers WHERE channel_id = ? ORDER BY level ASC, id ASC",
                (int(vrow["channel_id"]),),
            ).fetchall()
        return JSONResponse({"ok": True, "rule": dict(rule) if rule else {}, "tiers": [dict(t) for t in tiers]})

    @router.post("/api/membership-videos/rule/{video_id}")
    def api_mv_save_rule(video_id: str, payload: RulePayload, request: Request):
        if not re.fullmatch(r"[a-f0-9]{32}", video_id):
            raise HTTPException(404)
        user = current(request)
        with database() as db:
            if not _can_manage_video(db, request, user, video_id):
                raise HTTPException(403, "Keine Berechtigung.")
            _ensure_tables(db)
            db.execute(
                """INSERT INTO sal_mv_video_rules (video_id, tier_id, release_mode, show_in_channel_room, enabled, updated_at)
                   VALUES (?, ?, ?, ?, ?, CURRENT_TIMESTAMP)
                   ON CONFLICT(video_id) DO UPDATE SET
                     tier_id = excluded.tier_id,
                     release_mode = excluded.release_mode,
                     show_in_channel_room = excluded.show_in_channel_room,
                     enabled = excluded.enabled,
                     updated_at = CURRENT_TIMESTAMP""",
                (
                    video_id,
                    int(payload.tier_id),
                    payload.release_mode,
                    1 if payload.show_in_channel_room else 0,
                    1 if payload.enabled else 0,
                ),
            )
        return JSONResponse({"ok": True})

    @router.post("/api/membership-videos/tiers/{video_id}")
    def api_mv_create_tier(video_id: str, payload: TierPayload, request: Request):
        if not re.fullmatch(r"[a-f0-9]{32}", video_id):
            raise HTTPException(404)
        user = current(request)
        with database() as db:
            if not _can_manage_video(db, request, user, video_id):
                raise HTTPException(403, "Keine Berechtigung.")
            _ensure_tables(db)
            vrow = db.execute("SELECT channel_id FROM videos WHERE id = ?", (video_id,)).fetchone()
            if not vrow:
                raise HTTPException(404)
            db.execute(
                "INSERT INTO sal_mv_tiers (channel_id, name, level) VALUES (?, ?, ?)",
                (int(vrow["channel_id"]), payload.name.strip()[:60], int(payload.level)),
            )
        return JSONResponse({"ok": True})

    app.include_router(router)
