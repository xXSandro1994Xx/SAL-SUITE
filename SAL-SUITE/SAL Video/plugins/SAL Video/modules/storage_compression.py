"""Speicheranalyse und FFmpeg-Videokomprimierung (H.264/VP9/AV1) als Modul für SAL Videos."""
import datetime as dt
import logging
import os
import queue
import re
import secrets
import shutil
import subprocess
import threading
import time
from html import escape
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Set, Tuple

from fastapi import Form, HTTPException, Request
from fastapi.responses import JSONResponse

logger = logging.getLogger(__name__)

COMPRESSION_PRESETS: Dict[str, Dict[str, Any]] = {
    "balanced": {
        "label": "Schnell & Ausgewogen (1080p · H.264 + AAC · MP4 · Empfohlen)",
        "container": "mp4",
        "video_codec": "libx264",
        "audio_codec": "aac",
        "max_height": 1080,
        "crf": "23",
        "ffmpeg_preset": "fast",
        "audio_bitrate": "128k",
        "description": "Sehr schnell (5–15× schneller als VP9), universell kompatibel, spart meist 40–65 %.",
    },
    "fast_cpu_saver": {
        "label": "Ultra-CPU-schonend (720p · H.264 veryfast · MP4)",
        "container": "mp4",
        "video_codec": "libx264",
        "audio_codec": "aac",
        "max_height": 720,
        "crf": "26",
        "ffmpeg_preset": "veryfast",
        "audio_bitrate": "96k",
        "description": "Minimale CPU-Last auf kleinen VPS-Servern, sehr schnell und deutlich kleiner.",
    },
    "vp9_youtube": {
        "label": "YouTube-Format (1080p · VP9 + Opus · WebM · Sehr klein)",
        "container": "webm",
        "video_codec": "libvpx-vp9",
        "audio_codec": "libopus",
        "max_height": 1080,
        "crf": "31",
        "cpu_used": "5",
        "audio_bitrate": "96k",
        "description": "Wie YouTube (WebM): kleiner als H.264 bei sehr guter Qualität (ideal für die Nacht-Komprimierung 00–06 Uhr).",
    },
    "av1_youtube": {
        "label": "YouTube-NextGen (1080p · AV1 + Opus · MP4 · Kleinstes Format)",
        "container": "mp4",
        "video_codec": "libsvtav1",
        "audio_codec": "libopus",
        "max_height": 1080,
        "crf": "32",
        "ffmpeg_preset": "8",
        "audio_bitrate": "96k",
        "description": "Modernster YouTube-Codec: kleinste Dateien bei hoher Qualität (höhere CPU-Zeit).",
    },
    "h264_hq": {
        "label": "Hohe Qualität universell (1080p · H.264 + AAC · MP4)",
        "container": "mp4",
        "video_codec": "libx264",
        "audio_codec": "aac",
        "max_height": 1080,
        "crf": "21",
        "ffmpeg_preset": "medium",
        "audio_bitrate": "160k",
        "description": "Nahezu verlustfreie Optik, 100 % kompatibel auf allen alten und neuen Geräten.",
    },
    "vp9_720p": {
        "label": "YouTube-Sparmodus (720p · VP9 + Opus · WebM)",
        "container": "webm",
        "video_codec": "libvpx-vp9",
        "audio_codec": "libopus",
        "max_height": 720,
        "crf": "33",
        "cpu_used": "5",
        "audio_bitrate": "96k",
        "description": "Extrem platzsparend (WebM) für lange Talks, Podcasts und Archive (oft 65–85 % kleiner).",
    },
    "space_saver": {
        "label": "Speicher sparen schnell (720p · H.264 + AAC · MP4)",
        "container": "mp4",
        "video_codec": "libx264",
        "audio_codec": "aac",
        "max_height": 720,
        "crf": "27",
        "ffmpeg_preset": "fast",
        "audio_bitrate": "96k",
        "description": "Schnelle, deutliche Verkleinerung im klassischen MP4-Format.",
    },
    "mobile_480p": {
        "label": "Kompakt (480p · H.264 + AAC · MP4)",
        "container": "mp4",
        "video_codec": "libx264",
        "audio_codec": "aac",
        "max_height": 480,
        "crf": "28",
        "ffmpeg_preset": "fast",
        "audio_bitrate": "96k",
        "description": "Maximale Platzersparnis für einfache Clips und mobile Wiedergabe.",
    },
}

PRESET_ALIASES = {
    "high_quality": "h264_hq",
}

_job_queue: "queue.Queue[str]" = queue.Queue()
_worker_lock = threading.Lock()
_worker_started = False
_encoder_cache: Optional[Set[str]] = None

_proc_lock = threading.Lock()
_active_proc: Optional[subprocess.Popen] = None
_cancel_active_event = threading.Event()
_schedule_wakeup_event = threading.Event()
_force_run_now_event = threading.Event()
_live_progress: Dict[str, Any] = {}
_last_nightly_sweep_day: str = ""
_HHMM_RE = re.compile(r"^([01]\d|2[0-3]):([0-5]\d)$")


def _worker_threads_limit(configured_threads: int = 0) -> int:
    """Begrenzt FFmpeg-Threads so, dass der Webserver immer flüssig reagiert."""
    if configured_threads in (1, 2, 3, 4):
        return int(configured_threads)
    cores = os.cpu_count() or 2
    if cores <= 4:
        return 1
    return max(1, min(4, cores // 2))


def _nice_preexec():
    """Setzt unter Linux niedrigste CPU-Priorität (nice 19), damit die Weboberfläche nie hängt."""
    if os.name == "posix":
        try:
            os.nice(19)
        except OSError:
            pass


def _parse_hhmm(value: str, fallback: str) -> str:
    raw = (value or "").strip()
    return raw if _HHMM_RE.match(raw) else fallback


def is_within_compression_window(
    window_start: str,
    window_end: str,
    now_dt: Optional[dt.datetime] = None,
) -> bool:
    """Prüft, ob die aktuelle Uhrzeit im eingestellten Komprimierungs-Zeitfenster liegt (auch über Mitternacht)."""
    start_s = _parse_hhmm(window_start, "00:00")
    end_s = _parse_hhmm(window_end, "06:00")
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


def resolve_preset_key(preset_key: str) -> str:
    key = PRESET_ALIASES.get((preset_key or "").strip(), (preset_key or "").strip())
    return key if key in COMPRESSION_PRESETS else "balanced"


def detect_available_encoders(force_refresh: bool = False) -> Set[str]:
    """Ermittelt verfügbare FFmpeg-Encoder im Container (gecached)."""
    global _encoder_cache
    if _encoder_cache is not None and not force_refresh:
        return set(_encoder_cache)
    found: Set[str] = set()
    try:
        proc = subprocess.run(
            ["ffmpeg", "-hide_banner", "-encoders"],
            capture_output=True,
            text=True,
            timeout=10,
        )
        if proc.returncode == 0:
            text = proc.stdout or ""
            for codec in ("libx264", "libvpx-vp9", "libsvtav1", "libopus", "aac", "h264_vaapi", "h264_nvenc", "h264_qsv"):
                if re.search(rf"\b{re.escape(codec)}\b", text):
                    found.add(codec)
    except (OSError, subprocess.SubprocessError):
        found = set()
    _encoder_cache = found
    return set(found)


def format_bytes(num_bytes: int) -> str:
    size = float(max(0, int(num_bytes or 0)))
    for unit in ("B", "KiB", "MiB", "GiB", "TiB"):
        if size < 1024.0 or unit == "TiB":
            if unit == "B":
                return f"{int(size)} B"
            return f"{size:.2f} {unit}"
        size /= 1024.0
    return f"{size:.2f} TiB"


def _format_duration(seconds: float) -> str:
    sec = max(0, int(seconds))
    h, rem = divmod(sec, 3600)
    m, s = divmod(rem, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m:02d}:{s:02d}"


def get_live_progress() -> Dict[str, Any]:
    with _proc_lock:
        return dict(_live_progress)


def ensure_compression_tables(db) -> None:
    db.execute(
        """
        CREATE TABLE IF NOT EXISTS video_compression_jobs (
            id TEXT PRIMARY KEY,
            video_id TEXT NOT NULL,
            preset TEXT NOT NULL DEFAULT 'balanced',
            force_replace INTEGER NOT NULL DEFAULT 0,
            status TEXT NOT NULL DEFAULT 'queued',
            original_bytes INTEGER NOT NULL DEFAULT 0,
            compressed_bytes INTEGER NOT NULL DEFAULT 0,
            saved_bytes INTEGER NOT NULL DEFAULT 0,
            message TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            finished_at TEXT NOT NULL DEFAULT ''
        )
        """
    )
    db.execute(
        "CREATE INDEX IF NOT EXISTS idx_video_compression_video_id "
        "ON video_compression_jobs(video_id, created_at DESC)"
    )


def get_youtube_import_storage_settings(db) -> Dict[str, Any]:
    rows = {
        r["key"]: r["value"]
        for r in db.execute(
            "SELECT key, value FROM video_settings WHERE key IN ('youtube_import_max_height', 'youtube_import_auto_compress')"
        ).fetchall()
    }
    try:
        max_height = int(rows.get("youtube_import_max_height") or "0")
    except ValueError:
        max_height = 0
    if max_height not in (0, 480, 720, 1080):
        max_height = 0
    auto_preset = (rows.get("youtube_import_auto_compress") or "").strip()
    if auto_preset and auto_preset not in COMPRESSION_PRESETS:
        auto_preset = ""
    return {
        "max_height": max_height,
        "auto_compress_preset": auto_preset,
    }


def get_compression_policy_settings(db) -> Dict[str, Any]:
    """Liest alle Speicher-, Format-, CPU- und Nacht-Zeitplan-Einstellungen aus video_settings."""
    keys = (
        "youtube_import_max_height",
        "youtube_import_auto_compress",
        "youtube_import_format",
        "upload_format_preference",
        "thumbnail_format",
        "upload_auto_compress_preset",
        "compression_max_threads",
        "compression_cooldown_seconds",
        "compression_schedule_enabled",
        "compression_window_start",
        "compression_window_end",
        "compression_nightly_auto_preset",
    )
    placeholders = ",".join("?" for _ in keys)
    rows = {
        r["key"]: r["value"]
        for r in db.execute(
            f"SELECT key, value FROM video_settings WHERE key IN ({placeholders})",
            keys,
        ).fetchall()
    }
    try:
        max_height = int(rows.get("youtube_import_max_height") or "0")
    except ValueError:
        max_height = 0
    if max_height not in (0, 480, 720, 1080):
        max_height = 0

    auto_preset = (rows.get("youtube_import_auto_compress") or "").strip()
    if auto_preset and auto_preset not in COMPRESSION_PRESETS:
        auto_preset = ""

    yt_format = (rows.get("youtube_import_format") or "webm_prefer").strip()
    if yt_format not in ("webm_prefer", "mp4_prefer"):
        yt_format = "webm_prefer"

    upload_format = (rows.get("upload_format_preference") or "webm_prefer").strip()
    if upload_format not in ("webm_prefer", "mp4_prefer"):
        upload_format = "webm_prefer"

    thumb_format = (rows.get("thumbnail_format") or "webp").strip().lower()
    if thumb_format not in ("webp", "jpg"):
        thumb_format = "webp"

    upload_auto_preset = (rows.get("upload_auto_compress_preset") or "").strip()
    if upload_auto_preset and upload_auto_preset not in COMPRESSION_PRESETS:
        upload_auto_preset = ""

    try:
        max_threads = int(rows.get("compression_max_threads") or "1")
    except ValueError:
        max_threads = 1
    if max_threads not in (0, 1, 2, 3, 4):
        max_threads = 1

    try:
        cooldown_seconds = max(0, min(60, int(rows.get("compression_cooldown_seconds") or "5")))
    except ValueError:
        cooldown_seconds = 5

    schedule_enabled = (rows.get("compression_schedule_enabled") or "0").strip() in ("1", "true", "yes", "on")
    window_start = _parse_hhmm(rows.get("compression_window_start") or "00:00", "00:00")
    window_end = _parse_hhmm(rows.get("compression_window_end") or "06:00", "06:00")

    nightly_preset = (rows.get("compression_nightly_auto_preset") or "").strip()
    if nightly_preset and nightly_preset not in COMPRESSION_PRESETS:
        nightly_preset = ""

    return {
        "max_height": max_height,
        "auto_compress_preset": auto_preset,
        "youtube_import_format": yt_format,
        "upload_format_preference": upload_format,
        "thumbnail_format": thumb_format,
        "upload_auto_compress_preset": upload_auto_preset,
        "max_threads": max_threads,
        "cooldown_seconds": cooldown_seconds,
        "schedule_enabled": schedule_enabled,
        "window_start": window_start,
        "window_end": window_end,
        "nightly_auto_preset": nightly_preset,
    }


def trigger_immediate_compression() -> None:
    """Erlaubt dem Admin, wartende Jobs sofort außerhalb des Nacht-Zeitfensters auszuführen."""
    _force_run_now_event.set()
    _schedule_wakeup_event.set()


def _dir_size_and_count(folder: Path) -> Tuple[int, int]:
    total = 0
    count = 0
    if not folder.is_dir():
        return 0, 0
    for root, _, files in os.walk(folder):
        for fn in files:
            p = Path(root) / fn
            try:
                if p.is_file():
                    total += p.stat().st_size
                    count += 1
            except OSError:
                continue
    return total, count


def collect_storage_overview(db, data_dir: Path) -> Dict[str, Any]:
    ensure_compression_tables(db)
    videos_dir = data_dir / "videos"
    images_dir = data_dir / "images"
    db_file = data_dir / "videos.sqlite3"

    videos_bytes, videos_file_count = _dir_size_and_count(videos_dir)
    images_bytes, images_file_count = _dir_size_and_count(images_dir)
    db_bytes = db_file.stat().st_size if db_file.is_file() else 0
    total_data_bytes, total_data_files = _dir_size_and_count(data_dir)
    other_bytes = max(0, total_data_bytes - videos_bytes - images_bytes - db_bytes)

    try:
        disk_target = data_dir if data_dir.exists() else Path(".")
        usage = shutil.disk_usage(disk_target)
        disk_total, disk_used, disk_free = usage.total, usage.used, usage.free
    except OSError:
        disk_total, disk_used, disk_free = 0, 0, 0

    rows = db.execute(
        """
        SELECT v.id, v.title, v.filename, v.visibility, v.is_short, v.cloud_item_id, v.youtube_id, v.created_at,
               c.id AS channel_id, c.title AS channel_title, c.name AS channel_name
        FROM videos v
        JOIN channels c ON c.id = v.channel_id
        ORDER BY v.created_at DESC
        """
    ).fetchall()

    latest_jobs: Dict[str, Dict[str, Any]] = {}
    for job in db.execute(
        "SELECT * FROM video_compression_jobs ORDER BY created_at DESC, id DESC"
    ).fetchall():
        vid = job["video_id"]
        if vid not in latest_jobs:
            latest_jobs[vid] = dict(job)

    total_saved_row = db.execute(
        "SELECT COALESCE(SUM(saved_bytes), 0) AS saved, COUNT(*) AS cnt "
        "FROM video_compression_jobs WHERE status = 'done' AND saved_bytes > 0"
    ).fetchone()
    total_saved_bytes = int(total_saved_row["saved"] or 0) if total_saved_row else 0
    compressed_done_count = int(total_saved_row["cnt"] or 0) if total_saved_row else 0

    active_jobs_rows = db.execute(
        "SELECT j.id, j.video_id, j.preset, j.status, j.message, v.title AS video_title "
        "FROM video_compression_jobs j "
        "LEFT JOIN videos v ON v.id = j.video_id "
        "WHERE j.status IN ('queued', 'running') ORDER BY j.created_at ASC, j.id ASC"
    ).fetchall()
    active_jobs = [dict(r) for r in active_jobs_rows]

    channel_totals: Dict[int, Dict[str, Any]] = {}
    video_items: List[Dict[str, Any]] = []
    local_video_bytes_tracked = 0
    youtube_video_bytes = 0
    youtube_video_count = 0
    known_filenames: Set[str] = set()

    for row in rows:
        is_cloud = bool(row["cloud_item_id"])
        is_youtube = bool((row["youtube_id"] or "").strip())
        if not is_cloud and row["filename"]:
            known_filenames.add(row["filename"])
        fpath = None if is_cloud else (videos_dir / row["filename"])
        size_bytes = 0
        exists = False
        if fpath is not None and fpath.is_file():
            try:
                size_bytes = fpath.stat().st_size
                exists = True
            except OSError:
                size_bytes = 0
        local_video_bytes_tracked += size_bytes
        if is_youtube and not is_cloud:
            youtube_video_bytes += size_bytes
            youtube_video_count += 1

        cid = int(row["channel_id"])
        ch = channel_totals.setdefault(
            cid,
            {
                "channel_id": cid,
                "title": row["channel_title"],
                "name": row["channel_name"],
                "video_count": 0,
                "local_count": 0,
                "cloud_count": 0,
                "youtube_count": 0,
                "youtube_bytes": 0,
                "uncompressed_count": 0,
                "bytes": 0,
            },
        )
        ch["video_count"] += 1
        job = latest_jobs.get(row["id"])
        if is_cloud:
            ch["cloud_count"] += 1
        else:
            ch["local_count"] += 1
            ch["bytes"] += size_bytes
            if is_youtube:
                ch["youtube_count"] += 1
                ch["youtube_bytes"] += size_bytes
            if exists and (not job or job["status"] not in ("done", "queued", "running")):
                ch["uncompressed_count"] += 1

        ext = Path(row["filename"] or "").suffix.lower().lstrip(".") or "-"
        video_items.append(
            {
                "id": row["id"],
                "title": row["title"],
                "filename": row["filename"],
                "ext": ext,
                "visibility": row["visibility"],
                "is_short": bool(row["is_short"]),
                "is_cloud": is_cloud,
                "is_youtube": is_youtube,
                "exists": exists,
                "size_bytes": size_bytes,
                "channel_id": cid,
                "channel_title": row["channel_title"],
                "created_at": row["created_at"],
                "job": job,
            }
        )

    orphan_files: List[Dict[str, Any]] = []
    orphan_bytes = 0
    if videos_dir.is_dir():
        for entry in videos_dir.iterdir():
            if not entry.is_file():
                continue
            if entry.name in known_filenames:
                continue
            if ".compressing." in entry.name:
                continue
            try:
                sz = entry.stat().st_size
            except OSError:
                continue
            orphan_bytes += sz
            orphan_files.append({"name": entry.name, "size_bytes": sz})

    video_items.sort(key=lambda item: (-item["size_bytes"], item["title"].casefold()))
    channels_sorted = sorted(channel_totals.values(), key=lambda c: (-c["bytes"], c["title"].casefold()))

    return {
        "disk": {
            "total": disk_total,
            "used": disk_used,
            "free": disk_free,
            "used_pct": round((disk_used / disk_total) * 100, 1) if disk_total > 0 else 0.0,
        },
        "breakdown": {
            "total_data_bytes": total_data_bytes,
            "total_data_files": total_data_files,
            "videos_bytes": videos_bytes,
            "videos_file_count": videos_file_count,
            "images_bytes": images_bytes,
            "images_file_count": images_file_count,
            "db_bytes": db_bytes,
            "other_bytes": other_bytes,
            "tracked_video_bytes": local_video_bytes_tracked,
            "youtube_video_bytes": youtube_video_bytes,
            "youtube_video_count": youtube_video_count,
            "orphan_bytes": orphan_bytes,
            "orphan_count": len(orphan_files),
            "total_saved_bytes": total_saved_bytes,
            "compressed_done_count": compressed_done_count,
        },
        "channels": channels_sorted,
        "videos": video_items,
        "orphans": orphan_files,
        "active_jobs": active_jobs,
        "live": get_live_progress(),
    }


def _probe_duration_seconds(src_path: Path) -> float:
    try:
        proc = subprocess.run(
            [
                "ffprobe",
                "-v",
                "error",
                "-show_entries",
                "format=duration",
                "-of",
                "default=noprint_wrappers=1:nokey=1",
                str(src_path),
            ],
            capture_output=True,
            text=True,
            timeout=15,
        )
        if proc.returncode == 0 and proc.stdout.strip():
            val = float(proc.stdout.strip())
            return val if val > 0 else 0.0
    except (OSError, ValueError, subprocess.SubprocessError):
        pass
    return 0.0


def build_ffmpeg_command(
    src_path: Path,
    dst_path: Path,
    preset_key: str,
    *,
    with_progress: bool = False,
    max_threads: int = 0,
) -> List[str]:
    key = resolve_preset_key(preset_key)
    cfg = COMPRESSION_PRESETS[key]
    max_h = int(cfg["max_height"])
    threads = str(_worker_threads_limit(max_threads))
    vf = f"scale=-2:'min({max_h},ih)'"
    cmd = [
        "ffmpeg",
        "-nostdin",
        "-y",
        "-loglevel",
        "error",
    ]
    if with_progress:
        cmd += ["-progress", "pipe:1", "-nostats"]
    cmd += [
        "-i",
        str(src_path),
        "-map",
        "0:v:0",
        "-map",
        "0:a?",
        "-vf",
        vf,
    ]

    vcodec = cfg["video_codec"]
    if vcodec == "libvpx-vp9":
        cmd += [
            "-c:v",
            "libvpx-vp9",
            "-crf",
            str(cfg["crf"]),
            "-b:v",
            "0",
            "-deadline",
            "good",
            "-cpu-used",
            str(cfg.get("cpu_used", "4")),
            "-row-mt",
            "1",
            "-threads",
            threads,
            "-pix_fmt",
            "yuv420p",
        ]
    elif vcodec == "libsvtav1":
        cmd += [
            "-c:v",
            "libsvtav1",
            "-crf",
            str(cfg["crf"]),
            "-preset",
            str(cfg.get("ffmpeg_preset", "8")),
            "-svtav1-params",
            f"lp={threads}",
            "-pix_fmt",
            "yuv420p",
            "-movflags",
            "+faststart",
        ]
    else:
        cmd += [
            "-c:v",
            "libx264",
            "-preset",
            str(cfg.get("ffmpeg_preset", "fast")),
            "-crf",
            str(cfg["crf"]),
            "-threads",
            threads,
            "-pix_fmt",
            "yuv420p",
            "-movflags",
            "+faststart",
        ]

    acodec = cfg.get("audio_codec", "aac")
    cmd += [
        "-c:a",
        acodec,
        "-b:a",
        str(cfg["audio_bitrate"]),
        "-ac",
        "2",
        str(dst_path),
    ]
    return cmd


def _validate_output_container(path: Path, container: str) -> bool:
    if not path.is_file():
        return False
    size = path.stat().st_size
    if size < 128:
        return False
    with path.open("rb") as fh:
        head = fh.read(16)
    if container == "webm":
        return len(head) >= 4 and head[:4] == b"\x1a\x45\xdf\xa3"
    return len(head) >= 12 and head[4:8] == b"ftyp"


def _run_ffmpeg_with_progress(
    cmd: List[str],
    job_id: str,
    video_id: str,
    video_title: str,
    preset_key: str,
    original_bytes: int,
    duration_seconds: float,
    tmp_path: Path,
) -> Tuple[int, str, bool]:
    """Startet FFmpeg mit niedriger Priorität, liest Live-Fortschritt und erlaubt Sofort-Abbruch."""
    global _active_proc
    _cancel_active_event.clear()
    started_at = time.time()

    with _proc_lock:
        _live_progress.clear()
        _live_progress.update(
            {
                "job_id": job_id,
                "video_id": video_id,
                "video_title": video_title,
                "preset": preset_key,
                "original_bytes": original_bytes,
                "tmp_bytes": 0,
                "duration_seconds": duration_seconds,
                "out_seconds": 0.0,
                "pct": 0.0,
                "fps": "",
                "speed": "",
                "started_at": started_at,
                "elapsed_seconds": 0,
            }
        )

    popen_kwargs: Dict[str, Any] = {
        "stdout": subprocess.PIPE,
        "stderr": subprocess.PIPE,
        "text": True,
        "bufsize": 1,
    }
    exec_cmd = list(cmd)
    if os.name == "posix":
        popen_kwargs["preexec_fn"] = _nice_preexec
        ionice_bin = shutil.which("ionice")
        if ionice_bin:
            exec_cmd = [ionice_bin, "-c", "3"] + exec_cmd

    proc = subprocess.Popen(exec_cmd, **popen_kwargs)
    with _proc_lock:
        _active_proc = proc

    stderr_chunks: List[str] = []

    def _read_stderr():
        if proc.stderr:
            try:
                stderr_chunks.append(proc.stderr.read())
            except Exception:
                pass

    err_thread = threading.Thread(target=_read_stderr, daemon=True)
    err_thread.start()

    try:
        if proc.stdout:
            for raw_line in proc.stdout:
                if _cancel_active_event.is_set():
                    try:
                        proc.terminate()
                    except OSError:
                        pass
                    break
                line = raw_line.strip()
                if "=" not in line:
                    continue
                k, v = line.split("=", 1)
                with _proc_lock:
                    if k == "out_time_us":
                        try:
                            out_s = max(0.0, int(v) / 1_000_000.0)
                            _live_progress["out_seconds"] = out_s
                            if duration_seconds > 0:
                                _live_progress["pct"] = round(min(99.5, (out_s / duration_seconds) * 100.0), 1)
                        except ValueError:
                            pass
                    elif k == "fps":
                        _live_progress["fps"] = v.strip()
                    elif k == "speed":
                        _live_progress["speed"] = v.strip()
                    elif k == "total_size":
                        try:
                            _live_progress["tmp_bytes"] = int(v)
                        except ValueError:
                            pass
                    elif k == "progress":
                        _live_progress["elapsed_seconds"] = int(time.time() - started_at)
                        if tmp_path.is_file():
                            try:
                                _live_progress["tmp_bytes"] = tmp_path.stat().st_size
                            except OSError:
                                pass
        rc = proc.wait(timeout=14400)
        err_thread.join(timeout=2)
        cancelled = _cancel_active_event.is_set()
        return rc, "".join(stderr_chunks), cancelled
    finally:
        with _proc_lock:
            _active_proc = None
            _live_progress.clear()


def stop_active_and_queued_jobs(database: Callable) -> Dict[str, Any]:
    """Stoppt sowohl den aktuell laufenden FFmpeg-Prozess als auch alle wartenden Jobs."""
    _cancel_active_event.set()
    _force_run_now_event.clear()
    _schedule_wakeup_event.set()
    killed_running = False
    with _proc_lock:
        proc = _active_proc
    if proc is not None and proc.poll() is None:
        killed_running = True
        try:
            proc.terminate()
            try:
                proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                proc.kill()
        except OSError:
            pass

    db = database()
    try:
        with db:
            ensure_compression_tables(db)
            cur = db.execute(
                "UPDATE video_compression_jobs SET status='cancelled', message='Vom Admin gestoppt.', finished_at=CURRENT_TIMESTAMP "
                "WHERE status IN ('queued', 'running')"
            )
            cancelled = cur.rowcount
    finally:
        db.close()

    # Warteschlange im Speicher leeren
    while True:
        try:
            _job_queue.get_nowait()
            _job_queue.task_done()
        except queue.Empty:
            break

    return {"cancelled": cancelled, "killed_running": killed_running}


def execute_compression_job(
    job_id: str,
    database: Callable,
    get_data_dir: Callable[[], Path],
    run_cmd: Optional[Callable] = None,
) -> Dict[str, Any]:
    """Führt einen einzelnen Komprimierungsjob atomar und sicher aus."""
    data_dir = get_data_dir()
    videos_dir = data_dir / "videos"

    db = database()
    try:
        with db:
            ensure_compression_tables(db)
            job = db.execute("SELECT * FROM video_compression_jobs WHERE id = ?", (job_id,)).fetchone()
            if not job:
                return {"ok": False, "status": "missing"}
            if job["status"] != "queued":
                return {"ok": True, "status": job["status"]}
            video = db.execute(
                "SELECT id, title, filename, cloud_item_id FROM videos WHERE id = ?",
                (job["video_id"],),
            ).fetchone()
            if not video:
                db.execute(
                    "UPDATE video_compression_jobs SET status='failed', message='Video nicht mehr vorhanden.', finished_at=CURRENT_TIMESTAMP WHERE id=?",
                    (job_id,),
                )
                return {"ok": False, "status": "failed"}
            if video["cloud_item_id"]:
                db.execute(
                    "UPDATE video_compression_jobs SET status='skipped', message='Cloud-verknüpfte Videos werden nicht lokal umgewandelt.', finished_at=CURRENT_TIMESTAMP WHERE id=?",
                    (job_id,),
                )
                return {"ok": True, "status": "skipped"}

            src_path = videos_dir / video["filename"]
            if not src_path.is_file():
                db.execute(
                    "UPDATE video_compression_jobs SET status='failed', message='Videodatei auf dem Datenträger nicht gefunden.', finished_at=CURRENT_TIMESTAMP WHERE id=?",
                    (job_id,),
                )
                return {"ok": False, "status": "failed"}

            original_bytes = src_path.stat().st_size
            preset_key = resolve_preset_key(job["preset"])
            cfg = COMPRESSION_PRESETS[preset_key]
            policy_cfg = get_compression_policy_settings(db)
            max_threads = int(policy_cfg.get("max_threads", 1))
            container = cfg["container"]
            force_replace = bool(job["force_replace"])
            video_id = video["id"]
            video_title = video["title"]
            old_filename = video["filename"]

            db.execute(
                "UPDATE video_compression_jobs SET status='running', original_bytes=?, message=? WHERE id=?",
                (original_bytes, f"FFmpeg kodiert ({cfg['video_codec'].replace('lib', '').upper()} / {container.upper()}) …", job_id),
            )
    finally:
        db.close()

    tmp_path = videos_dir / f"{video_id}.compressing.{secrets.token_hex(4)}.{container}"
    target_filename = f"{video_id}.{container}"
    target_path = videos_dir / target_filename

    try:
        if run_cmd is not None:
            cmd = build_ffmpeg_command(src_path, tmp_path, preset_key, with_progress=False, max_threads=max_threads)
            proc = run_cmd(cmd, capture_output=True, text=True, timeout=14400)
            rc, stderr_text, cancelled = proc.returncode, proc.stderr or "", False
        else:
            duration_s = _probe_duration_seconds(src_path)
            cmd = build_ffmpeg_command(src_path, tmp_path, preset_key, with_progress=True, max_threads=max_threads)
            rc, stderr_text, cancelled = _run_ffmpeg_with_progress(
                cmd, job_id, video_id, video_title, preset_key, original_bytes, duration_s, tmp_path
            )

        if cancelled:
            tmp_path.unlink(missing_ok=True)
            db = database()
            try:
                with db:
                    db.execute(
                        "UPDATE video_compression_jobs SET status='cancelled', message='Vom Admin gestoppt.', finished_at=CURRENT_TIMESTAMP WHERE id=?",
                        (job_id,),
                    )
            finally:
                db.close()
            return {"ok": True, "status": "cancelled"}

        if rc != 0 or not tmp_path.is_file():
            err_msg = (stderr_text.strip() or f"FFmpeg beendet mit Code {rc}")[:300]
            tmp_path.unlink(missing_ok=True)
            db = database()
            try:
                with db:
                    db.execute(
                        "UPDATE video_compression_jobs SET status='failed', message=?, finished_at=CURRENT_TIMESTAMP WHERE id=?",
                        (err_msg, job_id),
                    )
            finally:
                db.close()
            return {"ok": False, "status": "failed", "message": err_msg}

        if not _validate_output_container(tmp_path, container):
            tmp_path.unlink(missing_ok=True)
            db = database()
            try:
                with db:
                    db.execute(
                        "UPDATE video_compression_jobs SET status='failed', message='Ungültige Ausgabedatei erzeugt.', finished_at=CURRENT_TIMESTAMP WHERE id=?",
                        (job_id,),
                    )
            finally:
                db.close()
            return {"ok": False, "status": "failed"}

        compressed_bytes = tmp_path.stat().st_size
        converting_format = old_filename.lower() != target_filename.lower()

        if compressed_bytes >= original_bytes and not force_replace:
            tmp_path.unlink(missing_ok=True)
            msg = f"Bereits kleiner/optimal ({format_bytes(original_bytes)} ≤ {format_bytes(compressed_bytes)}) – Original beibehalten."
            db = database()
            try:
                with db:
                    db.execute(
                        "UPDATE video_compression_jobs SET status='skipped', compressed_bytes=?, saved_bytes=0, message=?, finished_at=CURRENT_TIMESTAMP WHERE id=?",
                        (original_bytes, msg, job_id),
                    )
            finally:
                db.close()
            return {"ok": True, "status": "skipped", "message": msg}

        os.replace(tmp_path, target_path)
        if converting_format and src_path != target_path:
            src_path.unlink(missing_ok=True)

        saved_bytes = max(0, original_bytes - compressed_bytes)
        pct = round((saved_bytes / original_bytes) * 100, 1) if original_bytes > 0 else 0.0
        msg = (
            f"Fertig ({container.upper()}): {format_bytes(original_bytes)} → {format_bytes(compressed_bytes)} "
            f"(-{pct} %, {format_bytes(saved_bytes)} gespart)"
        )
        db = database()
        try:
            with db:
                db.execute("UPDATE videos SET filename = ? WHERE id = ?", (target_filename, video_id))
                db.execute(
                    "UPDATE video_compression_jobs SET status='done', compressed_bytes=?, saved_bytes=?, message=?, finished_at=CURRENT_TIMESTAMP WHERE id=?",
                    (compressed_bytes, saved_bytes, msg, job_id),
                )
        finally:
            db.close()
        try:
            from modules.cache_layer import invalidate_feed_cache
            invalidate_feed_cache()
        except Exception:
            pass
        return {"ok": True, "status": "done", "saved_bytes": saved_bytes, "message": msg}
    except subprocess.TimeoutExpired:
        tmp_path.unlink(missing_ok=True)
        db = database()
        try:
            with db:
                db.execute(
                    "UPDATE video_compression_jobs SET status='failed', message='Zeitüberschreitung bei der Komprimierung.', finished_at=CURRENT_TIMESTAMP WHERE id=?",
                    (job_id,),
                )
        finally:
            db.close()
        return {"ok": False, "status": "failed"}
    except Exception as exc:
        tmp_path.unlink(missing_ok=True)
        logger.exception("Komprimierungsjob %s fehlgeschlagen", job_id)
        db = database()
        try:
            with db:
                db.execute(
                    "UPDATE video_compression_jobs SET status='failed', message=?, finished_at=CURRENT_TIMESTAMP WHERE id=?",
                    (str(exc)[:300], job_id),
                )
        finally:
            db.close()
        return {"ok": False, "status": "failed"}


def _run_nightly_auto_sweep(database: Callable, get_data_dir: Callable[[], Path]) -> int:
    """Reiht im Nacht-Zeitfenster automatisch unkomprimierte Videos ein, falls konfiguriert."""
    global _last_nightly_sweep_day
    today_key = dt.datetime.now().strftime("%Y-%m-%d")
    if _last_nightly_sweep_day == today_key:
        return 0
    db = database()
    try:
        policy = get_compression_policy_settings(db)
        nightly_preset = policy.get("nightly_auto_preset") or ""
        if not nightly_preset:
            return 0
        if policy.get("schedule_enabled") and not is_within_compression_window(
            policy["window_start"], policy["window_end"]
        ):
            return 0
        ensure_compression_tables(db)
        overview = collect_storage_overview(db, get_data_dir())
        job_ids: List[str] = []
        with db:
            for v in overview["videos"]:
                if v["is_cloud"] or not v["exists"] or v["size_bytes"] < 10 * 1024 * 1024:
                    continue
                if v["job"] and v["job"]["status"] in ("done", "queued", "running", "skipped"):
                    continue
                try:
                    jid = enqueue_compression(db, v["id"], nightly_preset, False, database, get_data_dir, start_worker=False)
                    if jid:
                        job_ids.append(jid)
                except Exception:
                    continue
        _last_nightly_sweep_day = today_key
    finally:
        db.close()
    if job_ids:
        for jid in job_ids:
            _job_queue.put(jid)
    return len(job_ids)


def _wait_for_compression_window(database: Callable) -> bool:
    """Wartet, falls der Nacht-Zeitplan aktiv und aktuell außerhalb des Zeitfensters ist."""
    while True:
        if _cancel_active_event.is_set():
            return False
        if _force_run_now_event.is_set():
            return True
        db = database()
        try:
            policy = get_compression_policy_settings(db)
        finally:
            db.close()
        if not policy["schedule_enabled"]:
            return True
        if is_within_compression_window(policy["window_start"], policy["window_end"]):
            return True
        with _proc_lock:
            _live_progress.clear()
            _live_progress.update(
                {
                    "waiting_for_window": True,
                    "window_start": policy["window_start"],
                    "window_end": policy["window_end"],
                    "video_title": f"Wartet auf Nacht-Zeitfenster ({policy['window_start']} – {policy['window_end']} Uhr)",
                    "pct": 0.0,
                }
            )
        _schedule_wakeup_event.wait(timeout=20.0)
        _schedule_wakeup_event.clear()


def _ensure_worker(database: Callable, get_data_dir: Callable[[], Path]) -> None:
    global _worker_started
    with _worker_lock:
        if _worker_started:
            return

        def worker_loop():
            while True:
                try:
                    job_id = _job_queue.get(timeout=60.0)
                except queue.Empty:
                    _force_run_now_event.clear()
                    try:
                        _run_nightly_auto_sweep(database, get_data_dir)
                    except Exception:
                        logger.exception("Fehler im automatischen Nacht-Komprimierungs-Sweep")
                    continue
                try:
                    if not _wait_for_compression_window(database):
                        continue
                    with _proc_lock:
                        if _live_progress.get("waiting_for_window"):
                            _live_progress.clear()
                    execute_compression_job(job_id, database, get_data_dir)
                    # Kurze Abkühlpause zwischen Jobs, um CPU & Festplatte ruhig zu halten
                    if not _job_queue.empty() and not _cancel_active_event.is_set():
                        db = database()
                        try:
                            cooldown = int(get_compression_policy_settings(db).get("cooldown_seconds", 5))
                        finally:
                            db.close()
                        if cooldown > 0:
                            time.sleep(min(60, cooldown))
                except Exception:
                    logger.exception("Unerwarteter Fehler im Komprimierungs-Worker")
                finally:
                    _job_queue.task_done()
                    if _job_queue.empty():
                        _force_run_now_event.clear()
                        with _proc_lock:
                            if _live_progress.get("waiting_for_window"):
                                _live_progress.clear()

        t = threading.Thread(target=worker_loop, name="sal-video-compressor", daemon=True)
        t.start()
        _worker_started = True


def dispatch_compression_jobs(job_ids: List[str], database: Callable, get_data_dir: Callable[[], Path]) -> None:
    """Reiht bereits in der DB committete Job-IDs sicher in den Worker ein."""
    if not job_ids:
        return
    _ensure_worker(database, get_data_dir)
    for jid in job_ids:
        _job_queue.put(jid)


def resume_pending_compression_jobs(
    database: Callable,
    get_data_dir: Callable[[], Path],
    *,
    start_worker: bool = True,
) -> List[str]:
    """Räumt abgebrochene Temp-Dateien nach Neustart auf und setzt offene Jobs automatisch fort."""
    videos_dir = get_data_dir() / "videos"
    if videos_dir.is_dir():
        for tmp_file in videos_dir.glob("*.compressing.*"):
            try:
                if tmp_file.is_file():
                    tmp_file.unlink()
            except OSError:
                continue

    db = database()
    try:
        with db:
            ensure_compression_tables(db)
            db.execute(
                "UPDATE video_compression_jobs SET status='queued', message='Wird nach Neustart fortgesetzt …' "
                "WHERE status='running'"
            )
            pending_ids = [
                r["id"]
                for r in db.execute(
                    "SELECT id FROM video_compression_jobs WHERE status='queued' ORDER BY created_at ASC, id ASC"
                ).fetchall()
            ]
    finally:
        db.close()

    if start_worker:
        _ensure_worker(database, get_data_dir)
        if pending_ids:
            dispatch_compression_jobs(pending_ids, database, get_data_dir)
    return pending_ids


def enqueue_compression(
    db,
    video_id: str,
    preset: str,
    force_replace: bool,
    database: Callable,
    get_data_dir: Callable[[], Path],
    *,
    start_worker: bool = True,
) -> Optional[str]:
    """Legt einen Job in der DB an. Wenn start_worker=True, wird nach Commit dispatched (für Einzelaufrufe)."""
    ensure_compression_tables(db)
    resolved = PRESET_ALIASES.get(preset, preset)
    if resolved not in COMPRESSION_PRESETS:
        raise HTTPException(422, "Ungültiges Komprimierungsprofil.")
    if not re.fullmatch(r"[a-f0-9]{32}", video_id):
        raise HTTPException(422, "Ungültige Video-ID.")
    video = db.execute("SELECT id, filename, cloud_item_id FROM videos WHERE id = ?", (video_id,)).fetchone()
    if not video:
        raise HTTPException(404, "Video nicht gefunden.")
    if video["cloud_item_id"]:
        raise HTTPException(409, "Cloud-Videos können nicht lokal komprimiert werden.")

    active = db.execute(
        "SELECT id FROM video_compression_jobs WHERE video_id = ? AND status IN ('queued', 'running')",
        (video_id,),
    ).fetchone()
    if active:
        return None

    fpath = get_data_dir() / "videos" / video["filename"]
    orig_size = fpath.stat().st_size if fpath.is_file() else 0
    job_id = secrets.token_hex(12)
    db.execute(
        """
        INSERT INTO video_compression_jobs (id, video_id, preset, force_replace, status, original_bytes, message)
        VALUES (?, ?, ?, ?, 'queued', ?, 'In Warteschlange …')
        """,
        (job_id, video_id, resolved, 1 if force_replace else 0, orig_size),
    )
    if start_worker:
        db.commit()
        dispatch_compression_jobs([job_id], database, get_data_dir)
    return job_id


def render_storage_admin_section(
    db,
    data_dir: Path,
    prefix: str = "/SALVideos",
    channel_filter: str = "",
    source_filter: str = "",
    q: str = "",
) -> str:
    overview = collect_storage_overview(db, data_dir)
    disk = overview["disk"]
    brk = overview["breakdown"]
    channels = overview["channels"]
    all_videos = overview["videos"]
    active_jobs = overview["active_jobs"]
    live = overview["live"]
    encoders = detect_available_encoders()
    import_cfg = get_compression_policy_settings(db)
    in_window = is_within_compression_window(import_cfg["window_start"], import_cfg["window_end"])

    q_low = (q or "").strip().casefold()
    ch_filter = (channel_filter or "").strip()
    src_filter = (source_filter or "").strip()

    videos = []
    for v in all_videos:
        if ch_filter and str(v["channel_id"]) != ch_filter:
            continue
        if src_filter == "youtube" and not v["is_youtube"]:
            continue
        if src_filter == "upload" and v["is_youtube"]:
            continue
        if src_filter == "uncompressed" and (v["is_cloud"] or (v["job"] and v["job"]["status"] in ("done", "queued", "running"))):
            continue
        if q_low and q_low not in v["title"].casefold() and q_low not in v["channel_title"].casefold():
            continue
        videos.append(v)

    def _preset_options(selected: str = "balanced") -> str:
        opts = []
        for k, cfg in COMPRESSION_PRESETS.items():
            vc = cfg["video_codec"]
            unavailable = bool(encoders) and vc not in encoders
            note = " [Encoder fehlt]" if unavailable else ""
            sel = " selected" if k == selected else ""
            dis = " disabled" if unavailable else ""
            opts.append(f'<option value="{escape(k)}"{sel}{dis}>{escape(cfg["label"] + note)}</option>')
        return "".join(opts)

    preset_options = _preset_options("balanced")

    encoder_badges = []
    for codec, name in (("libx264", "H.264 (Schnell)"), ("libvpx-vp9", "VP9 (WebM/YouTube)"), ("libsvtav1", "AV1 (NextGen)"), ("libopus", "Opus Audio")):
        if not encoders:
            encoder_badges.append(f'<span style="padding:3px 8px;border-radius:999px;background:#f1f5f9;color:#475569;font-size:12px">{name}</span>')
        elif codec in encoders:
            encoder_badges.append(f'<span style="padding:3px 8px;border-radius:999px;background:#dcfce7;color:#166534;font-size:12px;font-weight:600">✓ {name}</span>')
        else:
            encoder_badges.append(f'<span style="padding:3px 8px;border-radius:999px;background:#fee2e2;color:#991b1b;font-size:12px">✗ {name}</span>')
    hw_found = [hw for hw in ("h264_nvenc", "h264_vaapi", "h264_qsv") if hw in encoders]
    if hw_found:
        encoder_badges.append(f'<span style="padding:3px 8px;border-radius:999px;background:#dbeafe;color:#1d4ed8;font-size:12px;font-weight:600">⚡ GPU: {", ".join(hw_found)}</span>')
    else:
        encoder_badges.append('<span style="padding:3px 8px;border-radius:999px;background:#f1f5f9;color:#475569;font-size:12px">CPU-Encoding (nice 19 + ionice)</span>')

    bar_color = "#dc2626" if disk["used_pct"] >= 85 else ("#d97706" if disk["used_pct"] >= 70 else "#2563eb")
    disk_bar = (
        f'<div style="background:#e2e8f0;border-radius:999px;height:14px;overflow:hidden;margin:10px 0">'
        f'<div style="width:{min(100.0, disk["used_pct"])}%;height:100%;background:{bar_color}"></div></div>'
        f'<small>{format_bytes(disk["used"])} belegt von {format_bytes(disk["total"])} ({disk["used_pct"]} %) · '
        f'<strong>{format_bytes(disk["free"])} frei</strong></small>'
        if disk["total"] > 0
        else "<small>Datenträger-Auslastung nicht ermittelbar.</small>"
    )

    ch_total = max(1, brk["tracked_video_bytes"])
    channel_rows = ""
    for ch in channels:
        pct = round((ch["bytes"] / ch_total) * 100, 1) if brk["tracked_video_bytes"] > 0 else 0.0
        yt_info = f" · <strong>{ch['youtube_count']} YouTube ({format_bytes(ch['youtube_bytes'])})</strong>" if ch["youtube_count"] else ""
        ch_action = (
            f'<form method="post" action="{escape(prefix)}/admin/storage/compress-channel/{ch["channel_id"]}" data-admin-ajax style="margin:0;display:flex;gap:6px;align-items:center;flex-wrap:wrap">'
            f'<select name="preset" aria-label="Profil für {escape(ch["title"], quote=True)}" style="max-width:210px">{preset_options}</select>'
            f'<button type="submit">🗜️ Kanal komprimieren ({ch["uncompressed_count"]})</button>'
            f'<output data-admin-status></output></form>'
            if ch["uncompressed_count"] > 0
            else "<small style='color:#15803d'>✓ Alle lokal komprimiert</small>"
        )
        channel_rows += (
            f"<tr>"
            f"<td><a href='{escape(prefix)}/admin?section=storage&channel={ch['channel_id']}'><strong>{escape(ch['title'])}</strong></a><br><small>@{escape(ch['name'])}</small></td>"
            f"<td>{ch['local_count']} lokal · {ch['cloud_count']} Cloud{yt_info}</td>"
            f"<td style='white-space:nowrap'><strong>{format_bytes(ch['bytes'])}</strong></td>"
            f"<td style='min-width:120px'>"
            f"<div style='background:#e2e8f0;border-radius:999px;height:8px;overflow:hidden'>"
            f"<div style='width:{min(100.0, pct)}%;height:100%;background:#0ea5e9'></div></div>"
            f"<small>{pct} %</small></td>"
            f"<td>{ch_action}</td>"
            f"</tr>"
        )

    orphan_box = ""
    if brk["orphan_count"] > 0:
        orphan_box = (
            f'<div style="background:#fffbeb;border:1px solid #fcd34d;border-radius:10px;padding:12px 16px;margin:12px 0;display:flex;justify-content:space-between;align-items:center;gap:12px;flex-wrap:wrap">'
            f'<div><strong>🧹 {brk["orphan_count"]} verwaiste Datei(en) gefunden ({format_bytes(brk["orphan_bytes"])})</strong><br>'
            f'<small>Dateien in <code>/data/videos</code> ohne Datenbank-Eintrag (z. B. Reste abgebrochener Imports).</small></div>'
            f'<form method="post" action="{escape(prefix)}/admin/storage/cleanup-orphans" data-admin-ajax onsubmit="return confirm(\'{brk["orphan_count"]} verwaiste Dateien ({format_bytes(brk["orphan_bytes"])}) endgültig löschen?\')" style="margin:0">'
            f'<button type="submit" class="danger">🧹 Verwaiste Dateien löschen</button><output data-admin-status></output></form></div>'
        )

    video_rows = ""
    for v in videos[:250]:
        vid = v["id"]
        job = v["job"]
        origin_badge = " · 📺 YouTube" if v["is_youtube"] else ""
        if v["is_cloud"]:
            status_html = "<span>☁️ SAL Cloud</span>"
            action_html = "<small>Extern</small>"
            checkbox_html = ""
        else:
            checkbox_html = (
                f'<input type="checkbox" name="video_ids" value="{vid}" form="storage-bulk-compress" '
                f'aria-label="{escape(v["title"], quote=True)} auswählen">'
            )
            if job:
                st = job["status"]
                if st == "queued":
                    status_html = "<span>⏳ In Warteschlange</span>"
                elif st == "running":
                    status_html = f"<span style='color:#1d4ed8;font-weight:600'>⚙️ {escape(job['message'] or 'Komprimiert …')}</span>"
                elif st == "done":
                    status_html = f"<span style='color:#15803d;font-weight:600'>✅ {escape(job['message'])}</span>"
                elif st == "skipped":
                    status_html = f"<span style='color:#475569'>ℹ️ {escape(job['message'])}</span>"
                elif st == "cancelled":
                    status_html = "<span style='color:#64748b'>⏹️ Gestoppt</span>"
                else:
                    status_html = f"<span style='color:#b91c1c'>⚠️ {escape(job['message'])}</span>"
            else:
                status_html = "<span style='color:#64748b'>Unkomprimiert</span>"

            if job and job["status"] in ("queued", "running"):
                action_html = "<small>Läuft …</small>"
            elif not v["exists"]:
                action_html = "<small>Datei fehlt</small>"
            else:
                fid = f"compress-one-{vid}"
                action_html = (
                    f'<form id="{fid}" method="post" action="{escape(prefix)}/admin/storage/compress/{vid}" data-admin-ajax style="margin:0;display:flex;gap:6px;align-items:center">'
                    f'<select name="preset" aria-label="Profil" style="max-width:175px">{preset_options}</select>'
                    f'<button type="submit">🗜️ Umwandeln</button>'
                    f'<output data-admin-status></output></form>'
                )

        video_rows += (
            f"<tr>"
            f"<td>{checkbox_html}</td>"
            f"<td><strong>{escape(v['title'])}</strong><br><small>{'Short' if v['is_short'] else 'Video'} · {escape(v['visibility'])} · {escape(v['ext'].upper())}{origin_badge}</small></td>"
            f"<td>{escape(v['channel_title'])}</td>"
            f"<td style='white-space:nowrap'><strong>{format_bytes(v['size_bytes']) if not v['is_cloud'] else 'Cloud'}</strong></td>"
            f"<td>{status_html}</td>"
            f"<td>{action_html}</td>"
            f"</tr>"
        )

    running_count = sum(1 for j in active_jobs if j["status"] == "running")
    queued_count = sum(1 for j in active_jobs if j["status"] == "queued")
    waiting_window = bool(live.get("waiting_for_window")) or (
        bool(active_jobs) and running_count == 0 and import_cfg["schedule_enabled"] and not in_window and not _force_run_now_event.is_set()
    )
    if active_jobs:
        live_title = escape(str(live.get("video_title") or (active_jobs[0].get("video_title") or "")))
        live_pct = float(live.get("pct") or 0.0)
        live_meta_parts = []
        if waiting_window:
            live_meta = f"🌙 Nacht-Komprimierung aktiv ({import_cfg['window_start']} – {import_cfg['window_end']} Uhr) · Warteschlange startet automatisch im Zeitfenster."
        else:
            if live.get("duration_seconds"):
                live_meta_parts.append(f"{_format_duration(live.get('out_seconds', 0))} / {_format_duration(live['duration_seconds'])}")
            if live.get("speed"):
                live_meta_parts.append(f"Tempo {live['speed']}")
            if live.get("tmp_bytes"):
                live_meta_parts.append(f"bisher {format_bytes(live['tmp_bytes'])}")
            live_meta = " · ".join(live_meta_parts) or "Initialisiert FFmpeg …"
        run_now_btn = (
            f'<form method="post" action="{escape(prefix)}/admin/storage/run-now" data-admin-ajax style="margin:0">'
            f'<button type="submit" style="background:#0ea5e9!important;color:#fff!important">▶ Trotzdem jetzt starten</button>'
            f'<output data-admin-status></output></form>'
            if waiting_window else ""
        )
        banner_bg = "#312e81" if waiting_window else "#1e3a8a"
        active_banner = (
            f'<div id="storage-live-banner" data-active-jobs="{len(active_jobs)}" data-done-count="{brk["compressed_done_count"]}" '
            f'style="background:{banner_bg};color:#fff;padding:14px 16px;border-radius:10px;margin:12px 0">'
            f'<div style="display:flex;justify-content:space-between;align-items:center;gap:12px;flex-wrap:wrap">'
            f'<div>{"🌙" if waiting_window else "⚙️"} <strong id="storage-live-counts">{running_count} aktiv · {queued_count} wartend</strong>'
            f' — <span id="storage-live-title">{live_title or "Wird gestartet …"}</span>'
            f'<div id="storage-live-meta" style="font-size:12px;opacity:.9;margin-top:3px">{escape(live_meta)}</div></div>'
            f'<div style="display:flex;gap:8px;flex-wrap:wrap">{run_now_btn}'
            f'<form method="post" action="{escape(prefix)}/admin/storage/cancel-queued" data-admin-ajax style="margin:0">'
            f'<button type="submit" style="background:#dc2626!important;color:#fff!important">🛑 Alles sofort stoppen</button>'
            f'<output data-admin-status></output></form></div></div>'
            f'<div style="background:#ffffff33;border-radius:999px;height:10px;overflow:hidden;margin-top:10px">'
            f'<div id="storage-live-bar" style="width:{min(100.0, live_pct)}%;height:100%;background:#38bdf8;transition:width .4s"></div></div>'
            f'<div id="storage-live-pct" style="font-size:12px;margin-top:4px;opacity:.9">{live_pct:.1f} %</div></div>'
        )
    else:
        active_banner = f'<div id="storage-live-banner" data-active-jobs="0" data-done-count="{brk["compressed_done_count"]}" hidden></div>'

    ch_filter_options = '<option value="">Alle Kanäle</option>' + "".join(
        f'<option value="{ch["channel_id"]}" {"selected" if str(ch["channel_id"]) == ch_filter else ""}>{escape(ch["title"])} ({format_bytes(ch["bytes"])})</option>'
        for ch in channels
    )
    src_filter_options = "".join(
        f'<option value="{val}" {"selected" if src_filter == val else ""}>{lbl}</option>'
        for val, lbl in [
            ("", "Alle Quellen"),
            ("youtube", "📺 Nur YouTube-Importe"),
            ("upload", "⬆️ Nur eigene Uploads"),
            ("uncompressed", "🗜️ Nur unkomprimierte"),
        ]
    )

    max_h_options = "".join(
        f'<option value="{val}" {"selected" if import_cfg["max_height"] == val else ""}>{lbl}</option>'
        for val, lbl in [
            (0, "Original (auch 4K/1440p – sehr groß)"),
            (1080, "Maximal 1080p Full-HD (Empfohlen)"),
            (720, "Maximal 720p HD (sehr platzsparend)"),
            (480, "Maximal 480p SD"),
        ]
    )
    auto_preset_options = '<option value="">Aus (nur manuell / Nacht-Durchlauf)</option>' + _preset_options(
        import_cfg["auto_compress_preset"] or "__none__"
    )
    upload_auto_options = '<option value="">Aus (Original behalten)</option>' + _preset_options(
        import_cfg["upload_auto_compress_preset"] or "__none__"
    )
    nightly_auto_options = '<option value="">Aus (nur eingereihte Jobs nachts abarbeiten)</option>' + _preset_options(
        import_cfg["nightly_auto_preset"] or "__none__"
    )
    yt_fmt_options = "".join(
        f'<option value="{val}" {"selected" if import_cfg["youtube_import_format"] == val else ""}>{lbl}</option>'
        for val, lbl in [
            ("webm_prefer", "WebM bevorzugen, MP4 als Alternative (Empfohlen · direkt VP9/Opus ohne Neukodierung)"),
            ("mp4_prefer", "MP4 bevorzugen (H.264/AAC)"),
        ]
    )
    upload_fmt_options = "".join(
        f'<option value="{val}" {"selected" if import_cfg["upload_format_preference"] == val else ""}>{lbl}</option>'
        for val, lbl in [
            ("webm_prefer", "WebM bevorzugen, MP4 als Alternative (Empfohlen)"),
            ("mp4_prefer", "MP4 bevorzugen, WebM als Alternative"),
        ]
    )
    thumb_fmt_options = "".join(
        f'<option value="{val}" {"selected" if import_cfg["thumbnail_format"] == val else ""}>{lbl}</option>'
        for val, lbl in [
            ("webp", "WebP bevorzugen (30–50 % kleiner · Empfohlen)"),
            ("jpg", "JPG (Klassisch)"),
        ]
    )
    thread_options = "".join(
        f'<option value="{val}" {"selected" if import_cfg["max_threads"] == val else ""}>{lbl}</option>'
        for val, lbl in [
            (1, "1 Thread – Ultra-CPU-schonend (Empfohlen für VPS, Seite bleibt immer schnell)"),
            (2, "2 Threads – Ausgewogen"),
            (0, "Automatisch (max. 50 % Kerne)"),
            (3, "3 Threads – Schneller (höhere Last)"),
            (4, "4 Threads – Maximal"),
        ]
    )
    cooldown_options = "".join(
        f'<option value="{val}" {"selected" if import_cfg["cooldown_seconds"] == val else ""}>{lbl}</option>'
        for val, lbl in [
            (0, "Keine Pause"),
            (5, "5 Sekunden (Empfohlen)"),
            (15, "15 Sekunden"),
            (30, "30 Sekunden"),
        ]
    )
    active_threads_eff = _worker_threads_limit(import_cfg["max_threads"])
    schedule_badge = (
        f"<span style='background:#dcfce7;color:#166534;padding:3px 9px;border-radius:999px;font-size:12px;font-weight:700'>🌙 Nacht-Zeitfenster aktiv: {escape(import_cfg['window_start'])} – {escape(import_cfg['window_end'])} Uhr ({'läuft jetzt' if in_window else 'wartet auf Zeitfenster'})</span>"
        if import_cfg["schedule_enabled"]
        else "<span style='background:#f1f5f9;color:#475569;padding:3px 9px;border-radius:999px;font-size:12px;font-weight:700'>⚡ Sofort-Modus (Komprimierung läuft rund um die Uhr)</span>"
    )

    return f"""
    <style>
    .storage-kpi-grid{{display:grid;grid-template-columns:repeat(auto-fit,minmax(175px,1fr));gap:12px;margin:14px 0}}
    .storage-kpi{{background:#f8fafc;border:1px solid #e2e8f0;border-radius:10px;padding:14px}}
    .storage-kpi small{{display:block;color:#64748b;font-size:12px}}
    .storage-kpi strong{{display:block;font-size:20px;margin-top:4px;color:#0f172a}}
    .storage-bulk-bar{{display:flex;gap:10px;flex-wrap:wrap;align-items:center;padding:12px;background:#f8fafc;border:1px solid #e2e8f0;border-radius:10px;margin:14px 0}}
    .storage-tip-box{{background:#eff6ff;border:1px solid #bfdbfe;border-radius:10px;padding:12px 16px;margin:12px 0;font-size:13px;color:#1e3a8a}}
    </style>

    <div class="admin-heading">
        <div>
            <h2>💾 Speicherverbrauch &amp; Video-Komprimierung</h2>
            <p>Speicherauslastung nach Kanal &amp; YouTube-Importen analysieren und Videos platzsparend in H.264/MP4, VP9/WebM oder AV1/MP4 umwandeln (CPU-schonend mit Live-Fortschritt).</p>
        </div>
    </div>

    <div style="background:#f8fafc;border:1px solid #e2e8f0;border-radius:10px;padding:14px;margin:12px 0">
        <div style="display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:8px">
            <strong>💿 Datenträger-Auslastung (<code>/data</code>)</strong>
            <div style="display:flex;gap:6px;flex-wrap:wrap">{''.join(encoder_badges)}</div>
        </div>
        {disk_bar}
    </div>

    <div class="storage-kpi-grid">
        <div class="storage-kpi"><small>🎬 Lokale Videos ({brk['videos_file_count']} Dateien)</small><strong>{format_bytes(brk['videos_bytes'])}</strong></div>
        <div class="storage-kpi" style="background:#fef2f2;border-color:#fecaca"><small style="color:#991b1b">📺 Davon YouTube-Importe ({brk['youtube_video_count']})</small><strong style="color:#b91c1c">{format_bytes(brk['youtube_video_bytes'])}</strong></div>
        <div class="storage-kpi"><small>🖼️ Bilder &amp; Thumbnails ({brk['images_file_count']})</small><strong>{format_bytes(brk['images_bytes'])}</strong></div>
        <div class="storage-kpi"><small>🗄️ Datenbank &amp; Sonstiges</small><strong>{format_bytes(brk['db_bytes'] + brk['other_bytes'])}</strong></div>
        <div class="storage-kpi" style="background:#f0fdf4;border-color:#86efac"><small style="color:#166534">✨ Eingespart ({brk['compressed_done_count']} Jobs)</small><strong style="color:#15803d">{format_bytes(brk['total_saved_bytes'])}</strong></div>
    </div>

    <div class="storage-tip-box">
        <strong>💡 Praxis-Empfehlung für geringe CPU-Last:</strong>
        Stelle beim YouTube-Import <strong>WebM bevorzugen (MP4 als Alternative)</strong> und <strong>WebP-Thumbnails</strong> ein — YouTube liefert WebM bereits optimal komprimiert aus, sodass <strong>fast 0 % CPU</strong> für Neukodierung anfällt!
        Aktiviere zusätzlich die <strong>Nacht-Komprimierung (z. B. 00:00 – 06:00 Uhr)</strong> mit <strong>1 Thread</strong> (aktiv: {active_threads_eff} Thread(s), <code>nice 19</code> + <code>ionice</code>), damit tagsüber die Website, Livestreams und Downloads immer blitzschnell reagieren.
    </div>

    {orphan_box}
    {active_banner}

    <details open style="margin:14px 0;padding:16px;background:#f8fafc;border:1px solid #cbd5e1;border-radius:12px">
        <summary style="cursor:pointer;font-weight:700;display:flex;justify-content:space-between;align-items:center;gap:10px;flex-wrap:wrap">
            <span>⚙️ Format-Regeln (WebM/WebP), CPU-Limit &amp; Nacht-Komprimierung (00:00 – 06:00)</span>
            {schedule_badge}
        </summary>
        <form method="post" action="{escape(prefix)}/admin/storage/import-settings" data-admin-ajax style="margin-top:14px;display:grid;gap:14px">
            <div style="display:grid;grid-template-columns:repeat(auto-fit,minmax(260px,1fr));gap:12px">
                <label style="margin:0">📺 YouTube-Import Video-Format
                    <select name="youtube_import_format">{yt_fmt_options}</select>
                </label>
                <label style="margin:0">⬆️ Upload-Format-Hinweis (Creator)
                    <select name="upload_format_preference">{upload_fmt_options}</select>
                </label>
                <label style="margin:0">🖼️ Thumbnail-Format (Import &amp; Upload)
                    <select name="thumbnail_format">{thumb_fmt_options}</select>
                </label>
                <label style="margin:0">📏 Max. Download-Auflösung bei YouTube-Import
                    <select name="max_height">{max_h_options}</select>
                </label>
                <label style="margin:0">🗜️ Nach YouTube-Import automatisch komprimieren
                    <select name="auto_compress_preset">{auto_preset_options}</select>
                </label>
                <label style="margin:0">⬆️ Nach eigenem Upload automatisch komprimieren (z. B. MP4 → WebM)
                    <select name="upload_auto_compress_preset">{upload_auto_options}</select>
                </label>
            </div>
            <div style="padding:12px 14px;background:#fff;border:1px solid #e2e8f0;border-radius:10px;display:grid;gap:12px">
                <label style="margin:0;display:flex;align-items:center;gap:8px;font-weight:700">
                    <input type="checkbox" name="schedule_enabled" value="1" {"checked" if import_cfg["schedule_enabled"] else ""} style="width:auto;margin:0">
                    🌙 Nacht-Komprimierung aktivieren (Jobs nur innerhalb des Zeitfensters im Hintergrund ausführen)
                </label>
                <div style="display:grid;grid-template-columns:repeat(auto-fit,minmax(210px,1fr));gap:12px">
                    <label style="margin:0">⏰ Startzeit (z. B. 00:00)
                        <input type="time" name="window_start" value="{escape(import_cfg['window_start'], quote=True)}">
                    </label>
                    <label style="margin:0">⏰ Endzeit (z. B. 06:00)
                        <input type="time" name="window_end" value="{escape(import_cfg['window_end'], quote=True)}">
                    </label>
                    <label style="margin:0">⚡ CPU-Limit (FFmpeg-Threads)
                        <select name="max_threads">{thread_options}</select>
                    </label>
                    <label style="margin:0">❄️ Pause zwischen Videos
                        <select name="cooldown_seconds">{cooldown_options}</select>
                    </label>
                </div>
                <label style="margin:0">🤖 Automatischer Nacht-Durchlauf (unkomprimierte Videos &ge; 10 MiB im Zeitfenster automatisch einreihen)
                    <select name="nightly_auto_preset">{nightly_auto_options}</select>
                </label>
            </div>
            <div style="display:flex;gap:10px;align-items:center;flex-wrap:wrap">
                <button type="submit">💾 Einstellungen speichern</button>
                <output data-admin-status></output>
            </div>
        </form>
    </details>

    <h3>📊 Speicherverbrauch pro Kanal</h3>
    <div class="table-scroll" style="margin-bottom:22px">
        <table>
            <thead><tr><th>Kanal</th><th>Videos &amp; YouTube-Anteil</th><th>Lokaler Speicher</th><th>Anteil</th><th>Ganzen Kanal umwandeln</th></tr></thead>
            <tbody>{channel_rows or '<tr><td colspan="5">Noch keine Kanäle vorhanden.</td></tr>'}</tbody>
        </table>
    </div>

    <h3>🗜️ Einzelne &amp; gefilterte Videos umwandeln (größte zuerst · {len(videos)} Treffer)</h3>
    <form method="get" action="{escape(prefix)}/admin" class="user-filter" style="margin:10px 0!important">
        <input type="hidden" name="section" value="storage">
        <input name="q" value="{escape(q, quote=True)}" placeholder="Video oder Kanal suchen …" aria-label="Suche">
        <select name="channel" aria-label="Kanal filtern">{ch_filter_options}</select>
        <select name="kind" aria-label="Quelle filtern">{src_filter_options}</select>
        <button type="submit">Filtern</button>
        {f'<a class="button secondary" href="{escape(prefix)}/admin?section=storage">Filter zurücksetzen</a>' if (ch_filter or src_filter or q_low) else ''}
    </form>

    <form id="storage-bulk-compress" method="post" action="{escape(prefix)}/admin/storage/compress-batch" data-admin-ajax class="storage-bulk-bar">
        <label style="margin:0;display:flex;align-items:center;gap:6px">
            <strong>Zielformat / Profil:</strong>
            <select name="preset">{preset_options}</select>
        </label>
        <label style="margin:0;display:flex;align-items:center;gap:6px;font-size:13px">
            <input type="checkbox" name="force_replace" value="1" style="width:auto"> Auch ersetzen wenn größer
        </label>
        <button type="submit" name="mode" value="selected">🗜️ Ausgewählte umwandeln</button>
        <button type="submit" name="mode" value="youtube_uncompressed" class="secondary">📺 Alle YouTube-Importe komprimieren</button>
        <button type="submit" name="mode" value="all_uncompressed" class="secondary">⚡ Alle unkomprimierten (&ge; 10 MiB)</button>
        <output data-admin-status></output>
    </form>

    <div class="table-scroll">
        <table>
            <thead>
                <tr>
                    <th style="width:32px"></th>
                    <th>Video</th>
                    <th>Kanal</th>
                    <th>Größe</th>
                    <th>Komprimierungs-Status</th>
                    <th>Einzeln umwandeln</th>
                </tr>
            </thead>
            <tbody>{video_rows or '<tr><td colspan="6">Keine Videos für diesen Filter gefunden.</td></tr>'}</tbody>
        </table>
    </div>

    <script>
    (() => {{
        if (window.__salStoragePollBound) {{
            window.__salStorageEnsurePoll?.();
            return;
        }}
        window.__salStoragePollBound = true;
        let timer = null;
        const fmtSec = (s) => {{
            const n = Math.max(0, Math.floor(Number(s || 0)));
            const h = Math.floor(n / 3600), m = Math.floor((n % 3600) / 60), sec = n % 60;
            const pad = (x) => String(x).padStart(2, '0');
            return h ? `${{h}}:${{pad(m)}}:${{pad(sec)}}` : `${{pad(m)}}:${{pad(sec)}}`;
        }};
        const fmtBytes = (b) => {{
            let n = Math.max(0, Number(b || 0));
            for (const u of ['B', 'KiB', 'MiB', 'GiB']) {{
                if (n < 1024 || u === 'GiB') return u === 'B' ? `${{Math.round(n)}} B` : `${{n.toFixed(2)}} ${{u}}`;
                n /= 1024;
            }}
        }};
        const poll = async () => {{
            timer = null;
            const banner = document.getElementById('storage-live-banner');
            if (!banner) return;
            try {{
                const res = await fetch('{escape(prefix)}/api/admin/storage/status', {{ credentials: 'same-origin' }});
                if (!res.ok) return;
                const data = await res.json();
                const prevActive = Number(banner.dataset.activeJobs || 0);
                const prevDone = Number(banner.dataset.doneCount || 0);
                const nowActive = Number(data.active_count || 0);
                const nowDone = Number(data.breakdown?.compressed_done_count || 0);

                // Nur bei Job-Abschluss oder Zustandswechsel die ganze Tabelle neu laden
                if (nowActive !== prevActive || nowDone !== prevDone) {{
                    const content = document.getElementById('admin-content');
                    if (content) {{
                        const pageRes = await fetch(location.href, {{ credentials: 'same-origin' }});
                        if (pageRes.ok) {{
                            const next = new DOMParser().parseFromString(await pageRes.text(), 'text/html').getElementById('admin-content');
                            if (next) {{
                                content.replaceWith(next);
                                document.dispatchEvent(new CustomEvent('admin:refreshed', {{ detail: {{ element: next }} }}));
                                return;
                            }}
                        }}
                    }}
                }}

                // Laufenden Fortschritt live im Banner aktualisieren, ohne Formulare zu stören
                if (nowActive > 0 && data.live) {{
                    const lv = data.live;
                    const titleEl = document.getElementById('storage-live-title');
                    const metaEl = document.getElementById('storage-live-meta');
                    const barEl = document.getElementById('storage-live-bar');
                    const pctEl = document.getElementById('storage-live-pct');
                    if (titleEl && lv.video_title) titleEl.textContent = lv.video_title;
                    const parts = [];
                    if (lv.duration_seconds > 0) parts.push(`${{fmtSec(lv.out_seconds)}} / ${{fmtSec(lv.duration_seconds)}}`);
                    if (lv.speed) parts.push(`Tempo ${{lv.speed}}`);
                    if (lv.fps) parts.push(`${{lv.fps}} fps`);
                    if (lv.tmp_bytes > 0) parts.push(`bisher ${{fmtBytes(lv.tmp_bytes)}}`);
                    if (metaEl && parts.length) metaEl.textContent = parts.join(' · ');
                    const pct = Number(lv.pct || 0);
                    if (barEl) barEl.style.width = `${{Math.min(100, pct)}}%`;
                    if (pctEl) pctEl.textContent = `${{pct.toFixed(1)}} %`;
                }}

                if (nowActive > 0) {{
                    timer = setTimeout(poll, 2500);
                }}
            }} catch (_) {{}}
        }};
        window.__salStorageEnsurePoll = () => {{
            const banner = document.getElementById('storage-live-banner');
            if (banner && Number(banner.dataset.activeJobs || 0) > 0 && !timer) {{
                timer = setTimeout(poll, 2000);
            }}
        }};
        document.addEventListener('admin:refreshed', window.__salStorageEnsurePoll);
        window.__salStorageEnsurePoll();
    }})();
    </script>
    """


def install_storage_compression_routes(app, database, require_admin, get_data_dir, prefix: str = "/SALVideos"):
    @app.get("/api/admin/storage/status")
    def api_storage_status(request: Request):
        require_admin(request)
        db = database()
        try:
            overview = collect_storage_overview(db, get_data_dir())
        finally:
            db.close()
        return JSONResponse(
            {
                "ok": True,
                "disk": overview["disk"],
                "breakdown": overview["breakdown"],
                "active_count": len(overview["active_jobs"]),
                "active_jobs": overview["active_jobs"],
                "live": overview["live"],
            }
        )

    @app.post("/admin/storage/compress/{video_id}")
    def admin_compress_single_video(
        video_id: str,
        request: Request,
        preset: str = Form("balanced"),
        force_replace: str = Form("0"),
    ):
        require_admin(request)
        force = force_replace.lower() in ("1", "true", "yes", "on")
        job_id = None
        db = database()
        try:
            with db:
                job_id = enqueue_compression(db, video_id, preset, force, database, get_data_dir, start_worker=False)
        finally:
            db.close()
        if not job_id:
            return JSONResponse({"ok": True, "message": "Für dieses Video läuft bereits eine Komprimierung."})
        dispatch_compression_jobs([job_id], database, get_data_dir)
        return JSONResponse({"ok": True, "job_id": job_id, "message": "Komprimierung gestartet."})

    @app.post("/admin/storage/compress-channel/{channel_id}")
    def admin_compress_channel(
        channel_id: int,
        request: Request,
        preset: str = Form("balanced"),
        force_replace: str = Form("0"),
    ):
        require_admin(request)
        resolved = PRESET_ALIASES.get(preset, preset)
        if resolved not in COMPRESSION_PRESETS:
            raise HTTPException(422, "Ungültiges Komprimierungsprofil.")
        force = force_replace.lower() in ("1", "true", "yes", "on")
        job_ids: List[str] = []
        db = database()
        try:
            with db:
                ensure_compression_tables(db)
                overview = collect_storage_overview(db, get_data_dir())
                for v in overview["videos"]:
                    if v["channel_id"] != channel_id or v["is_cloud"] or not v["exists"]:
                        continue
                    if not force and v["job"] and v["job"]["status"] in ("done", "queued", "running"):
                        continue
                    try:
                        jid = enqueue_compression(db, v["id"], resolved, force, database, get_data_dir, start_worker=False)
                        if jid:
                            job_ids.append(jid)
                    except HTTPException:
                        continue
        finally:
            db.close()
        if not job_ids:
            raise HTTPException(422, "Keine unkomprimierten Videos in diesem Kanal gefunden.")
        dispatch_compression_jobs(job_ids, database, get_data_dir)
        return JSONResponse({"ok": True, "queued": len(job_ids), "message": f"{len(job_ids)} Video(s) des Kanals eingereiht."})

    @app.post("/admin/storage/compress-batch")
    def admin_compress_batch(
        request: Request,
        preset: str = Form("balanced"),
        mode: str = Form("selected"),
        force_replace: str = Form("0"),
        video_ids: List[str] = Form(default=[]),
    ):
        require_admin(request)
        resolved = PRESET_ALIASES.get(preset, preset)
        if resolved not in COMPRESSION_PRESETS:
            raise HTTPException(422, "Ungültiges Komprimierungsprofil.")
        force = force_replace.lower() in ("1", "true", "yes", "on")
        job_ids: List[str] = []
        db = database()
        try:
            with db:
                ensure_compression_tables(db)
                targets: List[str] = []
                if mode in ("all_uncompressed", "youtube_uncompressed"):
                    overview = collect_storage_overview(db, get_data_dir())
                    min_bytes = 0 if mode == "youtube_uncompressed" else 10 * 1024 * 1024
                    for v in overview["videos"]:
                        if v["is_cloud"] or not v["exists"] or v["size_bytes"] < min_bytes:
                            continue
                        if mode == "youtube_uncompressed" and not v["is_youtube"]:
                            continue
                        if not force and v["job"] and v["job"]["status"] in ("done", "queued", "running"):
                            continue
                        targets.append(v["id"])
                else:
                    targets = [vid for vid in video_ids if re.fullmatch(r"[a-f0-9]{32}", vid)]

                for vid in targets[:2000]:
                    try:
                        jid = enqueue_compression(db, vid, resolved, force, database, get_data_dir, start_worker=False)
                        if jid:
                            job_ids.append(jid)
                    except HTTPException:
                        continue
        finally:
            db.close()

        if not job_ids:
            raise HTTPException(422, "Keine geeigneten Videos für die Komprimierung gefunden oder ausgewählt.")
        dispatch_compression_jobs(job_ids, database, get_data_dir)
        return JSONResponse({"ok": True, "queued": len(job_ids), "message": f"{len(job_ids)} Video(s) in Warteschlange eingereiht."})

    @app.post("/admin/storage/cancel-queued")
    def admin_cancel_queued(request: Request):
        require_admin(request)
        res = stop_active_and_queued_jobs(database)
        return JSONResponse(
            {
                "ok": True,
                "cancelled": res["cancelled"],
                "killed_running": res["killed_running"],
                "message": f"{res['cancelled']} Job(s) gestoppt.",
            }
        )

    @app.post("/admin/storage/cleanup-orphans")
    def admin_cleanup_orphans(request: Request):
        require_admin(request)
        data_dir = get_data_dir()
        videos_dir = data_dir / "videos"
        deleted = 0
        freed_bytes = 0
        db = database()
        try:
            overview = collect_storage_overview(db, data_dir)
            orphans = overview["orphans"]
        finally:
            db.close()
        for item in orphans:
            target = (videos_dir / item["name"]).resolve()
            if target.parent != videos_dir.resolve():
                continue
            try:
                if target.is_file():
                    sz = target.stat().st_size
                    target.unlink()
                    deleted += 1
                    freed_bytes += sz
            except OSError:
                continue
        return JSONResponse(
            {
                "ok": True,
                "deleted": deleted,
                "freed_bytes": freed_bytes,
                "message": f"{deleted} verwaiste Datei(en) gelöscht ({format_bytes(freed_bytes)} freigegeben).",
            }
        )

    @app.post("/admin/storage/run-now")
    def admin_storage_run_now(request: Request):
        require_admin(request)
        trigger_immediate_compression()
        return JSONResponse({"ok": True, "message": "Warteschlange wird sofort gestartet."})

    @app.post("/admin/storage/import-settings")
    def admin_storage_import_settings(
        request: Request,
        max_height: int = Form(0),
        auto_compress_preset: str = Form(""),
        youtube_import_format: str = Form("webm_prefer"),
        upload_format_preference: str = Form("webm_prefer"),
        thumbnail_format: str = Form("webp"),
        upload_auto_compress_preset: str = Form(""),
        max_threads: int = Form(1),
        cooldown_seconds: int = Form(5),
        schedule_enabled: str = Form("0"),
        window_start: str = Form("00:00"),
        window_end: str = Form("06:00"),
        nightly_auto_preset: str = Form(""),
    ):
        require_admin(request)
        if max_height not in (0, 480, 720, 1080):
            raise HTTPException(422, "Ungültige maximale Auflösung.")
        preset = auto_compress_preset.strip()
        if preset and preset not in COMPRESSION_PRESETS:
            raise HTTPException(422, "Ungültiges Komprimierungsprofil.")
        up_preset = upload_auto_compress_preset.strip()
        if up_preset and up_preset not in COMPRESSION_PRESETS:
            raise HTTPException(422, "Ungültiges Upload-Komprimierungsprofil.")
        night_preset = nightly_auto_preset.strip()
        if night_preset and night_preset not in COMPRESSION_PRESETS:
            raise HTTPException(422, "Ungültiges Nacht-Komprimierungsprofil.")
        yt_fmt = youtube_import_format.strip() if youtube_import_format.strip() in ("webm_prefer", "mp4_prefer") else "webm_prefer"
        up_fmt = upload_format_preference.strip() if upload_format_preference.strip() in ("webm_prefer", "mp4_prefer") else "webm_prefer"
        th_fmt = thumbnail_format.strip().lower() if thumbnail_format.strip().lower() in ("webp", "jpg") else "webp"
        threads_val = max_threads if max_threads in (0, 1, 2, 3, 4) else 1
        cool_val = max(0, min(60, int(cooldown_seconds)))
        sched_val = "1" if schedule_enabled.strip().lower() in ("1", "true", "yes", "on") else "0"
        win_start = _parse_hhmm(window_start, "00:00")
        win_end = _parse_hhmm(window_end, "06:00")
        updates = [
            ("youtube_import_max_height", str(max_height)),
            ("youtube_import_auto_compress", preset),
            ("youtube_import_format", yt_fmt),
            ("upload_format_preference", up_fmt),
            ("thumbnail_format", th_fmt),
            ("upload_auto_compress_preset", up_preset),
            ("compression_max_threads", str(threads_val)),
            ("compression_cooldown_seconds", str(cool_val)),
            ("compression_schedule_enabled", sched_val),
            ("compression_window_start", win_start),
            ("compression_window_end", win_end),
            ("compression_nightly_auto_preset", night_preset),
        ]
        db = database()
        try:
            with db:
                for key, val in updates:
                    db.execute(
                        "INSERT INTO video_settings(key, value) VALUES (?, ?) "
                        "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                        (key, val),
                    )
        finally:
            db.close()
        _schedule_wakeup_event.set()
        try:
            from modules.cache_layer import invalidate_settings_cache
            invalidate_settings_cache()
        except Exception:
            pass
        return JSONResponse({"ok": True, "message": "Speicher-, Format- & Zeitplan-Einstellungen gespeichert."})
