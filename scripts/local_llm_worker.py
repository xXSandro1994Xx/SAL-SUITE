#!/usr/bin/env python3
"""Resource-friendly isolated local GGUF LLM streaming worker (runs in data/llm-runtime).

Supports Magnitude-style NVMe/SSD layer streaming & GPU/RAM/SSD load balancing:
- `use_mmap=True` + `use_mlock=False`: weights stream directly from NVMe SSD pages on demand.
- Dynamic `n_gpu_layers` balancing based on available GPU VRAM vs. model file size so RTX 3080 (10 GB)
  never hits OOM while keeping hot layers on GPU and overflowing cleanly to RAM/NVMe SSD.
- Releases 100% of GPU VRAM immediately on exit.
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path


def _query_free_vram_gb() -> float | None:
    """Liest den freien NVIDIA GPU-Speicher in GiB (funktioniert ohne PyTorch per nvidia-smi)."""
    smi = shutil.which("nvidia-smi")
    if smi:
        try:
            out = subprocess.check_output(
                [smi, "--query-gpu=memory.free", "--format=csv,noheader,nounits"],
                text=True,
                timeout=4,
            ).strip()
            if out:
                first_mb = float(out.splitlines()[0].strip())
                if first_mb > 0:
                    return first_mb / 1024.0
        except Exception:
            pass
    try:
        import torch  # type: ignore

        if torch.cuda.is_available():
            free_b, _total_b = torch.cuda.mem_get_info()
            return free_b / (1024**3)
    except Exception:
        pass
    return None


def _auto_balance_gpu_layers(model_path: str, requested_layers: int) -> int:
    """Berechnet eine sichere GPU-Layer-Verteilung (GPU + RAM + NVMe SSD mmap) für RTX 3080 u.a."""
    if requested_layers == 0:
        return 0
    try:
        size_gb = Path(model_path).stat().st_size / (1024**3)
    except OSError:
        return -1

    free_vram_gb = _query_free_vram_gb()

    # Wenn Modell inkl. KV-Cache locker in den freien VRAM passt -> komplett GPU (-1)
    if free_vram_gb is not None:
        headroom = max(0.0, free_vram_gb - 1.5)
        if size_gb <= headroom:
            return -1 if requested_layers < 0 else requested_layers
        # Magnitude Hybrid-Split: maximaler Anteil auf GPU, Überhang per NVMe-mmap auf RAM/SSD
        # (auch wenn requested_layers=99 war, verhindert das OOM bei 14B-Modellen auf 10 GB RTX 3080!)
        ratio = max(0.20, min(0.85, headroom / max(size_gb, 0.1)))
        auto_layers = max(10, int(round(48 * ratio)))
        if 0 < requested_layers < auto_layers:
            return requested_layers
        return auto_layers
    return -1 if requested_layers < 0 else requested_layers


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--config", required=True)
    args = parser.parse_args()
    cfg = json.loads(Path(args.config).read_text(encoding="utf-8"))

    import llama_cpp  # type: ignore
    from llama_cpp import Llama  # type: ignore

    model_path = cfg["model_path"]
    gpu_layers = _auto_balance_gpu_layers(model_path, int(cfg.get("n_gpu_layers", -1)))
    has_gpu_offload = bool(getattr(llama_cpp, "llama_supports_gpu_offload", lambda: False)())
    if not has_gpu_offload:
        print(
            "[SAL AI LLM] WARNUNG: llama-cpp-python wurde ohne CUDA gebaut (CPU-Modus). "
            "Für RTX 3080 GPU-Beschleunigung auf dem Server 'bash scripts/fix-llm-runtime.sh' ausführen.",
            file=sys.stderr,
            flush=True,
        )
    cpu_threads = max(2, min(16, (os.cpu_count() or 4) - 1))

    llm = Llama(
        model_path=model_path,
        n_ctx=int(cfg.get("n_ctx", 4096)),
        n_batch=int(cfg.get("n_batch", 512)),
        n_threads=cpu_threads,
        n_gpu_layers=gpu_layers,
        use_mmap=True,       # Magnitude NVMe/SSD direktes Page-Streaming
        use_mlock=False,     # RAM nicht sperren -> OS/NVMe-Cache teilt die Last optimal
        offload_kqv=True,
        verbose=False,
    )
    stream = llm.create_chat_completion(
        messages=cfg["messages"],
        temperature=float(cfg.get("temperature", 0.7)),
        max_tokens=int(cfg.get("max_tokens", 1024)),
        stream=True,
    )
    for chunk in stream:
        delta = ((chunk.get("choices") or [{}])[0].get("delta") or {}).get("content") or ""
        if delta:
            print("TOKEN:" + json.dumps(delta, ensure_ascii=False), flush=True)


if __name__ == "__main__":
    main()
