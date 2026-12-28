"""SAL AI Video Studio – Central GPU/RAM/SSD Resource Manager, Memory Profiles & Live Telemetry."""
from __future__ import annotations

import logging
import os
import shutil
import subprocess
import time
from pathlib import Path

from . import storage

log = logging.getLogger("sal-ai.video.resources")

# Speicherprofile optimiert für NVIDIA RTX 3080 (10 GB VRAM) & NVMe SSD Offloading
MEMORY_PROFILES: dict[str, dict] = {
    "auto": {
        "label": "Automatisch (empfohlen)",
        "description": "Wählt anhand von freiem VRAM, RAM und Modellgröße automatisch das beste kompatible Profil.",
        "dtype": "bf16_or_fp16",
        "offload": "auto",
        "vae_tiling": True,
        "vae_slicing": True,
        "sdpa": True,
        "chunked_inference": True,
        "batch_size": 1,
    },
    "performance": {
        "label": "Performance (ab 16 GB VRAM)",
        "description": "Hält Gewichte im VRAM mit PyTorch SDPA & BF16/FP16. Für kleine Modelle (z. B. 1.3B) auch auf 10 GB testbar.",
        "dtype": "bf16_or_fp16",
        "offload": "none",
        "vae_tiling": True,
        "vae_slicing": True,
        "sdpa": True,
        "chunked_inference": False,
        "batch_size": 1,
    },
    "balanced": {
        "label": "Balanced (RTX 3080 · 10 GB Standard)",
        "description": "Model CPU Offload + VAE Tiling/Slicing + PyTorch SDPA. Ideal für Wan 2.1 1.3B & SDXL auf 10 GB VRAM.",
        "dtype": "bf16_or_fp16",
        "offload": "model_cpu",
        "vae_tiling": True,
        "vae_slicing": True,
        "sdpa": True,
        "chunked_inference": True,
        "batch_size": 1,
    },
    "low_vram": {
        "label": "Low VRAM (8–10 GB sicher)",
        "description": "Diffusers Group Offloading (Block-Level) + CPU-Auslagerung + VAE Tiling/Slicing. Sehr stabil auf RTX 3080 10 GB.",
        "dtype": "bf16_or_fp16",
        "offload": "group_block_cpu",
        "vae_tiling": True,
        "vae_slicing": True,
        "sdpa": True,
        "chunked_inference": True,
        "batch_size": 1,
    },
    "ultra_low_vram": {
        "label": "Ultra Low VRAM (4–8 GB / große Modelle)",
        "description": "Sequential CPU / Leaf-Level Offloading + maximales Tiling. Langsamer, aber minimaler VRAM-Spitzenbedarf.",
        "dtype": "fp16",
        "offload": "sequential_cpu",
        "vae_tiling": True,
        "vae_slicing": True,
        "sdpa": True,
        "chunked_inference": True,
        "batch_size": 1,
    },
    "ssd_offload": {
        "label": "SSD Offload (NVMe Group Offloading)",
        "description": "Echtes Diffusers Group Offloading mit offload_to_disk_path auf lokale NVMe SSD + temporäre Frames direkt auf SSD.",
        "dtype": "bf16_or_fp16",
        "offload": "group_disk",
        "vae_tiling": True,
        "vae_slicing": True,
        "sdpa": True,
        "chunked_inference": True,
        "batch_size": 1,
    },
}

# Geordnete Fallback-Kette bei CUDA Out-of-Memory (Auflösung bleibt unverändert!)
OOM_FALLBACK_ORDER = ["performance", "balanced", "low_vram", "ultra_low_vram", "ssd_offload"]

# Laufender Zustand für Live-Monitor
_active_state: dict = {
    "active_model": "",
    "active_job_id": "",
    "active_job_title": "",
    "active_job_progress": 0.0,
    "eta_sec": None,
}
_last_disk_io: tuple[float, int, int] | None = None


def set_active_task(model_id: str = "", job_id: str = "", title: str = "", progress: float = 0.0, eta_sec: float | None = None) -> None:
    _active_state.update(
        active_model=model_id,
        active_job_id=job_id,
        active_job_title=title,
        active_job_progress=round(float(progress), 1),
        eta_sec=round(float(eta_sec), 1) if eta_sec is not None else None,
    )


def _gpu_telemetry() -> dict:
    """Liest NVIDIA GPU-Metriken über pynvml (bevorzugt) oder nvidia-smi."""
    try:
        import pynvml  # type: ignore
        pynvml.nvmlInit()
        handle = pynvml.nvmlDeviceGetHandleByIndex(0)
        name = pynvml.nvmlDeviceGetName(handle)
        if isinstance(name, bytes):
            name = name.decode("utf-8", "replace")
        mem = pynvml.nvmlDeviceGetMemoryInfo(handle)
        util = pynvml.nvmlDeviceGetUtilizationRates(handle)
        temp = pynvml.nvmlDeviceGetTemperature(handle, pynvml.NVML_TEMPERATURE_GPU)
        cc_major, cc_minor = pynvml.nvmlDeviceGetCudaComputeCapability(handle)
        return {
            "available": True,
            "name": name,
            "vram_total_mb": round(mem.total / (1024 ** 2), 1),
            "vram_used_mb": round(mem.used / (1024 ** 2), 1),
            "vram_free_mb": round(mem.free / (1024 ** 2), 1),
            "gpu_util_pct": int(util.gpu),
            "temp_c": int(temp),
            "compute_capability": f"{cc_major}.{cc_minor}",
            "native_fp8": (cc_major > 8) or (cc_major == 8 and cc_minor >= 9),
        }
    except Exception:
        pass

    smi = shutil.which("nvidia-smi")
    if smi:
        try:
            res = subprocess.run(
                [
                    smi,
                    "--query-gpu=name,memory.total,memory.used,memory.free,utilization.gpu,temperature.gpu,compute_cap",
                    "--format=csv,noheader,nounits",
                ],
                capture_output=True,
                timeout=4,
            )
            if res.returncode == 0:
                line = (res.stdout or b"").decode("utf-8", "replace").strip().splitlines()[0]
                parts = [p.strip() for p in line.split(",")]
                if len(parts) >= 6:
                    cc = parts[6] if len(parts) >= 7 else ""
                    native_fp8 = False
                    try:
                        maj, mino = [int(x) for x in cc.split(".")[:2]]
                        native_fp8 = (maj > 8) or (maj == 8 and mino >= 9)
                    except Exception:
                        pass
                    return {
                        "available": True,
                        "name": parts[0],
                        "vram_total_mb": float(parts[1]),
                        "vram_used_mb": float(parts[2]),
                        "vram_free_mb": float(parts[3]),
                        "gpu_util_pct": int(float(parts[4])) if parts[4].replace(".", "").isdigit() else 0,
                        "temp_c": int(float(parts[5])) if parts[5].replace(".", "").isdigit() else 0,
                        "compute_capability": cc,
                        "native_fp8": native_fp8,
                    }
        except Exception:
            pass

    return {
        "available": False,
        "name": "Keine NVIDIA GPU erkannt (CPU-Modus)",
        "vram_total_mb": 0.0,
        "vram_used_mb": 0.0,
        "vram_free_mb": 0.0,
        "gpu_util_pct": 0,
        "temp_c": 0,
        "compute_capability": "",
        "native_fp8": False,
    }


def _cpu_ram_disk_telemetry() -> dict:
    global _last_disk_io
    cpu_pct = 0.0
    ram_total_gb = 0.0
    ram_used_gb = 0.0
    ram_free_gb = 0.0
    read_mb_s = 0.0
    write_mb_s = 0.0

    try:
        import psutil  # type: ignore
        cpu_pct = round(psutil.cpu_percent(interval=None), 1)
        vm = psutil.virtual_memory()
        ram_total_gb = round(vm.total / (1024 ** 3), 2)
        ram_used_gb = round(vm.used / (1024 ** 3), 2)
        ram_free_gb = round(vm.available / (1024 ** 3), 2)
        io = psutil.disk_io_counters()
        now_t = time.monotonic()
        if io and _last_disk_io is not None:
            dt = max(0.2, now_t - _last_disk_io[0])
            read_mb_s = round(max(0, io.read_bytes - _last_disk_io[1]) / (1024 ** 2) / dt, 1)
            write_mb_s = round(max(0, io.write_bytes - _last_disk_io[2]) / (1024 ** 2) / dt, 1)
        if io:
            _last_disk_io = (now_t, io.read_bytes, io.write_bytes)
    except Exception:
        # Linux /proc/meminfo Fallback ohne psutil
        meminfo = Path("/proc/meminfo")
        if meminfo.is_file():
            try:
                kv = {}
                for ln in meminfo.read_text().splitlines():
                    if ":" in ln:
                        k, v = ln.split(":", 1)
                        kv[k.strip()] = int(v.strip().split()[0])
                ram_total_gb = round(kv.get("MemTotal", 0) / (1024 ** 2), 2)
                ram_free_gb = round(kv.get("MemAvailable", kv.get("MemFree", 0)) / (1024 ** 2), 2)
                ram_used_gb = round(max(0.0, ram_total_gb - ram_free_gb), 2)
            except Exception:
                pass

    off_dir = storage.offload_dir()
    ssd_total_gb = ssd_free_gb = ssd_used_pct = 0.0
    offload_used_mb = 0.0
    try:
        du = shutil.disk_usage(off_dir)
        ssd_total_gb = round(du.total / (1024 ** 3), 1)
        ssd_free_gb = round(du.free / (1024 ** 3), 1)
        ssd_used_pct = round((du.used / max(1, du.total)) * 100.0, 1)
        for p in off_dir.rglob("*"):
            if p.is_file():
                offload_used_mb += p.stat().st_size / (1024 ** 2)
    except OSError:
        pass

    return {
        "cpu_pct": cpu_pct,
        "ram_total_gb": ram_total_gb,
        "ram_used_gb": ram_used_gb,
        "ram_free_gb": ram_free_gb,
        "ssd_path": str(off_dir),
        "ssd_total_gb": ssd_total_gb,
        "ssd_free_gb": ssd_free_gb,
        "ssd_used_pct": ssd_used_pct,
        "ssd_read_mb_s": read_mb_s,
        "ssd_write_mb_s": write_mb_s,
        "offload_used_mb": round(offload_used_mb, 1),
    }


def resolve_effective_profile(requested_profile: str, model_vram_min_gb: float = 8.0, supports_disk_offload: bool = True) -> dict:
    """Wählt ein kompatibles Speicherprofil passend zur GPU (z. B. RTX 3080 10 GB) und zum Modell."""
    settings = storage.get_video_settings()
    prof_name = requested_profile if requested_profile in MEMORY_PROFILES else settings.get("memory_profile", "auto")
    gpu = _gpu_telemetry()
    sys_info = _cpu_ram_disk_telemetry()
    vram_total_gb = gpu["vram_total_mb"] / 1024.0
    vram_buffer = float(settings.get("vram_buffer_gb") or 1.5)
    usable_vram = max(0.0, vram_total_gb - vram_buffer)

    if prof_name == "auto":
        if not gpu["available"] or vram_total_gb < 6.0:
            prof_name = "ssd_offload" if (supports_disk_offload and sys_info["ssd_free_gb"] >= 15.0) else "ultra_low_vram"
        elif model_vram_min_gb > usable_vram + 2.5 and supports_disk_offload:
            prof_name = "ssd_offload"
        elif vram_total_gb <= 10.5:
            # RTX 3080 10 GB: Low VRAM (Group Block Offload) für Video-Modelle, Balanced für leichtere Modelle
            prof_name = "low_vram" if model_vram_min_gb >= 6.5 else "balanced"
        elif vram_total_gb <= 16.5:
            prof_name = "balanced"
        else:
            prof_name = "performance"

    if prof_name == "ssd_offload" and not supports_disk_offload:
        prof_name = "ultra_low_vram"

    cfg = dict(MEMORY_PROFILES[prof_name])
    cfg["name"] = prof_name
    cfg["offload_to_disk_path"] = str(storage.offload_dir()) if prof_name == "ssd_offload" else ""
    cfg["native_fp8_supported"] = bool(gpu.get("native_fp8"))
    return cfg


def next_oom_fallback_profile(current_profile: str, supports_disk_offload: bool = True) -> str | None:
    if current_profile not in OOM_FALLBACK_ORDER:
        return "low_vram"
    idx = OOM_FALLBACK_ORDER.index(current_profile)
    for nxt in OOM_FALLBACK_ORDER[idx + 1 :]:
        if nxt == "ssd_offload" and not supports_disk_offload:
            continue
        return nxt
    return None


def snapshot() -> dict:
    gpu = _gpu_telemetry()
    sys_info = _cpu_ram_disk_telemetry()
    settings = storage.get_video_settings()
    return {
        "gpu": gpu,
        "system": sys_info,
        "active": dict(_active_state),
        "settings": settings,
        "profiles": {k: {"label": v["label"], "description": v["description"], "offload": v["offload"]} for k, v in MEMORY_PROFILES.items()},
    }
