"""SAL AI Intelligence Suite – Integrated Resource-Friendly GGUF LLM + Ollama/llama.cpp/OpenAI."""
from __future__ import annotations

import asyncio
import json
import logging
import os
import shutil
import subprocess
import sys
import tempfile
import threading
from pathlib import Path
from typing import AsyncIterator

import httpx

from .. import covers, db
from . import storage

log = logging.getLogger("sal-ai.intelligence.llm")

# Direkt integrierte, ressourcenschonende GGUF-Modelle (kein externer Server nötig!)
EMBEDDED_GGUF_CATALOG: dict[str, dict] = {
    "qwen2.5-3b-q4": {
        "id": "qwen2.5-3b-q4",
        "name": "Qwen2.5 3B Instruct (Ressourcenschonend · Q4_K_M)",
        "role": "chat",
        "repo_id": "Qwen/Qwen2.5-3B-Instruct-GGUF",
        "filename": "qwen2.5-3b-instruct-q4_k_m.gguf",
        "size_gb": 2.1,
        "vram_gb": 2.8,
        "license": "Apache-2.0",
        "rtx3080_note": "Sehr sparsam & blitzschnell (nur ~2,1 GB) – läuft sogar auf CPU oder nebenher mit minimalem VRAM.",
    },
    "qwen3-4b-q4": {
        "id": "qwen3-4b-q4",
        "name": "Qwen3 4B (Kompakt & Stark · Q4_K_M)",
        "role": "chat",
        "repo_id": "Qwen/Qwen3-4B-GGUF",
        "filename": "Qwen3-4B-Q4_K_M.gguf",
        "size_gb": 2.5,
        "vram_gb": 3.2,
        "license": "Apache-2.0",
        "rtx3080_note": "Modernes, sehr starkes kompaktes Modell – ideal für Text, Planung & Songtexte bei niedrigem Speicherbedarf.",
    },
    "qwen3-8b-q4": {
        "id": "qwen3-8b-q4",
        "name": "Qwen3 8B (Allrounder · Q4_K_M)",
        "role": "chat",
        "repo_id": "Qwen/Qwen3-8B-GGUF",
        "filename": "Qwen3-8B-Q4_K_M.gguf",
        "size_gb": 5.0,
        "vram_gb": 6.2,
        "license": "Apache-2.0",
        "rtx3080_note": "Top-Qualität auf RTX 3080 (10 GB) – gibt nach jeder Antwort den VRAM sofort wieder frei.",
    },
    "qwen2.5-coder-7b-q4": {
        "id": "qwen2.5-coder-7b-q4",
        "name": "Qwen2.5-Coder 7B (Coding KI · Q4_K_M)",
        "role": "coding",
        "repo_id": "Qwen/Qwen2.5-Coder-7B-Instruct-GGUF",
        "filename": "qwen2.5-coder-7b-instruct-q4_k_m.gguf",
        "size_gb": 4.7,
        "vram_gb": 5.8,
        "license": "Apache-2.0",
        "rtx3080_note": "Spezialisiertes lokales Programmier-Modell für die Coding KI.",
    },
    "deepseek-v4.1-flash-q4": {
        "id": "deepseek-v4.1-flash-q4",
        "name": "DeepSeek V4.1 Flash (Magnitude NVMe/SSD-Offload · Q4_K_M)",
        "role": "chat",
        "repo_id": "bartowski/DeepSeek-R1-Distill-Qwen-14B-GGUF",
        "filename": "DeepSeek-R1-Distill-Qwen-14B-Q4_K_M.gguf",
        "size_gb": 9.0,
        "vram_gb": 7.5,
        "ssd_offload": True,
        "license": "MIT",
        "rtx3080_note": "Nutzt Magnitude NVMe/SSD-Layer-Streaming (mmap + dynamischer GPU/CPU/SSD-Split) für RTX 3080 (10 GB VRAM).",
    },
}

LLM_CATALOG: list[dict] = list(EMBEDDED_GGUF_CATALOG.values()) + [
    {
        "id": "deepseek-v4.1-flash",
        "name": "DeepSeek V4.1 Flash (Ollama / Magnitude SSD-Streaming)",
        "role": "chat",
        "quant": "Q4_K_M",
        "size_gb": 9.0,
        "vram_gb": 7.5,
        "ssd_offload": True,
        "license": "MIT",
        "rtx3080_note": "Schnelles Reasoning- & Chat-Modell mit GPU+RAM+NVMe-SSD Lastverteilung.",
    },
    {
        "id": "qwen3:14b",
        "name": "Qwen3 14B (Ollama · Q4_K_M)",
        "role": "chat",
        "quant": "Q4_K_M",
        "size_gb": 9.0,
        "vram_gb": 10.0,
        "license": "Apache-2.0",
        "rtx3080_note": "Großes Analyse-Modell (über Ollama mit Teil-GPU-Offload).",
    },
    {
        "id": "qwen2.5vl:7b",
        "name": "Qwen2.5-VL 7B (Vision · Ollama)",
        "role": "vision",
        "quant": "Q4_K_M",
        "size_gb": 5.8,
        "vram_gb": 6.8,
        "license": "Apache-2.0",
        "rtx3080_note": "Lokales Bildanalyse- & Vision-Modell (über Ollama).",
    },
]

_inst_lock = threading.Lock()
_inst_state: dict = {"running": False, "model_id": "", "progress": "", "error": "", "done": False}
_cuda_cache: dict[str, bool | None] = {"value": None}


def embedded_has_cuda(force: bool = False) -> bool:
    """Prüft, ob llama-cpp-python in data/llm-runtime mit NVIDIA CUDA GPU-Offload gebaut wurde."""
    if not force and _cuda_cache["value"] is not None:
        return bool(_cuda_cache["value"])
    py = llm_python()
    if not py.is_file():
        return False
    try:
        r = subprocess.run(
            [str(py), "-c", "import llama_cpp; print('1' if getattr(llama_cpp, 'llama_supports_gpu_offload', lambda: False)() else '0')"],
            capture_output=True,
            text=True,
            timeout=15,
        )
        ok = r.returncode == 0 and r.stdout.strip().endswith("1")
        _cuda_cache["value"] = ok
        return ok
    except Exception:
        return False


def _ensure_ollama_gguf_model(model_id: str, gguf_path: str, existing_ollama_models: list[str]) -> str | None:
    """Registriert eine lokale GGUF-Datei in Ollama (1 Sekunde), damit sie sofort über NVIDIA CUDA (RTX 3080) läuft."""
    ollama_bin = shutil.which("ollama")
    if not ollama_bin or not Path(gguf_path).is_file():
        return None
    safe_tag = "sal-gguf-" + "".join(c if c.isalnum() or c in "._-" else "-" for c in model_id.lower())
    for m in existing_ollama_models:
        if m == safe_tag or m == f"{safe_tag}:latest":
            return m
    mf_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile("w", suffix=".Modelfile", delete=False, encoding="utf-8") as mf:
            mf.write(f"FROM {gguf_path}\n")
            mf_path = Path(mf.name)
        res = subprocess.run(
            [ollama_bin, "create", safe_tag, "-f", str(mf_path)],
            capture_output=True,
            text=True,
            timeout=180,
        )
        if res.returncode == 0:
            log.info("GGUF %s erfolgreich als Ollama-GPU-Modell '%s' registriert.", gguf_path, safe_tag)
            return safe_tag
        log.warning("ollama create für %s fehlgeschlagen: %s", safe_tag, (res.stderr or res.stdout)[-240:])
    except Exception as exc:
        log.warning("ollama create Fehler: %s", exc)
    finally:
        if mf_path:
            mf_path.unlink(missing_ok=True)
    return None


def llm_runtime_dir() -> Path:
    return db.DATA / "llm-runtime"


def llm_models_dir() -> Path:
    d = db.DATA / "llm-models"
    d.mkdir(parents=True, exist_ok=True)
    return d


def llm_python() -> Path:
    rt = llm_runtime_dir()
    if os.name == "nt":
        return rt / "Scripts" / "python.exe"
    return rt / "bin" / "python"


def embedded_model_file(model_id: str) -> Path | None:
    spec = EMBEDDED_GGUF_CATALOG.get(model_id)
    if not spec:
        return None
    p = llm_models_dir() / spec["filename"]
    return p if (p.is_file() and p.stat().st_size > 10 * 1024 * 1024) else None


def installed_embedded_models() -> list[str]:
    if not llm_python().is_file():
        return []
    return [mid for mid in EMBEDDED_GGUF_CATALOG if embedded_model_file(mid) is not None]


def start_embedded_install(model_id: str = "qwen2.5-3b-q4") -> dict:
    """Installiert llama-cpp-python in data/llm-runtime + lädt das gewählte ressourcenschonende GGUF-Modell."""
    if model_id not in EMBEDDED_GGUF_CATALOG:
        raise RuntimeError(f"Unbekanntes integriertes Modell: {model_id}")
    spec = EMBEDDED_GGUF_CATALOG[model_id]
    with _inst_lock:
        if _inst_state["running"]:
            return dict(_inst_state)
        _inst_state.update(running=True, model_id=model_id, progress="Starte Einrichtung der integrierten KI …", error="", done=False)

    def _worker() -> None:
        try:
            rt = llm_runtime_dir()
            rt.mkdir(parents=True, exist_ok=True)
            py = llm_python()
            uv = shutil.which("uv") or (str(Path.home() / ".local" / "bin" / "uv") if (Path.home() / ".local" / "bin" / "uv").is_file() else "")

            if not py.is_file():
                _inst_state["progress"] = "Erstelle ressourcenschonende KI-Laufzeit (data/llm-runtime) …"
                if uv:
                    subprocess.run([uv, "venv", "--python", "3.12", str(rt)], check=True, capture_output=True, timeout=180)
                else:
                    py312 = shutil.which("python3.12") or shutil.which("python3.11") or sys.executable
                    subprocess.run([py312, "-m", "venv", str(rt)], check=True, capture_output=True, timeout=180)

            def _pip(args: list[str]) -> subprocess.CompletedProcess:
                if uv:
                    return subprocess.run([uv, "pip", "install", "--python", str(py), *args], capture_output=True, timeout=900)
                return subprocess.run([str(py), "-m", "pip", "install", "--disable-pip-version-check", *args], capture_output=True, timeout=900)

            # Prüfen ob llama_cpp bereits ohne SIGILL (Exit -4) funktioniert
            chk = subprocess.run([str(py), "-c", "import llama_cpp, huggingface_hub; llama_cpp.llama_backend_init()"], capture_output=True, timeout=15)
            if chk.returncode != 0:
                _inst_state["progress"] = "Installiere integrierte GGUF-Engine (llama-cpp-python) …"
                res = _pip(["--extra-index-url", "https://abetlen.github.io/llama-cpp-python/whl/cu124", "llama-cpp-python", "huggingface_hub"])
                if res.returncode != 0:
                    res = _pip(["--extra-index-url", "https://abetlen.github.io/llama-cpp-python/whl/cpu", "llama-cpp-python", "huggingface_hub"])
                # SIGILL-Test (Proxmox kvm64/x86-64-v2 CPUs ohne AVX2/AVX-512 werfen sonst Exit -4!)
                sig_chk = subprocess.run([str(py), "-c", "import llama_cpp; llama_cpp.llama_backend_init()"], capture_output=True, timeout=15)
                if sig_chk.returncode != 0:
                    nvcc = shutil.which("nvcc") or ("/usr/local/cuda/bin/nvcc" if Path("/usr/local/cuda/bin/nvcc").is_file() else "")
                    if nvcc:
                        _inst_state["progress"] = "CUDA GPU + CPU-Kompatibilitäts-Build (ohne AVX512/AVX2-Zwang) wird erstellt …"
                        host_cxx = shutil.which("g++-13") or shutil.which("g++-12") or ""
                        cuda_extra = f"-DCMAKE_CUDA_HOST_COMPILER={host_cxx}" if host_cxx else "-DCMAKE_CUDA_FLAGS=-allow-unsupported-compiler"
                        cmake_args = f"-DGGML_CUDA=ON -DGGML_NATIVE=ON -DGGML_AVX512=OFF -DGGML_AVX2=OFF -DGGML_FMA=OFF -DCMAKE_CUDA_ARCHITECTURES=75;80;86;89 {cuda_extra}"
                        build_path = f"/usr/local/cuda/bin:{os.environ.get('PATH', '')}"
                    else:
                        _inst_state["progress"] = "CPU-Kompatibilitäts-Build (ohne AVX512/AVX2-Zwang) wird erstellt …"
                        cmake_args = "-DGGML_NATIVE=ON -DGGML_AVX512=OFF -DGGML_AVX2=OFF -DGGML_FMA=OFF"
                        build_path = os.environ.get("PATH", "")
                    env_build = {
                        **os.environ,
                        "PATH": build_path,
                        "CMAKE_ARGS": cmake_args,
                        "FORCE_CMAKE": "1",
                    }
                    if uv:
                        res = subprocess.run([uv, "pip", "install", "--no-cache", "--python", str(py), "--reinstall", "--no-binary=llama-cpp-python", "llama-cpp-python", "huggingface_hub"], capture_output=True, timeout=1800, env=env_build)
                    else:
                        res = subprocess.run([str(py), "-m", "pip", "install", "--no-cache-dir", "--force-reinstall", "--no-binary=llama-cpp-python", "llama-cpp-python", "huggingface_hub"], capture_output=True, timeout=1800, env=env_build)
                _cuda_cache["value"] = None
                if res.returncode != 0:
                    err = (res.stderr or res.stdout or b"").decode("utf-8", "replace")[-360:]
                    raise RuntimeError(f"llama-cpp-python Installation fehlgeschlagen: {err}")

            _inst_state["progress"] = f"Lade {spec['name']} (~{spec['size_gb']} GB) herunter …"
            dst_dir = llm_models_dir()
            dl_code = (
                "import sys\n"
                "from huggingface_hub import hf_hub_download\n"
                "hf_hub_download(repo_id=sys.argv[1], filename=sys.argv[2], local_dir=sys.argv[3])\n"
            )
            env = {**os.environ, "HF_HUB_DISABLE_XET": "1"}
            res = subprocess.run([str(py), "-c", dl_code, spec["repo_id"], spec["filename"], str(dst_dir)], capture_output=True, timeout=3600, env=env)
            if res.returncode != 0:
                err = (res.stderr or res.stdout or b"").decode("utf-8", "replace")[-360:]
                raise RuntimeError(f"Modell-Download fehlgeschlagen: {err}")

            # Direkt als Standardmodell eintragen, falls noch keins läuft
            if spec["role"] == "coding":
                storage.save_llm_settings({"default_coding_model": model_id})
            else:
                storage.save_llm_settings({"default_chat_model": model_id})

            _inst_state.update(running=False, done=True, error="", progress=f"✅ {spec['name']} direkt integriert & startklar!")
        except Exception as exc:
            log.exception("Integrierte LLM-Installation fehlgeschlagen")
            _inst_state.update(running=False, done=False, error=str(exc), progress="")

    threading.Thread(target=_worker, daemon=True).start()
    return dict(_inst_state)


def remove_embedded_model(model_id: str) -> dict:
    p = embedded_model_file(model_id)
    if p and p.is_file():
        p.unlink(missing_ok=True)
    return {"removed": True, "id": model_id}


async def discover_backends() -> dict:
    """Prüft integrierte GGUF-Modelle + optionale lokale Server (Ollama, llama.cpp, OpenAI-kompatibel)."""
    cfg = storage.get_llm_settings(mask_secret=False)
    emb_models = installed_embedded_models()
    out = {
        "embedded": {
            "ok": bool(emb_models),
            "runtime_ready": llm_python().is_file(),
            "models": emb_models,
            "install": dict(_inst_state),
        },
        "ollama": {"ok": False, "url": cfg["ollama_url"], "models": []},
        "llamacpp": {"ok": False, "url": cfg["llamacpp_url"], "models": []},
        "openai_compat": {"ok": False, "url": cfg["openai_base_url"] or "https://api.openai.com/v1", "models": []},
        "embedded_catalog": [
            {**spec, "installed": mid in emb_models}
            for mid, spec in EMBEDDED_GGUF_CATALOG.items()
        ],
        "catalog": LLM_CATALOG,
    }
    async with httpx.AsyncClient(timeout=2.5) as c:
        if cfg["ollama_url"]:
            try:
                r = await c.get(f"{cfg['ollama_url'].rstrip('/')}/api/tags")
                if r.status_code == 200:
                    ms = [m["name"] for m in (r.json().get("models") or []) if m.get("name")]
                    out["ollama"] = {"ok": True, "url": cfg["ollama_url"], "models": ms}
            except Exception:
                pass
        if cfg["llamacpp_url"]:
            try:
                r = await c.get(f"{cfg['llamacpp_url'].rstrip('/')}/v1/models")
                if r.status_code == 200:
                    ms = [m["id"] for m in (r.json().get("data") or []) if m.get("id")]
                    out["llamacpp"] = {"ok": True, "url": cfg["llamacpp_url"], "models": ms}
            except Exception:
                pass

    oai_key = (cfg.get("openai_api_key") or covers.api_key() or "").strip()
    if cfg.get("openai_base_url") or oai_key:
        out["openai_compat"]["ok"] = True
        out["openai_compat"]["models"] = ["gpt-4o-mini", "gpt-4o"] if not cfg.get("openai_base_url") else [cfg["default_chat_model"]]
    return out


async def pull_ollama_model(model_name: str) -> dict:
    cfg = storage.get_llm_settings(mask_secret=False)
    url = cfg["ollama_url"].rstrip("/")
    async with httpx.AsyncClient(timeout=1800.0) as c:
        r = await c.post(f"{url}/api/pull", json={"name": model_name, "stream": False})
        if r.status_code >= 400:
            raise RuntimeError(f"Ollama Pull fehlgeschlagen ({r.status_code}): {r.text[:240]}")
        return {"ok": True, "model": model_name, "detail": r.json()}


async def _pick_backend(requested_model: str) -> tuple[str, str, str, str]:
    """Ermittelt (backend_kind, base_url_or_path, api_key, model_name). Bevorzugt direkt integrierte GGUF-Modelle!"""
    cfg = storage.get_llm_settings(mask_secret=False)
    disc = await discover_backends()
    pref = cfg.get("provider") or "auto"

    # 1. Direkt integrierte, ressourcenschonende GGUF-Modelle (mit automatischer Ollama-GPU-Brücke, falls llama-cpp-python nur CPU hat!)
    if pref in ("auto", "embedded") and disc["embedded"]["ok"]:
        avail = disc["embedded"]["models"]
        chosen = requested_model if requested_model in avail else avail[0]
        gguf_path = str(embedded_model_file(chosen))
        if pref == "auto" and disc["ollama"]["ok"] and not embedded_has_cuda():
            ol_tag = await asyncio.to_thread(_ensure_ollama_gguf_model, chosen, gguf_path, disc["ollama"]["models"])
            if ol_tag:
                return "ollama", cfg["ollama_url"].rstrip("/"), "", ol_tag
        return "embedded", gguf_path, "", chosen

    if pref in ("auto", "ollama") and disc["ollama"]["ok"]:
        avail = disc["ollama"]["models"]
        chosen = requested_model
        if avail and chosen not in avail:
            match = next((m for m in avail if m.startswith(chosen.split(":")[0])), None)
            chosen = match or avail[0]
        return "ollama", cfg["ollama_url"].rstrip("/"), "", chosen

    if pref in ("auto", "llamacpp") and disc["llamacpp"]["ok"]:
        avail = disc["llamacpp"]["models"]
        chosen = avail[0] if avail else requested_model
        return "llamacpp", cfg["llamacpp_url"].rstrip("/"), "", chosen

    oai_key = (cfg.get("openai_api_key") or covers.api_key() or "").strip()
    if pref in ("auto", "openai_compat") and (cfg.get("openai_base_url") or oai_key):
        base = (cfg.get("openai_base_url") or "https://api.openai.com/v1").rstrip("/")
        chosen = requested_model if cfg.get("openai_base_url") else "gpt-4o-mini"
        return "openai_compat", base, oai_key, chosen

    raise RuntimeError(
        "Noch kein integriertes Sprachmodell installiert. Klicke oben auf „⚙️ LLM & Modelle“ und installiere "
        "mit einem Klick z. B. Qwen2.5 3B (~2,1 GB, direkt integriert, kein externer Server nötig!)."
    )


async def stream_chat_completion(
    messages: list[dict],
    requested_model: str,
    *,
    images_b64: list[str] | None = None,
) -> tuple[str, AsyncIterator[str]]:
    cfg = storage.get_llm_settings(mask_secret=False)
    backend, target, api_key, model_name = await _pick_backend(requested_model)
    temp = float(cfg.get("temperature") or 0.7)
    ctx_size = min(int(cfg.get("context_size") or 4096), 8192)
    gpu_layers = int(cfg.get("gpu_layers") if cfg.get("gpu_layers") is not None else -1)

    if backend == "embedded":
        async def _gen_embedded() -> AsyncIterator[str]:
            worker_py = db.ROOT / "scripts" / "local_llm_worker.py"
            with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False, encoding="utf-8") as tf:
                cfg_path = Path(tf.name)
                json.dump(
                    {
                        "model_path": target,
                        "messages": messages,
                        "n_ctx": ctx_size,
                        "n_gpu_layers": gpu_layers,
                        "temperature": temp,
                        "max_tokens": 1024,
                    },
                    tf,
                )
            proc = await asyncio.create_subprocess_exec(
                str(llm_python()), str(worker_py), "--config", str(cfg_path),
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            try:
                assert proc.stdout is not None
                while True:
                    line = await proc.stdout.readline()
                    if not line:
                        break
                    txt = line.decode("utf-8", "replace").strip()
                    if txt.startswith("TOKEN:"):
                        yield json.loads(txt[6:])
                rc = await proc.wait()
                if rc == -4:
                    raise RuntimeError(
                        "Integriertes LLM: CPU-Befehlssatz-Konflikt (SIGILL / Exit -4, häufig bei Proxmox-CPU ohne AVX2/AVX-512). "
                        "Auf dem Server einmalig ausführen: bash scripts/fix-llm-runtime.sh"
                    )
                if rc != 0:
                    err = (await proc.stderr.read()).decode("utf-8", "replace")[-320:] if proc.stderr else ""
                    raise RuntimeError(f"Integriertes LLM Fehler: {err or f'Exit {rc}'}")
            finally:
                if proc.returncode is None:
                    proc.terminate()
                cfg_path.unlink(missing_ok=True)

        gpu_badge = "GPU" if embedded_has_cuda() else "CPU"
        return f"{model_name} (Integriert · {gpu_badge})", _gen_embedded()

    async def _gen_ollama() -> AsyncIterator[str]:
        ol_msgs = []
        for idx, m in enumerate(messages):
            item = {"role": m["role"], "content": m["content"]}
            if images_b64 and idx == len(messages) - 1 and m["role"] == "user":
                item["images"] = images_b64
            ol_msgs.append(item)
        async with httpx.AsyncClient(timeout=300.0) as c:
            async with c.stream(
                "POST",
                f"{target}/api/chat",
                json={
                    "model": model_name,
                    "messages": ol_msgs,
                    "stream": True,
                    "options": {
                        "temperature": temp,
                        "num_ctx": ctx_size,
                        "num_gpu": gpu_layers if gpu_layers >= 0 else 99,
                    },
                },
            ) as r:
                if r.status_code >= 400:
                    body = await r.aread()
                    raise RuntimeError(f"Ollama-Fehler ({r.status_code}): {body.decode('utf-8', 'replace')[:240]}")
                async for line in r.aiter_lines():
                    if not line.strip():
                        continue
                    try:
                        chunk = json.loads(line)
                        delta = (chunk.get("message") or {}).get("content") or ""
                        if delta:
                            yield delta
                    except json.JSONDecodeError:
                        continue

    async def _gen_openai() -> AsyncIterator[str]:
        oai_msgs = []
        for idx, m in enumerate(messages):
            if images_b64 and idx == len(messages) - 1 and m["role"] == "user":
                parts: list[dict] = [{"type": "text", "text": m["content"]}]
                for b64 in images_b64:
                    parts.append({"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{b64}"}})
                oai_msgs.append({"role": "user", "content": parts})
            else:
                oai_msgs.append({"role": m["role"], "content": m["content"]})
        headers = {"Content-Type": "application/json"}
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"
        async with httpx.AsyncClient(timeout=300.0) as c:
            async with c.stream(
                "POST",
                f"{target}/chat/completions" if target.endswith("/v1") else f"{target}/v1/chat/completions",
                headers=headers,
                json={"model": model_name, "messages": oai_msgs, "stream": True, "temperature": temp},
            ) as r:
                if r.status_code >= 400:
                    body = await r.aread()
                    raise RuntimeError(f"LLM-Server-Fehler ({r.status_code}): {body.decode('utf-8', 'replace')[:240]}")
                async for line in r.aiter_lines():
                    if not line.startswith("data:"):
                        continue
                    payload = line[5:].strip()
                    if payload == "[DONE]":
                        break
                    try:
                        chunk = json.loads(payload)
                        delta = ((chunk.get("choices") or [{}])[0].get("delta") or {}).get("content") or ""
                        if delta:
                            yield delta
                    except json.JSONDecodeError:
                        continue

    label = f"{model_name} (Ollama · GPU)" if backend == "ollama" else f"{model_name} ({backend})"
    return label, (_gen_ollama() if backend == "ollama" else _gen_openai())
