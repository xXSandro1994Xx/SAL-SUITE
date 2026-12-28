"""SAL AI Video Studio – SQLite persistence, secure media storage, quotas, and proxy generation."""
from __future__ import annotations

import json
import logging
import os
import re
import shutil
import subprocess
import uuid
from datetime import datetime
from pathlib import Path

from fastapi import HTTPException

from .. import db

log = logging.getLogger("sal-ai.video.storage")

VIDEO_EXTS = {".mp4", ".webm", ".mov", ".mkv"}
IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".webp"}
AUDIO_EXTS = {".wav", ".mp3", ".flac", ".ogg", ".m4a"}
ALLOWED_EXTS = VIDEO_EXTS | IMAGE_EXTS | AUDIO_EXTS

MAX_UPLOAD_BYTES = 500 * 1024 * 1024  # 500 MB per media file
DEFAULT_QUOTA_GB = 50.0

DEFAULT_VIDEO_SETTINGS = {
    "memory_profile": "auto",            # auto | performance | balanced | low_vram | ultra_low_vram | ssd_offload
    "ssd_offload_path": "",              # leer = data/video-studio/offload
    "vram_buffer_gb": 1.5,               # Sicherheits-Puffer auf RTX 3080 (10 GB)
    "max_vram_gb": 8.5,                  # Planungsgrenze VRAM
    "max_ram_gb": 24.0,                  # Planungsgrenze RAM
    "max_ssd_offload_gb": 40.0,          # Planungsgrenze SSD Offload
    "max_concurrent_gpu_jobs": 1,        # Standard: 1 GPU-Auftrag gleichzeitig
    "allow_auto_oom_fallback": True,     # Bei OOM speichersparenderes Profil nutzen (Auflösung bleibt unverändert!)
    "allow_auto_downscale": False,       # Auflösung NICHT ohne ausdrückliche Zustimmung ändern!
    "user_quota_gb": DEFAULT_QUOTA_GB,
    "default_encoder": "auto",           # auto | h264_nvenc | hevc_nvenc | libx264 | libx265 | libvpx-vp9
    "proxy_enabled": True,
}


def now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def video_root() -> Path:
    d = db.DATA / "video-studio"
    d.mkdir(parents=True, exist_ok=True)
    return d


def media_dir() -> Path:
    d = video_root() / "media"
    d.mkdir(parents=True, exist_ok=True)
    return d


def proxies_dir() -> Path:
    d = video_root() / "proxies"
    d.mkdir(parents=True, exist_ok=True)
    return d


def renders_dir() -> Path:
    d = video_root() / "renders"
    d.mkdir(parents=True, exist_ok=True)
    return d


def temp_dir() -> Path:
    d = video_root() / "temp"
    d.mkdir(parents=True, exist_ok=True)
    return d


def models_dir() -> Path:
    d = db.DATA / "video-models"
    d.mkdir(parents=True, exist_ok=True)
    return d


def video_runtime_dir() -> Path:
    return db.DATA / "video-runtime"


def offload_dir(custom_path: str = "") -> Path:
    raw = (custom_path or get_video_settings().get("ssd_offload_path") or "").strip()
    if raw:
        p = Path(raw).expanduser()
        try:
            p.mkdir(parents=True, exist_ok=True)
            return p
        except OSError:
            log.warning("Konfigurierter SSD-Offload-Pfad nicht beschreibbar: %s", raw)
    d = video_root() / "offload"
    d.mkdir(parents=True, exist_ok=True)
    return d


def safe_resolve_under(base: Path, filename: str) -> Path:
    """Schutz vor Path Traversal: stellt sicher, dass der Zielpfad strikt innerhalb von base liegt."""
    clean = Path(filename).name
    if not clean or clean in (".", "..") or "/" in filename or "\\" in filename:
        raise HTTPException(400, "Ungültiger Dateiname.")
    resolved = (base / clean).resolve()
    base_res = base.resolve()
    if not str(resolved).startswith(str(base_res)):
        raise HTTPException(403, "Pfadzugriff verweigert.")
    return resolved


def init() -> None:
    for d in (video_root(), media_dir(), proxies_dir(), renders_dir(), temp_dir(), models_dir()):
        d.mkdir(parents=True, exist_ok=True)
    with db.transaction() as con:
        con.executescript(
            """
            CREATE TABLE IF NOT EXISTS video_settings (
                key   TEXT PRIMARY KEY,
                value TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS video_projects (
                id              TEXT PRIMARY KEY,
                owner           TEXT NOT NULL,
                title           TEXT NOT NULL,
                kind            TEXT NOT NULL DEFAULT 'editor', -- editor | music_video
                source_song_id  TEXT,
                style           TEXT DEFAULT 'Cinematic',
                character_desc  TEXT DEFAULT '',
                color_palette   TEXT DEFAULT '',
                reference_media TEXT,
                aspect_ratio    TEXT NOT NULL DEFAULT '16:9',
                fps             INTEGER NOT NULL DEFAULT 24,
                width           INTEGER NOT NULL DEFAULT 1280,
                height          INTEGER NOT NULL DEFAULT 720,
                timeline_json   TEXT NOT NULL DEFAULT '{}',
                created_at      TEXT NOT NULL,
                updated_at      TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_video_projects_owner ON video_projects(owner, updated_at);

            CREATE TABLE IF NOT EXISTS video_scenes (
                id              TEXT PRIMARY KEY,
                project_id      TEXT NOT NULL REFERENCES video_projects(id) ON DELETE CASCADE,
                owner           TEXT NOT NULL,
                idx             INTEGER NOT NULL,
                section         TEXT NOT NULL DEFAULT 'Verse',
                start_sec       REAL NOT NULL DEFAULT 0,
                end_sec         REAL NOT NULL DEFAULT 5,
                lyrics_snippet  TEXT DEFAULT '',
                prompt          TEXT NOT NULL DEFAULT '',
                negative_prompt TEXT DEFAULT '',
                camera_motion   TEXT DEFAULT 'Sanfter Kameraschwenk',
                model_id        TEXT DEFAULT 'wan21-t2v-1.3b',
                seed            INTEGER NOT NULL DEFAULT -1,
                status          TEXT NOT NULL DEFAULT 'draft', -- draft | queued | running | done | error
                media_id        TEXT,
                error_msg       TEXT,
                updated_at      TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_video_scenes_proj ON video_scenes(project_id, idx);

            CREATE TABLE IF NOT EXISTS video_media (
                id              TEXT PRIMARY KEY,
                owner           TEXT NOT NULL,
                project_id      TEXT,
                kind            TEXT NOT NULL, -- video | image | audio | render
                title           TEXT NOT NULL,
                file            TEXT NOT NULL,
                proxy_file      TEXT,
                mime            TEXT NOT NULL,
                size_bytes      INTEGER NOT NULL DEFAULT 0,
                duration        REAL NOT NULL DEFAULT 0,
                width           INTEGER NOT NULL DEFAULT 0,
                height          INTEGER NOT NULL DEFAULT 0,
                fps             REAL NOT NULL DEFAULT 0,
                upscaled        INTEGER NOT NULL DEFAULT 0,
                meta_json       TEXT,
                created_at      TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_video_media_owner ON video_media(owner, kind, created_at);

            CREATE TABLE IF NOT EXISTS video_jobs (
                id              TEXT PRIMARY KEY,
                owner           TEXT NOT NULL,
                project_id      TEXT,
                scene_id        TEXT,
                job_type        TEXT NOT NULL, -- t2v | i2v | v2v | image | music_video | render | upscale | interpolate | model_test
                model_id        TEXT,
                title           TEXT NOT NULL,
                priority        INTEGER NOT NULL DEFAULT 5,
                status          TEXT NOT NULL DEFAULT 'queued', -- queued | running | done | error | cancelled
                progress        REAL NOT NULL DEFAULT 0,
                message         TEXT DEFAULT '',
                params_json     TEXT NOT NULL DEFAULT '{}',
                result_json     TEXT,
                memory_profile  TEXT DEFAULT 'auto',
                vram_peak_mb    REAL DEFAULT 0,
                duration_sec    REAL DEFAULT 0,
                retries         INTEGER NOT NULL DEFAULT 0,
                created_at      TEXT NOT NULL,
                started_at      TEXT,
                finished_at     TEXT
            );
            CREATE INDEX IF NOT EXISTS idx_video_jobs_status ON video_jobs(status, priority, created_at);
            CREATE INDEX IF NOT EXISTS idx_video_jobs_owner ON video_jobs(owner, created_at);
            """
        )
        # Nach Server-Neustart unterbrochene Jobs sauber wieder einreihen (Wiederaufnahme an Szenengrenzen)
        con.execute(
            "UPDATE video_jobs SET status='queued', message='Nach Neustart automatisch fortgesetzt …' WHERE status='running'"
        )
        con.execute("UPDATE video_scenes SET status='draft' WHERE status='running'")


def get_video_settings() -> dict:
    s = dict(DEFAULT_VIDEO_SETTINGS)
    for row in db.query("SELECT key, value FROM video_settings"):
        if row["key"] in DEFAULT_VIDEO_SETTINGS:
            try:
                s[row["key"]] = json.loads(row["value"])
            except Exception:
                pass
    return s


def save_video_settings(updates: dict) -> dict:
    for k, v in updates.items():
        if k not in DEFAULT_VIDEO_SETTINGS:
            continue
        db.execute(
            "INSERT INTO video_settings(key, value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (k, json.dumps(v)),
        )
    return get_video_settings()


def user_usage_bytes(owner: str) -> int:
    row = db.one("SELECT COALESCE(SUM(size_bytes), 0) AS total FROM video_media WHERE owner=?", (owner,))
    return int((row or {}).get("total") or 0)


def check_quota(owner: str, incoming_bytes: int) -> None:
    quota_gb = float(get_video_settings().get("user_quota_gb") or DEFAULT_QUOTA_GB)
    limit = int(quota_gb * (1024 ** 3))
    used = user_usage_bytes(owner)
    if used + incoming_bytes > limit:
        raise HTTPException(
            413,
            f"Speicherquote erreicht ({used / (1024**3):.1f} GB / {quota_gb:.0f} GB). Bitte lösche ältere Medien oder erhöhe die Quote.",
        )


def detect_media_kind(filename: str, head: bytes) -> tuple[str, str, str]:
    """Prüft Dateiendung UND Magic-Bytes (sichere Datei-Uploads)."""
    ext = Path(filename or "").suffix.lower()
    if ext not in ALLOWED_EXTS:
        raise HTTPException(415, f"Dateityp '{ext}' wird nicht unterstützt.")
    if ext in IMAGE_EXTS:
        if head.startswith(b"\x89PNG\r\n\x1a\n"):
            return "image", ".png", "image/png"
        if head.startswith(b"\xff\xd8\xff"):
            return "image", ".jpg", "image/jpeg"
        if len(head) >= 12 and head[:4] == b"RIFF" and head[8:12] == b"WEBP":
            return "image", ".webp", "image/webp"
        raise HTTPException(415, "Ungültige Bilddatei (Magic-Bytes stimmen nicht).")
    if ext in VIDEO_EXTS:
        mime_map = {".mp4": "video/mp4", ".webm": "video/webm", ".mov": "video/quicktime", ".mkv": "video/x-matroska"}
        if ext in (".mp4", ".mov") and b"ftyp" not in head[:32]:
            raise HTTPException(415, "Ungültige MP4/MOV-Videodatei.")
        if ext in (".webm", ".mkv") and not head.startswith(b"\x1a\x45\xdf\xa3"):
            raise HTTPException(415, "Ungültige WebM/MKV-Videodatei.")
        return "video", ext, mime_map[ext]
    mime_a = {".wav": "audio/wav", ".mp3": "audio/mpeg", ".flac": "audio/flac", ".ogg": "audio/ogg", ".m4a": "audio/mp4"}
    return "audio", ext, mime_a.get(ext, "application/octet-stream")


def probe_media_ffmpeg(path: Path) -> dict:
    """Liest Dauer, Auflösung & FPS sicher per ffprobe/ffmpeg aus."""
    ffprobe = shutil.which("ffprobe")
    if not ffprobe:
        return {"duration": 0.0, "width": 0, "height": 0, "fps": 0.0}
    try:
        res = subprocess.run(
            [
                ffprobe, "-v", "quiet", "-print_format", "json",
                "-show_format", "-show_streams", str(path),
            ],
            capture_output=True,
            timeout=15,
        )
        if res.returncode != 0:
            return {"duration": 0.0, "width": 0, "height": 0, "fps": 0.0}
        data = json.loads((res.stdout or b"{}").decode("utf-8", "replace"))
        dur = float((data.get("format") or {}).get("duration") or 0.0)
        w = h = 0
        fps = 0.0
        for st in data.get("streams") or []:
            if st.get("codec_type") == "video":
                w = int(st.get("width") or 0)
                h = int(st.get("height") or 0)
                rfr = str(st.get("avg_frame_rate") or st.get("r_frame_rate") or "0/1")
                if "/" in rfr:
                    num, den = rfr.split("/", 1)
                    if float(den) > 0:
                        fps = round(float(num) / float(den), 2)
                break
        return {"duration": round(dur, 2), "width": w, "height": h, "fps": fps}
    except Exception:
        return {"duration": 0.0, "width": 0, "height": 0, "fps": 0.0}


def generate_proxy_video(src: Path, mid: str) -> str | None:
    """Erstellt ein leichtgewichtiges 480p-Proxy-Video für flüssiges Schneiden im Editor."""
    if not get_video_settings().get("proxy_enabled", True):
        return None
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        return None
    dst = proxies_dir() / f"{mid}_proxy.mp4"
    try:
        res = subprocess.run(
            [
                ffmpeg, "-y", "-i", str(src),
                "-vf", "scale='min(854,iw)':-2",
                "-c:v", "libx264", "-preset", "ultrafast", "-crf", "28",
                "-c:a", "aac", "-b:a", "96k",
                "-movflags", "+faststart",
                str(dst),
            ],
            capture_output=True,
            timeout=180,
        )
        if res.returncode == 0 and dst.is_file() and dst.stat().st_size > 1024:
            return dst.name
    except Exception as exc:
        log.info("Proxy-Generierung übersprungen: %s", exc)
    return None


def register_media(
    owner: str,
    kind: str,
    title: str,
    src_path: Path,
    mime: str,
    *,
    project_id: str | None = None,
    upscaled: bool = False,
    meta: dict | None = None,
    make_proxy: bool = True,
) -> dict:
    mid = uuid.uuid4().hex[:14]
    ext = src_path.suffix.lower() or (".mp4" if kind in ("video", "render") else ".png")
    target_dir = renders_dir() if kind == "render" else media_dir()
    fname = f"{mid}{ext}"
    dst = target_dir / fname
    if src_path.resolve() != dst.resolve():
        shutil.copy2(src_path, dst)

    size_bytes = dst.stat().st_size
    probe = probe_media_ffmpeg(dst) if kind in ("video", "render", "audio") else {"duration": 0.0, "width": 0, "height": 0, "fps": 0.0}
    if kind == "image":
        try:
            from PIL import Image
            with Image.open(dst) as im:
                probe["width"], probe["height"] = im.size
        except Exception:
            pass

    proxy_name = generate_proxy_video(dst, mid) if (make_proxy and kind in ("video", "render")) else None
    clean_title = re.sub(r"\s+", " ", title).strip()[:120] or f"{kind}_{mid}"
    ts = now()
    db.execute(
        """
        INSERT INTO video_media(
            id, owner, project_id, kind, title, file, proxy_file, mime, size_bytes,
            duration, width, height, fps, upscaled, meta_json, created_at
        ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
        """,
        (
            mid, owner, project_id, kind, clean_title, fname, proxy_name, mime, size_bytes,
            probe["duration"], probe["width"], probe["height"], probe["fps"],
            1 if upscaled else 0, json.dumps(meta or {}), ts,
        ),
    )
    return media_out(db.one("SELECT * FROM video_media WHERE id=?", (mid,)))


def media_out(row: dict | None) -> dict:
    if not row:
        return {}
    return {
        "id": row["id"],
        "project_id": row["project_id"],
        "kind": row["kind"],
        "title": row["title"],
        "mime": row["mime"],
        "size_bytes": row["size_bytes"],
        "size_mb": round((row["size_bytes"] or 0) / (1024 * 1024), 2),
        "duration": row["duration"],
        "width": row["width"],
        "height": row["height"],
        "fps": row["fps"],
        "upscaled": bool(row["upscaled"]),
        "meta": json.loads(row["meta_json"]) if row.get("meta_json") else {},
        "created_at": row["created_at"],
        "url": f"/api/video/media/{row['id']}/file",
        "proxy_url": f"/api/video/media/{row['id']}/proxy" if row.get("proxy_file") else f"/api/video/media/{row['id']}/file",
    }


def cleanup_temp_files() -> dict:
    """Bereinigt temporäre Videoframes & verwaiste Offload-Dateien."""
    freed = 0
    removed = 0
    for folder in (temp_dir(), offload_dir()):
        if not folder.is_dir():
            continue
        for item in folder.iterdir():
            try:
                if item.is_file():
                    freed += item.stat().st_size
                    item.unlink(missing_ok=True)
                    removed += 1
                elif item.is_dir():
                    for sub in item.rglob("*"):
                        if sub.is_file():
                            freed += sub.stat().st_size
                    shutil.rmtree(item, ignore_errors=True)
                    removed += 1
            except OSError:
                continue
    return {"removed": removed, "freed_mb": round(freed / (1024 * 1024), 2)}
