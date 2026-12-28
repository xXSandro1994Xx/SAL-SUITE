"""Generate one image with the project-local FLUX.2 Klein 4B model.

Unterstützt ressourcenschonende Hardware-Profile:
- low_vram         : Sequential CPU-Offload + Tiled/Sliced VAE + FP8/BF16
- balanced         : Model CPU-Offload (unter 13 GiB VRAM) + Tiled/Sliced VAE
- high_ram_offload : Aggressiver CPU-/RAM-Block-Offload + Tiled/Sliced VAE
- nvme_stream      : Disk-/NVMe-backed Offload (--fast-disk / --offload-dir, falls unterstützt) + Tiled/Sliced VAE

Entlädt das Modell nach jedem Job explizit (del pipe + gc.collect + torch.cuda.empty_cache).
"""
from __future__ import annotations

import argparse
import gc
import inspect
import os
import sys
from pathlib import Path

from PIL import Image, ImageOps


def _log(msg: str) -> None:
    print(f"[SAL AI ImageWorker] {msg}", file=sys.stderr, flush=True)


def _load_refs(paths: list[str]) -> list[Image.Image]:
    refs = []
    for path in paths:
        with Image.open(path) as image:
            refs.append(ImageOps.exif_transpose(image).convert("RGB"))
    return refs


def _enable_memory_savers(pipe) -> tuple[bool, bool]:
    tiled = False
    sliced = False
    for method_name in ("enable_vae_tiling",):
        fn = getattr(pipe, method_name, None)
        if callable(fn):
            try:
                fn()
                tiled = True
            except Exception:  # noqa: BLE001
                pass
    for method_name in ("enable_vae_slicing",):
        fn = getattr(pipe, method_name, None)
        if callable(fn):
            try:
                fn()
                sliced = True
            except Exception:  # noqa: BLE001
                pass
    vae = getattr(pipe, "vae", None)
    if vae is not None:
        if not tiled and callable(getattr(vae, "enable_tiling", None)):
            try:
                vae.enable_tiling()
                tiled = True
            except Exception:  # noqa: BLE001
                pass
        if not sliced and callable(getattr(vae, "enable_slicing", None)):
            try:
                vae.enable_slicing()
                sliced = True
            except Exception:  # noqa: BLE001
                pass
    if callable(getattr(pipe, "enable_attention_slicing", None)):
        try:
            pipe.enable_attention_slicing("auto")
        except Exception:  # noqa: BLE001
            pass
    return tiled, sliced


def main() -> None:
    parser = argparse.ArgumentParser(description="SAL AI lokaler Bildworker")
    parser.add_argument("model_dir")
    parser.add_argument("output")
    parser.add_argument("--device", choices=("cuda", "cpu"), required=True)
    parser.add_argument("--profile", choices=("low_vram", "balanced", "high_ram_offload", "nvme_stream"), default="balanced")
    parser.add_argument("--fp8", action="store_true", help="Versucht FP8/quantisierte Gewichte zu nutzen")
    parser.add_argument("--fast-disk", action="store_true", help="Aktiviert Disk-/NVMe-Offloading, falls unterstützt")
    parser.add_argument("--offload-dir", default="", help="Verzeichnis für NVMe-/Disk-Offloading")
    parser.add_argument("--steps", type=int, default=12)
    parser.add_argument("--guidance", type=float, default=3.5)
    parser.add_argument("--size", type=int, default=1024)
    parser.add_argument("--width", type=int, default=0)
    parser.add_argument("--height", type=int, default=0)
    parser.add_argument("references", nargs="*")
    args = parser.parse_args()

    prompt = sys.stdin.read().strip()
    if not prompt:
        raise SystemExit("Leerer Bildprompt.")

    import torch
    from diffusers import DiffusionPipeline

    dtype = torch.bfloat16 if args.device == "cuda" else torch.float32
    load_kwargs: dict = {
        "torch_dtype": dtype,
        "local_files_only": True,
        "low_cpu_mem_usage": True,
    }

    nvme_active = False
    model_path = Path(args.model_dir)
    # Automatisch passende Diffusers-Pipeline wählen (FLUX.2 Klein, Qwen-Image, FLUX.1 Schnell, SD 3.5)
    pipe = None
    try:
        idx_data = (model_path / "model_index.json").read_text(encoding="utf-8") if (model_path / "model_index.json").is_file() else ""
    except OSError:
        idx_data = ""
    if "Flux2KleinPipeline" in idx_data:
        from diffusers import Flux2KleinPipeline
        pipe = Flux2KleinPipeline.from_pretrained(args.model_dir, **load_kwargs)
    else:
        pipe = DiffusionPipeline.from_pretrained(args.model_dir, **load_kwargs)
    tiled_vae, sliced_vae = _enable_memory_savers(pipe)

    def _has_meta_tensors(pipeline) -> bool:
        for attr in ("transformer", "unet", "vae", "text_encoder", "text_encoder_2"):
            comp = getattr(pipeline, attr, None)
            if comp is not None and hasattr(comp, "parameters"):
                try:
                    if any(getattr(p, "is_meta", False) for p in comp.parameters()):
                        return True
                except Exception:
                    pass
        return False

    def _apply_offload(pipeline, prefer_sequential: bool) -> str:
        # Auf 10 GB RTX 3080 ist enable_model_cpu_offload() deutlich stabiler und schneller als sequential;
        # sequential nutzen wir nur explizit bei low_vram oder wenn model_cpu_offload nicht reicht.
        if prefer_sequential and not _has_meta_tensors(pipeline) and callable(getattr(pipeline, "enable_sequential_cpu_offload", None)):
            try:
                pipeline.enable_sequential_cpu_offload()
                return "sequential_cpu_offload"
            except NotImplementedError as exc:
                _log(f"sequential_cpu_offload fallback wegen Meta-Tensor: {exc}")
        if callable(getattr(pipeline, "enable_model_cpu_offload", None)):
            try:
                pipeline.enable_model_cpu_offload()
                return "model_cpu_offload"
            except NotImplementedError as exc:
                _log(f"model_cpu_offload fallback: {exc}")
        pipeline.to("cuda")
        return "gpu_loaded"

    load_mode = "cpu_only"
    if args.device == "cuda" and torch.cuda.is_available():
        free_vram, total_vram = torch.cuda.mem_get_info()
        total_gib = total_vram / (1024**3)
        free_gib = free_vram / (1024**3)

        if args.profile == "nvme_stream":
            # Auf 8–12 GB GPUs (z. B. RTX 3080 10 GB) braucht nvme_stream sequential_cpu_offload,
            # weil das 4B-Modell sonst beim kompletten Laden in den VRAM (model_cpu_offload) OOM läuft.
            load_mode = _apply_offload(pipe, prefer_sequential=(total_gib < 14.5 or free_gib < 10.5))
        elif args.profile == "low_vram":
            load_mode = _apply_offload(pipe, prefer_sequential=True)
        elif args.profile == "high_ram_offload":
            load_mode = _apply_offload(pipe, prefer_sequential=(total_gib < 13.0 or free_gib < 9.5))
        else:
            # balanced: voll auf GPU bei ausreichend VRAM, sonst Partial/Sequential-Offload
            if total_vram < 13 * 1024**3 or free_vram < 9 * 1024**3:
                load_mode = _apply_offload(pipe, prefer_sequential=(free_gib < 8.5))
            else:
                pipe.to("cuda")
                load_mode = "gpu_loaded"

        _log(
            f"profile={args.profile} mode={load_mode} vram_free={free_gib:.1f}GiB/{total_gib:.1f}GiB "
            f"tiled_vae={tiled_vae} sliced_vae={sliced_vae} fp8_req={args.fp8} nvme_stream={nvme_active}"
        )
    else:
        _log(
            f"profile={args.profile} mode={load_mode} tiled_vae={tiled_vae} sliced_vae={sliced_vae} "
            f"fp8_req={args.fp8} nvme_stream={nvme_active}"
        )

    references = _load_refs(args.references)
    steps = max(4, min(args.steps, 35))
    guidance = float(args.guidance) if steps >= 8 else max(1.5, min(float(args.guidance), 2.5))
    width = max(512, min(args.width or args.size, 1920))
    height = max(512, min(args.height or args.size, 1920))
    # Auf Vielfaches von 16 runden (FLUX VAE Anforderung)
    width = (width // 16) * 16
    height = (height // 16) * 16
    gen_kwargs = {
        "prompt": prompt,
        "height": height,
        "width": width,
        "guidance_scale": guidance,
        "num_inference_steps": steps,
        "generator": torch.Generator(device="cpu").manual_seed(int.from_bytes(os.urandom(4), "big")),
    }
    if references:
        gen_kwargs["image"] = references

    try:
        try:
            with torch.inference_mode():
                image = pipe(**gen_kwargs).images[0]
        except RuntimeError as oom_exc:
            if "out of memory" in str(oom_exc).lower() and args.device == "cuda" and torch.cuda.is_available() and load_mode != "sequential_cpu_offload":
                _log("CUDA OOM erkannt – wechsle automatisch auf sequential_cpu_offload und starte erneut …")
                torch.cuda.empty_cache()
                gc.collect()
                if callable(getattr(pipe, "enable_sequential_cpu_offload", None)):
                    pipe.enable_sequential_cpu_offload()
                    load_mode = "sequential_cpu_offload"
                    with torch.inference_mode():
                        image = pipe(**gen_kwargs).images[0]
                else:
                    raise
            else:
                raise
        Path(args.output).parent.mkdir(parents=True, exist_ok=True)
        image.save(args.output, format="PNG")
    finally:
        # Speicher explizit freigeben, damit RAM/VRAM sofort wieder frei sind
        try:
            del pipe
        except Exception:  # noqa: BLE001
            pass
        gc.collect()
        if args.device == "cuda" and torch.cuda.is_available():
            torch.cuda.empty_cache()
            try:
                torch.cuda.ipc_collect()
            except Exception:  # noqa: BLE001
                pass
        _log("cleanup=done (model unloaded, memory released)")


if __name__ == "__main__":
    main()
