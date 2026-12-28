#!/usr/bin/env python3
"""Isolierter Worker für Zero-Shot Voice Cloning (Chatterbox Multilingual TTS & Seed-VC SVC).

Aufruf:
    python scripts/voice_clone_worker.py /pfad/zu/cfg.json
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path


def _run_speak(cfg: dict) -> None:
    import torch
    import soundfile as sf
    try:
        import perth  # type: ignore

        if getattr(perth, "PerthImplicitWatermarker", None) is None:
            perth.PerthImplicitWatermarker = perth.DummyWatermarker
    except Exception:
        pass
    from chatterbox.mtl_tts import ChatterboxMultilingualTTS

    models_dir = cfg.get("models_dir")
    if models_dir:
        os.environ.setdefault("HF_HOME", str(models_dir))

    device = "cuda" if torch.cuda.is_available() else "cpu"
    model = ChatterboxMultilingualTTS.from_pretrained(device=device)

    text = str(cfg.get("text") or "").strip()
    ref_audio = str(cfg.get("ref_audio") or "").strip()
    language = str(cfg.get("language") or "de").strip().lower()
    exaggeration = float(cfg.get("exaggeration", 0.48))
    cfg_weight = float(cfg.get("cfg_weight", 0.55))

    if not text:
        raise ValueError("Kein Text zum Sprechen angegeben.")
    if not ref_audio or not Path(ref_audio).is_file():
        raise FileNotFoundError(f"Referenzstimme nicht gefunden: {ref_audio}")

    wav = model.generate(
        text=text,
        language_id=language,
        audio_prompt_path=ref_audio,
        exaggeration=exaggeration,
        cfg_weight=cfg_weight,
    )
    arr = wav.squeeze().detach().cpu().numpy().astype("float32")
    out_wav = Path(cfg["out_wav"])
    out_wav.parent.mkdir(parents=True, exist_ok=True)
    sf.write(str(out_wav), arr, int(model.sr), subtype="PCM_16")
    print(f"OK|speak|{device}|{model.sr}")


def _run_svc(cfg: dict) -> None:
    seed_vc_dir = Path(cfg["seed_vc_dir"])
    inf_script = seed_vc_dir / "inference.py"
    if not inf_script.is_file():
        raise FileNotFoundError(f"Seed-VC inference.py nicht gefunden: {inf_script}")

    source_audio = Path(cfg["source_audio"])
    ref_audio = Path(cfg["ref_audio"])
    out_wav = Path(cfg["out_wav"])
    out_wav.parent.mkdir(parents=True, exist_ok=True)

    env = dict(os.environ)
    models_dir = cfg.get("models_dir")
    if models_dir:
        env.setdefault("HF_HOME", str(models_dir))

    with tempfile.TemporaryDirectory(prefix="sal-seedvc-out-") as tmp:
        cmd = [
            sys.executable,
            str(inf_script),
            "--source", str(source_audio),
            "--target", str(ref_audio),
            "--output", tmp,
            "--f0-condition", "True",
            "--diffusion-steps", str(int(cfg.get("diffusion_steps", 35))),
            "--length-adjust", "1.0",
            "--inference-cfg-rate", "0.7",
        ]
        if cfg.get("auto_f0_adjust", True):
            cmd.extend(["--auto-f0-adjust", "True"])
        pitch_shift = int(cfg.get("pitch_shift", 0))
        if pitch_shift != 0:
            cmd.extend(["--semi-tone-shift", str(pitch_shift)])

        res = subprocess.run(cmd, cwd=str(seed_vc_dir), env=env, capture_output=True, text=True, timeout=580)
        if res.returncode != 0:
            raise RuntimeError((res.stderr or res.stdout or "Seed-VC fehlgeschlagen")[-600:])

        wavs = sorted(Path(tmp).glob("*.wav"), key=lambda p: p.stat().st_mtime, reverse=True)
        if not wavs:
            raise RuntimeError("Seed-VC hat keine WAV-Ausgabedatei erzeugt.")
        # Seed-VC schreibt oft 32-bit IEEE Float WAV (Format 3) – sauber als 16-bit PCM schreiben
        import soundfile as sf

        data, sr_out = sf.read(str(wavs[0]), dtype="float32")
        sf.write(str(out_wav), data, int(sr_out), subtype="PCM_16")
        print(f"OK|svc|{wavs[0].name}|{sr_out}")


def main() -> int:
    if len(sys.argv) < 2:
        print("Usage: voice_clone_worker.py <cfg.json>", file=sys.stderr)
        return 2
    cfg = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
    op = str(cfg.get("op") or "").strip().lower()
    if op == "speak":
        _run_speak(cfg)
        return 0
    if op == "svc":
        _run_svc(cfg)
        return 0
    print(f"Unknown op: {op}", file=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
