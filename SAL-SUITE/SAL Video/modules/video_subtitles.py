"""Nächtliche automatische Untertitel-Erstellung (Deutsch, WebVTT) & synchrone Musik-Lyrics für den SAL Video-Player."""
from __future__ import annotations

import datetime as dt
import importlib.util
import json
import logging
import re
import subprocess
import sys
import threading
import time
from contextlib import closing
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from fastapi import HTTPException, Request
from fastapi.responses import Response

logger = logging.getLogger(__name__)

_HHMM_RE = re.compile(r"^([01]\d|2[0-3]):([0-5]\d)$")
_VIDEO_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
_MUSIC_HINT_RE = re.compile(
    r"\b(music|musik|song|lyrics|songtext|karaoke|official\s+video|musikvideo|feat\.?|ft\.?|remix|cover|acoustic|live\s+session|single|album)\b",
    re.IGNORECASE,
)

DEFAULT_SETTINGS: Dict[str, Any] = {
    "enabled": True,
    "window_start": "01:00",
    "window_end": "06:00",
    "max_per_window": 15,
    "whisper_model": "small",
    "include_lyrics": True,
}

_worker_lock = threading.Lock()
_worker_started = False
_manual_queue: List[str] = []
_wakeup_event = threading.Event()
_state_lock = threading.Lock()
_runtime_status: Dict[str, Any] = {
    "running": False,
    "current_video_id": "",
    "current_stage": "",
    "last_run_at": 0,
    "last_window_day": "",
    "processed_tonight": 0,
    "recent": [],
}


def subtitles_root(videos_dir: Path) -> Path:
    root = Path(videos_dir) / "subtitles"
    root.mkdir(parents=True, exist_ok=True)
    return root


def video_subtitle_dir(videos_dir: Path, video_id: str) -> Path:
    safe = re.sub(r"[^A-Za-z0-9_-]", "", str(video_id))[:64]
    return subtitles_root(videos_dir) / safe


def de_vtt_path(videos_dir: Path, video_id: str) -> Path:
    return video_subtitle_dir(videos_dir, video_id) / "de.vtt"


def lyrics_json_path(videos_dir: Path, video_id: str) -> Path:
    return video_subtitle_dir(videos_dir, video_id) / "lyrics.json"


def lyrics_vtt_path(videos_dir: Path, video_id: str) -> Path:
    return video_subtitle_dir(videos_dir, video_id) / "lyrics.vtt"


def has_subtitles_de(videos_dir: Path, video_id: str) -> bool:
    if not _VIDEO_ID_RE.fullmatch(str(video_id or "")):
        return False
    p = de_vtt_path(videos_dir, video_id)
    return p.is_file() and p.stat().st_size > 10


def read_video_lyrics(videos_dir: Path, video_id: str) -> List[Dict[str, Any]]:
    """Liest synchrone Lyrics aus /data/videos/subtitles/{video_id}/lyrics.json oder fällt auf Karaoke-Track zurück."""
    if not _VIDEO_ID_RE.fullmatch(str(video_id or "")):
        return []
    for candidate in (
        lyrics_json_path(videos_dir, video_id),
        Path(videos_dir) / "karaoke-tracks" / str(video_id) / "lyrics.json",
        Path(videos_dir).parent / "karaoke-tracks" / str(video_id) / "lyrics.json",
    ):
        if candidate.is_file():
            try:
                parsed = json.loads(candidate.read_text(encoding="utf-8"))
                if isinstance(parsed, list) and parsed:
                    return parsed
            except Exception:
                continue
    return []


def _parse_hhmm(value: str, fallback: str) -> str:
    raw = str(value or "").strip()
    return raw if _HHMM_RE.match(raw) else fallback


def _berlin_now() -> dt.datetime:
    try:
        from zoneinfo import ZoneInfo

        return dt.datetime.now(ZoneInfo("Europe/Berlin"))
    except Exception:
        return dt.datetime.now(dt.timezone(dt.timedelta(hours=1)))


def is_within_nightly_window(window_start: str, window_end: str, now_dt: Optional[dt.datetime] = None) -> bool:
    now = now_dt or _berlin_now()
    sh, sm = map(int, _parse_hhmm(window_start, "01:00").split(":"))
    eh, em = map(int, _parse_hhmm(window_end, "06:00").split(":"))
    cur = now.hour * 60 + now.minute
    start_m = sh * 60 + sm
    end_m = eh * 60 + em
    if start_m == end_m:
        return True
    if start_m < end_m:
        return start_m <= cur < end_m
    return cur >= start_m or cur < end_m


def load_settings(videos_dir: Path) -> Dict[str, Any]:
    cfg_file = subtitles_root(videos_dir) / "_config.json"
    out = dict(DEFAULT_SETTINGS)
    if cfg_file.is_file():
        try:
            raw = json.loads(cfg_file.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                out["enabled"] = bool(raw.get("enabled", out["enabled"]))
                out["window_start"] = _parse_hhmm(raw.get("window_start", out["window_start"]), out["window_start"])
                out["window_end"] = _parse_hhmm(raw.get("window_end", out["window_end"]), out["window_end"])
                try:
                    out["max_per_window"] = max(1, min(200, int(raw.get("max_per_window", out["max_per_window"]))))
                except (TypeError, ValueError):
                    pass
                wm = str(raw.get("whisper_model") or out["whisper_model"]).strip()
                if wm in ("small", "medium", "large-v3-turbo", "large-v3"):
                    out["whisper_model"] = wm
                out["include_lyrics"] = bool(raw.get("include_lyrics", out["include_lyrics"]))
        except Exception:
            pass
    return out


def save_settings(videos_dir: Path, updates: Dict[str, Any]) -> Dict[str, Any]:
    cur = load_settings(videos_dir)
    if "enabled" in updates:
        cur["enabled"] = bool(updates["enabled"])
    if "window_start" in updates:
        cur["window_start"] = _parse_hhmm(updates["window_start"], cur["window_start"])
    if "window_end" in updates:
        cur["window_end"] = _parse_hhmm(updates["window_end"], cur["window_end"])
    if "max_per_window" in updates:
        try:
            cur["max_per_window"] = max(1, min(200, int(updates["max_per_window"])))
        except (TypeError, ValueError):
            pass
    if "whisper_model" in updates:
        wm = str(updates["whisper_model"] or "").strip()
        if wm in ("small", "medium", "large-v3-turbo", "large-v3"):
            cur["whisper_model"] = wm
    if "include_lyrics" in updates:
        cur["include_lyrics"] = bool(updates["include_lyrics"])
    (subtitles_root(videos_dir) / "_config.json").write_text(
        json.dumps(cur, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    return cur


def _fmt_vtt_ts(seconds: float) -> str:
    s = max(0.0, float(seconds))
    hrs = int(s // 3600)
    mins = int((s % 3600) // 60)
    secs = s % 60
    return f"{hrs:02d}:{mins:02d}:{secs:06.3f}"


def lines_to_vtt(lines: List[Dict[str, Any]]) -> str:
    blocks = ["WEBVTT", ""]
    for ln in lines:
        txt = str(ln.get("text") or "").strip()
        if not txt:
            continue
        t0 = float(ln.get("time", 0.0))
        t1 = max(t0 + 0.4, float(ln.get("end", t0 + 3.5)))
        blocks.append(f"{_fmt_vtt_ts(t0)} --> {_fmt_vtt_ts(t1)}")
        blocks.append(txt.replace("-->", "->"))
        blocks.append("")
    return "\n".join(blocks)


def _run_de_subtitles_worker(video_path: Path, whisper_model: str = "small") -> List[Dict[str, Any]]:
    """Läuft im isolierten Subprozess: transkribiert Deutsch mit Silero-VAD via faster-whisper int8."""
    from faster_whisper import WhisperModel  # type: ignore
    from modules.karaoke_processor import _decode_audio_16k

    audio = _decode_audio_16k(video_path)
    if audio.size == 0:
        return []
    model_name = whisper_model if whisper_model in ("small", "medium", "large-v3-turbo", "large-v3") else "small"
    model = WhisperModel(model_name, device="cpu", compute_type="int8", cpu_threads=2)
    segments, _ = model.transcribe(
        audio,
        language="de",
        vad_filter=True,
        beam_size=5,
        condition_on_previous_text=True,
    )
    cues: List[Dict[str, Any]] = []
    for seg in segments:
        txt = (seg.text or "").strip()
        if not txt:
            continue
        cues.append({
            "time": round(float(seg.start), 3),
            "end": round(max(float(seg.start) + 0.35, float(seg.end)), 3),
            "text": txt,
        })
    return cues


def generate_german_subtitles(videos_dir: Path, video_id: str, video_path: Path, whisper_model: str = "small") -> bool:
    """Erzeugt /data/videos/subtitles/{video_id}/de.vtt via isoliertem faster-whisper Subprozess."""
    if not video_path.is_file() or importlib.util.find_spec("faster_whisper") is None:
        return False
    out_dir = video_subtitle_dir(videos_dir, video_id)
    out_dir.mkdir(parents=True, exist_ok=True)
    tmp_json = out_dir / "_de_cues.json"
    app_root = Path(__file__).resolve().parent.parent
    from modules.karaoke_processor import _ai_subprocess_env

    try:
        proc = subprocess.run(
            [
                sys.executable, "-m", "modules.video_subtitles",
                "--transcribe-de", str(video_path), str(tmp_json), whisper_model,
            ],
            cwd=str(app_root),
            env=_ai_subprocess_env(),
            capture_output=True,
            text=True,
            timeout=1800,
        )
        if proc.returncode != 0 or not tmp_json.is_file():
            logger.warning("Untertitel-Subprozess fehlgeschlagen für %s (Code %s): %s", video_id, proc.returncode, (proc.stderr or "")[-250:])
            return False
        cues = json.loads(tmp_json.read_text(encoding="utf-8"))
        if not isinstance(cues, list) or not cues:
            return False
        vtt_text = lines_to_vtt(cues)
        de_vtt_path(videos_dir, video_id).write_text(vtt_text, encoding="utf-8")
        return True
    except Exception as exc:
        logger.warning("Untertitel-Erstellung für %s fehlgeschlagen: %s", video_id, exc)
        return False
    finally:
        tmp_json.unlink(missing_ok=True)


def _is_music_video(row: Dict[str, Any], videos_dir: Path) -> bool:
    if (row.get("song_title") or "").strip() or (row.get("song_artist") or "").strip():
        return True
    vid = str(row.get("id") or "")
    if (Path(videos_dir) / "karaoke-tracks" / vid / "lyrics.json").is_file():
        return True
    hay = f"{row.get('title') or ''} {row.get('tags') or ''}"
    return bool(_MUSIC_HINT_RE.search(hay))


def generate_music_lyrics(videos_dir: Path, row: Dict[str, Any], video_path: Path) -> bool:
    """Holt/erstellt synchrone Lyrics für Musikvideos und speichert lyrics.json + lyrics.vtt."""
    from modules.karaoke_processor import _transcribe_lyrics_ai, fetch_lrclib_lyrics, parse_song_metadata

    vid = str(row.get("id") or "")
    out_dir = video_subtitle_dir(videos_dir, vid)
    out_dir.mkdir(parents=True, exist_ok=True)

    # 1. Bestehenden Karaoke-Track wiederverwenden
    for candidate in (
        Path(videos_dir) / "karaoke-tracks" / vid / "lyrics.json",
        Path(videos_dir).parent / "karaoke-tracks" / vid / "lyrics.json",
    ):
        if candidate.is_file():
            try:
                lines = json.loads(candidate.read_text(encoding="utf-8"))
                if isinstance(lines, list) and lines:
                    lyrics_json_path(videos_dir, vid).write_text(json.dumps(lines, ensure_ascii=False), encoding="utf-8")
                    lyrics_vtt_path(videos_dir, vid).write_text(lines_to_vtt(lines), encoding="utf-8")
                    return True
            except Exception:
                pass

    # 2. LRCLIB abfragen
    song = (row.get("song_title") or "").strip()
    artist = (row.get("song_artist") or "").strip()
    if not song:
        song, parsed_art = parse_song_metadata(str(row.get("title") or ""))
        if not artist:
            artist = parsed_art
    lines = fetch_lrclib_lyrics(song or str(row.get("title") or ""), artist)

    # 3. Fallback: Whisper-Transkription
    if not lines and video_path.is_file() and importlib.util.find_spec("faster_whisper") is not None:
        hint = " - ".join(p for p in (artist, song) if p)
        lines = _transcribe_lyrics_ai(video_path, whisper_model="small", initial_prompt=hint)

    if not lines:
        return False
    lyrics_json_path(videos_dir, vid).write_text(json.dumps(lines, ensure_ascii=False), encoding="utf-8")
    lyrics_vtt_path(videos_dir, vid).write_text(lines_to_vtt(lines), encoding="utf-8")
    return True


def _karaoke_event_active(database: Callable[[], Any]) -> bool:
    try:
        with closing(database()) as db:
            row = db.execute("SELECT 1 FROM karaoke_channels WHERE join_code IS NOT NULL LIMIT 1").fetchone()
            return bool(row)
    except Exception:
        return False


def _fetch_video_row(database: Callable[[], Any], video_id: str) -> Optional[Dict[str, Any]]:
    with closing(database()) as db:
        cols = {r["name"] for r in db.execute("PRAGMA table_info(videos)").fetchall()}
        extra = ""
        for c in ("song_title", "song_artist", "tags"):
            extra += f", {c}" if c in cols else f", '' AS {c}"
        row = db.execute(f"SELECT id, filename, title{extra} FROM videos WHERE id=?", (video_id,)).fetchone()
        return dict(row) if row else None


def _list_candidate_videos(database: Callable[[], Any], limit: int = 200) -> List[Dict[str, Any]]:
    with closing(database()) as db:
        cols = {r["name"] for r in db.execute("PRAGMA table_info(videos)").fetchall()}
        extra = ""
        for c in ("song_title", "song_artist", "tags"):
            extra += f", {c}" if c in cols else f", '' AS {c}"
        rows = db.execute(
            f"SELECT id, filename, title{extra} FROM videos ORDER BY created_at DESC LIMIT ?",
            (int(limit),),
        ).fetchall()
        return [dict(r) for r in rows]


def _process_single_video(
    videos_dir: Path,
    row: Dict[str, Any],
    settings: Dict[str, Any],
    force: bool = False,
) -> Dict[str, Any]:
    vid = str(row["id"])
    vpath = Path(videos_dir) / str(row.get("filename") or "")
    sub_ok = has_subtitles_de(videos_dir, vid)
    lyr_ok = lyrics_json_path(videos_dir, vid).is_file()
    did_sub = False
    did_lyr = False

    if (force or not sub_ok) and vpath.is_file():
        with _state_lock:
            _runtime_status["current_video_id"] = vid
            _runtime_status["current_stage"] = "Untertitel (DE) generieren …"
        did_sub = generate_german_subtitles(videos_dir, vid, vpath, whisper_model=settings.get("whisper_model", "small"))
        if did_sub:
            sub_ok = True

    if settings.get("include_lyrics", True) and (force or not lyr_ok) and _is_music_video(row, videos_dir):
        with _state_lock:
            _runtime_status["current_video_id"] = vid
            _runtime_status["current_stage"] = "Musik-Lyrics abrufen …"
        did_lyr = generate_music_lyrics(videos_dir, row, vpath)
        if did_lyr:
            lyr_ok = True

    rec = {
        "video_id": vid,
        "title": str(row.get("title") or "")[:120],
        "at": int(time.time()),
        "subtitles_de": sub_ok,
        "lyrics": lyr_ok,
        "generated_sub": did_sub,
        "generated_lyrics": did_lyr,
    }
    with _state_lock:
        _runtime_status["last_run_at"] = rec["at"]
        _runtime_status["recent"] = ([rec] + list(_runtime_status.get("recent") or []))[:40]
    return rec


def _scheduler_loop(database: Callable[[], Any], videos_dir: Path) -> None:
    from modules import karaoke_processor

    while True:
        try:
            # 1. Manuelle Aufträge bevorzugen
            manual_vid: Optional[str] = None
            with _worker_lock:
                if _manual_queue:
                    manual_vid = _manual_queue.pop(0)

            if manual_vid:
                settings = load_settings(videos_dir)
                row = _fetch_video_row(database, manual_vid)
                if row:
                    with _state_lock:
                        _runtime_status["running"] = True
                    try:
                        _process_single_video(videos_dir, row, settings, force=True)
                    finally:
                        with _state_lock:
                            _runtime_status["running"] = False
                            _runtime_status["current_video_id"] = ""
                            _runtime_status["current_stage"] = ""
                continue

            # 2. Nächtliches Zeitfenster prüfen
            settings = load_settings(videos_dir)
            now_dt = _berlin_now()
            day_key = now_dt.strftime("%Y-%m-%d")
            with _state_lock:
                if _runtime_status.get("last_window_day") != day_key:
                    _runtime_status["last_window_day"] = day_key
                    _runtime_status["processed_tonight"] = 0
                processed_tonight = int(_runtime_status.get("processed_tonight") or 0)

            if (
                settings.get("enabled")
                and is_within_nightly_window(settings["window_start"], settings["window_end"], now_dt)
                and processed_tonight < int(settings.get("max_per_window", 15))
                and karaoke_processor.is_worker_idle()
                and not _karaoke_event_active(database)
            ):
                candidates = _list_candidate_videos(database, limit=300)
                target = None
                for row in candidates:
                    vid = str(row["id"])
                    need_sub = not has_subtitles_de(videos_dir, vid) and (Path(videos_dir) / str(row.get("filename") or "")).is_file()
                    need_lyr = settings.get("include_lyrics", True) and _is_music_video(row, videos_dir) and not lyrics_json_path(videos_dir, vid).is_file()
                    if need_sub or need_lyr:
                        target = row
                        break
                if target:
                    with _state_lock:
                        _runtime_status["running"] = True
                    try:
                        _process_single_video(videos_dir, target, settings, force=False)
                        with _state_lock:
                            _runtime_status["processed_tonight"] = int(_runtime_status.get("processed_tonight") or 0) + 1
                    finally:
                        with _state_lock:
                            _runtime_status["running"] = False
                            _runtime_status["current_video_id"] = ""
                            _runtime_status["current_stage"] = ""
                    time.sleep(2)
                    continue
        except Exception:
            logger.exception("Fehler im nächtlichen Untertitel-Worker")

        _wakeup_event.wait(timeout=60.0)
        _wakeup_event.clear()


def ensure_subtitle_worker(database: Callable[[], Any], videos_dir: Path) -> None:
    global _worker_started
    with _worker_lock:
        if not _worker_started:
            threading.Thread(
                target=_scheduler_loop,
                args=(database, Path(videos_dir)),
                name="sal-video-subtitles-worker",
                daemon=True,
            ).start()
            _worker_started = True


def install_video_subtitles(
    app,
    database: Callable[[], Any],
    current: Callable[[Request], Any],
    admin: Callable[[Request], Any],
    video_access: Callable[[str, Request], Any],
    videos_dir: Path,
    prefix: str,
) -> None:
    vdir = Path(videos_dir)
    subtitles_root(vdir)

    @app.on_event("startup")
    def _start_subtitle_scheduler():
        ensure_subtitle_worker(database, vdir)

    @app.get("/api/videos/{video_id}/subtitles/de.vtt")
    def get_video_subtitles_de(video_id: str, request: Request):
        if not _VIDEO_ID_RE.fullmatch(video_id):
            raise HTTPException(422, "Ungültige Video-ID.")
        video_access(video_id, request)
        p = de_vtt_path(vdir, video_id)
        if not p.is_file():
            raise HTTPException(404, "Keine deutschen Untertitel vorhanden.")
        return Response(
            p.read_text(encoding="utf-8"),
            media_type="text/vtt; charset=utf-8",
            headers={"Cache-Control": "public, max-age=300"},
        )

    @app.get("/api/videos/{video_id}/lyrics")
    def get_video_lyrics(video_id: str, request: Request):
        if not _VIDEO_ID_RE.fullmatch(video_id):
            raise HTTPException(422, "Ungültige Video-ID.")
        video_access(video_id, request)
        has_de = has_subtitles_de(vdir, video_id)
        lyrics = read_video_lyrics(vdir, video_id)
        return {
            "video_id": video_id,
            "has_subtitles_de": has_de,
            "subtitles_de_url": f"{prefix}/api/videos/{video_id}/subtitles/de.vtt" if has_de else "",
            "has_lyrics": len(lyrics) > 0,
            "lyrics": lyrics,
        }

    @app.get("/api/admin/subtitles/status")
    def admin_subtitles_status(request: Request):
        admin(request)
        settings = load_settings(vdir)
        rows = _list_candidate_videos(database, limit=1000)
        total = len(rows)
        with_de = sum(1 for r in rows if has_subtitles_de(vdir, r["id"]))
        with_lyr = sum(1 for r in rows if len(read_video_lyrics(vdir, r["id"])) > 0)
        with _state_lock:
            rt = dict(_runtime_status)
        with _worker_lock:
            queued = list(_manual_queue)
        return {
            "settings": settings,
            "within_window": is_within_nightly_window(settings["window_start"], settings["window_end"]),
            "whisper_available": importlib.util.find_spec("faster_whisper") is not None,
            "karaoke_event_active": _karaoke_event_active(database),
            "counts": {
                "total_videos": total,
                "with_subtitles_de": with_de,
                "missing_subtitles_de": max(0, total - with_de),
                "with_lyrics": with_lyr,
            },
            "manual_queue": queued,
            "runtime": rt,
        }

    @app.post("/api/admin/subtitles/settings")
    def admin_subtitles_settings(request: Request, data: dict):
        admin(request)
        updated = save_settings(vdir, data or {})
        _wakeup_event.set()
        return {"ok": True, "settings": updated}

    @app.post("/api/admin/subtitles/run")
    def admin_subtitles_run(request: Request, data: dict):
        admin(request)
        ensure_subtitle_worker(database, vdir)
        payload = data or {}
        vid = str(payload.get("video_id") or "").strip()
        enqueued: List[str] = []
        if vid:
            if not _VIDEO_ID_RE.fullmatch(vid):
                raise HTTPException(422, "Ungültige Video-ID.")
            row = _fetch_video_row(database, vid)
            if not row:
                raise HTTPException(404, "Video nicht gefunden.")
            with _worker_lock:
                if vid not in _manual_queue:
                    _manual_queue.append(vid)
                    enqueued.append(vid)
        else:
            limit = max(1, min(50, int(payload.get("limit") or 5)))
            rows = _list_candidate_videos(database, limit=500)
            with _worker_lock:
                for r in rows:
                    if len(enqueued) >= limit:
                        break
                    r_vid = str(r["id"])
                    if not has_subtitles_de(vdir, r_vid) and r_vid not in _manual_queue:
                        _manual_queue.append(r_vid)
                        enqueued.append(r_vid)
        _wakeup_event.set()
        return {"ok": True, "enqueued": enqueued, "count": len(enqueued)}


def _cli_main(argv: List[str]) -> int:
    if len(argv) >= 3 and argv[0] == "--transcribe-de":
        video_path, out_json = Path(argv[1]), Path(argv[2])
        model_name = argv[3] if len(argv) >= 4 else "small"
        cues = _run_de_subtitles_worker(video_path, whisper_model=model_name)
        out_json.write_text(json.dumps(cues, ensure_ascii=False), encoding="utf-8")
        return 0
    return 2


if __name__ == "__main__":
    raise SystemExit(_cli_main(sys.argv[1:]))
