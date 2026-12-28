"""SAL AI Video Studio – Central Safe FFmpeg Renderer, Encoder Detection & Post-Processing."""
from __future__ import annotations

import json
import logging
import re
import shutil
import subprocess
import tempfile
import time
from pathlib import Path
from typing import Callable

from .. import db
from . import resources, storage

log = logging.getLogger("sal-ai.video.renderer")

RESOLUTION_MAP = {
    "480p": (854, 480),
    "720p": (1280, 720),
    "1080p": (1920, 1080),
    "1440p": (2560, 1440),
    "4k": (3840, 2160),
}
ALLOWED_FPS = {24, 25, 30, 60}
ALLOWED_FORMATS = {"mp4", "webm"}
ALLOWED_CODECS = {"auto", "h264", "h265", "vp9", "h264_nvenc", "hevc_nvenc"}


def find_ffmpeg() -> str | None:
    ff = shutil.which("ffmpeg")
    if ff:
        return ff
    for candidate in (db.DATA / "studio-runtime" / "ffmpeg-path", storage.video_runtime_dir() / "ffmpeg-path"):
        if candidate.is_file():
            p = candidate.read_text(encoding="utf-8").strip()
            if p and Path(p).is_file():
                return p
    return None


def detect_encoders() -> dict:
    """Prüft tatsächlich verfügbare Software- & NVIDIA-NVENC-Encoder in der installierten FFmpeg-Version."""
    ff = find_ffmpeg()
    gpu = resources._gpu_telemetry()
    avail = {
        "ffmpeg": ff or "",
        "libx264": False,
        "libx265": False,
        "libvpx-vp9": False,
        "h264_nvenc": False,
        "hevc_nvenc": False,
        "nvenc_ready": False,
    }
    if not ff:
        return avail
    try:
        res = subprocess.run([ff, "-hide_banner", "-encoders"], capture_output=True, timeout=8)
        txt = (res.stdout or b"").decode("utf-8", "replace")
        for enc in ("libx264", "libx265", "libvpx-vp9", "h264_nvenc", "hevc_nvenc"):
            avail[enc] = f" {enc} " in txt
        # NVENC nur freigeben wenn sowohl NVIDIA GPU als auch FFmpeg-NVENC vorhanden sind
        if not gpu.get("available"):
            avail["h264_nvenc"] = False
            avail["hevc_nvenc"] = False
        avail["nvenc_ready"] = bool(avail["h264_nvenc"] or avail["hevc_nvenc"])
    except Exception:
        pass
    return avail


def _resolve_video_encoder(fmt: str, codec: str, enc_info: dict) -> tuple[str, list[str]]:
    if fmt == "webm":
        if enc_info.get("libvpx-vp9"):
            return "libvpx-vp9", ["-b:v", "0", "-crf", "30", "-row-mt", "1"]
        return "libvpx", ["-b:v", "2M"]

    if codec == "h264_nvenc" and enc_info.get("h264_nvenc"):
        return "h264_nvenc", ["-preset", "p4", "-cq", "22"]
    if codec == "hevc_nvenc" and enc_info.get("hevc_nvenc"):
        return "hevc_nvenc", ["-preset", "p4", "-cq", "24"]
    if codec == "h265":
        if enc_info.get("hevc_nvenc"):
            return "hevc_nvenc", ["-preset", "p4", "-cq", "24"]
        if enc_info.get("libx265"):
            return "libx265", ["-preset", "medium", "-crf", "24"]
    if codec == "auto" and enc_info.get("h264_nvenc"):
        return "h264_nvenc", ["-preset", "p4", "-cq", "22"]
    return "libx264", ["-preset", "medium", "-crf", "20"]


def _resolve_clip_path(clip: dict, owner: str) -> Path | None:
    if clip.get("source") == "song" and clip.get("song_id"):
        song = db.one("SELECT file FROM songs WHERE id=? AND owner=? AND status='done'", (clip["song_id"], owner))
        if song and song.get("file"):
            p = db.songs_dir() / song["file"]
            return p if p.is_file() else None
    mid = clip.get("media_id")
    if mid:
        m = db.one("SELECT kind, file FROM video_media WHERE id=? AND owner=?", (mid, owner))
        if m and m.get("file"):
            base = storage.renders_dir() if m["kind"] == "render" else storage.media_dir()
            p = storage.safe_resolve_under(base, m["file"])
            return p if p.is_file() else None
    return None


def _run_ffmpeg_with_progress(
    cmd: list[str],
    total_duration: float,
    on_progress: Callable[[float, str, float | None], None] | None,
    cancel_flag: Callable[[], bool] | None,
) -> None:
    full_cmd = [cmd[0], "-y", "-progress", "pipe:1", "-nostats", *cmd[1:]]
    proc = subprocess.Popen(full_cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding="utf-8", errors="replace")
    started = time.monotonic()
    try:
        assert proc.stdout is not None
        for line in proc.stdout:
            if cancel_flag and cancel_flag():
                proc.terminate()
                try:
                    proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    proc.kill()
                raise RuntimeError("Rendering vom Benutzer abgebrochen.")
            if line.startswith("out_time_ms="):
                try:
                    us = int(line.split("=", 1)[1].strip())
                    cur_s = us / 1_000_000.0
                    pct = min(99.0, (cur_s / max(0.5, total_duration)) * 100.0)
                    elapsed = time.monotonic() - started
                    eta = ((elapsed / max(0.01, pct / 100.0)) - elapsed) if pct > 3.0 else None
                    if on_progress:
                        on_progress(pct, f"Rendere Video ({pct:.0f} %) …", eta)
                except ValueError:
                    pass
        rc = proc.wait()
        if rc != 0:
            err = (proc.stderr.read() if proc.stderr else "")[-380:]
            raise RuntimeError(f"FFmpeg-Fehler (rc={rc}): {err}")
    finally:
        if proc.poll() is None:
            proc.kill()


def render_timeline_project(
    project: dict,
    owner: str,
    options: dict,
    on_progress: Callable[[float, str, float | None], None] | None = None,
    cancel_flag: Callable[[], bool] | None = None,
) -> Path:
    """Rendert ein komplettes Mehrspur-Timeline- oder Musikvideo-Projekt mit Originaldateien über FFmpeg."""
    ff = find_ffmpeg()
    if not ff:
        raise RuntimeError("FFmpeg wurde nicht gefunden. Bitte FFmpeg installieren.")

    fmt = str(options.get("format") or "mp4").lower()
    if fmt not in ALLOWED_FORMATS:
        fmt = "mp4"
    codec = str(options.get("codec") or "auto").lower()
    if codec not in ALLOWED_CODECS:
        codec = "auto"
    res_key = str(options.get("resolution") or "720p").lower()
    base_w, base_h = RESOLUTION_MAP.get(res_key, (1280, 720))
    ar = project.get("aspect_ratio") or "16:9"
    if ar == "9:16":
        width, height = base_h, base_w
    elif ar == "1:1":
        side = min(base_w, base_h)
        width, height = side, side
    else:
        width, height = base_w, base_h
    width = (width // 2) * 2
    height = (height // 2) * 2

    fps = int(options.get("fps") or project.get("fps") or 24)
    if fps not in ALLOWED_FPS:
        fps = 24

    timeline = json.loads(project["timeline_json"]) if isinstance(project.get("timeline_json"), str) else (project.get("timeline") or {})
    tracks = timeline.get("tracks") or []

    visual_clips: list[dict] = []
    audio_clips: list[dict] = []
    text_clips: list[dict] = []

    for trk in tracks:
        if trk.get("muted"):
            continue
        t_type = trk.get("type")
        for c in trk.get("clips") or []:
            if t_type in ("video", "image"):
                p = _resolve_clip_path(c, owner)
                if p:
                    visual_clips.append({**c, "_path": p, "_type": t_type})
            elif t_type == "audio":
                p = _resolve_clip_path(c, owner)
                if p:
                    audio_clips.append({**c, "_path": p, "_trk_vol": float(trk.get("volume", 1.0))})
            elif t_type == "text" and (c.get("text") or "").strip():
                text_clips.append(c)

    # Falls Musikvideo-Projekt mit fertigen Szenen, aber noch leerer Timeline -> Szenen automatisch einhängen
    if not visual_clips and project.get("id"):
        done_scenes = db.query(
            "SELECT * FROM video_scenes WHERE project_id=? AND owner=? AND status='done' AND media_id IS NOT NULL ORDER BY idx ASC",
            (project["id"], owner),
        )
        for sc in done_scenes:
            p = _resolve_clip_path({"media_id": sc["media_id"]}, owner)
            if p:
                visual_clips.append({
                    "_path": p,
                    "_type": "video",
                    "start": float(sc["start_sec"]),
                    "duration": max(1.0, float(sc["end_sec"]) - float(sc["start_sec"])),
                    "trim_start": 0.0,
                    "speed": 1.0,
                })

    if not visual_clips and not audio_clips:
        raise RuntimeError("Die Timeline enthält noch keine Medien-Clips zum Rendern.")

    visual_clips.sort(key=lambda c: float(c.get("start", 0.0)))
    total_dur = max(
        [float(c.get("start", 0)) + float(c.get("duration", 5)) for c in (visual_clips + audio_clips)] + [5.0]
    )

    enc_info = detect_encoders()
    v_enc, v_enc_args = _resolve_video_encoder(fmt, codec, enc_info)
    a_enc = "libopus" if fmt == "webm" else "aac"

    work_dir = Path(tempfile.mkdtemp(prefix="sal-render-", dir=str(storage.temp_dir())))
    try:
        # 1. Jeden visuellen Clip sauber auf Zielauflösung, FPS, Trim, Speed & Farbkorrektur normalisieren (SSD-freundlich)
        seg_files: list[Path] = []
        if visual_clips:
            for i, c in enumerate(visual_clips):
                if on_progress:
                    on_progress(min(45.0, (i / max(1, len(visual_clips))) * 45.0), f"Bereite Clip {i + 1}/{len(visual_clips)} vor …", None)
                seg_out = work_dir / f"seg_{i:04d}.mp4"
                dur = max(0.5, float(c.get("duration") or 5.0))
                trim_s = max(0.0, float(c.get("trim_start") or 0.0))
                speed = max(0.25, min(4.0, float(c.get("speed") or 1.0)))
                br = max(-0.5, min(0.5, float(c.get("brightness") or 0.0)))
                ct = max(0.5, min(1.8, float(c.get("contrast") or 1.0)))
                sat = max(0.0, min(2.0, float(c.get("saturation") or 1.0)))

                vf_parts = [
                    f"scale={width}:{height}:force_original_aspect_ratio=decrease",
                    f"pad={width}:{height}:(ow-iw)/2:(oh-ih)/2:black",
                    f"fps={fps}",
                    f"eq=brightness={br:.2f}:contrast={ct:.2f}:saturation={sat:.2f}",
                    "format=yuv420p",
                ]
                if c["_type"] == "video" and abs(speed - 1.0) > 0.02:
                    vf_parts.insert(0, f"setpts={(1.0 / speed):.3f}*PTS")

                if c["_type"] == "image":
                    cmd = [
                        ff, "-y", "-loop", "1", "-t", f"{dur:.2f}", "-i", str(c["_path"]),
                        "-vf", ",".join(vf_parts),
                        "-c:v", "libx264", "-preset", "veryfast", "-crf", "18", "-an",
                        str(seg_out),
                    ]
                else:
                    cmd = [
                        ff, "-y", "-ss", f"{trim_s:.2f}", "-t", f"{dur:.2f}", "-i", str(c["_path"]),
                        "-vf", ",".join(vf_parts),
                        "-c:v", "libx264", "-preset", "veryfast", "-crf", "18", "-an",
                        str(seg_out),
                    ]
                subprocess.run(cmd, check=True, capture_output=True, timeout=300)
                seg_files.append(seg_out)
        else:
            # Nur Audio (z.B. Lyrics-/Visualizer-Fallback): schwarzer Hintergrund in Zielauflösung
            bg_out = work_dir / "seg_0000.mp4"
            subprocess.run(
                [
                    ff, "-y", "-f", "lavfi", "-i", f"color=c=#181226:s={width}x{height}:r={fps}:d={total_dur:.2f}",
                    "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", str(bg_out),
                ],
                check=True,
                capture_output=True,
                timeout=120,
            )
            seg_files.append(bg_out)

        concat_txt = work_dir / "concat.txt"
        concat_txt.write_text("\n".join(f"file '{p.as_posix()}'" for p in seg_files), encoding="utf-8")

        # 2. Finales Zusammenführen mit Audio + optionalen Text-Overlays/Untertiteln
        out_path = storage.renders_dir() / f"render_{int(time.time())}.{fmt}"
        cmd = [ff, "-f", "concat", "-safe", "0", "-i", str(concat_txt)]
        for ac in audio_clips:
            cmd.extend(["-i", str(ac["_path"])])

        filter_parts: list[str] = []
        v_map = "0:v"
        if text_clips:
            v_filters = []
            for tc in text_clips[:24]:
                safe_txt = re.sub(r"[':\\\[\];]", "", str(tc.get("text") or "")).strip()[:120]
                if not safe_txt:
                    continue
                t0 = max(0.0, float(tc.get("start") or 0.0))
                t1 = t0 + max(0.5, float(tc.get("duration") or 4.0))
                v_filters.append(
                    f"drawtext=text='{safe_txt}':fontcolor=white:fontsize={max(24, height // 18)}:"
                    f"borderw=2:bordercolor=black:x=(w-text_w)/2:y=h-h*0.14:enable='between(t,{t0:.2f},{t1:.2f})'"
                )
            if v_filters:
                filter_parts.append(f"[0:v]{','.join(v_filters)}[vout]")
                v_map = "[vout]"

        a_map = None
        if audio_clips:
            a_labels = []
            for idx, ac in enumerate(audio_clips, start=1):
                vol = max(0.0, min(2.0, float(ac.get("volume", 1.0)) * float(ac.get("_trk_vol", 1.0))))
                delay_ms = max(0, int(round(float(ac.get("start") or 0.0) * 1000.0)))
                lbl = f"a{idx}"
                filter_parts.append(f"[{idx}:a]volume={vol:.2f},adelay={delay_ms}|{delay_ms}[{lbl}]")
                a_labels.append(f"[{lbl}]")
            if len(a_labels) == 1:
                a_map = a_labels[0]
            else:
                filter_parts.append(f"{''.join(a_labels)}amix=inputs={len(a_labels)}:duration=longest,alimiter=limit=0.96[aout]")
                a_map = "[aout]"

        if filter_parts:
            cmd.extend(["-filter_complex", ";".join(filter_parts)])
        cmd.extend(["-map", v_map])
        if a_map:
            cmd.extend(["-map", a_map, "-c:a", a_enc, "-b:a", "192k", "-shortest"])
        else:
            cmd.append("-an")

        cmd.extend(["-c:v", v_enc, *v_enc_args, "-pix_fmt", "yuv420p"])
        if fmt == "mp4":
            cmd.extend(["-movflags", "+faststart"])
        cmd.append(str(out_path))

        _run_ffmpeg_with_progress(cmd, total_dur, on_progress, cancel_flag)
        return out_path
    finally:
        shutil.rmtree(work_dir, ignore_errors=True)


def postprocess_video_ffmpeg(
    src_path: Path,
    dst_path: Path,
    *,
    target_height: int | None = None,
    target_fps: int | None = None,
    denoise: bool = False,
    sharpen: bool = False,
    on_progress: Callable[[float, str, float | None], None] | None = None,
    cancel_flag: Callable[[], bool] | None = None,
) -> Path:
    """Modulare Video-Nachbearbeitung (Upscaling auf 720p/1080p/4K, 60-FPS-Interpolation, Denoise, Schärfe)."""
    ff = find_ffmpeg()
    if not ff:
        raise RuntimeError("FFmpeg wurde nicht gefunden.")
    probe = storage.probe_media_ffmpeg(src_path)
    vf = []
    if target_height and target_height in (720, 1080, 1440, 2160):
        vf.append(f"scale=-2:{target_height}:flags=lanczos")
    if denoise:
        vf.append("hqdn3d=1.5:1.5:6:6")
    if sharpen:
        vf.append("unsharp=5:5:0.8:5:5:0.0")
    if target_fps and target_fps in (30, 60):
        vf.append(f"minterpolate=fps={target_fps}:mi_mode=mci:mc_mode=aobmc:vsbmc=1")
    vf.append("format=yuv420p")

    enc_info = detect_encoders()
    v_enc, v_args = _resolve_video_encoder("mp4", "auto", enc_info)
    cmd = [
        ff, "-i", str(src_path),
        "-vf", ",".join(vf),
        "-c:v", v_enc, *v_args,
        "-c:a", "copy", "-movflags", "+faststart",
        str(dst_path),
    ]
    _run_ffmpeg_with_progress(cmd, max(2.0, probe["duration"]), on_progress, cancel_flag)
    return dst_path
