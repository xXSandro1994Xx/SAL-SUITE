"""Speicherplanung, Audio-/Bild-Komprimierung und Duplikat-Verknüpfung (Hardlinks) für SAL Music."""
from __future__ import annotations

import datetime as dt
import hashlib
import logging
import os
import queue
import re
import secrets
import shutil
import subprocess
import tempfile
import threading
import time
from html import escape
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Set, Tuple

from fastapi import HTTPException, Request
from fastapi.responses import JSONResponse, RedirectResponse
from sqlalchemy import select, text

logger = logging.getLogger(__name__)

MUSIC_COMPRESSION_PRESETS: Dict[str, Dict[str, Any]] = {
    "opus_160": {
        "label": "Opus 160 kbps (Ogg · Hohe Qualität · Empfohlen)",
        "container": "ogg",
        "audio_codec": "libopus",
        "bitrate": "160k",
        "est_kbps": 160,
        "description": "Nahezu verlustfreie Streaming-Qualität, spart bei WAV/FLAC oft 75–90 % und bei 320k-MP3 ~50 %.",
    },
    "opus_128": {
        "label": "Opus 128 kbps (Ogg · Ausgewogen)",
        "container": "ogg",
        "audio_codec": "libopus",
        "bitrate": "128k",
        "est_kbps": 128,
        "description": "Sehr guter Klang bei minimalem Speicherbedarf für große Musik-Bibliotheken.",
    },
    "opus_96": {
        "label": "Opus 96 kbps (Ogg · Sparmodus)",
        "container": "ogg",
        "audio_codec": "libopus",
        "bitrate": "96k",
        "est_kbps": 96,
        "description": "Maximale Platzersparnis für Podcasts, Sprachaufnahmen und lange Mixes.",
    },
    "aac_192": {
        "label": "AAC 192 kbps (M4A · Universell Hohe Qualität)",
        "container": "m4a",
        "audio_codec": "aac",
        "bitrate": "192k",
        "est_kbps": 192,
        "description": "100 % kompatibel auf iOS, Safari, Android und allen Browsern bei sehr guter Qualität.",
    },
    "aac_128": {
        "label": "AAC 128 kbps (M4A · Universell Ausgewogen)",
        "container": "m4a",
        "audio_codec": "aac",
        "bitrate": "128k",
        "est_kbps": 128,
        "description": "Universell kompatibles M4A-Format mit deutlicher Speicherersparnis.",
    },
    "mp3_192": {
        "label": "MP3 192 kbps (MP3 · Klassisch Kompatibel)",
        "container": "mp3",
        "audio_codec": "libmp3lame",
        "bitrate": "192k",
        "est_kbps": 192,
        "description": "Klassisches MP3-Format für maximale Abwärtskompatibilität.",
    },
    "mp3_128": {
        "label": "MP3 128 kbps (MP3 · Kompakt)",
        "container": "mp3",
        "audio_codec": "libmp3lame",
        "bitrate": "128k",
        "est_kbps": 128,
        "description": "Kompaktes MP3-Format für kleine Server.",
    },
}

LOSSLESS_OR_HEAVY_EXTS = {".wav", ".flac", ".aiff", ".aif", ".alac", ".bmp", ".tiff", ".tif"}
AUDIO_EXTS = {".mp3", ".ogg", ".opus", ".m4a", ".aac", ".wav", ".flac", ".aiff", ".aif", ".webm"}
IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".webp", ".gif", ".bmp", ".tiff", ".tif"}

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


def format_bytes(num_bytes: int) -> str:
    size = float(max(0, int(num_bytes or 0)))
    for unit in ("B", "KiB", "MiB", "GiB", "TiB"):
        if size < 1024.0 or unit == "TiB":
            return f"{int(size)} B" if unit == "B" else f"{size:.2f} {unit}"
        size /= 1024.0
    return f"{size:.2f} TiB"


def _parse_hhmm(value: str, fallback: str) -> str:
    raw = (value or "").strip()
    return raw if _HHMM_RE.match(raw) else fallback


def is_within_compression_window(
    window_start: str,
    window_end: str,
    now_dt: Optional[dt.datetime] = None,
) -> bool:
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
    key = (preset_key or "").strip()
    return key if key in MUSIC_COMPRESSION_PRESETS else "opus_160"


def _worker_threads_limit(configured_threads: int = 0) -> int:
    if configured_threads in (1, 2, 3, 4):
        return int(configured_threads)
    cores = os.cpu_count() or 2
    return 1 if cores <= 4 else max(1, min(4, cores // 2))


def _nice_preexec() -> None:
    if os.name == "posix":
        try:
            os.nice(19)
        except OSError:
            pass


def detect_available_encoders(force_refresh: bool = False) -> Set[str]:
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
            text_out = proc.stdout or ""
            for codec in ("libopus", "aac", "libmp3lame", "flac", "libvorbis"):
                if re.search(rf"\b{re.escape(codec)}\b", text_out):
                    found.add(codec)
    except (OSError, subprocess.SubprocessError):
        found = set()
    _encoder_cache = found
    return set(found)


def get_live_progress() -> Dict[str, Any]:
    with _proc_lock:
        return dict(_live_progress)


def ensure_music_storage_tables(db) -> None:
    db.execute(
        text(
            """
            CREATE TABLE IF NOT EXISTS music_compression_jobs (
                id VARCHAR(64) PRIMARY KEY,
                track_id INTEGER NOT NULL DEFAULT 0,
                target_label VARCHAR(255) NOT NULL DEFAULT '',
                preset VARCHAR(40) NOT NULL DEFAULT 'opus_160',
                force_replace INTEGER NOT NULL DEFAULT 0,
                status VARCHAR(32) NOT NULL DEFAULT 'queued',
                original_bytes BIGINT NOT NULL DEFAULT 0,
                compressed_bytes BIGINT NOT NULL DEFAULT 0,
                saved_bytes BIGINT NOT NULL DEFAULT 0,
                message TEXT NOT NULL DEFAULT '',
                created_at VARCHAR(64) NOT NULL DEFAULT '',
                finished_at VARCHAR(64) NOT NULL DEFAULT ''
            )
            """
        )
    )
    db.execute(
        text(
            """
            CREATE TABLE IF NOT EXISTS music_storage_settings (
                key VARCHAR(80) PRIMARY KEY,
                value TEXT NOT NULL DEFAULT ''
            )
            """
        )
    )
    db.commit()


def _get_setting_map(db) -> Dict[str, str]:
    ensure_music_storage_tables(db)
    rows = db.execute(text("SELECT key, value FROM music_storage_settings")).fetchall()
    return {str(r[0]): str(r[1] or "") for r in rows}


def _set_setting(db, key: str, value: str) -> None:
    ensure_music_storage_tables(db)
    existing = db.execute(
        text("SELECT key FROM music_storage_settings WHERE key = :k"),
        {"k": key},
    ).fetchone()
    if existing:
        db.execute(
            text("UPDATE music_storage_settings SET value = :v WHERE key = :k"),
            {"k": key, "v": str(value)},
        )
    else:
        db.execute(
            text("INSERT INTO music_storage_settings (key, value) VALUES (:k, :v)"),
            {"k": key, "v": str(value)},
        )


def get_music_storage_policy(db) -> Dict[str, Any]:
    raw = _get_setting_map(db)
    try:
        max_threads = int(raw.get("compression_max_threads") or "0")
    except ValueError:
        max_threads = 0
    if max_threads not in (0, 1, 2, 3, 4):
        max_threads = 0
    try:
        cooldown = int(raw.get("compression_cooldown_seconds") or "2")
    except ValueError:
        cooldown = 2
    cooldown = max(0, min(60, cooldown))
    try:
        quota_gb = float(raw.get("storage_quota_gb") or "50")
    except ValueError:
        quota_gb = 50.0
    quota_gb = max(1.0, min(100000.0, quota_gb))
    try:
        warn_pct = int(raw.get("storage_warn_percent") or "80")
    except ValueError:
        warn_pct = 80
    warn_pct = max(50, min(99, warn_pct))

    auto_preset = (raw.get("upload_auto_compress_preset") or "").strip()
    if auto_preset and auto_preset not in MUSIC_COMPRESSION_PRESETS:
        auto_preset = ""
    nightly_preset = (raw.get("compression_nightly_auto_preset") or "").strip()
    if nightly_preset and nightly_preset not in MUSIC_COMPRESSION_PRESETS:
        nightly_preset = ""

    return {
        "storage_quota_gb": quota_gb,
        "storage_warn_percent": warn_pct,
        "upload_auto_compress_preset": auto_preset,
        "compression_max_threads": max_threads,
        "compression_cooldown_seconds": cooldown,
        "compression_schedule_enabled": (raw.get("compression_schedule_enabled") or "0").strip() == "1",
        "compression_window_start": _parse_hhmm(raw.get("compression_window_start") or "00:00", "00:00"),
        "compression_window_end": _parse_hhmm(raw.get("compression_window_end") or "06:00", "06:00"),
        "compression_nightly_auto_preset": nightly_preset,
        "auto_dedup_on_nightly": (raw.get("auto_dedup_on_nightly") or "0").strip() == "1",
    }


def _file_sha256(path: Path, chunk_size: int = 262144) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        while True:
            chunk = fh.read(chunk_size)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def _dir_physical_stats(folder: Optional[Path]) -> Dict[str, int]:
    """Berechnet reale (Inode-deduplizierte) und logische Größe sowie Dateianzahl."""
    if not folder or not folder.exists():
        return {"logical_bytes": 0, "physical_bytes": 0, "files": 0, "hardlinked_saved_bytes": 0}
    logical = 0
    physical = 0
    files = 0
    seen_inodes: Set[Tuple[int, int]] = set()
    for root, _dirs, filenames in os.walk(folder):
        for fn in filenames:
            p = Path(root) / fn
            try:
                if p.is_symlink():
                    continue
                st = p.stat()
            except OSError:
                continue
            files += 1
            logical += st.st_size
            ino_key = (st.st_dev, st.st_ino)
            if st.st_ino and ino_key in seen_inodes:
                continue
            if st.st_ino:
                seen_inodes.add(ino_key)
            physical += st.st_size
    return {
        "logical_bytes": logical,
        "physical_bytes": physical,
        "files": files,
        "hardlinked_saved_bytes": max(0, logical - physical),
    }


def scan_music_duplicates(
    audio_dir: Path,
    artist_image_dir: Path,
    agency_audio_dir: Optional[Path] = None,
    min_bytes: int = 4096,
) -> Dict[str, Any]:
    """Findet identische Dateien (SHA-256) in Audio- und Bild-Ordnern, die per Hardlink verknüpft werden können."""
    roots: List[Tuple[str, Path]] = []
    if audio_dir and audio_dir.exists():
        roots.append(("audio", audio_dir))
    if artist_image_dir and artist_image_dir.exists():
        roots.append(("artists", artist_image_dir))

    # Group by (st_dev, size) first so we only hash files with matching size on the same device
    by_size: Dict[Tuple[int, int], List[Dict[str, Any]]] = {}
    for scope, base in roots:
        for root, dirs, filenames in os.walk(base):
            dirs[:] = [d for d in dirs if not d.startswith(".")]
            for fn in filenames:
                if fn.startswith(".") or fn.endswith(".tmp"):
                    continue
                p = Path(root) / fn
                try:
                    if p.is_symlink() or not p.is_file():
                        continue
                    st = p.stat()
                except OSError:
                    continue
                if st.st_size < min_bytes:
                    continue
                by_size.setdefault((st.st_dev, st.st_size), []).append(
                    {
                        "scope": scope,
                        "path": p,
                        "rel": f"{scope}/{p.relative_to(base).as_posix()}",
                        "size": st.st_size,
                        "dev": st.st_dev,
                        "ino": st.st_ino,
                        "nlink": st.st_nlink,
                    }
                )

    duplicate_groups: List[Dict[str, Any]] = []
    already_linked_groups = 0
    already_linked_saved = 0
    reclaimable_bytes = 0

    for (_dev, size), items in by_size.items():
        if len(items) < 2:
            continue
        by_hash: Dict[str, List[Dict[str, Any]]] = {}
        for item in items:
            try:
                digest = _file_sha256(item["path"])
            except OSError:
                continue
            by_hash.setdefault(digest, []).append(item)

        for digest, group in by_hash.items():
            if len(group) < 2:
                continue
            unique_inodes = {g["ino"] for g in group if g["ino"]}
            if len(unique_inodes) <= 1 and unique_inodes:
                already_linked_groups += 1
                already_linked_saved += size * (len(group) - 1)
                continue
            extra_copies = max(1, len(unique_inodes) - 1) if unique_inodes else (len(group) - 1)
            savable = size * extra_copies
            reclaimable_bytes += savable
            group_sorted = sorted(group, key=lambda x: x["rel"])
            duplicate_groups.append(
                {
                    "hash": digest,
                    "short_hash": digest[:12],
                    "size": size,
                    "count": len(group_sorted),
                    "unique_inodes": len(unique_inodes),
                    "reclaimable_bytes": savable,
                    "canonical": group_sorted[0]["rel"],
                    "files": [
                        {
                            "rel": g["rel"],
                            "path": str(g["path"]),
                            "scope": g["scope"],
                            "ino": g["ino"],
                            "nlink": g["nlink"],
                        }
                        for g in group_sorted
                    ],
                }
            )

    duplicate_groups.sort(key=lambda g: g["reclaimable_bytes"], reverse=True)
    return {
        "groups": duplicate_groups,
        "group_count": len(duplicate_groups),
        "reclaimable_bytes": reclaimable_bytes,
        "already_linked_groups": already_linked_groups,
        "already_linked_saved_bytes": already_linked_saved,
    }


def _atomic_hardlink_replace(canonical: Path, duplicate: Path) -> Tuple[bool, str]:
    """Ersetzt duplicate atomar durch einen Hardlink auf canonical (gleiches Dateisystem)."""
    if canonical.resolve() == duplicate.resolve():
        return False, "Identischer Pfad"
    st_c = canonical.stat()
    st_d = duplicate.stat()
    if st_c.st_dev != st_d.st_dev:
        return False, "Unterschiedliches Dateisystem (Hardlink nicht möglich)"
    if st_c.st_ino and st_c.st_ino == st_d.st_ino:
        return False, "Bereits verknüpft"
    if st_c.st_size != st_d.st_size:
        return False, "Dateigröße weicht ab"
    tmp_link = duplicate.parent / f".dedup-{secrets.token_hex(6)}-{duplicate.name}"
    try:
        os.link(canonical, tmp_link)
        os.replace(tmp_link, duplicate)
        return True, "Verknüpft"
    except OSError as exc:
        try:
            if tmp_link.exists():
                tmp_link.unlink()
        except OSError:
            pass
        return False, str(exc)


def deduplicate_music_files(
    audio_dir: Path,
    artist_image_dir: Path,
    target_hash: str = "",
) -> Dict[str, Any]:
    scan = scan_music_duplicates(audio_dir, artist_image_dir)
    linked_files = 0
    freed_bytes = 0
    errors: List[str] = []

    for group in scan["groups"]:
        if target_hash and group["hash"] != target_hash:
            continue
        files = group["files"]
        if len(files) < 2:
            continue
        canonical_path = Path(files[0]["path"])
        if not canonical_path.exists():
            continue
        canonical_ino = canonical_path.stat().st_ino
        for dup in files[1:]:
            dup_path = Path(dup["path"])
            if not dup_path.exists():
                continue
            try:
                if dup_path.stat().st_ino == canonical_ino and canonical_ino:
                    continue
                ok, msg = _atomic_hardlink_replace(canonical_path, dup_path)
                if ok:
                    linked_files += 1
                    freed_bytes += int(group["size"])
                elif msg != "Bereits verknüpft":
                    errors.append(f"{dup['rel']}: {msg}")
            except OSError as exc:
                errors.append(f"{dup['rel']}: {exc}")

    return {
        "linked_files": linked_files,
        "freed_bytes": freed_bytes,
        "errors": errors,
    }


def scan_music_orphans(
    db,
    audio_dir: Path,
    artist_image_dir: Path,
    tmp_dir: Optional[Path] = None,
) -> Dict[str, Any]:
    """Findet verwaiste Dateien in Audio-, Künstlerbild- und Temp-Ordnern, die nicht in der DB referenziert sind."""
    from app.models import Album, Artist, Label, Track

    used_audio: Set[str] = set()
    used_images: Set[str] = set()

    for t in db.scalars(select(Track)).all():
        if t.filename:
            used_audio.add(t.filename)
        if t.cover_filename:
            used_images.add(t.cover_filename)
            used_audio.add(t.cover_filename)
        if t.video_filename:
            used_audio.add(t.video_filename)
    for alb in db.scalars(select(Album)).all():
        if alb.cover_filename:
            used_images.add(alb.cover_filename)
            used_audio.add(alb.cover_filename)
    for art in db.scalars(select(Artist)).all():
        if art.profile_image_filename:
            used_images.add(art.profile_image_filename)
        if art.banner_image_filename:
            used_images.add(art.banner_image_filename)
    for lbl in db.scalars(select(Label)).all():
        if lbl.profile_image_filename:
            used_images.add(lbl.profile_image_filename)
        if lbl.banner_image_filename:
            used_images.add(lbl.banner_image_filename)

    orphans: List[Dict[str, Any]] = []
    total_bytes = 0

    def _collect(scope: str, base: Optional[Path], used_set: Set[str], all_are_orphans: bool = False) -> None:
        nonlocal total_bytes
        if not base or not base.exists():
            return
        for entry in base.iterdir():
            if entry.name.startswith(".") or not entry.is_file():
                continue
            if not all_are_orphans and entry.name in used_set:
                continue
            try:
                sz = entry.stat().st_size
            except OSError:
                continue
            total_bytes += sz
            orphans.append(
                {
                    "scope": scope,
                    "name": entry.name,
                    "rel": f"{scope}/{entry.name}",
                    "size": sz,
                }
            )

    _collect("audio", audio_dir, used_audio, all_are_orphans=False)
    _collect("artists", artist_image_dir, used_images, all_are_orphans=False)
    _collect("tmp", tmp_dir, set(), all_are_orphans=True)

    orphans.sort(key=lambda x: x["size"], reverse=True)
    return {"files": orphans, "count": len(orphans), "total_bytes": total_bytes}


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
        if proc.returncode == 0:
            val = float((proc.stdout or "").strip() or "0")
            return val if val > 0 else 0.0
    except (OSError, ValueError, subprocess.SubprocessError):
        pass
    return 0.0


def build_audio_ffmpeg_command(
    src_path: Path,
    dst_path: Path,
    preset_key: str,
    max_threads: int = 0,
) -> Tuple[List[str], Dict[str, Any]]:
    key = resolve_preset_key(preset_key)
    preset = MUSIC_COMPRESSION_PRESETS[key]
    available = detect_available_encoders()
    threads = str(_worker_threads_limit(max_threads))

    codec = preset["audio_codec"]
    container = preset["container"]
    bitrate = preset["bitrate"]

    # Fallback if libopus or libmp3lame is unavailable
    if available and codec not in available:
        if "aac" in available:
            codec = "aac"
            container = "m4a"
        elif "libopus" in available:
            codec = "libopus"
            container = "ogg"

    cmd = [
        "ffmpeg",
        "-y",
        "-hide_banner",
        "-loglevel",
        "error",
        "-threads",
        threads,
        "-i",
        str(src_path),
        "-vn",
        "-map_metadata",
        "0",
        "-c:a",
        codec,
        "-b:a",
        bitrate,
    ]
    if container == "m4a":
        cmd.extend(["-movflags", "+faststart"])
    cmd.append(str(dst_path))
    return cmd, {"key": key, "codec": codec, "container": container, "bitrate": bitrate}


def optimize_music_images(
    artist_image_dir: Path,
    max_dimension: int = 1200,
    quality: int = 82,
) -> Dict[str, Any]:
    """Optimiert große Cover- und Künstlerbilder verlustarm mit Pillow (behält Dateinamen bei)."""
    try:
        from PIL import Image
    except ImportError:
        return {"optimized": 0, "saved_bytes": 0, "errors": ["Pillow nicht installiert"]}

    optimized = 0
    saved_bytes = 0
    errors: List[str] = []
    if not artist_image_dir or not artist_image_dir.exists():
        return {"optimized": 0, "saved_bytes": 0, "errors": []}

    for p in artist_image_dir.iterdir():
        if not p.is_file() or p.suffix.lower() not in {".jpg", ".jpeg", ".png", ".webp"}:
            continue
        try:
            orig_size = p.stat().st_size
            if orig_size < 120 * 1024:
                continue
            with Image.open(p) as img:
                fmt = (img.format or "").upper()
                w, h = img.size
                resized = False
                if max(w, h) > max_dimension:
                    img.thumbnail((max_dimension, max_dimension), Image.Resampling.LANCZOS)
                    resized = True
                tmp_path = p.parent / f".imgopt-{secrets.token_hex(6)}{p.suffix}"
                save_kwargs: Dict[str, Any] = {"optimize": True}
                if p.suffix.lower() in (".jpg", ".jpeg") or fmt == "JPEG":
                    if img.mode not in ("RGB", "L"):
                        img = img.convert("RGB")
                    save_kwargs["quality"] = quality
                    save_kwargs["progressive"] = True
                    img.save(tmp_path, format="JPEG", **save_kwargs)
                elif p.suffix.lower() == ".webp" or fmt == "WEBP":
                    save_kwargs["quality"] = quality
                    img.save(tmp_path, format="WEBP", **save_kwargs)
                else:
                    img.save(tmp_path, format="PNG", optimize=True)
                new_size = tmp_path.stat().st_size
                if new_size > 0 and (new_size < orig_size * 0.95 or resized and new_size < orig_size):
                    os.replace(tmp_path, p)
                    optimized += 1
                    saved_bytes += max(0, orig_size - new_size)
                else:
                    tmp_path.unlink(missing_ok=True)
        except Exception as exc:
            errors.append(f"{p.name}: {exc}")

    return {"optimized": optimized, "saved_bytes": saved_bytes, "errors": errors}


def collect_music_storage_overview(
    db,
    audio_dir: Path,
    artist_image_dir: Path,
    agency_audio_dir: Optional[Path] = None,
    tmp_dir: Optional[Path] = None,
) -> Dict[str, Any]:
    from app.models import Artist, Track

    ensure_music_storage_tables(db)
    policy = get_music_storage_policy(db)

    usage_target = audio_dir if audio_dir.exists() else Path(".")
    try:
        du = shutil.disk_usage(usage_target)
        disk = {
            "total": du.total,
            "used": du.used,
            "free": du.free,
            "percent": round((du.used / du.total) * 100.0, 1) if du.total else 0.0,
        }
    except OSError:
        disk = {"total": 0, "used": 0, "free": 0, "percent": 0.0}

    audio_stats = _dir_physical_stats(audio_dir)
    artist_stats = _dir_physical_stats(artist_image_dir)
    tmp_stats = _dir_physical_stats(tmp_dir)
    agency_stats = _dir_physical_stats(agency_audio_dir) if agency_audio_dir and agency_audio_dir.exists() else None

    local_used_bytes = audio_stats["physical_bytes"] + artist_stats["physical_bytes"] + tmp_stats["physical_bytes"]
    quota_bytes = int(policy["storage_quota_gb"] * (1024 ** 3))
    quota_percent = round((local_used_bytes / quota_bytes) * 100.0, 1) if quota_bytes > 0 else 0.0
    quota_free_bytes = max(0, quota_bytes - local_used_bytes)

    tracks = db.scalars(select(Track).order_by(Track.id.desc())).all()
    artists_map = {a.id: a.name for a in db.scalars(select(Artist)).all()}

    track_rows: List[Dict[str, Any]] = []
    local_track_count = 0
    agency_linked_count = 0
    compressible_count = 0
    compressible_bytes = 0
    est_opus160_savings = 0

    for t in tracks:
        is_agency = bool(t.source_filename)
        if is_agency:
            agency_linked_count += 1
            p = (agency_audio_dir / t.source_filename) if (agency_audio_dir and t.source_filename) else None
        else:
            local_track_count += 1
            p = (audio_dir / t.filename) if t.filename else None
        size = 0
        ext = ""
        if p and p.exists():
            try:
                size = p.stat().st_size
                ext = p.suffix.lower()
            except OSError:
                pass
        is_heavy = (not is_agency) and size > 0 and (ext in LOSSLESS_OR_HEAVY_EXTS or (ext not in {".ogg", ".opus"} and size > 4 * 1024 * 1024))
        if is_heavy:
            compressible_count += 1
            compressible_bytes += size
            factor = 0.78 if ext in LOSSLESS_OR_HEAVY_EXTS else 0.42
            est_opus160_savings += int(size * factor)

        track_rows.append(
            {
                "id": t.id,
                "title": t.title,
                "artist": artists_map.get(t.artist_id, f"Artist #{t.artist_id}"),
                "filename": t.source_filename if is_agency else t.filename,
                "ext": ext.lstrip(".").upper() or "–",
                "size": size,
                "is_agency": is_agency,
                "is_heavy": is_heavy,
            }
        )

    track_rows.sort(key=lambda r: r["size"], reverse=True)

    avg_track_bytes = int(audio_stats["physical_bytes"] / local_track_count) if local_track_count > 0 else (5 * 1024 * 1024)
    est_remaining_tracks_current = int(quota_free_bytes / max(1, avg_track_bytes))
    # Average 3.5 min track at 160 kbps Opus ~ 4.2 MiB
    est_remaining_tracks_opus = int(quota_free_bytes / (4.2 * 1024 * 1024))

    job_rows = db.execute(
        text(
            """
            SELECT id, track_id, target_label, preset, status, original_bytes, compressed_bytes, saved_bytes, message, created_at, finished_at
            FROM music_compression_jobs
            ORDER BY created_at DESC
            LIMIT 30
            """
        )
    ).fetchall()
    jobs = [
        {
            "id": r[0],
            "track_id": r[1],
            "target_label": r[2],
            "preset": r[3],
            "status": r[4],
            "original_bytes": int(r[5] or 0),
            "compressed_bytes": int(r[6] or 0),
            "saved_bytes": int(r[7] or 0),
            "message": r[8] or "",
            "created_at": r[9] or "",
            "finished_at": r[10] or "",
        }
        for r in job_rows
    ]

    totals_row = db.execute(
        text(
            """
            SELECT
                COUNT(*),
                COALESCE(SUM(CASE WHEN status = 'done' THEN saved_bytes ELSE 0 END), 0),
                COALESCE(SUM(CASE WHEN status IN ('queued', 'running') THEN 1 ELSE 0 END), 0)
            FROM music_compression_jobs
            """
        )
    ).fetchone()
    total_saved_bytes = int(totals_row[1] or 0) if totals_row else 0
    active_job_count = int(totals_row[2] or 0) if totals_row else 0

    duplicates = scan_music_duplicates(audio_dir, artist_image_dir, agency_audio_dir)
    orphans = scan_music_orphans(db, audio_dir, artist_image_dir, tmp_dir)

    return {
        "disk": disk,
        "policy": policy,
        "folders": {
            "audio": audio_stats,
            "artists": artist_stats,
            "tmp": tmp_stats,
            "agency": agency_stats,
        },
        "planning": {
            "local_used_bytes": local_used_bytes,
            "quota_bytes": quota_bytes,
            "quota_percent": quota_percent,
            "quota_free_bytes": quota_free_bytes,
            "quota_warning": quota_percent >= policy["storage_warn_percent"],
            "local_track_count": local_track_count,
            "agency_linked_count": agency_linked_count,
            "avg_track_bytes": avg_track_bytes,
            "est_remaining_tracks_current": est_remaining_tracks_current,
            "est_remaining_tracks_opus": est_remaining_tracks_opus,
            "compressible_count": compressible_count,
            "compressible_bytes": compressible_bytes,
            "est_opus160_savings": est_opus160_savings,
            "total_saved_bytes": total_saved_bytes,
            "active_job_count": active_job_count,
        },
        "tracks": track_rows[:60],
        "jobs": jobs,
        "duplicates": duplicates,
        "orphans": orphans,
        "encoders": sorted(detect_available_encoders()),
        "live": get_live_progress(),
    }


def trigger_immediate_compression() -> None:
    _force_run_now_event.set()
    _schedule_wakeup_event.set()


def stop_active_and_queued_jobs(session_factory: Callable) -> Dict[str, Any]:
    _cancel_active_event.set()
    _force_run_now_event.clear()
    terminated = False
    with _proc_lock:
        if _active_proc and _active_proc.poll() is None:
            try:
                _active_proc.terminate()
                terminated = True
            except OSError:
                pass
    cancelled = 0
    with session_factory() as db:
        ensure_music_storage_tables(db)
        res = db.execute(
            text(
                "UPDATE music_compression_jobs SET status = 'cancelled', message = 'Vom Admin gestoppt', finished_at = :ts "
                "WHERE status IN ('queued', 'running')"
            ),
            {"ts": dt.datetime.now().isoformat(timespec="seconds")},
        )
        cancelled = res.rowcount or 0
        db.commit()
    return {"terminated": terminated, "cancelled": cancelled}


def execute_music_compression_job(
    job_id: str,
    session_factory: Callable,
    audio_dir: Path,
) -> None:
    global _active_proc
    from app.models import Track

    with session_factory() as db:
        ensure_music_storage_tables(db)
        row = db.execute(
            text("SELECT id, track_id, preset, force_replace, status FROM music_compression_jobs WHERE id = :id"),
            {"id": job_id},
        ).fetchone()
        if not row or row[4] != "queued":
            return
        track_id = int(row[1])
        preset_key = resolve_preset_key(str(row[2]))
        force_replace = bool(row[3])
        policy = get_music_storage_policy(db)

        track = db.get(Track, track_id)
        if not track:
            db.execute(
                text("UPDATE music_compression_jobs SET status = 'failed', message = 'Track nicht gefunden', finished_at = :ts WHERE id = :id"),
                {"id": job_id, "ts": dt.datetime.now().isoformat(timespec="seconds")},
            )
            db.commit()
            return
        if track.source_filename:
            db.execute(
                text("UPDATE music_compression_jobs SET status = 'skipped', message = 'Agency-Verknüpfung (schreibgeschützt)', finished_at = :ts WHERE id = :id"),
                {"id": job_id, "ts": dt.datetime.now().isoformat(timespec="seconds")},
            )
            db.commit()
            return

        src_path = (audio_dir / track.filename) if track.filename else None
        if not src_path or not src_path.exists():
            db.execute(
                text("UPDATE music_compression_jobs SET status = 'failed', message = 'Audiodatei fehlt', finished_at = :ts WHERE id = :id"),
                {"id": job_id, "ts": dt.datetime.now().isoformat(timespec="seconds")},
            )
            db.commit()
            return

        orig_bytes = src_path.stat().st_size
        db.execute(
            text("UPDATE music_compression_jobs SET status = 'running', original_bytes = :orig, message = 'Komprimierung läuft…' WHERE id = :id"),
            {"id": job_id, "orig": orig_bytes},
        )
        db.commit()
        track_title = track.title
        old_filename = track.filename

    preset = MUSIC_COMPRESSION_PRESETS[preset_key]
    tmp_dst = audio_dir / f".comp-{secrets.token_hex(8)}.{preset['container']}"
    cmd, meta = build_audio_ffmpeg_command(src_path, tmp_dst, preset_key, policy["compression_max_threads"])
    # Ensure temp file extension matches actual container after fallback
    if tmp_dst.suffix.lstrip(".") != meta["container"]:
        tmp_dst = audio_dir / f".comp-{secrets.token_hex(8)}.{meta['container']}"
        cmd[-1] = str(tmp_dst)

    duration = _probe_duration_seconds(src_path)
    started_at = time.monotonic()
    with _proc_lock:
        _live_progress.clear()
        _live_progress.update(
            {
                "job_id": job_id,
                "track_id": track_id,
                "title": track_title,
                "preset": preset_key,
                "original_bytes": orig_bytes,
                "duration": duration,
                "started_at": started_at,
                "status": "running",
            }
        )

    rc = -1
    err_msg = ""
    try:
        _cancel_active_event.clear()
        popen_kwargs: Dict[str, Any] = {
            "stdout": subprocess.PIPE,
            "stderr": subprocess.PIPE,
            "text": True,
        }
        if os.name == "posix":
            popen_kwargs["preexec_fn"] = _nice_preexec
        proc = subprocess.Popen(cmd, **popen_kwargs)
        with _proc_lock:
            _active_proc = proc
        _out, err = proc.communicate(timeout=1800)
        rc = proc.returncode
        err_msg = (err or "").strip()[-400:]
    except Exception as exc:
        err_msg = str(exc)
    finally:
        with _proc_lock:
            _active_proc = None
            _live_progress.clear()

    now_iso = dt.datetime.now().isoformat(timespec="seconds")
    if _cancel_active_event.is_set():
        tmp_dst.unlink(missing_ok=True)
        with session_factory() as db:
            db.execute(
                text("UPDATE music_compression_jobs SET status = 'cancelled', message = 'Abgebrochen', finished_at = :ts WHERE id = :id"),
                {"id": job_id, "ts": now_iso},
            )
            db.commit()
        return

    if rc != 0 or not tmp_dst.exists() or tmp_dst.stat().st_size < 512:
        tmp_dst.unlink(missing_ok=True)
        with session_factory() as db:
            db.execute(
                text("UPDATE music_compression_jobs SET status = 'failed', message = :msg, finished_at = :ts WHERE id = :id"),
                {"id": job_id, "msg": err_msg or "FFmpeg fehlgeschlagen", "ts": now_iso},
            )
            db.commit()
        return

    new_bytes = tmp_dst.stat().st_size
    if not force_replace and new_bytes >= orig_bytes:
        tmp_dst.unlink(missing_ok=True)
        with session_factory() as db:
            db.execute(
                text(
                    "UPDATE music_compression_jobs SET status = 'skipped', compressed_bytes = :nb, saved_bytes = 0, "
                    "message = 'Original bereits kleiner/optimal', finished_at = :ts WHERE id = :id"
                ),
                {"id": job_id, "nb": new_bytes, "ts": now_iso},
            )
            db.commit()
        return

    new_filename = f"{Path(old_filename).stem}.{meta['container']}"
    final_path = audio_dir / new_filename
    if final_path.exists() and new_filename != old_filename:
        new_filename = f"{Path(old_filename).stem}-{secrets.token_hex(3)}.{meta['container']}"
        final_path = audio_dir / new_filename

    try:
        os.replace(tmp_dst, final_path)
        with session_factory() as db:
            track = db.get(Track, track_id)
            if track:
                track.filename = new_filename
            saved = max(0, orig_bytes - new_bytes)
            db.execute(
                text(
                    "UPDATE music_compression_jobs SET status = 'done', compressed_bytes = :nb, saved_bytes = :sb, "
                    "message = :msg, finished_at = :ts WHERE id = :id"
                ),
                {
                    "id": job_id,
                    "nb": new_bytes,
                    "sb": saved,
                    "msg": f"Erfolgreich ({meta['codec']} {meta['bitrate']} · -{format_bytes(saved)})",
                    "ts": now_iso,
                },
            )
            db.commit()
        if new_filename != old_filename:
            try:
                old_path = audio_dir / old_filename
                if old_path.exists():
                    old_path.unlink()
            except OSError:
                pass
    except Exception as exc:
        tmp_dst.unlink(missing_ok=True)
        with session_factory() as db:
            db.execute(
                text("UPDATE music_compression_jobs SET status = 'failed', message = :msg, finished_at = :ts WHERE id = :id"),
                {"id": job_id, "msg": str(exc), "ts": now_iso},
            )
            db.commit()


def _ensure_worker(session_factory: Callable, audio_dir: Path, artist_image_dir: Path) -> None:
    global _worker_started, _last_nightly_sweep_day
    with _worker_lock:
        if _worker_started:
            return
        _worker_started = True

    def _loop() -> None:
        global _last_nightly_sweep_day
        while True:
            try:
                with session_factory() as db:
                    policy = get_music_storage_policy(db)
                in_window = (
                    not policy["compression_schedule_enabled"]
                    or _force_run_now_event.is_set()
                    or is_within_compression_window(policy["compression_window_start"], policy["compression_window_end"])
                )
                if policy["compression_schedule_enabled"] and in_window:
                    today = dt.date.today().isoformat()
                    if today != _last_nightly_sweep_day:
                        _last_nightly_sweep_day = today
                        if policy["auto_dedup_on_nightly"]:
                            try:
                                deduplicate_music_files(audio_dir, artist_image_dir)
                            except Exception:
                                logger.exception("Nächtliche Musik-Deduplizierung fehlgeschlagen")
                        if policy["compression_nightly_auto_preset"]:
                            try:
                                enqueue_bulk_music_compression(
                                    session_factory,
                                    audio_dir,
                                    policy["compression_nightly_auto_preset"],
                                    only_heavy=True,
                                    dispatch=False,
                                )
                            except Exception:
                                logger.exception("Nächtlicher Musik-Komprimierungs-Sweep fehlgeschlagen")

                try:
                    job_id = _job_queue.get(timeout=5.0)
                except queue.Empty:
                    _force_run_now_event.clear()
                    continue

                if not in_window:
                    _job_queue.put(job_id)
                    _schedule_wakeup_event.wait(timeout=30.0)
                    _schedule_wakeup_event.clear()
                    continue

                execute_music_compression_job(job_id, session_factory, audio_dir)
                cooldown = int(policy.get("compression_cooldown_seconds") or 0)
                if cooldown > 0 and not _cancel_active_event.is_set():
                    time.sleep(cooldown)
            except Exception:
                logger.exception("Fehler im SAL-Music Komprimierungs-Worker")
                time.sleep(5.0)

    threading.Thread(target=_loop, name="sal-music-compression", daemon=True).start()


def enqueue_track_compression(
    db,
    track_id: int,
    preset_key: str,
    force_replace: bool = False,
) -> Optional[str]:
    from app.models import Track

    ensure_music_storage_tables(db)
    track = db.get(Track, track_id)
    if not track or track.source_filename:
        return None
    existing = db.execute(
        text("SELECT id FROM music_compression_jobs WHERE track_id = :tid AND status IN ('queued', 'running')"),
        {"tid": track_id},
    ).fetchone()
    if existing:
        return str(existing[0])
    job_id = secrets.token_hex(12)
    db.execute(
        text(
            """
            INSERT INTO music_compression_jobs (id, track_id, target_label, preset, force_replace, status, created_at)
            VALUES (:id, :tid, :lbl, :preset, :force, 'queued', :ts)
            """
        ),
        {
            "id": job_id,
            "tid": track_id,
            "lbl": track.title[:240],
            "preset": resolve_preset_key(preset_key),
            "force": 1 if force_replace else 0,
            "ts": dt.datetime.now().isoformat(timespec="seconds"),
        },
    )
    db.commit()
    return job_id


def enqueue_bulk_music_compression(
    session_factory: Callable,
    audio_dir: Path,
    preset_key: str,
    only_heavy: bool = True,
    dispatch: bool = True,
) -> List[str]:
    from app.models import Track

    job_ids: List[str] = []
    with session_factory() as db:
        ensure_music_storage_tables(db)
        tracks = db.scalars(select(Track).order_by(Track.id.asc())).all()
        for t in tracks:
            if t.source_filename or not t.filename:
                continue
            p = audio_dir / t.filename
            if not p.exists():
                continue
            ext = p.suffix.lower()
            size = p.stat().st_size
            if only_heavy and ext in {".ogg", ".opus"} and size <= 6 * 1024 * 1024:
                continue
            jid = enqueue_track_compression(db, t.id, preset_key, force_replace=False)
            if jid:
                job_ids.append(jid)
    if dispatch:
        for jid in job_ids:
            _job_queue.put(jid)
    return job_ids


def resume_pending_music_jobs(session_factory: Callable, audio_dir: Path, artist_image_dir: Path) -> None:
    _ensure_worker(session_factory, audio_dir, artist_image_dir)
    with session_factory() as db:
        ensure_music_storage_tables(db)
        db.execute(
            text("UPDATE music_compression_jobs SET status = 'queued', message = 'Nach Neustart eingereiht' WHERE status = 'running'")
        )
        db.commit()
        rows = db.execute(
            text("SELECT id FROM music_compression_jobs WHERE status = 'queued' ORDER BY created_at ASC")
        ).fetchall()
        for r in rows:
            _job_queue.put(str(r[0]))


def render_music_storage_admin_section(
    db,
    audio_dir: Path,
    artist_image_dir: Path,
    agency_audio_dir: Optional[Path],
    csrf_token: str,
    tmp_dir: Optional[Path] = None,
    flash_message: str = "",
) -> str:
    ov = collect_music_storage_overview(db, audio_dir, artist_image_dir, agency_audio_dir, tmp_dir)
    disk = ov["disk"]
    pol = ov["policy"]
    plan = ov["planning"]
    folders = ov["folders"]
    dups = ov["duplicates"]
    orphans = ov["orphans"]

    preset_options = "".join(
        f'<option value="{escape(k)}">{escape(v["label"])}</option>'
        for k, v in MUSIC_COMPRESSION_PRESETS.items()
    )
    auto_preset_options = '<option value="">Deaktiviert</option>' + "".join(
        f'<option value="{escape(k)}" {"selected" if pol["upload_auto_compress_preset"] == k else ""}>{escape(v["label"])}</option>'
        for k, v in MUSIC_COMPRESSION_PRESETS.items()
    )
    nightly_preset_options = '<option value="">Deaktiviert</option>' + "".join(
        f'<option value="{escape(k)}" {"selected" if pol["compression_nightly_auto_preset"] == k else ""}>{escape(v["label"])}</option>'
        for k, v in MUSIC_COMPRESSION_PRESETS.items()
    )

    quota_bar_color = "#dc2626" if plan["quota_warning"] else "#22c55e"
    quota_pct_clamped = min(100.0, max(0.0, plan["quota_percent"]))

    # Duplicate rows
    if dups["groups"]:
        dup_rows = []
        for g in dups["groups"][:30]:
            file_list = "<br>".join(f"<code>{escape(f['rel'])}</code>" for f in g["files"])
            dup_rows.append(
                f"<tr>"
                f"<td><code>{escape(g['short_hash'])}</code><br><small>{g['count']} Dateien ({g['unique_inodes']} Kopien)</small></td>"
                f"<td>{file_list}</td>"
                f"<td><strong>{format_bytes(g['reclaimable_bytes'])}</strong></td>"
                f"<td>"
                f"<form method='post' action='/admin/storage/deduplicate' data-admin-ajax style='margin:0'>"
                f"<input type='hidden' name='csrf_token' value='{escape(csrf_token)}'>"
                f"<input type='hidden' name='target_hash' value='{escape(g['hash'])}'>"
                f"<button type='submit'>🔗 Verknüpfen</button><output data-admin-status></output>"
                f"</form></td></tr>"
            )
        dup_table = (
            "<div class='admin-table-wrap'><table class='admin-table'>"
            "<thead><tr><th>Hash</th><th>Identische Dateien</th><th>Einsparbar</th><th>Aktion</th></tr></thead>"
            f"<tbody>{''.join(dup_rows)}</tbody></table></div>"
        )
    else:
        dup_table = (
            "<p class='muted'>✅ Keine doppelten Dateien verschwenden aktuell Speicher. "
            f"Bereits per Hardlink verknüpft: <strong>{dups['already_linked_groups']} Gruppen</strong> "
            f"({format_bytes(dups['already_linked_saved_bytes'])} gespart).</p>"
        )

    # Track rows
    track_html_rows = []
    for t in ov["tracks"][:35]:
        if t["is_agency"]:
            action_cell = "<span class='muted'>🔗 Agency-Volume (0 B lokal)</span>"
        else:
            action_cell = (
                f"<form method='post' action='/admin/storage/compress/track/{t['id']}' data-admin-ajax style='display:flex;gap:6px;align-items:center;margin:0'>"
                f"<input type='hidden' name='csrf_token' value='{escape(csrf_token)}'>"
                f"<select name='preset' style='max-width:170px'>{preset_options}</select>"
                f"<button type='submit'>Komprimieren</button><output data-admin-status></output>"
                f"</form>"
            )
        track_html_rows.append(
            f"<tr>"
            f"<td><strong>{escape(t['title'])}</strong><br><small>{escape(t['artist'])}</small></td>"
            f"<td><code>{escape(t['ext'])}</code></td>"
            f"<td><strong>{format_bytes(t['size'])}</strong></td>"
            f"<td>{action_cell}</td>"
            f"</tr>"
        )

    # Job rows
    job_html_rows = []
    for j in ov["jobs"][:15]:
        job_html_rows.append(
            f"<tr>"
            f"<td>{escape(j['target_label'])}</td>"
            f"<td><code>{escape(j['preset'])}</code></td>"
            f"<td><strong>{escape(j['status'])}</strong></td>"
            f"<td>{format_bytes(j['original_bytes'])} → {format_bytes(j['compressed_bytes'])}</td>"
            f"<td><strong>{format_bytes(j['saved_bytes'])}</strong></td>"
            f"<td><small>{escape(j['message'])}</small></td>"
            f"</tr>"
        )

    # Orphan rows
    if orphans["files"]:
        orphan_rows = "".join(
            f"<tr><td><code>{escape(o['rel'])}</code></td><td>{format_bytes(o['size'])}</td>"
            f"<td><form method='post' action='/admin/storage/cleanup-orphans' data-admin-ajax style='margin:0'>"
            f"<input type='hidden' name='csrf_token' value='{escape(csrf_token)}'>"
            f"<input type='hidden' name='rel' value='{escape(o['rel'])}'>"
            f"<button type='submit' class='danger'>🗑️ Löschen</button><output data-admin-status></output></form></td></tr>"
            for o in orphans["files"][:25]
        )
        orphan_block = (
            f"<div class='admin-toolbar'><div><h3>🧹 Verwaiste &amp; Temporäre Dateien ({orphans['count']} · {format_bytes(orphans['total_bytes'])})</h3></div>"
            f"<form method='post' action='/admin/storage/cleanup-orphans' data-admin-ajax onsubmit=\"return confirm('Alle verwaisten und temporären Dateien löschen?')\">"
            f"<input type='hidden' name='csrf_token' value='{escape(csrf_token)}'>"
            f"<input type='hidden' name='all' value='1'>"
            f"<button type='submit' class='danger'>🗑️ Alle ({format_bytes(orphans['total_bytes'])}) löschen</button><output data-admin-status></output></form></div>"
            f"<div class='admin-table-wrap'><table class='admin-table'><thead><tr><th>Datei</th><th>Größe</th><th>Aktion</th></tr></thead><tbody>{orphan_rows}</tbody></table></div>"
        )
    else:
        orphan_block = "<p class='muted'>✅ Keine verwaisten oder temporären Dateien gefunden.</p>"

    encoders_text = ", ".join(ov["encoders"]) if ov["encoders"] else "⚠️ FFmpeg nicht gefunden"
    flash_html = (
        f'<div style="margin:10px 0;padding:10px 14px;border-radius:8px;background:rgba(34,197,94,.16);'
        f'border:1px solid rgba(34,197,94,.45);color:#bbf7d0;font-weight:600">{escape(flash_message)}</div>'
        if flash_message
        else ""
    )

    return f"""
<section class="panel" id="speicher" data-cp-panel="speicher" data-admin-refresh>
  {flash_html}
  <div class="admin-toolbar">
    <div>
      <h2>💾 Speicherplanung, Komprimierung &amp; Duplikat-Verknüpfung</h2>
      <p class="muted">Audio &amp; Cover komprimieren, Speicher-Kontingent planen und doppelte Dateien per Hardlink verknüpfen statt Speicher zu verschwenden.</p>
    </div>
    <div style="display:flex;gap:8px;flex-wrap:wrap">
      <form method="post" action="/admin/storage/run-now" data-admin-ajax style="margin:0">
        <input type="hidden" name="csrf_token" value="{escape(csrf_token)}">
        <button type="submit">▶️ Warteschlange jetzt starten</button><output data-admin-status></output>
      </form>
      <form method="post" action="/admin/storage/stop" data-admin-ajax style="margin:0">
        <input type="hidden" name="csrf_token" value="{escape(csrf_token)}">
        <button type="submit" class="secondary">⏹️ Stoppen</button><output data-admin-status></output>
      </form>
    </div>
  </div>

  <div style="display:grid;grid-template-columns:repeat(auto-fit,minmax(210px,1fr));gap:12px;margin:14px 0">
    <div style="background:rgba(255,255,255,.04);border:1px solid rgba(255,255,255,.1);border-radius:10px;padding:12px">
      <div class="muted" style="font-size:.82rem">Festplatte gesamt</div>
      <div style="font-size:1.25rem;font-weight:700">{format_bytes(disk['used'])} / {format_bytes(disk['total'])}</div>
      <small class="muted">Frei: {format_bytes(disk['free'])} ({disk['percent']} % belegt)</small>
    </div>
    <div style="background:rgba(255,255,255,.04);border:1px solid rgba(255,255,255,.1);border-radius:10px;padding:12px">
      <div class="muted" style="font-size:.82rem">SAL Music Plan-Budget ({pol['storage_quota_gb']:.0f} GiB)</div>
      <div style="font-size:1.25rem;font-weight:700;color:{quota_bar_color}">{format_bytes(plan['local_used_bytes'])} ({plan['quota_percent']} %)</div>
      <div style="height:6px;background:rgba(255,255,255,.12);border-radius:99px;overflow:hidden;margin:6px 0">
        <div style="height:100%;width:{quota_pct_clamped:.1f}%;background:{quota_bar_color}"></div>
      </div>
      <small class="muted">Platz für ca. <strong>{plan['est_remaining_tracks_current']}</strong> Tracks (oder <strong>{plan['est_remaining_tracks_opus']}</strong> in Opus 160k)</small>
    </div>
    <div style="background:rgba(255,255,255,.04);border:1px solid rgba(255,255,255,.1);border-radius:10px;padding:12px">
      <div class="muted" style="font-size:.82rem">Komprimierungs-Potenzial</div>
      <div style="font-size:1.25rem;font-weight:700">~{format_bytes(plan['est_opus160_savings'])}</div>
      <small class="muted">{plan['compressible_count']} große/unkomprimierte Tracks · Bereits gespart: {format_bytes(plan['total_saved_bytes'])}</small>
    </div>
    <div style="background:rgba(255,255,255,.04);border:1px solid rgba(255,255,255,.1);border-radius:10px;padding:12px">
      <div class="muted" style="font-size:.82rem">Duplikat-Einsparung</div>
      <div style="font-size:1.25rem;font-weight:700">{format_bytes(dups['reclaimable_bytes'])}</div>
      <small class="muted">{dups['group_count']} doppelte Gruppen · Bereits verknüpft: {format_bytes(dups['already_linked_saved_bytes'])}</small>
    </div>
  </div>

  <p class="muted" style="font-size:.88rem">
    Ordner: <strong>Audio</strong> {format_bytes(folders['audio']['physical_bytes'])} ({folders['audio']['files']} Dateien) ·
    <strong>Bilder/Cover</strong> {format_bytes(folders['artists']['physical_bytes'])} ({folders['artists']['files']} Dateien) ·
    <strong>Temp</strong> {format_bytes(folders['tmp']['physical_bytes'])} ·
    <strong>Agency-Verknüpfungen</strong> {plan['agency_linked_count']} Tracks (0 B lokal) ·
    <strong>Encoder:</strong> <code>{escape(encoders_text)}</code>
  </p>

  <hr style="border-color:rgba(255,255,255,.1);margin:18px 0">

  <div class="admin-toolbar">
    <div>
      <h3>🔗 Doppelte Dateien verknüpfen (Hardlink-Deduplizierung)</h3>
      <p class="muted">Identische Audio- &amp; Bilddateien teilen sich denselben Speicherplatz auf der Festplatte, ohne dass Links oder Tracks verloren gehen.</p>
    </div>
    <form method="post" action="/admin/storage/deduplicate" data-admin-ajax style="margin:0">
      <input type="hidden" name="csrf_token" value="{escape(csrf_token)}">
      <button type="submit">🔗 Alle Duplikate jetzt verknüpfen ({format_bytes(dups['reclaimable_bytes'])})</button><output data-admin-status></output>
    </form>
  </div>
  {dup_table}

  <hr style="border-color:rgba(255,255,255,.1);margin:18px 0">

  <h3>⚙️ Speicherplanung &amp; Komprimierungs-Automatik</h3>
  <form method="post" action="/admin/storage/settings" class="form-grid" data-admin-ajax>
    <input type="hidden" name="csrf_token" value="{escape(csrf_token)}">
    <label>Geplantes Speicher-Budget (GiB)
      <input type="number" name="storage_quota_gb" min="1" max="100000" step="1" value="{pol['storage_quota_gb']:.0f}">
    </label>
    <label>Warnschwelle (%)
      <input type="number" name="storage_warn_percent" min="50" max="99" value="{pol['storage_warn_percent']}">
    </label>
    <label>Auto-Komprimierung bei neuen Uploads
      <select name="upload_auto_compress_preset">{auto_preset_options}</select>
    </label>
    <label>Nächtliche Auto-Komprimierung (große Tracks)
      <select name="compression_nightly_auto_preset">{nightly_preset_options}</select>
    </label>
    <label>FFmpeg CPU-Threads (0 = Auto)
      <input type="number" name="compression_max_threads" min="0" max="4" value="{pol['compression_max_threads']}">
    </label>
    <label>Pause zwischen Jobs (Sek.)
      <input type="number" name="compression_cooldown_seconds" min="0" max="60" value="{pol['compression_cooldown_seconds']}">
    </label>
    <label>Zeitfenster Start (HH:MM)
      <input type="text" name="compression_window_start" value="{escape(pol['compression_window_start'])}" pattern="[0-2][0-9]:[0-5][0-9]">
    </label>
    <label>Zeitfenster Ende (HH:MM)
      <input type="text" name="compression_window_end" value="{escape(pol['compression_window_end'])}" pattern="[0-2][0-9]:[0-5][0-9]">
    </label>
    <label><input type="checkbox" name="compression_schedule_enabled" value="1" {"checked" if pol['compression_schedule_enabled'] else ""}> Nur im Zeitfenster komprimieren (Nacht-Modus)</label>
    <label><input type="checkbox" name="auto_dedup_on_nightly" value="1" {"checked" if pol['auto_dedup_on_nightly'] else ""}> Nachts automatisch Duplikate verknüpfen</label>
    <div class="form-actions"><button type="submit">Einstellungen speichern</button><output data-admin-status></output></div>
  </form>

  <hr style="border-color:rgba(255,255,255,.1);margin:18px 0">

  <div class="admin-toolbar">
    <div><h3>🎛️ Sammel-Komprimierung (Audio &amp; Cover)</h3></div>
    <div style="display:flex;gap:8px;flex-wrap:wrap;align-items:center">
      <form method="post" action="/admin/storage/compress/bulk" data-admin-ajax style="display:flex;gap:6px;align-items:center;margin:0">
        <input type="hidden" name="csrf_token" value="{escape(csrf_token)}">
        <select name="preset">{preset_options}</select>
        <button type="submit">🎵 Große Tracks einreihen ({plan['compressible_count']})</button><output data-admin-status></output>
      </form>
      <form method="post" action="/admin/storage/compress/images" data-admin-ajax style="margin:0">
        <input type="hidden" name="csrf_token" value="{escape(csrf_token)}">
        <button type="submit" class="secondary">🖼️ Cover &amp; Künstlerbilder optimieren</button><output data-admin-status></output>
      </form>
    </div>
  </div>

  <div class="admin-table-wrap"><table class="admin-table">
    <thead><tr><th>Track</th><th>Format</th><th>Größe</th><th>Komprimieren</th></tr></thead>
    <tbody>{''.join(track_html_rows) or '<tr><td colspan="4" class="muted">Noch keine Tracks vorhanden.</td></tr>'}</tbody>
  </table></div>

  <h3 style="margin-top:18px">📋 Letzte Komprimierungs-Jobs ({plan['active_job_count']} aktiv)</h3>
  <div class="admin-table-wrap"><table class="admin-table">
    <thead><tr><th>Track</th><th>Preset</th><th>Status</th><th>Größe</th><th>Gespart</th><th>Info</th></tr></thead>
    <tbody>{''.join(job_html_rows) or '<tr><td colspan="6" class="muted">Noch keine Komprimierungs-Jobs ausgeführt.</td></tr>'}</tbody>
  </table></div>

  <hr style="border-color:rgba(255,255,255,.1);margin:18px 0">
  {orphan_block}
</section>
"""


def install_music_storage_routes(
    app,
    session_factory: Callable,
    require_admin: Callable,
    checked_form: Callable,
    audio_dir: Path,
    artist_image_dir: Path,
    agency_audio_dir: Optional[Path] = None,
    tmp_dir: Optional[Path] = None,
) -> None:
    def _finish_storage_action(request: Request, message: str, payload: Optional[Dict[str, Any]] = None):
        try:
            request.session["storage_flash"] = message
        except Exception:
            pass
        accept = (request.headers.get("accept") or "").lower()
        if "application/json" in accept and "text/html" not in accept:
            data = {"ok": True, "message": message}
            if payload:
                data.update(payload)
            return JSONResponse(data)
        return RedirectResponse("/admin#speicher", status_code=303)

    @app.get("/admin/storage/status")
    def music_storage_status(request: Request):
        with session_factory() as db:
            require_admin(request, db)
            ensure_music_storage_tables(db)
            active = db.execute(
                text("SELECT COUNT(*) FROM music_compression_jobs WHERE status IN ('queued', 'running')")
            ).scalar() or 0
        return JSONResponse({"active_jobs": int(active), "live": get_live_progress()})

    @app.get("/admin/storage/{action:path}")
    def music_storage_get_fallback(action: str, request: Request):
        return RedirectResponse("/admin#speicher", status_code=303)

    @app.post("/admin/storage/settings")
    async def music_storage_save_settings(request: Request):
        form = await checked_form(request)
        with session_factory() as db:
            require_admin(request, db)
            _set_setting(db, "storage_quota_gb", str(form.get("storage_quota_gb") or "50"))
            _set_setting(db, "storage_warn_percent", str(form.get("storage_warn_percent") or "80"))
            _set_setting(db, "upload_auto_compress_preset", str(form.get("upload_auto_compress_preset") or ""))
            _set_setting(db, "compression_nightly_auto_preset", str(form.get("compression_nightly_auto_preset") or ""))
            _set_setting(db, "compression_max_threads", str(form.get("compression_max_threads") or "0"))
            _set_setting(db, "compression_cooldown_seconds", str(form.get("compression_cooldown_seconds") or "2"))
            _set_setting(db, "compression_window_start", _parse_hhmm(str(form.get("compression_window_start") or "00:00"), "00:00"))
            _set_setting(db, "compression_window_end", _parse_hhmm(str(form.get("compression_window_end") or "06:00"), "06:00"))
            _set_setting(db, "compression_schedule_enabled", "1" if form.get("compression_schedule_enabled") == "1" else "0")
            _set_setting(db, "auto_dedup_on_nightly", "1" if form.get("auto_dedup_on_nightly") == "1" else "0")
            db.commit()
        _schedule_wakeup_event.set()
        return _finish_storage_action(request, "Speicher-Einstellungen gespeichert.")

    @app.post("/admin/storage/compress/track/{track_id}")
    async def music_storage_compress_track(track_id: int, request: Request):
        form = await checked_form(request)
        preset = resolve_preset_key(str(form.get("preset") or "opus_160"))
        force_replace = form.get("force_replace") == "1"
        with session_factory() as db:
            require_admin(request, db)
            jid = enqueue_track_compression(db, track_id, preset, force_replace=force_replace)
        if not jid:
            raise HTTPException(400, "Track kann nicht komprimiert werden (nicht gefunden oder schreibgeschützte Agency-Verknüpfung).")
        _ensure_worker(session_factory, audio_dir, artist_image_dir)
        _job_queue.put(jid)
        return _finish_storage_action(request, f"Komprimierung eingereiht ({preset}).", {"job_id": jid})

    @app.post("/admin/storage/compress/bulk")
    async def music_storage_compress_bulk(request: Request):
        form = await checked_form(request)
        preset = resolve_preset_key(str(form.get("preset") or "opus_160"))
        with session_factory() as db:
            require_admin(request, db)
        _ensure_worker(session_factory, audio_dir, artist_image_dir)
        jids = enqueue_bulk_music_compression(session_factory, audio_dir, preset, only_heavy=True, dispatch=True)
        return _finish_storage_action(request, f"{len(jids)} Tracks eingereiht ({preset}).", {"queued": len(jids)})

    @app.post("/admin/storage/compress/images")
    async def music_storage_compress_images(request: Request):
        await checked_form(request)
        with session_factory() as db:
            require_admin(request, db)
        res = optimize_music_images(artist_image_dir)
        return _finish_storage_action(
            request,
            f"{res['optimized']} Bilder optimiert ({format_bytes(res['saved_bytes'])} gespart).",
            {"optimized": res["optimized"], "saved_bytes": res["saved_bytes"]},
        )

    @app.post("/admin/storage/run-now")
    async def music_storage_run_now(request: Request):
        await checked_form(request)
        with session_factory() as db:
            require_admin(request, db)
        _ensure_worker(session_factory, audio_dir, artist_image_dir)
        trigger_immediate_compression()
        return _finish_storage_action(request, "Warteschlange sofort gestartet.")

    @app.post("/admin/storage/stop")
    async def music_storage_stop(request: Request):
        await checked_form(request)
        with session_factory() as db:
            require_admin(request, db)
        res = stop_active_and_queued_jobs(session_factory)
        return _finish_storage_action(request, f"Gestoppt ({res['cancelled']} Jobs abgebrochen).")

    @app.post("/admin/storage/deduplicate")
    async def music_storage_deduplicate(request: Request):
        form = await checked_form(request)
        target_hash = str(form.get("target_hash") or "").strip()
        with session_factory() as db:
            require_admin(request, db)
        res = deduplicate_music_files(audio_dir, artist_image_dir, target_hash=target_hash)
        err_suffix = f" ({len(res['errors'])} Fehler: {res['errors'][0]})" if res["errors"] else ""
        return _finish_storage_action(
            request,
            f"{res['linked_files']} Duplikate verknüpft ({format_bytes(res['freed_bytes'])} freigegeben).{err_suffix}",
            {"linked_files": res["linked_files"], "freed_bytes": res["freed_bytes"], "errors": res["errors"]},
        )

    @app.post("/admin/storage/cleanup-orphans")
    async def music_storage_cleanup_orphans(request: Request):
        form = await checked_form(request)
        delete_all = form.get("all") == "1"
        target_rel = str(form.get("rel") or "").strip()
        with session_factory() as db:
            require_admin(request, db)
            orphans = scan_music_orphans(db, audio_dir, artist_image_dir, tmp_dir)

        scope_map = {"audio": audio_dir, "artists": artist_image_dir, "tmp": tmp_dir}
        deleted = 0
        freed = 0
        for item in orphans["files"]:
            if not delete_all and item["rel"] != target_rel:
                continue
            base = scope_map.get(item["scope"])
            if not base:
                continue
            candidate = (base / item["name"]).resolve()
            if candidate.parent != base.resolve() or not candidate.is_file():
                continue
            try:
                sz = candidate.stat().st_size
                candidate.unlink()
                deleted += 1
                freed += sz
            except OSError:
                pass
        return _finish_storage_action(
            request,
            f"{deleted} Datei(en) gelöscht ({format_bytes(freed)} freigegeben).",
            {"deleted": deleted, "freed_bytes": freed},
        )
