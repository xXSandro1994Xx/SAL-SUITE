"""SAL AI Studio (DAW) – KI-Stemtrennung (RoFormer/MDX/Demucs), KI-Timing-Sync,
automatische Lyrics-Erkennung (Whisper), Mikrofon-Aufnahme, KI-Vocal-Effekte & Mix-Empfehlung."""
from __future__ import annotations

import asyncio
import importlib.util
import io
import json
import logging
import math
import os
import re
import secrets
import shutil
import subprocess
import sys
import tempfile
import threading
import uuid
import wave
from datetime import datetime
from pathlib import Path

import httpx
import numpy as np
from html import escape
from fastapi import APIRouter, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, Response
from pydantic import BaseModel

from . import covers, db, gpu_dsp

log = logging.getLogger("uvicorn.error")
router = APIRouter()
PUBLIC_ANALYSIS_PATH = re.compile(r"/analysis/[A-Za-z0-9_-]{32,64}")

TARGET_SR = 44100
MAX_UPLOAD_BYTES = 120 * 1024 * 1024

NOTE_NAMES = ["C", "C#", "D", "D#", "E", "F", "F#", "G", "G#", "A", "A#", "B"]
NOTE_ALIASES = {
    "DB": "C#", "EB": "D#", "GB": "F#", "AB": "G#", "BB": "A#",
    "H": "B", "CIS": "C#", "DIS": "D#", "FIS": "F#", "GIS": "G#", "AIS": "A#",
    "DES": "C#", "ES": "D#", "GES": "F#", "AS": "G#", "BES": "A#",
}
MAJOR_INTERVALS = [0, 2, 4, 5, 7, 9, 11]
MINOR_INTERVALS = [0, 2, 3, 5, 7, 8, 10]

# Krumhansl-Schmuckler Tonart-Profile
_KS_MAJOR = np.array([6.35, 2.23, 3.48, 2.33, 4.38, 4.09, 2.52, 5.19, 2.39, 3.66, 2.29, 2.88], dtype=np.float64)
_KS_MINOR = np.array([6.33, 2.68, 3.52, 5.38, 2.60, 3.53, 2.54, 4.75, 3.98, 2.69, 3.34, 3.17], dtype=np.float64)

# Bestes MDX/RoFormer-Modell für saubere Vocal/Instrumental-Trennung (via audio-separator)
PREFERRED_SEPARATOR_MODELS = (
    "model_bs_roformer_ep_317_sdr_12.9755.ckpt",
    "UVR-MDX-NET-Inst_HQ_3.onnx",
    "UVR_MDXNET_KARA_2.onnx",
)

_install_lock = threading.Lock()
_install_state: dict = {
    "running": False,
    "progress": "",
    "error": "",
    "done": False,
}
_last_sep_info: dict = {"mode": "", "device": "", "error": ""}


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def daw_dir() -> Path:
    d = db.DATA / "daw"
    d.mkdir(parents=True, exist_ok=True)
    return d


def studio_runtime_dir() -> Path:
    return db.DATA / "studio-runtime"


def studio_models_dir() -> Path:
    d = db.DATA / "studio-models" / "daw"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _runtime_python_candidates() -> list[str]:
    """Findet alle relevanten Python-Interpreter (Studio-Runtime, Video-Runtime + aktueller Prozess)."""
    cands: list[str] = []
    for rt_name in ("studio-runtime", "video-runtime"):
        rt = db.DATA / rt_name
        for rel in ("Scripts/python.exe", "bin/python", "bin/python3"):
            p = rt / rel
            if p.is_file() and str(p) not in cands:
                cands.append(str(p))
    if sys.executable and str(sys.executable) not in cands:
        cands.append(str(sys.executable))
    return cands


def _find_python_with_module(mod_name: str) -> str | None:
    cur_py = os.path.abspath(sys.executable)
    for py in _runtime_python_candidates():
        # WICHTIG: Niemals Path.resolve() verwenden! Venv-Pythons (studio-runtime/bin/python und .venv/bin/python)
        # sind Symlinks auf dasselbe Basis-Python, haben aber völlig unterschiedliche site-packages!
        if os.path.abspath(py) == cur_py:
            try:
                if importlib.util.find_spec(mod_name):
                    return py
            except Exception:
                continue
        else:
            try:
                res = subprocess.run(
                    [py, "-c", f"import importlib.util, sys; sys.exit(0 if importlib.util.find_spec({mod_name!r}) else 1)"],
                    capture_output=True,
                    timeout=15,
                )
                if res.returncode == 0:
                    return py
            except Exception:
                continue
    return None


def _resolve_ffmpeg_path() -> str | None:
    """Findet ffmpeg im System-PATH oder aus data/studio-runtime (imageio-ffmpeg)."""
    ff = shutil.which("ffmpeg")
    if ff:
        return ff
    fp = studio_runtime_dir() / "ffmpeg-path"
    if fp.is_file():
        cand = fp.read_text(encoding="utf-8").strip()
        if cand and Path(cand).is_file():
            return cand
    # imageio-ffmpeg direkt im Studio-Runtime oder System-Python prüfen
    for py in _runtime_python_candidates():
        try:
            res = subprocess.run(
                [py, "-c", "import imageio_ffmpeg; print(imageio_ffmpeg.get_ffmpeg_exe())"],
                capture_output=True,
                timeout=8,
            )
            if res.returncode == 0:
                cand = (res.stdout or b"").decode("utf-8", "replace").strip().splitlines()[-1].strip()
                if cand and Path(cand).is_file():
                    return cand
        except Exception:
            continue
    return None


def _collect_cuda_lib_dirs(py_exe: str | None = None) -> list[str]:
    """Sucht CUDA-/cuDNN-/cuBLAS-Bibliotheken in den isolierten Runtimes (für onnxruntime-gpu & faster-whisper)."""
    dirs: list[str] = []
    roots: list[Path] = []
    if py_exe:
        p = Path(os.path.abspath(py_exe))
        # venv/bin/python -> venv
        roots.append(p.parent.parent)
    for rt_name in ("studio-runtime", "video-runtime"):
        rt = db.DATA / rt_name
        if rt.is_dir() and rt not in roots:
            roots.append(rt)

    for rt in roots:
        for sp in list(rt.glob("lib/python*/site-packages")) + [rt / "Lib" / "site-packages"]:
            if not sp.is_dir():
                continue
            for sub in list(sp.glob("nvidia/*/lib")) + [sp / "torch" / "lib", sp / "ctranslate2.libs"]:
                if sub.is_dir():
                    s = str(sub)
                    if s not in dirs:
                        dirs.append(s)
    return dirs


def _subprocess_env_with_ffmpeg(py_exe: str | None = None) -> dict[str, str]:
    """Stellt sicher, dass audio-separator / demucs / faster-whisper immer ffmpeg UND CUDA-Libs finden."""
    env = os.environ.copy()
    ff = _resolve_ffmpeg_path()
    if ff:
        ff_path = Path(ff)
        ff_dir = str(ff_path.parent)
        # Falls imageio-ffmpeg einen kryptischen Namen hat (z.B. ffmpeg-win64-v4.2.2.exe), Shim-Kopie "ffmpeg(.exe)" bereitstellen
        shim_dir = studio_runtime_dir() / "ffmpeg-bin"
        shim_name = "ffmpeg.exe" if sys.platform == "win32" else "ffmpeg"
        shim_file = shim_dir / shim_name
        try:
            if ff_path.name.lower() != shim_name:
                shim_dir.mkdir(parents=True, exist_ok=True)
                if not shim_file.is_file():
                    shutil.copy2(ff_path, shim_file)
                ff_dir = str(shim_dir)
        except OSError:
            pass
        env["PATH"] = ff_dir + os.pathsep + env.get("PATH", "")
        env["FFMPEG_BINARY"] = str(shim_file if shim_file.is_file() else ff_path)

    cuda_dirs = _collect_cuda_lib_dirs(py_exe)
    if cuda_dirs:
        if sys.platform == "win32":
            env["PATH"] = os.pathsep.join(cuda_dirs) + os.pathsep + env.get("PATH", "")
        else:
            prev_ld = env.get("LD_LIBRARY_PATH", "")
            env["LD_LIBRARY_PATH"] = os.pathsep.join(cuda_dirs) + (os.pathsep + prev_ld if prev_ld else "")
    return env


def init() -> None:
    daw_dir()
    studio_models_dir()
    with db.transaction() as con:
        con.executescript(
            """
            CREATE TABLE IF NOT EXISTS daw_projects (
                id              TEXT PRIMARY KEY,
                owner           TEXT NOT NULL,
                title           TEXT NOT NULL,
                source_song_id  TEXT,
                created_at      TEXT NOT NULL,
                updated_at      TEXT NOT NULL,
                separation_mode TEXT NOT NULL,
                duration        REAL NOT NULL DEFAULT 0,
                analysis_json   TEXT,
                fx_json         TEXT,
                mix_rec_json    TEXT,
                recording_meta  TEXT,
                lyrics_json     TEXT
            );
            CREATE INDEX IF NOT EXISTS idx_daw_projects_owner
                ON daw_projects(owner, updated_at);
            CREATE TABLE IF NOT EXISTS daw_recordings (
                id          TEXT PRIMARY KEY,
                owner       TEXT NOT NULL,
                project_id  TEXT,
                track_num   INTEGER NOT NULL DEFAULT 1,
                name        TEXT NOT NULL,
                filename    TEXT NOT NULL,
                duration    REAL NOT NULL DEFAULT 0,
                created_at  TEXT NOT NULL,
                updated_at  TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_daw_recordings_owner
                ON daw_recordings(owner, updated_at);
            CREATE TABLE IF NOT EXISTS daw_analyses (
                id            TEXT PRIMARY KEY,
                project_id    TEXT NOT NULL,
                owner         TEXT NOT NULL,
                title         TEXT NOT NULL,
                overall_score INTEGER NOT NULL,
                grade         TEXT NOT NULL,
                report_json   TEXT NOT NULL,
                share_token   TEXT UNIQUE,
                created_at    TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_daw_analyses_owner
                ON daw_analyses(owner, created_at);
            """
        )
        db.ensure_column("daw_projects", "lyrics_json", "TEXT", con)


def _recordings_dir() -> Path:
    d = daw_dir() / "_recordings"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _project_dir(pid: str) -> Path:
    d = daw_dir() / pid
    d.mkdir(parents=True, exist_ok=True)
    return d


# ---------------------------------------------------------------- Model Status & Installer


def get_ai_models_status() -> dict:
    has_sep = bool(_find_binary("audio-separator") or _find_python_with_module("audio_separator"))
    has_demucs = bool(_find_binary("demucs") or _find_python_with_module("demucs"))
    has_whisper = bool(_find_python_with_module("faster_whisper") or _find_python_with_module("whisper") or _find_binary("whisper"))
    has_openai_whisper = bool(covers.api_key())

    if has_sep:
        active_sep = "audio_separator_roformer"
        active_sep_label = "KI-Modell: BS-RoFormer / MDX-Net (Studio-Qualität)"
    elif has_demucs:
        active_sep = "demucs_ai"
        active_sep_label = "KI-Modell: Demucs HTDemucs"
    else:
        active_sep = "dsp_spectral"
        active_sep_label = "Spektral-Fallback (kein KI-Trennmodell installiert)"

    if has_whisper:
        active_lyr = "local_whisper"
        active_lyr_label = "Lokale KI (Whisper)"
    elif has_openai_whisper:
        active_lyr = "openai_whisper"
        active_lyr_label = "OpenAI Whisper API"
    else:
        active_lyr = "manual"
        active_lyr_label = "Song-Text / Manuell (Whisper optional installierbar)"

    gpu_st = gpu_dsp.gpu_dsp_status()
    return {
        "audio_separator": has_sep,
        "demucs": has_demucs,
        "whisper": has_whisper,
        "openai_whisper": has_openai_whisper,
        "active_separator": active_sep,
        "active_separator_label": active_sep_label,
        "active_lyrics": active_lyr,
        "active_lyrics_label": active_lyr_label,
        "gpu_dsp": gpu_st,
        "last_separation": dict(_last_sep_info),
        "install": dict(_install_state),
    }


def _find_binary(name: str) -> str | None:
    rt = studio_runtime_dir()
    for rel in (f"Scripts/{name}.exe", f"Scripts/{name}", f"bin/{name}"):
        p = rt / rel
        if p.is_file():
            return str(p)
    return shutil.which(name)


def _run_model_install_worker() -> None:
    """Installiert audio-separator (BS-RoFormer/MDX-Net), imageio-ffmpeg, soundfile & faster-whisper in data/studio-runtime."""
    global _install_state
    try:
        rt = studio_runtime_dir()
        rt.mkdir(parents=True, exist_ok=True)

        py_exe = None
        for rel in ("Scripts/python.exe", "bin/python", "bin/python3"):
            if (rt / rel).is_file():
                py_exe = str(rt / rel)
                break

        uv = shutil.which("uv")
        if not py_exe:
            _install_state["progress"] = "Erstelle isolierte Studio-KI-Umgebung …"
            if uv:
                subprocess.run([uv, "venv", str(rt)], check=True, capture_output=True, timeout=180)
            else:
                subprocess.run([sys.executable, "-m", "venv", str(rt)], check=True, capture_output=True, timeout=180)
            for rel in ("Scripts/python.exe", "bin/python", "bin/python3"):
                if (rt / rel).is_file():
                    py_exe = str(rt / rel)
                    break
        if not py_exe:
            raise RuntimeError("Python in data/studio-runtime konnte nicht angelegt werden.")

        def _pip_install(pkgs: list[str], label: str) -> None:
            _install_state["progress"] = label
            if uv:
                cmd = [uv, "pip", "install", "--python", py_exe, *pkgs]
            else:
                cmd = [py_exe, "-m", "pip", "install", "--disable-pip-version-check", *pkgs]
            res = subprocess.run(cmd, capture_output=True, timeout=900)
            if res.returncode != 0:
                err = (res.stderr or res.stdout or b"").decode("utf-8", "replace")[-360:]
                raise RuntimeError(f"{label} fehlgeschlagen: {err}")

        ort_pkg = "onnxruntime-gpu" if shutil.which("nvidia-smi") else "onnxruntime"
        try:
            _pip_install(
                ["audio-separator", ort_pkg, "imageio-ffmpeg", "soundfile", "faster-whisper"],
                f"Installiere KI-Stemtrennung ({ort_pkg}) + ffmpeg + Whisper Lyrics-KI …",
            )
        except Exception:
            if ort_pkg == "onnxruntime-gpu":
                _pip_install(
                    ["audio-separator", "onnxruntime", "imageio-ffmpeg", "soundfile", "faster-whisper"],
                    "Installiere KI-Stemtrennung (CPU-Fallback) + ffmpeg + Whisper Lyrics-KI …",
                )
            else:
                raise

        # Zusätzlich Demucs (PyTorch CUDA-nativ!) installieren, damit die RTX 3080 garantiert trennt
        try:
            _pip_install(
                ["--no-deps", "demucs", "dora-search", "einops", "julius", "lameenc", "openunmix", "treetable", "submitit", "retrying"],
                "Installiere Demucs HTDemucs (PyTorch CUDA GPU-Stemtrennung) …",
            )
        except Exception as exc:
            log.warning("[SAL AI DAW] Demucs-Zusatzinstallation Hinweis: %s", exc)

        # ffmpeg-Pfad für Studio-Runtime sichern
        try:
            ff_res = subprocess.run([py_exe, "-c", "import imageio_ffmpeg; print(imageio_ffmpeg.get_ffmpeg_exe())"], capture_output=True, timeout=15)
            if ff_res.returncode == 0:
                ff_p = (ff_res.stdout or b"").decode("utf-8", "replace").strip().splitlines()[-1].strip()
                if ff_p:
                    (rt / "ffmpeg-path").write_text(ff_p + "\n", encoding="utf-8")
        except Exception:
            pass

        # Modell direkt vorab in studio-models/daw laden, damit der erste Song blitzschnell trennt
        _install_state["progress"] = "Lade UVR-MDX-NET-Inst_HQ_3.onnx herunter …"
        model_dir = str(studio_models_dir())
        dl_script = (
            "from audio_separator.separator import Separator; "
            f"s = Separator(model_file_dir={model_dir!r}); "
            "s.load_model('UVR-MDX-NET-Inst_HQ_3.onnx')"
        )
        res = subprocess.run([py_exe, "-c", dl_script], capture_output=True, timeout=600, env=_subprocess_env_with_ffmpeg())
        if res.returncode != 0:
            log.warning("Vorab-Download MDX-Modell Hinweis: %s", (res.stderr or b"").decode("utf-8", "replace")[-220:])

        _install_state.update(running=False, done=True, error="", progress="KI-Modelle (UVR-MDX-NET + Whisper) erfolgreich installiert! Klicke jetzt auf „🔄 Mit KI neu trennen“.")
    except Exception as exc:
        log.exception("Studio KI-Modellinstallation fehlgeschlagen")
        _install_state.update(running=False, done=False, error=str(exc), progress="")


# ---------------------------------------------------------------- Audio I/O


def _decode_to_wav_array(src_path: Path, target_sr: int = TARGET_SR) -> tuple[np.ndarray, int]:
    """Lädt WAV direkt oder dekodiert beliebige Audioformate via ffmpeg zu float32 Stereo [-1, 1]."""
    ffmpeg = _resolve_ffmpeg_path()
    use_path = src_path
    tmp_dir = None
    try:
        if src_path.suffix.lower() != ".wav":
            if not ffmpeg:
                raise RuntimeError("Für Nicht-WAV-Audiodateien wird ffmpeg benötigt.")
            tmp_dir = tempfile.TemporaryDirectory(prefix="sal-daw-dec-")
            use_path = Path(tmp_dir.name) / "decoded.wav"
            res = subprocess.run(
                [ffmpeg, "-y", "-i", str(src_path), "-ar", str(target_sr), "-ac", "2", "-c:a", "pcm_s16le", str(use_path)],
                capture_output=True,
                timeout=180,
            )
            if res.returncode != 0 or not use_path.is_file():
                err = (res.stderr or b"").decode("utf-8", "replace")[-240:]
                raise RuntimeError(f"Audio-Dekodierung fehlgeschlagen: {err}")

        try:
            with wave.open(str(use_path), "rb") as w:
                ch = w.getnchannels()
                sw = w.getsampwidth()
                sr = w.getframerate()
                n = w.getnframes()
                raw = w.readframes(n)
        except wave.Error:
            # z. B. 32-bit IEEE Float WAV (unknown format: 3) -> via ffmpeg in PCM16 dekodieren
            if not ffmpeg:
                raise
            if tmp_dir is None:
                tmp_dir = tempfile.TemporaryDirectory(prefix="sal-daw-dec-")
            use_path = Path(tmp_dir.name) / "decoded_pcm16.wav"
            res = subprocess.run(
                [ffmpeg, "-y", "-i", str(src_path), "-ar", str(target_sr), "-ac", "2", "-c:a", "pcm_s16le", str(use_path)],
                capture_output=True,
                timeout=180,
            )
            if res.returncode != 0 or not use_path.is_file():
                err = (res.stderr or b"").decode("utf-8", "replace")[-240:]
                raise RuntimeError(f"WAV-Float-Dekodierung fehlgeschlagen: {err}")
            with wave.open(str(use_path), "rb") as w:
                ch = w.getnchannels()
                sw = w.getsampwidth()
                sr = w.getframerate()
                n = w.getnframes()
                raw = w.readframes(n)

        if sw == 2:
            pcm = np.frombuffer(raw, dtype="<i2").astype(np.float32) / 32768.0
        elif sw == 4:
            pcm = np.frombuffer(raw, dtype="<i4").astype(np.float32) / 2147483648.0
        elif sw == 1:
            pcm = (np.frombuffer(raw, dtype=np.uint8).astype(np.float32) - 128.0) / 128.0
        else:
            if not ffmpeg:
                raise RuntimeError(f"Nicht unterstützte Sample-Breite: {sw * 8} Bit")
            tmp_dir = tmp_dir or tempfile.TemporaryDirectory(prefix="sal-daw-dec-")
            conv = Path(tmp_dir.name) / "conv.wav"
            subprocess.run(
                [ffmpeg, "-y", "-i", str(src_path), "-ar", str(target_sr), "-ac", "2", "-c:a", "pcm_s16le", str(conv)],
                capture_output=True,
                check=True,
                timeout=180,
            )
            return _decode_to_wav_array(conv, target_sr)

        pcm = pcm.reshape(-1, ch)
        if ch == 1:
            pcm = np.repeat(pcm, 2, axis=1)
        elif ch > 2:
            pcm = pcm[:, :2]

        if sr != target_sr and len(pcm) > 1:
            new_len = max(1, int(round(len(pcm) * target_sr / sr)))
            old_x = np.linspace(0.0, 1.0, len(pcm), endpoint=False)
            new_x = np.linspace(0.0, 1.0, new_len, endpoint=False)
            pcm = np.column_stack([np.interp(new_x, old_x, pcm[:, c]) for c in range(2)]).astype(np.float32)
            sr = target_sr

        return pcm, sr
    finally:
        if tmp_dir is not None:
            tmp_dir.cleanup()


def _write_wav(path: Path, audio: np.ndarray, sr: int = TARGET_SR) -> None:
    arr = np.asarray(audio, dtype=np.float32)
    if arr.ndim == 1:
        arr = np.column_stack([arr, arr])
    arr = np.clip(arr, -1.0, 1.0)
    pcm16 = np.round(arr * 32767.0).astype("<i2")
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as w:
        w.setnchannels(arr.shape[1])
        w.setsampwidth(2)
        w.setframerate(sr)
        w.writeframes(pcm16.tobytes())


def _rms(x: np.ndarray) -> float:
    if x.size == 0:
        return 0.0
    return float(np.sqrt(np.mean(np.square(x.astype(np.float64))) + 1e-12))


def _db(val: float) -> float:
    return round(20.0 * math.log10(max(val, 1e-6)), 1)


# ---------------------------------------------------------------- AI Stem Separation (3 Tiers)


def _separate_with_audio_separator(src_wav: Path, out_dir: Path) -> tuple[Path, Path, str] | None:
    """Tier 1: Beste KI-Stemtrennung mit audio-separator (BS-RoFormer / UVR-MDX-NET-Inst_HQ_3) inkl. CUDA-GPU."""
    py = _find_python_with_module("audio_separator")
    if not py:
        log.warning("[SAL AI DAW] audio-separator nicht installiert (kein Python-Modul gefunden).")
        return None

    model_dir = str(studio_models_dir())
    # Reihenfolge: zuerst lokal vorhandene Modelle, dann UVR-MDX-NET-Inst_HQ_3.onnx & BS-RoFormer
    ordered_models: list[str] = []
    for cand in PREFERRED_SEPARATOR_MODELS:
        if (studio_models_dir() / cand).is_file():
            ordered_models.append(cand)
    for cand in ("UVR-MDX-NET-Inst_HQ_3.onnx", "model_bs_roformer_ep_317_sdr_12.9755.ckpt", "UVR_MDXNET_KARA_2.onnx"):
        if cand not in ordered_models:
            ordered_models.append(cand)

    script = (
        "import sys, json, inspect\n"
        "from audio_separator.separator import Separator\n"
        "src, out_dir, model_dir, model_name = sys.argv[1], sys.argv[2], sys.argv[3], sys.argv[4]\n"
        "try:\n"
        "    import onnxruntime as ort\n"
        "    print('SEP_ORT_PROVIDERS:' + json.dumps(ort.get_available_providers()), file=sys.stderr)\n"
        "except Exception:\n"
        "    pass\n"
        "try:\n"
        "    import torch\n"
        "    print('SEP_TORCH_CUDA:' + str(torch.cuda.is_available()), file=sys.stderr)\n"
        "except Exception:\n"
        "    pass\n"
        "kw = {'output_dir': out_dir, 'output_format': 'WAV', 'model_file_dir': model_dir}\n"
        "sig = inspect.signature(Separator.__init__)\n"
        "if 'use_autocast' in sig.parameters:\n"
        "    kw['use_autocast'] = True\n"
        "sep = Separator(**kw)\n"
        "sep.load_model(model_filename=model_name)\n"
        "files = sep.separate(src)\n"
        "print('SEP_FILES:' + json.dumps(files))\n"
    )
    env = _subprocess_env_with_ffmpeg(py)
    for chosen_model in ordered_models[:2]:
        try:
            log.info("[SAL AI DAW] Starte KI-Stemtrennung mit %s (Python: %s) …", chosen_model, py)
            res = subprocess.run(
                [py, "-c", script, str(src_wav), str(out_dir), model_dir, chosen_model],
                capture_output=True,
                timeout=600,
                env=env,
            )
            stderr_txt = (res.stderr or b"").decode("utf-8", "replace")
            if res.returncode != 0:
                log.warning("[SAL AI DAW] audio-separator (%s) fehlgeschlagen (rc=%s): %s", chosen_model, res.returncode, stderr_txt[-400:])
                continue

            wavs = list(out_dir.glob("*.wav"))
            inst = next((p for p in wavs if "instrumental" in p.name.lower() or "no_vocals" in p.name.lower()), None)
            vox = next((p for p in wavs if "vocal" in p.name.lower() and p != inst), None)
            if inst and vox and inst.is_file() and vox.is_file():
                tag = "roformer_ai" if "roformer" in chosen_model.lower() else "mdx_ai"
                log.info("[SAL AI DAW] KI-Stemtrennung erfolgreich (%s). Info: %s", tag, " | ".join(ln for ln in stderr_txt.splitlines() if "SEP_" in ln))
                return inst, vox, tag
            log.warning("[SAL AI DAW] audio-separator lieferte keine Inst/Vocal-Dateien (%s).", [p.name for p in wavs])
        except Exception as exc:
            log.warning("[SAL AI DAW] audio-separator (%s) übersprungen: %s", chosen_model, exc)
    return None


def _separate_with_demucs(src_wav: Path, out_dir: Path) -> tuple[Path, Path] | None:
    """Tier 2: Hochwertige KI-Stemtrennung mit Demucs (htdemucs --two-stems=vocals)."""
    demucs_bin = _find_binary("demucs")
    py = _find_python_with_module("demucs")
    if not demucs_bin and not py:
        return None

    # Falls torchaudio fehlt, aber demucs + soundfile/wave da sind -> eigener Python-Wrapper ohne torchaudio.save!
    if py:
        script = (
            "import sys, wave, numpy as np, torch\n"
            "from demucs.pretrained import get_model\n"
            "from demucs.apply import apply_model\n"
            "src, out_inst, out_vox = sys.argv[1], sys.argv[2], sys.argv[3]\n"
            "with wave.open(src, 'rb') as w:\n"
            "    ch, sr, n = w.getnchannels(), w.getframerate(), w.getnframes()\n"
            "    pcm = np.frombuffer(w.readframes(n), dtype='<i2').reshape(-1, ch).astype(np.float32) / 32768.0\n"
            "if ch == 1: pcm = np.repeat(pcm, 2, axis=1)\n"
            "device = 'cuda' if torch.cuda.is_available() else 'cpu'\n"
            "print('DEMUCS_DEVICE:' + device + ('|' + torch.cuda.get_device_name(0) if device == 'cuda' else ''), file=sys.stderr)\n"
            "model = get_model('htdemucs').to(device)\n"
            "wav = torch.from_numpy(pcm.T).unsqueeze(0).to(device)\n"
            "ref = wav.mean(0)\n"
            "wav = (wav - ref.mean()) / (ref.std() + 1e-8)\n"
            "with torch.no_grad():\n"
            "    sources = apply_model(model, wav, shifts=1, split=True, overlap=0.25, progress=False)[0]\n"
            "sources = sources * (ref.std() + 1e-8) + ref.mean()\n"
            "v_idx = model.sources.index('vocals')\n"
            "vox = sources[v_idx].cpu().numpy().T\n"
            "inst = sum(sources[i] for i in range(len(model.sources)) if i != v_idx).cpu().numpy().T\n"
            "def save(p, a):\n"
            "    a = np.clip(a, -1.0, 1.0)\n"
            "    with wave.open(p, 'wb') as w:\n"
            "        w.setnchannels(2); w.setsampwidth(2); w.setframerate(sr)\n"
            "        w.writeframes(np.round(a * 32767.0).astype('<i2').tobytes())\n"
            "save(out_inst, inst); save(out_vox, vox)\n"
        )
        inst_p = out_dir / "demucs_inst.wav"
        vox_p = out_dir / "demucs_vox.wav"
        try:
            res = subprocess.run(
                [py, "-c", script, str(src_wav), str(inst_p), str(vox_p)],
                capture_output=True,
                timeout=480,
                env=_subprocess_env_with_ffmpeg(py),
            )
            if res.returncode == 0 and inst_p.is_file() and vox_p.is_file():
                dev_info = " | ".join(ln for ln in (res.stderr or b"").decode("utf-8", "replace").splitlines() if "DEMUCS_DEVICE:" in ln)
                log.info("[SAL AI DAW] Demucs HTDemucs Trennung erfolgreich (%s).", dev_info or "ok")
                return inst_p, vox_p
            log.warning("[SAL AI DAW] Demucs-Python-Wrapper fehlgeschlagen (rc=%s): %s", res.returncode, (res.stderr or b"").decode("utf-8", "replace")[-300:])
        except Exception as exc:
            log.warning("[SAL AI DAW] Demucs-Python-Wrapper übersprungen (%s)", exc)

    if demucs_bin:
        try:
            res = subprocess.run(
                [demucs_bin, "--two-stems=vocals", "-n", "htdemucs", "-o", str(out_dir), str(src_wav)],
                capture_output=True,
                timeout=480,
            )
            if res.returncode == 0:
                vocals = next(out_dir.rglob("vocals.wav"), None)
                no_vocals = next(out_dir.rglob("no_vocals.wav"), None)
                if vocals and no_vocals and vocals.is_file() and no_vocals.is_file():
                    return no_vocals, vocals
        except Exception as exc:
            log.info("Demucs-CLI übersprungen (%s)", exc)
    return None


def _separate_dsp_spectral(stereo: np.ndarray, sr: int) -> tuple[np.ndarray, np.ndarray]:
    """Tier 3 (Fallback ohne KI-Modell): Verbesserte Mid/Side-Wiener-Maske in NumPy."""
    n_samples = len(stereo)
    n_fft = 2048
    hop = 512
    win = np.hanning(n_fft).astype(np.float32)

    pad = n_fft
    sig = np.pad(stereo, ((pad, pad), (0, 0)), mode="constant")
    n_frames = 1 + (len(sig) - n_fft) // hop
    freqs = np.fft.rfftfreq(n_fft, d=1.0 / sr)

    # Gesangs-Frequenzgewicht (150 Hz .. 8.5 kHz)
    low_w = 1.0 / (1.0 + np.exp(-(freqs - 165.0) / 24.0))
    high_w = 1.0 / (1.0 + np.exp((freqs - 8400.0) / 700.0))
    vocal_band = (low_w * high_w).astype(np.float32)

    inst_out = np.zeros_like(sig, dtype=np.float32)
    vox_out = np.zeros_like(sig, dtype=np.float32)
    win_acc = np.zeros(len(sig), dtype=np.float32)
    win2 = win * win

    for i in range(n_frames):
        s = i * hop
        e = s + n_fft
        L = np.fft.rfft(sig[s:e, 0] * win)
        R = np.fft.rfft(sig[s:e, 1] * win)
        M = 0.5 * (L + R)
        S = 0.5 * (L - R)

        mag_m = np.abs(M)
        mag_s = np.abs(S)
        # Schärfere 2-Stufen Center-Vocal-Unterdrückung (entfernt auch Hall-Ränder im Sprachband)
        center_ratio = np.clip((mag_m - 0.72 * mag_s) / (mag_m + mag_s + 1e-7), 0.0, 1.0)
        vox_mask = np.clip((center_ratio ** 0.92) * vocal_band * 0.99, 0.0, 0.995)

        V = M * vox_mask
        # Im Kern-Sprachband (280 Hz – 4.2 kHz) zusätzliche sanfte Stereo-Hall-Dämpfung, wenn Vocals dominieren
        core_band = ((freqs >= 280.0) & (freqs <= 4200.0)).astype(np.float32)
        reverb_damp = 1.0 - (0.35 * (vox_mask ** 1.4) * core_band)
        inst_L = (L - V) * reverb_damp
        inst_R = (R - V) * reverb_damp

        vox_t = np.fft.irfft(V, n_fft).astype(np.float32) * win
        inst_l_t = np.fft.irfft(inst_L, n_fft).astype(np.float32) * win
        inst_r_t = np.fft.irfft(inst_R, n_fft).astype(np.float32) * win

        vox_out[s:e, 0] += vox_t
        vox_out[s:e, 1] += vox_t
        inst_out[s:e, 0] += inst_l_t
        inst_out[s:e, 1] += inst_r_t
        win_acc[s:e] += win2

    norm = np.maximum(win_acc, 1e-6)[:, None]
    inst_out = (inst_out / norm)[pad : pad + n_samples]
    vox_out = (vox_out / norm)[pad : pad + n_samples]

    for arr in (inst_out, vox_out):
        pk = float(np.max(np.abs(arr))) if arr.size else 0.0
        if pk > 0.96:
            arr *= 0.96 / pk
    return inst_out, vox_out


def separate_song_stems(src_path: Path, project_dir: Path) -> tuple[str, np.ndarray, np.ndarray, np.ndarray, int]:
    """Zerlegt einen Song in original.wav, instrumental.wav und vocals.wav (RoFormer/MDX -> Demucs -> Spektral)."""
    stereo, sr = _decode_to_wav_array(src_path, TARGET_SR)
    orig_wav = project_dir / "original.wav"
    inst_wav = project_dir / "instrumental.wav"
    vox_wav = project_dir / "vocals.wav"
    _write_wav(orig_wav, stereo, sr)

    # 1. PyTorch CUDA-native KI-Trennung: Demucs HTDemucs (läuft direkt auf RTX 3080 CUDA ohne ONNX-CUDA13-Konflikt!)
    _last_sep_info.update(mode="", device="", error="")
    gpu_ready = gpu_dsp.gpu_dsp_status().get("available", False)
    if gpu_ready:
        with tempfile.TemporaryDirectory(prefix="sal-demucs-") as tmp:
            demucs_res = _separate_with_demucs(orig_wav, Path(tmp))
            if demucs_res is not None:
                d_inst, d_vox = demucs_res
                inst_arr, _ = _decode_to_wav_array(d_inst, sr)
                vox_arr, _ = _decode_to_wav_array(d_vox, sr)
                _write_wav(inst_wav, inst_arr, sr)
                _write_wav(vox_wav, vox_arr, sr)
                _last_sep_info.update(mode="demucs_ai", device="cuda/pytorch", error="")
                return "demucs_ai", stereo, inst_arr, vox_arr, sr

    # 2. Beste ONNX/RoFormer KI-Trennung: audio-separator (BS-RoFormer / UVR-MDX-NET)
    with tempfile.TemporaryDirectory(prefix="sal-sep-") as tmp:
        sep_res = _separate_with_audio_separator(orig_wav, Path(tmp))
        if sep_res is not None:
            d_inst, d_vox, tag = sep_res
            inst_arr, _ = _decode_to_wav_array(d_inst, sr)
            vox_arr, _ = _decode_to_wav_array(d_vox, sr)
            _write_wav(inst_wav, inst_arr, sr)
            _write_wav(vox_wav, vox_arr, sr)
            _last_sep_info.update(mode=tag, device="cuda/onnx" if gpu_ready else "cpu/onnx", error="")
            return tag, stereo, inst_arr, vox_arr, sr

    # 3. Demucs Fallback (auch auf CPU, falls gpu_ready=False war)
    if not gpu_ready:
        with tempfile.TemporaryDirectory(prefix="sal-demucs-") as tmp:
            demucs_res = _separate_with_demucs(orig_wav, Path(tmp))
            if demucs_res is not None:
                d_inst, d_vox = demucs_res
                inst_arr, _ = _decode_to_wav_array(d_inst, sr)
                vox_arr, _ = _decode_to_wav_array(d_vox, sr)
                _write_wav(inst_wav, inst_arr, sr)
                _write_wav(vox_wav, vox_arr, sr)
                _last_sep_info.update(mode="demucs_ai", device="cpu/pytorch", error="")
                return "demucs_ai", stereo, inst_arr, vox_arr, sr

    # 3. Fallback: Spektrale Mid/Side-Trennung
    log.warning(
        "[SAL AI DAW] WARNUNG: Weder audio-separator noch demucs konnten genutzt werden -> CPU-Spektral-Fallback! "
        "Bitte im Studio auf 'KI-Modelle installieren' klicken oder auf dem Server 'bash scripts/install-studio-models.sh --daw' ausführen."
    )
    _last_sep_info.update(
        mode="dsp_spectral",
        device="cpu",
        error="Kein KI-Trennmodell aktiv (audio-separator/demucs nicht installiert oder fehlgeschlagen). Bitte 'KI-Modelle installieren' ausführen.",
    )
    inst_arr, vox_arr = _separate_dsp_spectral(stereo, sr)
    _write_wav(inst_wav, inst_arr, sr)
    _write_wav(vox_wav, vox_arr, sr)
    return "dsp_spectral", stereo, inst_arr, vox_arr, sr


# ---------------------------------------------------------------- Musical Analysis (BPM, Key, Energy)


def _parse_keyscale(text: str | None) -> tuple[int, str, str] | None:
    if not text:
        return None
    s = text.strip()
    parts = s.replace("-", " ").split()
    if not parts:
        return None
    raw_root = parts[0].upper()
    root_name = NOTE_ALIASES.get(raw_root, raw_root)
    if root_name not in NOTE_NAMES:
        return None
    root_idx = NOTE_NAMES.index(root_name)
    rest = " ".join(parts[1:]).lower()
    mode = "minor" if any(k in rest for k in ("min", "moll", "m")) and "maj" not in rest and "dur" not in rest else "major"
    label = f"{root_name} {'Moll' if mode == 'minor' else 'Dur'}"
    return root_idx, mode, label


def _detect_bpm(mono: np.ndarray, sr: int) -> int:
    if len(mono) < sr * 4:
        return 110
    seg = mono[: min(len(mono), sr * 60)]
    hop = 512
    n_frames = len(seg) // hop
    frames = seg[: n_frames * hop].reshape(n_frames, hop)
    energy = np.sqrt(np.mean(frames * frames, axis=1) + 1e-10)
    onset = np.maximum(0.0, np.diff(energy, prepend=energy[0]))
    onset -= np.mean(onset)
    if float(np.std(onset)) < 1e-6:
        return 110

    fps = sr / hop
    min_lag = max(1, int(round(fps * 60.0 / 185.0)))
    max_lag = min(len(onset) // 2, int(round(fps * 60.0 / 65.0)))
    if max_lag <= min_lag:
        return 110

    corr = np.correlate(onset, onset, mode="full")[len(onset) - 1 :]
    window = corr[min_lag : max_lag + 1]
    best_lag = min_lag + int(np.argmax(window))
    bpm = int(round(60.0 * fps / best_lag))
    while bpm < 72:
        bpm *= 2
    while bpm > 176:
        bpm = int(round(bpm / 2))
    return bpm


def _detect_key(mono: np.ndarray, sr: int) -> tuple[int, str, str]:
    seg = mono[: min(len(mono), sr * 45)]
    n_fft = 4096
    hop = 2048
    if len(seg) < n_fft:
        return 0, "major", "C Dur"

    win = np.hanning(n_fft).astype(np.float32)
    freqs = np.fft.rfftfreq(n_fft, d=1.0 / sr)
    valid = (freqs >= 65.0) & (freqs <= 2400.0)
    v_freqs = freqs[valid]
    midi_bins = np.round(69.0 + 12.0 * np.log2(v_freqs / 440.0)).astype(int) % 12

    chroma = np.zeros(12, dtype=np.float64)
    n_frames = 1 + (len(seg) - n_fft) // hop
    step = max(1, n_frames // 240)
    for i in range(0, n_frames, step):
        s = i * hop
        spec = np.abs(np.fft.rfft(seg[s : s + n_fft] * win))[valid]
        np.add.at(chroma, midi_bins, spec)

    if chroma.sum() <= 1e-9:
        return 0, "major", "C Dur"
    chroma = (chroma - chroma.mean()) / (chroma.std() + 1e-9)

    best_score = -1e9
    best_root = 0
    best_mode = "major"
    for r in range(12):
        maj_prof = np.roll(_KS_MAJOR, r)
        min_prof = np.roll(_KS_MINOR, r)
        s_maj = float(np.dot(chroma, (maj_prof - maj_prof.mean()) / (maj_prof.std() + 1e-9)))
        s_min = float(np.dot(chroma, (min_prof - min_prof.mean()) / (min_prof.std() + 1e-9)))
        if s_maj > best_score:
            best_score, best_root, best_mode = s_maj, r, "major"
        if s_min > best_score:
            best_score, best_root, best_mode = s_min, r, "minor"

    label = f"{NOTE_NAMES[best_root]} {'Moll' if best_mode == 'minor' else 'Dur'}"
    return best_root, best_mode, label


def analyze_song(
    orig: np.ndarray,
    inst: np.ndarray,
    vox: np.ndarray,
    sr: int,
    meta_hint: dict | None = None,
) -> dict:
    meta_hint = meta_hint or {}
    mono = orig.mean(axis=1)
    inst_mono = inst.mean(axis=1)
    vox_mono = vox.mean(axis=1)

    bpm = int(meta_hint.get("bpm") or 0)
    if bpm < 50 or bpm > 220:
        bpm = _detect_bpm(inst_mono, sr)

    parsed_key = _parse_keyscale(meta_hint.get("keyscale"))
    if parsed_key:
        root_idx, mode, key_label = parsed_key
    else:
        root_idx, mode, key_label = _detect_key(inst_mono, sr)

    seg = inst_mono[: min(len(inst_mono), sr * 30)]
    spec = np.abs(np.fft.rfft(seg * np.hanning(len(seg)))) if len(seg) > 16 else np.ones(8)
    freqs = np.fft.rfftfreq(len(seg), d=1.0 / sr) if len(seg) > 16 else np.linspace(0, sr / 2, 8)
    centroid_hz = float(np.sum(freqs * spec) / (np.sum(spec) + 1e-9))

    inst_rms = _rms(inst_mono)
    vox_rms = _rms(vox_mono)
    orig_rms = _rms(mono)
    vocal_ratio = vox_rms / (inst_rms + 1e-6)

    caption = str(meta_hint.get("caption") or meta_hint.get("style") or "").lower()
    is_ballad = bpm <= 92 or any(k in caption for k in ("ballad", "ambient", "dreamy", "slow", "acoustic", "piano", "cinematic"))
    is_energetic = bpm >= 122 or any(k in caption for k in ("dance", "house", "techno", "edm", "pop", "rock", "trap", "hip hop", "rap"))
    mood = "ballade" if is_ballad else ("energetic" if is_energetic else "balanced")

    return {
        "duration": round(len(mono) / sr, 2),
        "sample_rate": sr,
        "bpm": bpm,
        "key_root": root_idx,
        "key_name": NOTE_NAMES[root_idx],
        "key_mode": mode,
        "key_label": key_label,
        "spectral_centroid_hz": round(centroid_hz, 1),
        "inst_rms": round(inst_rms, 5),
        "vox_rms": round(vox_rms, 5),
        "orig_rms": round(orig_rms, 5),
        "inst_db": _db(inst_rms),
        "vox_db": _db(vox_rms),
        "vocal_presence_ratio": round(vocal_ratio, 3),
        "mood": mood,
        "caption": meta_hint.get("caption") or "",
    }


# ---------------------------------------------------------------- AI Timing & Latency Auto-Sync


def _onset_envelope(mono: np.ndarray, sr: int, hop: int = 220) -> np.ndarray:
    """5 ms Onset- & Energie-Hüllkurve (ideal für präzise Vocal-Timing-Korrelation)."""
    n_frames = len(mono) // hop
    if n_frames < 8:
        return np.zeros(1, dtype=np.float64)
    frames = mono[: n_frames * hop].reshape(n_frames, hop).astype(np.float64)
    rms = np.sqrt(np.mean(frames * frames, axis=1) + 1e-10)
    onset = np.maximum(0.0, np.diff(rms, prepend=rms[0]))
    env = 0.55 * (rms / (np.max(rms) + 1e-9)) + 0.45 * (onset / (np.max(onset) + 1e-9))
    env -= np.mean(env)
    return env


def detect_vocal_timing_offset_ms(
    user_vox: np.ndarray,
    orig_vox: np.ndarray,
    inst: np.ndarray,
    sr: int = TARGET_SR,
) -> tuple[float, float]:
    """Ermittelt per KI/Kreuzkorrelation, um wie viele ms die eigene Stimme hinterherhinkt.

    Rückgabe: (recommended_offset_ms, confidence 0..1)
    Negativer Wert (z.B. -120 ms) bedeutet: Stimme kam 120 ms zu spät -> nach vorne ziehen!
    """
    n = min(len(user_vox), max(len(orig_vox), len(inst)))
    if n < sr * 1.5:
        return 0.0, 0.0

    hop = 220  # ~5 ms Auflösung bei 44.1 kHz
    u_mono = user_vox[:n].mean(axis=1)
    # Referenz: Original-Vocals (wenn stark vorhanden), sonst Instrumental-Beat
    ref_src = orig_vox[:n].mean(axis=1) if _rms(orig_vox[:n]) > 0.015 else inst[:n].mean(axis=1)

    u_env = _onset_envelope(u_mono, sr, hop)
    r_env = _onset_envelope(ref_src, sr, hop)
    m = min(len(u_env), len(r_env))
    if m < 40:
        return 0.0, 0.0
    u_env, r_env = u_env[:m], r_env[:m]

    u_norm = float(np.linalg.norm(u_env))
    r_norm = float(np.linalg.norm(r_env))
    if u_norm < 1e-6 or r_norm < 1e-6:
        return 0.0, 0.0

    # Suchbereich: -420 ms (Stimme zu spät -> nach vorne ziehen) bis +180 ms (Stimme zu früh)
    fps = sr / hop
    max_back = int(round(0.42 * fps))   # Stimme kam später als Referenz
    max_fwd = int(round(0.18 * fps))    # Stimme kam früher als Referenz

    best_lag = 0
    best_score = -1.0
    for lag in range(-max_back, max_fwd + 1):
        # lag < 0 => u wird um |lag| nach links (früher) geschoben, d.h. u[|lag|:] mit r[:-|lag|] vergleichen
        if lag < 0:
            k = -lag
            a, b = u_env[k:], r_env[:-k]
        elif lag > 0:
            k = lag
            a, b = u_env[:-k], r_env[k:]
        else:
            a, b = u_env, r_env
        if len(a) < 20:
            continue
        score = float(np.dot(a, b) / (np.linalg.norm(a) * np.linalg.norm(b) + 1e-9))
        # Sanftes Prior-Gewicht für typische Browser-Aufnahmelatenz (-180 ms .. 0 ms)
        if -int(0.22 * fps) <= lag <= 0:
            score *= 1.03
        if score > best_score:
            best_score = score
            best_lag = lag

    offset_ms = round((best_lag / fps) * 1000.0, 1)
    confidence = round(max(0.0, min(1.0, best_score)), 2)
    # Nur korrigieren, wenn Korrelation plausibel ist
    if confidence < 0.14:
        return 0.0, confidence
    return offset_ms, confidence


def shift_audio_ms(audio: np.ndarray, offset_ms: float, sr: int = TARGET_SR) -> np.ndarray:
    """Verschiebt ein Audiosignal exakt um offset_ms (negativ = nach vorne ziehen / früher abspielen)."""
    shift = int(round(sr * offset_ms / 1000.0))
    if shift == 0 or audio.size == 0:
        return audio.copy()
    out = np.zeros_like(audio, dtype=np.float32)
    n = len(audio)
    if shift < 0:
        k = min(-shift, n)
        out[: n - k] = audio[k:]
    else:
        k = min(shift, n)
        out[k:] = audio[: n - k]
    return out


# ---------------------------------------------------------------- Automatic Lyrics (DB + Whisper AI)


def _distribute_lyrics_lines(raw_text: str, total_dur: float, vox: np.ndarray | None = None, sr: int = TARGET_SR) -> list[dict]:
    """Wandelt vorhandenen Songtext in zeitlich verteilte Karaoke-Zeilen um."""
    lines = []
    for ln in raw_text.splitlines():
        s = ln.strip()
        if not s or s.lower() == "[instrumental]":
            continue
        lines.append(s)
    if not lines:
        return []

    start_sec = 0.0
    end_sec = max(1.0, total_dur)
    if vox is not None and len(vox) > sr:
        mono = vox.mean(axis=1)
        hop = sr // 10
        nf = len(mono) // hop
        env = np.sqrt(np.mean(mono[: nf * hop].reshape(nf, hop) ** 2, axis=1) + 1e-12)
        thresh = max(0.01, float(np.max(env)) * 0.15)
        active = np.where(env > thresh)[0]
        if len(active) > 2:
            start_sec = max(0.0, active[0] * 0.1 - 0.5)
            end_sec = min(total_dur, active[-1] * 0.1 + 1.0)

    span = max(2.0, end_sec - start_sec)
    step = span / len(lines)
    segs = []
    for i, text in enumerate(lines):
        t0 = round(start_sec + i * step, 2)
        t1 = round(start_sec + (i + 1) * step, 2)
        segs.append({"start": t0, "end": t1, "text": text})
    return segs


def _is_hallucinated_lyrics(lines: list[str]) -> bool:
    """Erkennt typische KI-Wiederholungsschleifen (z. B. 'Sobri, wir areit' x 40)."""
    content = [re.sub(r"\s+", " ", ln).strip().lower() for ln in lines if ln.strip() and not re.fullmatch(r"\[[^\]]+\]", ln.strip())]
    if not content:
        return True
    if len(content) >= 6:
        unique_ratio = len(set(content)) / len(content)
        if unique_ratio < 0.35:
            return True
    # Prüfen ob eine einzelne Zeile übermäßig oft identisch vorkommt
    from collections import Counter
    counts = Counter(content)
    top_line, top_cnt = counts.most_common(1)[0]
    if len(content) >= 5 and top_cnt >= max(5, int(len(content) * 0.55)):
        return True
    return False


def _clean_lyrics_segments(segs: list[dict]) -> list[dict]:
    """Entfernt Halluzinations-Wiederholungen aus erkannten Lyrics-Segmenten."""
    cleaned: list[dict] = []
    repeat_run = 0
    prev_norm = ""
    for s in segs:
        txt = re.sub(r"\s+", " ", str(s.get("text") or "")).strip()
        if not txt:
            continue
        norm = txt.lower()
        if norm == prev_norm and not re.fullmatch(r"\[[^\]]+\]", txt):
            repeat_run += 1
            if repeat_run >= 2:
                continue
        else:
            repeat_run = 0
            prev_norm = norm
        cleaned.append({"start": round(float(s["start"]), 2), "end": round(float(s["end"]), 2), "text": txt})
    if _is_hallucinated_lyrics([c["text"] for c in cleaned]):
        return []
    return cleaned


def _transcribe_with_faster_whisper(vox_wav: Path, lang: str = "") -> list[dict] | None:
    py = _find_python_with_module("faster_whisper")
    if not py:
        return None
    model_dir = str(studio_models_dir() / "whisper")
    script = (
        "import sys, json, wave, numpy as np\n"
        "from faster_whisper import WhisperModel\n"
        "wav, lang, mdir = sys.argv[1], sys.argv[2], sys.argv[3]\n"
        "# WAV direkt als 16kHz float32 NumPy-Array laden (umgeht PyAV metadata_errors Bug komplett!)\n"
        "with wave.open(wav, 'rb') as wf:\n"
        "    ch, sr, n = wf.getnchannels(), wf.getframerate(), wf.getnframes()\n"
        "    pcm = np.frombuffer(wf.readframes(n), dtype='<i2').reshape(-1, ch).astype(np.float32) / 32768.0\n"
        "mono = pcm.mean(axis=1) if ch > 1 else pcm[:, 0]\n"
        "if sr != 16000 and len(mono) > 1:\n"
        "    new_n = max(1, int(round(len(mono) * 16000.0 / sr)))\n"
        "    mono = np.interp(np.linspace(0.0, 1.0, new_n, endpoint=False), np.linspace(0.0, 1.0, len(mono), endpoint=False), mono).astype(np.float32)\n"
        "model = None\n"
        "for dev, ctype in (('cuda', 'float16'), ('cuda', 'int8_float16'), ('cpu', 'int8')):\n"
        "    try:\n"
        "        model = WhisperModel('small', device=dev, compute_type=ctype, download_root=mdir)\n"
        "        print(f'WHISPER_DEV:{dev}/{ctype}', file=sys.stderr)\n"
        "        break\n"
        "    except Exception as e:\n"
        "        print(f'WHISPER_TRY_ERR:{dev}/{ctype}:{e}', file=sys.stderr)\n"
        "if model is None:\n"
        "    raise RuntimeError('WhisperModel konnte weder auf CUDA noch auf CPU geladen werden.')\n"
        "kw = {\n"
        "    'vad_filter': True,\n"
        "    'condition_on_previous_text': False,\n"
        "    'no_speech_threshold': 0.6,\n"
        "    'compression_ratio_threshold': 2.0,\n"
        "    'log_prob_threshold': -1.0,\n"
        "    'beam_size': 5,\n"
        "}\n"
        "if lang: kw['language'] = lang\n"
        "segs, info = model.transcribe(mono, **kw)\n"
        "out = [{'start': round(s.start, 2), 'end': round(s.end, 2), 'text': s.text.strip()} for s in segs if s.text.strip()]\n"
        "print('LYRICS_JSON:' + json.dumps({'language': info.language, 'segments': out}, ensure_ascii=False))\n"
    )
    try:
        res = subprocess.run(
            [py, "-c", script, str(vox_wav), lang, model_dir],
            capture_output=True,
            timeout=360,
            env=_subprocess_env_with_ffmpeg(py),
        )
        if res.returncode != 0:
            log.warning("[SAL AI DAW] faster-whisper fehlgeschlagen: %s", (res.stderr or b"").decode("utf-8", "replace")[-360:])
            return None
        for line in (res.stdout or b"").decode("utf-8", "replace").splitlines():
            if line.startswith("LYRICS_JSON:"):
                data = json.loads(line[len("LYRICS_JSON:") :])
                return _clean_lyrics_segments(data.get("segments") or [])
    except Exception as exc:
        log.warning("[SAL AI DAW] faster-whisper übersprungen (%s)", exc)
    return None


def _transcribe_with_openai_whisper(vox_wav: Path, lang: str = "") -> list[dict] | None:
    key = covers.api_key()
    if not key or not vox_wav.is_file():
        return None
    try:
        data = {"model": "whisper-1", "response_format": "verbose_json"}
        if lang:
            data["language"] = lang
        with httpx.Client(timeout=180.0) as client:
            with vox_wav.open("rb") as f:
                res = client.post(
                    "https://api.openai.com/v1/audio/transcriptions",
                    headers={"Authorization": f"Bearer {key}"},
                    data=data,
                    files={"file": ("vocals.wav", f, "audio/wav")},
                )
        if res.status_code >= 400:
            return None
        payload = res.json()
        segs = payload.get("segments") or []
        out = [
            {"start": round(float(s["start"]), 2), "end": round(float(s["end"]), 2), "text": str(s["text"]).strip()}
            for s in segs
            if str(s.get("text", "")).strip()
        ]
        if not out and payload.get("text"):
            return [{"start": 0.0, "end": 10.0, "text": str(payload["text"]).strip()}]
        return out
    except Exception as exc:
        log.warning("OpenAI Whisper fehlgeschlagen: %s", exc)
    return None


def _transcribe_with_ace_understand(vox_wav: Path) -> list[dict] | None:
    """Nutzt den bereits laufenden lokalen ace-server (/understand) als Lyrics-Erkennung ohne extra Whisper!"""
    try:
        settings = db.get_settings()
        lm_url = (settings.get("lm_url") or settings.get("server_url") or "").rstrip("/")
        if not lm_url or not vox_wav.is_file():
            return None
        with httpx.Client(timeout=120.0) as c:
            with vox_wav.open("rb") as f:
                r = c.post(f"{lm_url}/understand", files={"audio": ("vocals.wav", f, "audio/wav")})
            if r.status_code >= 400:
                return None
            job_id = str(r.json().get("id") or "")
            if not job_id:
                return None
            import time as _time
            deadline = _time.monotonic() + 90.0
            while _time.monotonic() < deadline:
                st = c.get(f"{lm_url}/job", params={"id": job_id})
                if st.status_code >= 400:
                    return None
                status = str(st.json().get("status", "")).lower()
                if status == "done":
                    res = c.get(f"{lm_url}/job", params={"id": job_id, "result": 1})
                    if res.status_code >= 400:
                        return None
                    from .engines import _extract_json
                    data = _extract_json(res)
                    if isinstance(data, list) and data:
                        data = data[0]
                    lyrics = str((data or {}).get("lyrics") or "").strip()
                    if lyrics and lyrics.lower() != "[instrumental]":
                        raw_lines = [ln.strip() for ln in lyrics.splitlines() if ln.strip()]
                        if _is_hallucinated_lyrics(raw_lines):
                            log.info("ace-server /understand lieferte eine Wiederholungsschleife und wurde verworfen.")
                            return None
                        vox_arr, sr = _decode_to_wav_array(vox_wav, TARGET_SR)
                        dur = len(vox_arr) / sr
                        return _clean_lyrics_segments(_distribute_lyrics_lines(lyrics, dur, vox_arr, sr))
                    return None
                if any(w in status for w in ("err", "fail", "cancel")):
                    return None
                _time.sleep(1.2)
    except Exception as exc:
        log.info("ace-server /understand Lyrics-Fallback übersprungen: %s", exc)
    return None


def auto_detect_lyrics(vox_wav: Path, total_dur: float, fallback_text: str = "", lang: str = "") -> dict:
    """Erkennt Lyrics automatisch (faster-whisper -> OpenAI Whisper -> ace-server /understand -> Song-DB-Text)."""
    segs = _transcribe_with_faster_whisper(vox_wav, lang)
    if segs:
        return {"source": "whisper_local", "segments": segs}

    segs = _transcribe_with_openai_whisper(vox_wav, lang)
    if segs:
        return {"source": "whisper_openai", "segments": segs}

    if fallback_text.strip() and fallback_text.strip() != "[Instrumental]":
        vox_arr, sr = _decode_to_wav_array(vox_wav, TARGET_SR)
        segs = _distribute_lyrics_lines(fallback_text, total_dur, vox_arr, sr)
        return {"source": "song_metadata", "segments": segs}

    # Auch wenn Whisper nicht installiert ist: lokalen ace-server /understand versuchen!
    orig_wav = vox_wav.parent / "original.wav"
    segs = _transcribe_with_ace_understand(orig_wav if orig_wav.is_file() else vox_wav)
    if segs:
        return {"source": "ace_understand", "segments": segs}

    return {"source": "none", "segments": []}


# ---------------------------------------------------------------- AI Vocal Drop-Out / Chorus Overlap Detection


def detect_vocal_gaps(
    orig_vox: np.ndarray,
    user_vox1: np.ndarray | None,
    user_vox2: np.ndarray | None = None,
    sr: int = TARGET_SR,
) -> list[dict]:
    """Erkennt NUR echte Gesangsabbrüche / schnelle Chorus-Übergänge innerhalb des bereits eingesungenen Bereichs
    (markiert NICHT den noch unaufgenommenen Rest des Songs!)."""
    if orig_vox is None or orig_vox.size == 0 or user_vox1 is None or user_vox1.size == 0:
        return []

    hop = sr // 10  # 100 ms Auflösung
    n_orig = len(orig_vox)
    nf = n_orig // hop
    if nf < 15:
        return []

    o_mono = orig_vox[: nf * hop].mean(axis=1)
    o_env = np.sqrt(np.mean(o_mono.reshape(nf, hop) ** 2, axis=1) + 1e-12)
    o_rms = float(np.sqrt(np.mean(o_env ** 2) + 1e-12))
    if o_rms < 0.008:
        return []

    # Kombinierte Energie aus Spur 1 + Spur 2
    u_comb = np.zeros(nf, dtype=np.float64)
    for u_arr in (user_vox1, user_vox2):
        if u_arr is None or u_arr.size == 0:
            continue
        m = min(len(u_arr), nf * hop)
        uf = m // hop
        if uf > 0:
            um = u_arr[: uf * hop].mean(axis=1)
            ue = np.sqrt(np.mean(um.reshape(uf, hop) ** 2, axis=1) + 1e-12)
            u_comb[:uf] = np.maximum(u_comb[:uf], ue)

    u_rms = float(np.sqrt(np.mean(u_comb ** 2) + 1e-12))
    if u_rms < 0.004:
        return []

    orig_singing = o_env > max(0.015, o_rms * 0.62)
    user_singing = u_comb > max(0.008, u_rms * 0.25)

    # WICHTIG: Nur innerhalb des tatsächlich eingesungenen Bereichs suchen (nicht den leeren Rest des Songs!)
    sung_frames = np.where(user_singing)[0]
    if len(sung_frames) < 10:
        return []
    first_sung = int(sung_frames[0])
    last_sung = int(sung_frames[-1])
    # Maximal 4 Sekunden nach dem letzten gesungenen Ton prüfen (falls direkt an einem schnellen Übergang abgebrochen)
    scan_end = min(nf, last_sung + 40)

    missing = orig_singing & (~user_singing)
    gaps: list[dict] = []
    i = first_sung
    while i < scan_end:
        if not missing[i]:
            i += 1
            continue
        j = i
        while j < scan_end:
            if missing[j]:
                j += 1
            elif j + 3 < scan_end and np.any(missing[j : j + 3]):
                j += 1
            else:
                break
        dur_s = (j - i) * 0.1
        # Nur echte Lücken / schnelle Übergänge (1.2 s bis 12 s) melden, bei denen direkt davor gesungen wurde
        prev_win = user_singing[max(first_sung, i - 15) : i]
        next_win = user_singing[j : min(scan_end, j + 20)]
        has_before = bool(np.any(prev_win))
        has_after = bool(np.any(next_win))
        if 1.2 <= dur_s <= 12.0 and has_before:
            start_s = round(i * 0.1, 1)
            end_s = round(j * 0.1, 1)
            kind = "dropout" if has_after else "fast_chorus"
            label = "Kurze Lücke / Abbruch" if has_after else "Schneller Chorus-Übergang"
            gaps.append({
                "start": start_s,
                "end": end_s,
                "duration": round(end_s - start_s, 1),
                "preroll": round(max(0.0, start_s - 3.0), 1),
                "kind": kind,
                "label": label,
            })
        i = j + 1

    # Maximal 4 echte Problemstellen anzeigen
    if len(gaps) > 4:
        gaps = sorted(sorted(gaps, key=lambda g: g["duration"], reverse=True)[:4], key=lambda g: g["start"])
    return gaps


# ---------------------------------------------------------------- AI Vocal FX DSP Pipeline


def _biquad_coeffs(kind: str, fs: int, freq: float, q: float = 0.707, gain_db: float = 0.0) -> tuple[list[float], list[float]]:
    w0 = 2.0 * math.pi * max(20.0, min(freq, fs * 0.45)) / fs
    cw, sw = math.cos(w0), math.sin(w0)
    alpha = sw / (2.0 * max(q, 0.1))
    a = 10.0 ** (gain_db / 40.0)

    if kind == "highpass":
        b = [(1.0 + cw) / 2.0, -(1.0 + cw), (1.0 + cw) / 2.0]
        den = [1.0 + alpha, -2.0 * cw, 1.0 - alpha]
    elif kind == "lowpass":
        b = [(1.0 - cw) / 2.0, 1.0 - cw, (1.0 - cw) / 2.0]
        den = [1.0 + alpha, -2.0 * cw, 1.0 - alpha]
    elif kind == "peaking":
        b = [1.0 + alpha * a, -2.0 * cw, 1.0 - alpha * a]
        den = [1.0 + alpha / a, -2.0 * cw, 1.0 - alpha / a]
    elif kind == "highshelf":
        sa = 2.0 * math.sqrt(a) * alpha
        b = [a * ((a + 1) + (a - 1) * cw + sa), -2 * a * ((a - 1) + (a + 1) * cw), a * ((a + 1) + (a - 1) * cw - sa)]
        den = [(a + 1) - (a - 1) * cw + sa, 2 * ((a - 1) - (a + 1) * cw), (a + 1) - (a - 1) * cw - sa]
    else:
        return [1.0, 0.0, 0.0], [1.0, 0.0, 0.0]

    return [x / den[0] for x in b], [x / den[0] for x in den]


def _apply_biquad_fft(x: np.ndarray, kind: str, fs: int, freq: float, q: float = 0.707, gain_db: float = 0.0) -> np.ndarray:
    b, a = _biquad_coeffs(kind, fs, freq, q, gain_db)
    ir_len = 2048
    h = np.zeros(ir_len, dtype=np.float64)
    x1 = x2 = y1 = y2 = 0.0
    for n in range(ir_len):
        x0 = 1.0 if n == 0 else 0.0
        y0 = b[0] * x0 + b[1] * x1 + b[2] * x2 - a[1] * y1 - a[2] * y2
        h[n] = y0
        x2, x1, y2, y1 = x1, x0, y1, y0

    block = 1 << 15
    n_fft = 1 << int(math.ceil(math.log2(block + ir_len - 1)))
    hf = np.fft.rfft(h, n_fft)
    out = np.zeros(len(x) + ir_len - 1, dtype=np.float64)
    for start in range(0, len(x), block):
        seg = x[start : start + block].astype(np.float64)
        y = np.fft.irfft(np.fft.rfft(seg, n_fft) * hf, n_fft)[: len(seg) + ir_len - 1]
        out[start : start + len(y)] += y
    return out[: len(x)].astype(np.float32)


def _scale_autotune(
    mono: np.ndarray,
    sr: int,
    root_idx: int,
    mode: str,
    strength: float = 0.65,
) -> np.ndarray:
    strength = float(np.clip(strength, 0.0, 1.0))
    if strength <= 0.02 or len(mono) < 2048:
        return mono.copy()

    intervals = MINOR_INTERVALS if mode == "minor" else MAJOR_INTERVALS
    allowed_pcs = {(root_idx + iv) % 12 for iv in intervals}

    frame_len = 2048
    hop = 512
    win = np.hanning(frame_len).astype(np.float32)
    min_lag = int(sr / 680.0)
    max_lag = int(sr / 85.0)

    n = len(mono)
    pad = frame_len
    sig = np.pad(mono, (pad, pad), mode="constant")
    n_frames = 1 + (len(sig) - frame_len) // hop

    out = np.zeros(len(sig), dtype=np.float32)
    w_acc = np.zeros(len(sig), dtype=np.float32)
    rms_thresh = max(0.008, _rms(mono) * 0.18)

    prev_ratio = 1.0
    for i in range(n_frames):
        s = i * hop
        frame = sig[s : s + frame_len]
        frm_rms = float(np.sqrt(np.mean(frame * frame) + 1e-12))
        ratio = 1.0

        if frm_rms > rms_thresh:
            f0_frame = frame - np.mean(frame)
            spec = np.fft.rfft(f0_frame, n=frame_len * 2)
            ac = np.fft.irfft(spec * np.conj(spec))[: max_lag + 1]
            if ac[0] > 1e-8:
                ac /= ac[0]
                seg_ac = ac[min_lag : max_lag + 1]
                best_idx = int(np.argmax(seg_ac))
                peak_val = float(seg_ac[best_idx])
                if peak_val > 0.42:
                    lag = min_lag + best_idx
                    if 1 <= best_idx < len(seg_ac) - 1:
                        y0, y1, y2 = seg_ac[best_idx - 1], seg_ac[best_idx], seg_ac[best_idx + 1]
                        denom = y0 - 2.0 * y1 + y2
                        if abs(denom) > 1e-9:
                            lag += 0.5 * (y0 - y2) / denom
                    f0 = sr / max(lag, 1.0)
                    midi = 69.0 + 12.0 * math.log2(max(f0, 40.0) / 440.0)

                    nearest_midi = midi
                    min_dist = 99.0
                    base_m = int(round(midi))
                    for cand in range(base_m - 2, base_m + 3):
                        if (cand % 12) in allowed_pcs:
                            dist = abs(cand - midi)
                            if dist < min_dist:
                                min_dist = dist
                                nearest_midi = float(cand)

                    if min_dist <= 1.4:
                        target_midi = midi + (nearest_midi - midi) * strength
                        ratio = 2.0 ** ((target_midi - midi) / 12.0)

        smooth = 0.55 if strength >= 0.7 else 0.35
        ratio = prev_ratio + (ratio - prev_ratio) * smooth
        ratio = float(np.clip(ratio, 0.88, 1.14))
        prev_ratio = ratio

        if abs(ratio - 1.0) > 0.002:
            center = frame_len * 0.5
            idx = center + (np.arange(frame_len, dtype=np.float32) - center) * ratio
            idx = np.clip(idx, 0, frame_len - 1.001)
            i0 = idx.astype(np.int32)
            frac = idx - i0
            shifted = frame[i0] * (1.0 - frac) + frame[i0 + 1] * frac
        else:
            shifted = frame

        out[s : s + frame_len] += shifted * win
        w_acc[s : s + frame_len] += win

    out = out / np.maximum(w_acc, 1e-6)
    return out[pad : pad + n]


def _vocal_compressor(mono: np.ndarray, sr: int, threshold_db: float = -18.0, ratio: float = 3.5) -> np.ndarray:
    if len(mono) < 64:
        return mono
    win = max(16, int(sr * 0.015))
    sq = mono.astype(np.float64) ** 2
    kernel = np.ones(win, dtype=np.float64) / win
    env = np.sqrt(np.convolve(sq, kernel, mode="same") + 1e-10)
    env_db = 20.0 * np.log10(np.maximum(env, 1e-5))
    over_db = np.maximum(0.0, env_db - threshold_db)
    gain_red_db = over_db * (1.0 - 1.0 / max(ratio, 1.0))
    gain = 10.0 ** (-gain_red_db / 20.0)
    comp = mono * gain.astype(np.float32)
    makeup = 10.0 ** (min(6.0, float(np.mean(gain_red_db)) * 0.85) / 20.0)
    return (comp * makeup).astype(np.float32)


def _tempo_stereo_echo(
    mono: np.ndarray,
    sr: int,
    delay_ms: float,
    feedback: float = 0.28,
    mix: float = 0.16,
) -> np.ndarray:
    mix = float(np.clip(mix, 0.0, 0.65))
    feedback = float(np.clip(feedback, 0.0, 0.6))
    if mix <= 0.005 or delay_ms <= 20:
        return np.column_stack([mono, mono])

    d_samples = max(64, int(round(sr * delay_ms / 1000.0)))
    warm = _apply_biquad_fft(mono, "lowpass", sr, 3800.0, q=0.7)
    n = len(mono)
    wet_l = np.zeros(n, dtype=np.float32)
    wet_r = np.zeros(n, dtype=np.float32)

    amp = 1.0
    for tap in range(1, 7):
        shift = tap * d_samples
        if shift >= n:
            break
        amp *= feedback if tap > 1 else 0.85
        if tap % 2 == 1:
            wet_l[shift:] += warm[: n - shift] * amp
            wet_r[shift:] += warm[: n - shift] * (amp * 0.45)
        else:
            wet_r[shift:] += warm[: n - shift] * amp
            wet_l[shift:] += warm[: n - shift] * (amp * 0.45)

    out_l = mono + wet_l * mix
    out_r = mono + wet_r * mix
    return np.column_stack([out_l, out_r]).astype(np.float32)


def _stereo_reverb(
    stereo: np.ndarray,
    sr: int,
    decay_s: float = 1.5,
    mix: float = 0.22,
    predelay_ms: float = 24.0,
) -> np.ndarray:
    mix = float(np.clip(mix, 0.0, 0.65))
    decay_s = float(np.clip(decay_s, 0.3, 3.8))
    if mix <= 0.005:
        return stereo.copy()

    ir_len = int(sr * min(decay_s * 1.15, 3.2))
    predelay = max(1, int(sr * predelay_ms / 1000.0))
    rng = np.random.default_rng(42)

    t = np.arange(ir_len, dtype=np.float64) / sr
    env = np.exp(-6.9077 * t / decay_s)
    ir_l = rng.standard_normal(ir_len) * env
    ir_r = rng.standard_normal(ir_len) * env
    ir_l[:predelay] = 0.0
    ir_r[:predelay] = 0.0

    for ms, g_l, g_r in [(18, 0.55, 0.35), (31, 0.32, 0.52), (47, 0.40, 0.28), (68, 0.25, 0.36)]:
        idx = int(sr * ms / 1000.0)
        if idx < ir_len:
            ir_l[idx] += g_l
            ir_r[idx] += g_r

    ir_l = _apply_biquad_fft(ir_l.astype(np.float32), "lowpass", sr, 5200.0, q=0.65)
    ir_r = _apply_biquad_fft(ir_r.astype(np.float32), "lowpass", sr, 5200.0, q=0.65)
    ir_l = _apply_biquad_fft(ir_l, "highpass", sr, 180.0, q=0.7)
    ir_r = _apply_biquad_fft(ir_r, "highpass", sr, 180.0, q=0.7)

    norm = max(float(np.sqrt(np.sum(ir_l.astype(np.float64) ** 2))), 1e-6)
    ir_l = (ir_l / norm).astype(np.float32)
    ir_r = (ir_r / norm).astype(np.float32)

    def _conv(sig: np.ndarray, ir: np.ndarray) -> np.ndarray:
        block = 1 << 16
        b_fft = 1 << int(math.ceil(math.log2(block + len(ir) - 1)))
        hf = np.fft.rfft(ir.astype(np.float64), b_fft)
        y_out = np.zeros(len(sig) + len(ir) - 1, dtype=np.float64)
        for st in range(0, len(sig), block):
            seg = sig[st : st + block].astype(np.float64)
            y = np.fft.irfft(np.fft.rfft(seg, b_fft) * hf, b_fft)[: len(seg) + len(ir) - 1]
            y_out[st : st + len(y)] += y
        return y_out[: len(sig)].astype(np.float32)

    wet_l = _conv(stereo[:, 0], ir_l)
    wet_r = _conv(stereo[:, 1], ir_r)
    out = np.column_stack([
        stereo[:, 0] * (1.0 - mix * 0.25) + wet_l * mix,
        stereo[:, 1] * (1.0 - mix * 0.25) + wet_r * mix,
    ])
    return out.astype(np.float32)


def compute_auto_fx_preset(
    analysis: dict,
    raw_vocal: np.ndarray,
    timing_shift_ms: float = 0.0,
    sr: int = TARGET_SR,
) -> dict:
    bpm = int(analysis.get("bpm") or 115)
    mood = analysis.get("mood") or "balanced"
    centroid = float(analysis.get("spectral_centroid_hz") or 2200.0)
    key_label = analysis.get("key_label") or "C Dur"
    root_idx = int(analysis.get("key_root") or 0)
    mode = analysis.get("key_mode") or "major"

    # KI-Akustik-Analyse der eigenen Gesangsspur (SNR, Dynamik, Mulm, Zischlaute)
    mono = raw_vocal.mean(axis=1).astype(np.float32) if raw_vocal.ndim == 2 else raw_vocal.astype(np.float32)
    noise_gate = 0.35
    vocal_rider = 0.55
    mud_cut_db = 2.0
    deesser = 0.42
    if len(mono) > sr // 2:
        blk = max(256, int(sr * 0.05))
        nb = len(mono) // blk
        if nb >= 10:
            b = mono[: nb * blk].reshape(nb, blk)
            b_rms = np.sqrt(np.mean(b * b, axis=1) + 1e-12)
            nf = float(np.percentile(b_rms, 15))
            sp = float(np.percentile(b_rms, 90))
            snr_db = 20.0 * math.log10((sp + 1e-6) / (nf + 1e-6))
            # Mehr Raumrauschen -> stärkeres Noise-Gate
            noise_gate = round(float(np.clip((36.0 - snr_db) / 28.0, 0.20, 0.78)), 2)
            # Große Lautstärke-Sprünge zwischen Strophe & Refrain -> stärkerer Vocal Rider
            act = b_rms[b_rms > max(0.006, nf * 2.2)]
            if len(act) >= 8:
                dyn_db = 20.0 * math.log10((float(np.percentile(act, 90)) + 1e-6) / (float(np.percentile(act, 30)) + 1e-6))
                vocal_rider = round(float(np.clip((dyn_db - 4.0) / 14.0, 0.30, 0.80)), 2)
        # Spektrale Diagnose (Mulm 200–450 Hz & Zischlaute 5.5–9 kHz)
        seg = mono[: min(len(mono), sr * 40)]
        n_fft = 4096
        freqs = np.fft.rfftfreq(n_fft, d=1.0 / sr)
        win = np.hanning(n_fft).astype(np.float32)
        m_mud = (freqs >= 200) & (freqs <= 450)
        m_mid = (freqs >= 800) & (freqs <= 3500)
        m_sib = (freqs >= 5500) & (freqs <= 9000)
        e_mud, e_mid, e_sib = 0.0, 0.0, 0.0
        for st_i in range(0, max(1, len(seg) - n_fft), n_fft):
            fr = seg[st_i : st_i + n_fft]
            if len(fr) < n_fft:
                break
            mag = np.abs(np.fft.rfft(fr * win))
            e_mud += float(np.mean(mag[m_mud]))
            e_mid += float(np.mean(mag[m_mid]))
            e_sib += float(np.mean(mag[m_sib]))
        if e_mid > 1e-6:
            mud_ratio = e_mud / e_mid
            sib_ratio = e_sib / e_mid
            mud_cut_db = round(float(np.clip((mud_ratio - 1.1) * 2.2, 0.5, 4.5)), 1)
            deesser = round(float(np.clip(sib_ratio * 1.45, 0.25, 0.80)), 2)

    if mood == "energetic":
        autotune = 0.72
        echo_div = "1/8"
        delay_ms = round((60000.0 / bpm) * 0.5, 1)
        echo_mix = 0.16
        echo_fb = 0.26
        reverb_mix = 0.18
        reverb_decay = 1.25
        doubler = 0.34
        warmth = 0.32
        fx_sidechain = 0.65
        style_desc = "Moderner, druckvoller Pop/Club-Vocal-Sound"
    elif mood == "ballade":
        autotune = 0.50
        echo_div = "1/8 punktiert"
        delay_ms = round((60000.0 / bpm) * 0.75, 1)
        echo_mix = 0.19
        echo_fb = 0.30
        reverb_mix = 0.28
        reverb_decay = 2.05
        doubler = 0.18
        warmth = 0.38
        fx_sidechain = 0.45
        style_desc = "Warmer, räumlicher Balladen-Hall mit natürlicher Tonhöhen-Glättung"
    else:
        autotune = 0.60
        echo_div = "1/8"
        delay_ms = round((60000.0 / bpm) * 0.5, 1)
        echo_mix = 0.15
        echo_fb = 0.25
        reverb_mix = 0.22
        reverb_decay = 1.55
        doubler = 0.24
        warmth = 0.28
        fx_sidechain = 0.55
        style_desc = "Ausgewogener Studio-Vocal-Mix"

    presence_db = 3.5 if centroid < 1900 else (2.5 if centroid < 2800 else 1.8)
    air_db = 2.5 if centroid < 2400 else 1.5
    timing_txt = f" · KI-Timing-Sync ({timing_shift_ms:+.0f} ms)" if abs(timing_shift_ms) >= 5 else ""

    return {
        "auto": True,
        "auto_timing_sync": True,
        "timing_shift_ms": round(timing_shift_ms, 1),
        "key_root": root_idx,
        "key_mode": mode,
        "key_label": key_label,
        "bpm": bpm,
        "autotune_strength": autotune,
        "echo_mix": echo_mix,
        "echo_feedback": echo_fb,
        "echo_delay_ms": delay_ms,
        "echo_division": echo_div,
        "reverb_mix": reverb_mix,
        "reverb_decay": reverb_decay,
        "eq_presence_db": presence_db,
        "eq_air_db": air_db,
        "mud_cut_db": mud_cut_db,
        "comp_ratio": 3.5,
        "noise_gate": noise_gate,
        "vocal_rider": vocal_rider,
        "deesser": deesser,
        "warmth": warmth,
        "doubler": doubler,
        "fx_sidechain": fx_sidechain,
        "summary": (
            f"{style_desc} · Tonart {key_label} ({bpm} BPM){timing_txt}: "
            f"Auto-Tune {int(round(autotune * 100))} %, Noise-Gate {int(round(noise_gate * 100))} %, "
            f"Vocal-Rider {int(round(vocal_rider * 100))} %, Anti-Mulm -{mud_cut_db:.1f} dB, "
            f"Präsenz +{presence_db:.1f} dB, Doubler {int(round(doubler * 100))} %, "
            f"Sidechain-Hall/Echo {int(round(fx_sidechain * 100))} %."
        ),
    }


def process_vocal_chain(
    raw_stereo: np.ndarray,
    sr: int,
    analysis: dict,
    fx: dict,
) -> np.ndarray:
    # 0. KI-Timing-Ausrichtung (zieht eine hinterherhinkende Aufnahme exakt auf den Song!)
    timing_ms = float(fx.get("timing_shift_ms", 0.0))
    aligned = shift_audio_ms(raw_stereo, timing_ms, sr) if abs(timing_ms) >= 3.0 else raw_stereo
    mono = aligned.mean(axis=1).astype(np.float32)

    # 1. Trittschall entfernen (High-Pass 85 Hz)
    x = _apply_biquad_fft(mono, "highpass", sr, 85.0, q=0.707)

    # 2. Skalen-Auto-Tune
    x = _scale_autotune(
        x,
        sr,
        root_idx=int(fx.get("key_root", analysis.get("key_root", 0))),
        mode=str(fx.get("key_mode", analysis.get("key_mode", "major"))),
        strength=float(fx.get("autotune_strength", 0.6)),
    )

    # 3. Vocal-EQ
    pres = float(fx.get("eq_presence_db", 2.5))
    air = float(fx.get("eq_air_db", 2.0))
    if abs(pres) > 0.1:
        x = _apply_biquad_fft(x, "peaking", sr, 3200.0, q=1.1, gain_db=pres)
    if abs(air) > 0.1:
        x = _apply_biquad_fft(x, "highshelf", sr, 10000.0, q=0.7, gain_db=air)

    # 4. Vocal-Kompressor
    comp_ratio = float(fx.get("comp_ratio", 3.5))
    if comp_ratio > 1.05:
        x = _vocal_compressor(x, sr, threshold_db=-18.0, ratio=comp_ratio)

    # 5. Tempo-synchrones Stereo-Echo
    stereo = _tempo_stereo_echo(
        x,
        sr,
        delay_ms=float(fx.get("echo_delay_ms", 250.0)),
        feedback=float(fx.get("echo_feedback", 0.25)),
        mix=float(fx.get("echo_mix", 0.15)),
    )

    # 6. Stereo-Hall
    stereo = _stereo_reverb(
        stereo,
        sr,
        decay_s=float(fx.get("reverb_decay", 1.5)),
        mix=float(fx.get("reverb_mix", 0.22)),
    )

    # 7. Ziel-Lautheit & Limiter
    target_rms = max(0.08, min(0.24, float(analysis.get("inst_rms") or 0.14) * 1.15))
    cur_rms = _rms(stereo)
    if cur_rms > 1e-4:
        gain = min(4.0, target_rms / cur_rms)
        stereo = stereo * gain

    peak = float(np.max(np.abs(stereo))) if stereo.size else 0.0
    if peak > 0.94:
        stereo = stereo * (0.94 / peak)
    return stereo.astype(np.float32)


# ---------------------------------------------------------------- AI Mix Recommendation


def compute_mix_recommendation(
    inst: np.ndarray,
    orig_vox: np.ndarray,
    user_vox: np.ndarray | None,
    analysis: dict,
) -> dict:
    inst_rms = _rms(inst)
    orig_vox_rms = _rms(orig_vox)
    user_rms = _rms(user_vox) if user_vox is not None and user_vox.size > 0 else 0.0

    if user_vox is None or user_rms < 1e-4:
        return {
            "has_user_vocal": False,
            "recommended_original_vocal_pct": 15,
            "recommended_original_vocal_db": -16.5,
            "recommended_user_vocal_pct": 100,
            "recommended_instrumental_pct": 92,
            "headline": "KI-Tipp: Erst einsingen, dann Original-Vocals auf ca. 15 % senken",
            "reason": (
                "Während der Aufnahme kannst du die Original-Vocals normal mitlaufen lassen, "
                "um Melodie und Timing sicher zu treffen. Sobald deine Aufnahme fertig ist, "
                "berechnet die KI anhand deiner Stimme den exakten Pegel für die Original-Vocal-Spur."
            ),
            "presets": [
                {"id": "solo", "label": "Nur meine Stimme (0 %)", "orig_vox_pct": 0, "user_vox_pct": 105, "inst_pct": 92},
                {"id": "ai", "label": "Sanftes Backing (15 %)", "orig_vox_pct": 15, "user_vox_pct": 100, "inst_pct": 92},
                {"id": "duet", "label": "Duett-Mix (40 %)", "orig_vox_pct": 40, "user_vox_pct": 100, "inst_pct": 88},
            ],
        }

    n = min(len(orig_vox), len(user_vox))
    u_mono = user_vox[:n].mean(axis=1)
    o_mono = orig_vox[:n].mean(axis=1)

    hop = max(1, TARGET_SR // 20)
    nf = n // hop
    if nf > 4:
        u_env = np.sqrt(np.mean(u_mono[: nf * hop].reshape(nf, hop) ** 2, axis=1) + 1e-12)
        o_env = np.sqrt(np.mean(o_mono[: nf * hop].reshape(nf, hop) ** 2, axis=1) + 1e-12)
        u_active = u_env > (user_rms * 0.35)
        o_active = o_env > (orig_vox_rms * 0.35)
        overlap = float(np.sum(u_active & o_active) / max(1, int(np.sum(u_active))))
        coverage = float(np.sum(u_active) / max(1, int(np.sum(o_active))))
    else:
        overlap = 0.6
        coverage = 0.8

    clarity_ratio = user_rms / (inst_rms + 1e-5)

    if clarity_ratio >= 0.95 and coverage >= 0.72 and overlap >= 0.55:
        rec_orig = 8
        headline = "KI-Empfehlung: Original-Vocals auf 8 % (−22 dB) absenken"
        reason = (
            "Deine Stimme ist sehr präsent und deckt den Gesangspart stark ab. "
            "Bei 8 % (oder komplett 0 % Stumm) stehst du klar im Vordergrund, ohne Frequenz-Konflikte in den Mitten."
        )
    elif clarity_ratio >= 0.65:
        rec_orig = 16
        headline = "KI-Empfehlung: Original-Vocals auf 16 % (−16 dB) herunterdrehen"
        reason = (
            "Deine Aufnahme hat eine gute Präsenz. Bei 16 % liefern die Original-Vocals noch eine dezente "
            "Chor- und Harmonie-Stütze im Hintergrund, während deine eigene Stimme eindeutig die Hauptstimme bleibt."
        )
    else:
        rec_orig = 24
        headline = "KI-Empfehlung: Original-Vocals auf 24 % (−12 dB) als Stütze lassen"
        reason = (
            "Deine Aufnahme ist etwas zurückhaltender als das Instrumental. "
            "Mit Original-Vocals bei 24 % und deiner Stimme leicht angehoben (+10 %) entsteht ein voller, sicherer Gesamtklang."
        )

    rec_user = 105 if clarity_ratio >= 0.7 else 115
    rec_inst = 90 if rec_orig <= 16 else 86
    rec_db = _db(rec_orig / 100.0) if rec_orig > 0 else -60.0

    return {
        "has_user_vocal": True,
        "recommended_original_vocal_pct": rec_orig,
        "recommended_original_vocal_db": rec_db,
        "recommended_user_vocal_pct": rec_user,
        "recommended_instrumental_pct": rec_inst,
        "overlap_pct": int(round(overlap * 100)),
        "headline": headline,
        "reason": reason,
        "presets": [
            {"id": "solo", "label": "Nur meine Stimme (0 %)", "orig_vox_pct": 0, "user_vox_pct": rec_user, "inst_pct": rec_inst},
            {"id": "ai", "label": f"KI-Empfehlung ({rec_orig} %)", "orig_vox_pct": rec_orig, "user_vox_pct": rec_user, "inst_pct": rec_inst},
            {"id": "duet", "label": "Duett / Chor (40 %)", "orig_vox_pct": 40, "user_vox_pct": rec_user, "inst_pct": 85},
        ],
    }


# ---------------------------------------------------------------- API Schemas & Helpers


def _duck_track1_where_track2_active(
    track1: np.ndarray,
    track2: np.ndarray,
    sr: int = TARGET_SR,
    fade_ms: float = 120.0,
) -> np.ndarray:
    """Blendet Spur 1 automatisch sauber aus (weicher Crossfade), überall dort wo Spur 2 (Chorus) aktiv singt."""
    if track1 is None or track2 is None or track1.size == 0 or track2.size == 0:
        return track1
    n = len(track1)
    m = min(n, len(track2))
    out = track1.copy()

    # 20 ms RMS-Hüllkurve von Spur 2
    hop = max(1, sr // 50)
    nf = m // hop
    if nf < 4:
        return out
    t2_mono = track2[: nf * hop].mean(axis=1)
    env = np.sqrt(np.mean(t2_mono.reshape(nf, hop) ** 2, axis=1) + 1e-12)
    peak_rms = float(np.max(env))
    if peak_rms < 0.006:
        return out

    active = env > max(0.008, peak_rms * 0.14)
    # Kurze Pausen (< 350 ms) zwischen Wörtern auf Spur 2 überbrücken, damit Spur 1 nicht dazwischen aufblitzt
    bridge = 18
    for i in range(nf):
        if not active[i]:
            if i > 0 and active[i - 1] and np.any(active[i : min(nf, i + bridge)]):
                active[i] = True

    # Auf Sample-Ebene ausrollen & weich glätten (120 ms Crossfade)
    gain_env = np.ones(n, dtype=np.float32)
    mask_samples = np.repeat(active.astype(np.float32), hop)
    gain_env[: len(mask_samples)] = 1.0 - mask_samples
    k = max(32, int(sr * fade_ms / 1000.0))
    kernel = np.hanning(k).astype(np.float32)
    kernel /= float(np.sum(kernel) + 1e-9)
    smooth_gain = np.convolve(gain_env, kernel, mode="same")
    out *= smooth_gain[:, None]
    return out.astype(np.float32)


def _fuse_chorus_track2(
    track2: np.ndarray,
    track1: np.ndarray,
    inst: np.ndarray,
    sr: int = TARGET_SR,
) -> tuple[np.ndarray, float]:
    """Fusioniert Spur 2 (Chorus) als füllige, breite Einheit mit Spur 1:
    1) Exakte Timing-Synchronisation direkt auf Spur 1 (beseitigt Versatz/Doppel-Effekt)
    2) Sanftes Stereo-Widening (Haas + leichter L/R-Kontrast) + warmes Glue-EQ, damit es wie EIN voller Studio-Chor klingt."""
    # Exakten Versatz direkt gegen Spur 1 messen!
    shift_ms, conf = detect_vocal_timing_offset_ms(track2, track1, inst, sr)
    aligned = shift_audio_ms(track2, shift_ms, sr) if abs(shift_ms) >= 3.0 else track2.copy()

    mono = aligned.mean(axis=1).astype(np.float32)
    # Leichtes Zurücknehmen der harten Konsonanten-Mitten (2.8 kHz), damit Spur 1 klar führt & Spur 2 Fülle gibt
    warm = _apply_biquad_fft(mono, "peaking", sr, 2800.0, q=1.0, gain_db=-2.2)
    # Dezenter Stereo-Double-Spread (9 ms L/R-Mikroversatz für breiten, fülligen Chor ohne Echo-Eindruck)
    d = max(1, int(sr * 0.009))
    left = np.zeros_like(warm)
    right = np.zeros_like(warm)
    left[:-d] = warm[d:] * 0.72
    right[d:] = warm[:-d] * 0.72
    fused = np.column_stack([left, right]).astype(np.float32)
    return fused, shift_ms


class VocalFxRequest(BaseModel):
    auto: bool = True
    auto_timing_sync: bool = True
    track: int = 0   # 0 = alle vorhandenen eigenen Spuren, 1 = nur Spur 1, 2 = nur Spur 2
    orig_vox_chorus_only: bool = False
    user_vox_chorus_only: bool = False
    chorus_mode: str = "fuse"   # "fuse" (füllig verschmelzen) | "replace" (Spur 1 bei Spur 2 ausblenden) | "independent"
    autotune_strength: float | None = None
    key_root: int | None = None
    key_mode: str | None = None
    echo_mix: float | None = None
    echo_feedback: float | None = None
    echo_delay_ms: float | None = None
    reverb_mix: float | None = None
    reverb_decay: float | None = None
    eq_presence_db: float | None = None
    eq_air_db: float | None = None
    mud_cut_db: float | None = None
    comp_ratio: float | None = None
    noise_gate: float | None = None
    vocal_rider: float | None = None
    deesser: float | None = None
    warmth: float | None = None
    doubler: float | None = None
    fx_sidechain: float | None = None


class LyricsUpdateRequest(BaseModel):
    text: str


def _master_audio_mix(stereo: np.ndarray, sr: int = TARGET_SR, target_lufs: float = -14.0) -> tuple[np.ndarray, dict]:
    """Adaptive KI-Mastering-Kette für die fertige Summe (Spotify/Streaming-ready):
    1) Spektral-Check vorab (erkennt matte Höhen oder zu viel Bass)
    2) Sub-Bass-Schutz (High-Pass 32 Hz) + adaptiver Master-EQ (hebt matte Höhen kräftig an, strafft zu starken Bass)
    3) Mid/Side Stereo-Glue (dezente +14 % Stereo-Breite über 240 Hz, Bass bleibt sauber mono-zentriert)
    4) Bus-Glue-Kompressor (sanft 2.2:1)
    5) Streaming-Lautheits-Anpassung auf ca. -14 LUFS + Soft-Clipper / True-Peak-Limiter (-1.0 dBTP)."""
    if stereo is None or stereo.size == 0:
        return stereo, {"lufs_before": -60.0, "lufs_after": -60.0}

    lufs_before = round(_db(_rms(stereo)) - 0.6, 1)

    # Vorab-Spektral-Analyse für adaptiven KI-Master-EQ
    seg = stereo.mean(axis=1)[: min(len(stereo), sr * 35)]
    spec = np.abs(np.fft.rfft(seg * np.hanning(len(seg)))) ** 2 if len(seg) > 64 else np.ones(8)
    freqs = np.fft.rfftfreq(len(seg), d=1.0 / sr) if len(seg) > 64 else np.linspace(0, sr / 2, 8)
    tot_e = float(np.sum(spec) + 1e-12)
    low_pct = float(np.sum(spec[(freqs >= 30) & (freqs < 220)]) / tot_e * 100.0)
    hi_pct = float(np.sum(spec[freqs >= 3500]) / tot_e * 100.0)

    # Adaptiver Bass- & Höhen-Ausgleich (behebt "matte Höhen" & Bass-Überhang automatisch!)
    bass_db = -2.2 if low_pct > 54.0 else (-0.8 if low_pct > 46.0 else 1.0)
    pres_db = 2.2 if hi_pct < 5.0 else 1.1
    air_db = 4.5 if hi_pct < 4.5 else (2.8 if hi_pct < 7.0 else 1.6)
    air_freq = 6200.0 if hi_pct < 4.5 else 9500.0

    # 1. Sub-Bass-Rumpeln unter 32 Hz entfernen + adaptiver Master-EQ pro Kanal
    out = np.zeros_like(stereo, dtype=np.float32)
    for c in range(2):
        ch = _apply_biquad_fft(stereo[:, c], "highpass", sr, 32.0, q=0.707)
        if abs(bass_db) > 0.1:
            ch = _apply_biquad_fft(ch, "peaking", sr, 125.0, q=0.85, gain_db=bass_db)
        ch = _apply_biquad_fft(ch, "peaking", sr, 3400.0, q=0.95, gain_db=pres_db)
        ch = _apply_biquad_fft(ch, "highshelf", sr, air_freq, q=0.65, gain_db=air_db)
        out[:, c] = ch

    # 2. Dezentes Mid/Side Stereo-Polish (nur Mitten/Höhen leicht verbreitern, Bass bleibt stabil)
    mid = 0.5 * (out[:, 0] + out[:, 1])
    side = 0.5 * (out[:, 0] - out[:, 1])
    side_hi = _apply_biquad_fft(side, "highpass", sr, 240.0, q=0.707)
    side_lo = side - side_hi
    side_pol = side_lo * 0.85 + side_hi * 1.14
    out[:, 0] = mid + side_pol
    out[:, 1] = mid - side_pol

    # 3. Sanfter Bus-Glue-Kompressor (Stereo-gekoppelt, damit das Panorama nicht wandert)
    win = max(32, int(sr * 0.025))
    mono_sq = np.mean(out.astype(np.float64) ** 2, axis=1)
    kernel = np.ones(win, dtype=np.float64) / win
    env = np.sqrt(np.convolve(mono_sq, kernel, mode="same") + 1e-10)
    env_db = 20.0 * np.log10(np.maximum(env, 1e-5))
    over_db = np.maximum(0.0, env_db - (-15.0))
    gr_db = over_db * (1.0 - 1.0 / 2.2)
    gain_bus = (10.0 ** (-gr_db / 20.0)).astype(np.float32)
    out *= gain_bus[:, None]

    # 4. Lautheit auf Streaming-Ziel (-14 LUFS ≈ -13.4 dB RMS) anheben
    cur_rms = _rms(out)
    target_rms = 10.0 ** ((target_lufs + 0.6) / 20.0)
    if cur_rms > 1e-5:
        gain = min(4.5, target_rms / cur_rms)
        out *= gain

    # 5. Sanfte Sättigung + True-Peak-Limiter bei -1.0 dBTP (0.891)
    ceiling = 0.891
    out = np.tanh(out / 0.96) * 0.96
    pk = float(np.max(np.abs(out))) if out.size else 0.0
    if pk > ceiling:
        out *= ceiling / pk

    lufs_after = round(_db(_rms(out)) - 0.6, 1)
    return out.astype(np.float32), {
        "lufs_before": lufs_before,
        "lufs_after": lufs_after,
        "peak_db": _db(float(np.max(np.abs(out))) if out.size else 0.0),
    }


def _estimate_vocal_pitch_accuracy(vocal: np.ndarray, sr: int, root_idx: int, mode: str) -> tuple[float, int]:
    """Misst die durchschnittliche Tonhöhen-Genauigkeit (in Cent Abweichung zur Song-Tonart) und Score 0..100."""
    if vocal is None or vocal.size < 4096:
        return 0.0, 0
    mono = vocal.mean(axis=1)
    intervals = MINOR_INTERVALS if mode == "minor" else MAJOR_INTERVALS
    allowed_pcs = {(root_idx + iv) % 12 for iv in intervals}

    frame_len = 2048
    hop = 1024
    min_lag = int(sr / 680.0)
    max_lag = int(sr / 85.0)
    rms_thresh = max(0.01, _rms(mono) * 0.35)

    cents_errs: list[float] = []
    n_frames = 1 + (len(mono) - frame_len) // hop
    step = max(1, n_frames // 260)
    for i in range(0, n_frames, step):
        s = i * hop
        frame = mono[s : s + frame_len]
        if float(np.sqrt(np.mean(frame * frame) + 1e-12)) < rms_thresh:
            continue
        f0_frame = frame - np.mean(frame)
        spec = np.fft.rfft(f0_frame, n=frame_len * 2)
        ac = np.fft.irfft(spec * np.conj(spec))[: max_lag + 1]
        if ac[0] <= 1e-8:
            continue
        ac /= ac[0]
        seg_ac = ac[min_lag : max_lag + 1]
        best_idx = int(np.argmax(seg_ac))
        if float(seg_ac[best_idx]) < 0.48:
            continue
        f0 = sr / max(min_lag + best_idx, 1.0)
        midi = 69.0 + 12.0 * math.log2(max(f0, 40.0) / 440.0)
        base_m = int(round(midi))
        min_semi = min(abs(cand - midi) for cand in range(base_m - 2, base_m + 3) if (cand % 12) in allowed_pcs)
        cents_errs.append(min_semi * 100.0)

    if len(cents_errs) < 5:
        return 25.0, 78
    avg_cents = float(np.median(cents_errs))
    score = int(round(max(45.0, min(99.0, 100.0 - avg_cents * 0.65))))
    return round(avg_cents, 1), score


def _detect_chorus_intervals(inst: np.ndarray, sr: int, lyrics_data: dict | None = None) -> list[dict]:
    """Erkennt Chorus-/Refrain-Bereiche aus Lyrics-Markern oder der Energie-Hüllkurve des Instrumentals."""
    total_dur = len(inst) / max(sr, 1)
    if total_dur < 6.0:
        return [{"start": 0.0, "end": round(total_dur, 2)}]

    # 1) Falls Lyrics explizite [chorus]/[refrain]/[hook]-Abschnitte haben, diese nutzen
    segs = (lyrics_data or {}).get("segments") or []
    intervals: list[dict] = []
    in_chorus = False
    cur_start = 0.0
    for s in segs:
        txt = str(s.get("text") or "").lower()
        st = float(s.get("start") or 0.0)
        en = float(s.get("end") or st + 2.0)
        if any(k in txt for k in ("[chorus", "[refrain", "[hook")):
            if not in_chorus:
                cur_start = st
                in_chorus = True
        elif any(k in txt for k in ("[verse", "[strophe", "[bridge", "[intro", "[outro")):
            if in_chorus:
                intervals.append({"start": round(cur_start, 2), "end": round(max(cur_start + 2.0, st), 2)})
                in_chorus = False
    if in_chorus:
        intervals.append({"start": round(cur_start, 2), "end": round(total_dur, 2)})
    if intervals:
        return intervals

    # 2) Energie-basierte Chorus-Erkennung auf dem Instrumental (obere ~38 % Energieblöcke)
    mono = inst.mean(axis=1).astype(np.float32)
    win = max(1, int(sr * 0.5))  # 500 ms Blöcke
    n_blk = len(mono) // win
    if n_blk < 8:
        return [{"start": 0.0, "end": round(total_dur, 2)}]
    rms = np.sqrt(np.mean(mono[: n_blk * win].reshape(n_blk, win) ** 2, axis=1) + 1e-12)
    # 4-Sekunden gleitender Durchschnitt für stabile Sektionen
    k = min(9, max(3, n_blk // 10))
    smooth_rms = np.convolve(rms, np.ones(k) / k, mode="same")
    thresh = float(np.percentile(smooth_rms, 62))
    mask = smooth_rms >= thresh

    # Kurze Lücken (<3s) schließen, zu kurze Peaks (<4s) entfernen
    raw_iv: list[list[float]] = []
    i = 0
    while i < len(mask):
        if mask[i]:
            j = i
            while j < len(mask) and mask[j]:
                j += 1
            st_s, en_s = i * 0.5, j * 0.5
            if raw_iv and (st_s - raw_iv[-1][1]) <= 3.0:
                raw_iv[-1][1] = en_s
            else:
                raw_iv.append([st_s, en_s])
            i = j
        else:
            i += 1

    out = [{"start": round(a, 2), "end": round(b, 2)} for a, b in raw_iv if (b - a) >= 4.0]
    if not out:
        # Fallback: mittlerer & hinterer Song-Teil als Chorus
        out = [
            {"start": round(total_dur * 0.28, 2), "end": round(total_dur * 0.48, 2)},
            {"start": round(total_dur * 0.65, 2), "end": round(total_dur * 0.88, 2)},
        ]
    return out


def _apply_chorus_only_automation(audio: np.ndarray, sr: int, intervals: list[dict], verse_gain: float = 0.08, chorus_gain: float = 1.18) -> np.ndarray:
    """Blendet eine Vocal-Spur in den Versen sanft herunter und im Chorus weich (1.2 s Rampe) laut ein."""
    n = len(audio)
    if n == 0:
        return audio
    env = np.full(n, float(verse_gain), dtype=np.float32)
    fade = max(1, int(sr * 1.2))
    for iv in intervals:
        s = max(0, min(n, int(float(iv["start"]) * sr)))
        e = max(s, min(n, int(float(iv["end"]) * sr)))
        if e <= s:
            continue
        env[s:e] = float(chorus_gain)
        f_in = min(fade, e - s)
        if s > 0 and f_in > 1:
            ramp_in = np.linspace(verse_gain, chorus_gain, f_in, dtype=np.float32)
            env[s : s + f_in] = np.maximum(env[s : s + f_in], ramp_in)
        f_out = min(fade, n - e)
        if f_out > 1:
            ramp_out = np.linspace(chorus_gain, verse_gain, f_out, dtype=np.float32)
            env[e : e + f_out] = np.maximum(env[e : e + f_out], ramp_out)
    return (audio * env[:, None]).astype(np.float32)


def _build_mix_array(
    pdir: Path,
    req: ExportMixRequest,
    sr: int = TARGET_SR,
    lyrics_data: dict | None = None,
) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray | None, np.ndarray | None]:
    inst, _ = _decode_to_wav_array(pdir / "instrumental.wav", sr)
    orig_vox, _ = _decode_to_wav_array(pdir / "vocals.wav", sr)

    user_path = pdir / ("user_vocal_fx.wav" if req.use_fx_vocal and (pdir / "user_vocal_fx.wav").is_file() else "user_vocal_raw.wav")
    user_vox = _decode_to_wav_array(user_path, sr)[0] if user_path.is_file() else None

    user2_path = pdir / ("user_vocal2_fx.wav" if req.use_fx_vocal2 and (pdir / "user_vocal2_fx.wav").is_file() else "user_vocal2_raw.wav")
    user_vox2 = _decode_to_wav_array(user2_path, sr)[0] if user2_path.is_file() else None

    if req.orig_vox_chorus_only or req.user_vox_chorus_only:
        chorus_ivs = _detect_chorus_intervals(inst, sr, lyrics_data)
        if req.orig_vox_chorus_only:
            orig_vox = _apply_chorus_only_automation(orig_vox, sr, chorus_ivs, verse_gain=0.05, chorus_gain=1.15)
        if req.user_vox_chorus_only and user_vox is not None:
            user_vox = _apply_chorus_only_automation(user_vox, sr, chorus_ivs, verse_gain=0.12, chorus_gain=1.18)

    if user_vox is not None and user_vox2 is not None and req.chorus_mode == "replace" and not req.user_vox2_mute:
        user_vox = _duck_track1_where_track2_active(user_vox, user_vox2, sr)

    n = max(len(inst), len(orig_vox))
    mix = np.zeros((n, 2), dtype=np.float32)

    if not req.inst_mute and req.inst_gain > 0:
        mix[: len(inst)] += _apply_pan(inst, req.inst_pan) * float(np.clip(req.inst_gain, 0.0, 2.0))
    if not req.orig_vox_mute and req.orig_vox_gain > 0:
        mix[: len(orig_vox)] += _apply_pan(orig_vox, req.orig_vox_pan) * float(np.clip(req.orig_vox_gain, 0.0, 2.0))

    for u_arr, u_mute, u_gain, u_pan, u_off in (
        (user_vox, req.user_vox_mute, req.user_vox_gain, req.user_vox_pan, req.offset_ms),
        (user_vox2, req.user_vox2_mute, req.user_vox2_gain, req.user_vox2_pan, req.offset2_ms),
    ):
        if u_arr is None or u_mute or u_gain <= 0:
            continue
        u_panned = _apply_pan(u_arr, u_pan) * float(np.clip(u_gain, 0.0, 2.0))
        shift = int(round(sr * u_off / 1000.0))
        if shift >= 0:
            avail = min(len(u_panned), max(0, n - shift))
            if avail > 0:
                mix[shift : shift + avail] += u_panned[:avail]
        else:
            start_u = -shift
            avail = min(max(0, len(u_panned) - start_u), n)
            if avail > 0:
                mix[:avail] += u_panned[start_u : start_u + avail]

    if req.apply_mastering:
        mix, _ = _master_audio_mix(mix, sr)
    else:
        pk = float(np.max(np.abs(mix))) if mix.size else 0.0
        if pk > 0.96:
            mix *= 0.96 / pk

    return mix, inst, orig_vox, user_vox, user_vox2


def _analyze_social_media_fit(
    mix: np.ndarray,
    user_vox: np.ndarray | None,
    orig_vox: np.ndarray,
    analysis: dict,
    lufs: float,
    hi_pct: float,
    sr: int = TARGET_SR,
) -> dict:
    """Bewertet, wie Social-Media-KI-Algorithmen (TikTok, Instagram Reels, YouTube Shorts, Spotify)
    den Song voraussichtlich einstufen und welcher 15-Sekunden-Clip das höchste Viral-Potenzial hat."""
    mono = mix.mean(axis=1)
    dur = len(mono) / sr if sr > 0 else 0.0
    bpm = int(analysis.get("bpm") or 115)

    # 1. 3-Sekunden-Einstieg (Scroll-Stopp-Check)
    intro_rms = _rms(mono[: min(len(mono), sr * 5)])
    full_rms = max(_rms(mono), 1e-6)
    intro_ratio = intro_rms / full_rms
    fast_hook = intro_ratio >= 0.62

    # 2. Bestes 15-Sekunden-Viral-Fenster (höchste Energie + Gesangspräsenz)
    win_s = 15
    hop_s = 1
    best_start = 0
    best_e = -1.0
    vox_ref = user_vox if (user_vox is not None and _rms(user_vox) > 0.005) else orig_vox
    v_mono = vox_ref.mean(axis=1) if vox_ref is not None and vox_ref.size else np.zeros(1)
    max_start = max(0, int(dur) - win_s)
    for st in range(0, max_start + 1, hop_s):
        s0, s1 = st * sr, min(len(mono), (st + win_s) * sr)
        e_mix = _rms(mono[s0:s1])
        e_vox = _rms(v_mono[s0 : min(len(v_mono), s1)]) if len(v_mono) > s0 else 0.0
        score_w = e_mix * 0.55 + e_vox * 1.15
        if score_w > best_e:
            best_e = score_w
            best_start = st
    best_end = min(int(round(dur)), best_start + win_s)
    clip_window = f"{best_start // 60}:{best_start % 60:02d} – {best_end // 60}:{best_end % 60:02d}"

    # 3. Plattform-Scores berechnen
    tempo_boost = 10 if 112 <= bpm <= 148 else (4 if 95 <= bpm <= 160 else -4)
    loud_boost = 8 if -15.5 <= lufs <= -11.5 else (-6 if lufs < -17.0 else 0)
    clarity_boost = 6 if hi_pct >= 4.8 else -5
    hook_boost = 10 if fast_hook else -6

    tiktok = int(max(45, min(98, 72 + tempo_boost + hook_boost + loud_boost + clarity_boost)))
    reels = int(max(45, min(98, 74 + tempo_boost + (hook_boost // 2) + loud_boost + clarity_boost)))
    shorts = int(max(45, min(98, 71 + hook_boost + loud_boost + clarity_boost + (5 if bpm >= 105 else 0))))
    spotify = int(max(45, min(98, 76 + loud_boost + clarity_boost + (6 if 110 <= dur <= 260 else 0))))
    avg_social = int(round((tiktok + reels + shorts + spotify) / 4))

    if avg_social >= 84:
        push_rating = "Hohes Push-Potenzial — Social-KI-Filter stufen Klang, Energie & Tempo sehr positiv ein."
    elif avg_social >= 72:
        push_rating = "Gutes Algorithmus-Potenzial — mit dem richtigen 15-Sek.-Ausschnitt sehr gut für Reels/TikTok."
    else:
        push_rating = "Mittleres Potenzial — ruhiger Einstieg oder matte Höhen könnten die Watchtime in Feeds bremsen."

    notes = []
    if fast_hook:
        notes.append("Starker Einstieg in den ersten 5 Sekunden — ideal gegen schnelles Weiterscrollen.")
    else:
        notes.append(f"Das Intro startet eher ruhig — nutze für TikTok/Reels direkt den Höhepunkt bei {clip_window} als Sound-Start.")
    if 112 <= bpm <= 148:
        notes.append(f"{bpm} BPM liegt genau im Sweet-Spot für dynamische TikTok-, Reels- & Shorts-Schnitte.")
    else:
        notes.append(f"{bpm} BPM eignet sich eher für Story-, Mood- oder Lyric-Videos statt schneller Trend-Cuts.")
    if -15.5 <= lufs <= -11.5:
        notes.append("Lautheit passt ideal zur Auto-Normalisierung von TikTok, Instagram & Spotify (kein Lautheits-Verlust).")
    else:
        notes.append("Aktiviere KI-Mastering (−14 LUFS), damit der Song im Feed nicht leiser wirkt als andere Tracks.")

    return {
        "overall_social_score": avg_social,
        "push_rating": push_rating,
        "best_clip_window": clip_window,
        "platforms": [
            {"name": "TikTok", "score": tiktok},
            {"name": "Instagram Reels", "score": reels},
            {"name": "YouTube Shorts", "score": shorts},
            {"name": "Spotify Algorithmus", "score": spotify},
        ],
        "notes": notes,
    }


def _analyze_lyrics_text(lyrics_data: dict | None, fallback_text: str = "") -> dict:
    """Textliche Analyse der Song-Lyrics (Struktur, Hook-Faktor, Wortschatz, Stimmung & Tipps)."""
    segs = (lyrics_data or {}).get("segments") or []
    raw_lines = [str(s.get("text") or "").strip() for s in segs if str(s.get("text") or "").strip()]
    if not raw_lines and fallback_text.strip() and fallback_text.strip().lower() != "[instrumental]":
        raw_lines = [ln.strip() for ln in fallback_text.splitlines() if ln.strip()]

    sections = [ln for ln in raw_lines if re.fullmatch(r"\[[^\]]+\]", ln)]
    content_lines = [ln for ln in raw_lines if not re.fullmatch(r"\[[^\]]+\]", ln)]

    if not content_lines:
        return {
            "has_lyrics": False,
            "score": 0,
            "summary": "Noch keine Lyrics hinterlegt oder erkannt — klicke im Teleprompter auf „✨ Lyrics mit KI erkennen“ oder „Text bearbeiten“, um eine ausführliche Textanalyse zu erhalten.",
            "mood_tags": [],
            "metrics": {"lines": 0, "words": 0, "unique_pct": 0, "sections": 0},
            "tips": ["Text im Studio-Teleprompter erkennen lassen oder einfügen."],
        }

    words = re.findall(r"[A-Za-zÄÖÜäöüß']+", " ".join(content_lines).lower())
    total_words = len(words)
    unique_pct = round((len(set(words)) / max(1, total_words)) * 100.0, 1)
    avg_words_line = round(total_words / max(1, len(content_lines)), 1)

    # Wiederholungen (Ohrwurm/Hook-Indikator)
    from collections import Counter
    norm_lines = [re.sub(r"\s+", " ", ln.lower()).strip() for ln in content_lines]
    line_counts = Counter(norm_lines)
    repeated_hooks = [ln for ln, c in line_counts.most_common(3) if c >= 2]

    # Stimmungs-/Themen-Erkennung
    joined = " " + " ".join(words) + " "
    mood_map = [
        ("Emotional / Tiefgründig", ("herz", "seele", "schmerz", "tränen", "nacht", "zeit", "allein", "heart", "tears", "night", "pain", "soul")),
        ("Energie / Motivation", ("feuer", "kraft", "frei", "fliegen", "hoch", "welt", "stark", "fire", "rise", "free", "power", "fight", "run")),
        ("Liebe / Nähe", ("liebe", "dich", "du", "kuss", "hand", "nah", "love", "hold", "kiss", "stay", "forever")),
        ("Storytelling / Bilder", ("stadt", "straße", "licht", "regen", "meer", "himmel", "city", "rain", "road", "sky", "light", "shadow")),
    ]
    mood_tags = [label for label, kws in mood_map if sum(1 for k in kws if f" {k}" in joined) >= 2]
    if not mood_tags:
        mood_tags = ["Persönlich / Atmosphärisch"]

    score = 78
    tips = []
    if len(content_lines) >= 12:
        score += 6
    else:
        tips.append("Der Text ist relativ kurz — ein zusätzlicher Pre-Chorus oder eine Bridge steigert die Spannungskurve.")
    if repeated_hooks:
        score += 8
    else:
        tips.append("Keine klar wiederholte Hook-Zeile erkannt — eine einprägsame Refrain-Zeile (2–4× wiederholt) erhöht den Ohrwurm-Faktor.")
    if 35.0 <= unique_pct <= 78.0:
        score += 6
    elif unique_pct < 35.0:
        score -= 8
        tips.append("Hoher Wiederholungsanteil im Text — etwas mehr Abwechslung in den Strophen macht den Song interessanter.")
    if avg_words_line > 11.5:
        tips.append("Einige Zeilen sind recht lang — kürzere, rhythmische Zeilen lassen sich klarer und druckvoller singen.")

    score = int(max(45, min(98, score)))
    hook_note = f"Starke Hook-Zeile erkannt („{repeated_hooks[0][:48]}“)." if repeated_hooks else "Fokus auf durchgehendes Storytelling."
    summary = (
        f"{len(content_lines)} Zeilen ({total_words} Wörter, {unique_pct} % Wortschatz-Vielfalt, Ø {avg_words_line} Wörter/Zeile). "
        f"Stimmung: {', '.join(mood_tags)}. {hook_note}"
    )

    return {
        "has_lyrics": True,
        "score": score,
        "summary": summary,
        "mood_tags": mood_tags,
        "metrics": {"lines": len(content_lines), "words": total_words, "unique_pct": unique_pct, "sections": len(sections)},
        "tips": tips or ["Textstruktur, Zeilenlänge und Hook-Balance sind sehr stimmig!"],
    }


def analyze_full_mix(
    mix: np.ndarray,
    inst: np.ndarray,
    orig_vox: np.ndarray,
    user_vox: np.ndarray | None,
    user_vox2: np.ndarray | None,
    analysis: dict,
    req: ExportMixRequest,
    sr: int = TARGET_SR,
    lyrics_data: dict | None = None,
    fallback_lyrics: str = "",
    fx_cfg: dict | None = None,
) -> dict:
    """Führt eine ausführliche KI-Studio-Analyse & Bewertung des gesamten Songs durch."""
    mix_rms = _rms(mix)
    mix_peak = float(np.max(np.abs(mix))) if mix.size else 0.0
    lufs = round(_db(mix_rms) - 0.6, 1)
    crest_db = round(_db(mix_peak) - _db(mix_rms), 1)
    clipped_pct = round(float(np.mean(np.abs(mix) >= 0.985) * 100.0), 3)

    # Frequenz-Balance (Bass < 200 Hz, Mitten 200-3500 Hz, Höhen > 3500 Hz)
    seg = mix.mean(axis=1)[: min(len(mix), sr * 45)]
    spec = np.abs(np.fft.rfft(seg * np.hanning(len(seg)))) ** 2 if len(seg) > 64 else np.ones(8)
    freqs = np.fft.rfftfreq(len(seg), d=1.0 / sr) if len(seg) > 64 else np.linspace(0, sr / 2, 8)
    tot_e = float(np.sum(spec) + 1e-12)
    low_pct = round(float(np.sum(spec[(freqs >= 30) & (freqs < 220)]) / tot_e * 100.0), 1)
    mid_pct = round(float(np.sum(spec[(freqs >= 220) & (freqs < 3500)]) / tot_e * 100.0), 1)
    hi_pct = round(float(np.sum(spec[freqs >= 3500]) / tot_e * 100.0), 1)

    # Stereo-Korrelation (-1 = Phasenproblem, 0..+0.85 = breites Stereo, +1 = reines Mono)
    L, R = mix[:, 0].astype(np.float64), mix[:, 1].astype(np.float64)
    stereo_corr = round(float(np.dot(L, R) / (np.linalg.norm(L) * np.linalg.norm(R) + 1e-9)), 2)

    # Lautheits- & Dynamik-Score
    lufs_diff = abs(lufs - (-14.0))
    loudness_score = int(round(max(45.0, min(98.0, 96.0 - lufs_diff * 4.5 - (15.0 if clipped_pct > 0.2 else 0.0)))))

    # Frequenz- & Stereo-Balance-Score
    freq_score = 92
    if low_pct > 58:
        freq_score -= 14
    elif low_pct < 15:
        freq_score -= 10
    if hi_pct < 4.0:
        freq_score -= 12
    elif hi_pct > 32.0:
        freq_score -= 10
    if stereo_corr < 0.15:
        freq_score -= 14
    freq_score = int(max(48, min(98, freq_score)))

    # Vocal-spezifische Bewertung (Balance, Intonation, Timing)
    has_user = user_vox is not None and _rms(user_vox) > 0.004
    root_idx = int(analysis.get("key_root") or 0)
    key_mode = str(analysis.get("key_mode") or "major")
    key_label = str(analysis.get("key_label") or "C Dur")

    strengths: list[str] = []
    tips: list[str] = []

    if has_user:
        u_eff = _rms(user_vox) * (0.0 if req.user_vox_mute else req.user_vox_gain)
        i_eff = _rms(inst) * (0.0 if req.inst_mute else req.inst_gain)
        o_eff = _rms(orig_vox) * (0.0 if req.orig_vox_mute else req.orig_vox_gain)
        vox_ratio = u_eff / (i_eff + 1e-6)

        if 0.65 <= vox_ratio <= 1.35:
            balance_score = 93
            strengths.append("Sehr gute Lautstärke-Balance zwischen deiner Stimme und dem Instrumental.")
        elif vox_ratio < 0.65:
            balance_score = int(max(55, 90 - (0.65 - vox_ratio) * 60))
            tips.append("Deine Stimme liegt etwas zu leise im Mix — hebe den Fader von Audio 1 um +10 % bis +20 % an.")
        else:
            balance_score = int(max(60, 90 - (vox_ratio - 1.35) * 40))
            tips.append("Deine Stimme steht sehr dominant über dem Beat — etwas zurücknehmen (−10 %) lässt den Song geschlossener wirken.")

        if o_eff > u_eff * 0.45 and not req.orig_vox_mute:
            balance_score = max(55, balance_score - 12)
            tips.append("Die Original-Vocals sind noch relativ laut und überlagern sich in den Mitten mit deiner Stimme — nutze die KI-Empfehlung (ca. 0–18 %).")
        else:
            strengths.append("Saubere Trennung zwischen deiner Hauptstimme und den Original-Vocals.")

        avg_cents, pitch_score = _estimate_vocal_pitch_accuracy(user_vox, sr, root_idx, key_mode)
        cur_at = float((fx_cfg or {}).get("autotune_strength") or 0.0)
        if pitch_score >= 86:
            strengths.append(f"Starke Intonation: Deine Stimme liegt sehr sicher in der Song-Tonart {key_label} (Ø {avg_cents} Cent).")
        elif cur_at >= 0.90:
            strengths.append(f"Auto-Tune läuft bereits auf Maximum ({int(round(cur_at * 100))} % auf {key_label}) — für noch glattere Übergänge nutze unten „✨ KI-Verbesserungen automatisch anwenden“.")
        elif pitch_score >= 72:
            tips.append(f"Intonation ist solide (Ø {avg_cents} Cent zu {key_label}) — mit etwas mehr Auto-Tune (+10–15 %) wirkt der Gesang noch geschliffener.")
        else:
            tips.append(f"Einige Töne weichen von {key_label} ab (Ø {avg_cents} Cent) — klicke unten auf „✨ KI-Verbesserungen automatisch anwenden“.")

        timing_ms, t_conf = detect_vocal_timing_offset_ms(user_vox, orig_vox, inst, sr)
        abs_ms = abs(timing_ms) if t_conf >= 0.16 else 0.0
        timing_score = int(round(max(55.0, min(98.0, 98.0 - abs_ms * 0.25))))
        if abs_ms <= 22:
            strengths.append("Timing & Groove sitzen eng am Beat (kein spürbarer Versatz).")
        else:
            tips.append(f"Deine Stimme liegt noch ca. {timing_ms:+.0f} ms neben dem Takt — klicke auf „⏱️ KI-Timing-Sync“ für perfekten Groove.")
    else:
        balance_score = 80
        pitch_score = 0
        timing_score = 0
        tips.append("Es ist noch keine eigene Gesangsspur aktiv — nimm auf Audio 1 ein, damit die KI auch Stimme, Timing und Intonation bewerten kann.")

    # Lautheit & Mastering Hinweise
    if -15.5 <= lufs <= -12.0 and clipped_pct <= 0.1:
        strengths.append(f"Perfekte Streaming-Lautheit ({lufs} LUFS) mit sauberem Headroom ohne Verzerrung.")
    elif lufs < -16.0:
        tips.append(f"Der Mix ist mit {lufs} LUFS noch etwas leise für Spotify/YouTube (Ziel: ca. −14 LUFS) — aktiviere „🎚️ KI-Mastering“!")
    elif lufs > -11.0 or clipped_pct > 0.2:
        tips.append(f"Der Mix ist sehr heiß ausgesteuert ({lufs} LUFS) — aktiviere „🎚️ KI-Mastering“, damit der True-Peak-Limiter Übersteuerungen sauber abfängt.")

    if hi_pct < 4.5:
        tips.append("Die Höhen wirken etwas matt — KI-Mastering hebt Air & Präsenz automatisch für modernen Glanz an.")
    elif low_pct > 56:
        tips.append("Der Bassbereich ist sehr kräftig — KI-Mastering strafft den Sub-Bass unter 30 Hz für klareren Druck.")
    else:
        strengths.append(f"Ausgewogenes Frequenzbild (Bass {low_pct} % · Mitten {mid_pct} % · Höhen {hi_pct} %).")

    if 0.25 <= stereo_corr <= 0.90:
        strengths.append(f"Angenehme Stereo-Breite und sichere Mono-Kompatibilität (Korrelation {stereo_corr}).")

    if user_vox2 is not None and not req.user_vox2_mute:
        mode_lbl = "Fusion (Fülliger Chor)" if req.chorus_mode == "fuse" else "Ersetzen (Spur 1 ausgeblendet)"
        strengths.append(f"2. Chorus-Spur aktiv im Modus „{mode_lbl}“.")

    # Gesamt-Score & Urteil
    scores = [loudness_score, freq_score, balance_score] + ([pitch_score, timing_score] if has_user else [])
    overall = int(round(sum(scores) / len(scores)))
    if overall >= 88:
        verdict = "Release-reif! Dein Song klingt rund, klar und professionell abgemischt."
        grade = "Sehr gut (Release-ready)"
    elif overall >= 76:
        verdict = "Starker Mix! Mit 1–2 kleinen Feinschliffen (siehe Tipps) klingt der Track absolut studioreif."
        grade = "Gut (Fast fertig)"
    else:
        verdict = "Gute Basis! Mit KI-Vocal-Effekten, Timing-Sync und KI-Mastering holst du hier noch richtig viel heraus."
        grade = "Ausbaufähig"

    social = _analyze_social_media_fit(mix, user_vox, orig_vox, analysis, lufs, hi_pct, sr)
    text_analysis = _analyze_lyrics_text(lyrics_data, fallback_lyrics)

    return {
        "overall_score": overall,
        "grade": grade,
        "verdict": verdict,
        "mastering_active": bool(req.apply_mastering),
        "metrics": {
            "lufs": lufs,
            "crest_db": crest_db,
            "peak_db": _db(mix_peak),
            "clipped_pct": clipped_pct,
            "low_pct": low_pct,
            "mid_pct": mid_pct,
            "hi_pct": hi_pct,
            "stereo_corr": stereo_corr,
            "bpm": analysis.get("bpm"),
            "key_label": key_label,
        },
        "categories": [
            {"name": "Stimm- & Mix-Balance", "score": balance_score},
            {"name": "Lautheit & Mastering", "score": loudness_score},
            {"name": "Frequenz- & Stereo-Bild", "score": freq_score},
            *([{"name": "Intonation (Tonart)", "score": pitch_score}, {"name": "Timing & Groove", "score": timing_score}] if has_user else []),
        ],
        "strengths": strengths,
        "tips": tips,
        "social": social,
        "text_analysis": text_analysis,
    }


class ExportMixRequest(BaseModel):
    title: str = ""
    inst_gain: float = 0.92
    inst_pan: float = 0.0
    inst_mute: bool = False
    orig_vox_gain: float = 0.16
    orig_vox_pan: float = 0.0
    orig_vox_mute: bool = False
    user_vox_gain: float = 1.0
    user_vox_pan: float = 0.0
    user_vox_mute: bool = False
    use_fx_vocal: bool = True
    offset_ms: float = 0.0
    user_vox2_gain: float = 1.0
    user_vox2_pan: float = 0.0
    user_vox2_mute: bool = False
    use_fx_vocal2: bool = True
    offset2_ms: float = 0.0
    orig_vox_chorus_only: bool = False
    user_vox_chorus_only: bool = False
    chorus_mode: str = "fuse"
    apply_mastering: bool = True
    save_to_library: bool = False


def _get_project_row(pid: str, owner: str) -> dict:
    row = db.one("SELECT * FROM daw_projects WHERE id=? AND owner=?", (pid, owner))
    if not row:
        raise HTTPException(404, "Studio-Projekt wurde nicht gefunden.")
    return row


def _project_payload(row: dict) -> dict:
    pid = row["id"]
    pdir = _project_dir(pid)
    has_raw = (pdir / "user_vocal_raw.wav").is_file()
    has_fx = (pdir / "user_vocal_fx.wav").is_file()
    has_raw2 = (pdir / "user_vocal2_raw.wav").is_file()
    has_fx2 = (pdir / "user_vocal2_fx.wav").is_file()
    rec_meta = json.loads(row["recording_meta"]) if row["recording_meta"] else {}
    return {
        "id": pid,
        "title": row["title"],
        "source_song_id": row["source_song_id"],
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
        "separation_mode": row["separation_mode"],
        "duration": row["duration"],
        "analysis": json.loads(row["analysis_json"]) if row["analysis_json"] else {},
        "fx": json.loads(row["fx_json"]) if row["fx_json"] else None,
        "mix_recommendation": json.loads(row["mix_rec_json"]) if row["mix_rec_json"] else None,
        "recording_meta": rec_meta,
        "gaps": rec_meta.get("gaps") or [],
        "lyrics": json.loads(row["lyrics_json"]) if row.get("lyrics_json") else {"source": "none", "segments": []},
        "tracks": {
            "instrumental": f"/api/daw/projects/{pid}/audio/instrumental",
            "vocals": f"/api/daw/projects/{pid}/audio/vocals",
            "original": f"/api/daw/projects/{pid}/audio/original",
            "user_vocal_raw": f"/api/daw/projects/{pid}/audio/user_vocal_raw" if has_raw else None,
            "user_vocal_fx": f"/api/daw/projects/{pid}/audio/user_vocal_fx" if has_fx else None,
            "user_vocal2_raw": f"/api/daw/projects/{pid}/audio/user_vocal2_raw" if has_raw2 else None,
            "user_vocal2_fx": f"/api/daw/projects/{pid}/audio/user_vocal2_fx" if has_fx2 else None,
        },
    }


def _apply_pan(stereo: np.ndarray, pan: float) -> np.ndarray:
    p = float(np.clip(pan, -1.0, 1.0))
    angle = (p + 1.0) * math.pi * 0.25
    g_l = math.cos(angle) * math.sqrt(2.0)
    g_r = math.sin(angle) * math.sqrt(2.0)
    return np.column_stack([stereo[:, 0] * g_l, stereo[:, 1] * g_r]).astype(np.float32)


# ---------------------------------------------------------------- Routes


@router.get("/api/daw/models/status")
def daw_models_status():
    return get_ai_models_status()


@router.post("/api/daw/models/install")
def daw_models_install():
    with _install_lock:
        if _install_state["running"]:
            return {"started": False, "status": get_ai_models_status()}
        _install_state.update(running=True, done=False, error="", progress="Starte Installation der Studio-KI-Modelle …")
        t = threading.Thread(target=_run_model_install_worker, daemon=True)
        t.start()
    return {"started": True, "status": get_ai_models_status()}


@router.get("/api/daw/projects")
def list_daw_projects(request: Request):
    owner = request.state.user["account_id"]
    rows = db.query(
        "SELECT * FROM daw_projects WHERE owner=? ORDER BY updated_at DESC LIMIT 40",
        (owner,),
    )
    return [_project_payload(r) for r in rows]


@router.post("/api/daw/separate")
async def separate_for_studio(
    request: Request,
    song_id: str = Form(""),
    title: str = Form(""),
    file: UploadFile | None = File(None),
):
    owner = request.state.user["account_id"]
    pid = uuid.uuid4().hex[:12]
    pdir = _project_dir(pid)

    meta_hint: dict = {}
    src_song_id: str | None = None
    fallback_lyrics = ""
    vocal_lang = ""
    tmp_upload: Path | None = None

    try:
        if song_id:
            song = db.one("SELECT * FROM songs WHERE id=? AND owner=?", (song_id, owner))
            if not song or song["status"] != "done" or not song["file"]:
                raise HTTPException(404, "Ausgewählter Song ist nicht verfügbar.")
            src_path = db.songs_dir() / song["file"]
            if not src_path.is_file():
                raise HTTPException(404, "Audiodatei des Songs wurde nicht gefunden.")
            src_song_id = song_id
            proj_title = title.strip() or song["title"] or (song["caption"] or "Song").split(",")[0][:60]
            res_meta = json.loads(song["result_meta"]) if song["result_meta"] else {}
            params = json.loads(song["params"]) if song["params"] else {}
            fallback_lyrics = (res_meta.get("lyrics") or song.get("lyrics") or "").strip()
            vocal_lang = (res_meta.get("vocal_language") or params.get("vocal_language") or "").strip()
            meta_hint = {
                "bpm": res_meta.get("bpm") or params.get("bpm"),
                "keyscale": res_meta.get("keyscale") or params.get("keyscale"),
                "caption": song["caption"] or "",
            }
        elif file and file.filename:
            raw = await file.read()
            if not raw:
                raise HTTPException(422, "Die hochgeladene Audiodatei ist leer.")
            if len(raw) > MAX_UPLOAD_BYTES:
                raise HTTPException(413, "Audiodatei ist zu groß (max. 120 MB).")
            ext = Path(file.filename).suffix.lower() or ".wav"
            tmp_upload = pdir / f"upload{ext}"
            tmp_upload.write_bytes(raw)
            src_path = tmp_upload
            proj_title = title.strip() or Path(file.filename).stem[:80]
        else:
            raise HTTPException(422, "Bitte einen Song aus der Bibliothek wählen oder eine Audiodatei hochladen.")

        sep_mode, orig, inst, vox, sr = await asyncio.to_thread(separate_song_stems, src_path, pdir)
        analysis = await asyncio.to_thread(analyze_song, orig, inst, vox, sr, meta_hint)
        mix_rec = await asyncio.to_thread(compute_mix_recommendation, inst, vox, None, analysis)

        # Lyrics direkt aus Song-Metadaten vorbereiten (Whisper läuft erst auf Klick, damit Song-Laden nicht blockiert!)
        lyrics_data = {"source": "none", "segments": []}
        if fallback_lyrics and fallback_lyrics != "[Instrumental]":
            raw_lines = [ln.strip() for ln in fallback_lyrics.splitlines() if ln.strip()]
            if not _is_hallucinated_lyrics(raw_lines):
                segs = _distribute_lyrics_lines(fallback_lyrics, analysis["duration"], vox, sr)
                lyrics_data = {"source": "song_metadata", "segments": segs}

        ts = _now()
        db.execute(
            """
            INSERT INTO daw_projects(
                id, owner, title, source_song_id, created_at, updated_at,
                separation_mode, duration, analysis_json, fx_json, mix_rec_json, recording_meta, lyrics_json
            ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)
            """,
            (
                pid, owner, proj_title, src_song_id, ts, ts,
                sep_mode, analysis["duration"],
                json.dumps(analysis), None, json.dumps(mix_rec), json.dumps({}), json.dumps(lyrics_data),
            ),
        )
        return _project_payload(_get_project_row(pid, owner))
    except HTTPException:
        shutil.rmtree(pdir, ignore_errors=True)
        raise
    except Exception as exc:
        shutil.rmtree(pdir, ignore_errors=True)
        log.exception("Stem-Trennung fehlgeschlagen")
        raise HTTPException(500, f"Song-Trennung fehlgeschlagen: {exc}") from exc
    finally:
        if tmp_upload and tmp_upload.is_file():
            tmp_upload.unlink(missing_ok=True)


@router.post("/api/daw/projects/{pid}/reseparate")
async def reseparate_project(pid: str, request: Request):
    """Trennt ein bestehendes Studio-Projekt erneut mit dem aktuell besten KI-Modell (z.B. nach Modell-Download),
    ohne eigene Gesangsaufnahmen zu verlieren."""
    owner = request.state.user["account_id"]
    row = _get_project_row(pid, owner)
    pdir = _project_dir(pid)
    orig_wav = pdir / "original.wav"
    if not orig_wav.is_file():
        raise HTTPException(404, "Original-Audio des Projekts nicht gefunden.")

    sep_mode, orig, inst, vox, sr = await asyncio.to_thread(separate_song_stems, orig_wav, pdir)
    old_analysis = json.loads(row["analysis_json"]) if row["analysis_json"] else {}
    analysis = await asyncio.to_thread(analyze_song, orig, inst, vox, sr, old_analysis)

    u1 = (await asyncio.to_thread(_decode_to_wav_array, pdir / "user_vocal_raw.wav", TARGET_SR))[0] if (pdir / "user_vocal_raw.wav").is_file() else None
    u2 = (await asyncio.to_thread(_decode_to_wav_array, pdir / "user_vocal2_raw.wav", TARGET_SR))[0] if (pdir / "user_vocal2_raw.wav").is_file() else None
    mix_rec = await asyncio.to_thread(compute_mix_recommendation, inst, vox, u1 if u1 is not None else u2, analysis)

    rec_meta = json.loads(row["recording_meta"]) if row["recording_meta"] else {}
    if u1 is not None:
        rec_meta["gaps"] = await asyncio.to_thread(detect_vocal_gaps, vox, u1, u2, sr)

    db.execute(
        "UPDATE daw_projects SET updated_at=?, separation_mode=?, analysis_json=?, mix_rec_json=?, recording_meta=? WHERE id=? AND owner=?",
        (_now(), sep_mode, json.dumps(analysis), json.dumps(mix_rec), json.dumps(rec_meta), pid, owner),
    )
    return _project_payload(_get_project_row(pid, owner))


@router.get("/api/daw/projects/{pid}")
def get_daw_project(pid: str, request: Request):
    owner = request.state.user["account_id"]
    return _project_payload(_get_project_row(pid, owner))


@router.get("/api/daw/projects/{pid}/audio/{stem}")
def get_daw_audio(pid: str, stem: str, request: Request):
    owner = request.state.user["account_id"]
    _get_project_row(pid, owner)
    allowed = {
        "original", "instrumental", "vocals",
        "user_vocal_raw", "user_vocal_fx",
        "user_vocal2_raw", "user_vocal2_fx",
        "mixdown",
    }
    if stem not in allowed:
        raise HTTPException(404)
    path = _project_dir(pid) / f"{stem}.wav"
    if not path.is_file():
        raise HTTPException(404, "Audiospur nicht vorhanden.")
    return FileResponse(path, media_type="audio/wav", headers={"Cache-Control": "no-store"})


@router.post("/api/daw/projects/{pid}/lyrics/detect")
async def detect_project_lyrics(pid: str, request: Request):
    """Erkennt Lyrics automatisch aus der getrennten Original-Vocal-Spur (Whisper / OpenAI / DB)."""
    owner = request.state.user["account_id"]
    row = _get_project_row(pid, owner)
    pdir = _project_dir(pid)
    vox_wav = pdir / "vocals.wav"
    if not vox_wav.is_file():
        raise HTTPException(404, "Original-Vocal-Spur nicht gefunden.")

    fallback_text = ""
    lang = ""
    if row["source_song_id"]:
        song = db.one("SELECT lyrics, result_meta, params FROM songs WHERE id=? AND owner=?", (row["source_song_id"], owner))
        if song:
            rm = json.loads(song["result_meta"]) if song["result_meta"] else {}
            pr = json.loads(song["params"]) if song["params"] else {}
            fallback_text = (rm.get("lyrics") or song.get("lyrics") or "").strip()
            lang = (rm.get("vocal_language") or pr.get("vocal_language") or "").strip()

    lyrics_data = await asyncio.to_thread(auto_detect_lyrics, vox_wav, float(row["duration"] or 0), fallback_text, lang)
    db.execute(
        "UPDATE daw_projects SET updated_at=?, lyrics_json=? WHERE id=? AND owner=?",
        (_now(), json.dumps(lyrics_data), pid, owner),
    )
    return _project_payload(_get_project_row(pid, owner))


@router.put("/api/daw/projects/{pid}/lyrics")
async def update_project_lyrics(pid: str, req: LyricsUpdateRequest, request: Request):
    owner = request.state.user["account_id"]
    row = _get_project_row(pid, owner)
    pdir = _project_dir(pid)
    vox_arr, sr = await asyncio.to_thread(_decode_to_wav_array, pdir / "vocals.wav", TARGET_SR)
    segs = _distribute_lyrics_lines(req.text, float(row["duration"] or 0), vox_arr, sr)
    lyrics_data = {"source": "manual", "segments": segs}
    db.execute(
        "UPDATE daw_projects SET updated_at=?, lyrics_json=? WHERE id=? AND owner=?",
        (_now(), json.dumps(lyrics_data), pid, owner),
    )
    return _project_payload(_get_project_row(pid, owner))


@router.post("/api/daw/projects/{pid}/recording")
async def upload_recording(
    pid: str,
    request: Request,
    file: UploadFile = File(...),
    offset_ms: float = Form(0.0),
    track: int = Form(1),
    name: str = Form(""),
):
    owner = request.state.user["account_id"]
    row = _get_project_row(pid, owner)
    raw = await file.read()
    if not raw or len(raw) < 128:
        raise HTTPException(422, "Aufnahme ist leer.")
    if len(raw) > MAX_UPLOAD_BYTES:
        raise HTTPException(413, "Aufnahme ist zu groß.")

    track_num = 2 if int(track) == 2 else 1
    pdir = _project_dir(pid)
    ext = Path(file.filename or "take.wav").suffix.lower() or ".wav"
    tmp_path = pdir / f"tmp_rec_{track_num}{ext}"
    tmp_path.write_bytes(raw)
    try:
        rec_stereo, sr = await asyncio.to_thread(_decode_to_wav_array, tmp_path, TARGET_SR)
        raw_wav = pdir / ("user_vocal2_raw.wav" if track_num == 2 else "user_vocal_raw.wav")
        fx_wav = pdir / ("user_vocal2_fx.wav" if track_num == 2 else "user_vocal_fx.wav")
        # Auf Spur 2 (Overdub/Chorus): neuen Take mit bereits vorhandenen Stellen auf Spur 2 kombinieren statt alles zu überschreiben!
        if track_num == 2 and raw_wav.is_file():
            try:
                old_arr, _ = await asyncio.to_thread(_decode_to_wav_array, raw_wav, sr)
                max_n = max(len(old_arr), len(rec_stereo))
                merged = np.zeros((max_n, 2), dtype=np.float32)
                merged[: len(old_arr)] = old_arr
                # Nur dort überschreiben, wo der neue Take tatsächlich Signal enthält (nicht die Stille davor)
                new_mono = np.abs(rec_stereo).max(axis=1)
                nz = np.where(new_mono > 1e-4)[0]
                if len(nz) > 0:
                    s0, s1 = int(nz[0]), int(nz[-1]) + 1
                    merged[s0:s1] = rec_stereo[s0:s1]
                rec_stereo = merged
            except Exception:
                pass
        _write_wav(raw_wav, rec_stereo, sr)
        fx_wav.unlink(missing_ok=True)

        analysis = json.loads(row["analysis_json"]) if row["analysis_json"] else {}
        inst, _ = await asyncio.to_thread(_decode_to_wav_array, pdir / "instrumental.wav", TARGET_SR)
        orig_vox, _ = await asyncio.to_thread(_decode_to_wav_array, pdir / "vocals.wav", TARGET_SR)

        # Automatische KI-Latenz-/Timing-Erkennung
        auto_offset_ms, sync_conf = await asyncio.to_thread(detect_vocal_timing_offset_ms, rec_stereo, orig_vox, inst, sr)
        effective_offset = auto_offset_ms if (abs(offset_ms) < 1.0 and abs(auto_offset_ms) >= 12.0) else float(offset_ms)

        # Beide eigenen Spuren für KI-Lücken- & Mix-Analyse laden
        u1 = rec_stereo if track_num == 1 else (
            (await asyncio.to_thread(_decode_to_wav_array, pdir / "user_vocal_raw.wav", TARGET_SR))[0]
            if (pdir / "user_vocal_raw.wav").is_file() else None
        )
        u2 = rec_stereo if track_num == 2 else (
            (await asyncio.to_thread(_decode_to_wav_array, pdir / "user_vocal2_raw.wav", TARGET_SR))[0]
            if (pdir / "user_vocal2_raw.wav").is_file() else None
        )
        gaps = await asyncio.to_thread(detect_vocal_gaps, orig_vox, u1, u2, sr)
        mix_rec = await asyncio.to_thread(compute_mix_recommendation, inst, orig_vox, u1 if u1 is not None else u2, analysis)

        rec_meta = json.loads(row["recording_meta"]) if row["recording_meta"] else {}
        if track_num == 1:
            rec_meta.update({
                "duration": round(len(rec_stereo) / sr, 2),
                "offset_ms": round(effective_offset, 1),
                "auto_detected_offset_ms": round(auto_offset_ms, 1),
                "timing_confidence": sync_conf,
                "rms_db": _db(_rms(rec_stereo)),
                "recorded_at": _now(),
            })
        else:
            rec_meta.update({
                "duration2": round(len(rec_stereo) / sr, 2),
                "offset2_ms": round(effective_offset, 1),
                "auto_detected_offset2_ms": round(auto_offset_ms, 1),
                "timing_confidence2": sync_conf,
                "rms2_db": _db(_rms(rec_stereo)),
                "recorded2_at": _now(),
            })
        rec_meta["gaps"] = gaps

        db.execute(
            "UPDATE daw_projects SET updated_at=?, mix_rec_json=?, recording_meta=? WHERE id=? AND owner=?",
            (_now(), json.dumps(mix_rec), json.dumps(rec_meta), pid, owner),
        )
        # Aufnahme zusätzlich als benannte Datei in daw_recordings sichern (jederzeit umbenennbar, wiederladbar & löschbar)
        rec_id = uuid.uuid4().hex[:12]
        rec_name = (name or "").strip()[:120] or f"{row['title']} – Spur {track_num} ({datetime.now().strftime('%d.%m. %H:%M')})"
        rec_fname = f"{rec_id}.wav"
        _write_wav(_recordings_dir() / rec_fname, rec_stereo, sr)
        ts_now = _now()
        db.execute(
            "INSERT INTO daw_recordings(id, owner, project_id, track_num, name, filename, duration, created_at, updated_at) "
            "VALUES(?,?,?,?,?,?,?,?,?)",
            (rec_id, owner, pid, track_num, rec_name, rec_fname, round(len(rec_stereo) / sr, 2), ts_now, ts_now),
        )
        payload = _project_payload(_get_project_row(pid, owner))
        payload["saved_recording_id"] = rec_id
        payload["saved_recording_name"] = rec_name
        return payload
    finally:
        tmp_path.unlink(missing_ok=True)


@router.delete("/api/daw/projects/{pid}/recording/{track}")
async def delete_recording_track(pid: str, track: int, request: Request):
    owner = request.state.user["account_id"]
    row = _get_project_row(pid, owner)
    pdir = _project_dir(pid)
    if track == 2:
        (pdir / "user_vocal2_raw.wav").unlink(missing_ok=True)
        (pdir / "user_vocal2_fx.wav").unlink(missing_ok=True)
    else:
        (pdir / "user_vocal_raw.wav").unlink(missing_ok=True)
        (pdir / "user_vocal_fx.wav").unlink(missing_ok=True)

    orig_vox, sr = await asyncio.to_thread(_decode_to_wav_array, pdir / "vocals.wav", TARGET_SR)
    u1 = (await asyncio.to_thread(_decode_to_wav_array, pdir / "user_vocal_raw.wav", TARGET_SR))[0] if (pdir / "user_vocal_raw.wav").is_file() else None
    u2 = (await asyncio.to_thread(_decode_to_wav_array, pdir / "user_vocal2_raw.wav", TARGET_SR))[0] if (pdir / "user_vocal2_raw.wav").is_file() else None
    gaps = await asyncio.to_thread(detect_vocal_gaps, orig_vox, u1, u2, sr)
    rec_meta = json.loads(row["recording_meta"]) if row["recording_meta"] else {}
    rec_meta["gaps"] = gaps
    db.execute(
        "UPDATE daw_projects SET updated_at=?, recording_meta=? WHERE id=? AND owner=?",
        (_now(), json.dumps(rec_meta), pid, owner),
    )
    return _project_payload(_get_project_row(pid, owner))


@router.post("/api/daw/projects/{pid}/auto-sync")
async def auto_sync_recording(pid: str, request: Request):
    """Richtet die eigene Aufnahme per KI exakt auf den Song-Takt / die Original-Vocals aus."""
    owner = request.state.user["account_id"]
    row = _get_project_row(pid, owner)
    pdir = _project_dir(pid)
    raw_wav = pdir / "user_vocal_raw.wav"
    if not raw_wav.is_file():
        raise HTTPException(409, "Bitte zuerst deine eigene Stimme aufnehmen.")

    rec_stereo, sr = await asyncio.to_thread(_decode_to_wav_array, raw_wav, TARGET_SR)
    inst, _ = await asyncio.to_thread(_decode_to_wav_array, pdir / "instrumental.wav", TARGET_SR)
    orig_vox, _ = await asyncio.to_thread(_decode_to_wav_array, pdir / "vocals.wav", TARGET_SR)

    auto_offset_ms, sync_conf = await asyncio.to_thread(detect_vocal_timing_offset_ms, rec_stereo, orig_vox, inst, sr)
    rec_meta = json.loads(row["recording_meta"]) if row["recording_meta"] else {}
    rec_meta["offset_ms"] = round(auto_offset_ms, 1)
    rec_meta["auto_detected_offset_ms"] = round(auto_offset_ms, 1)
    rec_meta["timing_confidence"] = sync_conf

    db.execute(
        "UPDATE daw_projects SET updated_at=?, recording_meta=? WHERE id=? AND owner=?",
        (_now(), json.dumps(rec_meta), pid, owner),
    )
    return _project_payload(_get_project_row(pid, owner))


@router.post("/api/daw/projects/{pid}/ai-vocal-fx")
async def run_ai_vocal_fx(pid: str, req: VocalFxRequest, request: Request):
    owner = request.state.user["account_id"]
    row = _get_project_row(pid, owner)
    pdir = _project_dir(pid)
    raw1 = pdir / "user_vocal_raw.wav"
    raw2 = pdir / "user_vocal2_raw.wav"
    if not raw1.is_file() and not raw2.is_file():
        raise HTTPException(409, "Bitte zuerst deine eigene Gesangsspur aufnehmen.")

    analysis = json.loads(row["analysis_json"]) if row["analysis_json"] else {}
    inst, sr = await asyncio.to_thread(_decode_to_wav_array, pdir / "instrumental.wav", TARGET_SR)
    orig_vox, _ = await asyncio.to_thread(_decode_to_wav_array, pdir / "vocals.wav", TARGET_SR)
    rec_meta = json.loads(row["recording_meta"]) if row["recording_meta"] else {}

    targets: list[tuple[int, Path, Path]] = []
    if req.track in (0, 1) and raw1.is_file():
        targets.append((1, raw1, pdir / "user_vocal_fx.wav"))
    if req.track in (0, 2) and raw2.is_file():
        targets.append((2, raw2, pdir / "user_vocal2_fx.wav"))

    last_fx = None
    proc1 = None
    proc2 = None
    for t_num, src_p, dst_p in targets:
        raw_stereo, _ = await asyncio.to_thread(_decode_to_wav_array, src_p, TARGET_SR)
        timing_shift_ms = 0.0
        if req.auto_timing_sync:
            timing_shift_ms, _ = await asyncio.to_thread(detect_vocal_timing_offset_ms, raw_stereo, orig_vox, inst, sr)

        fx = compute_auto_fx_preset(analysis, raw_stereo, timing_shift_ms=timing_shift_ms, sr=sr)
        if not req.auto:
            fx["auto"] = False
        fx["auto_timing_sync"] = bool(req.auto_timing_sync)
        if req.autotune_strength is not None:
            fx["autotune_strength"] = float(np.clip(req.autotune_strength, 0.0, 1.0))
        if req.key_root is not None:
            fx["key_root"] = int(req.key_root) % 12
        if req.key_mode in ("major", "minor"):
            fx["key_mode"] = req.key_mode
        fx["key_label"] = f"{NOTE_NAMES[int(fx['key_root'])]} {'Moll' if fx['key_mode'] == 'minor' else 'Dur'}"
        if req.echo_mix is not None:
            fx["echo_mix"] = float(np.clip(req.echo_mix, 0.0, 0.65))
        if req.echo_feedback is not None:
            fx["echo_feedback"] = float(np.clip(req.echo_feedback, 0.0, 0.6))
        if req.echo_delay_ms is not None:
            fx["echo_delay_ms"] = float(np.clip(req.echo_delay_ms, 40.0, 900.0))
        if req.reverb_mix is not None:
            fx["reverb_mix"] = float(np.clip(req.reverb_mix, 0.0, 0.65))
        if req.reverb_decay is not None:
            fx["reverb_decay"] = float(np.clip(req.reverb_decay, 0.3, 3.8))
        if req.eq_presence_db is not None:
            fx["eq_presence_db"] = float(np.clip(req.eq_presence_db, -6.0, 8.0))
        if req.eq_air_db is not None:
            fx["eq_air_db"] = float(np.clip(req.eq_air_db, -6.0, 8.0))
        if req.mud_cut_db is not None:
            fx["mud_cut_db"] = float(np.clip(req.mud_cut_db, 0.0, 8.0))
        if req.comp_ratio is not None:
            fx["comp_ratio"] = float(np.clip(req.comp_ratio, 1.0, 8.0))
        if req.noise_gate is not None:
            fx["noise_gate"] = float(np.clip(req.noise_gate, 0.0, 1.0))
        if req.vocal_rider is not None:
            fx["vocal_rider"] = float(np.clip(req.vocal_rider, 0.0, 1.0))
        if req.deesser is not None:
            fx["deesser"] = float(np.clip(req.deesser, 0.0, 1.0))
        if req.warmth is not None:
            fx["warmth"] = float(np.clip(req.warmth, 0.0, 1.0))
        if req.doubler is not None:
            fx["doubler"] = float(np.clip(req.doubler, 0.0, 1.0))
        if req.fx_sidechain is not None:
            fx["fx_sidechain"] = float(np.clip(req.fx_sidechain, 0.0, 1.0))

        if not req.auto:
            t_txt = f" · Timing {timing_shift_ms:+.0f} ms" if abs(timing_shift_ms) >= 5 else ""
            fx["summary"] = (
                f"Angepasste Vocal-Kette · Tonart {fx['key_label']}{t_txt}: "
                f"Auto-Tune {int(round(fx['autotune_strength'] * 100))} %, "
                f"Gate {int(round(fx['noise_gate'] * 100))} %, Rider {int(round(fx['vocal_rider'] * 100))} %, "
                f"Anti-Mulm -{fx['mud_cut_db']:.1f} dB, Doubler {int(round(fx['doubler'] * 100))} %, "
                f"Echo {int(round(fx['echo_delay_ms']))} ms ({int(round(fx['echo_mix'] * 100))} %), "
                f"Hall {fx['reverb_decay']:.1f} s ({int(round(fx['reverb_mix'] * 100))} %)."
            )

        # WICHTIG: KI-Timing-Sync VOR der GPU-DSP-Kette einbacken (sonst wurde der Shift auf CUDA übersprungen!)
        aligned_stereo = (
            await asyncio.to_thread(shift_audio_ms, raw_stereo, timing_shift_ms, sr)
            if abs(timing_shift_ms) >= 3.0
            else raw_stereo
        )

        # GPU-beschleunigte Vocal-Effektkette (CUDA), falls Grafikkarte verfügbar – sonst CPU-Fallback
        gpu_res = await asyncio.to_thread(
            gpu_dsp.run_vocal_fx_gpu,
            aligned_stereo,
            sr,
            root_idx=int(fx.get("key_root", 0)),
            mode=str(fx.get("key_mode", "minor")),
            bpm=float(analysis.get("bpm") or 120.0),
            autotune=float(fx.get("autotune_strength", 0.0)),
            echo=float(fx.get("echo_mix", 0.0)),
            echo_delay_ms=float(fx.get("echo_delay_ms", 240.0)),
            echo_feedback=float(fx.get("echo_feedback", 0.28)),
            reverb=float(fx.get("reverb_mix", 0.0)),
            reverb_decay=float(fx.get("reverb_decay", 1.5)),
            eq_preset="studio" if float(fx.get("eq_presence_db", 0.0)) >= 2.0 else "warm",
            eq_presence_db=float(fx.get("eq_presence_db", 2.2)),
            eq_air_db=float(fx.get("eq_air_db", 2.0)),
            mud_cut_db=float(fx.get("mud_cut_db", 1.8)),
            compressor=float(np.clip((float(fx.get("comp_ratio", 3.0)) - 1.0) / 5.0, 0.1, 1.0)),
            deesser=float(fx.get("deesser", 0.4)),
            noise_gate=float(fx.get("noise_gate", 0.35)),
            vocal_rider=float(fx.get("vocal_rider", 0.5)),
            warmth=float(fx.get("warmth", 0.3)),
            doubler=float(fx.get("doubler", 0.25)),
            fx_sidechain=float(fx.get("fx_sidechain", 0.55)),
        )
        if gpu_res is not None:
            processed, dsp_device = gpu_res
            fx["dsp_device"] = dsp_device
            fx["summary"] = (fx.get("summary") or "") + f" · ⚡ GPU-DSP ({dsp_device})"
        else:
            processed = await asyncio.to_thread(process_vocal_chain, raw_stereo, sr, analysis, fx)
            fx["dsp_device"] = "cpu"
        _write_wav(dst_p, processed, sr)
        last_fx = fx
        if t_num == 1:
            proc1 = processed
            if req.auto_timing_sync and abs(timing_shift_ms) >= 3.0:
                rec_meta["offset_ms"] = 0.0
                rec_meta["baked_timing_shift_ms"] = round(timing_shift_ms, 1)
        else:
            proc2 = processed
            if req.auto_timing_sync and abs(timing_shift_ms) >= 3.0:
                rec_meta["offset2_ms"] = 0.0
                rec_meta["baked_timing_shift2_ms"] = round(timing_shift_ms, 1)

    # Falls beide Spuren vorhanden sind: Chorus-Modus anwenden ("replace" = Spur 1 ausblenden, "fuse" = als Einheit verschmelzen)
    chorus_mode = req.chorus_mode if req.chorus_mode in ("fuse", "replace", "independent") else "fuse"
    if proc1 is not None and proc2 is not None:
        if chorus_mode == "replace":
            proc1 = await asyncio.to_thread(_duck_track1_where_track2_active, proc1, proc2, sr)
            _write_wav(pdir / "user_vocal_fx.wav", proc1, sr)
            if last_fx:
                last_fx["chorus_mode"] = "replace"
                last_fx["summary"] = (last_fx.get("summary") or "") + " · Chorus-Modus: Spur 1 wird bei Spur 2 sauber ausgeblendet."
        elif chorus_mode == "fuse":
            proc2, fuse_ms = await asyncio.to_thread(_fuse_chorus_track2, proc2, proc1, inst, sr)
            _write_wav(pdir / "user_vocal2_fx.wav", proc2, sr)
            if last_fx:
                last_fx["chorus_mode"] = "fuse"
                last_fx["summary"] = (last_fx.get("summary") or "") + f" · Chorus-Fusion: Spur 2 exakt auf Spur 1 synchronisiert ({fuse_ms:+.0f} ms) & füllig im Stereo-Panorama verschmolzen."

    rec_meta["chorus_mode"] = chorus_mode
    mix_ref = proc1 if proc1 is not None else proc2
    mix_rec = await asyncio.to_thread(compute_mix_recommendation, inst, orig_vox, mix_ref, analysis)
    rec_meta["gaps"] = await asyncio.to_thread(detect_vocal_gaps, orig_vox, proc1, proc2, sr)

    db.execute(
        "UPDATE daw_projects SET updated_at=?, fx_json=?, mix_rec_json=?, recording_meta=? WHERE id=? AND owner=?",
        (_now(), json.dumps(last_fx), json.dumps(mix_rec), json.dumps(rec_meta), pid, owner),
    )
    return _project_payload(_get_project_row(pid, owner))


def _analysis_row_out(row: dict) -> dict:
    rep = json.loads(row["report_json"]) if row.get("report_json") else {}
    return {
        "id": row["id"],
        "project_id": row["project_id"],
        "title": row["title"],
        "overall_score": row["overall_score"],
        "grade": row["grade"],
        "share_path": f"/analysis/{row['share_token']}" if row.get("share_token") else None,
        "created_at": row["created_at"],
        "report": rep,
    }


@router.post("/api/daw/projects/{pid}/analyze-mix")
async def analyze_daw_mix(pid: str, req: ExportMixRequest, request: Request):
    """Analysiert den aktuellen Studio-Mix komplett (Audio, Social-Media-KI & Lyrics) und speichert die Analyse."""
    owner = request.state.user["account_id"]
    row = _get_project_row(pid, owner)
    pdir = _project_dir(pid)
    analysis = json.loads(row["analysis_json"]) if row["analysis_json"] else {}
    lyrics_data = json.loads(row["lyrics_json"]) if row.get("lyrics_json") else {}

    fallback_lyrics = ""
    if row.get("source_song_id"):
        srow = db.one("SELECT lyrics, result_meta FROM songs WHERE id=? AND owner=?", (row["source_song_id"], owner))
        if srow:
            rm = json.loads(srow["result_meta"]) if srow["result_meta"] else {}
            fallback_lyrics = (rm.get("lyrics") or srow.get("lyrics") or "").strip()

    fx_cfg = json.loads(row["fx_json"]) if row.get("fx_json") else {}
    mix, inst, orig_vox, u1, u2 = await asyncio.to_thread(_build_mix_array, pdir, req, TARGET_SR, lyrics_data)
    report = await asyncio.to_thread(
        analyze_full_mix, mix, inst, orig_vox, u1, u2, analysis, req, TARGET_SR, lyrics_data, fallback_lyrics, fx_cfg
    )

    aid = uuid.uuid4().hex[:14]
    ts = _now()
    db.execute(
        "INSERT INTO daw_analyses(id, project_id, owner, title, overall_score, grade, report_json, share_token, created_at) "
        "VALUES(?,?,?,?,?,?,?,?,?)",
        (aid, pid, owner, row["title"], report["overall_score"], report["grade"], json.dumps(report), None, ts),
    )
    saved = db.one("SELECT * FROM daw_analyses WHERE id=?", (aid,))
    return _analysis_row_out(saved)


@router.get("/api/daw/analyses")
def list_daw_analyses(request: Request):
    owner = request.state.user["account_id"]
    rows = db.query("SELECT * FROM daw_analyses WHERE owner=? ORDER BY created_at DESC LIMIT 80", (owner,))
    return [_analysis_row_out(r) for r in rows]


@router.post("/api/daw/analyses/{aid}/share")
def enable_analysis_share(aid: str, request: Request):
    owner = request.state.user["account_id"]
    row = db.one("SELECT * FROM daw_analyses WHERE id=? AND owner=?", (aid, owner))
    if not row:
        raise HTTPException(404, "Analyse nicht gefunden.")
    if not row.get("share_token"):
        token = secrets.token_urlsafe(32)
        db.execute("UPDATE daw_analyses SET share_token=? WHERE id=? AND owner=?", (token, aid, owner))
        row = db.one("SELECT * FROM daw_analyses WHERE id=? AND owner=?", (aid, owner))
    return _analysis_row_out(row)


@router.get("/api/daw/projects/{pid}/chorus-curve")
async def get_chorus_curve(pid: str, request: Request):
    """Liefert erkannte Chorus-Bereiche (Sekunden) für die Live-Automation 'Nur im Chorus laut'."""
    owner = request.state.user["account_id"]
    row = _get_project_row(pid, owner)
    pdir = _project_dir(pid)
    inst, sr = await asyncio.to_thread(_decode_to_wav_array, pdir / "instrumental.wav", TARGET_SR)
    lyrics_data = json.loads(row["lyrics_json"]) if row.get("lyrics_json") else {}
    intervals = await asyncio.to_thread(_detect_chorus_intervals, inst, sr, lyrics_data)
    return {"intervals": intervals}


@router.post("/api/daw/projects/{pid}/apply-improvements")
async def apply_ai_improvements(pid: str, request: Request):
    """Setzt alle KI-Verbesserungsvorschläge (Timing-Sync, geglättetes GPU-Auto-Tune, seidige Höhen & Mastering) in einem Klick um."""
    owner = request.state.user["account_id"]
    row = _get_project_row(pid, owner)
    pdir = _project_dir(pid)
    raw1 = pdir / "user_vocal_raw.wav"
    raw2 = pdir / "user_vocal2_raw.wav"
    if not raw1.is_file() and not raw2.is_file():
        raise HTTPException(409, "Bitte zuerst deine eigene Stimme aufnehmen, bevor KI-Verbesserungen angewendet werden.")

    analysis = json.loads(row["analysis_json"]) if row.get("analysis_json") else {}
    rec_meta = json.loads(row["recording_meta"]) if row.get("recording_meta") else {}
    inst, sr = await asyncio.to_thread(_decode_to_wav_array, pdir / "instrumental.wav", TARGET_SR)
    orig_vox, _ = await asyncio.to_thread(_decode_to_wav_array, pdir / "vocals.wav", TARGET_SR)

    applied_steps: list[str] = []
    # 1) Automatischer KI-Timing-Sync
    if raw1.is_file():
        u1_raw, _ = await asyncio.to_thread(_decode_to_wav_array, raw1, TARGET_SR)
        auto_off, conf = await asyncio.to_thread(detect_vocal_timing_offset_ms, u1_raw, orig_vox, inst, sr)
        if conf >= 0.14:
            rec_meta["offset_ms"] = round(auto_off, 1)
            rec_meta["auto_detected_offset_ms"] = round(auto_off, 1)
            rec_meta["timing_confidence"] = conf
            applied_steps.append(f"KI-Timing-Sync ({auto_off:+.0f} ms)")

    # 2) Geglättete Studio-Vocal-FX (sanftes Auto-Tune + seidige Höhen + De-Esser + Reverb) auf GPU berechnen
    fx_req = VocalFxRequest(
        auto=False,
        auto_timing_sync=True,
        autotune_strength=0.82,
        key_root=int(analysis.get("key_root") or 0),
        key_mode=str(analysis.get("key_mode") or "minor"),
        eq_presence_db=2.2,
        eq_air_db=3.2,
        comp_ratio=3.2,
        reverb_mix=0.22,
        echo_mix=0.14,
    )
    updated_proj = await run_ai_vocal_fx(pid, fx_req, request)
    applied_steps.append("Geglättetes GPU-Auto-Tune (82 %) + seidiger Studio-EQ & De-Esser")

    db.execute(
        "UPDATE daw_projects SET updated_at=?, recording_meta=? WHERE id=? AND owner=?",
        (_now(), json.dumps(rec_meta), pid, owner),
    )
    payload = _project_payload(_get_project_row(pid, owner))
    payload["applied_improvements"] = applied_steps
    payload["recommended_mix"] = {
        "apply_mastering": True,
        "offset_ms": float(rec_meta.get("offset_ms") or 0.0),
        "orig_vox_gain": 0.14,
        "user_vox_gain": 1.05,
    }
    return payload


@router.delete("/api/daw/analyses/{aid}/share")
def disable_analysis_share(aid: str, request: Request):
    owner = request.state.user["account_id"]
    if not db.one("SELECT id FROM daw_analyses WHERE id=? AND owner=?", (aid, owner)):
        raise HTTPException(404, "Analyse nicht gefunden.")
    db.execute("UPDATE daw_analyses SET share_token=NULL WHERE id=? AND owner=?", (aid, owner))
    row = db.one("SELECT * FROM daw_analyses WHERE id=? AND owner=?", (aid, owner))
    return _analysis_row_out(row)


@router.get("/api/daw/projects/{pid}/chorus-curve")
async def get_chorus_curve(pid: str, request: Request):
    """Liefert erkannte Chorus-Bereiche (Sekunden) für die Live-Automation 'Nur im Chorus laut'."""
    owner = request.state.user["account_id"]
    row = _get_project_row(pid, owner)
    pdir = _project_dir(pid)
    inst, sr = await asyncio.to_thread(_decode_to_wav_array, pdir / "instrumental.wav", TARGET_SR)
    lyrics_data = json.loads(row["lyrics_json"]) if row.get("lyrics_json") else {}
    intervals = await asyncio.to_thread(_detect_chorus_intervals, inst, sr, lyrics_data)
    return {"intervals": intervals}


@router.post("/api/daw/projects/{pid}/apply-improvements")
async def apply_ai_improvements(pid: str, request: Request):
    """Setzt alle KI-Verbesserungsvorschläge (Timing-Sync, geglättetes GPU-Auto-Tune, seidige Höhen & Mastering) in einem Klick um."""
    owner = request.state.user["account_id"]
    row = _get_project_row(pid, owner)
    pdir = _project_dir(pid)
    raw1 = pdir / "user_vocal_raw.wav"
    raw2 = pdir / "user_vocal2_raw.wav"
    if not raw1.is_file() and not raw2.is_file():
        raise HTTPException(409, "Bitte zuerst deine eigene Stimme aufnehmen, bevor KI-Verbesserungen angewendet werden.")

    analysis = json.loads(row["analysis_json"]) if row.get("analysis_json") else {}
    rec_meta = json.loads(row["recording_meta"]) if row.get("recording_meta") else {}
    inst, sr = await asyncio.to_thread(_decode_to_wav_array, pdir / "instrumental.wav", TARGET_SR)
    orig_vox, _ = await asyncio.to_thread(_decode_to_wav_array, pdir / "vocals.wav", TARGET_SR)

    applied_steps: list[str] = []
    # 1) Automatischer KI-Timing-Sync
    if raw1.is_file():
        u1_raw, _ = await asyncio.to_thread(_decode_to_wav_array, raw1, TARGET_SR)
        auto_off, conf = await asyncio.to_thread(detect_vocal_timing_offset_ms, u1_raw, orig_vox, inst, sr)
        if conf >= 0.14:
            rec_meta["offset_ms"] = round(auto_off, 1)
            rec_meta["auto_detected_offset_ms"] = round(auto_off, 1)
            rec_meta["timing_confidence"] = conf
            applied_steps.append(f"KI-Timing-Sync ({auto_off:+.0f} ms)")

    # 2) Geglättete Studio-Vocal-FX (sanftes Auto-Tune + seidige Höhen + De-Esser + Reverb) auf GPU berechnen
    fx_req = VocalFxRequest(
        auto=False,
        auto_timing_sync=True,
        autotune_strength=0.82,
        key_root=int(analysis.get("key_root") or 0),
        key_mode=str(analysis.get("key_mode") or "minor"),
        eq_presence_db=2.2,
        eq_air_db=3.2,
        comp_ratio=3.2,
        reverb_mix=0.22,
        echo_mix=0.14,
    )
    updated_proj = await run_ai_vocal_fx(pid, fx_req, request)
    applied_steps.append("Geglättetes GPU-Auto-Tune (82 %) + seidiger Studio-EQ & De-Esser")

    db.execute(
        "UPDATE daw_projects SET updated_at=?, recording_meta=? WHERE id=? AND owner=?",
        (_now(), json.dumps(rec_meta), pid, owner),
    )
    payload = _project_payload(_get_project_row(pid, owner))
    payload["applied_improvements"] = applied_steps
    payload["recommended_mix"] = {
        "apply_mastering": True,
        "offset_ms": float(rec_meta.get("offset_ms") or 0.0),
        "orig_vox_gain": 0.14,
        "user_vox_gain": 1.05,
    }
    return payload


@router.delete("/api/daw/analyses/{aid}")
def delete_daw_analysis(aid: str, request: Request):
    owner = request.state.user["account_id"]
    db.execute("DELETE FROM daw_analyses WHERE id=? AND owner=?", (aid, owner))
    return {"deleted": True}


@router.get("/api/daw/share-links")
def list_all_share_links(request: Request):
    """Listet alle aktiven öffentlichen Freigabelinks des Nutzers (Demo-Songs + KI-Analysen) zum Verwalten & Löschen."""
    owner = request.state.user["account_id"]
    demo_rows = db.query(
        "SELECT songs.id AS target_id, songs.title, songs.caption, public_shares.token, songs.created_at, "
        "(SELECT COUNT(*) FROM share_comments WHERE song_id=songs.id) AS comments_count "
        "FROM public_shares JOIN songs ON songs.id=public_shares.song_id WHERE songs.owner=? ORDER BY songs.created_at DESC",
        (owner,),
    )
    an_rows = db.query(
        "SELECT id AS target_id, title, overall_score, share_token AS token, created_at "
        "FROM daw_analyses WHERE owner=? AND share_token IS NOT NULL ORDER BY created_at DESC",
        (owner,),
    )
    links = []
    for r in demo_rows:
        links.append({
            "kind": "demo",
            "id": r["target_id"],
            "title": r["title"] or (r["caption"] or "Demo")[:60],
            "path": f"/share/{r['token']}",
            "meta": f"{r['comments_count']} Feedback-Nachrichten",
            "created_at": r["created_at"],
        })
    for r in an_rows:
        links.append({
            "kind": "analysis",
            "id": r["target_id"],
            "title": f"KI-Analyse: {r['title']}",
            "path": f"/analysis/{r['token']}",
            "meta": f"Score: {r['overall_score']}/100",
            "created_at": r["created_at"],
        })
    return links


@router.get("/analysis/{token}")
def public_analysis_page(token: str):
    row = db.one("SELECT * FROM daw_analyses WHERE share_token=?", (token,))
    if not row:
        raise HTTPException(404, "Dieser Analyse-Freigabelink ist ungültig oder wurde gelöscht.")
    rep = json.loads(row["report_json"]) if row.get("report_json") else {}
    m = rep.get("metrics") or {}
    social = rep.get("social") or {}
    txt = rep.get("text_analysis") or {}
    title = escape(row["title"])
    cats_html = "".join(
        f'<div class="daw-cat-row"><span>{escape(c["name"])}</span>'
        f'<div class="daw-cat-bar"><div class="daw-cat-fill" style="width:{max(4, min(100, int(c["score"])))}%"></div></div>'
        f'<span>{int(c["score"])}</span></div>'
        for c in (rep.get("categories") or [])
    )
    soc_html = "".join(
        f'<div class="daw-cat-row"><span>{escape(p["name"])}</span>'
        f'<div class="daw-cat-bar"><div class="daw-cat-fill" style="width:{max(4, min(100, int(p["score"])))}%"></div></div>'
        f'<span>{int(p["score"])}</span></div>'
        for p in (social.get("platforms") or [])
    )
    str_html = "".join(f"<li>{escape(s)}</li>" for s in (rep.get("strengths") or []))
    tip_html = "".join(f"<li>{escape(t)}</li>" for t in (rep.get("tips") or []))
    soc_notes = "".join(f"<li>{escape(n)}</li>" for n in (social.get("notes") or []))
    txt_tips = "".join(f"<li>{escape(t)}</li>" for t in (txt.get("tips") or []))

    return HTMLResponse(f"""<!doctype html>
<html lang="de"><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>KI-Song-Analyse: {title} · SAL AI</title><link rel="icon" href="/static/sal-icon.png"><link rel="stylesheet" href="/static/style.css">
<main class="public-shell" style="max-width:760px">
  <div class="public-brand"><span class="sal-mark" aria-hidden="true">S</span> SAL AI <span class="demo-badge">KI-ANALYSE</span>
    <button type="button" class="sek mini no-print" style="margin-left:8px" onclick="window.print()">📄 Als PDF drucken</button>
  </div>
  <section class="card daw-analysis-body">
    <h1 style="margin:0">{title}</h1>
    <div class="daw-score-hero">
      <div class="daw-score-circle">{int(rep.get("overall_score", 0))}</div>
      <div class="daw-score-meta"><h3>{escape(rep.get("grade", ""))}</h3><p>{escape(rep.get("verdict", ""))}</p></div>
    </div>
    <div class="daw-cat-list">{cats_html}</div>
    <div class="daw-metrics-grid">
      <div class="daw-metric-box">Lautheit<strong>{escape(str(m.get("lufs", "–")))} LUFS</strong></div>
      <div class="daw-metric-box">Dynamik<strong>{escape(str(m.get("crest_db", "–")))} dB</strong></div>
      <div class="daw-metric-box">Tonart / Tempo<strong>{escape(str(m.get("key_label", "–")))} · {escape(str(m.get("bpm", "–")))} BPM</strong></div>
      <div class="daw-metric-box">Bass / Mitten / Höhen<strong>{m.get("low_pct", 0)}% / {m.get("mid_pct", 0)}% / {m.get("hi_pct", 0)}%</strong></div>
      <div class="daw-metric-box">Stereo<strong>{escape(str(m.get("stereo_corr", "–")))}</strong></div>
    </div>
    <div class="daw-fb-box">
      <h4>📱 Social-Media-Algorithmus-Check (Score: {int(social.get("overall_social_score", 0))}/100)</h4>
      <p class="small">{escape(social.get("push_rating", ""))} · Bester 15s-Clip: <strong>{escape(social.get("best_clip_window", "–"))}</strong></p>
      <div class="daw-cat-list" style="margin:8px 0">{soc_html}</div>
      <ul>{soc_notes}</ul>
    </div>
    <div class="daw-fb-box">
      <h4>📝 Textliche Analyse {f"(Score: {int(txt.get('score', 0))}/100)" if txt.get("has_lyrics") else ""}</h4>
      <p class="small">{escape(txt.get("summary", ""))}</p>
      <ul>{txt_tips}</ul>
    </div>
    <div class="daw-feedback-cols">
      <div class="daw-fb-box"><h4>✅ Stärken</h4><ul>{str_html}</ul></div>
      <div class="daw-fb-box"><h4>💡 Verbesserungstipps</h4><ul>{tip_html}</ul></div>
    </div>
  </section>
</main></html>""", headers={"Cache-Control": "no-store", "Referrer-Policy": "no-referrer", "X-Robots-Tag": "noindex, nofollow"})


@router.post("/api/daw/projects/{pid}/export")
async def export_daw_mix(pid: str, req: ExportMixRequest, request: Request):
    owner = request.state.user["account_id"]
    row = _get_project_row(pid, owner)
    pdir = _project_dir(pid)

    mix, _inst, _orig, _u1, _u2 = await asyncio.to_thread(_build_mix_array, pdir, req, TARGET_SR)
    sr = TARGET_SR
    gpu_master = await asyncio.to_thread(gpu_dsp.run_mastering_gpu, mix, sr)
    if gpu_master is not None:
        mix, _master_dev = gpu_master
    mix_wav = pdir / "mixdown.wav"
    _write_wav(mix_wav, mix, sr)

    clean_title = (req.title.strip() or f"{row['title']} (Studio Mix)")[:120]

    if req.save_to_library:
        sid = uuid.uuid4().hex[:12]
        gid = uuid.uuid4().hex[:12]
        fname = f"{sid}.wav"
        shutil.copy2(mix_wav, db.songs_dir() / fname)
        analysis = json.loads(row["analysis_json"]) if row["analysis_json"] else {}
        ts = _now()
        meta = {
            "bpm": analysis.get("bpm"),
            "duration": analysis.get("duration"),
            "keyscale": analysis.get("key_label"),
            "studio_project_id": pid,
        }
        db.execute(
            """
            INSERT INTO songs(
                id, group_id, created_at, finished_at, status, title, caption, lyrics,
                seed, params, result_meta, engine, file, owner, parent_song_id, remix_mode
            ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
            """,
            (
                sid, gid, ts, ts, "done", clean_title,
                f"Studio Vocal-Mix · {analysis.get('key_label', '')} · {analysis.get('bpm', '')} BPM".strip(" ·"),
                "", 0, json.dumps({"source": "studio_daw", "project_id": pid}),
                json.dumps(meta), "SAL Studio DAW", fname, owner,
                row["source_song_id"], "studio_vocal_mix",
            ),
        )
        return {"saved": True, "song_id": sid, "title": clean_title, "download_url": f"/api/daw/projects/{pid}/audio/mixdown"}

    raw_bytes = mix_wav.read_bytes()
    safe_name = "".join(c if c.isalnum() or c in " -_" else "_" for c in clean_title).strip() or "studio_mix"
    return Response(
        content=raw_bytes,
        media_type="audio/wav",
        headers={"Content-Disposition": f'attachment; filename="{safe_name}.wav"'},
    )


@router.delete("/api/daw/projects/{pid}")
def delete_daw_project(pid: str, request: Request):
    owner = request.state.user["account_id"]
    _get_project_row(pid, owner)
    db.execute("DELETE FROM daw_projects WHERE id=? AND owner=?", (pid, owner))
    shutil.rmtree(_project_dir(pid), ignore_errors=True)
    return {"deleted": True}


class RenameIn(BaseModel):
    title: str = ""
    name: str = ""


class SaveAsRecordingIn(BaseModel):
    track: int = 1
    name: str = ""
    use_fx: bool = False


class LoadRecordingIn(BaseModel):
    track: int = 1


@router.patch("/api/daw/projects/{pid}")
def rename_daw_project(pid: str, payload: RenameIn, request: Request):
    """Benennt ein gespeichertes DAW-Projekt um."""
    owner = request.state.user["account_id"]
    _get_project_row(pid, owner)
    new_title = (payload.title or payload.name).strip()[:120]
    if not new_title:
        raise HTTPException(422, "Bitte einen neuen Projektnamen angeben.")
    db.execute("UPDATE daw_projects SET title=?, updated_at=? WHERE id=? AND owner=?", (new_title, _now(), pid, owner))
    return _project_payload(_get_project_row(pid, owner))


@router.post("/api/daw/projects/{pid}/save-as")
def save_as_daw_project(pid: str, payload: RenameIn, request: Request):
    """Speichert ein DAW-Projekt inkl. aller Spuren & Aufnahmen unter einem neuen Namen."""
    owner = request.state.user["account_id"]
    row = _get_project_row(pid, owner)
    new_title = (payload.title or payload.name).strip()[:120] or f"{row['title']} (Kopie)"
    new_pid = uuid.uuid4().hex[:12]
    src_dir = _project_dir(pid)
    dst_dir = _project_dir(new_pid)
    for item in src_dir.iterdir():
        if item.is_file():
            shutil.copy2(item, dst_dir / item.name)
    ts = _now()
    db.execute(
        """
        INSERT INTO daw_projects(
            id, owner, title, source_song_id, created_at, updated_at,
            separation_mode, duration, analysis_json, fx_json, mix_rec_json, recording_meta, lyrics_json
        ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)
        """,
        (
            new_pid, owner, new_title, row.get("source_song_id"), ts, ts,
            row["separation_mode"], row["duration"], row.get("analysis_json"),
            row.get("fx_json"), row.get("mix_rec_json"), row.get("recording_meta"), row.get("lyrics_json"),
        ),
    )
    return _project_payload(_get_project_row(new_pid, owner))


@router.patch("/api/daw/analyses/{aid}")
def rename_daw_analysis(aid: str, payload: RenameIn, request: Request):
    """Benennt eine gespeicherte KI-Song-Analyse um."""
    owner = request.state.user["account_id"]
    row = db.one("SELECT * FROM daw_analyses WHERE id=? AND owner=?", (aid, owner))
    if not row:
        raise HTTPException(404, "Analyse nicht gefunden.")
    new_title = (payload.title or payload.name).strip()[:120]
    if not new_title:
        raise HTTPException(422, "Bitte einen neuen Titel angeben.")
    db.execute("UPDATE daw_analyses SET title=? WHERE id=? AND owner=?", (new_title, aid, owner))
    return _analysis_row_out(db.one("SELECT * FROM daw_analyses WHERE id=?", (aid,)))


def _recording_out(row: dict) -> dict:
    return {
        "id": row["id"],
        "project_id": row.get("project_id"),
        "track_num": row.get("track_num", 1),
        "name": row["name"],
        "duration": row.get("duration", 0),
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
        "audio_url": f"/api/daw/recordings/{row['id']}/audio",
    }


@router.get("/api/daw/recordings")
def list_daw_recordings(request: Request, project_id: str = ""):
    """Listet alle gespeicherten Gesangsaufnahmen des Benutzers."""
    owner = request.state.user["account_id"]
    if project_id:
        rows = db.query(
            "SELECT * FROM daw_recordings WHERE owner=? AND project_id=? ORDER BY updated_at DESC LIMIT 200",
            (owner, project_id),
        )
    else:
        rows = db.query(
            "SELECT * FROM daw_recordings WHERE owner=? ORDER BY updated_at DESC LIMIT 200",
            (owner,),
        )
    return [_recording_out(r) for r in rows]


@router.post("/api/daw/projects/{pid}/recordings/save-as")
def save_track_recording_as(pid: str, payload: SaveAsRecordingIn, request: Request):
    """Speichert die aktuelle Aufnahme auf Spur 1 oder 2 unter einem eigenen Namen ab."""
    owner = request.state.user["account_id"]
    row = _get_project_row(pid, owner)
    pdir = _project_dir(pid)
    track_num = 2 if payload.track == 2 else 1
    if track_num == 2:
        src = pdir / ("user_vocal2_fx.wav" if payload.use_fx and (pdir / "user_vocal2_fx.wav").is_file() else "user_vocal2_raw.wav")
    else:
        src = pdir / ("user_vocal_fx.wav" if payload.use_fx and (pdir / "user_vocal_fx.wav").is_file() else "user_vocal_raw.wav")
    if not src.is_file():
        raise HTTPException(404, f"Auf Spur {track_num} ist noch keine Aufnahme vorhanden.")
    rec_name = payload.name.strip()[:120] or f"{row['title']} – Take Spur {track_num} ({datetime.now().strftime('%d.%m. %H:%M')})"
    rec_id = uuid.uuid4().hex[:12]
    rec_fname = f"{rec_id}.wav"
    dst = _recordings_dir() / rec_fname
    shutil.copy2(src, dst)
    dur = 0.0
    try:
        with wave.open(str(dst), "rb") as wf:
            dur = round(wf.getnframes() / max(wf.getframerate(), 1), 2)
    except Exception:
        pass
    ts = _now()
    db.execute(
        "INSERT INTO daw_recordings(id, owner, project_id, track_num, name, filename, duration, created_at, updated_at) "
        "VALUES(?,?,?,?,?,?,?,?,?)",
        (rec_id, owner, pid, track_num, rec_name, rec_fname, dur, ts, ts),
    )
    return _recording_out(db.one("SELECT * FROM daw_recordings WHERE id=?", (rec_id,)))


@router.patch("/api/daw/recordings/{rid}")
def rename_daw_recording(rid: str, payload: RenameIn, request: Request):
    """Benennt eine gespeicherte Aufnahme um."""
    owner = request.state.user["account_id"]
    row = db.one("SELECT * FROM daw_recordings WHERE id=? AND owner=?", (rid, owner))
    if not row:
        raise HTTPException(404, "Aufnahme nicht gefunden.")
    new_name = (payload.name or payload.title).strip()[:120]
    if not new_name:
        raise HTTPException(422, "Bitte einen neuen Namen für die Aufnahme angeben.")
    db.execute("UPDATE daw_recordings SET name=?, updated_at=? WHERE id=? AND owner=?", (new_name, _now(), rid, owner))
    return _recording_out(db.one("SELECT * FROM daw_recordings WHERE id=?", (rid,)))


@router.get("/api/daw/recordings/{rid}/audio")
def get_daw_recording_audio(rid: str, request: Request, download: bool = False):
    """Streamt oder lädt eine gespeicherte Aufnahme herunter."""
    owner = request.state.user["account_id"]
    row = db.one("SELECT * FROM daw_recordings WHERE id=? AND owner=?", (rid, owner))
    if not row:
        raise HTTPException(404, "Aufnahme nicht gefunden.")
    fpath = _recordings_dir() / row["filename"]
    if not fpath.is_file():
        raise HTTPException(404, "Aufnahmedatei nicht gefunden.")
    dl_name = None
    if download:
        safe = re.sub(r"[^\w\- ]+", "", row["name"]).strip().replace(" ", "_") or rid
        dl_name = f"{safe}.wav"
    return FileResponse(fpath, media_type="audio/wav", filename=dl_name)


@router.post("/api/daw/projects/{pid}/recordings/{rid}/load")
async def load_daw_recording_into_project(pid: str, rid: str, payload: LoadRecordingIn, request: Request):
    """Öffnet eine gespeicherte Aufnahme in Spur 1 oder Spur 2 des aktiven Projekts."""
    owner = request.state.user["account_id"]
    row = _get_project_row(pid, owner)
    rec = db.one("SELECT * FROM daw_recordings WHERE id=? AND owner=?", (rid, owner))
    if not rec:
        raise HTTPException(404, "Aufnahme nicht gefunden.")
    src = _recordings_dir() / rec["filename"]
    if not src.is_file():
        raise HTTPException(404, "Aufnahmedatei nicht gefunden.")
    pdir = _project_dir(pid)
    track_num = 2 if payload.track == 2 else 1
    raw_wav = pdir / ("user_vocal2_raw.wav" if track_num == 2 else "user_vocal_raw.wav")
    fx_wav = pdir / ("user_vocal2_fx.wav" if track_num == 2 else "user_vocal_fx.wav")
    shutil.copy2(src, raw_wav)
    fx_wav.unlink(missing_ok=True)
    rec_meta = json.loads(row["recording_meta"]) if row["recording_meta"] else {}
    if track_num == 1:
        rec_meta["duration"] = rec.get("duration", 0)
        rec_meta["loaded_recording_name"] = rec["name"]
    else:
        rec_meta["duration2"] = rec.get("duration", 0)
        rec_meta["loaded_recording2_name"] = rec["name"]
    db.execute("UPDATE daw_projects SET updated_at=?, recording_meta=? WHERE id=? AND owner=?", (_now(), json.dumps(rec_meta), pid, owner))
    return _project_payload(_get_project_row(pid, owner))


@router.delete("/api/daw/recordings/{rid}")
def delete_daw_recording(rid: str, request: Request):
    """Löscht eine gespeicherte Aufnahme dauerhaft."""
    owner = request.state.user["account_id"]
    row = db.one("SELECT * FROM daw_recordings WHERE id=? AND owner=?", (rid, owner))
    if not row:
        raise HTTPException(404, "Aufnahme nicht gefunden.")
    (_recordings_dir() / row["filename"]).unlink(missing_ok=True)
    db.execute("DELETE FROM daw_recordings WHERE id=? AND owner=?", (rid, owner))
    return {"deleted": True}
