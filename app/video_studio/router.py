"""SAL AI Video Studio – Modular FastAPI Router (Projects, Scenes, Media, Models, Queue, Live SSE Monitor)."""
from __future__ import annotations

import asyncio
import json
import uuid
from pathlib import Path

from fastapi import APIRouter, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, StreamingResponse
from pydantic import BaseModel, Field

from .. import db
from . import models, queue_worker, renderer, resources, storage, storyboard

router = APIRouter()


def _owner(request: Request) -> str:
    return request.state.user["account_id"]


def _is_admin(request: Request) -> bool:
    return request.state.user.get("role") == "admin"


# ---------------------------------------------------------------- Resources & Settings


@router.get("/api/video/resources")
def get_resources():
    return {
        **resources.snapshot(),
        "encoders": renderer.detect_encoders(),
        "runtime": models.runtime_status(),
    }


@router.get("/api/video/resources/stream")
async def stream_resources(request: Request):
    """Live-Ressourcenmonitor per Server-Sent Events (GPU, VRAM, Temp, CPU, RAM, SSD, aktiver Job)."""
    async def _gen():
        while True:
            if await request.is_disconnected():
                break
            snap = resources.snapshot()
            yield f"data: {json.dumps(snap)}\n\n"
            await asyncio.sleep(2.0)

    return StreamingResponse(_gen(), media_type="text/event-stream", headers={"Cache-Control": "no-cache"})


class VideoSettingsIn(BaseModel):
    memory_profile: str | None = None
    ssd_offload_path: str | None = None
    vram_buffer_gb: float | None = Field(None, ge=0.2, le=8.0)
    max_vram_gb: float | None = Field(None, ge=2.0, le=96.0)
    max_ram_gb: float | None = Field(None, ge=4.0, le=512.0)
    max_ssd_offload_gb: float | None = Field(None, ge=5.0, le=2000.0)
    max_concurrent_gpu_jobs: int | None = Field(None, ge=1, le=4)
    allow_auto_oom_fallback: bool | None = None
    allow_auto_downscale: bool | None = None
    user_quota_gb: float | None = Field(None, ge=5.0, le=2000.0)
    default_encoder: str | None = None
    proxy_enabled: bool | None = None


@router.get("/api/video/settings")
def get_settings():
    return storage.get_video_settings()


@router.put("/api/video/settings")
def put_settings(req: VideoSettingsIn, request: Request):
    updates = {k: v for k, v in req.model_dump().items() if v is not None}
    return storage.save_video_settings(updates)


@router.post("/api/video/cleanup")
def cleanup_temp(request: Request):
    return storage.cleanup_temp_files()


# ---------------------------------------------------------------- Central AI Model Manager


@router.get("/api/video/models")
def get_models():
    return {"models": models.list_models(), "runtime": models.runtime_status()}


@router.post("/api/video/models/{model_id}/install")
def install_model(model_id: str, request: Request):
    if not _is_admin(request):
        raise HTTPException(403, "Nur Administratoren dürfen KI-Modelle herunterladen oder installieren.")
    return models.start_model_download(model_id)


@router.delete("/api/video/models/{model_id}")
def delete_model(model_id: str, request: Request):
    if not _is_admin(request):
        raise HTTPException(403, "Nur Administratoren dürfen KI-Modelle entfernen.")
    return models.remove_model(model_id)


@router.post("/api/video/models/{model_id}/test")
def test_model(model_id: str, request: Request):
    spec = models.get_model_spec(model_id)
    is_img = spec["category"] == "image"
    return queue_worker.enqueue_job(
        _owner(request),
        "image" if is_img else "model_test",
        f"Test: {spec['name']}",
        {
            "model_id": model_id,
            "prompt": "A cinematic golden sunset over calm ocean waves, gentle camera motion, crisp detail",
            "width": 512 if is_img else 640,
            "height": 512 if is_img else 384,
            "num_frames": 1 if is_img else 17,
            "fps": 16,
            "steps": 12,
            "guidance_scale": spec.get("default_guidance", 5.0),
        },
        model_id=model_id,
        priority=2,
        memory_profile=storage.get_video_settings().get("memory_profile", "auto"),
    )


# ---------------------------------------------------------------- Auto-Musikvideo direkt aus Song Generator


_BG_STYLE_PROMPTS = {
    "neon_stage": "vibrant neon concert stage, glowing laser beams, atmospheric fog, live audience bokeh, cinematic concert lighting",
    "city_night": "modern metropolitan skyline at night, colorful neon street reflections, warm bokeh city lights, cinematic music video look",
    "golden_sunset": "golden hour sunset beach and skyline, warm cinematic sun flare, dreamy soft clouds, music video cinematography",
    "studio_session": "high-end professional recording studio, warm tungsten key light, glowing studio console and microphone, shallow depth of field",
    "rainbow_pride": "colorful festival stage, vibrant rainbow lights, confetti particles, joyful sunlit energy, crisp cinematic music video",
}


@router.post("/api/songs/{sid}/auto-musicvideo")
async def create_auto_musicvideo_from_song(
    sid: str,
    request: Request,
    background_style: str = Form("neon_stage"),
    aspect_ratio: str = Form("16:9"),
    custom_prompt: str = Form(""),
    reference_image: UploadFile | None = File(None),
):
    """Erstellt direkt aus einem fertigen Generator-Song ein animiertes Musikvideo (Referenzbild singt + passender Hintergrund + Song-Audio)."""
    owner = _owner(request)
    is_adm = _is_admin(request)
    song = db.one("SELECT * FROM songs WHERE id=?", (sid,))
    if not song:
        raise HTTPException(404, "Song nicht gefunden.")
    if song["owner"] != owner and not is_adm:
        raise HTTPException(403, "Kein Zugriff auf diesen Song.")

    data_root = Path(__file__).resolve().parent.parent.parent / "data"
    audio_rel = (song.get("audio_path") or "").strip()
    audio_file = (data_root / "songs" / audio_rel) if audio_rel else None
    if not audio_file or not audio_file.is_file():
        audio_file = data_root / "songs" / f"{sid}.mp3"
        if not audio_file.is_file():
            audio_file = data_root / "songs" / f"{sid}.wav"
    if not audio_file or not audio_file.is_file():
        raise HTTPException(409, "Song-Audiodatei wurde noch nicht fertig generiert.")

    # Referenzbild bestimmen: 1) Upload, 2) Profil Bild-KI Personen-Foto, 3) Song-Cover, 4) Avatar
    ref_path: Path | None = None
    ref_source = "none"
    if reference_image and reference_image.filename:
        raw = await reference_image.read()
        if raw:
            ext = Path(reference_image.filename).suffix.lower() or ".png"
            if ext not in {".png", ".jpg", ".jpeg", ".webp"}:
                ext = ".png"
            dst = storage.media_dir() / f"mv_ref_{sid}_{uuid.uuid4().hex[:8]}{ext}"
            dst.write_bytes(raw)
            ref_path = dst
            ref_source = "upload"

    if not ref_path:
        try:
            vis = db.one(
                "SELECT filename FROM user_visual_refs WHERE account_id=? AND kind='person' ORDER BY created_at DESC LIMIT 1",
                (owner,),
            )
            if vis and vis.get("filename"):
                cand = data_root / "visual_refs" / vis["filename"]
                if cand.is_file():
                    ref_path = cand
                    ref_source = "profile_person_ref"
        except Exception:
            pass

    if not ref_path:
        cover_cand = data_root / "covers" / f"{sid}.png"
        if cover_cand.is_file():
            ref_path = cover_cand
            ref_source = "song_cover"

    if not ref_path:
        for ext in (".png", ".jpg", ".jpeg", ".webp"):
            av = data_root / "avatars" / f"{owner}{ext}"
            if av.is_file():
                ref_path = av
                ref_source = "profile_avatar"
                break

    # Passendes I2V / T2V Modell auswählen
    installed_models = [m for m in models.list_models() if m.get("installed")]
    chosen_model = None
    if ref_path:
        for m in installed_models:
            if m.get("category") in {"i2v", "image_to_video"} or "i2v" in m.get("id", "").lower():
                chosen_model = m["id"]
                break
    if not chosen_model and installed_models:
        for m in installed_models:
            if m.get("category") in {"t2v", "video", "i2v"}:
                chosen_model = m["id"]
                break
    if not chosen_model:
        chosen_model = "ltx2_i2v" if ref_path else "ltx2_t2v"

    ar_dims = {
        "16:9": (832, 480),
        "9:16": (480, 832),
        "1:1": (640, 640),
    }
    width, height = ar_dims.get(aspect_ratio, (832, 480))
    bg_desc = _BG_STYLE_PROMPTS.get(background_style, _BG_STYLE_PROMPTS["neon_stage"])
    title = (song.get("title") or "Musikvideo").strip()
    extra = (custom_prompt or "").strip()
    prompt = (
        f"Music video performance of the singer passionately singing '{title}' into a microphone, "
        f"expressive natural facial animation and lip movement synced to music, subtle upper body movement, "
        f"background seamlessly transformed into {bg_desc}, ultra-clean 4k music video cinematography"
        + (f", {extra}" if extra else "")
    )

    job = queue_worker.enqueue_job(
        owner,
        "i2v" if ref_path else "t2v",
        f"Musikvideo: {title}",
        {
            "song_id": sid,
            "model_id": chosen_model,
            "prompt": prompt,
            "negative_prompt": "blurry, distorted face, extra limbs, static freeze frame, watermark, text overlay",
            "image_path": str(ref_path) if ref_path else "",
            "audio_path": str(audio_file),
            "width": width,
            "height": height,
            "aspect_ratio": aspect_ratio,
            "num_frames": 81,
            "fps": 16,
            "steps": 24,
            "background_style": background_style,
            "ref_source": ref_source,
        },
        model_id=chosen_model,
        priority=1,
        memory_profile=storage.get_video_settings().get("memory_profile", "auto"),
    )
    return {
        "ok": True,
        "job": job,
        "model_id": chosen_model,
        "ref_source": ref_source,
        "message": f"Musikvideo-Job für „{title}“ gestartet (Referenz: {ref_source}, Modell: {chosen_model}).",
    }


# ---------------------------------------------------------------- Media Library (Secure Upload & Streaming)


@router.get("/api/video/media")
def list_media(request: Request, kind: str = ""):
    owner = _owner(request)
    if kind:
        rows = db.query("SELECT * FROM video_media WHERE owner=? AND kind=? ORDER BY created_at DESC LIMIT 200", (owner, kind))
    else:
        rows = db.query("SELECT * FROM video_media WHERE owner=? ORDER BY created_at DESC LIMIT 200", (owner,))
    used = storage.user_usage_bytes(owner)
    quota_gb = float(storage.get_video_settings().get("user_quota_gb") or storage.DEFAULT_QUOTA_GB)
    return {
        "items": [storage.media_out(r) for r in rows],
        "used_gb": round(used / (1024 ** 3), 2),
        "quota_gb": quota_gb,
    }


@router.post("/api/video/media/upload")
async def upload_media(request: Request, file: UploadFile = File(...), title: str = Form(""), project_id: str = Form("")):
    owner = _owner(request)
    raw = await file.read()
    if not raw:
        raise HTTPException(422, "Hochgeladene Datei ist leer.")
    if len(raw) > storage.MAX_UPLOAD_BYTES:
        raise HTTPException(413, "Datei überschreitet das Limit von 500 MB.")
    storage.check_quota(owner, len(raw))
    kind, ext, mime = storage.detect_media_kind(file.filename or "upload.bin", raw[:64])

    tmp = storage.temp_dir() / f"up_{uuid.uuid4().hex[:10]}{ext}"
    tmp.write_bytes(raw)
    try:
        item = await asyncio.to_thread(
            storage.register_media, owner, kind, title.strip() or Path(file.filename or "Medium").stem,
            tmp, mime, project_id=project_id or None,
        )
        return item
    finally:
        tmp.unlink(missing_ok=True)


@router.get("/api/video/media/{mid}/file")
@router.get("/api/video/media/{mid}/proxy")
def serve_media(mid: str, request: Request):
    owner = _owner(request)
    row = db.one("SELECT * FROM video_media WHERE id=? AND owner=?", (mid, owner))
    if not row:
        raise HTTPException(404)
    want_proxy = request.url.path.endswith("/proxy") and row.get("proxy_file")
    if want_proxy:
        p = storage.safe_resolve_under(storage.proxies_dir(), row["proxy_file"])
        if p.is_file():
            return FileResponse(p, media_type="video/mp4", headers={"Cache-Control": "no-store"})
    base = storage.renders_dir() if row["kind"] == "render" else storage.media_dir()
    p = storage.safe_resolve_under(base, row["file"])
    if not p.is_file():
        raise HTTPException(404)
    return FileResponse(p, media_type=row["mime"], headers={"Cache-Control": "no-store"})


@router.delete("/api/video/media/{mid}")
def delete_media(mid: str, request: Request):
    owner = _owner(request)
    row = db.one("SELECT * FROM video_media WHERE id=? AND owner=?", (mid, owner))
    if not row:
        raise HTTPException(404)
    base = storage.renders_dir() if row["kind"] == "render" else storage.media_dir()
    storage.safe_resolve_under(base, row["file"]).unlink(missing_ok=True)
    if row.get("proxy_file"):
        storage.safe_resolve_under(storage.proxies_dir(), row["proxy_file"]).unlink(missing_ok=True)
    db.execute("DELETE FROM video_media WHERE id=? AND owner=?", (mid, owner))
    return {"deleted": True}


# ---------------------------------------------------------------- Projects & Multi-Track Editor


class ProjectCreateIn(BaseModel):
    title: str = Field(..., min_length=1, max_length=120)
    aspect_ratio: str = "16:9"
    fps: int = 24


class ProjectTimelineIn(BaseModel):
    title: str | None = None
    aspect_ratio: str | None = None
    fps: int | None = None
    timeline: dict | None = None


@router.get("/api/video/projects")
def list_projects(request: Request):
    owner = _owner(request)
    rows = db.query("SELECT * FROM video_projects WHERE owner=? ORDER BY updated_at DESC LIMIT 80", (owner,))
    return [{**r, "timeline": json.loads(r["timeline_json"]) if r.get("timeline_json") else {}} for r in rows]


@router.post("/api/video/projects", status_code=201)
def create_project(req: ProjectCreateIn, request: Request):
    owner = _owner(request)
    pid = uuid.uuid4().hex[:14]
    ar_dims = {"16:9": (1280, 720), "9:16": (720, 1280), "1:1": (1024, 1024)}
    w, h = ar_dims.get(req.aspect_ratio, (1280, 720))
    timeline = {
        "tracks": [
            {"id": "v1", "type": "video", "name": "Video 1", "muted": False, "clips": []},
            {"id": "v2", "type": "image", "name": "Bild / Overlay", "muted": False, "clips": []},
            {"id": "t1", "type": "text", "name": "Text / Untertitel", "muted": False, "clips": []},
            {"id": "a1", "type": "audio", "name": "Audio 1", "muted": False, "volume": 1.0, "clips": []},
        ]
    }
    ts = storage.now()
    db.execute(
        "INSERT INTO video_projects(id, owner, title, kind, aspect_ratio, fps, width, height, timeline_json, created_at, updated_at) "
        "VALUES(?,?,?,?,?,?,?,?,?,?,?)",
        (pid, owner, req.title.strip()[:120], "editor", req.aspect_ratio, req.fps, w, h, json.dumps(timeline), ts, ts),
    )
    row = db.one("SELECT * FROM video_projects WHERE id=?", (pid,))
    return {**row, "timeline": timeline, "scenes": []}


@router.get("/api/video/projects/{pid}")
def get_project(pid: str, request: Request):
    owner = _owner(request)
    row = db.one("SELECT * FROM video_projects WHERE id=? AND owner=?", (pid, owner))
    if not row:
        raise HTTPException(404)
    scenes = db.query("SELECT * FROM video_scenes WHERE project_id=? AND owner=? ORDER BY idx ASC", (pid, owner))
    return {**row, "timeline": json.loads(row["timeline_json"]) if row.get("timeline_json") else {}, "scenes": scenes}


@router.put("/api/video/projects/{pid}")
def update_project(pid: str, req: ProjectTimelineIn, request: Request):
    owner = _owner(request)
    row = db.one("SELECT * FROM video_projects WHERE id=? AND owner=?", (pid, owner))
    if not row:
        raise HTTPException(404)
    title = req.title.strip()[:120] if req.title else row["title"]
    ar = req.aspect_ratio or row["aspect_ratio"]
    fps = int(req.fps or row["fps"])
    tl = json.dumps(req.timeline) if req.timeline is not None else row["timeline_json"]
    db.execute(
        "UPDATE video_projects SET title=?, aspect_ratio=?, fps=?, timeline_json=?, updated_at=? WHERE id=? AND owner=?",
        (title, ar, fps, tl, storage.now(), pid, owner),
    )
    return get_project(pid, request)


@router.delete("/api/video/projects/{pid}")
def delete_project(pid: str, request: Request):
    owner = _owner(request)
    db.execute("DELETE FROM video_projects WHERE id=? AND owner=?", (pid, owner))
    return {"deleted": True}


# ---------------------------------------------------------------- Music Video Storyboard & Scene Generation


class MusicVideoCreateIn(BaseModel):
    song_id: str
    title: str = ""
    style: str = "Cinematic"
    aspect_ratio: str = "16:9"
    character_desc: str = ""
    color_palette: str = ""
    reference_media: str | None = None
    model_id: str = "wan21-t2v-1.3b"
    scene_length_sec: float = Field(5.0, ge=3.5, le=7.0)


class ScenePatchIn(BaseModel):
    prompt: str | None = None
    negative_prompt: str | None = None
    camera_motion: str | None = None
    model_id: str | None = None
    seed: int | None = None
    lyrics_snippet: str | None = None


@router.get("/api/video/music-video/styles")
def music_video_styles():
    return list(storyboard.MUSIC_VIDEO_STYLES.keys())


@router.post("/api/video/music-video/storyboard", status_code=201)
def create_music_video_storyboard(req: MusicVideoCreateIn, request: Request):
    return storyboard.generate_music_video_storyboard(
        _owner(request),
        req.song_id,
        title=req.title,
        style=req.style,
        aspect_ratio=req.aspect_ratio,
        character_desc=req.character_desc,
        color_palette=req.color_palette,
        reference_media=req.reference_media,
        model_id=req.model_id,
        scene_length_sec=req.scene_length_sec,
    )


@router.patch("/api/video/scenes/{scene_id}")
def patch_scene(scene_id: str, req: ScenePatchIn, request: Request):
    owner = _owner(request)
    sc = db.one("SELECT * FROM video_scenes WHERE id=? AND owner=?", (scene_id, owner))
    if not sc:
        raise HTTPException(404)
    db.execute(
        "UPDATE video_scenes SET prompt=?, negative_prompt=?, camera_motion=?, model_id=?, seed=?, lyrics_snippet=?, updated_at=? WHERE id=?",
        (
            req.prompt if req.prompt is not None else sc["prompt"],
            req.negative_prompt if req.negative_prompt is not None else sc["negative_prompt"],
            req.camera_motion if req.camera_motion is not None else sc["camera_motion"],
            req.model_id if req.model_id is not None else sc["model_id"],
            req.seed if req.seed is not None else sc["seed"],
            req.lyrics_snippet if req.lyrics_snippet is not None else sc["lyrics_snippet"],
            storage.now(),
            scene_id,
        ),
    )
    return db.one("SELECT * FROM video_scenes WHERE id=?", (scene_id,))


@router.post("/api/video/scenes/{scene_id}/generate")
def generate_single_scene(scene_id: str, request: Request, memory_profile: str = "auto"):
    owner = _owner(request)
    sc = db.one("SELECT * FROM video_scenes WHERE id=? AND owner=?", (scene_id, owner))
    if not sc:
        raise HTTPException(404)
    proj = db.one("SELECT * FROM video_projects WHERE id=? AND owner=?", (sc["project_id"], owner))
    spec = models.get_model_spec(sc["model_id"])
    res_list = spec["resolutions"].get(proj["aspect_ratio"]) or [[832, 480]]
    w, h = res_list[0]
    dur = max(2.0, float(sc["end_sec"]) - float(sc["start_sec"]))
    fps = (spec.get("fps_options") or [16])[0]
    n_frames = min(int(spec.get("max_frames") or 81), max(17, int(round(dur * fps)) | 1))

    return queue_worker.enqueue_job(
        owner, "scene", f"Szene {sc['idx'] + 1} ({sc['section']}): {proj['title']}",
        {
            "model_id": sc["model_id"],
            "prompt": sc["prompt"],
            "negative_prompt": sc["negative_prompt"],
            "width": w,
            "height": h,
            "num_frames": n_frames,
            "fps": fps,
            "steps": spec.get("default_steps", 30),
            "guidance_scale": spec.get("default_guidance", 5.0),
            "seed": sc["seed"],
        },
        model_id=sc["model_id"], project_id=proj["id"], scene_id=sc["id"], memory_profile=memory_profile,
    )


@router.post("/api/video/projects/{pid}/generate-all-scenes")
def generate_all_pending_scenes(pid: str, request: Request, memory_profile: str = "auto"):
    """Reiht alle noch offenen Szenen als unabhängige Hintergrundaufträge ein (Wiederaufnahme an Szenengrenzen!)."""
    owner = _owner(request)
    proj = db.one("SELECT * FROM video_projects WHERE id=? AND owner=?", (pid, owner))
    if not proj:
        raise HTTPException(404)
    scenes = db.query(
        "SELECT id FROM video_scenes WHERE project_id=? AND owner=? AND status IN ('draft','error') ORDER BY idx ASC",
        (pid, owner),
    )
    jobs = [generate_single_scene(s["id"], request, memory_profile) for s in scenes]
    return {"queued": len(jobs), "jobs": jobs}


# ---------------------------------------------------------------- Direct Video / Image AI Generation & Post-Processing


class GenerateVideoIn(BaseModel):
    mode: str = "t2v"  # t2v | i2v | v2v | start_end | animate | extend
    model_id: str = "wan21-t2v-1.3b"
    prompt: str = Field(..., min_length=3, max_length=2000)
    negative_prompt: str = ""
    aspect_ratio: str = "16:9"
    width: int = 832
    height: int = 480
    fps: int = 16
    num_frames: int = 49
    steps: int = 30
    guidance_scale: float = 5.0
    seed: int = -1
    camera_motion: str = ""
    memory_profile: str = "auto"
    quality_profile: str = "balanced"
    init_media_id: str | None = None
    project_id: str | None = None
    title: str = ""


class GenerateImageIn(BaseModel):
    model_id: str = "sdxl-base"
    prompt: str = Field(..., min_length=3, max_length=2000)
    negative_prompt: str = ""
    width: int = 1024
    height: int = 1024
    steps: int = 28
    guidance_scale: float = 7.0
    seed: int = -1
    memory_profile: str = "auto"
    project_id: str | None = None
    title: str = ""


class RenderProjectIn(BaseModel):
    format: str = "mp4"
    codec: str = "auto"
    resolution: str = "720p"
    fps: int = 24
    title: str = ""


class PostProcessIn(BaseModel):
    media_id: str
    target_height: int | None = None   # 720 | 1080 | 1440 | 2160
    target_fps: int | None = None      # 30 | 60
    denoise: bool = False
    sharpen: bool = False


@router.post("/api/video/generate", status_code=201)
def submit_video_generation(req: GenerateVideoIn, request: Request):
    owner = _owner(request)
    spec = models.get_model_spec(req.model_id)
    if req.mode not in spec["modes"] and req.mode != "t2v":
        raise HTTPException(422, f"Modus '{req.mode}' wird von {spec['name']} nicht unterstützt.")
    full_prompt = f"{req.prompt.strip()}. Camera: {req.camera_motion.strip()}" if req.camera_motion.strip() else req.prompt.strip()
    init_path = ""
    if req.init_media_id:
        m = db.one("SELECT kind, file FROM video_media WHERE id=? AND owner=?", (req.init_media_id, owner))
        if m:
            base = storage.renders_dir() if m["kind"] == "render" else storage.media_dir()
            init_path = str(storage.safe_resolve_under(base, m["file"]))
    return queue_worker.enqueue_job(
        owner, req.mode, req.title.strip() or req.prompt.strip()[:60],
        {
            "model_id": req.model_id,
            "prompt": full_prompt,
            "negative_prompt": req.negative_prompt,
            "width": req.width,
            "height": req.height,
            "fps": req.fps,
            "num_frames": min(req.num_frames, int(spec.get("max_frames") or 81)),
            "steps": req.steps,
            "guidance_scale": req.guidance_scale,
            "seed": req.seed,
            "init_image_path": init_path,
        },
        model_id=req.model_id, project_id=req.project_id, memory_profile=req.memory_profile,
    )


@router.post("/api/video/generate-image", status_code=201)
def submit_image_generation(req: GenerateImageIn, request: Request):
    owner = _owner(request)
    models.get_model_spec(req.model_id)
    return queue_worker.enqueue_job(
        owner, "image", req.title.strip() or req.prompt.strip()[:60],
        {
            "model_id": req.model_id,
            "prompt": req.prompt.strip(),
            "negative_prompt": req.negative_prompt,
            "width": req.width,
            "height": req.height,
            "steps": req.steps,
            "guidance_scale": req.guidance_scale,
            "seed": req.seed,
        },
        model_id=req.model_id, project_id=req.project_id, memory_profile=req.memory_profile,
    )


@router.post("/api/video/projects/{pid}/render", status_code=201)
def submit_project_render(pid: str, req: RenderProjectIn, request: Request):
    owner = _owner(request)
    proj = db.one("SELECT title FROM video_projects WHERE id=? AND owner=?", (pid, owner))
    if not proj:
        raise HTTPException(404)
    return queue_worker.enqueue_job(
        owner, "render", req.title.strip() or f"Export: {proj['title']} ({req.resolution})",
        req.model_dump(), project_id=pid, priority=3,
    )


@router.post("/api/video/postprocess", status_code=201)
def submit_postprocess(req: PostProcessIn, request: Request):
    owner = _owner(request)
    m = db.one("SELECT title FROM video_media WHERE id=? AND owner=?", (req.media_id, owner))
    if not m:
        raise HTTPException(404)
    jtype = "upscale" if req.target_height else "interpolate"
    suffix = f"{req.target_height}p Upscale" if req.target_height else f"{req.target_fps} FPS"
    return queue_worker.enqueue_job(
        owner, jtype, f"{m['title']} ({suffix})", req.model_dump(), priority=4,
    )


# ---------------------------------------------------------------- Queue Management


@router.get("/api/video/jobs")
def list_jobs(request: Request):
    owner = _owner(request)
    if _is_admin(request):
        rows = db.query("SELECT * FROM video_jobs ORDER BY created_at DESC LIMIT 100")
    else:
        rows = db.query("SELECT * FROM video_jobs WHERE owner=? ORDER BY created_at DESC LIMIT 100", (owner,))
    return [queue_worker.job_out(r) for r in rows]


@router.post("/api/video/jobs/{jid}/cancel")
def cancel_video_job(jid: str, request: Request):
    return queue_worker.cancel_job(jid, _owner(request), _is_admin(request))


@router.post("/api/video/jobs/{jid}/retry")
def retry_video_job(jid: str, request: Request):
    return queue_worker.retry_job(jid, _owner(request), _is_admin(request))
