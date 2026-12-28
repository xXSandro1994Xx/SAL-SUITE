"""Lokales Zero-Shot Voice Cloning (TTS + Singing Voice Conversion) für SAL AI Studio.

Architektur:
- Nutzt bevorzugt die isolierte Laufzeit `data/voice-runtime` (installierbar via
  `bash scripts/install-voice-cloning.sh`), fällt aber auf `studio-runtime` / `video-runtime`
  zurück, falls dort die Pakete installiert sind.
- `clone_speak`: Spricht beliebige neue deutsche (oder mehrsprachige) Texte mit der
  aufgenommenen eigenen Stimme über Chatterbox Multilingual TTS (Zero-Shot).
- `convert_singing_voice`: Konvertiert eine generierte Gesangsspur über Seed-VC
  (F0-konditionierte Zero-Shot Singing Voice Conversion) auf die eigene Stimme.
"""
from __future__ import annotations

import json
import logging
import os
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

from . import db

log = logging.getLogger("uvicorn.error")

_status_lock = threading.Lock()
_cached_status: dict | None = None
_cached_at: float = 0.0
_STATUS_TTL = 45.0


def _runtime_python(runtime_name: str) -> Path:
    base = db.DATA / runtime_name
    if os.name == "nt":
        return base / "Scripts" / "python.exe"
    return base / "bin" / "python"


def _seed_vc_dir() -> Path:
    return db.DATA / "studio-models" / "seed-vc"


def _probe_voice_python(py_exe: Path) -> dict:
    if not py_exe.is_file():
        return {"tts": False, "svc": False, "cuda": False, "gpu_name": ""}
    seed_inf = _seed_vc_dir() / "inference.py"
    code = (
        "import json, importlib.util\n"
        "tts = importlib.util.find_spec('chatterbox') is not None\n"
        "has_torch = importlib.util.find_spec('torch') is not None\n"
        "cuda = False; gpu = ''\n"
        "if has_torch:\n"
        "    import torch\n"
        "    cuda = bool(torch.cuda.is_available())\n"
        "    if cuda:\n"
        "        try: gpu = torch.cuda.get_device_name(0)\n"
        "        except Exception: gpu = 'CUDA GPU'\n"
        "print('PROBE|' + json.dumps({'tts': tts, 'cuda': cuda, 'gpu_name': gpu}))\n"
    )
    try:
        res = subprocess.run(
            [str(py_exe), "-c", code],
            capture_output=True,
            text=True,
            timeout=20,
        )
        if res.returncode == 0:
            for line in (res.stdout or "").splitlines():
                if line.startswith("PROBE|"):
                    data = json.loads(line.split("|", 1)[1])
                    data["svc"] = bool(seed_inf.is_file() and (data.get("tts") or data.get("cuda")))
                    return data
    except Exception:  # noqa: BLE001
        pass
    return {"tts": False, "svc": False, "cuda": False, "gpu_name": ""}


def voice_clone_status(force_refresh: bool = False) -> dict:
    """Prüft, ob lokales Zero-Shot Voice Cloning (Chatterbox TTS & Seed-VC) bereit ist."""
    global _cached_status, _cached_at
    with _status_lock:
        if not force_refresh and _cached_status is not None and (time.monotonic() - _cached_at) < _STATUS_TTL:
            return dict(_cached_status)

        candidates: list[tuple[str, Path]] = [
            ("voice-runtime", _runtime_python("voice-runtime")),
            ("studio-runtime", _runtime_python("studio-runtime")),
            ("video-runtime", _runtime_python("video-runtime")),
            ("current", Path(sys.executable)),
        ]
        best = {
            "tts_available": False,
            "svc_available": False,
            "device": "cpu",
            "gpu_name": "",
            "runtime": "",
            "python": "",
            "seed_vc_dir": str(_seed_vc_dir()),
            "install_cmd": "bash scripts/install-voice-cloning.sh",
        }
        for label, py in candidates:
            info = _probe_voice_python(py)
            if info.get("tts") or info.get("svc"):
                best = {
                    "tts_available": bool(info.get("tts")),
                    "svc_available": bool(info.get("svc")),
                    "device": "cuda" if info.get("cuda") else "cpu",
                    "gpu_name": str(info.get("gpu_name") or ""),
                    "runtime": label,
                    "python": str(py),
                    "seed_vc_dir": str(_seed_vc_dir()),
                    "install_cmd": "bash scripts/install-voice-cloning.sh",
                }
                break

        _cached_status = best
        _cached_at = time.monotonic()
        return dict(best)


class VoiceCloneError(Exception):
    pass


def clone_speak(
    ref_audio_path: Path,
    text: str,
    out_path: Path,
    *,
    language: str = "de",
    exaggeration: float = 0.48,
    cfg_weight: float = 0.55,
) -> dict:
    """Spricht einen neuen Text mit der geklonten Referenzstimme (Chatterbox Multilingual)."""
    st = voice_clone_status()
    if not st["tts_available"] or not st["python"]:
        raise VoiceCloneError(
            "Lokales Voice-Cloning-Modell (Chatterbox Multilingual) ist noch nicht installiert. "
            f"Bitte auf dem Server ausführen: {st['install_cmd']}"
        )
    if not ref_audio_path.is_file():
        raise VoiceCloneError("Referenz-Stimmdatei wurde nicht gefunden.")

    worker = db.ROOT / "scripts" / "voice_clone_worker.py"
    if not worker.is_file():
        raise VoiceCloneError("Voice-Clone-Worker fehlt (scripts/voice_clone_worker.py).")

    out_path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="sal-vc-tts-") as tmp:
        cfg_path = Path(tmp) / "cfg.json"
        cfg_path.write_text(
            json.dumps(
                {
                    "op": "speak",
                    "ref_audio": str(ref_audio_path),
                    "text": text.strip(),
                    "out_wav": str(out_path),
                    "language": (language or "de").strip().lower()[:5],
                    "exaggeration": float(exaggeration),
                    "cfg_weight": float(cfg_weight),
                    "models_dir": str(db.DATA / "studio-models" / "voice-clone"),
                }
            ),
            encoding="utf-8",
        )
        res = subprocess.run(
            [st["python"], str(worker), str(cfg_path)],
            capture_output=True,
            text=True,
            timeout=300,
        )
        if res.returncode != 0 or not out_path.is_file() or out_path.stat().st_size < 1000:
            err = ((res.stderr or "") + "\n" + (res.stdout or "")).strip()[-500:]
            raise VoiceCloneError(f"Voice-Cloning-Sprachsynthese fehlgeschlagen: {err or 'Unbekannter Fehler'}")

    return {
        "engine": "chatterbox_multilingual",
        "device": st["device"],
        "gpu_name": st["gpu_name"],
        "runtime": st["runtime"],
    }


def convert_singing_voice(
    source_vocal_path: Path,
    ref_audio_path: Path,
    out_path: Path,
    *,
    pitch_shift: int = 0,
    auto_f0_adjust: bool = True,
    diffusion_steps: int = 35,
) -> dict | None:
    """Konvertiert eine Gesangsspur per Seed-VC (F0-konditioniert) auf die eigene Stimme.

    Gibt `None` zurück, wenn Seed-VC noch nicht installiert ist (Caller fällt dann sauber auf DSP zurück).
    """
    st = voice_clone_status()
    if not st["svc_available"] or not st["python"]:
        return None
    if not source_vocal_path.is_file() or not ref_audio_path.is_file():
        return None

    worker = db.ROOT / "scripts" / "voice_clone_worker.py"
    if not worker.is_file():
        return None

    out_path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="sal-vc-svc-") as tmp:
        cfg_path = Path(tmp) / "cfg.json"
        cfg_path.write_text(
            json.dumps(
                {
                    "op": "svc",
                    "source_audio": str(source_vocal_path),
                    "ref_audio": str(ref_audio_path),
                    "out_wav": str(out_path),
                    "seed_vc_dir": st["seed_vc_dir"],
                    "pitch_shift": int(pitch_shift),
                    "auto_f0_adjust": bool(auto_f0_adjust),
                    "diffusion_steps": int(max(15, min(60, diffusion_steps))),
                    "models_dir": str(db.DATA / "studio-models" / "voice-clone"),
                }
            ),
            encoding="utf-8",
        )
        try:
            res = subprocess.run(
                [st["python"], str(worker), str(cfg_path)],
                capture_output=True,
                text=True,
                timeout=600,
            )
            if res.returncode == 0 and out_path.is_file() and out_path.stat().st_size > 1000:
                log.info("[SAL AI Voice-Clone] Seed-VC Gesangskonvertierung erfolgreich (%s).", st["device"])
                return {
                    "engine": "seed_vc",
                    "device": st["device"],
                    "gpu_name": st["gpu_name"],
                }
            log.warning(
                "[SAL AI Voice-Clone] Seed-VC fehlgeschlagen (rc=%s): %s",
                res.returncode,
                ((res.stderr or "") + "\n" + (res.stdout or ""))[-400:],
            )
        except Exception as exc:  # noqa: BLE001
            log.warning("[SAL AI Voice-Clone] Seed-VC Fehler: %s", exc)
    return None
