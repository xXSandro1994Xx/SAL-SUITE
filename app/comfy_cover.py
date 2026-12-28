"""Generate images through a local ComfyUI Flux.2 Klein server with hardware profiles,
Tiled VAE, FP8 support, health checks, and post-job memory unloading."""
from __future__ import annotations

import asyncio
import logging
import os
import random
from dataclasses import dataclass
from urllib.parse import urlparse

import httpx
from fastapi import HTTPException

log = logging.getLogger("uvicorn.error")

POLL_INTERVAL = 2.0
GENERATION_TIMEOUT = 600.0
ALLOWED_LOCAL_HOSTS = {"127.0.0.1", "localhost", "::1"}

HARDWARE_PROFILES: dict[str, dict] = {
    "low_vram": {
        "label": "Low VRAM (4–8 GB)",
        "tiled_vae": True,
        "vae_tile_size": 512,
        "fp8": True,
        "steps": 4,
        "offload_mode": "cpu_offload",
        "fast_disk": False,
        "unload_after_job": True,
    },
    "balanced": {
        "label": "Balanced (8–16 GB)",
        "tiled_vae": True,
        "vae_tile_size": 768,
        "fp8": False,
        "steps": 4,
        "offload_mode": "partial_offload",
        "fast_disk": False,
        "unload_after_job": True,
    },
    "high_ram_offload": {
        "label": "High RAM Offload (CPU/RAM Block-Swap)",
        "tiled_vae": True,
        "vae_tile_size": 768,
        "fp8": True,
        "steps": 4,
        "offload_mode": "high_ram_offload",
        "fast_disk": False,
        "unload_after_job": True,
    },
    "nvme_stream": {
        "label": "NVMe Stream (Disk-backed Offload)",
        "tiled_vae": True,
        "vae_tile_size": 512,
        "fp8": True,
        "steps": 4,
        "offload_mode": "nvme_stream",
        "fast_disk": True,
        "unload_after_job": True,
    },
}


@dataclass(frozen=True)
class ProfileConfig:
    name: str
    tiled_vae: bool
    vae_tile_size: int
    fp8: bool
    steps: int
    offload_mode: str
    fast_disk: bool
    unload_after_job: bool


def resolve_profile(
    profile_name: str | None = None,
    fp8_override: bool | None = None,
    fast_disk_override: bool | None = None,
) -> ProfileConfig:
    raw = (profile_name or os.environ.get("SAL_AI_IMAGE_PROFILE", "balanced")).strip().lower()
    if raw not in HARDWARE_PROFILES:
        raw = "balanced"
    spec = HARDWARE_PROFILES[raw]

    env_fp8 = os.environ.get("SAL_AI_IMAGE_FP8", "").strip().lower()
    if fp8_override is not None:
        fp8 = bool(fp8_override)
    elif env_fp8 in ("1", "true", "yes", "on"):
        fp8 = True
    elif env_fp8 in ("0", "false", "no", "off"):
        fp8 = False
    else:
        fp8 = bool(spec["fp8"])

    env_fast_disk = os.environ.get("SAL_AI_IMAGE_FAST_DISK", "").strip().lower()
    if fast_disk_override is not None:
        fast_disk = bool(fast_disk_override)
    elif env_fast_disk in ("1", "true", "yes", "on"):
        fast_disk = True
    elif env_fast_disk in ("0", "false", "no", "off"):
        fast_disk = False
    else:
        fast_disk = bool(spec["fast_disk"])

    return ProfileConfig(
        name=raw,
        tiled_vae=bool(spec["tiled_vae"]),
        vae_tile_size=int(spec["vae_tile_size"]),
        fp8=fp8,
        steps=int(spec["steps"]),
        offload_mode=str(spec["offload_mode"]),
        fast_disk=fast_disk,
        unload_after_job=bool(spec["unload_after_job"]),
    )


def server_url() -> str:
    url = os.environ.get("SAL_AI_COMFYUI_URL") or os.environ.get("MUSIC_COMFYUI_URL", "")
    url = url.strip().rstrip("/")
    if not url:
        return ""
    parsed = urlparse(url)
    allow_remote = os.environ.get("SAL_AI_COMFYUI_ALLOW_REMOTE", "").strip().lower() in ("1", "true", "yes")
    if parsed.scheme not in ("http", "https") or (not allow_remote and parsed.hostname not in ALLOWED_LOCAL_HOSTS):
        return ""
    return url


def configured() -> bool:
    return bool(server_url())


url = server_url


async def check_health(profile_name: str | None = None) -> dict:
    """Prüft, ob der ComfyUI-Server erreichbar ist und ob Tiled-VAE-Nodes verfügbar sind."""
    url = server_url()
    profile = resolve_profile(profile_name)
    if not url:
        return {
            "ok": False,
            "configured": False,
            "url": "",
            "profile": profile.name,
            "error": "Kein ComfyUI-Server konfiguriert (SAL_AI_COMFYUI_URL / MUSIC_COMFYUI_URL).",
        }
    try:
        async with httpx.AsyncClient(timeout=5.0) as client:
            r = await client.get(f"{url}/system_stats")
            r.raise_for_status()
            stats = r.json() if r.headers.get("content-type", "").startswith("application/json") else {}
            tiled_supported = False
            try:
                node_check = await client.get(f"{url}/object_info/VAEDecodeTiled")
                tiled_supported = node_check.status_code == 200 and bool(node_check.json())
            except Exception:  # noqa: BLE001
                tiled_supported = False
        return {
            "ok": True,
            "configured": True,
            "url": url,
            "profile": profile.name,
            "tiled_vae_supported": tiled_supported,
            "system": stats.get("system", {}),
        }
    except Exception as exc:  # noqa: BLE001
        return {
            "ok": False,
            "configured": True,
            "url": url,
            "profile": profile.name,
            "error": f"ComfyUI nicht erreichbar ({exc.__class__.__name__})",
        }


async def _detect_tiled_vae(client: httpx.AsyncClient, url: str) -> bool:
    try:
        res = await client.get(f"{url}/object_info/VAEDecodeTiled", timeout=4.0)
        return res.status_code == 200 and "VAEDecodeTiled" in res.text
    except httpx.HTTPError:
        return False


async def _unload_models(client: httpx.AsyncClient, url: str) -> None:
    """Entlädt ungenutzte Modelle und leert den GPU/RAM-Cache auf dem ComfyUI-Server."""
    try:
        res = await client.post(
            f"{url}/free",
            json={"unload_models": True, "free_memory": True},
            timeout=10.0,
        )
        if res.status_code < 400:
            log.info("[SAL AI Image] ComfyUI Speicher sauber freigegeben (/free).")
    except httpx.HTTPError as exc:
        log.debug("[SAL AI Image] ComfyUI /free optional fehlgeschlagen: %s", exc)


def workflow(
    image_names: list[str],
    prompt: str,
    seed: int,
    profile: ProfileConfig,
    use_tiled_vae: bool = False,
) -> dict:
    unet_name = os.environ.get(
        "SAL_AI_COMFYUI_UNET",
        os.environ.get("MUSIC_COMFYUI_UNET", "flux-2-klein-4b-fp8.safetensors" if profile.fp8 else "flux-2-klein-4b.safetensors"),
    )
    clip_name = os.environ.get(
        "SAL_AI_COMFYUI_CLIP",
        os.environ.get("MUSIC_COMFYUI_CLIP", "qwen_3_4b.safetensors"),
    )
    vae_name = os.environ.get(
        "SAL_AI_COMFYUI_VAE",
        os.environ.get("MUSIC_COMFYUI_VAE", "flux2-vae.safetensors"),
    )
    weight_dtype = "fp8_e4m3fn" if profile.fp8 else "default"

    graph = {
        "1": {"class_type": "UNETLoader", "inputs": {"unet_name": unet_name, "weight_dtype": weight_dtype}},
        "2": {"class_type": "CLIPLoader", "inputs": {"clip_name": clip_name, "type": "flux2", "device": "default"}},
        "3": {"class_type": "VAELoader", "inputs": {"vae_name": vae_name}},
        "6": {"class_type": "CLIPTextEncode", "inputs": {"text": prompt, "clip": ["2", 0]}},
        "7": {"class_type": "ConditioningZeroOut", "inputs": {"conditioning": ["6", 0]}},
        "9": {"class_type": "EmptyFlux2LatentImage", "inputs": {"width": 1024, "height": 1024, "batch_size": 1}},
        "10": {"class_type": "RandomNoise", "inputs": {"noise_seed": seed}},
        "11": {"class_type": "KSamplerSelect", "inputs": {"sampler_name": "euler"}},
        "12": {"class_type": "Flux2Scheduler", "inputs": {"steps": profile.steps, "width": 1024, "height": 1024}},
        "13": {"class_type": "CFGGuider", "inputs": {"model": ["1", 0], "positive": ["6", 0], "negative": ["7", 0], "cfg": 1.0}},
        "14": {
            "class_type": "SamplerCustomAdvanced",
            "inputs": {
                "noise": ["10", 0], "guider": ["13", 0], "sampler": ["11", 0],
                "sigmas": ["12", 0], "latent_image": ["9", 0],
            },
        },
        "15": (
            {
                "class_type": "VAEDecodeTiled",
                "inputs": {"samples": ["14", 0], "vae": ["3", 0], "tile_size": profile.vae_tile_size, "overlap": 64},
            }
            if use_tiled_vae
            else {"class_type": "VAEDecode", "inputs": {"samples": ["14", 0], "vae": ["3", 0]}}
        ),
        "16": {"class_type": "SaveImage", "inputs": {"images": ["15", 0], "filename_prefix": "sal_ai_cover"}},
    }
    positive, negative, node_id = ["6", 0], ["7", 0], 20
    for image_name in image_names:
        load_id, scale_id, encode_id = str(node_id), str(node_id + 1), str(node_id + 2)
        pos_id, neg_id = str(node_id + 3), str(node_id + 4)
        node_id += 5
        graph[load_id] = {"class_type": "LoadImage", "inputs": {"image": image_name}}
        graph[scale_id] = {
            "class_type": "ImageScaleToTotalPixels",
            "inputs": {"image": [load_id, 0], "upscale_method": "lanczos", "megapixels": 1.0, "resolution_steps": 16},
        }
        graph[encode_id] = (
            {
                "class_type": "VAEEncodeTiled",
                "inputs": {"pixels": [scale_id, 0], "vae": ["3", 0], "tile_size": profile.vae_tile_size, "overlap": 64},
            }
            if use_tiled_vae
            else {"class_type": "VAEEncode", "inputs": {"pixels": [scale_id, 0], "vae": ["3", 0]}}
        )
        graph[pos_id] = {"class_type": "ReferenceLatent", "inputs": {"conditioning": positive, "latent": [encode_id, 0]}}
        graph[neg_id] = {"class_type": "ReferenceLatent", "inputs": {"conditioning": negative, "latent": [encode_id, 0]}}
        positive, negative = [pos_id, 0], [neg_id, 0]
    graph["13"]["inputs"]["positive"] = positive
    graph["13"]["inputs"]["negative"] = negative
    return graph


async def _upload(client: httpx.AsyncClient, url: str, image: bytes, extension: str, mime: str) -> str:
    response = await client.post(
        f"{url}/upload/image",
        files={"image": (f"reference.{extension}", image, mime)},
        data={"type": "input", "overwrite": "false"},
    )
    if response.status_code != 200:
        raise HTTPException(502, "Der lokale Bilddienst hat das Referenzbild abgelehnt.")
    data = response.json()
    name = data.get("name", "")
    subfolder = data.get("subfolder", "")
    return f"{subfolder}/{name}" if subfolder else name


def _first_output(entry: dict) -> dict | None:
    for node in entry.get("outputs", {}).values():
        for image in node.get("images", []):
            if image.get("filename"):
                return image
    return None


async def generate(
    prompt: str,
    images: list[tuple[bytes, str, str]],
    profile_name: str | None = None,
    fp8_override: bool | None = None,
    fast_disk_override: bool | None = None,
) -> bytes:
    url = server_url()
    if not url:
        raise HTTPException(503, "Der lokale Bilddienst (ComfyUI) ist nicht eingerichtet.")

    profile = resolve_profile(profile_name, fp8_override=fp8_override, fast_disk_override=fast_disk_override)
    seed = random.randint(1, 2**31 - 1)
    try:
        async with httpx.AsyncClient(timeout=60.0) as client:
            use_tiled_vae = profile.tiled_vae and await _detect_tiled_vae(client, url)
            log.info(
                "[SAL AI Image] ComfyUI render start | profile=%s | mode=%s | tiled_vae=%s (tile=%s) | fp8=%s | fast_disk=%s",
                profile.name,
                profile.offload_mode,
                use_tiled_vae,
                profile.vae_tile_size,
                profile.fp8,
                "unsupported_in_comfy_api" if profile.fast_disk else "off",
            )
            try:
                uploaded = [await _upload(client, url, data, ext, mime) for data, ext, mime in images]
                queued = await client.post(
                    f"{url}/prompt",
                    json={"prompt": workflow(uploaded, prompt, seed, profile, use_tiled_vae=use_tiled_vae)},
                )
                if queued.status_code != 200:
                    log.warning("ComfyUI lehnte Auftrag ab: HTTP %s %s", queued.status_code, queued.text[:300])
                    raise HTTPException(502, "Der lokale Bilddienst konnte das Bild nicht erstellen.")
                prompt_id = queued.json().get("prompt_id")
                if not prompt_id:
                    raise HTTPException(502, "Der lokale Bilddienst hat keine Auftragsnummer geliefert.")

                deadline = asyncio.get_running_loop().time() + GENERATION_TIMEOUT
                while True:
                    history = await client.get(f"{url}/history/{prompt_id}")
                    if history.status_code == 200:
                        entry = history.json().get(prompt_id)
                        if entry:
                            status = entry.get("status", {})
                            if status.get("status_str") == "error":
                                log.warning("ComfyUI-Fehler fuer %s: %s", prompt_id, status)
                                raise HTTPException(502, "Der lokale Bilddienst meldete einen Fehler bei der Bilderzeugung.")
                            output = _first_output(entry)
                            if output:
                                image_res = await client.get(
                                    f"{url}/view",
                                    params={
                                        "filename": output["filename"],
                                        "subfolder": output.get("subfolder", ""),
                                        "type": output.get("type", "output"),
                                    },
                                )
                                if image_res.status_code != 200:
                                    raise HTTPException(502, "Das erzeugte Bild konnte nicht geladen werden.")
                                log.info("[SAL AI Image] ComfyUI render done | prompt_id=%s | profile=%s", prompt_id, profile.name)
                                return image_res.content
                    if asyncio.get_running_loop().time() > deadline:
                        raise HTTPException(504, "Der lokale Bilddienst hat zu lange gebraucht.")
                    await asyncio.sleep(POLL_INTERVAL)
            finally:
                if profile.unload_after_job:
                    await _unload_models(client, url)
    except httpx.HTTPError as exc:
        log.warning("ComfyUI nicht erreichbar: %s", exc)
        raise HTTPException(503, "Der lokale Bilddienst (ComfyUI) ist nicht erreichbar.") from exc
