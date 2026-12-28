#!/usr/bin/env python3
"""Isolated SAL AI Video & Image Worker (runs in data/video-runtime).

Supports:
- Wan 2.1 T2V 1.3B (Diffusers WanPipeline) with RTX 3080 10 GB VRAM optimizations:
  * BF16/FP16 (no native FP8 compute on Ampere SM 8.6)
  * Diffusers Group Offloading + offload_to_disk_path (true NVMe SSD Offloading)
  * Model CPU Offloading & Sequential CPU Offloading
  * VAE Tiling & Slicing + PyTorch SDPA
  * Frame-by-frame disk export (never holds long videos in RAM)
- Stable Diffusion XL Base 1.0 (StableDiffusionXLPipeline)
- Real peak VRAM & generation duration telemetry (JSON on stdout)
- Exit code 42 on CUDA Out-of-Memory so the queue can retry with a lower memory profile.
"""
from __future__ import annotations

import argparse
import gc
import json
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path


def _write_json(obj: dict) -> None:
    print("WORKER_RESULT:" + json.dumps(obj, ensure_ascii=False), flush=True)


def _apply_offloading(pipe, profile: str, offload_dir: str) -> str:
    import torch

    applied = "none"
    if hasattr(pipe, "vae"):
        if hasattr(pipe.vae, "enable_tiling"):
            pipe.vae.enable_tiling()
        if hasattr(pipe.vae, "enable_slicing"):
            pipe.vae.enable_slicing()

    if not torch.cuda.is_available():
        pipe.to("cpu")
        return "cpu_only"

    if profile == "ssd_offload" and offload_dir:
        try:
            from diffusers.hooks import apply_group_offloading  # type: ignore
            off_path = Path(offload_dir)
            off_path.mkdir(parents=True, exist_ok=True)
            target_mod = getattr(pipe, "transformer", None) or getattr(pipe, "unet", None)
            if target_mod is not None:
                apply_group_offloading(
                    target_mod,
                    onload_device=torch.device("cuda"),
                    offload_device=torch.device("cpu"),
                    offload_type="block_level",
                    num_blocks_per_group=1,
                    offload_to_disk_path=str(off_path / "transformer"),
                )
            if hasattr(pipe, "text_encoder") and pipe.text_encoder is not None:
                apply_group_offloading(
                    pipe.text_encoder,
                    onload_device=torch.device("cuda"),
                    offload_device=torch.device("cpu"),
                    offload_type="leaf_level",
                    offload_to_disk_path=str(off_path / "text_encoder"),
                )
            if hasattr(pipe, "vae") and pipe.vae is not None:
                pipe.vae.to("cuda")
            return "group_disk_offload"
        except Exception as exc:
            print(f"[Worker] Group Disk Offload Fallback auf Sequential CPU: {exc}", file=sys.stderr, flush=True)
            profile = "ultra_low_vram"

    if profile == "low_vram":
        try:
            from diffusers.hooks import apply_group_offloading  # type: ignore
            target_mod = getattr(pipe, "transformer", None) or getattr(pipe, "unet", None)
            if target_mod is not None:
                apply_group_offloading(
                    target_mod,
                    onload_device=torch.device("cuda"),
                    offload_device=torch.device("cpu"),
                    offload_type="block_level",
                    num_blocks_per_group=1,
                )
            if hasattr(pipe, "text_encoder") and pipe.text_encoder is not None:
                apply_group_offloading(
                    pipe.text_encoder,
                    onload_device=torch.device("cuda"),
                    offload_device=torch.device("cpu"),
                    offload_type="leaf_level",
                )
            if hasattr(pipe, "vae") and pipe.vae is not None:
                pipe.vae.to("cuda")
            return "group_block_cpu"
        except Exception as exc:
            print(f"[Worker] Group CPU Offload Fallback auf Model CPU Offload: {exc}", file=sys.stderr, flush=True)
            profile = "balanced"

    if profile == "ultra_low_vram" and hasattr(pipe, "enable_sequential_cpu_offload"):
        pipe.enable_sequential_cpu_offload()
        applied = "sequential_cpu_offload"
    elif profile in ("balanced", "auto") and hasattr(pipe, "enable_model_cpu_offload"):
        pipe.enable_model_cpu_offload()
        applied = "model_cpu_offload"
    else:
        pipe.to("cuda")
        applied = "cuda_resident"
    return applied


def _export_frames_to_mp4(frames, out_mp4: Path, fps: int) -> None:
    """Speichert generierte Frames einzeln auf SSD und muxed per FFmpeg (kein langes Video im RAM)."""
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        try:
            import imageio_ffmpeg  # type: ignore
            ffmpeg = imageio_ffmpeg.get_ffmpeg_exe()
        except Exception:
            raise RuntimeError("FFmpeg nicht gefunden zum Export der Videoframes.")

    with tempfile.TemporaryDirectory(prefix="sal-frames-") as tmp:
        tdir = Path(tmp)
        for i, frame in enumerate(frames):
            img = frame
            if not hasattr(img, "save"):
                import numpy as np
                from PIL import Image
                arr = np.asarray(frame)
                if arr.dtype != np.uint8:
                    arr = np.clip(arr * 255.0, 0, 255).astype(np.uint8)
                img = Image.fromarray(arr)
            img.save(tdir / f"frame_{i:05d}.png")
        subprocess.run(
            [
                ffmpeg, "-y", "-framerate", str(fps),
                "-i", str(tdir / "frame_%05d.png"),
                "-c:v", "libx264", "-preset", "medium", "-crf", "18",
                "-pix_fmt", "yuv420p", "-movflags", "+faststart",
                str(out_mp4),
            ],
            check=True,
            capture_output=True,
            timeout=300,
        )


def run_job(cfg: dict) -> None:
    import torch

    started = time.monotonic()
    if torch.cuda.is_available():
        torch.cuda.reset_peak_memory_stats()

    kind = cfg["job_type"]
    model_dir = cfg["model_dir"]
    model_id = cfg["model_id"]
    profile = cfg.get("memory_profile", "low_vram")
    offload_dir = cfg.get("offload_dir", "")
    out_path = Path(cfg["output_path"])
    out_path.parent.mkdir(parents=True, exist_ok=True)

    # RTX 3080 (Ampere SM 8.6): BF16 oder FP16 nutzen, kein natives FP8-Compute
    use_dtype = torch.bfloat16 if (torch.cuda.is_available() and torch.cuda.is_bf16_supported()) else torch.float16
    if not torch.cuda.is_available():
        use_dtype = torch.float32

    seed = int(cfg.get("seed", -1))
    if seed < 0:
        seed = int(time.time() * 1000) % (2**31 - 1)
    gen = torch.Generator(device="cpu").manual_seed(seed)

    pipe = None
    try:
        if kind == "image" or model_id == "sdxl-base":
            from diffusers import StableDiffusionXLPipeline  # type: ignore
            pipe = StableDiffusionXLPipeline.from_pretrained(
                model_dir, torch_dtype=use_dtype, use_safetensors=True, local_files_only=True
            )
            applied = _apply_offloading(pipe, profile, offload_dir)
            result = pipe(
                prompt=cfg["prompt"],
                negative_prompt=cfg.get("negative_prompt") or None,
                width=int(cfg.get("width", 1024)),
                height=int(cfg.get("height", 1024)),
                num_inference_steps=int(cfg.get("steps", 28)),
                guidance_scale=float(cfg.get("guidance_scale", 7.0)),
                generator=gen,
            )
            result.images[0].save(out_path)
        else:
            # Wan 2.1 / Wan 2.2 / LTX-Video Diffusers Pipelines
            from diffusers import DiffusionPipeline  # type: ignore
            pipe = DiffusionPipeline.from_pretrained(
                model_dir, torch_dtype=use_dtype, use_safetensors=True, local_files_only=True
            )
            applied = _apply_offloading(pipe, profile, offload_dir)
            w_req = int(cfg.get("width", 832))
            h_req = int(cfg.get("height", 480))
            # LTX-Video benötigt Vielfache von 32, Wan 2.1/2.2 Vielfache von 16
            align = 32 if "ltx" in model_id.lower() else 16
            w_use = max(align, int(round(w_req / align)) * align)
            h_use = max(align, int(round(h_req / align)) * align)
            kwargs = {
                "prompt": cfg["prompt"],
                "negative_prompt": cfg.get("negative_prompt") or "",
                "width": w_use,
                "height": h_use,
                "num_frames": int(cfg.get("num_frames", 49)),
                "num_inference_steps": int(cfg.get("steps", 30)),
                "guidance_scale": float(cfg.get("guidance_scale", 5.0)),
                "generator": gen,
            }
            if cfg.get("init_image") and Path(cfg["init_image"]).is_file():
                from PIL import Image
                kwargs["image"] = Image.open(cfg["init_image"]).convert("RGB")
            output = pipe(**kwargs)
            frames = output.frames[0] if hasattr(output, "frames") else output[0]
            _export_frames_to_mp4(frames, out_path, int(cfg.get("fps", 16)))

        vram_peak_mb = round(torch.cuda.max_memory_allocated() / (1024 ** 2), 1) if torch.cuda.is_available() else 0.0
        elapsed = round(time.monotonic() - started, 2)
        _write_json({
            "ok": True,
            "output_path": str(out_path),
            "seed": seed,
            "vram_peak_mb": vram_peak_mb,
            "duration_sec": elapsed,
            "offload_applied": applied,
        })
    except torch.cuda.OutOfMemoryError as exc:
        print(f"CUDA_OOM: {exc}", file=sys.stderr, flush=True)
        sys.exit(42)
    finally:
        if pipe is not None:
            del pipe
        gc.collect()
        if torch.cuda.is_available():
            torch.cuda.empty_cache()


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--config", required=True)
    args = parser.parse_args()
    cfg = json.loads(Path(args.config).read_text(encoding="utf-8"))
    run_job(cfg)


if __name__ == "__main__":
    main()
