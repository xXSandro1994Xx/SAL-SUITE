"""Sing einen Song – Online-Karaoke Livestream Modul für SAL Videos.

Livestream-Format für gemeinsames und abwechselndes Online-Karaoke:
- Aktive Sänger (Solo oder Duett/Gruppe) stehen immer groß im Vordergrund.
- Musikquellen: YouTube, SAL Music, eigener oder öffentlicher SAL-Kanal, sowie direkter Upload (WAV, MP3, M4A, OGG, FLAC, MP4, WebM).
- Multi-Peer WebRTC-Signaling für Solo & gleichzeitiges Duett/Gruppen-Singen, Live-Lyrics, Applaus, Chat & Bestenliste.
"""
from __future__ import annotations

import json
import re
import secrets
import time
from contextlib import closing
from html import escape
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from fastapi import HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse

from modules import karaoke_sources as ksources
from modules.karaoke_processor import read_track_meta

_CODE_RE = re.compile(r"^[A-Z0-9]{4,12}$")
_VID_RE = re.compile(r"^[A-Za-z0-9_.:-]{1,80}$")
_PEER_RE = re.compile(r"^[A-Za-z0-9_-]{4,48}$")
_UPLOAD_FILE_RE = re.compile(r"^[a-f0-9]{16,32}\.(wav|mp3|m4a|aac|ogg|opus|flac|mp4|webm|mov)$")
_ALLOWED_REACTIONS = {"👏", "🔥", "⭐", "❤️", "🎤", "🎉"}
_ALLOWED_SOURCES = {"karaoke", "channel_video", "youtube", "sal_music", "upload_audio", "upload_video"}
_AUDIO_EXTS = {".wav", ".mp3", ".m4a", ".aac", ".ogg", ".opus", ".flac"}
_VIDEO_EXTS = {".mp4", ".webm", ".mov"}
_MAX_UPLOAD_BYTES = 150 * 1024 * 1024  # 150 MB (auch für Video-Uploads)


def _user_dict(user: Any) -> Optional[Dict[str, Any]]:
    if not user:
        return None
    if isinstance(user, dict):
        return user
    try:
        return dict(user)
    except Exception:
        return None


def _user_name(user: Optional[Dict[str, Any]], fallback: str = "Gast") -> str:
    if not user:
        return fallback
    return str(user.get("username") or user.get("display_name") or f"User {user.get('id', '')}").strip() or fallback


def _ensure_column(db, table: str, column: str, definition: str) -> None:
    try:
        cols = {r["name"] for r in db.execute(f"PRAGMA table_info({table})").fetchall()}
        if column not in cols:
            db.execute(f"ALTER TABLE {table} ADD COLUMN {column} {definition}")
    except Exception:
        try:
            db.execute(f"ALTER TABLE {table} ADD COLUMN IF NOT EXISTS {column} {definition}")
        except Exception:
            pass


def _parse_json_list(raw: Any) -> List[Dict[str, Any]]:
    if isinstance(raw, list):
        return [x for x in raw if isinstance(x, dict)]
    if not raw:
        return []
    try:
        val = json.loads(str(raw))
        return [x for x in val if isinstance(x, dict)] if isinstance(val, list) else []
    except Exception:
        return []


def setup_sing_live(db) -> None:
    db.execute(
        """
        CREATE TABLE IF NOT EXISTS sing_live_rooms (
            code TEXT PRIMARY KEY,
            title TEXT NOT NULL,
            host_user_id INTEGER NOT NULL,
            host_name TEXT NOT NULL,
            channel_id INTEGER NOT NULL DEFAULT 0,
            visibility TEXT NOT NULL DEFAULT 'public',
            status TEXT NOT NULL DEFAULT 'live',
            mode TEXT NOT NULL DEFAULT 'rotation',
            active_queue_id TEXT NOT NULL DEFAULT '',
            active_video_id TEXT NOT NULL DEFAULT '',
            active_source_type TEXT NOT NULL DEFAULT 'karaoke',
            active_source_ref TEXT NOT NULL DEFAULT '',
            active_song_title TEXT NOT NULL DEFAULT '',
            active_song_artist TEXT NOT NULL DEFAULT '',
            active_singer_peer TEXT NOT NULL DEFAULT '',
            active_singer_user_id INTEGER NOT NULL DEFAULT 0,
            active_singer_name TEXT NOT NULL DEFAULT '',
            active_co_singers TEXT NOT NULL DEFAULT '[]',
            playback_state TEXT NOT NULL DEFAULT 'idle',
            playback_offset_sec REAL NOT NULL DEFAULT 0,
            playback_started_ms BIGINT NOT NULL DEFAULT 0,
            vocal_volume INTEGER NOT NULL DEFAULT 15,
            created_at INTEGER NOT NULL,
            updated_at INTEGER NOT NULL
        )
        """
    )
    _ensure_column(db, "sing_live_rooms", "mode", "TEXT NOT NULL DEFAULT 'rotation'")
    _ensure_column(db, "sing_live_rooms", "active_source_type", "TEXT NOT NULL DEFAULT 'karaoke'")
    _ensure_column(db, "sing_live_rooms", "active_source_ref", "TEXT NOT NULL DEFAULT ''")
    _ensure_column(db, "sing_live_rooms", "active_co_singers", "TEXT NOT NULL DEFAULT '[]'")
    # PostgreSQL: playback_started_ms speichert Unix-Millisekunden (> 2^31) und braucht BIGINT
    try:
        db.execute("ALTER TABLE sing_live_rooms ALTER COLUMN playback_started_ms TYPE BIGINT")
    except Exception:
        pass

    db.execute(
        """
        CREATE TABLE IF NOT EXISTS sing_live_queue (
            id TEXT PRIMARY KEY,
            room_code TEXT NOT NULL,
            video_id TEXT NOT NULL DEFAULT '',
            source_type TEXT NOT NULL DEFAULT 'karaoke',
            source_ref TEXT NOT NULL DEFAULT '',
            song_title TEXT NOT NULL,
            song_artist TEXT NOT NULL DEFAULT '',
            singer_peer TEXT NOT NULL DEFAULT '',
            singer_user_id INTEGER NOT NULL DEFAULT 0,
            singer_name TEXT NOT NULL,
            duet_open INTEGER NOT NULL DEFAULT 0,
            max_singers INTEGER NOT NULL DEFAULT 1,
            co_singers TEXT NOT NULL DEFAULT '[]',
            status TEXT NOT NULL DEFAULT 'waiting',
            score_sum INTEGER NOT NULL DEFAULT 0,
            score_count INTEGER NOT NULL DEFAULT 0,
            created_at INTEGER NOT NULL
        )
        """
    )
    _ensure_column(db, "sing_live_queue", "source_type", "TEXT NOT NULL DEFAULT 'karaoke'")
    _ensure_column(db, "sing_live_queue", "source_ref", "TEXT NOT NULL DEFAULT ''")
    _ensure_column(db, "sing_live_queue", "duet_open", "INTEGER NOT NULL DEFAULT 0")
    _ensure_column(db, "sing_live_queue", "max_singers", "INTEGER NOT NULL DEFAULT 1")
    _ensure_column(db, "sing_live_queue", "co_singers", "TEXT NOT NULL DEFAULT '[]'")
    db.execute("CREATE INDEX IF NOT EXISTS idx_sing_live_queue_room ON sing_live_queue(room_code, created_at)")

    db.execute(
        """
        CREATE TABLE IF NOT EXISTS sing_live_peers (
            peer_id TEXT PRIMARY KEY,
            room_code TEXT NOT NULL,
            user_id INTEGER NOT NULL DEFAULT 0,
            display_name TEXT NOT NULL,
            role TEXT NOT NULL DEFAULT 'viewer',
            cam_active INTEGER NOT NULL DEFAULT 0,
            last_seen INTEGER NOT NULL
        )
        """
    )
    db.execute("CREATE INDEX IF NOT EXISTS idx_sing_live_peers_room ON sing_live_peers(room_code, last_seen)")

    db.execute(
        """
        CREATE TABLE IF NOT EXISTS sing_live_signals (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            room_code TEXT NOT NULL,
            from_peer TEXT NOT NULL,
            to_peer TEXT NOT NULL DEFAULT '*',
            kind TEXT NOT NULL,
            payload TEXT NOT NULL DEFAULT '{}',
            created_at INTEGER NOT NULL
        )
        """
    )
    db.execute("CREATE INDEX IF NOT EXISTS idx_sing_live_signals_room ON sing_live_signals(room_code, id)")

    db.execute(
        """
        CREATE TABLE IF NOT EXISTS sing_live_votes (
            room_code TEXT NOT NULL,
            queue_id TEXT NOT NULL,
            voter_peer TEXT NOT NULL,
            stars INTEGER NOT NULL,
            created_at INTEGER NOT NULL,
            PRIMARY KEY (room_code, queue_id, voter_peer)
        )
        """
    )


def _now_s() -> int:
    return int(time.time())


def _now_ms() -> int:
    return int(time.time() * 1000)


def _clean_code(code: str) -> str:
    c = (code or "").strip().upper()
    if not _CODE_RE.match(c):
        raise HTTPException(404, "Online-Karaoke-Raum nicht gefunden.")
    return c


def _clean_peer(peer_id: str) -> str:
    p = (peer_id or "").strip()
    if not _PEER_RE.match(p):
        raise HTTPException(422, "Ungültige Teilnehmer-ID.")
    return p


def _list_channel_videos(
    db,
    videos_dir: Path,
    user: Optional[Dict[str, Any]],
    scope: str = "public",
    query: str = "",
    karaoke_only: bool = False,
    limit: int = 80,
) -> List[Dict[str, Any]]:
    """Liefert Videos aus eigenem Kanal (inkl. privat) oder öffentlichen Kanälen."""
    q = (query or "").strip().lower()
    if scope == "mine":
        if not user:
            return []
        uid = int(user["id"])
        rows = db.execute(
            """
            SELECT v.id, v.title, COALESCE(v.visibility, 'private') AS visibility,
                   COALESCE(c.title, '') AS channel_title, COALESCE(c.id, 0) AS channel_id
            FROM videos v
            JOIN channels c ON c.id = v.channel_id
            WHERE c.user_id = ? AND COALESCE(v.visibility, 'private') != 'deleted'
              AND COALESCE(v.is_movie, 0) = 0
            ORDER BY v.id DESC
            LIMIT 400
            """,
            (uid,),
        ).fetchall()
    else:
        rows = db.execute(
            """
            SELECT v.id, v.title, COALESCE(v.visibility, 'public') AS visibility,
                   COALESCE(c.title, '') AS channel_title, COALESCE(c.id, 0) AS channel_id
            FROM videos v
            JOIN channels c ON c.id = v.channel_id
            WHERE COALESCE(v.visibility, 'public') = 'public'
              AND COALESCE(c.channel_visibility, 'public') != 'private'
              AND COALESCE(v.is_movie, 0) = 0
            ORDER BY v.id DESC
            LIMIT 400
            """
        ).fetchall()

    out: List[Dict[str, Any]] = []
    for r in rows:
        vid = str(r["id"])
        title = str(r["title"] or vid)
        ch_title = str(r["channel_title"] or "")
        if q and q not in f"{title} {ch_title}".lower():
            continue
        meta = read_track_meta(videos_dir, vid)
        has_stems = bool(meta.get("has_stems"))
        if karaoke_only and not has_stems:
            continue
        out.append(
            {
                "video_id": vid,
                "source_type": "karaoke" if has_stems else "channel_video",
                "source_ref": vid,
                "title": title,
                "artist": ch_title,
                "visibility": str(r["visibility"] or "public"),
                "has_stems": has_stems,
                "has_lyrics": bool(meta.get("has_lyrics")),
                "mode": str(meta.get("mode") or "light"),
            }
        )
        if len(out) >= limit:
            break
    # Karaoke-aufbereitete Songs zuerst anzeigen
    out.sort(key=lambda x: (0 if x["has_stems"] else 1, 0 if x["has_lyrics"] else 1))
    return out


def _render_sing_live_page(prefix: str, room_code: str, user: Optional[Dict[str, Any]]) -> str:
    html_path = Path(__file__).with_name("sing_live.html")
    raw = html_path.read_text(encoding="utf-8")
    boot = {
        "prefix": prefix,
        "room_code": room_code,
        "user": {
            "id": int(user["id"]),
            "name": _user_name(user),
        }
        if user
        else None,
    }
    return raw.replace("__SING_LIVE_BOOT__", json.dumps(boot, ensure_ascii=False).replace("</", "<\\/")).replace(
        "__PREFIX__", escape(prefix, quote=True)
    )


def install_sing_live(
    app,
    database: Callable,
    current_user: Callable,
    prefix: str,
    videos_dir: Path,
) -> None:
    uploads_root = videos_dir.parent / "sing-live-uploads"

    def _get_user(request: Request) -> Optional[Dict[str, Any]]:
        return _user_dict(current_user(request))

    def _get_room_or_404(db, code: str) -> Dict[str, Any]:
        row = db.execute("SELECT * FROM sing_live_rooms WHERE code=?", (code,)).fetchone()
        if not row:
            raise HTTPException(404, "Online-Karaoke-Raum nicht gefunden.")
        d = dict(row)
        d["active_co_singers_list"] = _parse_json_list(d.get("active_co_singers"))
        if not d.get("active_source_type"):
            d["active_source_type"] = "karaoke"
        if not d.get("active_source_ref"):
            d["active_source_ref"] = d.get("active_video_id") or ""
        return d

    def _require_host(room: Dict[str, Any], user: Optional[Dict[str, Any]]) -> None:
        if not user or int(user["id"]) != int(room["host_user_id"]):
            raise HTTPException(403, "Nur der Host dieses Livestreams darf die Bühne steuern.")

    @app.get("/sing-live")
    def sing_live_lobby(request: Request):
        user = _get_user(request)
        with closing(database()) as db:
            setup_sing_live(db)
        return HTMLResponse(_render_sing_live_page(prefix, "", user), headers={"Cache-Control": "no-store"})

    @app.get("/sing-live/{code}")
    def sing_live_room_page(code: str, request: Request):
        clean = _clean_code(code)
        user = _get_user(request)
        with closing(database()) as db:
            setup_sing_live(db)
        return HTMLResponse(_render_sing_live_page(prefix, clean, user), headers={"Cache-Control": "no-store"})

    @app.get("/api/sing-live/songs")
    def api_sing_live_songs(request: Request, q: str = "", scope: str = "public", karaoke_only: int = 0):
        user = _get_user(request)
        sc = "mine" if scope == "mine" else "public"
        with closing(database()) as db:
            setup_sing_live(db)
            songs = _list_channel_videos(db, videos_dir, user, scope=sc, query=q, karaoke_only=bool(karaoke_only))
        return JSONResponse({"songs": songs, "scope": sc}, headers={"Cache-Control": "no-store"})

    @app.get("/api/sing-live/youtube-search")
    def api_sing_live_youtube_search(q: str = "", mode: str = "karaoke_first"):
        query = (q or "").strip()
        if len(query) < 2:
            return JSONResponse({"items": [], "source": "none"}, headers={"Cache-Control": "no-store"})
        with closing(database()) as db:
            ksources.setup_sources(db)
            api_key = ksources.youtube_api_key(db)
        prio = mode if mode in ("karaoke_first", "official_first", "karaoke_only", "official_only", "none") else "karaoke_first"
        res = ksources.search_youtube(
            api_key,
            query,
            limit=10,
            yt_filter={"priority": prio, "min_duration_sec": 60, "max_duration_sec": 600, "enforce_duration": True},
        )
        return JSONResponse(res, headers={"Cache-Control": "no-store"})

    @app.get("/api/sing-live/uploads/{code}/{filename}")
    def api_sing_live_upload_file(code: str, filename: str):
        clean = _clean_code(code)
        if not _UPLOAD_FILE_RE.fullmatch(filename or ""):
            raise HTTPException(404, "Datei nicht gefunden.")
        path = uploads_root / clean / filename
        if not path.is_file():
            raise HTTPException(404, "Datei nicht gefunden.")
        return FileResponse(path)

    @app.post("/api/sing-live/rooms/{code}/upload")
    async def api_sing_live_upload(code: str, request: Request):
        clean = _clean_code(code)
        form = await request.form()
        up = form.get("file")
        if up is None or not hasattr(up, "read"):
            raise HTTPException(422, "Bitte eine Audio- oder Videodatei auswählen.")
        orig_name = str(getattr(up, "filename", "") or "upload.mp3")
        ext = Path(orig_name).suffix.lower()
        if ext in _AUDIO_EXTS:
            source_type = "upload_audio"
        elif ext in _VIDEO_EXTS:
            source_type = "upload_video"
        else:
            raise HTTPException(
                422,
                "Unterstützte Formate: WAV, MP3, M4A, AAC, OGG, FLAC (Audio) sowie MP4, WebM, MOV (Video).",
            )
        blob = await up.read()
        if not blob:
            raise HTTPException(422, "Die hochgeladene Datei ist leer.")
        if len(blob) > _MAX_UPLOAD_BYTES:
            raise HTTPException(413, "Datei zu groß (max. 150 MB).")

        with closing(database()) as db:
            setup_sing_live(db)
            room = _get_room_or_404(db, clean)
            if room["status"] != "live":
                raise HTTPException(409, "Dieser Livestream ist bereits beendet.")

        room_dir = uploads_root / clean
        room_dir.mkdir(parents=True, exist_ok=True)
        stored_name = secrets.token_hex(12) + ext
        (room_dir / stored_name).write_bytes(blob)
        clean_title = str(form.get("title") or "").strip()[:120] or Path(orig_name).stem[:120] or "Hochgeladener Song"
        return JSONResponse(
            {
                "ok": True,
                "source_type": source_type,
                "source_ref": stored_name,
                "title": clean_title,
                "url": f"{prefix}/api/sing-live/uploads/{clean}/{stored_name}",
            }
        )

    @app.get("/api/sing-live/rooms")
    def api_sing_live_rooms():
        now = _now_s()
        with closing(database()) as db:
            setup_sing_live(db)
            db.execute("DELETE FROM sing_live_peers WHERE last_seen < ?", (now - 45,))
            rows = db.execute(
                """
                SELECT r.*,
                    (SELECT COUNT(*) FROM sing_live_peers p WHERE p.room_code = r.code AND p.last_seen >= ?) AS viewers,
                    (SELECT COUNT(*) FROM sing_live_queue q WHERE q.room_code = r.code AND q.status = 'waiting') AS waiting_count
                FROM sing_live_rooms r
                WHERE r.status = 'live' AND r.visibility = 'public'
                ORDER BY r.updated_at DESC
                LIMIT 30
                """,
                (now - 35,),
            ).fetchall()
            rooms = [dict(r) for r in rows]
        return JSONResponse({"rooms": rooms}, headers={"Cache-Control": "no-store"})

    @app.post("/api/sing-live/rooms")
    async def api_sing_live_create_room(request: Request):
        user = _get_user(request)
        if not user:
            raise HTTPException(401, "Bitte melde dich an, um ein Online-Karaoke-Livestream zu starten.")
        data = await request.json()
        title = str(data.get("title") or "").strip()[:80] or "Sing einen Song – Online-Karaoke Live!"
        visibility = "unlisted" if data.get("visibility") == "unlisted" else "public"
        mode = "open_duet" if data.get("mode") == "open_duet" else "rotation"
        now = _now_s()
        with closing(database()) as db:
            setup_sing_live(db)
            code = "".join(secrets.choice("ABCDEFGHJKLMNPQRSTUVWXYZ23456789") for _ in range(6))
            host_name = _user_name(user)
            db.execute(
                """
                INSERT INTO sing_live_rooms (
                    code, title, host_user_id, host_name, visibility, status, mode,
                    created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, 'live', ?, ?, ?)
                """,
                (code, title, int(user["id"]), host_name, visibility, mode, now, now),
            )
            db.commit()
        return JSONResponse({"ok": True, "code": code, "url": f"{prefix}/sing-live/{code}"})

    @app.post("/api/sing-live/rooms/{code}/end")
    def api_sing_live_end_room(code: str, request: Request):
        clean = _clean_code(code)
        user = _get_user(request)
        now = _now_s()
        with closing(database()) as db:
            setup_sing_live(db)
            room = _get_room_or_404(db, clean)
            _require_host(room, user)
            db.execute(
                "UPDATE sing_live_rooms SET status='ended', playback_state='idle', updated_at=? WHERE code=?",
                (now, clean),
            )
            db.commit()
        return JSONResponse({"ok": True})

    @app.get("/api/sing-live/rooms/{code}/state")
    def api_sing_live_state(code: str, request: Request):
        clean = _clean_code(code)
        user = _get_user(request)
        now = _now_s()
        with closing(database()) as db:
            setup_sing_live(db)
            room = _get_room_or_404(db, clean)
            db.execute("DELETE FROM sing_live_peers WHERE room_code=? AND last_seen < ?", (clean, now - 40))
            db.execute("DELETE FROM sing_live_signals WHERE room_code=? AND created_at < ?", (clean, now - 180))
            db.commit()

            queue_rows = []
            for r in db.execute(
                "SELECT * FROM sing_live_queue WHERE room_code=? ORDER BY created_at ASC",
                (clean,),
            ).fetchall():
                qd = dict(r)
                qd["co_singers_list"] = _parse_json_list(qd.get("co_singers"))
                if not qd.get("source_type"):
                    qd["source_type"] = "karaoke"
                if not qd.get("source_ref"):
                    qd["source_ref"] = qd.get("video_id") or ""
                queue_rows.append(qd)

            peers = [
                dict(r)
                for r in db.execute(
                    "SELECT peer_id, user_id, display_name, role, cam_active, last_seen FROM sing_live_peers WHERE room_code=? ORDER BY last_seen DESC",
                    (clean,),
                ).fetchall()
            ]
            scoreboard = sorted(
                [q for q in queue_rows if q["score_count"] > 0],
                key=lambda x: (x["score_sum"] / max(1, x["score_count"]), x["score_sum"]),
                reverse=True,
            )[:10]

            active_lyrics: List[Dict[str, Any]] = []
            active_has_stems = False
            if room["active_source_type"] in ("karaoke", "channel_video") and room["active_source_ref"]:
                meta = read_track_meta(videos_dir, room["active_source_ref"])
                active_lyrics = meta.get("lyrics") or []
                active_has_stems = bool(meta.get("has_stems"))

            is_host = bool(user and int(user["id"]) == int(room["host_user_id"]))

        return JSONResponse(
            {
                "room": room,
                "is_host": is_host,
                "server_now_ms": _now_ms(),
                "queue": queue_rows,
                "peers": peers,
                "scoreboard": scoreboard,
                "lyrics": active_lyrics,
                "active_has_stems": active_has_stems,
            },
            headers={"Cache-Control": "no-store"},
        )

    @app.post("/api/sing-live/rooms/{code}/heartbeat")
    async def api_sing_live_heartbeat(code: str, request: Request):
        clean = _clean_code(code)
        user = _get_user(request)
        data = await request.json()
        peer_id = _clean_peer(str(data.get("peer_id") or ""))
        cam_active = 1 if data.get("cam_active") else 0
        now = _now_s()
        with closing(database()) as db:
            setup_sing_live(db)
            room = _get_room_or_404(db, clean)
            uid = int(user["id"]) if user else 0
            fallback_name = _user_name(user, f"Gast {peer_id[-4:]}")
            display_name = str(data.get("display_name") or fallback_name).strip()[:40] or fallback_name
            co_peers = {str(c.get("peer_id") or "") for c in room["active_co_singers_list"]}
            if uid and uid == int(room["host_user_id"]):
                role = "host"
            elif room["active_singer_peer"] == peer_id or peer_id in co_peers:
                role = "singer"
            else:
                role = "viewer"
            db.execute(
                """
                INSERT INTO sing_live_peers (peer_id, room_code, user_id, display_name, role, cam_active, last_seen)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(peer_id) DO UPDATE SET
                    room_code=excluded.room_code,
                    user_id=excluded.user_id,
                    display_name=excluded.display_name,
                    role=excluded.role,
                    cam_active=excluded.cam_active,
                    last_seen=excluded.last_seen
                """,
                (peer_id, clean, uid, display_name, role, cam_active, now),
            )
            db.commit()
        return JSONResponse({"ok": True, "role": role})

    @app.post("/api/sing-live/rooms/{code}/queue")
    async def api_sing_live_enqueue(code: str, request: Request):
        clean = _clean_code(code)
        user = _get_user(request)
        data = await request.json()
        peer_id = _clean_peer(str(data.get("peer_id") or ""))
        source_type = str(data.get("source_type") or "karaoke").strip()
        if source_type not in _ALLOWED_SOURCES:
            raise HTTPException(422, "Unbekannte Musikquelle.")
        source_ref = str(data.get("source_ref") or data.get("video_id") or "").strip()
        if not source_ref or not _VID_RE.match(source_ref):
            raise HTTPException(422, "Ungültige Song-Referenz.")

        duet_open = 1 if data.get("duet_open") else 0
        try:
            max_singers = max(1, min(4, int(data.get("max_singers") or (2 if duet_open else 1))))
        except (TypeError, ValueError):
            max_singers = 2 if duet_open else 1
        if duet_open and max_singers < 2:
            max_singers = 2

        now = _now_s()
        with closing(database()) as db:
            setup_sing_live(db)
            room = _get_room_or_404(db, clean)
            if room["status"] != "live":
                raise HTTPException(409, "Dieser Livestream ist bereits beendet.")

            song_title = str(data.get("song_title") or "").strip()[:140]
            song_artist = str(data.get("song_artist") or "").strip()[:100]
            video_id = ""

            if source_type in ("karaoke", "channel_video"):
                vrow = db.execute(
                    "SELECT v.id, v.title, COALESCE(c.title, '') AS artist FROM videos v LEFT JOIN channels c ON c.id=v.channel_id WHERE v.id=?",
                    (source_ref,),
                ).fetchone()
                if not vrow:
                    raise HTTPException(404, "Kanal-Video nicht gefunden.")
                video_id = str(vrow["id"])
                meta = read_track_meta(videos_dir, video_id)
                source_type = "karaoke" if meta.get("has_stems") else "channel_video"
                song_title = song_title or str(vrow["title"] or video_id)
                song_artist = song_artist or str(vrow["artist"] or "Kanal-Video")
            elif source_type == "youtube":
                if not re.fullmatch(r"[A-Za-z0-9_-]{11}", source_ref):
                    raise HTTPException(422, "Ungültige YouTube-Video-ID.")
                song_title = song_title or f"YouTube · {source_ref}"
                song_artist = song_artist or "YouTube"
            elif source_type == "sal_music":
                if not source_ref.isdigit():
                    raise HTTPException(422, "Ungültige SAL-Music-ID.")
                song_title = song_title or f"SAL Music #{source_ref}"
                song_artist = song_artist or "SAL Music"
            elif source_type in ("upload_audio", "upload_video"):
                if not _UPLOAD_FILE_RE.fullmatch(source_ref) or not (uploads_root / clean / source_ref).is_file():
                    raise HTTPException(404, "Hochgeladene Datei nicht gefunden.")
                song_title = song_title or "Eigener Upload"
                song_artist = song_artist or ("Video-Upload" if source_type == "upload_video" else "Audio-Upload")

            uid = int(user["id"]) if user else 0
            default_name = _user_name(user, "Gast")
            singer_name = str(data.get("singer_name") or default_name).strip()[:40] or default_name
            qid = secrets.token_hex(8)
            db.execute(
                """
                INSERT INTO sing_live_queue (
                    id, room_code, video_id, source_type, source_ref, song_title, song_artist,
                    singer_peer, singer_user_id, singer_name, duet_open, max_singers, co_singers,
                    status, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, '[]', 'waiting', ?)
                """,
                (
                    qid,
                    clean,
                    video_id,
                    source_type,
                    source_ref,
                    song_title,
                    song_artist,
                    peer_id,
                    uid,
                    singer_name,
                    duet_open,
                    max_singers,
                    now,
                ),
            )
            db.execute("UPDATE sing_live_rooms SET updated_at=? WHERE code=?", (now, clean))
            db.commit()
        return JSONResponse({"ok": True, "queue_id": qid})

    @app.post("/api/sing-live/rooms/{code}/queue/{qid}/join")
    async def api_sing_live_join_duet(code: str, qid: str, request: Request):
        clean = _clean_code(code)
        user = _get_user(request)
        data = await request.json()
        peer_id = _clean_peer(str(data.get("peer_id") or ""))
        leave = bool(data.get("leave"))
        now = _now_s()
        with closing(database()) as db:
            setup_sing_live(db)
            room = _get_room_or_404(db, clean)
            qrow = db.execute("SELECT * FROM sing_live_queue WHERE id=? AND room_code=?", (qid, clean)).fetchone()
            if not qrow:
                raise HTTPException(404, "Eintrag nicht gefunden.")
            qdict = dict(qrow)
            if qdict["status"] not in ("waiting", "on_stage"):
                raise HTTPException(409, "Dieser Auftritt ist bereits abgeschlossen.")
            co = _parse_json_list(qdict.get("co_singers"))
            if leave:
                co = [c for c in co if c.get("peer_id") != peer_id]
            else:
                if qdict["singer_peer"] == peer_id:
                    return JSONResponse({"ok": True, "co_singers": co})
                if not qdict.get("duet_open") and room.get("mode") != "open_duet":
                    raise HTTPException(409, "Dieser Auftritt ist als Solo angemeldet.")
                max_s = max(2, int(qdict.get("max_singers") or 2))
                if not any(c.get("peer_id") == peer_id for c in co):
                    if 1 + len(co) >= max_s:
                        raise HTTPException(409, f"Maximale Gruppengröße ({max_s}) erreicht.")
                    fallback = _user_name(user, "Gast")
                    name = str(data.get("singer_name") or fallback).strip()[:40] or fallback
                    co.append({"peer_id": peer_id, "name": name})

            co_json = json.dumps(co, ensure_ascii=False)
            db.execute("UPDATE sing_live_queue SET co_singers=? WHERE id=?", (co_json, qid))
            if room["active_queue_id"] == qid:
                db.execute(
                    "UPDATE sing_live_rooms SET active_co_singers=?, updated_at=? WHERE code=?",
                    (co_json, now, clean),
                )
                db.execute(
                    "INSERT INTO sing_live_signals (room_code, from_peer, to_peer, kind, payload, created_at) VALUES (?, 'host', '*', 'stage_change', ?, ?)",
                    (
                        clean,
                        json.dumps(
                            {
                                "singer_peer": room["active_singer_peer"],
                                "singer_name": room["active_singer_name"],
                                "co_singers": co,
                                "queue_id": qid,
                            },
                            ensure_ascii=False,
                        ),
                        now,
                    ),
                )
            db.commit()
        return JSONResponse({"ok": True, "co_singers": co})

    @app.post("/api/sing-live/rooms/{code}/stage")
    async def api_sing_live_stage(code: str, request: Request):
        clean = _clean_code(code)
        user = _get_user(request)
        data = await request.json()
        action = str(data.get("action") or "").strip()
        now = _now_s()
        now_ms = _now_ms()
        with closing(database()) as db:
            setup_sing_live(db)
            room = _get_room_or_404(db, clean)
            _require_host(room, user)

            def _promote_row(qrow) -> None:
                qd = dict(qrow)
                if room["active_queue_id"]:
                    db.execute(
                        "UPDATE sing_live_queue SET status='done' WHERE id=? AND status='on_stage'",
                        (room["active_queue_id"],),
                    )
                co = _parse_json_list(qd.get("co_singers"))
                co_json = json.dumps(co, ensure_ascii=False)
                stype = qd.get("source_type") or "karaoke"
                sref = qd.get("source_ref") or qd.get("video_id") or ""
                db.execute("UPDATE sing_live_queue SET status='on_stage' WHERE id=?", (qd["id"],))
                db.execute(
                    """
                    UPDATE sing_live_rooms SET
                        active_queue_id=?, active_video_id=?, active_source_type=?, active_source_ref=?,
                        active_song_title=?, active_song_artist=?,
                        active_singer_peer=?, active_singer_user_id=?, active_singer_name=?,
                        active_co_singers=?,
                        playback_state='paused', playback_offset_sec=0, playback_started_ms=0, updated_at=?
                    WHERE code=?
                    """,
                    (
                        qd["id"],
                        qd.get("video_id") or "",
                        stype,
                        sref,
                        qd["song_title"],
                        qd["song_artist"],
                        qd["singer_peer"],
                        int(qd["singer_user_id"] or 0),
                        qd["singer_name"],
                        co_json,
                        now,
                        clean,
                    ),
                )
                db.execute(
                    "INSERT INTO sing_live_signals (room_code, from_peer, to_peer, kind, payload, created_at) VALUES (?, 'host', '*', 'stage_change', ?, ?)",
                    (
                        clean,
                        json.dumps(
                            {
                                "singer_peer": qd["singer_peer"],
                                "singer_name": qd["singer_name"],
                                "co_singers": co,
                                "queue_id": qd["id"],
                            },
                            ensure_ascii=False,
                        ),
                        now,
                    ),
                )

            if action == "promote":
                qid = str(data.get("queue_id") or "").strip()
                qrow = db.execute("SELECT * FROM sing_live_queue WHERE id=? AND room_code=?", (qid, clean)).fetchone()
                if not qrow:
                    raise HTTPException(404, "Warteschlangen-Eintrag nicht gefunden.")
                _promote_row(qrow)
            elif action == "next":
                next_row = db.execute(
                    "SELECT * FROM sing_live_queue WHERE room_code=? AND status='waiting' ORDER BY created_at ASC LIMIT 1",
                    (clean,),
                ).fetchone()
                if next_row:
                    _promote_row(next_row)
                else:
                    if room["active_queue_id"]:
                        db.execute("UPDATE sing_live_queue SET status='done' WHERE id=?", (room["active_queue_id"],))
                    db.execute(
                        """
                        UPDATE sing_live_rooms SET
                            active_queue_id='', active_video_id='', active_source_type='karaoke', active_source_ref='',
                            active_song_title='', active_song_artist='',
                            active_singer_peer='', active_singer_user_id=0, active_singer_name='',
                            active_co_singers='[]',
                            playback_state='idle', playback_offset_sec=0, playback_started_ms=0, updated_at=?
                        WHERE code=?
                        """,
                        (now, clean),
                    )
            elif action == "add_cosinger":
                target_peer = _clean_peer(str(data.get("peer_id") or ""))
                prow = db.execute(
                    "SELECT display_name FROM sing_live_peers WHERE room_code=? AND peer_id=?",
                    (clean, target_peer),
                ).fetchone()
                tname = str(data.get("name") or (prow["display_name"] if prow else "Gast")).strip()[:40] or "Gast"
                co = list(room["active_co_singers_list"])
                if target_peer != room["active_singer_peer"] and not any(c.get("peer_id") == target_peer for c in co):
                    if len(co) >= 3:
                        raise HTTPException(409, "Maximal 4 Sänger gleichzeitig auf der Bühne.")
                    co.append({"peer_id": target_peer, "name": tname})
                co_json = json.dumps(co, ensure_ascii=False)
                db.execute("UPDATE sing_live_rooms SET active_co_singers=?, updated_at=? WHERE code=?", (co_json, now, clean))
                if room["active_queue_id"]:
                    db.execute("UPDATE sing_live_queue SET co_singers=? WHERE id=?", (co_json, room["active_queue_id"]))
                db.execute(
                    "INSERT INTO sing_live_signals (room_code, from_peer, to_peer, kind, payload, created_at) VALUES (?, 'host', '*', 'stage_change', ?, ?)",
                    (
                        clean,
                        json.dumps({"singer_peer": room["active_singer_peer"], "co_singers": co, "queue_id": room["active_queue_id"]}, ensure_ascii=False),
                        now,
                    ),
                )
            elif action == "remove_cosinger":
                target_peer = _clean_peer(str(data.get("peer_id") or ""))
                co = [c for c in room["active_co_singers_list"] if c.get("peer_id") != target_peer]
                co_json = json.dumps(co, ensure_ascii=False)
                db.execute("UPDATE sing_live_rooms SET active_co_singers=?, updated_at=? WHERE code=?", (co_json, now, clean))
                if room["active_queue_id"]:
                    db.execute("UPDATE sing_live_queue SET co_singers=? WHERE id=?", (co_json, room["active_queue_id"]))
            elif action == "set_mode":
                new_mode = "open_duet" if data.get("mode") == "open_duet" else "rotation"
                db.execute("UPDATE sing_live_rooms SET mode=?, updated_at=? WHERE code=?", (new_mode, now, clean))
            elif action == "play":
                if not (room.get("active_source_ref") or room.get("active_video_id")):
                    first_waiting = db.execute(
                        "SELECT * FROM sing_live_queue WHERE room_code=? AND status='waiting' ORDER BY created_at ASC LIMIT 1",
                        (clean,),
                    ).fetchone()
                    if not first_waiting:
                        raise HTTPException(400, "Noch kein Song auf der Bühne – melde zuerst rechts einen Song an.")
                    _promote_row(first_waiting)
                    offset = 0.0
                else:
                    offset = max(0.0, float(data.get("offset_sec") or room["playback_offset_sec"] or 0.0))
                db.execute(
                    "UPDATE sing_live_rooms SET playback_state='playing', playback_offset_sec=?, playback_started_ms=?, updated_at=? WHERE code=?",
                    (offset, now_ms, now, clean),
                )
            elif action == "pause":
                offset = max(0.0, float(data.get("offset_sec") or 0.0))
                db.execute(
                    "UPDATE sing_live_rooms SET playback_state='paused', playback_offset_sec=?, playback_started_ms=0, updated_at=? WHERE code=?",
                    (offset, now, clean),
                )
            elif action == "vocal_volume":
                vol = max(0, min(100, int(data.get("vocal_volume") or 0)))
                db.execute("UPDATE sing_live_rooms SET vocal_volume=?, updated_at=? WHERE code=?", (vol, now, clean))
            elif action == "remove":
                qid = str(data.get("queue_id") or "").strip()
                db.execute("UPDATE sing_live_queue SET status='skipped' WHERE id=? AND room_code=?", (qid, clean))
            else:
                raise HTTPException(422, "Unbekannte Bühnen-Aktion.")
            db.commit()
        return JSONResponse({"ok": True})

    @app.post("/api/sing-live/rooms/{code}/vote")
    async def api_sing_live_vote(code: str, request: Request):
        clean = _clean_code(code)
        data = await request.json()
        peer_id = _clean_peer(str(data.get("peer_id") or ""))
        stars = max(1, min(5, int(data.get("stars") or 5)))
        now = _now_s()
        with closing(database()) as db:
            setup_sing_live(db)
            room = _get_room_or_404(db, clean)
            qid = room["active_queue_id"]
            if not qid:
                raise HTTPException(400, "Aktuell steht niemand auf der Bühne.")
            db.execute(
                """
                INSERT INTO sing_live_votes (room_code, queue_id, voter_peer, stars, created_at)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(room_code, queue_id, voter_peer) DO UPDATE SET stars=excluded.stars, created_at=excluded.created_at
                """,
                (clean, qid, peer_id, stars, now),
            )
            agg = db.execute(
                "SELECT COALESCE(SUM(stars),0) AS s, COUNT(*) AS c FROM sing_live_votes WHERE room_code=? AND queue_id=?",
                (clean, qid),
            ).fetchone()
            db.execute(
                "UPDATE sing_live_queue SET score_sum=?, score_count=? WHERE id=?",
                (int(agg["s"]), int(agg["c"]), qid),
            )
            db.commit()
        return JSONResponse({"ok": True, "score_sum": int(agg["s"]), "score_count": int(agg["c"])})

    @app.post("/api/sing-live/rooms/{code}/react")
    async def api_sing_live_react(code: str, request: Request):
        clean = _clean_code(code)
        user = _get_user(request)
        data = await request.json()
        peer_id = _clean_peer(str(data.get("peer_id") or ""))
        kind = str(data.get("kind") or "reaction")
        now = _now_s()
        with closing(database()) as db:
            setup_sing_live(db)
            _get_room_or_404(db, clean)
            sender = str(data.get("sender") or _user_name(user, "Gast")).strip()[:40] or "Gast"
            if kind == "chat":
                text_msg = str(data.get("text") or "").strip()[:240]
                if not text_msg:
                    raise HTTPException(422, "Nachricht leer.")
                payload = json.dumps({"sender": sender, "text": text_msg}, ensure_ascii=False)
            else:
                emoji = str(data.get("emoji") or "👏")
                if emoji not in _ALLOWED_REACTIONS:
                    emoji = "👏"
                kind = "reaction"
                payload = json.dumps({"sender": sender, "emoji": emoji}, ensure_ascii=False)
            db.execute(
                "INSERT INTO sing_live_signals (room_code, from_peer, to_peer, kind, payload, created_at) VALUES (?, ?, '*', ?, ?, ?)",
                (clean, peer_id, kind, payload, now),
            )
            db.commit()
        return JSONResponse({"ok": True})

    @app.post("/api/sing-live/rooms/{code}/signal")
    async def api_sing_live_signal_post(code: str, request: Request):
        clean = _clean_code(code)
        data = await request.json()
        from_peer = _clean_peer(str(data.get("from_peer") or ""))
        to_peer = str(data.get("to_peer") or "*").strip()
        if to_peer != "*":
            to_peer = _clean_peer(to_peer)
        kind = str(data.get("kind") or "").strip()
        if kind not in ("offer", "answer", "ice", "viewer_join", "cam_ready", "cam_stop"):
            raise HTTPException(422, "Ungültiger Signal-Typ.")
        payload = json.dumps(data.get("payload") or {}, ensure_ascii=False)
        if len(payload) > 65536:
            raise HTTPException(413, "Signal zu groß.")
        now = _now_s()
        with closing(database()) as db:
            setup_sing_live(db)
            _get_room_or_404(db, clean)
            db.execute(
                "INSERT INTO sing_live_signals (room_code, from_peer, to_peer, kind, payload, created_at) VALUES (?, ?, ?, ?, ?, ?)",
                (clean, from_peer, to_peer, kind, payload, now),
            )
            db.commit()
        return JSONResponse({"ok": True})

    @app.get("/api/sing-live/rooms/{code}/signals")
    def api_sing_live_signals_get(code: str, peer_id: str, since_id: int = 0):
        clean = _clean_code(code)
        me = _clean_peer(peer_id)
        with closing(database()) as db:
            setup_sing_live(db)
            _get_room_or_404(db, clean)
            rows = db.execute(
                """
                SELECT id, from_peer, to_peer, kind, payload, created_at
                FROM sing_live_signals
                WHERE room_code=? AND id > ? AND from_peer != ? AND (to_peer = '*' OR to_peer = ?)
                ORDER BY id ASC
                LIMIT 100
                """,
                (clean, max(0, int(since_id)), me, me),
            ).fetchall()
            out = []
            max_id = max(0, int(since_id))
            for r in rows:
                max_id = max(max_id, int(r["id"]))
                try:
                    pl = json.loads(r["payload"] or "{}")
                except Exception:
                    pl = {}
                out.append(
                    {
                        "id": int(r["id"]),
                        "from_peer": r["from_peer"],
                        "to_peer": r["to_peer"],
                        "kind": r["kind"],
                        "payload": pl,
                        "created_at": int(r["created_at"]),
                    }
                )
        return JSONResponse({"signals": out, "last_id": max_id}, headers={"Cache-Control": "no-store"})
