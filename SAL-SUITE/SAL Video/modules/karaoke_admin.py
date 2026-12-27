"""Karaoke-Verwaltungszentrale für das SAL Videos Admin-Panel (5 AJAX-Tabs: Kanäle, Abende, Songs/Spuren/Texte, Verarbeitungs-Queue, Einstellungen & Zeitplan)."""
from __future__ import annotations

from datetime import datetime
import json
import logging
import secrets
import threading
import time
from pathlib import Path
from typing import Any, Callable, Dict, List
try:
    from zoneinfo import ZoneInfo
except ImportError:
    ZoneInfo = None  # type: ignore[assignment]

from fastapi import HTTPException, Request
from fastapi.responses import JSONResponse
from modules import karaoke_sources as sources
from modules.karaoke import catalog_for
from modules.karaoke_processor import DEFAULT_WHISPER_MODEL, ENGINES, WHISPER_MODELS, is_worker_idle, recent_runs

from modules.karaoke import allowed as karaoke_allowed, initial as karaoke_initial, read_state, songs as karaoke_songs, track_info
from modules.karaoke_processor import ai_capabilities, enqueue_karaoke_job, list_track_jobs, read_track_meta, save_manual_lyrics

logger = logging.getLogger(__name__)
_SCHEDULER_LOCK = threading.Lock()
_SCHEDULER_STARTED = False
_SCHEDULER_STATE: Dict[str, Any] = {"window_key": "", "started_in_window": 0, "last_run_title": "", "last_run_at": 0}


def _berlin_now() -> datetime:
    if ZoneInfo is not None:
        try:
            return datetime.now(ZoneInfo("Europe/Berlin"))
        except Exception:
            pass
    return datetime.now()


def _find_upgrade_candidates(db, vdir: Path, policy: Dict[str, Any]) -> tuple[List[Dict[str, Any]], bool]:
    """Findet Songs für Hintergrund-Aufbereitung / KI-Upgrade und prüft ob ein Abend live läuft."""
    rows = db.execute(
        """SELECT c.id, c.title, c.user_id, k.state
           FROM channels c
           LEFT JOIN karaoke_channels k ON k.channel_id = c.id AND k.owner_id = c.user_id
           ORDER BY c.id"""
    ).fetchall()
    any_live = False
    seen: set[str] = set()
    missing: List[Dict[str, Any]] = []
    upgrades: List[Dict[str, Any]] = []
    batch_engine = policy.get("batch_engine", "ai")
    want_missing = bool(policy.get("process_missing_tracks", True))
    want_upgrade = bool(policy.get("upgrade_light_tracks", True)) and batch_engine != "light"
    now_ts = time.time()

    for r in rows:
        cfg = json.loads(r["state"]) if r["state"] else karaoke_initial()
        if cfg.get("event"):
            any_live = True
        if not (karaoke_allowed(db, r, cfg) or cfg.get("event") or r["state"]):
            continue
        for vid, srow in catalog_for(db, cfg, int(r["id"])).items():
            if vid in seen:
                continue
            seen.add(vid)
            meta = read_track_meta(vdir, vid)
            st = meta.get("status", "none")
            if st in ("processing", "queued"):
                continue
            # Nach einem Fehler mit der Ziel-Engine 6 Stunden abwarten, damit kein Fehler-Loop entsteht
            if st == "error" and meta.get("mode") == batch_engine and (now_ts - int(meta.get("updated_at") or 0)) < 21600:
                continue
            entry = {
                "video_id": vid,
                "title": srow.get("song_title") or srow.get("title") or vid,
                "artist": srow.get("song_artist") or "",
                "channel_id": int(srow.get("channel_id") or r["id"]),
                "music_id": srow.get("music_id"),
            }
            if not meta.get("has_stems") and want_missing:
                missing.append(entry)
            elif meta.get("has_stems") and meta.get("mode", "light") == "light" and want_upgrade:
                upgrades.append(entry)
    return missing + upgrades, any_live


def _enqueue_candidate(db, vdir: Path, cand: Dict[str, Any], engine: str) -> Dict[str, Any]:
    vid = cand["video_id"]
    if vid.startswith("music_") and vid[6:].isdigit():
        track = sources.music_track(int(vid[6:]))
        sources.music_job(vdir, vid, track, engine, cand["channel_id"])
        return read_track_meta(vdir, vid)
    vrow = db.execute("SELECT id, title, filename, channel_id, song_title, song_artist FROM videos WHERE id=?", (vid,)).fetchone()
    if not vrow:
        raise RuntimeError(f"Video {vid} nicht gefunden.")
    vpath = vdir / (vrow["filename"] or "")
    if not vpath.is_file():
        raise RuntimeError(f"Videodatei für {vid} fehlt.")
    return enqueue_karaoke_job(
        vdir,
        vid,
        vpath,
        vrow["song_title"] or vrow["title"] or "",
        artist=vrow["song_artist"] or "",
        mode=engine,
        channel_id=vrow["channel_id"],
    )


def _scheduler_tick(database: Callable, get_videos_dir: Callable[[], Path], force: bool = False) -> Dict[str, Any]:
    now_dt = _berlin_now()
    hhmm = now_dt.strftime("%H:%M")
    vdir = get_videos_dir()
    with database() as db:
        policy = sources.processing_policy(db)
        in_win = sources.in_time_window(hhmm, policy["window_start"], policy["window_end"])
        candidates, any_live = _find_upgrade_candidates(db, vdir, policy)
        win_key = f"{now_dt.strftime('%Y-%m-%d')}|{policy['window_start']}-{policy['window_end']}"
        if _SCHEDULER_STATE["window_key"] != win_key:
            _SCHEDULER_STATE["window_key"] = win_key
            _SCHEDULER_STATE["started_in_window"] = 0

        if not force:
            if not policy.get("schedule_enabled") or not in_win:
                return {"started": False, "reason": "outside_window", "pending": len(candidates)}
            if policy.get("pause_during_live") and any_live:
                return {"started": False, "reason": "live_active", "pending": len(candidates)}
            if _SCHEDULER_STATE["started_in_window"] >= int(policy["max_per_window"]):
                return {"started": False, "reason": "limit_reached", "pending": len(candidates)}
            if not is_worker_idle():
                return {"started": False, "reason": "worker_busy", "pending": len(candidates)}
        elif policy.get("pause_during_live") and any_live:
            return {"started": False, "reason": "live_active", "pending": len(candidates)}

        if not candidates:
            return {"started": False, "reason": "no_candidates", "pending": 0}

        cand = candidates[0]
        engine = policy["batch_engine"]
        _enqueue_candidate(db, vdir, cand, engine)
        if not force:
            _SCHEDULER_STATE["started_in_window"] += 1
        _SCHEDULER_STATE["last_run_title"] = cand["title"]
        _SCHEDULER_STATE["last_run_at"] = int(time.time())
        return {"started": True, "video_id": cand["video_id"], "title": cand["title"], "engine": engine, "pending": max(0, len(candidates) - 1)}


def _ensure_scheduler_started(database: Callable, get_videos_dir: Callable[[], Path]) -> None:
    global _SCHEDULER_STARTED
    with _SCHEDULER_LOCK:
        if _SCHEDULER_STARTED:
            return
        _SCHEDULER_STARTED = True

    def _loop() -> None:
        time.sleep(20)
        while True:
            try:
                _scheduler_tick(database, get_videos_dir, force=False)
            except Exception:
                logger.exception("Fehler im Karaoke-Zeitplan-Scheduler")
            time.sleep(45)

    threading.Thread(target=_loop, name="sal-karaoke-scheduler", daemon=True).start()


def install_karaoke_admin_routes(
    app,
    database: Callable,
    require_admin: Callable,
    get_data_dir: Callable[[], Path],
    prefix: str,
) -> None:
    def _videos_dir() -> Path:
        return Path(get_data_dir()) / "videos"

    _ensure_scheduler_started(database, _videos_dir)

    @app.get("/api/admin/karaoke/overview")
    def admin_karaoke_overview(request: Request):
        require_admin(request)
        vdir = _videos_dir()
        channels_out: List[Dict[str, Any]] = []
        events_out: List[Dict[str, Any]] = []
        songs_out: List[Dict[str, Any]] = []
        public_libs: List[Dict[str, Any]] = []
        seen_song_ids: set[str] = set()
        now = time.time()

        with database() as db:
            rows = db.execute(
                """SELECT c.id, c.title, c.name, c.user_id, c.channel_visibility, u.username, k.state
                   FROM channels c
                   JOIN users u ON u.id = c.user_id
                   LEFT JOIN karaoke_channels k ON k.channel_id = c.id AND k.owner_id = c.user_id
                   ORDER BY c.title COLLATE NOCASE, c.id"""
            ).fetchall()

            channel_names={r["id"]:r["title"] for r in rows}
            for r in rows:
                cfg = json.loads(r["state"]) if r["state"] else karaoke_initial()
                ev = cfg.get("event")
                is_enabled = karaoke_allowed(db, r, cfg)
                if r["channel_visibility"] == "public":
                    public_libs.append({"id": int(r["id"]), "title": r["title"], "name": r["name"]})

                ch_entry = {
                    "id": int(r["id"]),
                    "title": r["title"],
                    "name": r["name"],
                    "owner": r["username"],
                    "public": r["channel_visibility"] == "public",
                    "enabled": bool(is_enabled),
                    "grant": cfg.get("grant", "package"),
                    "until": int(cfg.get("until") or 0),
                    "library": int(cfg.get("library") or 0),
                    "libraries": sources.libraries(cfg,int(r["id"])),
                    "engine": cfg.get("engine", "light"),
                    "no_consecutive": bool(cfg.get("no_consecutive", True)),
                    "locked": bool(cfg.get("locked", True)),
                    "separate": bool(cfg.get("separate", False)),
                    "automatic": bool(cfg.get("automatic", False)),
                    "delay": int(cfg.get("delay", 30)),
                    "limit": int(cfg.get("limit", 2)),
                    "minutes": int(cfg.get("minutes", 60)),
                    "gap": int(cfg.get("gap", 3)),
                    "max_skips": int(cfg.get("max_skips", 3)),
                    "dj_can_remove": bool(cfg.get("dj_can_remove", True)),
                    "empty_prompt": cfg.get("empty_prompt", ""),
                    "dj_count": len(cfg.get("djs") or {}),
                    "live": bool(ev),
                    "event_name": (ev or {}).get("name", ""),
                    "queue_closed": bool((ev or {}).get("queue_closed", False)),
                }
                channels_out.append(ch_entry)

                if ev:
                    q = ev.get("queue") or []
                    first = q[0] if q else None
                    people = ev.get("guests") or {}
                    cur_singers = ", ".join((people.get(p) or {}).get("name", "Gast") for p in (first.get("people") or [])) if first else ""
                    events_out.append({
                        "channel_id": int(r["id"]),
                        "channel_title": r["title"],
                        "status": "live",
                        "name": ev.get("name") or "Karaoke-Abend",
                        "join_code": ev.get("join", ""),
                        "screen_code": ev.get("screen", ""),
                        "guests_count": len(people),
                        "queue_count": len(q),
                        "played_count": len(ev.get("history") or []),
                        "playing": bool(ev.get("playing")),
                        "current_singer": cur_singers,
                        "current_song": (first or {}).get("title", ""),
                        "ended_at": 0,
                    })
                for arch in (cfg.get("archive") or [])[:25]:
                    events_out.append({
                        "channel_id": int(r["id"]),
                        "channel_title": r["title"],
                        "status": "ended",
                        "name": arch.get("name") or "Vergangener Abend",
                        "join_code": "",
                        "screen_code": "",
                        "guests_count": int(arch.get("guests") or 0),
                        "queue_count": 0,
                        "played_count": int(arch.get("songs") or 0),
                        "playing": False,
                        "current_singer": "",
                        "current_song": "",
                        "ended_at": int(arch.get("end") or 0),
                    })

                if is_enabled or ev or r["state"]:
                    src_cid = int(cfg.get("library") or r["id"])
                    src_title_row = db.execute("SELECT title FROM channels WHERE id=?", (src_cid,)).fetchone()
                    src_title = src_title_row["title"] if src_title_row else r["title"]
                    for vid, srow in catalog_for(db,cfg,int(r["id"])).items():
                        if vid in seen_song_ids:
                            continue
                        seen_song_ids.add(vid)
                        ti = track_info(cfg, vid, srow["title"],srow.get("song_title"),srow.get("song_artist"))
                        meta = read_track_meta(vdir, vid)
                        songs_out.append({
                            "id": vid, "cid": int(r["id"]),
                            "title": srow["title"],
                            "song": ti["song"],
                            "artist": ti["artist"],
                            "channel_id": srow.get("channel_id",r["id"]),
                            "channel_title": "SAL Music" if srow.get("music_id") else channel_names.get(srow["channel_id"],src_title),
                            "status": meta["status"],
                            "mode": meta["mode"],
                            "message": meta["message"],
                            "progress": meta.get("progress", 0),
                            "stage": meta.get("stage", ""),
                            "started_at": meta.get("started_at", 0),
                            "eta_seconds": meta.get("eta_seconds"),
                            "has_stems": meta["has_stems"],
                            "has_lyrics": meta["has_lyrics"],
                            "lyrics_count": len(meta["lyrics"]),
                            "lyrics_source": meta["lyrics_source"],
                            "updated_at": meta["updated_at"],
                        })

            # Auch bereits verarbeitete Tracks aus anderen Kanälen für die Queue-Ansicht mit Videotitel anreichern
            prompts = sources.platform_prompts(db)
            policy = sources.processing_policy(db)
            yt_api_info = sources.youtube_api_key_info(db)
            session_saved = bool(db.execute("SELECT 1 FROM karaoke_defaults WHERE name='youtube_session'").fetchone())
            upgrade_candidates, any_live_now = _find_upgrade_candidates(db, vdir, policy)
            now_dt = _berlin_now()
            scheduler_info = {
                "server_time": now_dt.strftime("%H:%M"),
                "in_window": sources.in_time_window(now_dt.strftime("%H:%M"), policy["window_start"], policy["window_end"]),
                "any_live": any_live_now,
                "pending_upgrades": len(upgrade_candidates),
                "started_in_window": _SCHEDULER_STATE.get("started_in_window", 0),
                "last_run_title": _SCHEDULER_STATE.get("last_run_title", ""),
                "last_run_at": _SCHEDULER_STATE.get("last_run_at", 0),
            }
            raw_jobs = list_track_jobs(vdir)
            video_titles: Dict[str, Dict[str, Any]] = {}
            if raw_jobs:
                ids = [j["video_id"] for j in raw_jobs]
                placeholders = ",".join("?" for _ in ids)
                for vr in db.execute(
                    f"SELECT v.id, v.title, c.title AS channel_title FROM videos v JOIN channels c ON c.id=v.channel_id WHERE v.id IN ({placeholders})",
                    ids,
                ).fetchall():
                    video_titles[vr["id"]] = {"title": vr["title"], "channel_title": vr["channel_title"]}
            queue_out = []
            for j in raw_jobs:
                vt = video_titles.get(j["video_id"], {})
                queue_out.append({
                    "video_id": j["video_id"],
                    "title": vt.get("title") or j["video_id"],
                    "channel_title": vt.get("channel_title") or "",
                    "status": j["status"],
                    "mode": j["mode"],
                    "message": j["message"],
                    "progress": j.get("progress", 0),
                    "stage": j.get("stage", ""),
                    "started_at": j.get("started_at", 0),
                    "eta_seconds": j.get("eta_seconds"),
                    "has_stems": j["has_stems"],
                    "has_lyrics": j["has_lyrics"],
                    "lyrics_count": len(j["lyrics"]),
                    "lyrics_source": j["lyrics_source"],
                    "updated_at": j["updated_at"],
                    "in_worker": j.get("in_worker", False),
                })

        events_out.sort(key=lambda e: (0 if e["status"] == "live" else 1, -e["ended_at"]))
        songs_out.sort(key=lambda s: (0 if s["has_stems"] else 1, s["song"].lower()))
        return JSONResponse(
            {
                "now": int(now),
                "ai_caps": ai_capabilities(),
                "public_libraries": public_libs,
                "channels": channels_out,
                "events": events_out,
                "songs": songs_out,
                "queue": queue_out,
                "runs": recent_runs(vdir), "engines": ENGINES, "whisper_models": WHISPER_MODELS, "prompts": prompts,
                "policy": policy, "policy_defaults": sources.DEFAULT_PROCESSING_POLICY, "scheduler": scheduler_info,
                "youtube_api": yt_api_info,
                "youtube_session_saved": session_saved,
            },
            headers={"Cache-Control": "no-store"},
        )

    @app.post("/api/admin/karaoke/youtube/session")
    async def set_youtube_session(request: Request):
        require_admin(request)
        if request.headers.get("content-type", "").split(";")[0] != "application/json":
            raise HTTPException(415, "JSON erforderlich.")
        data = await request.json()
        with database() as db:
            if data.get("clear") is True:
                db.execute("DELETE FROM karaoke_defaults WHERE name='youtube_session'")
                return {"saved": False}
            sources.save_youtube_session(db, data.get("cookies"))
        return {"saved": True}

    @app.post("/api/admin/karaoke/settings")
    async def save_karaoke_settings(request: Request):
        require_admin(request)
        data = await request.json()
        with database() as db:
            saved = sources.save_processing_policy(db, data)
            if data.get("clear_youtube_api_key"):
                yt_info = sources.save_youtube_api_key(db, clear=True)
            elif str(data.get("youtube_api_key") or "").strip():
                yt_info = sources.save_youtube_api_key(db, str(data.get("youtube_api_key") or "").strip())
            else:
                yt_info = sources.youtube_api_key_info(db)
        return {"ok": True, "policy": saved, "youtube_api": yt_info}

    @app.post("/api/admin/karaoke/youtube/test")
    async def test_karaoke_youtube_search(request: Request):
        require_admin(request)
        try:
            body = await request.json()
        except Exception:
            body = {}
        raw_key = str((body or {}).get("youtube_api_key") or "").strip()
        if not raw_key:
            with database() as db:
                raw_key = sources.youtube_api_key(db)
        res = sources.search_youtube(raw_key, "Karaoke Hits", limit=3)
        items = res.get("items") or []
        return {
            "ok": bool(items),
            "source": res.get("source", "none"),
            "has_api_key": bool(raw_key),
            "count": len(items),
            "sample_title": items[0]["title"] if items else "",
            "api_error": res.get("api_error", ""),
        }

    @app.post("/api/admin/karaoke/settings/run-now")
    def run_karaoke_upgrade_now(request: Request):
        require_admin(request)
        return _scheduler_tick(database, _videos_dir, force=True)

    @app.post("/api/admin/karaoke/prompts")
    def save_platform_prompts(request: Request, data: dict):
        require_admin(request)
        values = sources.lines(data.get("prompts",""))
        with database() as db:
            db.execute("""INSERT INTO karaoke_defaults(name,content) VALUES('prompts',?)
                ON CONFLICT(name) DO UPDATE SET content=excluded.content""",(json.dumps(values),))
        return {"ok":True}

    @app.post("/api/admin/karaoke/channels/{channel_id}")
    async def admin_karaoke_update_channel(channel_id: int, request: Request):
        require_admin(request)
        data = await request.json()
        with database() as db:
            channel, cfg = read_state(db, channel_id, write=True)
            if data.get("grant") in ("free", "package", "off"):
                cfg["grant"] = data["grant"]
            if "until" in data:
                cfg["until"] = max(0, int(data.get("until") or 0))
            if "library" in data or "libraries" in data:
                sources.set_libraries(db,cfg,channel_id,data.get("libraries",[data.get("library",0)]))
            if data.get("engine") in ENGINES:
                cfg["engine"] = data["engine"]
            for bkey in ("no_consecutive", "locked", "separate", "automatic", "dj_can_remove"):
                if bkey in data:
                    cfg[bkey] = bool(data[bkey])
            for ikey, lo, hi in (("delay", 10, 180), ("limit", 1, 20), ("minutes", 0, 720), ("gap", 0, 20), ("max_skips", 0, 20)):
                if ikey in data:
                    cfg[ikey] = max(lo, min(hi, int(data[ikey])))
            if "empty_prompt" in data:
                cfg["empty_prompt"] = str(data.get("empty_prompt") or "").strip()[:160]
            e = cfg.get("event")
            db.execute(
                "UPDATE karaoke_channels SET owner_id=?, state=?, join_code=?, screen_code=? WHERE channel_id=?",
                (channel["user_id"], json.dumps(cfg, ensure_ascii=False), e and e["join"], e["screen"] if e and cfg.get("separate") else None, channel_id),
            )
        return {"ok": True}

    @app.post("/api/admin/karaoke/events/{channel_id}")
    async def admin_karaoke_event_action(channel_id: int, request: Request):
        require_admin(request)
        data = await request.json()
        op = str(data.get("op") or "")
        now = int(time.time())
        with database() as db:
            channel, cfg = read_state(db, channel_id, write=True)
            e = cfg.get("event")
            if op == "open":
                if e:
                    raise HTTPException(409, "Auf diesem Kanal läuft bereits ein Karaoke-Abend.")
                name = str(data.get("name") or "Karaoke Night").strip()[:48] or "Karaoke Night"
                e = cfg["event"] = dict(
                    name=name,
                    join=secrets.token_urlsafe(20),
                    screen=secrets.token_urlsafe(20),
                    guests={},
                    queue=[],
                    invites={},
                    history=[],
                    away=[],
                    chat=[],
                    playing=False,
                    paused=False,
                    called=0,
                    queue_closed=False,
                )
            elif op == "rename":
                if not e:
                    raise HTTPException(404, "Kein laufender Abend vorhanden.")
                name = str(data.get("name") or "").strip()[:48]
                if not name:
                    raise HTTPException(422, "Bitte einen Abendnamen angeben.")
                e["name"] = name
            elif op == "close":
                if not e:
                    raise HTTPException(404, "Kein laufender Abend vorhanden.")
                cfg["archive"] = ([dict(name=e["name"], end=now, guests=len(e["guests"]), songs=len(e["history"]))] + cfg.get("archive", []))[:50]
                db.execute("DELETE FROM karaoke_photos WHERE event_code=?", (e["join"],))
                e = cfg["event"] = None
            else:
                raise HTTPException(422, "Unbekannte Aktion.")
            db.execute(
                "UPDATE karaoke_channels SET owner_id=?, state=?, join_code=?, screen_code=? WHERE channel_id=?",
                (channel["user_id"], json.dumps(cfg, ensure_ascii=False), e and e["join"], e["screen"] if e and cfg.get("separate") else None, channel_id),
            )
        return {"ok": True}

    @app.post("/api/admin/karaoke/songs/{video_id}/process")
    async def admin_karaoke_process_song(video_id: str, request: Request):
        require_admin(request)
        data = await request.json()
        mode = data.get("mode") if data.get("mode") in ENGINES else "light"
        vdir = _videos_dir()
        with database() as db:
            if video_id.startswith("music_") and video_id[6:].isdigit():
                track=sources.music_track(int(video_id[6:]))
                sources.music_job(vdir,video_id,track,mode,None)
                return read_track_meta(vdir,video_id)
            vrow = db.execute("SELECT id, title, filename,channel_id,song_title,song_artist FROM videos WHERE id=?", (video_id,)).fetchone()
            if not vrow:
                raise HTTPException(404, "Video nicht gefunden.")
            vpath = vdir / (vrow["filename"] or "")
            if not vpath.is_file():
                raise HTTPException(404, "Lokale Videodatei fehlt.")
            title = vrow["title"] or ""
        return enqueue_karaoke_job(vdir, video_id, vpath, vrow["song_title"] or title, artist=vrow["song_artist"],mode=mode,channel_id=vrow["channel_id"])

    @app.post("/api/admin/karaoke/songs/{video_id}/lyrics")
    async def admin_karaoke_save_lyrics(video_id: str, request: Request):
        require_admin(request)
        data = await request.json()
        lines = save_manual_lyrics(_videos_dir(), video_id, str(data.get("lrc") or ""))
        sync = sources.sync_lyrics(int(video_id[6:]),lines) if video_id.startswith("music_") and video_id[6:].isdigit() and lines else ""
        return {"ok": True, "count": len(lines), "sync":sync}

    @app.post("/api/admin/karaoke/songs/{video_id}/lyrics/generate")
    async def admin_karaoke_generate_lyrics(video_id: str, request: Request):
        require_admin(request)
        try:
            data = await request.json()
        except Exception:
            data = {}
        force_ai = bool((data or {}).get("force_ai"))
        vdir = _videos_dir()
        if video_id.startswith("music_") and video_id[6:].isdigit():
            track = sources.music_track(int(video_id[6:]))
            return enqueue_karaoke_job(
                vdir, video_id, vdir, track["title"], artist=track["artist"],
                mode="light", channel_id=None, music_id=track["id"], lyrics_only=True,
                force_ai_lyrics=force_ai,
            )
        with database() as db:
            vrow = db.execute("SELECT id, title, filename, channel_id, song_title, song_artist FROM videos WHERE id=?", (video_id,)).fetchone()
            if not vrow:
                raise HTTPException(404, "Video nicht gefunden.")
            vpath = vdir / (vrow["filename"] or "")
            if not vpath.is_file():
                raise HTTPException(404, "Lokale Videodatei fehlt.")
            title = vrow["song_title"] or vrow["title"] or ""
            artist = vrow["song_artist"] or ""
        return enqueue_karaoke_job(
            vdir, video_id, vpath, title, artist=artist,
            mode="light", channel_id=vrow["channel_id"], lyrics_only=True,
            force_ai_lyrics=force_ai,
        )


def render_karaoke_admin_section(prefix: str) -> str:
    """Rendert die 4-Tab AJAX Karaoke-Verwaltungszentrale für das SAL Videos Admin-Panel."""
    return f'''
<style>
.ka-wrap{{display:grid;gap:14px}}
.ka-head{{display:flex;align-items:center;justify-content:space-between;gap:10px;flex-wrap:wrap}}
.ka-tabs{{display:flex;gap:8px;flex-wrap:wrap;border-bottom:1px solid #334155;padding-bottom:10px}}
.ka-tab{{padding:9px 15px;border-radius:10px;border:1px solid #334155;background:#1e293b;color:#e2e8f0;font-weight:700;cursor:pointer}}
.ka-tab.is-active{{background:#6555d8;border-color:#818cf8;color:#fff}}
.ka-toolbar{{display:flex;gap:8px;flex-wrap:wrap;align-items:center;background:#111827;padding:10px 12px;border-radius:12px;border:1px solid #1f2937}}
.ka-toolbar input,.ka-toolbar select{{width:auto;min-width:150px;margin:0;padding:8px 10px;border-radius:8px;border:1px solid #334155;background:#0b1222;color:#f8fafc}}
.ka-table-wrap{{overflow-x:auto;border:1px solid #273244;border-radius:12px;background:#0f172a}}
.ka-table{{width:100%;border-collapse:collapse;font-size:13.5px;color:#e2e8f0}}
.ka-table th,.ka-table td{{padding:10px 12px;border-bottom:1px solid #1e293b;text-align:left;vertical-align:middle}}
.ka-table th{{background:#162033;color:#94a3b8;font-size:12px;text-transform:uppercase;letter-spacing:.05em}}
.ka-table tr:hover td{{background:#151f33}}
.ka-pill{{display:inline-flex;align-items:center;gap:4px;padding:3px 9px;border-radius:999px;font-size:11.5px;font-weight:700}}
.ka-pill.ok{{background:#052e16;color:#86efac;border:1px solid #166534}}
.ka-pill.warn{{background:#451a03;color:#fde68a;border:1px solid #92400e}}
.ka-pill.err{{background:#450a0a;color:#fecaca;border:1px solid #991b1b}}
.ka-pill.muted{{background:#1e293b;color:#cbd5e1;border:1px solid #334155}}
.ka-actions{{display:flex;gap:6px;flex-wrap:wrap}}
.ka-actions button,.ka-actions a{{padding:5px 10px;font-size:12px;border-radius:8px}}
.ka-dialog{{width:min(680px,95vw);max-height:90vh;overflow:auto;border-radius:16px;border:1px solid #334155;background:#0f172a;color:#f8fafc;padding:20px}}
.ka-dialog::backdrop{{background:rgba(2,6,23,.78);backdrop-filter:blur(4px)}}
.ka-dialog-head{{display:flex;justify-content:space-between;align-items:center;gap:10px;padding-bottom:10px;margin-bottom:14px;border-bottom:1px solid #1e293b}}
.ka-grid-2{{display:grid;grid-template-columns:repeat(auto-fit,minmax(220px,1fr));gap:10px}}
.ka-audio-box{{background:#162033;border:1px solid #2a3954;border-radius:12px;padding:12px;display:grid;gap:8px;margin-bottom:12px}}
.ka-audio-box audio{{width:100%;height:36px}}
.ka-status-toast{{padding:8px 12px;border-radius:10px;background:#162033;border:1px solid #334155;color:#74ead3;font-size:13px}}
.ka-status-toast:empty{{display:none}}
.ka-prog{{display:grid;gap:4px;min-width:190px}}
.ka-prog-bar{{height:8px;border-radius:999px;background:#1e293b;overflow:hidden;border:1px solid #334155}}
.ka-prog-fill{{height:100%;background:linear-gradient(90deg,#6366f1,#22d3ee);transition:width .35s ease}}
.ka-prog-meta{{display:flex;justify-content:space-between;gap:8px;font-size:11.5px;color:#cbd5e1;font-variant-numeric:tabular-nums}}
#kaRuns{{margin-top:16px}}
#kaRuns h3{{margin:0 0 8px;color:#e2e8f0;font-size:15px}}
.ka-set-grid{{display:grid;gap:14px;margin-top:10px}}
.ka-set-card{{background:#0f172a;border:1px solid #273244;border-radius:12px;padding:16px;display:grid;gap:12px}}
.ka-set-card h3{{margin:0;font-size:15px;color:#f8fafc}}
.ka-set-row{{display:grid;grid-template-columns:minmax(220px,1.2fr) minmax(180px,1fr);gap:10px;align-items:center}}
.ka-set-rec{{font-size:12px;color:#94a3b8;background:#162033;border:1px solid #26354d;border-radius:8px;padding:6px 10px}}
.ka-set-check{{display:flex;align-items:flex-start;gap:8px;font-size:13.5px;color:#e2e8f0;cursor:pointer}}
.ka-set-check input{{width:auto;margin:3px 0 0}}
.ka-set-status{{display:flex;flex-wrap:wrap;gap:8px;align-items:center;background:#111827;border:1px solid #1f2937;border-radius:12px;padding:12px 14px;font-size:13px;color:#e2e8f0}}
@media(max-width:720px){{.ka-set-row{{grid-template-columns:1fr}}}}
</style>
<div class="admin-panel-box ka-wrap" id="karaokeAdminApp">
  <div class="ka-head">
    <div>
      <h2 style="margin:0">🎤 Karaoke-Admin-Zentrale</h2>
      <small style="color:#94a3b8" id="kaAiCapsHint">Lade Karaoke-Daten …</small>
    </div>
    <div class="ka-actions">
      <button type="button" id="kaRefreshBtn">↻ Aktualisieren</button>
      <a class="button" data-no-spa href="{prefix}/karaoke" target="_blank">🎤 Karaoke-Übersicht ↗</a>
    </div>
  </div>
  <div id="kaToast" class="ka-status-toast" role="status"></div>
  <details><summary>Plattform-Sprüche für die Wartezeit</summary>
    <p>Ein Spruch pro Zeile. Die Kanäle können diese Liste mit eigenen Sprüchen kombinieren.</p>
    <textarea id="kaPrompts" rows="7" style="width:100%"></textarea>
    <button type="button" id="kaSavePrompts">Plattform-Sprüche speichern</button>
  </details>
  <nav class="ka-tabs" id="kaTabs">
    <button type="button" class="ka-tab is-active" data-katab="channels">📺 Karaoke-Kanäle <span id="kaCntChannels"></span></button>
    <button type="button" class="ka-tab" data-katab="events">🎉 Karaoke-Abende <span id="kaCntEvents"></span></button>
    <button type="button" class="ka-tab" data-katab="songs">🎵 Karaoke-Songs &amp; Spuren <span id="kaCntSongs"></span></button>
    <button type="button" class="ka-tab" data-katab="queue">⚙️ Verarbeitung &amp; Queue <span id="kaCntQueue"></span></button>
    <button type="button" class="ka-tab" data-katab="settings">🛠️ Einstellungen &amp; Zeitplan</button>
  </nav>

  <!-- TAB 1: KANÄLE -->
  <div data-kapane="channels">
    <div class="ka-toolbar">
      <input type="search" id="kaChSearch" placeholder="Kanal, @Handle oder Inhaber …">
      <select id="kaChStatus">
        <option value="all">Alle Status</option>
        <option value="live">🟢 Abend läuft</option>
        <option value="enabled">✅ Freigeschaltet</option>
        <option value="off">⛔ Gesperrt / Ohne Freigabe</option>
      </select>
      <select id="kaChEngine">
        <option value="all">Alle Engines</option>
        <option value="light">⚡ Ultra-Leicht</option>
        <option value="ai">MDX-Net HQ 3</option><option value="vocft">MDX-Net Voc FT</option><option value="vr">VR Karaoke</option>
        <option value="mel">Mel-Band RoFormer</option><option value="bs">BS-RoFormer</option>
      </select>
    </div>
    <div class="ka-table-wrap" style="margin-top:10px">
      <table class="ka-table">
        <thead><tr><th>Kanal</th><th>Inhaber</th><th>Freigabe</th><th>Engine &amp; Wechsel</th><th>Abend</th><th>Aktionen</th></tr></thead>
        <tbody id="kaChBody"></tbody>
      </table>
    </div>
  </div>

  <!-- TAB 2: ABENDE -->
  <div data-kapane="events" hidden>
    <div class="ka-toolbar">
      <input type="search" id="kaEvSearch" placeholder="Abend, Kanal oder Sänger …">
      <select id="kaEvStatus">
        <option value="all">Alle Abende</option>
        <option value="live">🟢 Läuft gerade</option>
        <option value="ended">⚪ Beendet (Archiv)</option>
      </select>
    </div>
    <div class="ka-table-wrap" style="margin-top:10px">
      <table class="ka-table">
        <thead><tr><th>Status</th><th>Abend</th><th>Kanal</th><th>Aktuell / Statistik</th><th>Aktionen</th></tr></thead>
        <tbody id="kaEvBody"></tbody>
      </table>
    </div>
  </div>

  <!-- TAB 3: SONGS, SPUREN & TEXTE -->
  <div data-kapane="songs" hidden>
    <div class="ka-toolbar">
      <input type="search" id="kaSongSearch" placeholder="Songtitel, Interpret oder Kanal …">
      <select id="kaSongStems">
        <option value="all">Alle Spuren</option>
        <option value="yes">✅ Mit getrennten Spuren</option>
        <option value="no">⚪ Noch ohne Spuren</option>
      </select>
      <select id="kaSongLyrics">
        <option value="all">Alle Texte</option>
        <option value="yes">📝 Mit Songtext</option>
        <option value="no">⚪ Ohne Songtext</option>
      </select>
    </div>
    <div class="ka-table-wrap" style="margin-top:10px">
      <table class="ka-table">
        <thead><tr><th>Song &amp; Interpret</th><th>Bibliothek</th><th>Spuren</th><th>Songtext</th><th>Aktionen</th></tr></thead>
        <tbody id="kaSongBody"></tbody>
      </table>
    </div>
  </div>

  <!-- TAB 4: LIVE VERARBEITUNG / QUEUE -->
  <div data-kapane="queue" hidden>
    <div class="ka-toolbar">
      <input type="search" id="kaQSearch" placeholder="Song oder Status filtern …">
      <select id="kaQStatus">
        <option value="all">Alle Jobs</option>
        <option value="active">⏳ Aktiv / Warteschlange</option>
        <option value="ready">✅ Fertig</option>
        <option value="error">❌ Fehler</option>
      </select>
      <small style="color:#94a3b8;margin-left:auto">Aktualisiert automatisch alle 3 Sekunden</small>
    </div>
    <div class="ka-table-wrap" style="margin-top:10px">
      <table class="ka-table">
        <thead><tr><th>Song</th><th>Status</th><th>Engine</th><th>Spuren &amp; Text</th><th>Meldung</th><th>Aktion</th></tr></thead>
        <tbody id="kaQBody"></tbody>
      </table>
    </div>
  </div>

  <!-- TAB 5: EINSTELLUNGEN & ZEITPLAN -->
  <div data-kapane="settings" hidden>
    <div class="ka-set-grid">
      <div class="ka-set-status" id="kaSetStatus">Lade Zeitplan-Status …</div>

      <form id="kaSettingsForm" class="ka-set-grid" style="margin-top:0">
        <div class="ka-set-card">
          <h3>🎤 1. Während laufender Karaoke-Abende (Sofort-Modus)</h3>
          <div class="ka-set-row">
            <label style="margin:0">Live-Engine beim Abend
              <select id="kaSetLiveEngine" style="margin-top:4px"></select>
            </label>
            <div class="ka-set-rec">💡 <strong>Empfohlen:</strong> FFmpeg (~5–10 Sek., Gäste warten nicht 10 Min.)</div>
          </div>
          <div class="ka-set-row">
            <label class="ka-set-check"><input type="checkbox" id="kaSetLiveOverride"><span>Während eines laufenden Abends immer die Live-Engine nutzen (überschreibt langsamere KI-Kanal-Engine für sofortiges Singen)</span></label>
            <div class="ka-set-rec">💡 <strong>Empfohlen:</strong> Aktiv</div>
          </div>
        </div>

        <div class="ka-set-card">
          <h3>🤖 2. Im Nachhinein / Hintergrund-Aufbereitung (KI-Upgrade)</h3>
          <div class="ka-set-row">
            <label style="margin:0">KI-Engine für Hintergrund-Upgrade
              <select id="kaSetBatchEngine" style="margin-top:4px"></select>
            </label>
            <div class="ka-set-rec">💡 <strong>Empfohlen:</strong> MDX-Net HQ 3 oder MDX-Net Voc FT (~10 Min./Song, sehr hohe Qualität)</div>
          </div>
          <div class="ka-set-row">
            <label style="margin:0">🤖 KI-Texterkennung (Whisper-Modell)
              <select id="kaSetWhisperModel" style="margin-top:4px"></select>
            </label>
            <div class="ka-set-rec">💡 <strong>Empfohlen (Standard):</strong> Large-v3 Turbo – versteht Gesang &amp; deutsche Wörter deutlich genauer als Small</div>
          </div>
          <div class="ka-set-row">
            <label class="ka-set-check"><input type="checkbox" id="kaSetUpgradeLight"><span>Bestehende FFmpeg-Spuren im Nachhinein automatisch auf diese KI-Engine upgraden</span></label>
            <div class="ka-set-rec">💡 <strong>Empfohlen:</strong> Aktiv</div>
          </div>
          <div class="ka-set-row">
            <label class="ka-set-check"><input type="checkbox" id="kaSetProcessMissing"><span>Neue Songs ohne Spuren automatisch im Hintergrund vorbereiten</span></label>
            <div class="ka-set-rec">💡 <strong>Empfohlen:</strong> Aktiv</div>
          </div>
        </div>

        <div class="ka-set-card">
          <h3>⏰ 3. Zeitsteuerung (Serverzeit Europe/Berlin)</h3>
          <div class="ka-set-row">
            <label class="ka-set-check"><input type="checkbox" id="kaSetSchedEnabled"><span>Automatische Hintergrund-Aufbereitung nach Zeitplan aktivieren</span></label>
            <div class="ka-set-rec">💡 <strong>Empfohlen:</strong> Aktiv</div>
          </div>
          <div class="ka-set-row">
            <div style="display:flex;gap:10px;flex-wrap:wrap;align-items:center">
              <label style="margin:0">Von <input type="time" id="kaSetWinStart" style="width:auto;margin-left:4px"></label>
              <label style="margin:0">Bis <input type="time" id="kaSetWinEnd" style="width:auto;margin-left:4px"></label>
            </div>
            <div class="ka-set-rec">💡 <strong>Empfohlen:</strong> 02:00 – 07:00 Uhr (nachts, wenn niemand streamt)</div>
          </div>
          <div class="ka-set-row">
            <label style="margin:0">Max. Songs pro Zeitfenster
              <input type="number" id="kaSetMaxWin" min="1" max="100" style="width:110px;margin-top:4px">
            </label>
            <div class="ka-set-rec">💡 <strong>Empfohlen:</strong> 8 Songs (~80 Min. pro Nacht, server-schonend)</div>
          </div>
          <div class="ka-set-row">
            <label class="ka-set-check"><input type="checkbox" id="kaSetPauseLive"><span>Hintergrund-KI pausieren, solange irgendwo ein Karaoke-Abend live läuft</span></label>
            <div class="ka-set-rec">💡 <strong>Empfohlen:</strong> Aktiv (volle Leistung für Live-Abende)</div>
          </div>
        </div>

        <div class="ka-set-card">
          <h3>📺 4. YouTube-Songsuche (YouTube Data API v3)</h3>
          <div class="ka-set-row">
            <div style="flex:1;min-width:260px">
              <div id="kaSetYtStatus" style="margin-bottom:6px"></div>
              <fieldset><legend>YouTube-Anmeldung für Server-Downloads</legend>
                <p>Melde dich mit einem separaten Karaoke-Konto bei YouTube an und exportiere die YouTube-Cookies im Netscape-Format.
                Die Sitzung gilt für freigegebene Karaoke-Importe aller Kanäle. Kein Google-Passwort eingeben.
                <a href="https://github.com/yt-dlp/yt-dlp/wiki/Extractors#exporting-youtube-cookies" target="_blank" rel="noopener">Exportanleitung</a></p>
                <label>Cookie-Datei <input type="file" id="kaSessionFile" accept=".txt,text/plain"></label>
                <button type="button" id="kaSessionSave">Sitzung hinterlegen</button>
                <button type="button" id="kaSessionClear" hidden>Sitzung entfernen</button>
                <span id="kaSessionStatus" role="status"></span>
              </fieldset>
              <label style="margin:0">YouTube Data API v3 Key
                <div style="display:flex;gap:6px;margin-top:4px;flex-wrap:wrap">
                  <input type="password" id="kaSetYtKey" autocomplete="off" placeholder="AIzaSy… (leer lassen zum Behalten)" style="flex:1;min-width:220px">
                  <button type="button" id="kaSetYtToggle" title="Anzeigen/Verbergen">👁</button>
                  <button type="button" id="kaSetYtTest">🔍 Suche testen</button>
                  <button type="button" id="kaSetYtClear" style="background:#7f1d1d" hidden>🗑 Key entfernen</button>
                </div>
              </label>
            </div>
            <div class="ka-set-rec">💡 <strong>Hinweis:</strong> Mit YouTube Data API v3 Key (Google Cloud Console) liefert die Songsuche im Karaoke-Modul in &lt;0,5 Sek. Ergebnisse inkl. Vorschau-Thumbnail. Ohne Key greift automatisch der <code>yt-dlp</code>-Fallback.</div>
          </div>
        </div>

        <div class="ka-actions" style="align-items:center">
          <button type="submit" class="is-primary">💾 Einstellungen dauerhaft speichern</button>
          <button type="button" id="kaSetApplyRec">↺ Empfohlene Werte eintragen</button>
          <button type="button" id="kaSetRunNow">▶ Nächsten Upgrade-Song jetzt starten</button>
          <small style="color:#94a3b8;margin-left:auto">Gespeichert in PostgreSQL – bleibt bei neuen Docker-Builds erhalten.</small>
        </div>
      </form>
    </div>
  </div>
</div>

<dialog class="ka-dialog" id="kaModal">
  <div class="ka-dialog-head">
    <h3 id="kaModalTitle" style="margin:0">Bearbeiten</h3>
    <button type="button" id="kaModalClose" aria-label="Schließen">✕</button>
  </div>
  <div id="kaModalBody"></div>
</dialog>

<script>
(() => {{
  const PREFIX = {json.dumps(prefix)};
  const el = id => document.getElementById(id);
  const esc = s => String(s ?? '').replace(/[&<>"']/g, c => ({{'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}}[c]));
  let state = {{ channels: [], events: [], songs: [], queue: [], public_libraries: [], ai_caps: {{}} }};
  let activeTab = 'channels';

  function toast(msg) {{
    const t = el('kaToast');
    t.textContent = msg;
    if (msg) setTimeout(() => {{ if (t.textContent === msg) t.textContent = ''; }}, 5500);
  }}

  async function api(url, opts = {{}}) {{
    const res = await fetch(PREFIX + url, {{
      credentials: 'same-origin',
      headers: opts.body ? {{ 'Content-Type': 'application/json' }} : {{}},
      ...opts,
      body: opts.body ? JSON.stringify(opts.body) : undefined,
    }});
    const d = await res.json().catch(() => ({{}}));
    if (!res.ok) throw new Error(d.detail || 'HTTP ' + res.status);
    return d;
  }}

  function openModal(title, html) {{
    el('kaModalTitle').textContent = title;
    el('kaModalBody').innerHTML = html;
    el('kaModal').showModal();
  }}
  el('kaModalClose').onclick = () => el('kaModal').close();
  el('kaModal').addEventListener('click', e => {{ if (e.target === el('kaModal')) el('kaModal').close(); }});

  el('kaTabs').addEventListener('click', e => {{
    const b = e.target.closest('[data-katab]');
    if (!b) return;
    activeTab = b.dataset.katab;
    el('kaTabs').querySelectorAll('[data-katab]').forEach(x => x.classList.toggle('is-active', x === b));
    document.querySelectorAll('[data-kapane]').forEach(p => p.hidden = p.dataset.kapane !== activeTab);
    renderAll();
  }});

  el('kaSavePrompts').onclick=async()=>{{
    try {{
      await api('/api/admin/karaoke/prompts',{{method:'POST',body:{{prompts:el('kaPrompts').value}}}});
      toast('Plattform-Sprüche gespeichert.');
    }} catch(err) {{toast(err.message)}}
  }};
  async function loadData(silent = false) {{
    try {{
      state = await api('/api/admin/karaoke/overview');
      if(!el('kaPrompts').dataset.loaded) {{
        el('kaPrompts').value=state.prompts.join('\\n');el('kaPrompts').dataset.loaded='1';
      }}
      const caps = state.ai_caps || {{}};
      el('kaAiCapsHint').textContent = 'Standard-Engine: ⚡ Ultra-Leicht (FFmpeg + LRCLIB) · KI-Pakete auf Server: ' + (caps.ai_ready ? '✅ installiert' : '⚪ optional (Fallback auf Ultra-Leicht)');
      el('kaCntChannels').textContent = `(${{state.channels.length}})`;
      const liveEv = state.events.filter(e => e.status === 'live').length;
      el('kaCntEvents').textContent = liveEv ? `(${{liveEv}} live)` : `(${{state.events.length}})`;
      el('kaCntSongs').textContent = `(${{state.songs.length}})`;
      const activeQ = state.queue.filter(j => j.status === 'processing' || j.status === 'queued').length;
      el('kaCntQueue').textContent = activeQ ? `(⏳ ${{activeQ}})` : `(${{state.queue.length}})`;
      renderAll();
    }} catch (err) {{
      if (!silent) toast('Fehler: ' + err.message);
    }}
  }}

  function renderChannels() {{
    const q = (el('kaChSearch').value || '').toLowerCase();
    const st = el('kaChStatus').value;
    const eng = el('kaChEngine').value;
    const list = state.channels.filter(c => {{
      if (st === 'live' && !c.live) return false;
      if (st === 'enabled' && !c.enabled) return false;
      if (st === 'off' && c.enabled) return false;
      if (eng !== 'all' && c.engine !== eng) return false;
      return !q || `${{c.title}} ${{c.name}} ${{c.owner}}`.toLowerCase().includes(q);
    }});
    el('kaChBody').innerHTML = list.map(c => `
      <tr>
        <td><strong>${{esc(c.title)}}</strong><br><small style="color:#94a3b8">@${{esc(c.name)}}</small></td>
        <td>${{esc(c.owner)}}</td>
        <td><span class="ka-pill ${{c.enabled ? 'ok' : c.grant === 'off' ? 'err' : 'muted'}}">${{c.grant === 'free' ? 'Kostenlos' : c.grant === 'off' ? 'Gesperrt' : 'Über Paket'}}</span></td>
        <td><span class="ka-pill muted">${{esc(state.engines[c.engine]||c.engine)}}</span> ${{c.no_consecutive ? '<span class="ka-pill ok">Wechsel</span>' : ''}}</td>
        <td>${{c.live ? `<span class="ka-pill ok">🟢 ${{esc(c.event_name)}}</span>` : '<span class="ka-pill muted">Kein Abend</span>'}}</td>
        <td class="ka-actions">
          <button type="button" data-edit-ch="${{c.id}}">⚙ Anpassen</button>
          ${{c.enabled ? `<a class="button" data-no-spa href="${{PREFIX}}/karaoke/host/${{c.id}}" target="_blank">▶ Pult</a>` : ''}}
        </td>
      </tr>
    `).join('') || '<tr><td colspan="6" style="text-align:center;color:#94a3b8">Keine passenden Kanäle.</td></tr>';
  }}

  function openChannelModal(cid) {{
    const c = state.channels.find(x => x.id === cid);
    if (!c) return;
    const dateVal = c.until ? new Date((c.until - 1) * 1000).toISOString().slice(0, 10) : '';
    const libOpts = [{{id:cid,title:'Eigener Kanal'}}, ...state.public_libraries.filter(l=>l.id!==cid)].map(l =>
      `<label><input style="width:auto" type="checkbox" name="library" value="${{l.id}}" ${{c.libraries.includes(l.id)?'checked':''}} ${{c.live?'disabled':''}}> ${{esc(l.title)}} ${{l.name?'@'+esc(l.name):''}}</label>`).join('');
    openModal(`🎤 Kanal anpassen: ${{c.title}}`, `
      <form id="kaChEditForm" style="display:grid;gap:10px">
        <div class="ka-grid-2">
          <label>Freigabe <select name="grant"><option value="package" ${{c.grant==='package'?'selected':''}}>Über Paket</option><option value="free" ${{c.grant==='free'?'selected':''}}>Kostenlos</option><option value="off" ${{c.grant==='off'?'selected':''}}>Gesperrt</option></select></label>
          <label>Gratis bis (optional) <input type="date" name="until_date" value="${{dateVal}}"></label>
          <fieldset style="max-height:180px;overflow:auto"><legend>Songbibliotheken</legend>${{libOpts}}</fieldset>
          <label>Karaoke-Engine <select name="engine">${{Object.entries(state.engines).map(([v,n])=>`<option value="${{v}}" ${{c.engine===v?'selected':''}}>${{esc(n)}}</option>`).join('')}}</select></label>
        </div>
        <div class="ka-grid-2">
          <label style="display:flex;align-items:center;gap:6px"><input type="checkbox" name="no_consecutive" style="width:auto" ${{c.no_consecutive?'checked':''}}> Wechsel-Regel (kein 2× hintereinander)</label>
          <label style="display:flex;align-items:center;gap:6px"><input type="checkbox" name="locked" style="width:auto" ${{c.locked?'checked':''}}> Reihenfolge für DJs sperren</label>
          <label style="display:flex;align-items:center;gap:6px"><input type="checkbox" name="separate" style="width:auto" ${{c.separate?'checked':''}}> Separate DJ-Ansicht (2. Bildschirm)</label>
          <label style="display:flex;align-items:center;gap:6px"><input type="checkbox" name="automatic" style="width:auto" ${{c.automatic?'checked':''}}> Automatik erlauben</label>
          <label style="display:flex;align-items:center;gap:6px"><input type="checkbox" name="dj_can_remove" style="width:auto" ${{c.dj_can_remove!==false?'checked':''}}> DJ darf Songs / Gäste entfernen</label>
          <label>Nach hinten schieben (max.) <input type="number" name="max_skips" min="0" max="20" value="${{c.max_skips ?? 3}}"></label>
        </div>
        <a class="button" data-no-spa href="${{PREFIX}}/karaoke/host/${{cid}}" target="_blank">Kanalbilder &amp; eigene Sprüche verwalten</a>
        <div class="ka-actions" style="justify-content:flex-end;margin-top:6px">
          <button type="submit" class="is-primary">✓ Speichern</button>
        </div>
      </form>
    `);
    el('kaChEditForm').onsubmit = async ev => {{
      ev.preventDefault();
      const fd = new FormData(ev.target);
      const dStr = String(fd.get('until_date') || '');
      try {{
        await api('/api/admin/karaoke/channels/' + cid, {{
          method: 'POST',
          body: {{
            grant: fd.get('grant'),
            until: dStr ? Math.floor(Date.parse(dStr) / 1000) + 86400 : 0,
            libraries: c.live ? c.libraries : fd.getAll('library').map(Number),
            engine: fd.get('engine'),
            no_consecutive: ev.target.elements.no_consecutive.checked,
            locked: ev.target.elements.locked.checked,
            separate: ev.target.elements.separate.checked,
            automatic: ev.target.elements.automatic.checked,
            dj_can_remove: ev.target.elements.dj_can_remove.checked,
            max_skips: Number(ev.target.elements.max_skips.value),
          }},
        }});
        el('kaModal').close();
        toast('Kanal-Einstellungen gespeichert.');
        loadData();
      }} catch (err) {{ toast('Fehler: ' + err.message); }}
    }};
  }}

  function renderEvents() {{
    const q = (el('kaEvSearch').value || '').toLowerCase();
    const st = el('kaEvStatus').value;
    const list = state.events.filter(e => {{
      if (st !== 'all' && e.status !== st) return false;
      return !q || `${{e.name}} ${{e.channel_title}} ${{e.current_singer}} ${{e.current_song}}`.toLowerCase().includes(q);
    }});
    el('kaEvBody').innerHTML = list.map(e => `
      <tr>
        <td><span class="ka-pill ${{e.status === 'live' ? 'ok' : 'muted'}}">${{e.status === 'live' ? '🟢 Läuft' : '⚪ Beendet'}}</span></td>
        <td><strong>${{esc(e.name)}}</strong></td>
        <td>${{esc(e.channel_title)}}</td>
        <td>${{e.status === 'live'
          ? `${{e.current_singer ? '🎤 ' + esc(e.current_singer) + ' · ' + esc(e.current_song) : 'Wartet auf Sänger'}}<br><small style="color:#94a3b8">${{e.guests_count}} Gäste · ${{e.queue_count}} in Warteliste · ${{e.played_count}} gesungen</small>`
          : `${{e.guests_count}} Gäste · ${{e.played_count}} Songs · ${{e.ended_at ? new Date(e.ended_at * 1000).toLocaleString('de-DE') : ''}}`}}</td>
        <td class="ka-actions">
          ${{e.status === 'live' ? `
            <a class="button" data-no-spa href="${{PREFIX}}/karaoke/host/${{e.channel_id}}" target="_blank">🎧 Pult</a>
            <button type="button" data-ev-rename="${{e.channel_id}}" data-ev-name="${{esc(e.name)}}">✎ Umbenennen</button>
            <button type="button" data-ev-close="${{e.channel_id}}" style="background:#7f1d1d">⏹ Beenden</button>
          ` : `
            <button type="button" data-ev-open="${{e.channel_id}}">▶ Neuen Abend starten</button>
          `}}
        </td>
      </tr>
    `).join('') || '<tr><td colspan="5" style="text-align:center;color:#94a3b8">Keine Karaoke-Abende gefunden.</td></tr>';
  }}

  function renderSongs() {{
    const q = (el('kaSongSearch').value || '').toLowerCase();
    const st = el('kaSongStems').value;
    const ly = el('kaSongLyrics').value;
    const list = state.songs.filter(s => {{
      if (st === 'yes' && !s.has_stems) return false;
      if (st === 'no' && s.has_stems) return false;
      if (ly === 'yes' && !s.has_lyrics) return false;
      if (ly === 'no' && s.has_lyrics) return false;
      return !q || `${{s.song}} ${{s.artist}} ${{s.title}} ${{s.channel_title}}`.toLowerCase().includes(q);
    }});
    el('kaSongBody').innerHTML = list.map(s => `
      <tr>
        <td><strong>${{esc(s.song)}}</strong><br><small style="color:#94a3b8">${{esc(s.artist || 'Unbekannt')}}</small></td>
        <td>${{esc(s.channel_title)}}</td>
        <td><span class="ka-pill ${{s.status==='ready' && s.has_stems ? 'ok' : 'warn'}}">${{s.status==='processing' ? 'Läuft (' + (s.progress||0) + ' %) · ' : s.status==='queued' ? 'Wartet · ' : s.status==='error' ? 'Fehler · ' : s.has_stems ? 'Bereit · ' : 'Fehlt'}}${{s.status==='none' ? '' : esc(state.engines[s.mode]||s.mode)}}</span>
        ${{s.status==='error' ? '<br>'+esc(s.message)+(s.has_stems?' Vorhandene Spuren verfügbar.':'') : ''}}</td>
        <td><span class="ka-pill ${{s.has_lyrics ? 'ok' : 'muted'}}">${{s.has_lyrics ? '📝 ' + s.lyrics_count + ' Zeilen' : '⚪ Fehlt'}}</span>${{s.lyrics_source ? `<br><small style="color:#94a3b8">${{esc(s.lyrics_source)}}</small>` : ''}}</td>
        <td class="ka-actions">
          <button type="button" data-song-inspect="${{esc(s.id)}}">🎧 Details &amp; Text</button>
          <button type="button" data-song-force-ai="${{esc(s.id)}}" style="background:#7c3aed;color:#fff" title="Songtext direkt per KI (Whisper) ohne LRCLIB erzwingen">🤖 KI-Text</button>
          ${{!String(s.id).startsWith('music_') ? `<a class="button" data-no-spa target="_blank" href="${{PREFIX}}/karaoke/preview/${{encodeURIComponent(s.id)}}" title="Bühnen-Vorschau öffnen">📺</a>` : ''}}
          <span style="display:inline-flex;gap:4px;align-items:center">
            <select data-eng-select="${{esc(s.id)}}" aria-label="Engine wählen" style="padding:4px 7px;font-size:12px;border-radius:8px;background:#0b1222;color:#f8fafc;border:1px solid #334155;width:auto">
              ${{Object.entries(state.engines).map(([k,n])=>`<option value="${{k}}" ${{(s.mode||'light')===k?'selected':''}}>${{esc(n)}}</option>`).join('')}}
            </select>
            <button type="button" data-song-proc-sel="${{esc(s.id)}}" title="Aufbereitung mit gewählter Engine starten">▶</button>
          </span>
        </td>
      </tr>
    `).join('') || '<tr><td colspan="5" style="text-align:center;color:#94a3b8">Keine Karaoke-Songs gefunden.</td></tr>';
  }}

  async function openSongModal(vid) {{
    const s = state.songs.find(x => x.id === vid) || {{ id: vid, song: vid, artist: '' }};
    openModal(`🎧 Song, Spuren & Text: ${{s.song}}`, `<p>Lade Spuren &amp; Songtext …</p>`);
    try {{
      const meta = await api('/karaoke/tracks/' + encodeURIComponent(vid) + '/meta');
      const lrcText = (meta.lyrics || []).map(l => {{
        const mm = String(Math.floor(l.time / 60)).padStart(2, '0');
        const ss = (l.time % 60).toFixed(2).padStart(5, '0');
        return `[${{mm}}:${{ss}}] ${{l.text}}`;
      }}).join('\\n');
      el('kaModalBody').innerHTML = `
        <div class="ka-audio-box">
          <strong>🎛 Gespeicherte Audiospuren (${{meta.has_stems ? (meta.status==='ready' ? '✅ vorhanden · ' + meta.mode : 'vorhanden') : '⚪ noch nicht erstellt'}})</strong>
          ${{meta.has_stems ? `
            <label style="margin:0">🎹 Instrumental (Melodie)<audio controls preload="none" src="${{PREFIX}}/karaoke/tracks/${{encodeURIComponent(vid)}}/instrumental?v=${{meta.updated_at||Date.now()}}"></audio></label>
            <label style="margin:0">🎤 Gesangsspur (Vocals)<audio controls preload="none" src="${{PREFIX}}/karaoke/tracks/${{encodeURIComponent(vid)}}/vocals?v=${{meta.updated_at||Date.now()}}"></audio></label>
          ` : `<p style="margin:0;color:#94a3b8">Noch keine getrennten Spuren vorhanden. Klicke unten auf „Spuren erstellen“.</p>`}}
          <div class="ka-actions">
            <button type="button" id="kaModalProcLight">⚡ Spuren &amp; Text (Ultra-Leicht)</button>
            <button type="button" id="kaModalProcAi">🤖 Spuren &amp; Text (KI)</button>
            <button type="button" id="kaModalGenLyrics" class="is-primary">📝 Songtext prüfen &amp; generieren (LRCLIB + KI)</button>
            <button type="button" id="kaModalForceAiLyrics" style="background:#7c3aed;color:#fff" title="Ignoriert LRCLIB komplett und erkennt den Text direkt per KI (Whisper)">🤖 KI-Text erzwingen (ohne LRCLIB)</button>
          </div>
          ${{meta.lyrics_source ? `<small style="color:#94a3b8">Aktuelle Textquelle: <strong style="color:#7dd3fc">${{esc(meta.lyrics_source)}}</strong></small>` : ''}}
        </div>
        <form id="kaLyricsForm" style="display:grid;gap:8px">
          <label style="margin:0"><strong>📝 Synchroner Karaoke-Songtext (LRC-Format)</strong>
            <textarea name="lrc" rows="10" style="font-family:monospace;font-size:12.5px;margin-top:6px" placeholder="[00:12.50] Erste Zeile …">${{esc(lrcText)}}</textarea>
          </label>
          <div class="ka-actions" style="justify-content:flex-end">
            <button type="submit" class="is-primary">✓ Songtext speichern</button>
          </div>
        </form>
      `;
      el('kaModalProcLight').onclick = async () => {{
        await api('/api/admin/karaoke/songs/' + encodeURIComponent(vid) + '/process', {{ method: 'POST', body: {{ mode: 'light' }} }});
        toast('Ultra-Leicht Aufbereitung gestartet.');
        loadData(true);
      }};
      el('kaModalProcAi').onclick = async () => {{
        await api('/api/admin/karaoke/songs/' + encodeURIComponent(vid) + '/process', {{ method: 'POST', body: {{ mode: 'ai' }} }});
        toast('KI-Aufbereitung gestartet.');
        loadData(true);
      }};
      el('kaModalGenLyrics').onclick = async () => {{
        await api('/api/admin/karaoke/songs/' + encodeURIComponent(vid) + '/lyrics/generate', {{ method: 'POST', body: {{}} }});
        toast('Songtext-Prüfung & KI-Generierung gestartet (ca. 30–60 Sek.).');
        loadData(true);
      }};
      el('kaModalForceAiLyrics').onclick = async () => {{
        await api('/api/admin/karaoke/songs/' + encodeURIComponent(vid) + '/lyrics/generate', {{ method: 'POST', body: {{ force_ai: true }} }});
        toast('Reine KI-Texterkennung (ohne LRCLIB) gestartet (ca. 30–60 Sek.).');
        loadData(true);
      }};
      el('kaLyricsForm').onsubmit = async ev => {{
        ev.preventDefault();
        const lrc = String(new FormData(ev.target).get('lrc') || '');
        const res = await api('/api/admin/karaoke/songs/' + encodeURIComponent(vid) + '/lyrics', {{ method: 'POST', body: {{ lrc }} }});
        toast(`Songtext gespeichert (${{res.count}} Zeilen).${{res.sync||''}}`);
        loadData(true);
      }};
    }} catch (err) {{
      el('kaModalBody').innerHTML = `<p style="color:#fca5a5">Fehler: ${{esc(err.message)}}</p>`;
    }}
  }}

  function fmtDur(sec) {{
    sec = Math.max(0, Math.round(sec || 0));
    const m = Math.floor(sec / 60);
    const s = String(sec % 60).padStart(2, '0');
    return `${{m}}:${{s}}`;
  }}

  function renderQueue() {{
    if(!el('kaRuns'))el('kaQBody').closest('table').insertAdjacentHTML('afterend','<div id="kaRuns"></div>');
    el('kaRuns').innerHTML='<h3>Laufzeiten · letzte 250 Aufträge</h3><div class="ka-table-wrap"><table class="ka-table"><thead><tr><th>Ende</th><th>Titel und Kanal-ID</th><th>Auswahl → verwendet</th><th>Trennung</th><th>Gesamt</th></tr></thead><tbody>'+
      state.runs.map(r=>`<tr><td>${{new Date(r.at*1000).toLocaleString('de-DE')}}</td><td>${{esc(r.title)}} · ${{r.channel||'–'}}</td><td>${{esc(state.engines[r.requested])}} → ${{esc(state.engines[r.used]||'–')}} ${{r.status==='error'?'Fehler '+esc(r.error||''):''}} ${{esc(r.sync)}}</td><td>${{r.stems??'–'}} s</td><td>${{r.seconds}} s</td></tr>`).join('')+'</tbody></table></div>';
    const q = (el('kaQSearch').value || '').toLowerCase();
    const st = el('kaQStatus').value;
    const list = state.queue.filter(j => {{
      if (st === 'active' && j.status !== 'processing' && j.status !== 'queued') return false;
      if (st === 'ready' && j.status !== 'ready') return false;
      if (st === 'error' && j.status !== 'error') return false;
      return !q || `${{j.title}} ${{j.channel_title}} ${{j.message}} ${{j.status}}`.toLowerCase().includes(q);
    }});
    const badges = {{ processing: ['warn', '⏳ Verarbeitung'], queued: ['warn', '🕒 Warteschlange'], ready: ['ok', '✅ Fertig'], error: ['err', '❌ Fehler'] }};
    const nowSec = state.now || Math.floor(Date.now() / 1000);
    el('kaQBody').innerHTML = list.map(j => {{
      const [cls, lbl] = badges[j.status] || ['muted', j.status];
      const pct = Math.max(0, Math.min(100, Number(j.progress || 0)));
      const elapsed = j.started_at ? Math.max(0, nowSec - j.started_at) : 0;
      const etaTxt = (j.eta_seconds != null && j.eta_seconds > 0) ? `ca. ${{fmtDur(j.eta_seconds)}} Rest` : (j.status === 'processing' ? 'Zeit wird berechnet …' : '');
      const progressBlock = (j.status === 'processing' || j.status === 'queued') ? `
        <div class="ka-prog">
          <div class="ka-prog-bar"><div class="ka-prog-fill" style="width:${{pct}}%"></div></div>
          <div class="ka-prog-meta">
            <span><strong>${{pct}} %</strong> · ${{esc(j.stage || j.message || '')}}</span>
            <span>${{elapsed ? '⏱ ' + fmtDur(elapsed) : ''}}${{elapsed && etaTxt ? ' · ' : ''}}${{esc(etaTxt)}}</span>
          </div>
        </div>
      ` : `<small>${{esc(j.message || '')}}</small>`;
      return `
        <tr>
          <td><strong>${{esc(j.title)}}</strong><br><small style="color:#94a3b8">${{esc(j.channel_title)}}</small></td>
          <td><span class="ka-pill ${{cls}}">${{lbl}}</span></td>
          <td>${{esc(state.engines[j.mode]||j.mode)}}</td>
          <td>${{j.has_stems ? '🎧 Spuren' : '—'}} · ${{j.has_lyrics ? `📝 ${{j.lyrics_count}} Zeilen` : '—'}}</td>
          <td>${{progressBlock}}</td>
          <td class="ka-actions">
            <button type="button" data-song-inspect="${{esc(j.video_id)}}">🎧 Prüfen</button>
            <button type="button" data-song-proc="${{esc(j.video_id)}}" data-proc-mode="${{esc(j.mode || 'light')}}">🔄 Neu</button>
          </td>
        </tr>
      `;
    }}).join('') || '<tr><td colspan="6" style="text-align:center;color:#94a3b8">Aktuell keine Verarbeitungs-Jobs.</td></tr>';
  }}

  let settingsLoadedOnce = false;
  function fillSettingsForm(pol) {{
    const opts = Object.entries(state.engines || {{}}).map(([k, v]) => `<option value="${{k}}">${{esc(v)}}</option>`).join('');
    el('kaSetLiveEngine').innerHTML = opts;
    el('kaSetBatchEngine').innerHTML = opts;
    const wOpts = Object.entries(state.whisper_models || {{}}).map(([k, v]) => `<option value="${{k}}">${{esc(v)}}</option>`).join('');
    el('kaSetWhisperModel').innerHTML = wOpts;
    el('kaSetLiveEngine').value = pol.live_engine || 'light';
    el('kaSetLiveOverride').checked = !!pol.live_override;
    el('kaSetBatchEngine').value = pol.batch_engine || 'ai';
    el('kaSetWhisperModel').value = pol.whisper_model || 'large-v3-turbo';
    el('kaSetUpgradeLight').checked = !!pol.upgrade_light_tracks;
    el('kaSetProcessMissing').checked = !!pol.process_missing_tracks;
    el('kaSetSchedEnabled').checked = !!pol.schedule_enabled;
    el('kaSetWinStart').value = pol.window_start || '02:00';
    el('kaSetWinEnd').value = pol.window_end || '07:00';
    el('kaSetMaxWin').value = pol.max_per_window || 8;
    el('kaSetPauseLive').checked = !!pol.pause_during_live;
  }}

  function renderSettings() {{
    const pol = state.policy || state.policy_defaults || {{}};
    const sch = state.scheduler || {{}};
    if (!settingsLoadedOnce) {{
      fillSettingsForm(pol);
      settingsLoadedOnce = true;
    }}
    const badge = pol.customized
      ? '<span class="ka-pill ok">✅ Eigene Einstellungen aktiv (DB-gespeichert)</span>'
      : '<span class="ka-pill muted">ℹ️ Empfohlene Voreinstellungen aktiv</span>';
    const winBadge = sch.in_window
      ? '<span class="ka-pill ok">🕒 Im Zeitfenster</span>'
      : '<span class="ka-pill muted">🌙 Außerhalb Zeitfenster</span>';
    const liveBadge = sch.any_live
      ? '<span class="ka-pill warn">🎤 Abend läuft live</span>'
      : '<span class="ka-pill muted">⚪ Kein Abend aktiv</span>';
    el('kaSetStatus').innerHTML = `
      ${{badge}} ${{winBadge}} ${{liveBadge}}
      <span>🕒 Serverzeit: <strong>${{esc(sch.server_time || '–')}}</strong></span>
      <span>📋 Vorgemerkte Upgrade-Songs: <strong>${{sch.pending_upgrades ?? 0}}</strong></span>
      <span>✅ In diesem Fenster gestartet: <strong>${{sch.started_in_window ?? 0}} / ${{pol.max_per_window ?? 8}}</strong></span>
    `;
    const yt = state.youtube_api || {{}};
    el('kaSessionStatus').textContent = state.youtube_session_saved ? 'Sitzung hinterlegt (nicht live geprüft)' : 'Keine Sitzung hinterlegt';
    el('kaSessionClear').hidden = !state.youtube_session_saved;
    const ytSt = el('kaSetYtStatus');
    const ytClr = el('kaSetYtClear');
    if (ytSt) {{
      if (yt.configured) {{
        const srcLbl = yt.source === 'db' ? 'DB-gespeichert' : 'Umgebungsvariable';
        ytSt.innerHTML = `<span class="ka-pill ok">✅ API-Key aktiv (${{esc(yt.masked || '••••')}} · ${{srcLbl}})</span>`;
      }} else {{
        ytSt.innerHTML = `<span class="ka-pill muted">⚪ Kein API-Key eingetragen (yt-dlp-Fallback aktiv)</span>`;
      }}
    }}
    if (ytClr) ytClr.hidden = yt.source !== 'db';
  }}

  function renderAll() {{
    if (activeTab === 'channels') renderChannels();
    else if (activeTab === 'events') renderEvents();
    else if (activeTab === 'songs') renderSongs();
    else if (activeTab === 'settings') renderSettings();
    else renderQueue();
  }}

  el('kaSetApplyRec').onclick = () => {{
    fillSettingsForm(state.policy_defaults || {{}});
    toast('Empfohlene Werte eingetragen – zum Übernehmen auf „Einstellungen dauerhaft speichern“ klicken.');
  }};

  el('kaSettingsForm').onsubmit = async ev => {{
    ev.preventDefault();
    try {{
      const ytKeyVal = (el('kaSetYtKey')?.value || '').trim();
      const payload = {{
        live_engine: el('kaSetLiveEngine').value,
        live_override: el('kaSetLiveOverride').checked,
        batch_engine: el('kaSetBatchEngine').value,
        whisper_model: el('kaSetWhisperModel').value,
        upgrade_light_tracks: el('kaSetUpgradeLight').checked,
        process_missing_tracks: el('kaSetProcessMissing').checked,
        schedule_enabled: el('kaSetSchedEnabled').checked,
        window_start: el('kaSetWinStart').value,
        window_end: el('kaSetWinEnd').value,
        max_per_window: Number(el('kaSetMaxWin').value || 8),
        pause_during_live: el('kaSetPauseLive').checked,
      }};
      if (ytKeyVal) payload.youtube_api_key = ytKeyVal;
      const res = await api('/api/admin/karaoke/settings', {{ method: 'POST', body: payload }});
      state.policy = res.policy;
      if (res.youtube_api) state.youtube_api = res.youtube_api;
      if (el('kaSetYtKey')) el('kaSetYtKey').value = '';
      toast('Einstellungen dauerhaft in der Datenbank gespeichert.');
      loadData(true);
    }} catch (err) {{ toast('Fehler: ' + err.message); }}
  }};

  async function changeSession(clear) {{
    const input = el('kaSessionFile');
    const file = input.files[0];
    if (!clear && (!file || file.size > 131072)) return toast('Bitte Cookie-Datei bis 128 KiB auswählen.');
    try {{
      const body = clear ? {{ clear: true }} : {{ cookies: await file.text() }};
      const result = await api('/api/admin/karaoke/youtube/session', {{ method: 'POST', body }});
      state.youtube_session_saved = result.saved;
      input.value = '';
      renderSettings();
      toast(clear ? 'Server-Sitzung entfernt.' : 'Server-Sitzung gespeichert.');
    }} catch (err) {{ toast(err.message); }}
  }}
  el('kaSessionSave').onclick = () => changeSession(false);
  el('kaSessionClear').onclick = () => changeSession(true);
  el('kaSetYtToggle')?.addEventListener('click', () => {{
    const inp = el('kaSetYtKey');
    if (inp) inp.type = inp.type === 'password' ? 'text' : 'password';
  }});

  el('kaSetYtClear')?.addEventListener('click', async () => {{
    if (!confirm('Gespeicherten YouTube API Key wirklich entfernen?')) return;
    try {{
      const res = await api('/api/admin/karaoke/settings', {{ method: 'POST', body: {{ clear_youtube_api_key: true }} }});
      if (res.youtube_api) state.youtube_api = res.youtube_api;
      if (el('kaSetYtKey')) el('kaSetYtKey').value = '';
      toast('YouTube API Key entfernt.');
      renderSettings();
    }} catch (err) {{ toast('Fehler: ' + err.message); }}
  }});

  el('kaSetYtTest')?.addEventListener('click', async () => {{
    const btn = el('kaSetYtTest');
    if (btn) btn.disabled = true;
    try {{
      const ytKeyVal = (el('kaSetYtKey')?.value || '').trim();
      const res = await api('/api/admin/karaoke/youtube/test', {{
        method: 'POST',
        body: ytKeyVal ? {{ youtube_api_key: ytKeyVal }} : {{}},
      }});
      if (res.ok) {{
        const src = res.source === 'api' ? 'YouTube Data API v3' : 'yt-dlp-Fallback';
        const warn = res.api_error ? ` (API-Hinweis: ${{res.api_error}})` : '';
        toast(`✅ Suche erfolgreich (${{src}} · ${{res.count}} Treffer, z. B. „${{res.sample_title}}“)${{warn}}`);
      }} else {{
        toast('❌ Keine Treffer erhalten.' + (res.api_error ? ' ' + res.api_error : ''));
      }}
    }} catch (err) {{ toast('Fehler beim Test: ' + err.message); }}
    finally {{ if (btn) btn.disabled = false; }}
  }});

  el('kaSetRunNow').onclick = async () => {{
    try {{
      const res = await api('/api/admin/karaoke/settings/run-now', {{ method: 'POST', body: {{}} }});
      if (res.started) {{
        toast(`Hintergrund-Upgrade gestartet: ${{res.title}} (${{state.engines[res.engine] || res.engine}})`);
      }} else if (res.reason === 'live_active') {{
        toast('Pausiert: Es läuft gerade ein Karaoke-Abend.');
      }} else {{
        toast('Aktuell stehen keine Songs für ein Hintergrund-Upgrade aus.');
      }}
      loadData(true);
    }} catch (err) {{ toast('Fehler: ' + err.message); }}
  }};

  for (const id of ['kaChSearch','kaChStatus','kaChEngine','kaEvSearch','kaEvStatus','kaSongSearch','kaSongStems','kaSongLyrics','kaQSearch','kaQStatus']) {{
    el(id)?.addEventListener('input', renderAll);
    el(id)?.addEventListener('change', renderAll);
  }}
  el('kaRefreshBtn').onclick = () => loadData(false);

  el('karaokeAdminApp').addEventListener('click', async e => {{
    const chBtn = e.target.closest('[data-edit-ch]');
    if (chBtn) return openChannelModal(Number(chBtn.dataset.editCh));
    const inspBtn = e.target.closest('[data-song-inspect]');
    if (inspBtn) return openSongModal(inspBtn.dataset.songInspect);
    const forceAiBtn = e.target.closest('[data-song-force-ai]');
    if (forceAiBtn) {{
      try {{
        await api('/api/admin/karaoke/songs/' + encodeURIComponent(forceAiBtn.dataset.songForceAi) + '/lyrics/generate', {{
          method: 'POST', body: {{ force_ai: true }}
        }});
        toast('🤖 Reine KI-Texterkennung (ohne LRCLIB) gestartet.');
        loadData(true);
      }} catch (err) {{ toast('Fehler: ' + err.message); }}
      return;
    }}
    const procSelBtn = e.target.closest('[data-song-proc-sel]');
    if (procSelBtn) {{
      const vid = procSelBtn.dataset.songProcSel;
      const sel = el('karaokeAdminApp').querySelector(`[data-eng-select="${{CSS.escape(vid)}}"]`);
      const mode = sel ? sel.value : 'light';
      try {{
        await api('/api/admin/karaoke/songs/' + encodeURIComponent(vid) + '/process', {{
          method: 'POST', body: {{ mode }}
        }});
        toast(`Aufbereitung (${{state.engines[mode] || mode}}) in die Warteschlange gestellt.`);
        loadData(true);
      }} catch (err) {{ toast('Fehler: ' + err.message); }}
      return;
    }}
    const procBtn = e.target.closest('[data-song-proc]');
    if (procBtn) {{
      try {{
        await api('/api/admin/karaoke/songs/' + encodeURIComponent(procBtn.dataset.songProc) + '/process', {{
          method: 'POST', body: {{ mode: procBtn.dataset.procMode || 'light' }}
        }});
        toast('Karaoke-Aufbereitung in die Warteschlange gestellt.');
        loadData(true);
      }} catch (err) {{ toast('Fehler: ' + err.message); }}
      return;
    }}
    const renBtn = e.target.closest('[data-ev-rename]');
    if (renBtn) {{
      const next = prompt('Neuer Name für den Karaoke-Abend:', renBtn.dataset.evName || '');
      if (!next || !next.trim()) return;
      try {{
        await api('/api/admin/karaoke/events/' + renBtn.dataset.evRename, {{ method: 'POST', body: {{ op: 'rename', name: next.trim() }} }});
        toast('Abendname geändert.');
        loadData(true);
      }} catch (err) {{ toast('Fehler: ' + err.message); }}
      return;
    }}
    const closeBtn = e.target.closest('[data-ev-close]');
    if (closeBtn) {{
      if (!confirm('Laufenden Karaoke-Abend wirklich beenden?')) return;
      try {{
        await api('/api/admin/karaoke/events/' + closeBtn.dataset.evClose, {{ method: 'POST', body: {{ op: 'close' }} }});
        toast('Karaoke-Abend beendet.');
        loadData(true);
      }} catch (err) {{ toast('Fehler: ' + err.message); }}
      return;
    }}
    const openBtn = e.target.closest('[data-ev-open]');
    if (openBtn) {{
      const nm = prompt('Name für den neuen Karaoke-Abend:', 'Karaoke Night');
      if (!nm || !nm.trim()) return;
      try {{
        await api('/api/admin/karaoke/events/' + openBtn.dataset.evOpen, {{ method: 'POST', body: {{ op: 'open', name: nm.trim() }} }});
        toast('Neuer Karaoke-Abend gestartet!');
        loadData(true);
      }} catch (err) {{ toast('Fehler: ' + err.message); }}
    }}
  }});

  loadData(false);
  setInterval(() => {{
    if (document.visibilityState === 'visible' && (activeTab === 'queue' || state.queue.some(j => j.status === 'processing' || j.status === 'queued'))) {{
      loadData(true);
    }}
  }}, 2000);
}})();
</script>'''
