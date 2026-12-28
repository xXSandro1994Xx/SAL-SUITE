"""SAL AI Video Studio – Persistent Single-GPU Background Job Queue & Worker Supervisor."""
from __future__ import annotations

import asyncio
import json
import logging
import os
import subprocess
import tempfile
import threading
import time
import uuid
from collections import defaultdict, deque
from pathlib import Path

from fastapi import HTTPException

from .. import db
from . import models, renderer, resources, storage

log = logging.getLogger("sal-ai.video.queue")

_wakeup = asyncio.Event()
_cancel_ids: set[str] = set()
_running_procs: dict[str, subprocess.Popen] = {}
_lock = threading.Lock()

# Rate Limiting (pro Benutzer, Schutz hinter Nginx Reverse Proxy)
_rate_buckets: dict[str, deque[float]] = defaultdict(deque)
RATE_WINDOW_SEC = 60.0
RATE_MAX_SUBMITS = 15
MAX_USER_QUEUED = 20


def check_rate_limit(owner: str) -> None:
    now_t = time.monotonic()
    q = _rate_buckets[owner]
    while q and now_t - q[0] > RATE_WINDOW_SEC:
        q.popleft()
    if len(q) >= RATE_MAX_SUBMITS:
        raise HTTPException(429, "Zu viele Aufträge in kurzer Zeit. Bitte warte einen Moment.")
    active_cnt = db.one(
        "SELECT COUNT(*) AS c FROM video_jobs WHERE owner=? AND status IN ('queued','running')",
        (owner,),
    )
    if int((active_cnt or {}).get("c") or 0) >= MAX_USER_QUEUED:
        raise HTTPException(429, f"Maximal {MAX_USER_QUEUED} gleichzeitige Aufträge in der Warteschlange erlaubt.")
    q.append(now_t)


def enqueue_job(
    owner: str,
    job_type: str,
    title: str,
    params: dict,
    *,
    model_id: str | None = None,
    project_id: str | None = None,
    scene_id: str | None = None,
    priority: int = 5,
    memory_profile: str = "auto",
) -> dict:
    check_rate_limit(owner)
    jid = uuid.uuid4().hex[:14]
    ts = storage.now()
    db.execute(
        """
        INSERT INTO video_jobs(
            id, owner, project_id, scene_id, job_type, model_id, title,
            priority, status, progress, message, params_json, memory_profile, created_at
        ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)
        """,
        (
            jid, owner, project_id, scene_id, job_type, model_id, title[:140],
            int(max(1, min(10, priority))), "queued", 0.0, "In Warteschlange …",
            json.dumps(params), memory_profile, ts,
        ),
    )
    if scene_id:
        db.execute("UPDATE video_scenes SET status='queued', updated_at=? WHERE id=?", (ts, scene_id))
    _wakeup.set()
    return job_out(db.one("SELECT * FROM video_jobs WHERE id=?", (jid,)))


def job_out(row: dict | None) -> dict:
    if not row:
        return {}
    return {
        "id": row["id"],
        "project_id": row["project_id"],
        "scene_id": row["scene_id"],
        "job_type": row["job_type"],
        "model_id": row["model_id"],
        "title": row["title"],
        "priority": row["priority"],
        "status": row["status"],
        "progress": row["progress"],
        "message": row["message"],
        "params": json.loads(row["params_json"]) if row.get("params_json") else {},
        "result": json.loads(row["result_json"]) if row.get("result_json") else None,
        "memory_profile": row["memory_profile"],
        "vram_peak_mb": row["vram_peak_mb"],
        "duration_sec": row["duration_sec"],
        "retries": row["retries"],
        "created_at": row["created_at"],
        "started_at": row["started_at"],
        "finished_at": row["finished_at"],
    }


def cancel_job(jid: str, owner: str, is_admin: bool = False) -> dict:
    row = db.one("SELECT * FROM video_jobs WHERE id=?", (jid,))
    if not row or (not is_admin and row["owner"] != owner):
        raise HTTPException(404, "Auftrag nicht gefunden.")
    _cancel_ids.add(jid)
    with _lock:
        proc = _running_procs.get(jid)
        if proc and proc.poll() is None:
            proc.terminate()
    if row["status"] == "queued":
        db.execute("UPDATE video_jobs SET status='cancelled', message='Abgebrochen', finished_at=? WHERE id=?", (storage.now(), jid))
        if row.get("scene_id"):
            db.execute("UPDATE video_scenes SET status='draft', updated_at=? WHERE id=?", (storage.now(), row["scene_id"]))
    return job_out(db.one("SELECT * FROM video_jobs WHERE id=?", (jid,)))


def retry_job(jid: str, owner: str, is_admin: bool = False) -> dict:
    row = db.one("SELECT * FROM video_jobs WHERE id=?", (jid,))
    if not row or (not is_admin and row["owner"] != owner):
        raise HTTPException(404, "Auftrag nicht gefunden.")
    _cancel_ids.discard(jid)
    db.execute(
        "UPDATE video_jobs SET status='queued', progress=0, message='Erneut eingereiht …', finished_at=NULL WHERE id=?",
        (jid,),
    )
    if row.get("scene_id"):
        db.execute("UPDATE video_scenes SET status='queued', error_msg=NULL, updated_at=? WHERE id=?", (storage.now(), row["scene_id"]))
    _wakeup.set()
    return job_out(db.one("SELECT * FROM video_jobs WHERE id=?", (jid,)))


def _update_job(jid: str, progress: float, message: str, eta_sec: float | None = None, model_id: str = "", title: str = "") -> None:
    db.execute("UPDATE video_jobs SET progress=?, message=? WHERE id=? AND status='running'", (round(progress, 1), message[:240], jid))
    resources.set_active_task(model_id=model_id, job_id=jid, title=title, progress=progress, eta_sec=eta_sec)


def _run_ai_worker_sync(jid: str, job: dict, params: dict) -> dict:
    """Führt einen isolierten Video-/Bild-KI-Worker-Prozess mit automatischem OOM-Profil-Fallback aus."""
    model_id = job["model_id"] or params.get("model_id") or "wan21-t2v-1.3b"
    spec = models.get_model_spec(model_id)
    if not models.runtime_ready():
        raise RuntimeError(
            "Die isolierte Video-KI-Laufzeit (data/video-runtime) ist noch nicht installiert. "
            "Bitte auf dem Server ausführen: bash scripts/install-video-runtime.sh"
        )
    if not models.is_model_installed(model_id):
        raise RuntimeError(
            f"Das KI-Modell „{spec['name']}“ ist noch nicht heruntergeladen. "
            "Bitte zuerst in der KI-Modellverwaltung installieren."
        )

    settings = storage.get_video_settings()
    prof = resources.resolve_effective_profile(
        job.get("memory_profile") or params.get("memory_profile") or "auto",
        model_vram_min_gb=float(spec["vram_min_gb"]),
        supports_disk_offload=bool(spec["supports_disk_offload"]),
    )
    cur_prof = prof["name"]

    ext = ".png" if (job["job_type"] == "image" or model_id == "sdxl-base") else ".mp4"
    out_file = storage.temp_dir() / f"ai_{jid}{ext}"
    worker_py = db.ROOT / "scripts" / "video_ai_worker.py"

    for attempt in range(4):
        if jid in _cancel_ids:
            raise RuntimeError("Auftrag abgebrochen.")
        _update_job(jid, 12.0 + attempt * 5.0, f"Starte {spec['name']} (Profil: {cur_prof}) …", None, model_id, job["title"])

        cfg_data = {
            "job_type": job["job_type"],
            "model_id": model_id,
            "model_dir": str(models.model_path(model_id)),
            "memory_profile": cur_prof,
            "offload_dir": str(storage.offload_dir()) if cur_prof == "ssd_offload" else "",
            "output_path": str(out_file),
            "prompt": params.get("prompt") or "",
            "negative_prompt": params.get("negative_prompt") or "",
            "width": int(params.get("width") or 832),
            "height": int(params.get("height") or 480),
            "num_frames": int(params.get("num_frames") or spec.get("default_frames") or 49),
            "fps": int(params.get("fps") or 16),
            "steps": int(params.get("steps") or spec.get("default_steps") or 30),
            "guidance_scale": float(params.get("guidance_scale") or spec.get("default_guidance") or 5.0),
            "seed": int(params.get("seed") if params.get("seed") is not None else -1),
            "init_image": params.get("init_image_path") or "",
        }
        cfg_file = storage.temp_dir() / f"cfg_{jid}.json"
        cfg_file.write_text(json.dumps(cfg_data), encoding="utf-8")

        try:
            proc = subprocess.Popen(
                [str(models.video_python()), str(worker_py), "--config", str(cfg_file)],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                errors="replace",
                env={**os.environ, "PYTHONUTF8": "1", "HF_HUB_OFFLINE": "1", "TRANSFORMERS_OFFLINE": "1"},
            )
            with _lock:
                _running_procs[jid] = proc
            stdout, stderr = proc.communicate()
        finally:
            with _lock:
                _running_procs.pop(jid, None)
            cfg_file.unlink(missing_ok=True)

        if proc.returncode == 42 and settings.get("allow_auto_oom_fallback", True):
            nxt = resources.next_oom_fallback_profile(cur_prof, bool(spec["supports_disk_offload"]))
            if nxt:
                log.warning("CUDA OOM bei Profil %s -> wechsle automatisch auf %s (Auflösung bleibt unverändert).", cur_prof, nxt)
                cur_prof = nxt
                db.execute("UPDATE video_jobs SET memory_profile=?, retries=retries+1 WHERE id=?", (cur_prof, jid))
                continue
            raise RuntimeError("CUDA Out-of-Memory auch im sparsamsten Profil. Bitte Frames oder Auflösung manuell reduzieren.")

        if proc.returncode != 0:
            raise RuntimeError((stderr or stdout or "Worker-Fehler")[-420:])

        result_obj = {}
        for ln in (stdout or "").splitlines():
            if ln.startswith("WORKER_RESULT:"):
                result_obj = json.loads(ln[len("WORKER_RESULT:") :])
        if not out_file.is_file():
            raise RuntimeError("KI-Worker hat keine Ausgabedatei erzeugt.")

        media_kind = "image" if ext == ".png" else "video"
        mime = "image/png" if ext == ".png" else "video/mp4"
        media = storage.register_media(
            job["owner"], media_kind, job["title"], out_file, mime,
            project_id=job.get("project_id"),
            meta={"model_id": model_id, "profile": cur_prof, **result_obj},
        )
        out_file.unlink(missing_ok=True)
        return {
            "media": media,
            "vram_peak_mb": float(result_obj.get("vram_peak_mb") or 0.0),
            "duration_sec": float(result_obj.get("duration_sec") or 0.0),
            "offload_applied": result_obj.get("offload_applied") or cur_prof,
        }
    raise RuntimeError("Generierung nach OOM-Wiederholungen abgebrochen.")


def _execute_job_sync(job: dict) -> dict:
    jid = job["id"]
    jtype = job["job_type"]
    params = json.loads(job["params_json"]) if job.get("params_json") else {}
    owner = job["owner"]

    def _on_prog(pct: float, msg: str, eta: float | None) -> None:
        _update_job(jid, pct, msg, eta, job.get("model_id") or jtype, job["title"])

    def _is_cancelled() -> bool:
        return jid in _cancel_ids

    if jtype == "render":
        proj = db.one("SELECT * FROM video_projects WHERE id=? AND owner=?", (job["project_id"], owner))
        if not proj:
            raise RuntimeError("Videoprojekt nicht gefunden.")
        t0 = time.monotonic()
        out_p = renderer.render_timeline_project(proj, owner, params, _on_prog, _is_cancelled)
        fmt = out_p.suffix.lstrip(".")
        mime = "video/webm" if fmt == "webm" else "video/mp4"
        media = storage.register_media(
            owner, "render", job["title"], out_p, mime,
            project_id=proj["id"], meta={"render_options": params},
        )
        return {"media": media, "vram_peak_mb": 0.0, "duration_sec": round(time.monotonic() - t0, 2)}

    if jtype in ("upscale", "interpolate"):
        m = db.one("SELECT * FROM video_media WHERE id=? AND owner=?", (params.get("media_id"), owner))
        if not m:
            raise RuntimeError("Quellvideo nicht gefunden.")
        base = storage.renders_dir() if m["kind"] == "render" else storage.media_dir()
        src = storage.safe_resolve_under(base, m["file"])
        dst = storage.temp_dir() / f"pp_{jid}.mp4"
        t0 = time.monotonic()
        renderer.postprocess_video_ffmpeg(
            src, dst,
            target_height=int(params["target_height"]) if params.get("target_height") else None,
            target_fps=int(params["target_fps"]) if params.get("target_fps") else None,
            denoise=bool(params.get("denoise")),
            sharpen=bool(params.get("sharpen")),
            on_progress=_on_prog,
            cancel_flag=_is_cancelled,
        )
        media = storage.register_media(
            owner, "video", job["title"], dst, "video/mp4",
            project_id=job.get("project_id"),
            upscaled=bool(params.get("target_height")),
            meta={"postprocess": params, "source_media_id": m["id"]},
        )
        dst.unlink(missing_ok=True)
        return {"media": media, "vram_peak_mb": 0.0, "duration_sec": round(time.monotonic() - t0, 2)}

    # Alle KI-Generierungs-Aufträge (t2v, i2v, v2v, image, scene, model_test)
    res = _run_ai_worker_sync(jid, job, params)
    if job.get("scene_id") and res.get("media"):
        db.execute(
            "UPDATE video_scenes SET status='done', media_id=?, error_msg=NULL, updated_at=? WHERE id=?",
            (res["media"]["id"], storage.now(), job["scene_id"]),
        )
    return res


async def worker_loop() -> None:
    """Persistente Single-GPU-Hintergrund-Warteschlange (läuft unabhängig vom Browser)."""
    while True:
        job = db.one("SELECT * FROM video_jobs WHERE status='queued' ORDER BY priority ASC, created_at ASC LIMIT 1")
        if not job:
            resources.set_active_task()
            _wakeup.clear()
            await _wakeup.wait()
            continue

        jid = job["id"]
        _cancel_ids.discard(jid)
        if not db.execute(
            "UPDATE video_jobs SET status='running', progress=2, message='Wird gestartet …', started_at=? WHERE id=? AND status='queued'",
            (storage.now(), jid),
        ):
            continue
        if job.get("scene_id"):
            db.execute("UPDATE video_scenes SET status='running', updated_at=? WHERE id=?", (storage.now(), job["scene_id"]))

        resources.set_active_task(model_id=job.get("model_id") or job["job_type"], job_id=jid, title=job["title"], progress=2.0)
        try:
            res = await asyncio.to_thread(_execute_job_sync, job)
            db.execute(
                "UPDATE video_jobs SET status='done', progress=100, message='Fertig', result_json=?, vram_peak_mb=?, duration_sec=?, finished_at=? WHERE id=?",
                (json.dumps(res), float(res.get("vram_peak_mb") or 0.0), float(res.get("duration_sec") or 0.0), storage.now(), jid),
            )
        except Exception as exc:
            msg = str(exc) or type(exc).__name__
            status = "cancelled" if jid in _cancel_ids else "error"
            db.execute(
                "UPDATE video_jobs SET status=?, message=?, finished_at=? WHERE id=?",
                (status, msg[:400], storage.now(), jid),
            )
            if job.get("scene_id"):
                db.execute(
                    "UPDATE video_scenes SET status=?, error_msg=?, updated_at=? WHERE id=?",
                    ("draft" if status == "cancelled" else "error", msg[:300], storage.now(), job["scene_id"]),
                )
        finally:
            _cancel_ids.discard(jid)
            resources.set_active_task()
