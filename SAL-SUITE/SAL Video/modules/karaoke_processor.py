"""Ressourcenschonender Karaoke-Aufbereiter: Gesangstrennung (Ultra-Leicht FFmpeg + optional KI/ONNX) & synchrone Lyrics (LRCLIB + optional Whisper)."""
from __future__ import annotations

import importlib.util
import json
import logging
import os
import queue
import re
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

import httpx

logger = logging.getLogger(__name__)

_JOB_QUEUE: "queue.Queue[Dict[str, Any]]" = queue.Queue()
_WORKER_LOCK = threading.Lock()
_WORKER_STARTED = False
_ACTIVE_VIDEOS: set[str] = set()
MODELS = {
    "ai": "UVR-MDX-NET-Inst_HQ_3.onnx",
    "vocft": "UVR-MDX-NET-Voc_FT.onnx",
    "vr": "5_HP-Karaoke-UVR.pth",
    "mel": "mel_band_roformer_karaoke_aufr33_viperx_sdr_10.1956.ckpt",
    "bs": "bs_roformer_karaoke_frazer_becruily.ckpt",
}
ENGINES = {
    "light": "FFmpeg",
    "ai": "MDX-Net HQ 3",
    "vocft": "MDX-Net Voc FT",
    "vr": "VR Karaoke",
    "mel": "Mel-Band RoFormer",
    "bs": "BS-RoFormer",
}
WHISPER_MODELS: Dict[str, str] = {
    "large-v3-turbo": "🚀 Large-v3 Turbo (Standard · Sehr genaue Worterkennung · ~1,2 GB RAM)",
    "medium": "⚖️ Medium (Gute Worterkennung · ~950 MB RAM)",
    "small": "⚡ Small (Schnell · ~450 MB RAM · einfachere Erkennung)",
    "large-v3": "🏆 Large-v3 (Maximale Genauigkeit · langsam · ~2,0 GB RAM)",
}
DEFAULT_WHISPER_MODEL = "large-v3-turbo"
_ACTIVE_WHISPER_MODEL: str = ""


def set_active_whisper_model(model_name: str) -> str:
    global _ACTIVE_WHISPER_MODEL
    cleaned = (model_name or "").strip()
    if cleaned in WHISPER_MODELS:
        _ACTIVE_WHISPER_MODEL = cleaned
    return get_active_whisper_model()


def get_active_whisper_model() -> str:
    if _ACTIVE_WHISPER_MODEL in WHISPER_MODELS:
        return _ACTIVE_WHISPER_MODEL
    env_val = (os.environ.get("KARAOKE_WHISPER_MODEL") or "").strip()
    if env_val in WHISPER_MODELS:
        return env_val
    return DEFAULT_WHISPER_MODEL
# Konservative Mindestwerte für freien RAM (MB) ohne Swap
MIN_FREE_RAM_MB = {
    "vr": 1100,
    "ai": 1600,
    "vocft": 1600,
    "mel": 3000,
    "bs": 3200,
}


def _available_ram_mb() -> Optional[int]:
    """Liest MemAvailable (MB) unter Linux aus /proc/meminfo."""
    try:
        for line in Path("/proc/meminfo").read_text(encoding="utf-8").splitlines():
            if line.startswith("MemAvailable:"):
                parts = line.split()
                if len(parts) >= 2 and parts[1].isdigit():
                    return int(parts[1]) // 1024
    except OSError:
        return None
    return None


def recent_runs(data_dir):
    log = Path(data_dir) / "karaoke-runs.jsonl"
    if not log.is_file():
        return []
    from collections import deque
    with log.open(encoding="utf-8") as f:
        rows = deque(f, maxlen=250)
    result = []
    for line in reversed(rows):
        try:
            result.append(json.loads(line))
        except ValueError:
            continue
    return result


def ai_capabilities() -> Dict[str, bool]:
    """Prüft, ob optionale KI-Pakete für den High-Quality-Modus installiert sind."""
    has_sep = importlib.util.find_spec("audio_separator") is not None
    has_whisper = importlib.util.find_spec("faster_whisper") is not None
    return {
        "ai_stems": has_sep,
        "ai_lyrics": has_whisper,
        "ai_ready": has_sep or has_whisper,
    }


def track_dir(data_dir: Path, video_id: str) -> Path:
    safe_id = re.sub(r"[^A-Za-z0-9_-]", "", str(video_id))[:64]
    primary = Path(data_dir) / "karaoke-tracks" / safe_id
    if primary.exists():
        return primary
    # Fallback falls ein Track zuvor im übergeordneten DATA-Ordner abgelegt wurde
    alt = Path(data_dir).parent / "karaoke-tracks" / safe_id
    if alt.exists():
        return alt
    return primary


def _read_lyrics_file(path: Path) -> List[Dict[str, Any]]:
    if not path.is_file():
        return []
    try:
        parsed = json.loads(path.read_text(encoding="utf-8"))
        return parsed if isinstance(parsed, list) else []
    except Exception:
        return []


def select_lyrics_variant(data_dir: Path, video_id: str, source: str) -> List[Dict[str, Any]]:
    """Aktiviert entweder die gespeicherte LRCLIB- oder KI-(Whisper-)Textversion als aktiven Songtext."""
    if source not in ("lrclib", "whisper"):
        raise ValueError("Ungültige Textquelle (nur 'lrclib' oder 'whisper').")
    folder = track_dir(data_dir, video_id)
    src_file = folder / f"lyrics_{source}.json"
    lines = _read_lyrics_file(src_file)
    if not lines:
        raise FileNotFoundError(f"Keine gespeicherte {source}-Textversion vorhanden.")
    (folder / "lyrics.json").write_text(json.dumps(lines, ensure_ascii=False), encoding="utf-8")
    meta = read_track_meta(data_dir, video_id)
    label = "LRCLIB" if source == "lrclib" else "KI (Whisper)"
    _write_status(
        folder,
        meta.get("status") if meta.get("status") != "none" else "ready",
        meta.get("mode", "light"),
        f"Aktiver Songtext: {label} ({len(lines)} Zeilen).",
        source,
        progress=100 if meta.get("status") == "ready" else meta.get("progress", 0),
        stage="Fertig",
    )
    return lines


_NATIVE_KARAOKE_RE = re.compile(r"\bkaraoke\b", re.IGNORECASE)


def is_native_karaoke_title(title: str, youtube_id: str = "") -> bool:
    """Erkennt YouTube-Videos, die laut Originaltitel bereits fertige Karaoke-Videos sind."""
    return bool(str(youtube_id or "").strip() and _NATIVE_KARAOKE_RE.search(str(title or "")))


def mark_native_karaoke(data_dir: Path, video_id: str) -> Dict[str, Any]:
    """Markiert ein importiertes Karaoke-Video als fertig (Originalton ohne Spurentrennung & ohne Lyrics-Overlay)."""
    folder = track_dir(data_dir, video_id)
    _write_status(
        folder,
        status="ready",
        mode="native",
        message="Fertiges Karaoke-Video erkannt (Originalton & Video-Text aktiv)",
        progress=100,
        stage="Original-Karaoke",
        started_at=int(time.time()),
        eta_seconds=0,
    )
    return read_track_meta(data_dir, video_id)


def _read_track_meta_json(folder: Path) -> Dict[str, Any]:
    meta_file = folder / "meta.json"
    if not meta_file.is_file():
        return {}
    try:
        data = json.loads(meta_file.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def save_track_sync(
    data_dir: Path,
    video_id: str,
    lyric_offset: float = 0.0,
    lyric_rate: float = 1.0,
    extra: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Speichert präzise Text-Synchronisation (Offset & Tempo-Faktor) dauerhaft in meta.json."""
    folder = track_dir(data_dir, video_id)
    folder.mkdir(parents=True, exist_ok=True)
    meta = _read_track_meta_json(folder)
    try:
        off = round(max(-60.0, min(60.0, float(lyric_offset))), 3)
    except (TypeError, ValueError):
        off = 0.0
    try:
        rate = round(max(0.95, min(1.05, float(lyric_rate))), 4)
    except (TypeError, ValueError):
        rate = 1.0
    meta["lyric_offset"] = off
    meta["lyric_rate"] = rate
    meta["sync_updated_at"] = int(time.time())
    if isinstance(extra, dict):
        meta.update(extra)
    (folder / "meta.json").write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")
    return {"lyric_offset": off, "lyric_rate": rate}


def read_track_meta(data_dir: Path, video_id: str) -> Dict[str, Any]:
    folder = track_dir(data_dir, video_id)
    inst = folder / "instrumental.m4a"
    voc = folder / "vocals.m4a"
    lyr_file = folder / "lyrics.json"
    st_file = folder / "status.json"
    status_data: Dict[str, Any] = {}
    if st_file.is_file():
        try:
            status_data = json.loads(st_file.read_text(encoding="utf-8"))
        except Exception:
            status_data = {}
    meta_json = _read_track_meta_json(folder)
    try:
        lyric_offset = round(max(-60.0, min(60.0, float(meta_json.get("lyric_offset", 0.0)))), 3)
    except (TypeError, ValueError):
        lyric_offset = 0.0
    try:
        lyric_rate = round(max(0.95, min(1.05, float(meta_json.get("lyric_rate", 1.0)))), 4)
    except (TypeError, ValueError):
        lyric_rate = 1.0
    lyrics = _read_lyrics_file(lyr_file)
    lrclib_lyrics = _read_lyrics_file(folder / "lyrics_lrclib.json")
    whisper_lyrics = _read_lyrics_file(folder / "lyrics_whisper.json")
    raw_status = status_data.get("status", "ready" if (inst.is_file() and voc.is_file()) else "none")
    updated_at = int(status_data.get("updated_at") or 0)
    message = status_data.get("message", "")
    progress = int(status_data.get("progress") or (100 if raw_status == "ready" else 0))
    stage = str(status_data.get("stage") or "")
    started_at = int(status_data.get("started_at") or 0)
    eta_seconds = status_data.get("eta_seconds")
    if raw_status in ("processing", "queued") and video_id not in _ACTIVE_VIDEOS and (time.time() - updated_at) > 15:
        raw_status = "error"
        message = "Abgebrochen (Neustart oder Speicherlimit) – bitte neu starten."
        stage = "Abgebrochen"
        eta_seconds = None
    return {
        "video_id": video_id,
        "status": raw_status,
        "mode": status_data.get("mode", "light"),
        "message": message,
        "progress": max(0, min(100, progress)),
        "stage": stage,
        "started_at": started_at,
        "eta_seconds": int(eta_seconds) if isinstance(eta_seconds, (int, float)) and eta_seconds >= 0 else None,
        "updated_at": updated_at,
        "has_stems": inst.is_file() and voc.is_file(),
        "has_lyrics": len(lyrics) > 0,
        "native_karaoke": status_data.get("mode") == "native",
        "lyrics": lyrics,
        "lyrics_source": status_data.get("lyrics_source", ""),
        "lyric_offset": lyric_offset,
        "lyric_rate": lyric_rate,
        "has_lrclib": len(lrclib_lyrics) > 0,
        "has_whisper": len(whisper_lyrics) > 0,
        "lrclib_lyrics": lrclib_lyrics,
        "whisper_lyrics": whisper_lyrics,
    }


def _write_status(
    folder: Path,
    status: str,
    mode: str,
    message: str = "",
    lyrics_source: str = "",
    progress: int = 0,
    stage: str = "",
    started_at: int = 0,
    eta_seconds: Optional[int] = None,
) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    payload = {
        "status": status,
        "mode": mode,
        "message": message,
        "lyrics_source": lyrics_source,
        "progress": max(0, min(100, int(progress))),
        "stage": stage,
        "started_at": int(started_at or 0),
        "eta_seconds": int(eta_seconds) if eta_seconds is not None and eta_seconds >= 0 else None,
        "updated_at": int(time.time()),
    }
    (folder / "status.json").write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")


def parse_lrc(lrc_text: str) -> List[Dict[str, Any]]:
    """Parst standardisierte LRC-Zeilen ([mm:ss.xx] Text) in sortierte {time, end, text} Objekte."""
    entries: List[Dict[str, Any]] = []
    tag_re = re.compile(r"\[(\d{1,2}):(\d{2})(?:[.:](\d{1,3}))?\]")
    for raw_line in (lrc_text or "").splitlines():
        matches = list(tag_re.finditer(raw_line))
        if not matches:
            continue
        text = tag_re.sub("", raw_line).strip()
        if not text:
            continue
        for m in matches:
            mins = int(m.group(1))
            secs = int(m.group(2))
            frac = m.group(3) or "0"
            if len(frac) == 1:
                ms = int(frac) / 10.0
            elif len(frac) == 2:
                ms = int(frac) / 100.0
            else:
                ms = int(frac[:3]) / 1000.0
            t = round(mins * 60 + secs + ms, 2)
            entries.append({"time": t, "end": round(t + 4.5, 2), "text": text})
    entries.sort(key=lambda x: x["time"])
    for idx in range(len(entries) - 1):
        nxt = entries[idx + 1]["time"]
        entries[idx]["end"] = round(min(entries[idx]["time"] + 7.0, max(entries[idx]["time"] + 0.6, nxt)), 2)
    return entries


def save_manual_lyrics(data_dir: Path, video_id: str, lrc_text: str) -> List[Dict[str, Any]]:
    folder = track_dir(data_dir, video_id)
    folder.mkdir(parents=True, exist_ok=True)
    lines = parse_lrc(lrc_text)
    if not lines and (lrc_text or "").strip():
        # Falls reiner Text ohne Zeitstempel eingefügt wurde, gleichmäßig im 4s-Takt anlegen
        raw_lines = [ln.strip() for ln in lrc_text.splitlines() if ln.strip()]
        lines = [{"time": round(i * 4.0, 2), "end": round((i + 1) * 4.0, 2), "text": ln} for i, ln in enumerate(raw_lines)]
    (folder / "lyrics.json").write_text(json.dumps(lines, ensure_ascii=False), encoding="utf-8")
    meta = read_track_meta(data_dir, video_id)
    _write_status(folder, meta.get("status") if meta.get("status") != "none" else "ready", meta.get("mode", "light"), "Songtext gespeichert.", "manual")
    return lines


_NOISE_TAG_RE = re.compile(
    r"\s*[\[(][^\]()]*\b("
    r"official|offiziell\w*|music\s*video|musikvideo|lyric\s*video|lyrics?|songtext|"
    r"karaoke|instrumental|audio|visualizer|visualiser|video\s*clip|clip|"
    r"hd|full\s*hd|4k|uhd|1080p|720p|remaster\w*|radio\s*edit|original\s*mix|"
    r"prod\.?\s*by|dir\.?\s*by|explicit|clean|hq|live\s*session"
    r")\b[^\]()]*[\])]",
    flags=re.I,
)
_HASH_RE = re.compile(r"(?:\s+#\S+)+\s*$")
_QUOTE_STRIP = " \t\r\n\"'„“”‚‘«»"


def parse_song_metadata(raw_title: str) -> tuple[str, str]:
    """Erkennt automatisch (song_title, artist) aus typischen YouTube-/Musikvideo-Titeln.

    Beispiele:
    - 'Adel Tawil - Lieder (Official Video)' -> ('Lieder', 'Adel Tawil')
    - 'Helene Fischer – Atemlos durch die Nacht [Offizielles Musikvideo] | 4K' -> ('Atemlos durch die Nacht', 'Helene Fischer')
    - 'Künstler -Titel (Official Video)' -> ('Titel', 'Künstler')
    """
    text = (raw_title or "").strip()
    if not text:
        return "", ""
    # Alles nach ' | ' oder ' // ' abschneiden (oft Kanal-/Label-Zusatz)
    text = re.split(r"\s+(?:\||//)\s+", text, maxsplit=1)[0].strip()
    text = _HASH_RE.sub("", text).strip()
    # Mehrere typische Klammer-Zusätze entfernen, z. B. (Official Video) [HD]
    for _ in range(5):
        cleaned = _NOISE_TAG_RE.sub("", text).strip()
        if cleaned == text:
            break
        text = cleaned
    # Trailing 'Official Video' ohne Klammern entfernen
    text = re.sub(
        r"\s+(?:official\s+(?:music\s+|lyric\s+)?(?:video|audio)|offizielles\s+(?:musik)?video|karaoke\s+version)\s*$",
        "",
        text,
        flags=re.I,
    ).strip()

    # Trenner: ' - ', ' – ', ' — ', oder auch 'Künstler -Titel' / 'Künstler- Titel'
    parts = re.split(r"\s+[-–—]\s+|\s+[-–—]|[-–—]\s+", text, maxsplit=1)
    if len(parts) == 2 and parts[0].strip(_QUOTE_STRIP) and parts[1].strip(_QUOTE_STRIP):
        artist = parts[0].strip(_QUOTE_STRIP)
        song = parts[1].strip(_QUOTE_STRIP)
        return song, artist

    # Fallback: 'Songtitel by Interpret' oder 'Songtitel von Interpret'
    m_by = re.match(r"^(.+?)\s+(?:by|von)\s+(.+)$", text, flags=re.I)
    if m_by and m_by.group(1).strip(_QUOTE_STRIP) and m_by.group(2).strip(_QUOTE_STRIP):
        return m_by.group(1).strip(_QUOTE_STRIP), m_by.group(2).strip(_QUOTE_STRIP)

    # Fallback: 'Interpret : Songtitel'
    if " : " in text:
        left, right = text.split(" : ", 1)
        if left.strip(_QUOTE_STRIP) and right.strip(_QUOTE_STRIP):
            return right.strip(_QUOTE_STRIP), left.strip(_QUOTE_STRIP)

    return text.strip(_QUOTE_STRIP), ""


def _extract_song_artist(raw_title: str) -> tuple[str, str]:
    return parse_song_metadata(raw_title)


def fetch_lrclib_lyrics(title: str, artist: str = "") -> List[Dict[str, Any]]:
    """Holt kostenlos synchronisierte Karaoke-Lyrics von lrclib.net (0 % CPU)."""
    song_name, parsed_artist = _extract_song_artist(title)
    art = (artist or parsed_artist).strip()
    if not song_name:
        return []
    try:
        with httpx.Client(timeout=8.0, headers={"User-Agent": "SAL-Videos-Karaoke/1.0"}) as client:
            if art:
                res = client.get("https://lrclib.net/api/get", params={"track_name": song_name, "artist_name": art})
                if res.status_code == 200:
                    data = res.json()
                    if data.get("syncedLyrics"):
                        parsed = parse_lrc(data["syncedLyrics"])
                        if parsed:
                            return parsed
            res2 = client.get("https://lrclib.net/api/search", params={"q": f"{art} {song_name}".strip()})
            if res2.status_code == 200:
                hits = res2.json() or []
                for item in hits:
                    if item.get("syncedLyrics"):
                        parsed = parse_lrc(item["syncedLyrics"])
                        if parsed:
                            return parsed
    except Exception as exc:
        logger.debug("LRCLIB lookup failed for %s: %s", title, exc)
    return []


def _separate_stems_light(src_video: Path, out_inst: Path, out_voc: Path) -> None:
    """Ultra-leichte Gesangs-/Melodie-Trennung mit FFmpeg (fast 0 RAM, ~3–8s pro Song)."""
    # 1) Instrumental: Center-Gesang absenken (stereotools mlev=0.04), Bass < 135 Hz warm erhalten
    inst_filter = (
        "[0:a]asplit=2[full][bass_src];"
        "[full]highpass=f=135,stereotools=mlev=0.04:slev=1.05[mid_side];"
        "[bass_src]lowpass=f=135,volume=0.85[low];"
        "[mid_side][low]amix=inputs=2:duration=first:normalize=0[out]"
    )
    subprocess.run(
        [
            "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
            "-i", str(src_video),
            "-filter_complex", inst_filter, "-map", "[out]",
            "-c:a", "aac", "-b:a", "160k", "-ac", "2",
            str(out_inst),
        ],
        check=True,
        timeout=180,
    )
    # 2) Vocals: Mitten-Fokus (Stimm-Frequenzband 135 Hz – 5500 Hz)
    voc_filter = "pan=stereo|c0=0.5*c0+0.5*c1|c1=0.5*c0+0.5*c1,highpass=f=135,lowpass=f=5500,volume=0.95"
    subprocess.run(
        [
            "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
            "-i", str(src_video),
            "-vn", "-af", voc_filter,
            "-c:a", "aac", "-b:a", "128k", "-ac", "2",
            str(out_voc),
        ],
        check=True,
        timeout=180,
    )


def _ai_subprocess_env() -> Dict[str, str]:
    env = os.environ.copy()
    env.setdefault("MALLOC_ARENA_MAX", "2")
    env.setdefault("OMP_NUM_THREADS", "2")
    env.setdefault("MKL_NUM_THREADS", "2")
    env.setdefault("OPENBLAS_NUM_THREADS", "2")
    env.setdefault("ORT_INTRA_OP_NUM_THREADS", "2")
    env.setdefault("ORT_INTER_OP_NUM_THREADS", "1")
    return env


def _run_separate_worker(tmp_wav: Path, sep_dir: Path, models_dir: Path, mode: str) -> List[str]:
    """Führt audio-separator im isolierten Subprozess mit RAM-schonenden CPU-Parametern aus."""
    from audio_separator.separator import Separator

    seg_size = max(64, min(256, int(os.environ.get("KARAOKE_SEGMENT_SIZE", "128") or "128")))
    sep = Separator(
        output_dir=str(sep_dir),
        model_file_dir=str(models_dir),
        output_format="WAV",
        mdx_params={
            "hop_length": 1024,
            "segment_size": seg_size,
            "overlap": 0.25,
            "batch_size": 1,
            "enable_denoise": False,
        },
        vr_params={
            "batch_size": 1,
            "window_size": 512,
            "aggression": 5,
            "enable_tta": False,
            "enable_post_process": False,
            "post_process_threshold": 0.2,
            "high_end_process": False,
        },
        mdxc_params={
            "segment_size": seg_size,
            "override_model_segment_size": False,
            "batch_size": 1,
            "overlap": 4,
            "pitch_shift": 0,
        },
    )
    sep.load_model(MODELS[mode])
    outputs = sep.separate(str(tmp_wav))
    return [str(f) for f in outputs]


def _decode_audio_16k(audio_path: Path):
    """Dekodiert beliebige Audio-/Videodateien per FFmpeg direkt in 16-kHz-Mono-Float32 (umgeht PyAV-Inkompatibilitäten)."""
    import numpy as np

    proc = subprocess.run(
        [
            "ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error",
            "-i", str(audio_path), "-vn", "-ac", "1", "-ar", "16000",
            "-f", "f32le", "pipe:1",
        ],
        capture_output=True,
        check=True,
        timeout=120,
    )
    return np.frombuffer(proc.stdout, dtype=np.float32).copy()


def _run_transcribe_worker(
    vocals_path: Path,
    whisper_model: str = "",
    initial_prompt: str = "",
) -> List[Dict[str, Any]]:
    """Führt faster-whisper im isolierten Subprozess aus (optimiert für Gesang statt Sprache)."""
    from faster_whisper import WhisperModel  # type: ignore

    audio = _decode_audio_16k(vocals_path)
    if audio.size == 0:
        return []
    whisper_size = (whisper_model or "").strip()
    if whisper_size not in WHISPER_MODELS:
        whisper_size = get_active_whisper_model()
    model = WhisperModel(whisper_size, device="cpu", compute_type="int8", cpu_threads=2)
    # vad_filter=False ist für Gesang essenziell (Silero-VAD verwirft Gesang sonst als Nicht-Sprache).
    transcribe_kwargs: Dict[str, Any] = {
        "word_timestamps": True,
        "vad_filter": False,
        "condition_on_previous_text": False,
        "beam_size": 5,
        "no_speech_threshold": 0.8,
    }
    prompt_clean = (initial_prompt or "").strip()[:200]
    if prompt_clean:
        transcribe_kwargs["initial_prompt"] = f"Songtext: {prompt_clean}"
    segments, _ = model.transcribe(audio, **transcribe_kwargs)
    lines: List[Dict[str, Any]] = []
    for seg in segments:
        words = list(getattr(seg, "words", None) or [])
        if words:
            chunk: List[str] = []
            chunk_words: List[Dict[str, Any]] = []
            c_start: Optional[float] = None
            c_end: float = 0.0
            for w in words:
                wt = (getattr(w, "word", "") or "").strip()
                if not wt:
                    continue
                ws = float(getattr(w, "start", seg.start))
                we = float(getattr(w, "end", seg.end))
                if c_start is None:
                    c_start = ws
                # Neue Karaoke-Zeile nach ~8 Wörtern, >4.5s oder spürbarer Gesangspause (>0.8s)
                if chunk and (len(chunk) >= 8 or (we - c_start) > 4.5 or (ws - c_end) > 0.8):
                    lines.append({"time": round(c_start, 2), "end": round(c_end, 2), "text": " ".join(chunk), "words": chunk_words})
                    chunk = []
                    chunk_words = []
                    c_start = ws
                chunk.append(wt)
                chunk_words.append({"t": round(ws, 2), "e": round(we, 2), "w": wt})
                c_end = we
            if chunk and c_start is not None:
                lines.append({"time": round(c_start, 2), "end": round(c_end, 2), "text": " ".join(chunk), "words": chunk_words})
            continue
        txt = (seg.text or "").strip()
        if not txt:
            continue
        lines.append({
            "time": round(float(seg.start), 2),
            "end": round(float(seg.end), 2),
            "text": txt,
        })
    return lines


def _separate_stems_ai(
    src_video: Path,
    out_inst: Path,
    out_voc: Path,
    work_dir: Path,
    mode="ai",
    on_progress=None,
) -> bool:
    """Optionale KI-Stemtrennung via audio-separator in einem isolierten Subprozess (gibt 100 % RAM frei)."""
    min_mb = MIN_FREE_RAM_MB.get(mode, 1600)
    avail_mb = _available_ram_mb()
    if avail_mb is not None and avail_mb < min_mb:
        raise RuntimeError(
            f"Zu wenig freier RAM ({avail_mb} MB frei, mind. {min_mb} MB für {ENGINES.get(mode, mode)} nötig). "
            "Bitte leichtere Engine (VR Karaoke oder FFmpeg) wählen."
        )
    tmp_wav = work_dir / "_src.wav"
    sep_dir = work_dir / "_sep"
    result_file = work_dir / "_sep_outputs.json"
    sep_dir.mkdir(parents=True, exist_ok=True)
    app_root = Path(__file__).resolve().parent.parent
    pct_re = re.compile(r"(\d{1,3})%\|")

    def report(pct: int, stage: str, eta: Optional[int] = None) -> None:
        if on_progress:
            on_progress(pct, stage, eta)

    try:
        report(10, "Audio extrahieren …", None)
        subprocess.run(
            ["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-i", str(src_video), "-vn", "-ar", "44100", "-ac", "2", str(tmp_wav)],
            check=True,
            timeout=120,
        )
        models = work_dir.parent.parent / "karaoke-models"
        models.mkdir(exist_ok=True)
        report(15, f"Modell laden ({ENGINES.get(mode, mode)}) …", None)
        env = _ai_subprocess_env()
        env["PYTHONUNBUFFERED"] = "1"
        proc = subprocess.Popen(
            [
                sys.executable, "-m", "modules.karaoke_processor",
                "--separate", str(tmp_wav), str(sep_dir), str(models), mode, str(result_file),
            ],
            cwd=str(app_root),
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            bufsize=1,
        )
        tail_lines: List[str] = []
        sep_t0: Optional[float] = None
        last_write = 0.0
        max_pct = 15
        buf = ""
        deadline = time.monotonic() + 1800
        assert proc.stdout is not None
        while True:
            ch = proc.stdout.read(1)
            if not ch:
                if proc.poll() is not None:
                    break
                if time.monotonic() > deadline:
                    proc.kill()
                    raise RuntimeError("Zeitüberschreitung bei KI-Stemtrennung (30 Min.).")
                continue
            if ch in ("\r", "\n"):
                line = buf.strip()
                buf = ""
                if not line:
                    continue
                if len(tail_lines) > 25:
                    tail_lines.pop(0)
                tail_lines.append(line)
                low = line.lower()
                now_m = time.monotonic()
                m = pct_re.search(line)
                if m:
                    raw_pct = max(0, min(100, int(m.group(1))))
                    if "download" in low or ".onnx" in low or ".ckpt" in low or ".pth" in low:
                        if now_m - last_write >= 0.8:
                            report(15 + int(raw_pct * 0.04), f"Modell herunterladen ({raw_pct} %) …", None)
                            last_write = now_m
                    else:
                        if sep_t0 is None and raw_pct > 0:
                            sep_t0 = now_m
                        overall = 20 + int(raw_pct * 0.62)
                        if overall >= max_pct and (now_m - last_write >= 0.8 or raw_pct in (0, 100)):
                            max_pct = overall
                            eta: Optional[int] = None
                            if sep_t0 is not None and raw_pct >= 3:
                                elapsed_sep = max(0.5, now_m - sep_t0)
                                eta = int(elapsed_sep * (100 - raw_pct) / raw_pct) + 12
                            report(overall, f"KI trennt Spuren ({raw_pct} %) …", eta)
                            last_write = now_m
                elif ("loading model" in low or "download" in low) and now_m - last_write >= 1.0:
                    report(16, f"Modell vorbereiten ({ENGINES.get(mode, mode)}) …", None)
                    last_write = now_m
            else:
                buf += ch
        returncode = proc.wait(timeout=30)
        if returncode in (-9, 137):
            raise RuntimeError(
                f"Nicht genug Arbeitsspeicher (OOM) für {ENGINES.get(mode, mode)} – "
                "bitte leichtere Engine (VR Karaoke / MDX-Net / FFmpeg) wählen."
            )
        if returncode != 0:
            err_tail = tail_lines[-3:]
            raise RuntimeError(f"KI-Worker abgebrochen (Code {returncode}): {' | '.join(err_tail)}")
        outputs = json.loads(result_file.read_text(encoding="utf-8"))
        # Model names may contain "Inst" even in the vocals filename.
        voc_file = next((sep_dir / f for f in outputs if re.search(r"\((?:vocals?|lead vocals?)\)", str(f), re.I)), None)
        inst_file = next((sep_dir / f for f in outputs if re.search(r"\((?:instrumental|no[ _]vocals?|karaoke|other)\)", str(f), re.I)), None)
        if not voc_file or not inst_file or voc_file == inst_file:
            raise RuntimeError(f"Unbekannte Spurnamen: {outputs}")
        report(85, "Instrumental & Vocals kodieren …", 10)
        for idx, (src_f, dst_f) in enumerate(((inst_file, out_inst), (voc_file, out_voc))):
            subprocess.run(
                ["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-i", str(src_f), "-c:a", "aac", "-b:a", "192k", str(dst_f)],
                check=True,
                timeout=120,
            )
            if idx == 0:
                report(89, "Vocals kodieren …", 6)
        return True
    finally:
        tmp_wav.unlink(missing_ok=True)
        result_file.unlink(missing_ok=True)
        shutil.rmtree(sep_dir, ignore_errors=True)


def _transcribe_lyrics_ai(
    vocals_path: Path,
    whisper_model: str = "",
    initial_prompt: str = "",
) -> List[Dict[str, Any]]:
    """Optionaler KI-Fallback via faster-whisper (int8 auf CPU) im isolierten Subprozess."""
    if importlib.util.find_spec("faster_whisper") is None:
        return []
    result_file = vocals_path.parent / "_whisper_lyrics.json"
    app_root = Path(__file__).resolve().parent.parent
    chosen_model = whisper_model if whisper_model in WHISPER_MODELS else get_active_whisper_model()
    try:
        proc = subprocess.run(
            [
                sys.executable, "-m", "modules.karaoke_processor",
                "--transcribe", str(vocals_path), str(result_file),
                chosen_model, (initial_prompt or "").strip()[:200],
            ],
            cwd=str(app_root),
            env=_ai_subprocess_env(),
            capture_output=True,
            text=True,
            timeout=1200,
        )
        if proc.returncode != 0 or not result_file.is_file():
            logger.warning("Whisper-Subprozess fehlgeschlagen (Code %s): %s", proc.returncode, (proc.stderr or "")[-300:])
            return []
        parsed = json.loads(result_file.read_text(encoding="utf-8"))
        return parsed if isinstance(parsed, list) else []
    except Exception as exc:
        logger.warning("Whisper-Transkription fehlgeschlagen: %s", exc)
        return []
    finally:
        result_file.unlink(missing_ok=True)


def _norm_words(text: str) -> List[str]:
    return [w for w in re.findall(r"[a-zA-ZäöüÄÖÜß0-9]+", (text or "").lower()) if len(w) >= 3]


def verify_and_sync_lyrics(
    lrclib_lines: List[Dict[str, Any]],
    whisper_lines: List[Dict[str, Any]],
) -> tuple[List[Dict[str, Any]], str]:
    """Gegenkontrolle: prüft ob LRCLIB zur gesungenen Stimme passt und korrigiert Intro-Offset sowie lineare Drift automatisch."""
    if not lrclib_lines:
        return (whisper_lines, "whisper") if whisper_lines else ([], "")
    if len(whisper_lines) < 3:
        return lrclib_lines, "lrclib"

    l_words = {w for ln in lrclib_lines for w in _norm_words(ln.get("text", ""))}
    w_words = {w for ln in whisper_lines for w in _norm_words(ln.get("text", ""))}
    overlap = len(l_words & w_words) / max(1, min(len(l_words), len(w_words)))

    # Text passt nicht zur gesungenen Stimme (z. B. falsche Version / Remix von LRCLIB) -> Whisper nutzen
    if overlap < 0.18 and len(whisper_lines) >= 6:
        return whisper_lines, "whisper (LRCLIB passte nicht zur Stimme)"

    # Anker-Paare (lrclib_time, whisper_time) für robusten Offset + Drift-Fit sammeln
    anchors: List[tuple[float, float]] = []
    l_norm = [(float(ln["time"]), set(_norm_words(ln.get("text", "")))) for ln in lrclib_lines]
    for wln in whisper_lines:
        ws = set(_norm_words(wln.get("text", "")))
        if len(ws) < 2:
            continue
        wt = float(wln["time"])
        best_score = 0.0
        best_lt: Optional[float] = None
        for lt, ls in l_norm:
            if not ls or abs(wt - lt) > 30.0:
                continue
            score = len(ws & ls) / max(1, min(len(ws), len(ls)))
            if score >= 0.45 and score > best_score:
                best_score = score
                best_lt = lt
        if best_lt is not None:
            anchors.append((best_lt, wt))

    def _apply_transform(lines: List[Dict[str, Any]], rate: float, offset: float) -> List[Dict[str, Any]]:
        out: List[Dict[str, Any]] = []
        for ln in lines:
            nt = round(max(0.0, float(ln["time"]) * rate + offset), 2)
            ne = round(max(nt + 0.4, float(ln["end"]) * rate + offset), 2)
            item = {**ln, "time": nt, "end": ne}
            if isinstance(ln.get("words"), list):
                item["words"] = [
                    {
                        **w,
                        "t": round(max(0.0, float(w.get("t", 0.0)) * rate + offset), 2),
                        "e": round(max(0.05, float(w.get("e", 0.0)) * rate + offset), 2),
                    }
                    for w in ln["words"]
                ]
            out.append(item)
        return out

    anchors.sort(key=lambda pair: pair[0])
    if len(anchors) >= 4 and (anchors[-1][0] - anchors[0][0]) > 30.0:
        # Robuster Theil-Sen-Fit: Median der paarweisen Steigungen (clamped auf [0.97, 1.03])
        slopes: List[float] = []
        for i in range(len(anchors)):
            lt1, wt1 = anchors[i]
            for j in range(i + 1, len(anchors)):
                lt2, wt2 = anchors[j]
                dt = lt2 - lt1
                if dt >= 5.0:
                    slopes.append((wt2 - wt1) / dt)
        if slopes:
            slopes.sort()
            raw_rate = slopes[len(slopes) // 2]
            rate = round(max(0.97, min(1.03, raw_rate)), 4)
            residuals = sorted(wt - (lt * rate) for lt, wt in anchors)
            offset = round(residuals[len(residuals) // 2], 3)
            if abs(offset) <= 25.0 and (abs(rate - 1.0) >= 0.001 or abs(offset) >= 0.15):
                shifted = _apply_transform(lrclib_lines, rate, offset)
                sign = "+" if offset > 0 else ""
                if abs(rate - 1.0) >= 0.001:
                    return shifted, f"lrclib+sync ({sign}{offset:.2f}s · {rate:.3f}×)"
                return shifted, f"lrclib+sync ({sign}{offset:.2f}s)"
            return lrclib_lines, "lrclib+geprüft"

    if len(anchors) >= 3:
        deltas = sorted(wt - lt for lt, wt in anchors)
        med = deltas[len(deltas) // 2]
        if 0.15 <= abs(med) <= 25.0:
            shifted = _apply_transform(lrclib_lines, 1.0, med)
            sign = "+" if med > 0 else ""
            return shifted, f"lrclib+sync ({sign}{med:.2f}s)"
        return lrclib_lines, "lrclib+geprüft"
    return lrclib_lines, "lrclib"


def _resolve_lyrics_smart(
    title: str,
    artist: str,
    audio_for_whisper: Optional[Path],
    use_ai_check: bool,
    on_stage=None,
    save_folder: Optional[Path] = None,
    force_ai_only: bool = False,
    ai_fallback_if_missing: bool = False,
) -> tuple[List[Dict[str, Any]], str]:
    """Kombi: LRCLIB abrufen -> optional per Whisper gegenkontrollieren/auto-syncen -> beide Varianten speichern.
    Bei force_ai_only=True wird LRCLIB komplett übersprungen und direkt per KI (Whisper) transkribiert.
    Bei ai_fallback_if_missing=True wird Whisper automatisch genutzt, wenn LRCLIB keinen Treffer liefert (auch im Light-Modus)."""
    has_whisper_ready = audio_for_whisper is not None and audio_for_whisper.is_file() and importlib.util.find_spec("faster_whisper") is not None
    can_whisper = (use_ai_check or force_ai_only) and has_whisper_ready
    active_wmodel = get_active_whisper_model()
    prompt_hint = " - ".join(p for p in ((artist or "").strip(), (title or "").strip()) if p)
    if force_ai_only:
        if not can_whisper:
            raise RuntimeError("KI-Texterkennung (Whisper) ist auf diesem Server nicht verfügbar oder Audiodatei fehlt.")
        if on_stage:
            on_stage(30, f"Songtext direkt per KI ({active_wmodel}, ohne LRCLIB) erkennen …", 60)
        w_lines = _transcribe_lyrics_ai(audio_for_whisper, whisper_model=active_wmodel, initial_prompt=prompt_hint)
        if save_folder and w_lines:
            (save_folder / "lyrics_whisper.json").write_text(json.dumps(w_lines, ensure_ascii=False), encoding="utf-8")
        return (w_lines, f"whisper:{active_wmodel} (KI erzwungen)") if w_lines else ([], "")
    if on_stage:
        on_stage(91, "Songtext suchen (LRCLIB) …", 4)
    lrc_lines = fetch_lrclib_lyrics(title, artist)
    if not can_whisper:
        if save_folder and lrc_lines:
            (save_folder / "lyrics_lrclib.json").write_text(json.dumps(lrc_lines, ensure_ascii=False), encoding="utf-8")
        if lrc_lines:
            return lrc_lines, "lrclib"
        if ai_fallback_if_missing and has_whisper_ready:
            if on_stage:
                on_stage(94, f"Kein LRCLIB-Treffer – Songtext per KI generieren ({active_wmodel}) …", 60)
            w_lines = _transcribe_lyrics_ai(audio_for_whisper, whisper_model=active_wmodel, initial_prompt=prompt_hint)
            if save_folder and w_lines:
                (save_folder / "lyrics_whisper.json").write_text(json.dumps(w_lines, ensure_ascii=False), encoding="utf-8")
            return (w_lines, f"whisper:{active_wmodel}") if w_lines else ([], "")
        return [], ""
    if lrc_lines:
        if on_stage:
            on_stage(94, f"Songtext gegen Stimme prüfen & beide Versionen erzeugen ({active_wmodel}) …", 45)
        w_lines = _transcribe_lyrics_ai(audio_for_whisper, whisper_model=active_wmodel, initial_prompt=prompt_hint)
        chosen, source = verify_and_sync_lyrics(lrc_lines, w_lines)
        if save_folder:
            lrc_to_save = chosen if source.startswith("lrclib") else lrc_lines
            (save_folder / "lyrics_lrclib.json").write_text(json.dumps(lrc_to_save, ensure_ascii=False), encoding="utf-8")
            if w_lines:
                (save_folder / "lyrics_whisper.json").write_text(json.dumps(w_lines, ensure_ascii=False), encoding="utf-8")
        return chosen, source
    if on_stage:
        on_stage(94, f"Kein LRCLIB-Treffer – Songtext per KI generieren ({active_wmodel}) …", 60)
    w_lines = _transcribe_lyrics_ai(audio_for_whisper, whisper_model=active_wmodel, initial_prompt=prompt_hint)
    if save_folder and w_lines:
        (save_folder / "lyrics_whisper.json").write_text(json.dumps(w_lines, ensure_ascii=False), encoding="utf-8")
    return (w_lines, f"whisper:{active_wmodel}") if w_lines else ([], "")


def _process_job(job: Dict[str, Any]) -> None:
    data_dir = Path(job["data_dir"])
    video_id = str(job["video_id"])
    src_video = Path(job["video_path"])
    title = str(job.get("title") or "")
    artist = str(job.get("artist") or "")
    mode = str(job.get("mode") or "light")
    if mode not in ENGINES:
        mode = "light"

    folder = track_dir(data_dir, video_id)
    folder.mkdir(parents=True, exist_ok=True)
    out_inst = folder / "instrumental.m4a"
    out_voc = folder / "vocals.m4a"
    lyrics_only = bool(job.get("lyrics_only"))
    force_ai_lyrics = bool(job.get("force_ai_lyrics"))
    prev_meta = read_track_meta(data_dir, video_id)
    if lyrics_only and prev_meta.get("has_stems") and prev_meta.get("mode") in ENGINES:
        mode = prev_meta["mode"]
    started_ts = int(time.time())
    _write_status(
        folder, "processing", mode,
        "KI-Texterkennung (ohne LRCLIB) läuft …" if force_ai_lyrics else ("Songtext wird geprüft & generiert …" if lyrics_only else "Karaoke-Spuren & Songtext werden erstellt …"),
        progress=5,
        stage="KI-Texterkennung startet …" if force_ai_lyrics else ("Songtext-Prüfung startet …" if lyrics_only else "Starte Verarbeitung …"),
        started_at=started_ts,
    )

    def _upd(pct: int, stage: str, eta: Optional[int] = None) -> None:
        _write_status(folder, "processing", mode, stage, progress=pct, stage=stage, started_at=started_ts, eta_seconds=eta)

    start = time.monotonic()
    used_mode, status, sep_time, sync = mode, "error", None, ""
    failure = ""
    music_id = job.get("music_id")
    try:
        if lyrics_only:
            whisper_src: Optional[Path] = out_voc if out_voc.is_file() else None
            if whisper_src is None:
                if music_id:
                    _upd(15, "Audiodatei von SAL Music laden …", 45)
                    from modules.karaoke_sources import download_music
                    src_video = folder / "music.tmp"
                    download_music(music_id, src_video)
                if src_video.is_file():
                    whisper_src = src_video
            sep_time = 0.0
            lyrics, lyrics_source = _resolve_lyrics_smart(
                title, artist, whisper_src,
                use_ai_check=True,
                on_stage=_upd,
                save_folder=folder,
                force_ai_only=force_ai_lyrics,
            )
        else:
            if music_id:
                _upd(5, "Audiodatei von SAL Music laden …")
                from modules.karaoke_sources import download_music
                src_video = folder / "music.tmp"
                download_music(music_id, src_video)
            if not src_video.is_file():
                raise FileNotFoundError("Quelldatei fehlt")
            sep_start = time.monotonic()
            if mode in MODELS:
                from tempfile import TemporaryDirectory
                with TemporaryDirectory(dir=folder) as temp:
                    inst, voc = Path(temp)/out_inst.name, Path(temp)/out_voc.name
                    if not _separate_stems_ai(src_video, inst, voc, folder, mode, on_progress=_upd) or not all(
                        f.is_file() and f.stat().st_size for f in (inst, voc)
                    ):
                        raise RuntimeError("KI lieferte keine verwertbaren Spuren")
                    inst.replace(out_inst)
                    voc.replace(out_voc)
            else:
                _upd(20, "FFmpeg trennt Spuren …", 8)
                _separate_stems_light(src_video, out_inst, out_voc)
                _upd(85, "FFmpeg-Spuren fertig …", 3)

            sep_time = round(time.monotonic()-sep_start, 2)
            lyrics, lyrics_source = _resolve_lyrics_smart(
                title, artist, out_voc if out_voc.is_file() else None,
                use_ai_check=(mode in MODELS),
                on_stage=_upd,
                save_folder=folder,
                force_ai_only=force_ai_lyrics,
                ai_fallback_if_missing=bool(job.get("ai_lyrics_fallback")),
            )

        if lyrics:
            (folder / "lyrics.json").write_text(json.dumps(lyrics, ensure_ascii=False), encoding="utf-8")
            # Basis-Sync-Metadaten in meta.json initialisieren (falls noch nicht manuell gesetzt)
            existing_meta = _read_track_meta_json(folder)
            save_track_sync(
                data_dir,
                video_id,
                lyric_offset=float(existing_meta.get("lyric_offset", 0.0)),
                lyric_rate=float(existing_meta.get("lyric_rate", 1.0)),
                extra={"lyrics_source": lyrics_source},
            )

        if music_id and lyrics:
            from modules.karaoke_sources import sync_lyrics
            sync = sync_lyrics(music_id, lyrics)
        msg = f"Bereit ({ENGINES[used_mode]})"
        if lyrics:
            msg += f" · {len(lyrics)} Textzeilen ({lyrics_source})"
        else:
            msg += " · Kein automatischer Songtext gefunden (manuell ergänzbar)"
        _write_status(folder, "ready", used_mode, msg + sync, lyrics_source, progress=100, stage="Fertig", started_at=started_ts, eta_seconds=0)
        status = "ready"
    except Exception as exc:
        logger.exception("Karaoke-Aufbereitung fehlgeschlagen für %s", video_id)
        failure = f"{type(exc).__name__}: {exc}"[:350]
        _write_status(folder, "error", mode, f"{ENGINES[mode]} fehlgeschlagen. Details im Admin-Protokoll.", progress=0, stage="Fehler", started_at=started_ts, eta_seconds=None)
    finally:
        _ACTIVE_VIDEOS.discard(video_id)
        if music_id:
            (folder / "music.tmp").unlink(missing_ok=True)
        entry = dict(video_id=video_id, title=title, channel=job.get("channel_id"), requested=mode,
                     used=used_mode if sep_time is not None else None, error=failure, status=status, stems=sep_time, seconds=round(time.monotonic()-start,2),
                     at=int(time.time()), sync=sync)
        with (data_dir / "karaoke-runs.jsonl").open("a", encoding="utf-8") as log:
            log.write(json.dumps(entry, ensure_ascii=False)+"\n")


def _worker_loop() -> None:
    while True:
        job = _JOB_QUEUE.get()
        try:
            _process_job(job)
        except Exception:
            logger.exception("Unerwarteter Fehler im Karaoke-Worker")
        finally:
            _JOB_QUEUE.task_done()


def enqueue_karaoke_job(data_dir: Path, video_id: str, video_path: Path, title: str, artist: str = "", mode: str = "light", channel_id=None, music_id=None, lyrics_only: bool = False, force_ai_lyrics: bool = False, ai_lyrics_fallback: bool = False) -> Dict[str, Any]:
    global _WORKER_STARTED
    with _WORKER_LOCK:
        if not _WORKER_STARTED:
            threading.Thread(target=_worker_loop, name="sal-karaoke-worker", daemon=True).start()
            _WORKER_STARTED = True
        if video_id in _ACTIVE_VIDEOS:
            return read_track_meta(data_dir, video_id)
        _ACTIVE_VIDEOS.add(video_id)
    folder = track_dir(data_dir, video_id)
    _write_status(
        folder, "queued", mode,
        "KI-Texterkennung (ohne LRCLIB) in Warteschlange …" if force_ai_lyrics else ("Songtext-Prüfung in Warteschlange …" if lyrics_only else "In der Warteschlange für Karaoke-Aufbereitung …"),
        progress=0,
        stage="Warteschlange (KI-Text)" if force_ai_lyrics else ("Warteschlange (Songtext)" if lyrics_only else "Warteschlange"),
    )
    _JOB_QUEUE.put({
        "data_dir": str(data_dir),
        "video_id": video_id,
        "video_path": str(video_path),
        "channel_id": channel_id, "music_id": music_id,
        "title": title,
        "artist": artist,
        "mode": mode,
        "lyrics_only": bool(lyrics_only),
        "force_ai_lyrics": bool(force_ai_lyrics),
        "ai_lyrics_fallback": bool(ai_lyrics_fallback),
    })
    return read_track_meta(data_dir, video_id)


def is_worker_idle() -> bool:
    """True wenn aktuell kein Karaoke-Job läuft oder in der Warteschlange steht."""
    return len(_ACTIVE_VIDEOS) == 0 and _JOB_QUEUE.empty()


def list_track_jobs(data_dir: Path) -> List[Dict[str, Any]]:
    """Listet alle vorhandenen/aktiven Karaoke-Aufbereitungsjobs (sortiert: aktiv/queued zuerst, dann neueste)."""
    seen: Dict[str, Dict[str, Any]] = {}
    roots = [Path(data_dir) / "karaoke-tracks", Path(data_dir).parent / "karaoke-tracks"]
    for root in roots:
        if not root.is_dir():
            continue
        for sub in root.iterdir():
            if not sub.is_dir():
                continue
            vid = sub.name
            if vid in seen:
                continue
            meta = read_track_meta(data_dir, vid)
            meta["in_worker"] = vid in _ACTIVE_VIDEOS
            seen[vid] = meta
    prio = {"processing": 0, "queued": 1, "error": 2, "ready": 3, "none": 4}
    items = list(seen.values())
    items.sort(key=lambda x: (prio.get(x.get("status", "none"), 9), -(int(x.get("updated_at") or 0))))
    return items


def _cli_main(argv: List[str]) -> int:
    try:
        Path("/proc/self/oom_score_adj").write_text("500", encoding="ascii")
    except OSError:
        pass
    if len(argv) == 6 and argv[0] == "--separate":
        tmp_wav, sep_dir, models_dir, mode, out_json = argv[1:]
        outputs = _run_separate_worker(Path(tmp_wav), Path(sep_dir), Path(models_dir), mode)
        Path(out_json).write_text(json.dumps(outputs, ensure_ascii=False), encoding="utf-8")
        return 0
    if len(argv) >= 3 and argv[0] == "--transcribe":
        vocals_path, out_json = argv[1], argv[2]
        w_model = argv[3] if len(argv) >= 4 else ""
        w_prompt = argv[4] if len(argv) >= 5 else ""
        lines = _run_transcribe_worker(Path(vocals_path), whisper_model=w_model, initial_prompt=w_prompt)
        Path(out_json).write_text(json.dumps(lines, ensure_ascii=False), encoding="utf-8")
        return 0
    return 2


if __name__ == "__main__":
    raise SystemExit(_cli_main(sys.argv[1:]))
