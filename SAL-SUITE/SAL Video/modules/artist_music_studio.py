"""SAL Video – Artist Music Studio: KI-Stem-Trennung (Instrumental/Gesang), Lyrics-Sync, LUFS-Analyse & Lyric-Video-Creator."""
from __future__ import annotations

import json
import logging
import os
import queue
import re
import secrets
import shutil
import subprocess
import threading
import time
from datetime import datetime, timezone
from html import escape
from pathlib import Path
from typing import Any, Dict, List, Optional

from fastapi import File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse, Response

from modules import karaoke_processor as kp

logger = logging.getLogger(__name__)

_STUDIO_QUEUE: "queue.Queue[Dict[str, Any]]" = queue.Queue()
_STUDIO_WORKER_LOCK = threading.Lock()
_STUDIO_WORKER_STARTED = False
_ACTIVE_JOBS: set[str] = set()

_AUDIO_EXTS = {".mp3", ".wav", ".flac", ".m4a", ".aac", ".ogg", ".opus", ".mp4", ".webm"}
_IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".webp"}


def setup_music_studio(db) -> None:
    db.execute(
        """
        CREATE TABLE IF NOT EXISTS artist_music_projects (
            id TEXT PRIMARY KEY,
            channel_id INTEGER NOT NULL,
            title TEXT NOT NULL,
            artist_name TEXT NOT NULL DEFAULT '',
            album TEXT NOT NULL DEFAULT '',
            audio_filename TEXT NOT NULL DEFAULT '',
            cover_filename TEXT NOT NULL DEFAULT '',
            duration_sec REAL NOT NULL DEFAULT 0,
            lufs REAL,
            true_peak REAL,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )
        """
    )


def _safe_id(val: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9_-]", "", str(val or ""))[:40]
    if not cleaned:
        raise HTTPException(400, "Ungültige Projekt-ID.")
    return cleaned


def _project_dir(data_dir: Path, project_id: str) -> Path:
    return Path(data_dir) / "music-studio" / _safe_id(project_id)


def _write_json(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    tmp.replace(path)


def _read_json(path: Path, default: Any) -> Any:
    if not path.is_file():
        return default
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return default


def _probe_duration_and_lufs(audio_path: Path) -> tuple[float, Optional[float], Optional[float]]:
    duration = 0.0
    lufs: Optional[float] = None
    true_peak: Optional[float] = None
    try:
        out = subprocess.check_output(
            [
                "ffprobe", "-v", "error",
                "-show_entries", "format=duration",
                "-of", "default=noprint_wrappers=1:nokey=1",
                str(audio_path),
            ],
            stderr=subprocess.DEVNULL,
            text=True,
            timeout=20,
        ).strip()
        duration = round(max(0.0, float(out)), 2)
    except Exception:
        pass

    try:
        proc = subprocess.run(
            [
                "ffmpeg", "-nostdin", "-hide_banner", "-i", str(audio_path),
                "-vn", "-af", "ebur128=peak=true", "-f", "null", "-",
            ],
            capture_output=True,
            text=True,
            timeout=90,
        )
        text = proc.stderr or ""
        m_i = re.findall(r"^\s*I:\s*(-?\d+(?:\.\d+)?)\s*LUFS", text, flags=re.M)
        m_tp = re.findall(r"^\s*Peak:\s*(-?\d+(?:\.\d+)?)\s*dBFS", text, flags=re.M)
        if m_i:
            lufs = round(float(m_i[-1]), 1)
        if m_tp:
            true_peak = round(float(m_tp[-1]), 1)
    except Exception:
        pass
    return duration, lufs, true_peak


def _format_lrc_time(sec: float) -> str:
    sec = max(0.0, float(sec))
    mins = int(sec // 60)
    rem = sec - mins * 60
    return f"[{mins:02d}:{rem:05.2f}]"


def _format_srt_time(sec: float) -> str:
    sec = max(0.0, float(sec))
    hrs = int(sec // 3600)
    mins = int((sec % 3600) // 60)
    secs = int(sec % 60)
    ms = int(round((sec - int(sec)) * 1000))
    if ms >= 1000:
        ms = 999
    return f"{hrs:02d}:{mins:02d}:{secs:02d},{ms:03d}"


def _format_ass_time(sec: float) -> str:
    sec = max(0.0, float(sec))
    hrs = int(sec // 3600)
    mins = int((sec % 3600) // 60)
    secs = int(sec % 60)
    cs = int(round((sec - int(sec)) * 100))
    if cs >= 100:
        cs = 99
    return f"{hrs}:{mins:02d}:{secs:02d}.{cs:02d}"


def _hex_to_ass_bgr(hex_color: str, alpha: str = "00") -> str:
    cleaned = re.sub(r"[^0-9A-Fa-f]", "", hex_color or "")
    if len(cleaned) != 6:
        cleaned = "38BDF8"
    r, g, b = cleaned[0:2], cleaned[2:4], cleaned[4:6]
    return f"&H{alpha}{b}{g}{r}".upper()


def _escape_ass(text: str) -> str:
    return (
        (text or "")
        .replace("\\", r"\\")
        .replace("{", r"\{")
        .replace("}", r"\}")
        .replace("\r\n", r"\N")
        .replace("\n", r"\N")
    )


def _export_lrc(lines: List[Dict[str, Any]], title: str, artist: str) -> str:
    out = []
    if artist:
        out.append(f"[ar:{artist}]")
    if title:
        out.append(f"[ti:{title}]")
    for ln in lines:
        txt = str(ln.get("text") or "").strip()
        if not txt:
            continue
        out.append(f"{_format_lrc_time(float(ln.get('time', 0)))} {txt}")
    return "\n".join(out) + "\n"


def _export_srt(lines: List[Dict[str, Any]]) -> str:
    blocks = []
    idx = 1
    for ln in lines:
        txt = str(ln.get("text") or "").strip()
        if not txt:
            continue
        t0 = float(ln.get("time", 0))
        t1 = max(t0 + 0.5, float(ln.get("end", t0 + 3.5)))
        blocks.append(f"{idx}\n{_format_srt_time(t0)} --> {_format_srt_time(t1)}\n{txt}\n")
        idx += 1
    return "\n".join(blocks)


def _build_ass_subtitles(
    lines: List[Dict[str, Any]],
    width: int,
    height: int,
    title: str,
    artist: str,
    accent_hex: str,
    font_scale: str,
    clip_start: float,
    clip_duration: float,
    show_next_line: bool,
    has_cover_box: bool,
) -> str:
    is_vertical = height > width
    base_size = 56 if is_vertical else (52 if width >= 1200 else 44)
    if font_scale == "small":
        base_size = int(base_size * 0.82)
    elif font_scale == "large":
        base_size = int(base_size * 1.18)

    next_size = max(24, int(base_size * 0.64))
    title_size = 42 if is_vertical else 34
    artist_size = 28 if is_vertical else 24

    primary_col = _hex_to_ass_bgr(accent_hex, "00")
    white_col = "&H00FFFFFF"
    dim_col = "&H66E2E8F0"
    outline_col = "&H00080C18"
    back_col = "&H88000000"

    margin_v_main = int(height * (0.28 if is_vertical else (0.19 if has_cover_box else 0.36)))
    margin_v_next = max(30, margin_v_main - int(base_size * 1.45))
    margin_lr = int(width * 0.08)

    header = f"""[Script Info]
ScriptType: v4.00+
PlayResX: {width}
PlayResY: {height}
WrapStyle: 0
ScaledBorderAndShadow: yes

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: LyricMain,DejaVu Sans,{base_size},{white_col},{primary_col},{outline_col},{back_col},1,0,0,0,100,100,0,0,1,3,2,2,{margin_lr},{margin_lr},{margin_v_main},1
Style: LyricNext,DejaVu Sans,{next_size},{dim_col},{dim_col},{outline_col},{back_col},0,0,0,0,100,100,0,0,1,2,1,2,{margin_lr},{margin_lr},{margin_v_next},1
Style: SongTitle,DejaVu Sans,{title_size},{white_col},{white_col},{outline_col},{back_col},1,0,0,0,100,100,0,0,1,2,2,8,{margin_lr},{margin_lr},42,1
Style: SongArtist,DejaVu Sans,{artist_size},{primary_col},{primary_col},{outline_col},{back_col},0,0,0,0,100,100,0,0,1,2,1,8,{margin_lr},{margin_lr},{42 + title_size + 10},1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
    events: List[str] = []
    end_str = _format_ass_time(max(1.0, clip_duration))
    if title:
        events.append(f"Dialogue: 0,0:00:00.00,{end_str},SongTitle,,0,0,0,,{_escape_ass(title)}")
    if artist:
        events.append(f"Dialogue: 0,0:00:00.00,{end_str},SongArtist,,0,0,0,,{_escape_ass(artist)}")

    filtered: List[Dict[str, Any]] = []
    for ln in lines:
        txt = str(ln.get("text") or "").strip()
        if not txt:
            continue
        t0 = float(ln.get("time", 0.0)) - clip_start
        t1 = float(ln.get("end", float(ln.get("time", 0.0)) + 3.5)) - clip_start
        if t1 <= 0 or t0 >= clip_duration:
            continue
        filtered.append({
            "time": max(0.0, t0),
            "end": min(clip_duration, max(max(0.0, t0) + 0.4, t1)),
            "text": txt,
        })

    for idx, ln in enumerate(filtered):
        s0 = _format_ass_time(ln["time"])
        s1 = _format_ass_time(ln["end"])
        events.append(
            f"Dialogue: 2,{s0},{s1},LyricMain,,0,0,0,,{{\\fad(160,160)}}{_escape_ass(ln['text'])}"
        )
        if show_next_line and idx + 1 < len(filtered):
            nxt = filtered[idx + 1]
            events.append(
                f"Dialogue: 1,{s0},{s1},LyricNext,,0,0,0,,{{\\fad(160,160)}}{_escape_ass(nxt['text'])}"
            )

    return header + "\n".join(events) + "\n"


def _run_separate_job(job: Dict[str, Any]) -> None:
    folder = Path(job["folder"])
    src = Path(job["src"])
    mode = str(job.get("mode") or "ai")
    inst = folder / "instrumental.m4a"
    voc = folder / "vocals.m4a"
    status_file = folder / "stems_status.json"
    started = int(time.time())

    def report(pct: int, stage: str, eta: Optional[int] = None, state: str = "processing", msg: str = "") -> None:
        _write_json(status_file, {
            "status": state,
            "mode": mode,
            "progress": max(0, min(100, int(pct))),
            "stage": stage,
            "message": msg or stage,
            "started_at": started,
            "eta_seconds": eta,
            "updated_at": int(time.time()),
        })

    try:
        report(5, f"Starte Trennung ({kp.ENGINES.get(mode, mode)}) …")
        if mode == "light":
            report(25, "FFmpeg trennt Instrumental & Gesang …", 15)
            kp._separate_stems_light(src, inst, voc)
        else:
            kp._separate_stems_ai(
                src, inst, voc, folder, mode=mode,
                on_progress=lambda pct, stg, eta=None: report(pct, stg, eta),
            )
        report(100, "Fertig", 0, state="ready", msg=f"Instrumental & Gesang erfolgreich getrennt ({kp.ENGINES.get(mode, mode)}).")
    except Exception as exc:
        logger.exception("Artist Music Studio stem separation failed")
        report(0, "Fehler", None, state="error", msg=str(exc))


def _run_lyrics_job(job: Dict[str, Any]) -> None:
    folder = Path(job["folder"])
    src = Path(job["src"])
    title = str(job.get("title") or "")
    artist = str(job.get("artist") or "")
    engine = str(job.get("engine") or "whisper")
    status_file = folder / "lyrics_status.json"
    started = int(time.time())

    def report(pct: int, stage: str, state: str = "processing", msg: str = "") -> None:
        _write_json(status_file, {
            "status": state,
            "engine": engine,
            "progress": max(0, min(100, int(pct))),
            "stage": stage,
            "message": msg or stage,
            "started_at": started,
            "updated_at": int(time.time()),
        })

    try:
        voc = folder / "vocals.m4a"
        audio_target = voc if voc.is_file() else src
        if engine == "lrclib":
            report(30, "Suche synchronisierte Lyrics (LRCLIB) …")
            lines = kp.fetch_lrclib_lyrics(title, artist)
            if not lines:
                raise RuntimeError("Bei LRCLIB wurden keine passenden synchronisierten Lyrics gefunden. Nutze KI (Whisper) oder den Tap-Sync-Editor.")
        else:
            report(25, "KI (Whisper) erkennt Gesang & Zeitstempel …")
            lines = kp._transcribe_lyrics_ai(audio_target)
            if not lines:
                raise RuntimeError("Whisper konnte keinen Gesangstext erkennen. Tipp: Erst Gesang trennen oder Text im Tap-Sync-Editor einfügen.")
        _write_json(folder / "lyrics.json", lines)
        report(100, "Fertig", state="ready", msg=f"{len(lines)} synchronisierte Zeilen erkannt ({engine}).")
    except Exception as exc:
        logger.exception("Artist Music Studio lyrics job failed")
        report(0, "Fehler", state="error", msg=str(exc))


def _run_render_job(job: Dict[str, Any]) -> None:
    folder = Path(job["folder"])
    render_id = str(job["render_id"])
    renders_dir = folder / "renders"
    renders_dir.mkdir(parents=True, exist_ok=True)
    status_file = folder / "render_status.json"
    work_dir = renders_dir / f"_work_{render_id}"
    work_dir.mkdir(parents=True, exist_ok=True)
    started = int(time.time())

    def report(pct: int, stage: str, state: str = "processing", msg: str = "") -> None:
        _write_json(status_file, {
            "render_id": render_id,
            "status": state,
            "progress": max(0, min(100, int(pct))),
            "stage": stage,
            "message": msg or stage,
            "started_at": started,
            "updated_at": int(time.time()),
        })

    try:
        audio_mode = str(job.get("audio_mode") or "original")
        aspect = str(job.get("aspect") or "16:9")
        theme = str(job.get("theme") or "cover_blur")
        accent = str(job.get("accent") or "#38bdf8")
        font_scale = str(job.get("font_scale") or "medium")
        show_visualizer = bool(job.get("visualizer", True))
        show_next_line = bool(job.get("show_next_line", True))
        clip_start = max(0.0, float(job.get("clip_start") or 0.0))
        clip_end = float(job.get("clip_end") or 0.0)
        title = str(job.get("title") or "Lyric Video")
        artist = str(job.get("artist") or "")

        if audio_mode == "instrumental":
            audio_path = folder / "instrumental.m4a"
        elif audio_mode == "vocals":
            audio_path = folder / "vocals.m4a"
        else:
            audio_path = Path(job["src"])

        if not audio_path.is_file():
            raise RuntimeError("Gewählte Audiospur ist nicht vorhanden. Bitte zuerst Instrumental & Gesang trennen.")

        total_dur, _, _ = _probe_duration_and_lufs(audio_path)
        if total_dur <= 0:
            total_dur = max(10.0, float(job.get("duration_sec") or 180.0))
        if clip_end <= clip_start or clip_end > total_dur:
            clip_end = total_dur
        clip_dur = max(2.0, round(clip_end - clip_start, 2))

        dims = {
            "16:9": (1280, 720),
            "9:16": (720, 1280),
            "1:1": (1080, 1080),
        }
        w, h = dims.get(aspect, (1280, 720))
        cover_path = Path(job["cover"]) if job.get("cover") and Path(job["cover"]).is_file() else None
        use_cover = cover_path is not None and theme == "cover_blur"

        report(15, "Erzeuge Lyric-Untertitel (ASS) …")
        lines = _read_json(folder / "lyrics.json", [])
        ass_text = _build_ass_subtitles(
            lines=lines,
            width=w,
            height=h,
            title=title,
            artist=artist,
            accent_hex=accent,
            font_scale=font_scale,
            clip_start=clip_start,
            clip_duration=clip_dur,
            show_next_line=show_next_line,
            has_cover_box=use_cover,
        )
        (work_dir / "lyrics.ass").write_text(ass_text, encoding="utf-8")

        report(25, "Rendere Lyric-Video mit FFmpeg …")
        out_mp4 = renders_dir / f"{render_id}.mp4"
        bg_hex = {
            "neon": "0x0b1026",
            "sunset": "0x240b24",
            "minimal": "0x0f172a",
        }.get(theme, "0x0b1120")
        wave_hex = "0x" + re.sub(r"[^0-9A-Fa-f]", "", accent).ljust(6, "F")[:6]

        cmd: List[str] = ["ffmpeg", "-y", "-nostdin", "-hide_banner", "-loglevel", "error"]
        audio_input_idx = 0

        if use_cover and cover_path is not None:
            cmd += ["-loop", "1", "-t", f"{clip_dur:.2f}", "-i", str(cover_path)]
            audio_input_idx = 1
        else:
            cmd += ["-f", "lavfi", "-i", f"color=c={bg_hex}:s={w}x{h}:r=25:d={clip_dur:.2f}"]
            audio_input_idx = 1

        if clip_start > 0:
            cmd += ["-ss", f"{clip_start:.2f}"]
        cmd += ["-t", f"{clip_dur:.2f}", "-i", str(audio_path)]

        filters: List[str] = []
        if use_cover:
            art_size = int(min(w, h) * (0.42 if h > w else 0.40))
            art_y = int(h * (0.16 if h > w else 0.17))
            filters.append(
                f"[0:v]scale={w}:{h}:force_original_aspect_ratio=increase,crop={w}:{h},"
                f"boxblur=24:4,eq=brightness=-0.18:saturation=1.15[bg]"
            )
            filters.append(
                f"[0:v]scale={art_size}:{art_size}:force_original_aspect_ratio=increase,"
                f"crop={art_size}:{art_size}[art]"
            )
            filters.append(f"[bg][art]overlay=(W-w)/2:{art_y}[base]")
            cur = "[base]"
        else:
            cur = "[0:v]"

        if show_visualizer:
            wave_h = 90 if h > w else 72
            wave_w = int(w * 0.84)
            wave_y = h - wave_h - 24
            filters.append(
                f"[{audio_input_idx}:a]showwaves=s={wave_w}x{wave_h}:mode=cline:rate=25:colors={wave_hex}@0.85,"
                f"format=rgba[wave]"
            )
            filters.append(f"{cur}[wave]overlay=(W-w)/2:{wave_y}[vis]")
            cur = "[vis]"

        filters.append(f"{cur}ass=lyrics.ass,format=yuv420p[vout]")

        cmd += [
            "-filter_complex", ";".join(filters),
            "-map", "[vout]",
            "-map", f"{audio_input_idx}:a",
            "-c:v", "libx264",
            "-preset", "veryfast",
            "-crf", "22",
            "-r", "25",
            "-c:a", "aac",
            "-b:a", "192k",
            "-movflags", "+faststart",
            "-shortest",
            str(out_mp4),
        ]

        proc = subprocess.run(cmd, cwd=str(work_dir), capture_output=True, text=True, timeout=1800)
        if proc.returncode != 0 or not out_mp4.is_file():
            err = (proc.stderr or "").strip()[-400:]
            raise RuntimeError(f"FFmpeg-Rendering fehlgeschlagen: {err or 'Unbekannter Fehler'}")

        meta = {
            "id": render_id,
            "title": title,
            "artist": artist,
            "aspect": aspect,
            "audio_mode": audio_mode,
            "theme": theme,
            "duration": clip_dur,
            "size_bytes": out_mp4.stat().st_size,
            "created_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "published_video_id": "",
        }
        _write_json(renders_dir / f"{render_id}.json", meta)
        report(100, "Fertig", state="ready", msg=f"Lyric-Video ({aspect}) erfolgreich erstellt!")
    except Exception as exc:
        logger.exception("Artist Music Studio render failed")
        report(0, "Fehler", state="error", msg=str(exc))
    finally:
        shutil.rmtree(work_dir, ignore_errors=True)


def _studio_worker_loop() -> None:
    while True:
        job = _STUDIO_QUEUE.get()
        job_key = str(job.get("job_key") or "")
        try:
            kind = job.get("kind")
            if kind == "separate":
                _run_separate_job(job)
            elif kind == "lyrics":
                _run_lyrics_job(job)
            elif kind == "render":
                _run_render_job(job)
        finally:
            _ACTIVE_JOBS.discard(job_key)
            _STUDIO_QUEUE.task_done()


def _enqueue_job(job: Dict[str, Any]) -> bool:
    global _STUDIO_WORKER_STARTED
    job_key = str(job.get("job_key") or "")
    with _STUDIO_WORKER_LOCK:
        if job_key in _ACTIVE_JOBS:
            return False
        _ACTIVE_JOBS.add(job_key)
        if not _STUDIO_WORKER_STARTED:
            threading.Thread(target=_studio_worker_loop, daemon=True, name="artist-music-studio").start()
            _STUDIO_WORKER_STARTED = True
    _STUDIO_QUEUE.put(job)
    return True


def install_artist_music_studio(
    app,
    database,
    current,
    active_channel,
    require_channel_role,
    page,
    PREFIX: str,
    data_dir_fn,
    generate_thumbnails,
):
    """Install Artist Music Studio routes in SAL Video."""

    def _studio_actor(request: Request):
        user = current(request)
        if not user:
            raise HTTPException(401, "Bitte anmelden.")
        channel = active_channel(request, user)
        require_channel_role(channel, {"owner", "admin", "manager", "uploader"})
        return user, channel

    def _get_project(db, channel_id: int, project_id: str) -> Dict[str, Any]:
        pid = _safe_id(project_id)
        row = db.execute(
            "SELECT * FROM artist_music_projects WHERE id=? AND channel_id=?",
            (pid, channel_id),
        ).fetchone()
        if not row:
            raise HTTPException(404, "Musikprojekt nicht gefunden.")
        return dict(row)

    def _project_payload(data_dir: Path, row: Dict[str, Any]) -> Dict[str, Any]:
        folder = _project_dir(data_dir, row["id"])
        inst = folder / "instrumental.m4a"
        voc = folder / "vocals.m4a"
        lyrics = _read_json(folder / "lyrics.json", [])
        stems_status = _read_json(folder / "stems_status.json", {"status": "ready" if (inst.is_file() and voc.is_file()) else "none"})
        lyrics_status = _read_json(folder / "lyrics_status.json", {"status": "ready" if lyrics else "none"})
        render_status = _read_json(folder / "render_status.json", {"status": "none"})

        renders: List[Dict[str, Any]] = []
        rdir = folder / "renders"
        if rdir.is_dir():
            for mf in sorted(rdir.glob("*.json"), key=lambda p: p.stat().st_mtime, reverse=True):
                meta = _read_json(mf, None)
                if isinstance(meta, dict) and (rdir / f"{meta.get('id')}.mp4").is_file():
                    renders.append(meta)

        lufs = row.get("lufs")
        lufs_hint = ""
        if isinstance(lufs, (int, float)):
            if -16.0 <= lufs <= -12.0:
                lufs_hint = "Optimal für Streaming (-14 LUFS Ziel)"
            elif lufs > -12.0:
                lufs_hint = "Sehr laut – Streaming-Dienste regeln leicht herunter"
            else:
                lufs_hint = "Etwas leise – ggf. im Mastering leicht anheben"

        return {
            **row,
            "has_cover": bool(row.get("cover_filename") and (folder / row["cover_filename"]).is_file()),
            "has_stems": inst.is_file() and voc.is_file(),
            "lyrics_count": len(lyrics) if isinstance(lyrics, list) else 0,
            "lyrics": lyrics if isinstance(lyrics, list) else [],
            "stems_status": stems_status,
            "lyrics_status": lyrics_status,
            "render_status": render_status,
            "renders": renders,
            "lufs_hint": lufs_hint,
        }

    @app.get("/studio/music-studio/app.js")
    def artist_music_studio_js():
        return FileResponse(
            Path(__file__).with_name("artist_music_studio.js"),
            media_type="application/javascript",
            headers={"Cache-Control": "no-cache"},
        )

    @app.get("/studio/music-studio")
    def artist_music_studio_page(request: Request):
        user, channel = _studio_actor(request)
        body = f'''
        <section class="studio-intro" style="margin-bottom:18px">
          <div>
            <span class="studio-kicker">ARTIST MUSIC STUDIO</span>
            <h2>🎹 {escape(channel["title"])} – Lyric-Video &amp; Stem-Studio</h2>
            <p>Trenne Instrumental &amp; Gesang per KI, synchronisiere Songtexte im Takt oder per Whisper, prüfe deine Lautheit (LUFS) und rendere fertige 16:9-Musikvideos, Karaoke-Versionen oder 9:16-Shorts direkt für deinen Kanal.</p>
          </div>
          <div class="studio-intro-actions">
            <a class="button" href="{PREFIX}/studio?tab=music">← Zurück zu Musik-Releases</a>
            <a class="button" href="{PREFIX}/studio">Studio-Übersicht</a>
          </div>
        </section>
        <div id="artist-music-studio-root" data-prefix="{escape(PREFIX, quote=True)}" data-channel-title="{escape(channel['title'], quote=True)}"></div>
        <script src="{PREFIX}/studio/music-studio/app.js" defer></script>
        '''
        return page("Artist Music Studio", body, user["username"])

    @app.get("/studio/music-studio/api/projects")
    def api_list_projects(request: Request):
        _, channel = _studio_actor(request)
        data_dir = Path(data_dir_fn())
        with database() as db:
            rows = db.execute(
                "SELECT * FROM artist_music_projects WHERE channel_id=? ORDER BY updated_at DESC",
                (channel["id"],),
            ).fetchall()
            videos = db.execute(
                "SELECT id, title, filename FROM videos WHERE channel_id=? AND filename != '' ORDER BY created_at DESC LIMIT 60",
                (channel["id"],),
            ).fetchall()
        projects = [_project_payload(data_dir, dict(r)) for r in rows]
        caps = kp.ai_capabilities()
        return JSONResponse({
            "projects": projects,
            "channel_videos": [dict(v) for v in videos],
            "capabilities": caps,
            "engines": kp.ENGINES,
        })

    @app.post("/studio/music-studio/api/projects")
    async def api_create_project(
        request: Request,
        title: str = Form(...),
        artist_name: str = Form(""),
        album: str = Form(""),
        source_video_id: str = Form(""),
        audio: Optional[UploadFile] = File(None),
        cover: Optional[UploadFile] = File(None),
    ):
        _, channel = _studio_actor(request)
        clean_title = (title or "").strip()[:180]
        if not clean_title:
            raise HTTPException(422, "Bitte einen Songtitel eingeben.")
        clean_artist = (artist_name or channel["title"] or "").strip()[:140]
        clean_album = (album or "").strip()[:140]

        data_dir = Path(data_dir_fn())
        pid = secrets.token_hex(6)
        folder = _project_dir(data_dir, pid)
        folder.mkdir(parents=True, exist_ok=True)

        audio_filename = ""
        try:
            if source_video_id.strip():
                with database() as db:
                    vrow = db.execute(
                        "SELECT filename FROM videos WHERE id=? AND channel_id=?",
                        (source_video_id.strip(), channel["id"]),
                    ).fetchone()
                if not vrow or not vrow["filename"]:
                    raise HTTPException(404, "Quellvideo wurde nicht gefunden.")
                src_video = data_dir / "videos" / vrow["filename"]
                if not src_video.is_file():
                    raise HTTPException(404, "Videodatei liegt nicht lokal vor.")
                ext = src_video.suffix.lower() if src_video.suffix.lower() in _AUDIO_EXTS else ".mp4"
                audio_filename = f"source{ext}"
                shutil.copy2(src_video, folder / audio_filename)
            elif audio is not None and audio.filename:
                ext = Path(audio.filename).suffix.lower()
                if ext not in _AUDIO_EXTS:
                    raise HTTPException(422, "Bitte eine Audiodatei (MP3, WAV, FLAC, M4A, OGG, MP4) auswählen.")
                audio_filename = f"source{ext}"
                dest = folder / audio_filename
                written = 0
                with dest.open("wb") as out:
                    while True:
                        chunk = await audio.read(1024 * 1024)
                        if not chunk:
                            break
                        written += len(chunk)
                        if written > 250 * 1024 * 1024:
                            raise HTTPException(413, "Datei ist zu groß (maximal 250 MB).")
                        out.write(chunk)
            else:
                raise HTTPException(422, "Bitte eine Audiodatei hochladen oder ein Kanalvideo auswählen.")

            cover_filename = ""
            if cover is not None and cover.filename:
                cext = Path(cover.filename).suffix.lower()
                if cext not in _IMAGE_EXTS:
                    raise HTTPException(422, "Cover muss JPG, PNG oder WebP sein.")
                cover_filename = f"cover{cext}"
                cdata = await cover.read(15 * 1024 * 1024 + 1)
                if len(cdata) > 15 * 1024 * 1024:
                    raise HTTPException(413, "Cover-Bild ist zu groß (max. 15 MB).")
                (folder / cover_filename).write_bytes(cdata)

            duration, lufs, true_peak = _probe_duration_and_lufs(folder / audio_filename)
            now = datetime.now(timezone.utc).isoformat(timespec="seconds")
            with database() as db:
                db.execute(
                    """
                    INSERT INTO artist_music_projects
                        (id, channel_id, title, artist_name, album, audio_filename, cover_filename, duration_sec, lufs, true_peak, created_at, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (pid, channel["id"], clean_title, clean_artist, clean_album, audio_filename, cover_filename, duration, lufs, true_peak, now, now),
                )
                row = dict(db.execute("SELECT * FROM artist_music_projects WHERE id=?", (pid,)).fetchone())
            return JSONResponse({"ok": True, "project": _project_payload(data_dir, row)}, status_code=201)
        except Exception:
            shutil.rmtree(folder, ignore_errors=True)
            raise

    @app.get("/studio/music-studio/api/projects/{project_id}")
    def api_get_project(project_id: str, request: Request):
        _, channel = _studio_actor(request)
        data_dir = Path(data_dir_fn())
        with database() as db:
            row = _get_project(db, channel["id"], project_id)
        return JSONResponse({"project": _project_payload(data_dir, row)})

    @app.post("/studio/music-studio/api/projects/{project_id}/cover")
    async def api_update_cover(project_id: str, request: Request, cover: UploadFile = File(...)):
        _, channel = _studio_actor(request)
        data_dir = Path(data_dir_fn())
        with database() as db:
            row = _get_project(db, channel["id"], project_id)
        cext = Path(cover.filename or "").suffix.lower()
        if cext not in _IMAGE_EXTS:
            raise HTTPException(422, "Cover muss JPG, PNG oder WebP sein.")
        cdata = await cover.read(15 * 1024 * 1024 + 1)
        if len(cdata) > 15 * 1024 * 1024:
            raise HTTPException(413, "Cover ist zu groß (max. 15 MB).")
        folder = _project_dir(data_dir, row["id"])
        cover_filename = f"cover{cext}"
        (folder / cover_filename).write_bytes(cdata)
        now = datetime.now(timezone.utc).isoformat(timespec="seconds")
        with database() as db:
            db.execute("UPDATE artist_music_projects SET cover_filename=?, updated_at=? WHERE id=?", (cover_filename, now, row["id"]))
        return JSONResponse({"ok": True})

    @app.delete("/studio/music-studio/api/projects/{project_id}")
    def api_delete_project(project_id: str, request: Request):
        _, channel = _studio_actor(request)
        data_dir = Path(data_dir_fn())
        with database() as db:
            row = _get_project(db, channel["id"], project_id)
            db.execute("DELETE FROM artist_music_projects WHERE id=? AND channel_id=?", (row["id"], channel["id"]))
        shutil.rmtree(_project_dir(data_dir, row["id"]), ignore_errors=True)
        return JSONResponse({"ok": True})

    @app.post("/studio/music-studio/api/projects/{project_id}/separate")
    def api_separate_stems(project_id: str, request: Request, mode: str = Form("ai")):
        _, channel = _studio_actor(request)
        if mode not in kp.ENGINES:
            mode = "ai"
        data_dir = Path(data_dir_fn())
        with database() as db:
            row = _get_project(db, channel["id"], project_id)
        folder = _project_dir(data_dir, row["id"])
        src = folder / row["audio_filename"]
        if not src.is_file():
            raise HTTPException(404, "Audiodatei fehlt.")
        _write_json(folder / "stems_status.json", {
            "status": "queued",
            "mode": mode,
            "progress": 2,
            "stage": "In Warteschlange …",
            "message": "Stem-Trennung wurde gestartet …",
            "started_at": int(time.time()),
            "updated_at": int(time.time()),
        })
        queued = _enqueue_job({
            "kind": "separate",
            "job_key": f"sep:{row['id']}",
            "folder": str(folder),
            "src": str(src),
            "mode": mode,
        })
        return JSONResponse({"ok": True, "queued": queued})

    @app.post("/studio/music-studio/api/projects/{project_id}/lyrics")
    async def api_save_lyrics(project_id: str, request: Request):
        _, channel = _studio_actor(request)
        data_dir = Path(data_dir_fn())
        with database() as db:
            row = _get_project(db, channel["id"], project_id)
        payload = await request.json()
        lines: List[Dict[str, Any]] = []
        if isinstance(payload.get("lines"), list):
            for item in payload["lines"]:
                if not isinstance(item, dict):
                    continue
                txt = str(item.get("text") or "").strip()[:300]
                if not txt:
                    continue
                t0 = round(max(0.0, float(item.get("time", 0.0))), 2)
                t1 = round(max(t0 + 0.5, float(item.get("end", t0 + 3.5))), 2)
                lines.append({"time": t0, "end": t1, "text": txt})
            lines.sort(key=lambda x: x["time"])
        elif isinstance(payload.get("lrc"), str):
            raw = payload["lrc"]
            lines = kp.parse_lrc(raw)
            if not lines and raw.strip():
                raw_lines = [ln.strip() for ln in raw.splitlines() if ln.strip()]
                lines = [{"time": round(i * 4.0, 2), "end": round((i + 1) * 4.0, 2), "text": ln} for i, ln in enumerate(raw_lines)]
        folder = _project_dir(data_dir, row["id"])
        _write_json(folder / "lyrics.json", lines)
        _write_json(folder / "lyrics_status.json", {
            "status": "ready",
            "engine": "manual",
            "progress": 100,
            "stage": "Gespeichert",
            "message": f"{len(lines)} Zeilen gespeichert.",
            "updated_at": int(time.time()),
        })
        return JSONResponse({"ok": True, "count": len(lines), "lyrics": lines})

    @app.post("/studio/music-studio/api/projects/{project_id}/lyrics/auto")
    def api_auto_lyrics(project_id: str, request: Request, engine: str = Form("whisper")):
        _, channel = _studio_actor(request)
        if engine not in ("whisper", "lrclib"):
            engine = "whisper"
        data_dir = Path(data_dir_fn())
        with database() as db:
            row = _get_project(db, channel["id"], project_id)
        folder = _project_dir(data_dir, row["id"])
        src = folder / row["audio_filename"]
        _write_json(folder / "lyrics_status.json", {
            "status": "queued",
            "engine": engine,
            "progress": 5,
            "stage": "In Warteschlange …",
            "message": "Lyrics-Erkennung gestartet …",
            "started_at": int(time.time()),
            "updated_at": int(time.time()),
        })
        _enqueue_job({
            "kind": "lyrics",
            "job_key": f"lyr:{row['id']}",
            "folder": str(folder),
            "src": str(src),
            "title": row["title"],
            "artist": row["artist_name"],
            "engine": engine,
        })
        return JSONResponse({"ok": True})

    @app.get("/studio/music-studio/api/projects/{project_id}/lyrics.lrc")
    def api_download_lrc(project_id: str, request: Request):
        _, channel = _studio_actor(request)
        data_dir = Path(data_dir_fn())
        with database() as db:
            row = _get_project(db, channel["id"], project_id)
        lines = _read_json(_project_dir(data_dir, row["id"]) / "lyrics.json", [])
        safe = re.sub(r"[^A-Za-z0-9._-]+", "_", row["title"])[:60] or "lyrics"
        return Response(
            content=_export_lrc(lines, row["title"], row["artist_name"]).encode("utf-8"),
            media_type="text/plain; charset=utf-8",
            headers={"Content-Disposition": f'attachment; filename="{safe}.lrc"'},
        )

    @app.get("/studio/music-studio/api/projects/{project_id}/lyrics.srt")
    def api_download_srt(project_id: str, request: Request):
        _, channel = _studio_actor(request)
        data_dir = Path(data_dir_fn())
        with database() as db:
            row = _get_project(db, channel["id"], project_id)
        lines = _read_json(_project_dir(data_dir, row["id"]) / "lyrics.json", [])
        safe = re.sub(r"[^A-Za-z0-9._-]+", "_", row["title"])[:60] or "lyrics"
        return Response(
            content=_export_srt(lines).encode("utf-8"),
            media_type="text/plain; charset=utf-8",
            headers={"Content-Disposition": f'attachment; filename="{safe}.srt"'},
        )

    @app.get("/studio/music-studio/api/projects/{project_id}/media/{kind}")
    def api_get_media(project_id: str, kind: str, request: Request, download: int = 0):
        _, channel = _studio_actor(request)
        data_dir = Path(data_dir_fn())
        with database() as db:
            row = _get_project(db, channel["id"], project_id)
        folder = _project_dir(data_dir, row["id"])
        safe = re.sub(r"[^A-Za-z0-9._-]+", "_", row["title"])[:60] or "track"
        if kind == "original":
            target = folder / row["audio_filename"]
            dl_name = f"{safe}{target.suffix}"
        elif kind == "instrumental":
            target = folder / "instrumental.m4a"
            dl_name = f"{safe}_Instrumental.m4a"
        elif kind == "vocals":
            target = folder / "vocals.m4a"
            dl_name = f"{safe}_Vocals.m4a"
        elif kind == "cover":
            if not row.get("cover_filename"):
                raise HTTPException(404)
            target = folder / row["cover_filename"]
            dl_name = target.name
        else:
            raise HTTPException(404)
        if not target.is_file():
            raise HTTPException(404, "Datei noch nicht vorhanden.")
        headers = {"Cache-Control": "private, max-age=60"}
        if download:
            headers["Content-Disposition"] = f'attachment; filename="{dl_name}"'
        return FileResponse(target, headers=headers)

    @app.post("/studio/music-studio/api/projects/{project_id}/render")
    async def api_render_video(project_id: str, request: Request):
        _, channel = _studio_actor(request)
        data_dir = Path(data_dir_fn())
        with database() as db:
            row = _get_project(db, channel["id"], project_id)
        body = await request.json()
        folder = _project_dir(data_dir, row["id"])
        render_id = secrets.token_hex(5)
        _write_json(folder / "render_status.json", {
            "render_id": render_id,
            "status": "queued",
            "progress": 5,
            "stage": "In Warteschlange …",
            "message": "Lyric-Video-Rendering gestartet …",
            "started_at": int(time.time()),
            "updated_at": int(time.time()),
        })
        _enqueue_job({
            "kind": "render",
            "job_key": f"rnd:{row['id']}",
            "render_id": render_id,
            "folder": str(folder),
            "src": str(folder / row["audio_filename"]),
            "cover": str(folder / row["cover_filename"]) if row.get("cover_filename") else "",
            "duration_sec": row.get("duration_sec") or 0,
            "title": str(body.get("title") or row["title"])[:160],
            "artist": str(body.get("artist") or row["artist_name"])[:140],
            "aspect": str(body.get("aspect") or "16:9"),
            "audio_mode": str(body.get("audio_mode") or "original"),
            "theme": str(body.get("theme") or "cover_blur"),
            "accent": str(body.get("accent") or "#38bdf8"),
            "font_scale": str(body.get("font_scale") or "medium"),
            "visualizer": bool(body.get("visualizer", True)),
            "show_next_line": bool(body.get("show_next_line", True)),
            "clip_start": float(body.get("clip_start") or 0.0),
            "clip_end": float(body.get("clip_end") or 0.0),
        })
        return JSONResponse({"ok": True, "render_id": render_id})

    @app.get("/studio/music-studio/api/projects/{project_id}/renders/{render_id}.mp4")
    def api_get_render(project_id: str, render_id: str, request: Request, download: int = 0):
        _, channel = _studio_actor(request)
        data_dir = Path(data_dir_fn())
        with database() as db:
            row = _get_project(db, channel["id"], project_id)
        rid = _safe_id(render_id)
        target = _project_dir(data_dir, row["id"]) / "renders" / f"{rid}.mp4"
        if not target.is_file():
            raise HTTPException(404, "Gerendertes Video nicht gefunden.")
        safe = re.sub(r"[^A-Za-z0-9._-]+", "_", row["title"])[:60] or "lyric-video"
        headers = {"Cache-Control": "private, max-age=60"}
        if download:
            headers["Content-Disposition"] = f'attachment; filename="{safe}_{rid}.mp4"'
        return FileResponse(target, media_type="video/mp4", headers=headers)

    @app.post("/studio/music-studio/api/projects/{project_id}/renders/{render_id}/publish")
    async def api_publish_render(project_id: str, render_id: str, request: Request):
        _, channel = _studio_actor(request)
        data_dir = Path(data_dir_fn())
        with database() as db:
            row = _get_project(db, channel["id"], project_id)
        rid = _safe_id(render_id)
        rdir = _project_dir(data_dir, row["id"]) / "renders"
        src_mp4 = rdir / f"{rid}.mp4"
        meta_path = rdir / f"{rid}.json"
        if not src_mp4.is_file():
            raise HTTPException(404, "Gerendertes Video nicht gefunden.")
        meta = _read_json(meta_path, {})
        body = await request.json() if request.headers.get("content-type", "").startswith("application/json") else {}

        visibility = "public" if str(body.get("visibility") or "private") == "public" else "private"
        is_short = 1 if meta.get("aspect") == "9:16" else 0
        suffix = " (Karaoke)" if meta.get("audio_mode") == "instrumental" else " (Lyric Video)"
        video_title = str(body.get("title") or (row["title"] + suffix)).strip()[:180]
        description = str(body.get("description") or f"Erstellt im SAL Artist Music Studio · {row['artist_name']} – {row['title']}").strip()[:4000]

        video_id = secrets.token_urlsafe(8).replace("-", "").replace("_", "")[:11]
        videos_dir = data_dir / "videos"
        videos_dir.mkdir(parents=True, exist_ok=True)
        dest_mp4 = videos_dir / f"{video_id}.mp4"
        shutil.copy2(src_mp4, dest_mp4)

        with database() as db:
            db.execute(
                """
                INSERT INTO videos(id, channel_id, filename, title, description, visibility, is_short, song_title, song_artist)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (video_id, channel["id"], dest_mp4.name, video_title, description, visibility, is_short, row["title"], row["artist_name"]),
            )

        try:
            generate_thumbnails(video_id, dest_mp4)
        except Exception as exc:
            logger.warning("Thumbnail generation failed for %s: %s", video_id, exc)

        meta["published_video_id"] = video_id
        _write_json(meta_path, meta)
        return JSONResponse({
            "ok": True,
            "video_id": video_id,
            "watch_url": f"{PREFIX}/watch/{video_id}",
            "is_short": bool(is_short),
        })
