"""Automatische nächtliche KI-Songtext-Generierung (Whisper API, faster-whisper, LRCLIB) für SAL Music."""
from __future__ import annotations

import datetime as dt
import importlib.util
import logging
import os
import queue
import re
import secrets
import threading
import time
from html import escape
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

import httpx
from fastapi import HTTPException, Request
from fastapi.responses import JSONResponse, RedirectResponse
from sqlalchemy import select, text
from sqlalchemy.orm import joinedload

logger = logging.getLogger(__name__)

_job_queue: "queue.Queue[str]" = queue.Queue()
_worker_lock = threading.Lock()
_worker_started = False
_cancel_active_event = threading.Event()
_schedule_wakeup_event = threading.Event()
_force_run_now_event = threading.Event()
_live_lock = threading.Lock()
_live_progress: Dict[str, Any] = {}
_last_nightly_sweep_day: str = ""
_whisper_model_cache: Dict[str, Any] = {}

_HHMM_RE = re.compile(r"^([01]\d|2[0-3]):([0-5]\d)$")
_LRC_TAG_RE = re.compile(r"\[(\d{1,2}):(\d{2})(?:[.:](\d{1,3}))?\]\s*")
_LRC_META_RE = re.compile(r"^\[(ti|ar|al|by|offset|re|ve|length):[^\]]*\]\s*$", re.IGNORECASE)

PROVIDER_LABELS: Dict[str, str] = {
    "auto": "Automatisch (Whisper API → Lokales Whisper → LRCLIB)",
    "whisper_api": "Nur OpenAI-kompatible Whisper API",
    "faster_whisper": "Nur lokales faster-whisper",
    "lrclib": "Nur LRCLIB-Datenbank",
}

WHISPER_LOCAL_MODELS = ("tiny", "base", "small", "medium", "large-v3-turbo")

_HALLUCINATION_RE = re.compile(
    r"^(untertitel\s+(der|von)\b|amara\.org|vielen dank f[üu]rs zuschauen|thank you for watching|"
    r"subscribe|abonnier|musik|music|\[musik\]|\[music\]|\(musik\)|\(music\)|♪+|\.+)$",
    re.IGNORECASE,
)


def _parse_hhmm(value: str, fallback: str) -> str:
    raw = (value or "").strip()
    return raw if _HHMM_RE.match(raw) else fallback


def is_within_lyrics_window(
    window_start: str,
    window_end: str,
    now_dt: Optional[dt.datetime] = None,
) -> bool:
    start_s = _parse_hhmm(window_start, "01:00")
    end_s = _parse_hhmm(window_end, "05:30")
    if start_s == end_s:
        return True
    now = now_dt or dt.datetime.now()
    cur_min = now.hour * 60 + now.minute
    sh, sm = (int(x) for x in start_s.split(":"))
    eh, em = (int(x) for x in end_s.split(":"))
    start_min = sh * 60 + sm
    end_min = eh * 60 + em
    if start_min < end_min:
        return start_min <= cur_min < end_min
    return cur_min >= start_min or cur_min < end_min


def format_lrc_timestamp(seconds: float) -> str:
    sec = max(0.0, float(seconds or 0.0))
    minutes = int(sec // 60)
    rem = sec - (minutes * 60)
    whole = int(rem)
    centis = int(round((rem - whole) * 100))
    if centis >= 100:
        whole += 1
        centis = 0
    if whole >= 60:
        minutes += 1
        whole = 0
    return f"[{minutes:02d}:{whole:02d}.{centis:02d}]"


def segments_to_lrc_and_plain(segments: List[Dict[str, Any]]) -> Tuple[str, str, int]:
    lrc_lines: List[str] = []
    plain_lines: List[str] = []
    prev_norm = ""
    repeat_run = 0
    for seg in segments:
        txt = re.sub(r"\s+", " ", str(seg.get("text") or "")).strip()
        if not txt or _HALLUCINATION_RE.match(txt):
            continue
        norm = txt.lower()
        if norm == prev_norm:
            repeat_run += 1
            if repeat_run >= 3:
                continue
        else:
            prev_norm = norm
            repeat_run = 0
        start = float(seg.get("start") or 0.0)
        lrc_lines.append(f"{format_lrc_timestamp(start)} {txt}")
        plain_lines.append(txt)
    return "\n".join(lrc_lines).strip(), "\n".join(plain_lines).strip(), len(lrc_lines)


def strip_lrc_timestamps(raw_text: str) -> str:
    if not raw_text:
        return ""
    out: List[str] = []
    for line in str(raw_text).splitlines():
        trimmed = line.strip()
        if _LRC_META_RE.match(trimmed):
            continue
        cleaned = _LRC_TAG_RE.sub("", line).strip()
        if cleaned or (out and out[-1] != ""):
            out.append(cleaned)
    return "\n".join(out).strip()


def has_lrc_timestamps(raw_text: str) -> bool:
    if not raw_text:
        return False
    return bool(_LRC_TAG_RE.search(str(raw_text)))


def faster_whisper_available() -> bool:
    try:
        return importlib.util.find_spec("faster_whisper") is not None
    except Exception:
        return False


def get_live_progress() -> Dict[str, Any]:
    with _live_lock:
        return dict(_live_progress)


def ensure_ai_lyrics_tables(db) -> None:
    db.execute(
        text(
            """
            CREATE TABLE IF NOT EXISTS music_lyrics_settings (
                key VARCHAR(80) PRIMARY KEY,
                value TEXT NOT NULL DEFAULT ''
            )
            """
        )
    )
    db.execute(
        text(
            """
            CREATE TABLE IF NOT EXISTS music_lyrics_jobs (
                id VARCHAR(64) PRIMARY KEY,
                track_id INTEGER NOT NULL DEFAULT 0,
                target_label VARCHAR(255) NOT NULL DEFAULT '',
                provider VARCHAR(40) NOT NULL DEFAULT 'auto',
                force_overwrite INTEGER NOT NULL DEFAULT 0,
                status VARCHAR(32) NOT NULL DEFAULT 'queued',
                lyrics_source VARCHAR(32) NOT NULL DEFAULT '',
                line_count INTEGER NOT NULL DEFAULT 0,
                message TEXT NOT NULL DEFAULT '',
                created_at VARCHAR(64) NOT NULL DEFAULT '',
                finished_at VARCHAR(64) NOT NULL DEFAULT ''
            )
            """
        )
    )
    db.commit()


def _get_setting_map(db) -> Dict[str, str]:
    ensure_ai_lyrics_tables(db)
    rows = db.execute(text("SELECT key, value FROM music_lyrics_settings")).fetchall()
    return {str(r[0]): str(r[1] or "") for r in rows}


def _set_setting(db, key: str, value: str) -> None:
    ensure_ai_lyrics_tables(db)
    existing = db.execute(
        text("SELECT key FROM music_lyrics_settings WHERE key = :k"),
        {"k": key},
    ).fetchone()
    if existing:
        db.execute(
            text("UPDATE music_lyrics_settings SET value = :v WHERE key = :k"),
            {"k": key, "v": str(value)},
        )
    else:
        db.execute(
            text("INSERT INTO music_lyrics_settings (key, value) VALUES (:k, :v)"),
            {"k": key, "v": str(value)},
        )


def get_ai_lyrics_policy(db) -> Dict[str, Any]:
    raw = _get_setting_map(db)
    try:
        cooldown = int(raw.get("cooldown_seconds") or "5")
    except ValueError:
        cooldown = 5
    cooldown = max(0, min(120, cooldown))

    try:
        max_threads = int(raw.get("cpu_threads") or "2")
    except ValueError:
        max_threads = 2
    max_threads = max(1, min(4, max_threads))

    try:
        max_per_night = int(raw.get("max_per_night") or "40")
    except ValueError:
        max_per_night = 40
    max_per_night = max(1, min(500, max_per_night))

    provider_mode = (raw.get("provider_mode") or "auto").strip()
    if provider_mode not in PROVIDER_LABELS:
        provider_mode = "auto"

    local_model = (raw.get("local_whisper_model") or os.environ.get("AI_LYRICS_LOCAL_MODEL") or "small").strip()
    if local_model not in WHISPER_LOCAL_MODELS:
        local_model = "small"

    api_url = (raw.get("api_url") or os.environ.get("AI_LYRICS_API_URL") or "").strip()
    api_key = (raw.get("api_key") or os.environ.get("AI_LYRICS_API_KEY") or "").strip()
    api_model = (raw.get("api_model") or os.environ.get("AI_LYRICS_MODEL") or "whisper-1").strip()
    language = (raw.get("language") or os.environ.get("AI_LYRICS_LANGUAGE") or "").strip()[:12]

    return {
        "nightly_enabled": (raw.get("nightly_enabled") or "0").strip() == "1",
        "window_start": _parse_hhmm(raw.get("window_start") or "01:00", "01:00"),
        "window_end": _parse_hhmm(raw.get("window_end") or "05:30", "05:30"),
        "cooldown_seconds": cooldown,
        "cpu_threads": max_threads,
        "max_per_night": max_per_night,
        "provider_mode": provider_mode,
        "api_url": api_url,
        "api_key": api_key,
        "api_model": api_model or "whisper-1",
        "local_whisper_enabled": (raw.get("local_whisper_enabled") or "1").strip() == "1",
        "local_whisper_model": local_model,
        "lrclib_enabled": (raw.get("lrclib_enabled") or "1").strip() == "1",
        "language": language,
    }


def _transcribe_via_whisper_api(
    audio_path: Path,
    api_url: str,
    api_key: str,
    model: str,
    language: str = "",
) -> Tuple[str, str, int]:
    if not api_url:
        raise RuntimeError("Whisper API URL nicht konfiguriert")
    endpoint = api_url.rstrip("/")
    if not endpoint.endswith("/transcriptions") and not endpoint.endswith("/audio/transcriptions"):
        endpoint = f"{endpoint}/audio/transcriptions" if endpoint.endswith("/v1") else f"{endpoint}/v1/audio/transcriptions"

    headers: Dict[str, str] = {}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"

    data: Dict[str, Any] = {
        "model": model or "whisper-1",
        "response_format": "verbose_json",
    }
    if language:
        data["language"] = language

    with audio_path.open("rb") as fh:
        files = {"file": (audio_path.name, fh, "application/octet-stream")}
        with httpx.Client(timeout=300.0) as client:
            resp = client.post(endpoint, headers=headers, data=data, files=files)
            resp.raise_for_status()
            payload = resp.json()

    segments = payload.get("segments") or []
    if segments:
        lrc, plain, count = segments_to_lrc_and_plain(segments)
        if lrc:
            return lrc, plain, count

    plain_text = str(payload.get("text") or "").strip()
    if plain_text:
        return "", plain_text, len([ln for ln in plain_text.splitlines() if ln.strip()])
    raise RuntimeError("Whisper API lieferte keinen Text zurück")


def _set_live_stage(stage: str) -> None:
    with _live_lock:
        if _live_progress:
            _live_progress["stage"] = stage


def _resolve_writable_whisper_cache() -> str:
    candidates = [
        (os.getenv("HF_HOME") or "").strip(),
        "/data/whisper-cache",
        os.path.join((os.getenv("TMPDIR") or "/data/tmp").strip(), "whisper-cache"),
        "/tmp/whisper-cache",
    ]
    for cand in candidates:
        if not cand:
            continue
        try:
            p = Path(cand)
            p.mkdir(parents=True, exist_ok=True)
            probe = p / ".write_probe"
            probe.write_text("ok", encoding="utf-8")
            probe.unlink(missing_ok=True)
            return str(p)
        except Exception:
            continue
    return "/tmp"


def _transcribe_via_faster_whisper(
    audio_path: Path,
    model_size: str = "small",
    cpu_threads: int = 2,
    language: str = "",
) -> Tuple[str, str, int]:
    if not faster_whisper_available():
        raise RuntimeError("faster-whisper ist nicht installiert")
    from faster_whisper import WhisperModel  # type: ignore

    download_root = _resolve_writable_whisper_cache()
    os.environ["HF_HOME"] = download_root

    cache_key = f"{model_size}:{cpu_threads}:{download_root}"
    model = _whisper_model_cache.get(cache_key)
    if model is None:
        _set_live_stage(f"Lade lokales Whisper-Modell '{model_size}' (einmaliger Download)…")
        model = WhisperModel(
            model_size,
            device="cpu",
            compute_type="int8",
            cpu_threads=cpu_threads,
            download_root=download_root,
        )
        _whisper_model_cache[cache_key] = model

    _set_live_stage(f"Dekodiere Audio & transkribiere lokal ({model_size})…")
    # Decode directly via ffmpeg to 16 kHz mono float32 numpy array so faster-whisper
    # never calls PyAV's av.open(..., metadata_errors=...) which fails on newer PyAV versions.
    import subprocess
    import numpy as np  # type: ignore

    ff = subprocess.run(
        [
            "ffmpeg",
            "-nostdin",
            "-threads", "1",
            "-i", str(audio_path),
            "-f", "f32le",
            "-ac", "1",
            "-ar", "16000",
            "-vn",
            "pipe:1",
        ],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        timeout=180,
    )
    if ff.returncode != 0 or not ff.stdout:
        err_tail = (ff.stderr or b"").decode("utf-8", errors="ignore").strip()[-240:]
        raise RuntimeError(f"FFmpeg-Dekodierung fehlgeschlagen: {err_tail or ff.returncode}")

    audio_np = np.frombuffer(ff.stdout, dtype=np.float32)
    if audio_np.size < 1600:
        raise RuntimeError("Audiodatei enthält zu wenig Audiomaterial")

    # Singing-friendly settings: disable strict speech VAD (which cuts vocals over music)
    # and condition_on_previous_text (which causes repetition loops on instrumental sections).
    kwargs: Dict[str, Any] = {
        "vad_filter": False,
        "condition_on_previous_text": False,
        "no_speech_threshold": 0.6,
        "beam_size": 5,
    }
    if language:
        kwargs["language"] = language
    seg_iter, _info = model.transcribe(audio_np, **kwargs)
    segments = [{"start": float(s.start), "text": str(s.text or "")} for s in seg_iter]
    lrc, plain, count = segments_to_lrc_and_plain(segments)
    if not plain:
        raise RuntimeError("faster-whisper erkannte keinen Gesang/Text")
    return lrc, plain, count


def _fetch_via_lrclib(track_title: str, artist_name: str, album_name: str = "") -> Tuple[str, str, int]:
    headers = {"User-Agent": "SAL-Music/2.0 (self-hosted music platform)"}
    params: Dict[str, str] = {
        "track_name": track_title.strip(),
        "artist_name": artist_name.strip(),
    }
    if album_name.strip():
        params["album_name"] = album_name.strip()

    with httpx.Client(timeout=20.0, headers=headers) as client:
        resp = client.get("https://lrclib.net/api/get", params=params)
        item: Optional[Dict[str, Any]] = None
        if resp.status_code == 200:
            item = resp.json()
        else:
            search_resp = client.get(
                "https://lrclib.net/api/search",
                params={"track_name": track_title.strip(), "artist_name": artist_name.strip()},
            )
            if search_resp.status_code == 200:
                results = search_resp.json() or []
                if isinstance(results, list) and results:
                    # Prefer synced result
                    item = next((r for r in results if r.get("syncedLyrics")), results[0])

    if not isinstance(item, dict):
        raise RuntimeError("Kein Treffer bei LRCLIB")

    synced = str(item.get("syncedLyrics") or "").strip()
    plain = str(item.get("plainLyrics") or "").strip()
    if synced and not plain:
        plain = strip_lrc_timestamps(synced)
    if not synced and not plain:
        raise RuntimeError("LRCLIB-Eintrag enthält keinen Text")
    line_count = len([ln for ln in (synced or plain).splitlines() if ln.strip()])
    return synced, plain, line_count


def generate_lyrics_for_track(
    track_title: str,
    artist_name: str,
    album_name: str,
    audio_path: Optional[Path],
    policy: Dict[str, Any],
    provider_override: str = "",
) -> Tuple[str, str, str, int]:
    """Erzeugt (lyrics_synced, lyrics_plain, source, line_count) über die konfigurierten Provider."""
    mode = provider_override if provider_override in PROVIDER_LABELS else policy["provider_mode"]
    errors: List[str] = []

    order: List[str]
    if mode == "whisper_api":
        order = ["whisper_api"]
    elif mode == "faster_whisper":
        order = ["faster_whisper"]
    elif mode == "lrclib":
        order = ["lrclib"]
    else:
        order = ["whisper_api", "faster_whisper", "lrclib"]

    for provider in order:
        if _cancel_active_event.is_set():
            raise RuntimeError("Abgebrochen")
        try:
            if provider == "whisper_api":
                if not policy["api_url"]:
                    if mode == "whisper_api":
                        errors.append("Whisper API URL fehlt")
                    continue
                if not audio_path or not audio_path.is_file():
                    errors.append("Audiodatei nicht gefunden")
                    continue
                lrc, plain, cnt = _transcribe_via_whisper_api(
                    audio_path,
                    policy["api_url"],
                    policy["api_key"],
                    policy["api_model"],
                    policy["language"],
                )
                return lrc, plain, "ai", cnt

            if provider == "faster_whisper":
                if not policy["local_whisper_enabled"] and mode == "auto":
                    continue
                if not faster_whisper_available():
                    if mode == "faster_whisper":
                        errors.append("faster-whisper nicht installiert")
                    continue
                if not audio_path or not audio_path.is_file():
                    errors.append("Audiodatei nicht gefunden")
                    continue
                lrc, plain, cnt = _transcribe_via_faster_whisper(
                    audio_path,
                    policy["local_whisper_model"],
                    policy["cpu_threads"],
                    policy["language"],
                )
                return lrc, plain, "ai", cnt

            if provider == "lrclib":
                if not policy["lrclib_enabled"] and mode == "auto":
                    continue
                lrc, plain, cnt = _fetch_via_lrclib(track_title, artist_name, album_name)
                return lrc, plain, "lrclib", cnt
        except Exception as exc:
            errors.append(f"{provider}: {exc}")

    raise RuntimeError("; ".join(errors) if errors else "Kein aktiver Lyrics-Provider konfiguriert")


def _can_overwrite_track_lyrics(track, force: bool) -> bool:
    if force:
        return True
    has_manual_lyrics = bool((track.lyrics or "").strip()) and (track.lyrics_source or "") in ("", "manual")
    if has_manual_lyrics:
        return False
    # If neither lyrics nor synced lyrics exist, generate
    if not (track.lyrics or "").strip():
        return True
    if not (track.lyrics_synced or "").strip():
        return True
    return False


def execute_lyrics_job(
    job_id: str,
    session_factory: Callable,
    track_audio_path_fn: Callable,
) -> None:
    from app.models import Track

    with session_factory() as db:
        ensure_ai_lyrics_tables(db)
        row = db.execute(
            text("SELECT id, track_id, provider, force_overwrite, status FROM music_lyrics_jobs WHERE id = :id"),
            {"id": job_id},
        ).fetchone()
        if not row or row[4] != "queued":
            return
        track_id = int(row[1])
        provider = str(row[2] or "auto")
        force_overwrite = bool(row[3])
        policy = get_ai_lyrics_policy(db)

        track = db.scalar(
            select(Track)
            .options(joinedload(Track.artist), joinedload(Track.album))
            .where(Track.id == track_id)
        )
        if not track:
            db.execute(
                text("UPDATE music_lyrics_jobs SET status = 'failed', message = 'Track nicht gefunden', finished_at = :ts WHERE id = :id"),
                {"id": job_id, "ts": dt.datetime.now().isoformat(timespec="seconds")},
            )
            db.commit()
            return

        if not _can_overwrite_track_lyrics(track, force_overwrite):
            db.execute(
                text("UPDATE music_lyrics_jobs SET status = 'skipped', message = 'Manuelle Lyrics geschützt', finished_at = :ts WHERE id = :id"),
                {"id": job_id, "ts": dt.datetime.now().isoformat(timespec="seconds")},
            )
            db.commit()
            return

        track_title = track.title
        artist_name = track.artist.name if track.artist else ""
        album_name = track.album.title if track.album else ""
        audio_path = track_audio_path_fn(track)

        db.execute(
            text("UPDATE music_lyrics_jobs SET status = 'running', message = 'KI-Transkription läuft…' WHERE id = :id"),
            {"id": job_id},
        )
        db.commit()

    with _live_lock:
        _live_progress.clear()
        _live_progress.update(
            {
                "job_id": job_id,
                "track_id": track_id,
                "title": track_title,
                "artist": artist_name,
                "provider": provider,
                "status": "running",
                "started_at": time.monotonic(),
            }
        )

    now_iso = ""
    try:
        lrc, plain, source, line_count = generate_lyrics_for_track(
            track_title=track_title,
            artist_name=artist_name,
            album_name=album_name,
            audio_path=audio_path,
            policy=policy,
            provider_override=provider,
        )
        now_iso = dt.datetime.now().isoformat(timespec="seconds")
        with session_factory() as db:
            track = db.get(Track, track_id)
            if track and _can_overwrite_track_lyrics(track, force_overwrite):
                if plain and (force_overwrite or not (track.lyrics or "").strip()):
                    track.lyrics = plain
                if lrc:
                    track.lyrics_synced = lrc
                track.lyrics_source = source
            db.execute(
                text(
                    "UPDATE music_lyrics_jobs SET status = 'done', lyrics_source = :src, line_count = :cnt, "
                    "message = :msg, finished_at = :ts WHERE id = :id"
                ),
                {
                    "id": job_id,
                    "src": source,
                    "cnt": line_count,
                    "msg": f"Erfolgreich ({source} · {line_count} Zeilen{' · Sync' if lrc else ''})",
                    "ts": now_iso,
                },
            )
            db.commit()
    except Exception as exc:
        now_iso = dt.datetime.now().isoformat(timespec="seconds")
        status = "cancelled" if _cancel_active_event.is_set() else "failed"
        with session_factory() as db:
            db.execute(
                text("UPDATE music_lyrics_jobs SET status = :st, message = :msg, finished_at = :ts WHERE id = :id"),
                {"id": job_id, "st": status, "msg": str(exc)[:400], "ts": now_iso},
            )
            db.commit()
    finally:
        with _live_lock:
            _live_progress.clear()


def enqueue_track_lyrics(
    db,
    track_id: int,
    provider: str = "auto",
    force: bool = False,
) -> Optional[str]:
    from app.models import Track

    ensure_ai_lyrics_tables(db)
    track = db.get(Track, track_id)
    if not track:
        return None
    if not _can_overwrite_track_lyrics(track, force):
        return None
    existing = db.execute(
        text("SELECT id FROM music_lyrics_jobs WHERE track_id = :tid AND status IN ('queued', 'running')"),
        {"tid": track_id},
    ).fetchone()
    if existing:
        return str(existing[0])
    job_id = secrets.token_hex(12)
    db.execute(
        text(
            """
            INSERT INTO music_lyrics_jobs (id, track_id, target_label, provider, force_overwrite, status, created_at)
            VALUES (:id, :tid, :lbl, :prov, :force, 'queued', :ts)
            """
        ),
        {
            "id": job_id,
            "tid": track_id,
            "lbl": track.title[:240],
            "prov": provider if provider in PROVIDER_LABELS else "auto",
            "force": 1 if force else 0,
            "ts": dt.datetime.now().isoformat(timespec="seconds"),
        },
    )
    db.commit()
    return job_id


def enqueue_missing_lyrics(
    session_factory: Callable,
    limit: int = 40,
    dispatch: bool = True,
) -> List[str]:
    from app.models import Track

    job_ids: List[str] = []
    with session_factory() as db:
        ensure_ai_lyrics_tables(db)
        policy = get_ai_lyrics_policy(db)
        tracks = db.scalars(
            select(Track)
            .where(Track.status == "approved")
            .order_by(Track.id.desc())
        ).all()
        for t in tracks:
            if len(job_ids) >= limit:
                break
            if not _can_overwrite_track_lyrics(t, force=False):
                continue
            jid = enqueue_track_lyrics(db, t.id, provider=policy["provider_mode"], force=False)
            if jid:
                job_ids.append(jid)
    if dispatch:
        for jid in job_ids:
            _job_queue.put(jid)
    return job_ids


def trigger_immediate_lyrics_run(session_factory: Callable) -> int:
    _cancel_active_event.clear()
    # Set force_run_now BEFORE dispatching jobs so the worker never bounces them back to sleep
    _force_run_now_event.set()
    with session_factory() as db:
        ensure_ai_lyrics_tables(db)
        policy = get_ai_lyrics_policy(db)
        # Re-dispatch any already-queued jobs from DB first
        existing_rows = db.execute(
            text("SELECT id FROM music_lyrics_jobs WHERE status = 'queued' ORDER BY created_at ASC")
        ).fetchall()
        existing_ids = [str(r[0]) for r in existing_rows]
    for jid in existing_ids:
        _job_queue.put(jid)
    remaining_slots = max(0, int(policy["max_per_night"]) - len(existing_ids))
    newly_queued: List[str] = []
    if remaining_slots > 0:
        newly_queued = enqueue_missing_lyrics(session_factory, limit=remaining_slots, dispatch=True)
    _schedule_wakeup_event.set()
    return len(existing_ids) + len(newly_queued)


def stop_active_and_queued_lyrics_jobs(session_factory: Callable) -> int:
    _cancel_active_event.set()
    _force_run_now_event.clear()
    with session_factory() as db:
        ensure_ai_lyrics_tables(db)
        res = db.execute(
            text(
                "UPDATE music_lyrics_jobs SET status = 'cancelled', message = 'Vom Admin gestoppt', finished_at = :ts "
                "WHERE status IN ('queued', 'running')"
            ),
            {"ts": dt.datetime.now().isoformat(timespec="seconds")},
        )
        cancelled = int(res.rowcount or 0)
        db.commit()
    return cancelled


def _ensure_worker(session_factory: Callable, track_audio_path_fn: Callable) -> None:
    global _worker_started
    with _worker_lock:
        if _worker_started:
            return
        _worker_started = True

    def _loop() -> None:
        global _last_nightly_sweep_day
        if os.name == "posix":
            try:
                os.nice(19)
            except OSError:
                pass
        while True:
            try:
                with session_factory() as db:
                    policy = get_ai_lyrics_policy(db)

                in_window = (
                    _force_run_now_event.is_set()
                    or is_within_lyrics_window(policy["window_start"], policy["window_end"])
                )
                if policy["nightly_enabled"] and in_window:
                    today = dt.date.today().isoformat()
                    if today != _last_nightly_sweep_day:
                        _last_nightly_sweep_day = today
                        try:
                            enqueue_missing_lyrics(
                                session_factory,
                                limit=policy["max_per_night"],
                                dispatch=True,
                            )
                        except Exception:
                            logger.exception("Nächtlicher KI-Lyrics-Sweep fehlgeschlagen")

                try:
                    job_id = _job_queue.get(timeout=5.0)
                except queue.Empty:
                    _force_run_now_event.clear()
                    continue

                if policy["nightly_enabled"] and not (
                    _force_run_now_event.is_set()
                    or is_within_lyrics_window(policy["window_start"], policy["window_end"])
                ):
                    _job_queue.put(job_id)
                    _schedule_wakeup_event.wait(timeout=15.0)
                    _schedule_wakeup_event.clear()
                    continue

                _cancel_active_event.clear()
                execute_lyrics_job(job_id, session_factory, track_audio_path_fn)
                cooldown = int(policy.get("cooldown_seconds") or 0)
                if cooldown > 0 and not _cancel_active_event.is_set():
                    time.sleep(cooldown)
            except Exception:
                logger.exception("Fehler im SAL-Music KI-Lyrics-Worker")
                time.sleep(5.0)

    threading.Thread(target=_loop, name="sal-music-ai-lyrics", daemon=True).start()


def resume_pending_lyrics_jobs(session_factory: Callable, track_audio_path_fn: Callable) -> None:
    _ensure_worker(session_factory, track_audio_path_fn)
    with session_factory() as db:
        ensure_ai_lyrics_tables(db)
        db.execute(
            text("UPDATE music_lyrics_jobs SET status = 'queued', message = 'Nach Neustart eingereiht' WHERE status = 'running'")
        )
        db.commit()
        rows = db.execute(
            text("SELECT id FROM music_lyrics_jobs WHERE status = 'queued' ORDER BY created_at ASC")
        ).fetchall()
        for r in rows:
            _job_queue.put(str(r[0]))


def collect_ai_lyrics_overview(db) -> Dict[str, Any]:
    from app.models import Artist, Track

    ensure_ai_lyrics_tables(db)
    policy = get_ai_lyrics_policy(db)

    tracks = db.scalars(select(Track).where(Track.status == "approved").order_by(Track.id.desc())).all()
    artists_map = {a.id: a.name for a in db.scalars(select(Artist)).all()}

    total_tracks = len(tracks)
    with_lyrics = 0
    with_synced = 0
    missing_tracks: List[Dict[str, Any]] = []

    for t in tracks:
        has_plain = bool((t.lyrics or "").strip())
        has_sync = bool((t.lyrics_synced or "").strip()) or has_lrc_timestamps(t.lyrics or "")
        if has_plain:
            with_lyrics += 1
        if has_sync:
            with_synced += 1
        if not has_plain or not has_sync:
            missing_tracks.append(
                {
                    "id": t.id,
                    "title": t.title,
                    "artist": artists_map.get(t.artist_id, f"Artist #{t.artist_id}"),
                    "has_lyrics": has_plain,
                    "has_synced": has_sync,
                    "source": t.lyrics_source or ("manual" if has_plain else ""),
                }
            )

    job_rows = db.execute(
        text(
            """
            SELECT id, track_id, target_label, provider, status, lyrics_source, line_count, message, created_at, finished_at
            FROM music_lyrics_jobs
            ORDER BY created_at DESC
            LIMIT 25
            """
        )
    ).fetchall()
    jobs = [
        {
            "id": r[0],
            "track_id": r[1],
            "target_label": r[2],
            "provider": r[3],
            "status": r[4],
            "lyrics_source": r[5] or "",
            "line_count": int(r[6] or 0),
            "message": r[7] or "",
            "created_at": r[8] or "",
            "finished_at": r[9] or "",
        }
        for r in job_rows
    ]

    counts = db.execute(
        text(
            """
            SELECT
                COALESCE(SUM(CASE WHEN status IN ('queued', 'running') THEN 1 ELSE 0 END), 0),
                COALESCE(SUM(CASE WHEN status = 'done' THEN 1 ELSE 0 END), 0),
                COALESCE(SUM(CASE WHEN status = 'failed' THEN 1 ELSE 0 END), 0)
            FROM music_lyrics_jobs
            """
        )
    ).fetchone()

    return {
        "policy": policy,
        "stats": {
            "total_tracks": total_tracks,
            "with_lyrics": with_lyrics,
            "with_synced": with_synced,
            "missing_count": len(missing_tracks),
            "active_jobs": int(counts[0] or 0) if counts else 0,
            "done_jobs": int(counts[1] or 0) if counts else 0,
            "failed_jobs": int(counts[2] or 0) if counts else 0,
        },
        "missing_tracks": missing_tracks[:35],
        "jobs": jobs,
        "faster_whisper_installed": faster_whisper_available(),
        "in_window": is_within_lyrics_window(policy["window_start"], policy["window_end"]),
        "live": get_live_progress(),
    }


def render_ai_lyrics_admin_section(db, csrf_token: str, flash_message: str = "") -> str:
    ov = collect_ai_lyrics_overview(db)
    pol = ov["policy"]
    st = ov["stats"]
    live = ov["live"]

    provider_options = "".join(
        f'<option value="{escape(k)}" {"selected" if pol["provider_mode"] == k else ""}>{escape(v)}</option>'
        for k, v in PROVIDER_LABELS.items()
    )
    local_model_options = "".join(
        f'<option value="{escape(m)}" {"selected" if pol["local_whisper_model"] == m else ""}>{escape(m)}</option>'
        for m in WHISPER_LOCAL_MODELS
    )

    flash_html = (
        f'<div style="margin:10px 0;padding:10px 14px;border-radius:8px;background:rgba(34,197,94,.16);'
        f'border:1px solid rgba(34,197,94,.45);color:#bbf7d0;font-weight:600">{escape(flash_message)}</div>'
        if flash_message
        else ""
    )

    live_html = (
        f'<p style="color:#70d6ff;font-weight:600">🎙️ Aktiv: <strong>{escape(str(live.get("title") or ""))}</strong> '
        f'({escape(str(live.get("artist") or ""))})</p>'
        if live
        else ""
    )

    missing_rows = []
    for t in ov["missing_tracks"]:
        status_txt = "Nur Plaintext" if t["has_lyrics"] else "Kein Songtext"
        missing_rows.append(
            f"<tr>"
            f"<td><strong>{escape(t['title'])}</strong><br><small>{escape(t['artist'])}</small></td>"
            f"<td>{escape(status_txt)}</td>"
            f"<td>"
            f"<form method='post' action='/admin/ai-lyrics/track/{t['id']}' data-admin-ajax style='display:flex;gap:6px;margin:0'>"
            f"<input type='hidden' name='csrf_token' value='{escape(csrf_token)}'>"
            f"<button type='submit'>✨ Generieren</button>"
            f"<button type='submit' name='force' value='1' class='secondary' title='Bestehende Lyrics überschreiben'>↻ Neu</button>"
            f"<output data-admin-status></output>"
            f"</form></td></tr>"
        )

    job_rows = []
    for j in ov["jobs"][:15]:
        job_rows.append(
            f"<tr>"
            f"<td>{escape(j['target_label'])}</td>"
            f"<td><code>{escape(j['lyrics_source'] or j['provider'])}</code></td>"
            f"<td><strong>{escape(j['status'])}</strong></td>"
            f"<td>{j['line_count']}</td>"
            f"<td><small>{escape(j['message'])}</small></td>"
            f"</tr>"
        )

    fw_badge = "✅ Installiert" if ov["faster_whisper_installed"] else "⚠️ Nicht installiert (optional)"
    api_badge = "✅ Konfiguriert" if pol["api_url"] else "— Nicht konfiguriert"
    window_status = "🌙 Aktiv im Nachtfenster" if ov["in_window"] else f"⏰ Wartet auf {pol['window_start']}–{pol['window_end']}"

    return f"""
<section class="panel" id="ai-lyrics" data-cp-panel="ai-lyrics" data-admin-refresh>
  {flash_html}
  <div class="admin-toolbar">
    <div>
      <h2>🎙️ KI-Songtexte (Automatische Nacht-Transkription &amp; Sync)</h2>
      <p class="muted">Erzeugt nachts im Hintergrund automatisch zeit-synchronisierte Songtexte (LRC) via Whisper API, lokalem faster-whisper oder LRCLIB. Manuelle Songtexte bleiben geschützt.</p>
    </div>
    <div style="display:flex;gap:8px;flex-wrap:wrap">
      <form method="post" action="/admin/ai-lyrics/run-now" data-admin-ajax style="margin:0">
        <input type="hidden" name="csrf_token" value="{escape(csrf_token)}">
        <button type="submit">▶️ Jetzt starten</button><output data-admin-status></output>
      </form>
      <form method="post" action="/admin/ai-lyrics/stop" data-admin-ajax style="margin:0">
        <input type="hidden" name="csrf_token" value="{escape(csrf_token)}">
        <button type="submit" class="secondary">⏹️ Stoppen</button><output data-admin-status></output>
      </form>
    </div>
  </div>
  <div id="ai-lyrics-live-box">{live_html}</div>
  <script>
  (function(){{
    var box = document.getElementById("ai-lyrics-live-box");
    if (!box) return;
    function poll(){{
      fetch("/admin/ai-lyrics/status", {{credentials:"same-origin"}})
        .then(function(r){{ return r.ok ? r.json() : null; }})
        .then(function(d){{
          if (!d) return;
          var live = d.live || {{}};
          if (live.title) {{
            var stage = live.stage ? " · " + live.stage : "";
            box.innerHTML = '<div style="margin:10px 0;padding:10px 14px;border-radius:10px;background:rgba(56,189,248,.12);border:1px solid rgba(56,189,248,.35);color:#e0f2fe">🎙️ <strong>Aktiv:</strong> '
              + String(live.title).replace(/</g,"&lt;")
              + (live.artist ? ' <span class="muted">(' + String(live.artist).replace(/</g,"&lt;") + ')</span>' : '')
              + '<div class="muted" style="font-size:.85rem;margin-top:3px">' + String(stage.replace(/^ · /,"") || "KI-Transkription läuft…").replace(/</g,"&lt;")
              + ' · Warteschlange: ' + (d.active_jobs || 0) + ' aktiv · ' + (d.done_jobs || 0) + ' erledigt · ' + (d.failed_jobs || 0) + ' fehlgeschlagen</div></div>';
          }} else if (d.active_jobs > 0) {{
            box.innerHTML = '<div class="muted" style="margin:8px 0;font-size:.88rem">⏳ ' + d.active_jobs + ' Jobs in der Warteschlange · ' + (d.done_jobs || 0) + ' erledigt · ' + (d.failed_jobs || 0) + ' fehlgeschlagen.</div>';
          }} else if (d.last_error) {{
            box.innerHTML = '<div style="margin:10px 0;padding:10px 14px;border-radius:10px;background:rgba(239,68,68,.12);border:1px solid rgba(239,68,68,.35);color:#fecaca;font-size:.86rem">⚠️ Letzter Fehler: ' + String(d.last_error).replace(/</g,"&lt;") + '</div>';
          }} else {{
            box.innerHTML = '';
          }}
        }}).catch(function(){{}});
    }}
    poll();
    setInterval(poll, 4000);
  }})();
  </script>

  <div style="display:grid;grid-template-columns:repeat(auto-fit,minmax(190px,1fr));gap:12px;margin:14px 0">
    <div style="background:rgba(255,255,255,.04);border:1px solid rgba(255,255,255,.1);border-radius:10px;padding:12px">
      <div class="muted" style="font-size:.82rem">Nacht-Automatik</div>
      <div style="font-size:1.15rem;font-weight:700">{'🟢 Aktiviert' if pol['nightly_enabled'] else '⏸️ Deaktiviert'}</div>
      <small class="muted">{escape(window_status)}</small>
    </div>
    <div style="background:rgba(255,255,255,.04);border:1px solid rgba(255,255,255,.1);border-radius:10px;padding:12px">
      <div class="muted" style="font-size:.82rem">Abdeckung</div>
      <div style="font-size:1.15rem;font-weight:700">{st['with_synced']} / {st['total_tracks']} Sync</div>
      <small class="muted">{st['with_lyrics']} mit Text · {st['missing_count']} offen</small>
    </div>
    <div style="background:rgba(255,255,255,.04);border:1px solid rgba(255,255,255,.1);border-radius:10px;padding:12px">
      <div class="muted" style="font-size:.82rem">Warteschlange</div>
      <div style="font-size:1.15rem;font-weight:700">{st['active_jobs']} aktiv</div>
      <small class="muted">{st['done_jobs']} erledigt · {st['failed_jobs']} fehlgeschlagen</small>
    </div>
    <div style="background:rgba(255,255,255,.04);border:1px solid rgba(255,255,255,.1);border-radius:10px;padding:12px">
      <div class="muted" style="font-size:.82rem">Provider-Status</div>
      <div style="font-size:.92rem;font-weight:600">API: {escape(api_badge)}</div>
      <small class="muted">Lokal: {escape(fw_badge)} · LRCLIB: {'✅' if pol['lrclib_enabled'] else '⏸️'}</small>
    </div>
  </div>

  <h3>⚙️ KI-Lyrics Einstellungen</h3>
  <form method="post" action="/admin/ai-lyrics/settings" class="form-grid" data-admin-ajax>
    <input type="hidden" name="csrf_token" value="{escape(csrf_token)}">
    <label>Provider-Reihenfolge
      <select name="provider_mode">{provider_options}</select>
    </label>
    <label>OpenAI-kompatible Whisper API URL (z. B. OpenAI, Groq, lokaler Server)
      <input type="url" name="api_url" value="{escape(pol['api_url'])}" placeholder="https://api.openai.com/v1/audio/transcriptions">
    </label>
    <label>Whisper API Key
      <input type="password" name="api_key" value="{escape(pol['api_key'])}" autocomplete="off" placeholder="sk-... (optional bei lokalem Server)">
    </label>
    <label>Whisper API Modell
      <input type="text" name="api_model" value="{escape(pol['api_model'])}" placeholder="whisper-1">
    </label>
    <label>Lokales faster-whisper Modell
      <select name="local_whisper_model">{local_model_options}</select>
    </label>
    <label>Sprache (leer = Auto-Erkennung, z. B. de oder en)
      <input type="text" name="language" maxlength="12" value="{escape(pol['language'])}" placeholder="Auto">
    </label>
    <label>Nachtfenster Start (HH:MM)
      <input type="text" name="window_start" value="{escape(pol['window_start'])}" pattern="[0-2][0-9]:[0-5][0-9]">
    </label>
    <label>Nachtfenster Ende (HH:MM)
      <input type="text" name="window_end" value="{escape(pol['window_end'])}" pattern="[0-2][0-9]:[0-5][0-9]">
    </label>
    <label>Max. Tracks pro Nacht
      <input type="number" name="max_per_night" min="1" max="500" value="{pol['max_per_night']}">
    </label>
    <label>Pause zwischen Tracks (Sek.)
      <input type="number" name="cooldown_seconds" min="0" max="120" value="{pol['cooldown_seconds']}">
    </label>
    <label>CPU-Threads (lokales Whisper)
      <input type="number" name="cpu_threads" min="1" max="4" value="{pol['cpu_threads']}">
    </label>
    <label><input type="checkbox" name="nightly_enabled" value="1" {"checked" if pol['nightly_enabled'] else ""}> Nacht-Automatik aktivieren (einmal pro Nacht im Zeitfenster)</label>
    <label><input type="checkbox" name="local_whisper_enabled" value="1" {"checked" if pol['local_whisper_enabled'] else ""}> Lokales faster-whisper verwenden (falls installiert)</label>
    <label><input type="checkbox" name="lrclib_enabled" value="1" {"checked" if pol['lrclib_enabled'] else ""}> LRCLIB-Fallback für synchronisierte Lyrics nutzen</label>
    <div class="form-actions"><button type="submit">Einstellungen speichern</button><output data-admin-status></output></div>
  </form>

  <h3 style="margin-top:18px">🎵 Tracks ohne synchronisierten Songtext ({st['missing_count']})</h3>
  <div class="admin-table-wrap"><table class="admin-table">
    <thead><tr><th>Track</th><th>Status</th><th>Aktion</th></tr></thead>
    <tbody>{''.join(missing_rows) or '<tr><td colspan="3" class="muted">✅ Alle freigegebenen Tracks besitzen bereits synchronisierte Songtexte.</td></tr>'}</tbody>
  </table></div>

  <h3 style="margin-top:18px">📋 Letzte KI-Lyrics-Jobs ({st['active_jobs']} aktiv)</h3>
  <div class="admin-table-wrap"><table class="admin-table">
    <thead><tr><th>Track</th><th>Quelle</th><th>Status</th><th>Zeilen</th><th>Info</th></tr></thead>
    <tbody>{''.join(job_rows) or '<tr><td colspan="5" class="muted">Noch keine KI-Lyrics-Jobs ausgeführt.</td></tr>'}</tbody>
  </table></div>
</section>
"""


def install_ai_lyrics_routes(
    app,
    session_factory: Callable,
    require_admin: Callable,
    checked_form: Callable,
    track_audio_path_fn: Callable,
) -> None:
    def _finish_action(request: Request, message: str, payload: Optional[Dict[str, Any]] = None):
        try:
            request.session["ai_lyrics_flash"] = message
        except Exception:
            pass
        accept = (request.headers.get("accept") or "").lower()
        if "application/json" in accept and "text/html" not in accept:
            data: Dict[str, Any] = {"ok": True, "message": message}
            if payload:
                data.update(payload)
            return JSONResponse(data)
        return RedirectResponse("/admin#ai-lyrics", status_code=303)

    @app.get("/admin/ai-lyrics/settings")
    def ai_lyrics_get_settings(request: Request):
        with session_factory() as db:
            require_admin(request, db)
            ov = collect_ai_lyrics_overview(db)
            pol = dict(ov["policy"])
            if pol.get("api_key"):
                pol["api_key"] = "***"
        return JSONResponse({"policy": pol, "stats": ov["stats"], "live": ov["live"]})

    @app.get("/admin/ai-lyrics/status")
    def ai_lyrics_status(request: Request):
        with session_factory() as db:
            require_admin(request, db)
            ensure_ai_lyrics_tables(db)
            active = db.execute(
                text("SELECT COUNT(*) FROM music_lyrics_jobs WHERE status IN ('queued', 'running')")
            ).scalar() or 0
            done = db.execute(
                text("SELECT COUNT(*) FROM music_lyrics_jobs WHERE status = 'done'")
            ).scalar() or 0
            failed = db.execute(
                text("SELECT COUNT(*) FROM music_lyrics_jobs WHERE status = 'failed'")
            ).scalar() or 0
            last_err_row = db.execute(
                text("SELECT target_label, message FROM music_lyrics_jobs WHERE status = 'failed' ORDER BY finished_at DESC LIMIT 1")
            ).fetchone()
            last_error = f"{last_err_row[0]}: {last_err_row[1]}" if last_err_row else ""
        return JSONResponse({
            "active_jobs": int(active),
            "done_jobs": int(done),
            "failed_jobs": int(failed),
            "last_error": last_error,
            "live": get_live_progress(),
        })

    @app.post("/admin/ai-lyrics/settings")
    async def ai_lyrics_save_settings(request: Request):
        form = await checked_form(request)
        with session_factory() as db:
            require_admin(request, db)
            _set_setting(db, "nightly_enabled", "1" if form.get("nightly_enabled") == "1" else "0")
            _set_setting(db, "window_start", _parse_hhmm(str(form.get("window_start") or "01:00"), "01:00"))
            _set_setting(db, "window_end", _parse_hhmm(str(form.get("window_end") or "05:30"), "05:30"))
            _set_setting(db, "provider_mode", str(form.get("provider_mode") or "auto"))
            _set_setting(db, "api_url", str(form.get("api_url") or "").strip())
            api_key_val = str(form.get("api_key") or "").strip()
            if api_key_val != "***":
                _set_setting(db, "api_key", api_key_val)
            _set_setting(db, "api_model", str(form.get("api_model") or "whisper-1").strip())
            _set_setting(db, "local_whisper_enabled", "1" if form.get("local_whisper_enabled") == "1" else "0")
            _set_setting(db, "local_whisper_model", str(form.get("local_whisper_model") or "small").strip())
            _set_setting(db, "lrclib_enabled", "1" if form.get("lrclib_enabled") == "1" else "0")
            _set_setting(db, "language", str(form.get("language") or "").strip()[:12])
            _set_setting(db, "max_per_night", str(form.get("max_per_night") or "40"))
            _set_setting(db, "cooldown_seconds", str(form.get("cooldown_seconds") or "5"))
            _set_setting(db, "cpu_threads", str(form.get("cpu_threads") or "2"))
            db.commit()
        _schedule_wakeup_event.set()
        return _finish_action(request, "KI-Lyrics-Einstellungen gespeichert.")

    @app.post("/admin/ai-lyrics/run-now")
    async def ai_lyrics_run_now(request: Request):
        await checked_form(request)
        with session_factory() as db:
            require_admin(request, db)
        _ensure_worker(session_factory, track_audio_path_fn)
        queued = trigger_immediate_lyrics_run(session_factory)
        return _finish_action(request, f"KI-Lyrics-Lauf gestartet ({queued} Tracks eingereiht).", {"queued": queued})

    @app.post("/admin/ai-lyrics/stop")
    async def ai_lyrics_stop(request: Request):
        await checked_form(request)
        with session_factory() as db:
            require_admin(request, db)
        cancelled = stop_active_and_queued_lyrics_jobs(session_factory)
        return _finish_action(request, f"KI-Lyrics gestoppt ({cancelled} Jobs abgebrochen).", {"cancelled": cancelled})

    @app.post("/admin/ai-lyrics/track/{track_id}")
    async def ai_lyrics_enqueue_track(track_id: int, request: Request):
        from app.models import Track
        form = await checked_form(request)
        force = str(form.get("force") or "") == "1"
        with session_factory() as db:
            require_admin(request, db)
            pol = get_ai_lyrics_policy(db)
            track = db.get(Track, track_id)
            if not track:
                raise HTTPException(404, "Track nicht gefunden.")
            if not force and not _can_overwrite_track_lyrics(track, force=False):
                has_sync = bool((track.lyrics_synced or "").strip()) or has_lrc_timestamps(track.lyrics or "")
                if has_sync:
                    return _finish_action(
                        request,
                        "✅ Dieser Track hat bereits synchronisierte Lyrics (klicke „↻ Neu“ zum erneuten Generieren).",
                        {"already_synced": True},
                    )
                raise HTTPException(400, "Manuelle Lyrics geschützt — nutze „↻ Neu“ zum Überschreiben.")
            jid = enqueue_track_lyrics(db, track_id, provider=pol["provider_mode"], force=force)
        if not jid:
            raise HTTPException(400, "Track konnte nicht eingereiht werden.")
        _ensure_worker(session_factory, track_audio_path_fn)
        _cancel_active_event.clear()
        _force_run_now_event.set()
        _job_queue.put(jid)
        _schedule_wakeup_event.set()
        return _finish_action(request, "KI-Lyrics-Generierung für Track eingereiht.", {"job_id": jid})
