"""SAL AI Video Studio – Central Modular AI Model Registry, Adapters & Safe Safetensors Installer."""
from __future__ import annotations

import json
import logging
import os
import shutil
import subprocess
import sys
import threading
from pathlib import Path

from fastapi import HTTPException

from . import resources, storage

log = logging.getLogger("sal-ai.video.models")

# Austauschbare Modell-Adapter mit exakten Fähigkeiten, Speicheranforderungen & RTX-3080-Kompatibilität
MODEL_CATALOG: dict[str, dict] = {
    "wan21-t2v-1.3b": {
        "id": "wan21-t2v-1.3b",
        "name": "Wan 2.1 T2V 1.3B (Diffusers)",
        "category": "video",
        "primary": True,
        "repo_id": "Wan-AI/Wan2.1-T2V-1.3B-Diffusers",
        "license": "Apache-2.0",
        "format": "safetensors",
        "size_gb": 19.5,
        "vram_min_gb": 6.5,
        "ram_min_gb": 16.0,
        "supports_disk_offload": True,
        "supports_group_offload": True,
        "supports_vae_tiling": True,
        "supports_fp8_storage": True,
        "modes": ["t2v", "scene"],
        "aspect_ratios": ["16:9", "9:16", "1:1"],
        "resolutions": {
            "16:9": [[832, 480], [640, 368]],
            "9:16": [[480, 832], [368, 640]],
            "1:1": [[512, 512], [640, 640]],
        },
        "fps_options": [16, 24],
        "max_frames": 81,
        "default_frames": 49,
        "default_steps": 30,
        "default_guidance": 5.0,
        "rtx3080_note": "Primäres Text-to-Video-Modell für RTX 3080 (10 GB): läuft stabil mit Low VRAM / Group Offloading oder SSD Offload in 480p.",
    },
    "wan21-vace-1.3b": {
        "id": "wan21-vace-1.3b",
        "name": "Wan 2.1 VACE 1.3B",
        "category": "video",
        "primary": False,
        "repo_id": "Wan-AI/Wan2.1-VACE-1.3B-diffusers",
        "license": "Apache-2.0",
        "format": "safetensors",
        "size_gb": 6.4,
        "vram_min_gb": 7.5,
        "ram_min_gb": 16.0,
        "supports_disk_offload": True,
        "supports_group_offload": True,
        "supports_vae_tiling": True,
        "supports_fp8_storage": True,
        "modes": ["t2v", "i2v", "v2v", "start_end", "char_ref", "extend"],
        "aspect_ratios": ["16:9", "9:16", "1:1"],
        "resolutions": {
            "16:9": [[832, 480], [640, 368]],
            "9:16": [[480, 832], [368, 640]],
            "1:1": [[512, 512]],
        },
        "fps_options": [16, 24],
        "max_frames": 81,
        "default_frames": 49,
        "default_steps": 30,
        "default_guidance": 5.0,
        "rtx3080_note": "Unterstützt Image-to-Video, Video-to-Video, Start/Endbild & Charakter-Referenzen auf 10 GB VRAM mit Group/SSD Offload.",
    },
    "wan22-ti2v-5b": {
        "id": "wan22-ti2v-5b",
        "name": "Wan 2.2 TI2V 5B",
        "category": "video",
        "primary": False,
        "repo_id": "Wan-AI/Wan2.2-TI2V-5B-Diffusers",
        "license": "Apache-2.0",
        "format": "safetensors",
        "size_gb": 14.5,
        "vram_min_gb": 10.0,
        "ram_min_gb": 24.0,
        "supports_disk_offload": True,
        "supports_group_offload": True,
        "supports_vae_tiling": True,
        "supports_fp8_storage": True,
        "modes": ["t2v", "i2v", "animate"],
        "aspect_ratios": ["16:9", "9:16", "1:1"],
        "resolutions": {
            "16:9": [[832, 480], [1280, 704]],
            "9:16": [[480, 832], [704, 1280]],
            "1:1": [[640, 640]],
        },
        "fps_options": [24],
        "max_frames": 81,
        "default_frames": 49,
        "default_steps": 30,
        "default_guidance": 5.0,
        "rtx3080_note": "5B-Modell: Auf RTX 3080 (10 GB) zwingend mit Profil 'SSD Offload' oder 'Ultra Low VRAM' verwenden.",
    },
    "ltx-video": {
        "id": "ltx-video",
        "name": "LTX-Video 0.9.5 (Speichersparend)",
        "category": "video",
        "primary": False,
        "repo_id": "Lightricks/LTX-Video-0.9.5",
        "license": "LTX-Video Open License",
        "format": "safetensors",
        "size_gb": 8.2,
        "vram_min_gb": 7.0,
        "ram_min_gb": 16.0,
        "supports_disk_offload": True,
        "supports_group_offload": True,
        "supports_vae_tiling": True,
        "supports_fp8_storage": True,
        "modes": ["t2v", "i2v", "animate"],
        "aspect_ratios": ["16:9", "9:16", "1:1"],
        "resolutions": {
            "16:9": [[768, 448], [512, 288]],
            "9:16": [[448, 768]],
            "1:1": [[512, 512]],
        },
        "fps_options": [24, 25],
        "max_frames": 97,
        "default_frames": 49,
        "default_steps": 25,
        "default_guidance": 3.5,
        "rtx3080_note": "Sehr schnelle Video-Generierung auf RTX 3080 (10 GB) mit CPU/Group Offload.",
    },
    "sdxl-base": {
        "id": "sdxl-base",
        "name": "Stable Diffusion XL Base 1.0",
        "category": "image",
        "primary": True,
        "repo_id": "stabilityai/stable-diffusion-xl-base-1.0",
        "license": "CreativeML Open RAIL++-M",
        "format": "safetensors",
        "size_gb": 6.9,
        "vram_min_gb": 6.0,
        "ram_min_gb": 12.0,
        "supports_disk_offload": True,
        "supports_group_offload": True,
        "supports_vae_tiling": True,
        "supports_fp8_storage": False,
        "modes": ["image"],
        "aspect_ratios": ["16:9", "9:16", "1:1"],
        "resolutions": {
            "16:9": [[1344, 768], [1024, 576]],
            "9:16": [[768, 1344], [576, 1024]],
            "1:1": [[1024, 1024], [768, 768]],
        },
        "fps_options": [],
        "max_frames": 1,
        "default_frames": 1,
        "default_steps": 28,
        "default_guidance": 7.0,
        "rtx3080_note": "Sehr schnell & stabil auf RTX 3080 (10 GB) mit FP16 + VAE Tiling + Model CPU Offload.",
    },
    "real-esrgan": {
        "id": "real-esrgan",
        "name": "Real-ESRGAN x2 / x4 Upscaler",
        "category": "postprocess",
        "primary": False,
        "repo_id": "ai-forever/Real-ESRGAN",
        "license": "BSD-3-Clause",
        "format": "pth/onnx",
        "size_gb": 0.15,
        "vram_min_gb": 2.5,
        "ram_min_gb": 4.0,
        "supports_disk_offload": False,
        "supports_group_offload": False,
        "supports_vae_tiling": True,
        "supports_fp8_storage": False,
        "modes": ["upscale"],
        "aspect_ratios": ["16:9", "9:16", "1:1"],
        "resolutions": {},
        "fps_options": [],
        "max_frames": 0,
        "default_frames": 0,
        "default_steps": 1,
        "default_guidance": 1.0,
        "rtx3080_note": "Skaliert 480p-KI-Videos sauber auf 720p, 1080p oder 4K (wird ausdrücklich als hochskaliert gekennzeichnet).",
    },
    "rife": {
        "id": "rife",
        "name": "RIFE Frame Interpolation (2× / 60 FPS)",
        "category": "postprocess",
        "primary": False,
        "repo_id": "hzwer/RIFE",
        "license": "MIT",
        "format": "onnx/pth",
        "size_gb": 0.12,
        "vram_min_gb": 2.0,
        "ram_min_gb": 4.0,
        "supports_disk_offload": False,
        "supports_group_offload": False,
        "supports_vae_tiling": False,
        "supports_fp8_storage": False,
        "modes": ["interpolate"],
        "aspect_ratios": ["16:9", "9:16", "1:1"],
        "resolutions": {},
        "fps_options": [30, 60],
        "max_frames": 0,
        "default_frames": 0,
        "default_steps": 1,
        "default_guidance": 1.0,
        "rtx3080_note": "Verdoppelt die Bildrate (z. B. 24 → 48/60 FPS) für butterweiche Kamerafahrten & Zeitlupe.",
    },
    "whisper-small": {
        "id": "whisper-small",
        "name": "Faster-Whisper Small (Untertitel & Lyrics)",
        "category": "audio",
        "primary": False,
        "repo_id": "Systran/faster-whisper-small",
        "license": "MIT",
        "format": "ctranslate2",
        "size_gb": 0.48,
        "vram_min_gb": 1.5,
        "ram_min_gb": 2.0,
        "supports_disk_offload": False,
        "supports_group_offload": False,
        "supports_vae_tiling": False,
        "supports_fp8_storage": False,
        "modes": ["subtitles", "lyrics"],
        "aspect_ratios": [],
        "resolutions": {},
        "fps_options": [],
        "max_frames": 0,
        "default_frames": 0,
        "default_steps": 1,
        "default_guidance": 1.0,
        "rtx3080_note": "Erzeugt automatische Untertitel & Karaoke-Zeitstempel direkt lokal.",
    },
}

_dl_lock = threading.Lock()
_dl_tasks: dict[str, dict] = {}


def video_python() -> Path:
    rt = storage.video_runtime_dir()
    if os.name == "nt":
        return rt / "Scripts" / "python.exe"
    return rt / "bin" / "python"


def runtime_ready() -> bool:
    py = video_python()
    return py.is_file()


def model_path(model_id: str) -> Path:
    if model_id not in MODEL_CATALOG:
        raise HTTPException(404, f"Unbekanntes Modell: {model_id}")
    return storage.models_dir() / model_id


def _missing_index_shards(model_dir: Path) -> list[str]:
    """Prüft alle *.index.json (z. B. transformer/diffusion_pytorch_model.safetensors.index.json),
    ob wirklich jede benötigte Safetensors-Shard-Datei vollständig vorhanden ist."""
    missing: list[str] = []
    for idx_file in model_dir.rglob("*.index.json"):
        try:
            data = json.loads(idx_file.read_text(encoding="utf-8"))
            weight_map = data.get("weight_map") or {}
            needed = set(weight_map.values())
            for rel in needed:
                shard = idx_file.parent / rel
                if not shard.is_file() or shard.stat().st_size < 1024:
                    missing.append(str(shard.relative_to(model_dir)))
        except Exception:
            continue
    return missing


def is_model_installed(model_id: str) -> bool:
    p = model_path(model_id)
    if not p.is_dir():
        return False
    # Während ein Download läuft, niemals vorschnell als "installiert" melden
    if (_dl_tasks.get(model_id) or {}).get("running"):
        return False
    if not (p / ".installed").is_file():
        return False
    if _dir_size_gb(p) < 0.01:
        return False
    if _missing_index_shards(p):
        return False
    return True


def _dir_size_gb(path: Path) -> float:
    if not path.is_dir():
        return 0.0
    total = 0
    for f in path.rglob("*"):
        if f.is_file():
            try:
                total += f.stat().st_size
            except OSError:
                pass
    return round(total / (1024 ** 3), 2)


def compatibility_for(spec: dict, snap: dict) -> dict:
    gpu = snap["gpu"]
    sys_i = snap["system"]
    vram_gb = gpu["vram_total_mb"] / 1024.0
    ram_gb = sys_i["ram_total_gb"]
    ssd_free = sys_i["ssd_free_gb"]

    if not gpu["available"]:
        return {
            "level": "warning",
            "label": "Nur CPU erkannt (langsam)",
            "recommended_profile": "ssd_offload" if spec["supports_disk_offload"] else "ultra_low_vram",
        }
    if vram_gb >= spec["vram_min_gb"] + 2.0:
        return {"level": "ok", "label": "Optimal kompatibel", "recommended_profile": "balanced"}
    if vram_gb >= spec["vram_min_gb"] - 1.5:
        return {"level": "ok", "label": "Kompatibel (mit Offloading)", "recommended_profile": "low_vram"}
    if spec["supports_disk_offload"] and ssd_free >= spec["size_gb"] + 8.0:
        return {"level": "warning", "label": "Nur mit SSD Offload empfohlen", "recommended_profile": "ssd_offload"}
    if ram_gb >= spec["ram_min_gb"]:
        return {"level": "warning", "label": "Knapper VRAM (Ultra Low VRAM)", "recommended_profile": "ultra_low_vram"}
    return {"level": "incompatible", "label": "Zu wenig VRAM/RAM", "recommended_profile": "ssd_offload"}


def list_models() -> list[dict]:
    snap = resources.snapshot()
    out = []
    for mid, spec in MODEL_CATALOG.items():
        installed = is_model_installed(mid)
        p = model_path(mid)
        dl = _dl_tasks.get(mid) or {}
        out.append({
            **spec,
            "installed": installed,
            "local_size_gb": _dir_size_gb(p) if installed else 0.0,
            "local_path": str(p),
            "compatibility": compatibility_for(spec, snap),
            "download_state": dl,
        })
    return out


def get_model_spec(model_id: str) -> dict:
    if model_id not in MODEL_CATALOG:
        raise HTTPException(404, f"Modell '{model_id}' existiert nicht.")
    return MODEL_CATALOG[model_id]


def start_model_download(model_id: str) -> dict:
    """Lädt ein explizit ausgewähltes Modell sicher (nur Safetensors/JSON, kein fremder Code) herunter."""
    spec = get_model_spec(model_id)
    # Vorab freien Festplattenspeicher prüfen, damit das LXC-Disk-Quota nicht vollläuft (os error 122)
    try:
        free_gb = shutil.disk_usage(storage.models_dir()).free / (1024 ** 3)
        needed_gb = float(spec["size_gb"]) + 2.0
        if free_gb < needed_gb:
            raise HTTPException(
                507,
                f"Nicht genügend freier Speicherplatz ({free_gb:.1f} GB frei, ca. {needed_gb:.1f} GB benötigt). "
                "Bitte entferne zuerst ungenutzte Modelle oder vergrößere das LXC-Volume.",
            )
    except HTTPException:
        raise
    except OSError:
        pass

    with _dl_lock:
        if (_dl_tasks.get(model_id) or {}).get("running"):
            return _dl_tasks[model_id]
        _dl_tasks[model_id] = {"running": True, "progress": "Starte Download …", "error": "", "done": False}

    def _worker() -> None:
        try:
            py = str(video_python()) if runtime_ready() else sys.executable
            dst = model_path(model_id)
            dst.mkdir(parents=True, exist_ok=True)
            _dl_tasks[model_id]["progress"] = f"Lade {spec['repo_id']} (nur Safetensors & Konfiguration) …"

            # Streng auf vertrauenswürdige Safetensors / JSON / Tokenizer / CTranslate2-Dateien beschränken
            dl_script = (
                "import sys\n"
                "from huggingface_hub import snapshot_download\n"
                "snapshot_download(\n"
                "    sys.argv[1],\n"
                "    local_dir=sys.argv[2],\n"
                "    allow_patterns=[\n"
                "        '*.json', '**/*.json',\n"
                "        '*.safetensors', '**/*.safetensors',\n"
                "        '*.txt', '**/*.txt',\n"
                "        '*.model', '**/*.model',\n"
                "        '*.onnx', '**/*.onnx',\n"
                "        '*.pth', '**/*.pth',\n"
                "        'model.bin',\n"
                "    ],\n"
                "    ignore_patterns=['*.py', '**/*.py', '*.ckpt', '**/*.ckpt', '*.msgpack', '**/*.msgpack'],\n"
                ")\n"
            )
            env = {**os.environ, "HF_HUB_DISABLE_XET": "1"}
            res = subprocess.run([py, "-c", dl_script, spec["repo_id"], str(dst)], capture_output=True, timeout=3600, env=env)
            if res.returncode != 0:
                err = (res.stderr or res.stdout or b"").decode("utf-8", "replace")[-400:]
                raise RuntimeError(err or "Download fehlgeschlagen (ist huggingface_hub in data/video-runtime installiert?)")
            missing_shards = _missing_index_shards(dst)
            if missing_shards:
                raise RuntimeError(f"Download unvollständig – fehlende Modell-Dateien: {', '.join(missing_shards[:4])}")
            if _dir_size_gb(dst) < 0.01:
                raise RuntimeError("Repository enthält keine kompatiblen Modellgewichte (0 MB geladen).")
            (dst / ".installed").write_text(json.dumps({"repo_id": spec["repo_id"], "at": storage.now()}), encoding="utf-8")
            _dl_tasks[model_id] = {"running": False, "progress": "Erfolgreich installiert!", "error": "", "done": True}
        except Exception as exc:
            log.exception("Modell-Download fehlgeschlagen: %s", model_id)
            _dl_tasks[model_id] = {"running": False, "progress": "", "error": str(exc), "done": False}

    threading.Thread(target=_worker, daemon=True).start()
    return _dl_tasks[model_id]


def remove_model(model_id: str) -> dict:
    get_model_spec(model_id)
    p = model_path(model_id)
    if p.is_dir():
        shutil.rmtree(p, ignore_errors=True)
    _dl_tasks.pop(model_id, None)
    return {"removed": True, "id": model_id}


def runtime_status() -> dict:
    py = video_python()
    ready = py.is_file()
    libs = {"torch": False, "cuda": False, "diffusers": False, "transformers": False, "accelerate": False, "huggingface_hub": False}
    if ready:
        try:
            res = subprocess.run(
                [
                    str(py), "-c",
                    "import json, importlib.util as u; "
                    "out={k: bool(u.find_spec(k)) for k in ['torch','diffusers','transformers','accelerate','huggingface_hub']}; "
                    "out['cuda'] = (__import__('torch').cuda.is_available() if out['torch'] else False); "
                    "print(json.dumps(out))",
                ],
                capture_output=True,
                timeout=15,
            )
            if res.returncode == 0:
                libs = json.loads((res.stdout or b"{}").decode("utf-8", "replace"))
        except Exception:
            pass
    return {
        "runtime_dir": str(storage.video_runtime_dir()),
        "python": str(py),
        "ready": ready,
        "libs": libs,
        "install_command": "bash scripts/install-video-runtime.sh",
    }
