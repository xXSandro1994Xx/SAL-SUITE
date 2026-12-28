"""Launch the project-local image runtime without sharing its GPU state with FastAPI."""
from __future__ import annotations

import asyncio
import logging
import os
import shutil
import tempfile
from pathlib import Path

from fastapi import HTTPException

from . import comfy_cover, db

log = logging.getLogger("uvicorn.error")


def runtime_dir() -> Path:
    return db.DATA / "studio-runtime"


def binary(name: str) -> Path:
    if os.name == "nt":
        return runtime_dir() / "Scripts" / (name + ".exe")
    return runtime_dir() / "bin" / name


IMAGE_MODEL_CATALOG: dict[str, dict] = {
    "flux2-klein": {
        "id": "flux2-klein",
        "name": "FLUX.2 Klein 4B",
        "repo_id": "black-forest-labs/FLUX.2-klein-4B",
        "size_gb": 8.2,
        "badge": "⭐ Empfohlen (Allrounder · Referenzbilder)",
        "recommended": True,
        "recommendation": "Schnell & starke Personen-Treue mit deinen Referenzfotos auf RTX 3080 (10 GB VRAM + Sequential Offload).",
    },
    "qwen-image": {
        "id": "qwen-image",
        "name": "Qwen-Image 20B (Design & Text-Profi)",
        "repo_id": "Qwen/Qwen-Image",
        "size_gb": 22.0,
        "badge": "🏆 Bester Text & Poster-Design (RAM/SSD-Offload)",
        "recommended": False,
        "recommendation": "Speziell für gestochen scharfe Cover-/YouTube-Grafiken & Typografie trainiert. Nutzt RAM/SSD-Offload auf RTX 3080 (langsamer, aber top Grafik-Text!).",
    },
    "flux1-schnell": {
        "id": "flux1-schnell",
        "name": "FLUX.1 Schnell 12B",
        "repo_id": "black-forest-labs/FLUX.1-schnell",
        "size_gb": 16.5,
        "badge": "⚡ 4-Step High-Detail (RAM/SSD-Offload)",
        "recommended": False,
        "recommendation": "Extrem detailreiche Szenen in nur 4–8 Schritten mit Sequential CPU/RAM-Offload auf RTX 3080.",
    },
    "sd35-medium": {
        "id": "sd35-medium",
        "name": "Stable Diffusion 3.5 Medium",
        "repo_id": "stabilityai/stable-diffusion-3.5-medium",
        "size_gb": 5.5,
        "badge": "🎨 Kompakt & gute Typografie (10 GB VRAM)",
        "recommended": False,
        "recommendation": "Sehr sparsam im VRAM mit starker Stil-Vielfalt und sauberer Schrift-Darstellung.",
    },
}

_img_dl_lock = asyncio.Lock()
_img_dl_state: dict[str, dict] = {}


def active_model_id() -> str:
    val = str(db.get_settings().get("native_image_model") or "flux2-klein").strip()
    return val if val in IMAGE_MODEL_CATALOG else "flux2-klein"


def model_dir(mid: str | None = None) -> Path:
    chosen = mid or active_model_id()
    return db.DATA / "studio-models" / chosen


def is_model_installed(mid: str) -> bool:
    d = model_dir(mid)
    return (d / "model_index.json").is_file()


def list_image_models() -> dict:
    active = active_model_id()
    out = []
    for mid, spec in IMAGE_MODEL_CATALOG.items():
        st = _img_dl_state.get(mid) or {}
        out.append({
            **spec,
            "installed": is_model_installed(mid),
            "active": mid == active,
            "downloading": bool(st.get("running")),
            "progress": st.get("progress", ""),
            "error": st.get("error", ""),
        })
    return {"active_model": active, "models": out}


def start_image_model_install(mid: str) -> dict:
    import threading
    import subprocess
    if mid not in IMAGE_MODEL_CATALOG:
        raise HTTPException(404, f"Unbekanntes Bildmodell: {mid}")
    if _img_dl_state.get(mid, {}).get("running"):
        return dict(_img_dl_state[mid])
    spec = IMAGE_MODEL_CATALOG[mid]
    py = binary("python")
    if not py.is_file():
        raise HTTPException(503, "Studio-Runtime (data/studio-runtime) ist noch nicht installiert.")
    _img_dl_state[mid] = {"running": True, "progress": f"Starte Download von {spec['name']} (~{spec['size_gb']} GB) …", "error": ""}

    def _worker() -> None:
        try:
            dst = model_dir(mid)
            dst.mkdir(parents=True, exist_ok=True)
            code = (
                "import sys\n"
                "from huggingface_hub import snapshot_download\n"
                "snapshot_download(sys.argv[1], local_dir=sys.argv[2])\n"
            )
            env = {**os.environ, "HF_HUB_DISABLE_XET": "1"}
            res = subprocess.run([str(py), "-c", code, spec["repo_id"], str(dst)], capture_output=True, timeout=7200, env=env)
            if res.returncode != 0:
                err = (res.stderr or res.stdout or b"").decode("utf-8", "replace")[-360:]
                raise RuntimeError(err or f"Exit {res.returncode}")
            (dst / ".device").write_text("cuda\n", encoding="utf-8")
            _img_dl_state[mid] = {"running": False, "progress": f"✓ {spec['name']} installiert!", "error": ""}
        except Exception as exc:
            _img_dl_state[mid] = {"running": False, "progress": "", "error": str(exc)[:300]}

    threading.Thread(target=_worker, daemon=True).start()
    return dict(_img_dl_state[mid])


def device_file() -> Path:
    df = model_dir() / ".device"
    if df.is_file():
        return df
    return db.DATA / "studio-models" / "flux2-klein" / ".device"


def nvme_offload_dir() -> Path:
    override = os.environ.get("SAL_AI_NVME_OFFLOAD_DIR", "").strip()
    if override:
        return Path(override).expanduser()
    return db.DATA / "nvme-offload"


def ready() -> bool:
    return binary("python").is_file() and device_file().is_file() and (model_dir() / "model_index.json").is_file()


def check_health(profile_name: str | None = None) -> dict:
    profile = comfy_cover.resolve_profile(profile_name)
    is_ready = ready()
    device = ""
    if is_ready:
        try:
            device = device_file().read_text(encoding="utf-8").strip()
        except OSError:
            device = "unknown"
    disk_free_gb = None
    try:
        usage = shutil.disk_usage(db.DATA if db.DATA.exists() else db.ROOT)
        disk_free_gb = round(usage.free / (1024**3), 1)
    except OSError:
        pass
    return {
        "ok": is_ready,
        "configured": is_ready,
        "device": device,
        "profile": profile.name,
        "nvme_offload_dir": str(nvme_offload_dir()),
        "disk_free_gb": disk_free_gb,
        "error": "" if is_ready else "Lokale Bildlaufzeit (SAL FLUX.2) ist nicht installiert.",
    }


async def generate(
    prompt: str,
    images: list[tuple[bytes, str, str]],
    profile_name: str | None = None,
    fp8_override: bool | None = None,
    fast_disk_override: bool | None = None,
    width: int = 1024,
    height: int = 1024,
) -> bytes:
    if not ready():
        raise HTTPException(503, "Die lokale Bildlaufzeit (SAL FLUX.2) ist nicht eingerichtet.")

    device = device_file().read_text(encoding="utf-8").strip()
    profile = comfy_cover.resolve_profile(profile_name, fp8_override=fp8_override, fast_disk_override=fast_disk_override)

    with tempfile.TemporaryDirectory(prefix="sal-image-") as folder:
        work = Path(folder)
        refs = []
        for index, (contents, extension, _) in enumerate(images):
            path = work / f"reference-{index}.{extension}"
            path.write_bytes(contents)
            refs.append(str(path))
        output = work / "result.png"

        quality = str(db.get_settings().get("image_quality") or "high").strip().lower()
        steps = 8 if quality == "fast" else (12 if quality == "balanced" else 18)
        guidance = 2.5 if quality == "fast" else (3.5 if quality == "balanced" else 4.0)
        cmd = [
            str(binary("python")),
            str(db.ROOT / "scripts" / "studio_image_worker.py"),
            str(model_dir()),
            str(output),
            "--device", device,
            "--profile", profile.name,
            "--steps", str(max(steps, profile.steps)),
            "--guidance", str(guidance),
            "--width", str(int(width or 1024)),
            "--height", str(int(height or 1024)),
        ]
        if profile.fp8:
            cmd.append("--fp8")
        if profile.fast_disk or profile.name == "nvme_stream":
            offload_dir = nvme_offload_dir()
            offload_dir.mkdir(parents=True, exist_ok=True)
            cmd.extend(["--fast-disk", "--offload-dir", str(offload_dir)])
        cmd.extend(refs)

        log.info(
            "[SAL AI Image] Native worker start | device=%s | profile=%s | mode=%s | fp8=%s | fast_disk=%s",
            device, profile.name, profile.offload_mode, profile.fp8, profile.fast_disk,
        )
        try:
            proc = await asyncio.create_subprocess_exec(
                *cmd,
                stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.PIPE,
                env={**os.environ, "HF_HUB_OFFLINE": "1", "TRANSFORMERS_OFFLINE": "1", "PYTHONUTF8": "1"},
            )
        except OSError as exc:
            raise HTTPException(503, "Die lokale Bildlaufzeit konnte nicht gestartet werden.") from exc
        try:
            _, errors = await asyncio.wait_for(
                proc.communicate(prompt.encode("utf-8")),
                timeout=900 if device == "cuda" else 1800,
            )
        except (TimeoutError, asyncio.CancelledError) as exc:
            if proc.returncode is None:
                proc.kill()
            await proc.wait()
            if isinstance(exc, asyncio.CancelledError):
                raise
            raise HTTPException(504, "Die lokale Bildgenerierung hat zu lange gedauert.") from exc

        stderr_text = errors.decode("utf-8", errors="replace")
        for line in stderr_text.splitlines():
            if "[SAL AI ImageWorker]" in line:
                log.info("%s", line.strip())

        if proc.returncode or not output.is_file():
            details = stderr_text[-1800:]
            log.warning("Lokaler Bildworker fehlgeschlagen: %s", details)
            if "out of memory" in details.lower():
                raise HTTPException(
                    503,
                    "Zu wenig GPU-Speicher für das lokale Bildmodell. Wähle im Admin CP das Profil 'low_vram' oder 'nvme_stream'.",
                )
            raise HTTPException(502, "Das lokale Bildmodell konnte kein Bild erstellen. Details stehen in data/server.log.")
        return output.read_bytes()
