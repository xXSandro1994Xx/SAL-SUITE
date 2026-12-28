"""GPU-beschleunigte Audio-DSP-Engine (PyTorch CUDA) für DAW-Effekte, Mastering & Stimmen-Matching.

Nutzt automatisch NVIDIA CUDA (z. B. RTX 3080):
1. Direkt im Prozess, falls `torch` mit CUDA in der Haupt-Python-Umgebung installiert ist.
2. Über `scripts/gpu_dsp_worker.py` in `data/video-runtime` oder `data/studio-runtime` (wo PyTorch CUDA bereits liegt).
3. Fällt nur dann auf CPU zurück, wenn keine CUDA-Laufzeit gefunden wird.
"""
from __future__ import annotations

import json
import logging
import os
import subprocess
import tempfile
import threading
import time
import wave
from pathlib import Path

import numpy as np

from . import db

log = logging.getLogger("uvicorn.error")

_status_lock = threading.Lock()
_cached_status: dict | None = None
_cached_at: float = 0.0
_STATUS_TTL = 60.0


def _runtime_python(runtime_name: str) -> Path:
    base = db.DATA / runtime_name
    if os.name == "nt":
        return base / "Scripts" / "python.exe"
    return base / "bin" / "python"


def _probe_cuda_python(py_exe: Path) -> tuple[bool, str]:
    if not py_exe.is_file():
        return False, ""
    try:
        res = subprocess.run(
            [
                str(py_exe),
                "-c",
                "import torch; ok = torch.cuda.is_available(); "
                "print('OK|' + (torch.cuda.get_device_name(0) if ok else ''))",
            ],
            capture_output=True,
            text=True,
            timeout=15,
        )
        if res.returncode == 0:
            for line in (res.stdout or "").splitlines():
                if line.startswith("OK|"):
                    name = line.split("|", 1)[1].strip()
                    if name:
                        return True, name
    except Exception:  # noqa: BLE001
        pass
    return False, ""


def gpu_dsp_status(force_refresh: bool = False) -> dict:
    """Prüft, ob GPU-Audio-DSP über PyTorch CUDA verfügbar ist."""
    global _cached_status, _cached_at
    with _status_lock:
        if not force_refresh and _cached_status is not None and (time.monotonic() - _cached_at) < _STATUS_TTL:
            return dict(_cached_status)

        # 1) Direkt im Hauptprozess prüfen
        try:
            import torch  # type: ignore

            if torch.cuda.is_available():
                name = torch.cuda.get_device_name(0)
                _cached_status = {
                    "available": True,
                    "device": "cuda",
                    "gpu_name": name,
                    "mode": "in_process",
                    "python": "",
                }
                _cached_at = time.monotonic()
                return dict(_cached_status)
        except Exception:  # noqa: BLE001
            pass

        # 2) Isolierte Runtimes mit CUDA-PyTorch prüfen (video-runtime, studio-runtime)
        for rt in ("video-runtime", "studio-runtime"):
            py = _runtime_python(rt)
            ok, name = _probe_cuda_python(py)
            if ok:
                _cached_status = {
                    "available": True,
                    "device": "cuda",
                    "gpu_name": name,
                    "mode": f"worker:{rt}",
                    "python": str(py),
                }
                _cached_at = time.monotonic()
                return dict(_cached_status)

        _cached_status = {
            "available": False,
            "device": "cpu",
            "gpu_name": "",
            "mode": "cpu_fallback",
            "python": "",
        }
        _cached_at = time.monotonic()
        return dict(_cached_status)


def _write_wav_f32(path: Path, stereo: np.ndarray, sr: int) -> None:
    arr = np.asarray(stereo, dtype=np.float32)
    if arr.ndim == 1:
        arr = np.stack([arr, arr], axis=1)
    pcm = np.clip(arr, -1.0, 1.0)
    pcm16 = (pcm * 32767.0).astype(np.int16)
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(2)
        wf.setsampwidth(2)
        wf.setframerate(int(sr))
        wf.writeframes(pcm16.tobytes())


def _read_wav_f32(path: Path) -> tuple[np.ndarray, int]:
    with wave.open(str(path), "rb") as wf:
        ch = wf.getnchannels()
        sr = wf.getframerate()
        n = wf.getnframes()
        raw = wf.readframes(n)
    pcm = np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0
    if ch == 1:
        stereo = np.stack([pcm, pcm], axis=1)
    else:
        stereo = pcm.reshape(-1, ch)[:, :2]
    return stereo, sr


def run_vocal_fx_gpu(
    vocal_stereo: np.ndarray,
    sr: int,
    *,
    root_idx: int = 0,
    mode: str = "minor",
    bpm: float = 120.0,
    autotune: float = 0.0,
    echo: float = 0.0,
    echo_delay_ms: float | None = None,
    echo_feedback: float = 0.28,
    reverb: float = 0.0,
    reverb_decay: float | None = None,
    eq_preset: str = "warm",
    eq_presence_db: float | None = None,
    eq_air_db: float | None = None,
    mud_cut_db: float = 0.0,
    compressor: float = 0.5,
    deesser: float = 0.35,
    noise_gate: float = 0.0,
    vocal_rider: float = 0.0,
    warmth: float = 0.0,
    doubler: float = 0.0,
    fx_sidechain: float = 0.0,
    pitch_shift_semitones: float = 0.0,
    target_envelope: list[float] | None = None,
) -> tuple[np.ndarray, str] | None:
    """Führt die komplette Vocal-Effektkette auf der NVIDIA GPU (CUDA) aus.

    Gibt `(processed_stereo, device_label)` zurück oder `None`, falls keine CUDA-GPU verfügbar ist.
    """
    st = gpu_dsp_status()
    if not st["available"]:
        return None

    cfg = {
        "op": "vocal_fx",
        "sr": int(sr),
        "root_idx": int(root_idx),
        "mode": str(mode),
        "bpm": float(bpm or 120.0),
        "autotune": float(autotune),
        "echo": float(echo),
        "echo_delay_ms": float(echo_delay_ms) if echo_delay_ms is not None else None,
        "echo_feedback": float(echo_feedback),
        "reverb": float(reverb),
        "reverb_decay": float(reverb_decay) if reverb_decay is not None else None,
        "eq_preset": str(eq_preset),
        "eq_presence_db": float(eq_presence_db) if eq_presence_db is not None else None,
        "eq_air_db": float(eq_air_db) if eq_air_db is not None else None,
        "mud_cut_db": float(mud_cut_db),
        "compressor": float(compressor),
        "deesser": float(deesser),
        "noise_gate": float(noise_gate),
        "vocal_rider": float(vocal_rider),
        "warmth": float(warmth),
        "doubler": float(doubler),
        "fx_sidechain": float(fx_sidechain),
        "pitch_shift_semitones": float(pitch_shift_semitones),
        "target_envelope": target_envelope or [],
    }

    if st["mode"] == "in_process":
        try:
            from scripts.gpu_dsp_worker import process_vocal_fx_tensor  # type: ignore

            out = process_vocal_fx_tensor(vocal_stereo, cfg)
            return out, f"cuda ({st['gpu_name']})"
        except Exception as exc:  # noqa: BLE001
            log.warning("[SAL AI GPU-DSP] In-Process CUDA fehlgeschlagen (%s), versuche Fallback.", exc)
            return None

    worker_script = db.ROOT / "scripts" / "gpu_dsp_worker.py"
    if not worker_script.is_file():
        return None

    try:
        with tempfile.TemporaryDirectory(prefix="sal-gpu-dsp-") as tmp:
            tdir = Path(tmp)
            inp = tdir / "in.wav"
            outp = tdir / "out.wav"
            cfgp = tdir / "cfg.json"
            _write_wav_f32(inp, vocal_stereo, sr)
            cfgp.write_text(json.dumps(cfg), encoding="utf-8")
            res = subprocess.run(
                [st["python"], str(worker_script), str(inp), str(outp), str(cfgp)],
                capture_output=True,
                text=True,
                timeout=180,
            )
            if res.returncode == 0 and outp.is_file() and outp.stat().st_size > 100:
                processed, _ = _read_wav_f32(outp)
                log.info("[SAL AI GPU-DSP] Vocal-FX auf GPU (%s) abgeschlossen.", st["gpu_name"])
                return processed, f"cuda ({st['gpu_name']})"
            log.warning("[SAL AI GPU-DSP] Worker-Fehler (rc=%s): %s", res.returncode, (res.stderr or "")[-400:])
    except Exception as exc:  # noqa: BLE001
        log.warning("[SAL AI GPU-DSP] Worker-Aufruf fehlgeschlagen: %s", exc)
    return None


def run_mastering_gpu(
    mix_stereo: np.ndarray,
    sr: int,
    *,
    target_lufs: float = -14.0,
    warmth: float = 0.15,
    air: float = 0.2,
    stereo_width: float = 1.08,
) -> tuple[np.ndarray, str] | None:
    """Führt adaptives Mastering (EQ, Stereo-Breite, Kompression, Limiter) auf der GPU aus."""
    st = gpu_dsp_status()
    if not st["available"]:
        return None

    cfg = {
        "op": "mastering",
        "sr": int(sr),
        "target_lufs": float(target_lufs),
        "warmth": float(warmth),
        "air": float(air),
        "stereo_width": float(stereo_width),
    }

    if st["mode"] == "in_process":
        try:
            from scripts.gpu_dsp_worker import process_mastering_tensor  # type: ignore

            out = process_mastering_tensor(mix_stereo, cfg)
            return out, f"cuda ({st['gpu_name']})"
        except Exception as exc:  # noqa: BLE001
            log.warning("[SAL AI GPU-DSP] In-Process Mastering CUDA fehlgeschlagen (%s).", exc)
            return None

    worker_script = db.ROOT / "scripts" / "gpu_dsp_worker.py"
    if not worker_script.is_file():
        return None

    try:
        with tempfile.TemporaryDirectory(prefix="sal-gpu-master-") as tmp:
            tdir = Path(tmp)
            inp = tdir / "in.wav"
            outp = tdir / "out.wav"
            cfgp = tdir / "cfg.json"
            _write_wav_f32(inp, mix_stereo, sr)
            cfgp.write_text(json.dumps(cfg), encoding="utf-8")
            res = subprocess.run(
                [st["python"], str(worker_script), str(inp), str(outp), str(cfgp)],
                capture_output=True,
                text=True,
                timeout=180,
            )
            if res.returncode == 0 and outp.is_file() and outp.stat().st_size > 100:
                processed, _ = _read_wav_f32(outp)
                log.info("[SAL AI GPU-DSP] Mastering auf GPU (%s) abgeschlossen.", st["gpu_name"])
                return processed, f"cuda ({st['gpu_name']})"
            log.warning("[SAL AI GPU-DSP] Mastering-Worker-Fehler (rc=%s): %s", res.returncode, (res.stderr or "")[-400:])
    except Exception as exc:  # noqa: BLE001
        log.warning("[SAL AI GPU-DSP] Mastering-Worker fehlgeschlagen: %s", exc)
    return None
