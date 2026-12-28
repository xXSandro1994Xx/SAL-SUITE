"""Externe REST-API v1 (/api/v1/*) mit API-Schlüssel-Verwaltung für alle SAL-Dienste
(SAL Agency, SAL Music, SAL Video, SAL Chat, SAL Social & eigene Integrationen).
"""
from __future__ import annotations

import base64
import hashlib
import json
import random
import re
import secrets
import time
import uuid
from datetime import datetime

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse, Response, StreamingResponse
from pydantic import BaseModel, Field

from . import artist_ai, covers, db, gpu_dsp
from .engines import make_engine
from .intelligence import llm_engine
from .video_studio import models as video_models
from .video_studio import queue_worker as video_queue

router = APIRouter()


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def init() -> None:
    with db.transaction() as con:
        con.executescript(
            """
            CREATE TABLE IF NOT EXISTS api_keys (
                id           TEXT PRIMARY KEY,
                owner        TEXT NOT NULL,
                name         TEXT NOT NULL,
                key_prefix   TEXT NOT NULL,
                key_hash     TEXT UNIQUE NOT NULL,
                scopes       TEXT NOT NULL DEFAULT '*',
                created_at   TEXT NOT NULL,
                last_used_at TEXT
            );
            CREATE INDEX IF NOT EXISTS idx_api_keys_owner ON api_keys(owner, created_at);
            """
        )


def _hash_key(raw: str) -> str:
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def create_key_for_owner(owner: str, name: str, scopes: str = "*") -> dict:
    kid = uuid.uuid4().hex[:12]
    raw_key = f"sal_ai_{secrets.token_hex(20)}"
    prefix = raw_key[:15] + "…"
    clean_name = " ".join(name.split())[:80] or "Externer Dienst"
    clean_scopes = scopes.strip()[:120] or "*"
    ts = _now()
    db.execute(
        "INSERT INTO api_keys(id, owner, name, key_prefix, key_hash, scopes, created_at) VALUES(?,?,?,?,?,?,?)",
        (kid, owner, clean_name, prefix, _hash_key(raw_key), clean_scopes, ts),
    )
    return {
        "id": kid,
        "name": clean_name,
        "api_key": raw_key,
        "key_prefix": prefix,
        "scopes": clean_scopes,
        "created_at": ts,
    }


def extract_api_token(request: Request) -> str:
    auth_hdr = (request.headers.get("authorization") or "").strip()
    if auth_hdr.lower().startswith("bearer "):
        return auth_hdr[7:].strip()
    return (request.headers.get("x-api-key") or "").strip()


def authenticate_api_request(request: Request) -> dict | None:
    """Prüft Bearer / X-API-Key für externe /api/v1/* Aufrufe."""
    token = extract_api_token(request)
    if not token or not token.startswith("sal_ai_"):
        return None
    row = db.one(
        """
        SELECT api_keys.id AS key_id, api_keys.scopes, users.username, users.role, users.account_id
        FROM api_keys
        JOIN users ON users.account_id = api_keys.owner
        WHERE api_keys.key_hash = ?
        """,
        (_hash_key(token),),
    )
    if not row:
        return None
    db.execute("UPDATE api_keys SET last_used_at=? WHERE id=?", (_now(), row["key_id"]))
    return {
        "username": row["username"],
        "role": row["role"],
        "account_id": row["account_id"],
        "api_scopes": row["scopes"],
    }


def _require_scope(request: Request, scope: str) -> None:
    scopes_str = str(request.state.user.get("api_scopes") or "*")
    scopes = {s.strip().lower() for s in scopes_str.split(",") if s.strip()}
    if "*" not in scopes and scope.lower() not in scopes:
        raise HTTPException(403, f"API-Key hat keine Berechtigung für Scope '{scope}'.")


# ---------------------------------------------------------------- API-Key Verwaltung (SPA & CLI)

class CreateApiKeyIn(BaseModel):
    name: str = Field(..., min_length=1, max_length=80)
    scopes: str = Field("*", max_length=120)


@router.get("/api/v1/keys")
def list_api_keys(request: Request):
    owner = request.state.user["account_id"]
    rows = db.query(
        "SELECT id, name, key_prefix, scopes, created_at, last_used_at FROM api_keys WHERE owner=? ORDER BY created_at DESC",
        (owner,),
    )
    return {"keys": rows}


@router.post("/api/v1/keys", status_code=201)
def create_api_key(payload: CreateApiKeyIn, request: Request):
    owner = request.state.user["account_id"]
    return create_key_for_owner(owner, payload.name, payload.scopes)


@router.delete("/api/v1/keys/{key_id}")
def delete_api_key(key_id: str, request: Request):
    owner = request.state.user["account_id"]
    if not db.execute("DELETE FROM api_keys WHERE id=? AND owner=?", (key_id, owner)):
        raise HTTPException(404, "API-Key nicht gefunden.")
    return {"deleted": True}


# ---------------------------------------------------------------- System Health (alle KI-Dienste)

@router.get("/api/v1/health")
async def external_health():
    s = db.get_settings()
    music_ok = False
    try:
        h = await make_engine(s).health()
        music_ok = bool(h.get("ok"))
    except Exception:
        music_ok = False
    llm_info = await llm_engine.discover_backends()
    return {
        "ok": True,
        "service": "SAL AI Studio V2",
        "database": db.db_info(),
        "music_engine": {"ok": music_ok, "url": s["server_url"]},
        "image_providers": covers.providers(),
        "gpu_dsp": gpu_dsp.gpu_dsp_status(),
        "llm": llm_info,
    }


# ---------------------------------------------------------------- OpenAI-kompatible Chat/Text-KI API

class ChatMessageIn(BaseModel):
    role: str
    content: str


class ChatCompletionsIn(BaseModel):
    model: str = ""
    messages: list[ChatMessageIn]
    stream: bool = False
    temperature: float | None = None


@router.post("/api/v1/chat/completions")
async def external_chat_completions(req: ChatCompletionsIn, request: Request):
    _require_scope(request, "chat")
    msgs = [{"role": m.role, "content": m.content} for m in req.messages]
    model_used, iterator = await llm_engine.stream_chat_completion(msgs, req.model)
    cid = f"chatcmpl-{uuid.uuid4().hex[:16]}"
    created = int(time.time())

    if req.stream:
        async def _sse():
            async for tok in iterator:
                chunk = {
                    "id": cid,
                    "object": "chat.completion.chunk",
                    "created": created,
                    "model": model_used,
                    "choices": [{"index": 0, "delta": {"content": tok}, "finish_reason": None}],
                }
                yield f"data: {json.dumps(chunk, ensure_ascii=False)}\n\n"
            done_chunk = {
                "id": cid,
                "object": "chat.completion.chunk",
                "created": created,
                "model": model_used,
                "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}],
            }
            yield f"data: {json.dumps(done_chunk)}\n\ndata: [DONE]\n\n"

        return StreamingResponse(_sse(), media_type="text/event-stream", headers={"Cache-Control": "no-cache"})

    parts: list[str] = []
    async for tok in iterator:
        parts.append(tok)
    content = re.sub(r"<think>.*?</think>", "", "".join(parts), flags=re.DOTALL | re.IGNORECASE).strip()
    return {
        "id": cid,
        "object": "chat.completion",
        "created": created,
        "model": model_used,
        "choices": [
            {
                "index": 0,
                "message": {"role": "assistant", "content": content},
                "finish_reason": "stop",
            }
        ],
    }


# ---------------------------------------------------------------- Songtext-KI API

@router.post("/api/v1/lyrics/generate")
async def external_lyrics(req: artist_ai.LyricsGenRequest, request: Request):
    _require_scope(request, "lyrics")
    return await artist_ai.generate_lyrics(req, request)


# ---------------------------------------------------------------- Bild-KI API

class ExternalImageIn(BaseModel):
    prompt: str = Field(..., min_length=3, max_length=1500)
    provider: str = Field("native", pattern="^(native|local|openai)$")
    use_visual_style: bool = True
    use_person_identity: bool = True
    response_format: str = Field("b64_json", pattern="^(b64_json|png)$")
    title: str = Field("", max_length=120)


@router.post("/api/v1/images/generate")
async def external_image_generate(req: ExternalImageIn, request: Request):
    _require_scope(request, "image")
    owner = request.state.user["account_id"]
    prompt, refs = artist_ai.apply_visual_and_person_conditioning(
        owner,
        req.prompt.strip(),
        [],
        use_visual_style=req.use_visual_style,
        use_person_identity=req.use_person_identity,
    )
    png, used_fallback, warning = await covers.generate_image_bytes(
        req.provider,
        prompt,
        refs,
        label=f"api-v1:{req.title[:24] or 'img'}",
        allow_fallback=True,
        fallback_title=req.title or req.prompt[:40],
    )
    if req.response_format == "png":
        return Response(content=png, media_type="image/png")
    return {
        "b64_json": base64.b64encode(png).decode("ascii"),
        "mime_type": "image/png",
        "fallback_used": used_fallback,
        "warning": warning,
    }


# ---------------------------------------------------------------- Musik-KI API

class ExternalMusicIn(BaseModel):
    prompt: str = Field("", max_length=1200)
    style: str = Field("", max_length=500)
    lyrics: str = Field("", max_length=8000)
    instrumental: bool = False
    title: str = Field("", max_length=120)
    duration: float = Field(0, ge=0, le=600)
    bpm: int = Field(0, ge=0, le=240)
    keyscale: str = Field("", max_length=40)
    vocal_language: str = Field("de", max_length=16)
    variants: int = Field(1, ge=1, le=5)
    use_artist_profile: bool = True
    use_voice_profile: bool = False


@router.post("/api/v1/music/generate", status_code=202)
async def external_music_generate(req: ExternalMusicIn, request: Request):
    _require_scope(request, "music")
    from . import main as app_main

    owner = request.state.user["account_id"]
    parts = [p.strip().strip(",") for p in (req.style, req.prompt) if p.strip()]
    caption = ", ".join(parts)
    if not caption:
        raise HTTPException(422, "Bitte 'prompt' oder 'style' angeben.")
    lyrics = "[Instrumental]" if req.instrumental else req.lyrics.strip()
    base = {
        "prompt": req.prompt,
        "style": req.style,
        "caption": caption,
        "lyrics": lyrics,
        "duration": req.duration,
        "bpm": req.bpm,
        "keyscale": req.keyscale,
        "vocal_language": "" if req.instrumental else req.vocal_language,
        "use_cot_caption": False,
    }
    caption, base = artist_ai.apply_artist_and_voice_conditioning(
        owner, caption, base,
        use_artist_profile=req.use_artist_profile,
        use_voice_profile=req.use_voice_profile,
        is_instrumental=req.instrumental,
    )
    base["caption"] = caption
    gid = uuid.uuid4().hex[:12]
    ids = []
    for _ in range(req.variants):
        seed = random.randint(0, 2**31 - 1)
        sid = uuid.uuid4().hex[:12]
        params = {**base, "seed": seed}
        db.execute(
            "INSERT INTO songs(id, group_id, created_at, status, title, caption, lyrics, seed, params, owner) "
            "VALUES(?,?,?,?,?,?,?,?,?,?)",
            (sid, gid, _now(), "queued", req.title.strip() or None, caption, lyrics, seed, json.dumps(params), owner),
        )
        ids.append(sid)
    app_main._wakeup.set()
    return {
        "group_id": gid,
        "job_ids": ids,
        "status": "queued",
        "poll_url": f"/api/v1/music/jobs/{ids[0]}",
    }


@router.get("/api/v1/music/jobs/{song_id}")
def external_music_job_status(song_id: str, request: Request):
    _require_scope(request, "music")
    owner = request.state.user["account_id"]
    row = db.one("SELECT * FROM songs WHERE id=? AND owner=?", (song_id, owner))
    if not row:
        raise HTTPException(404, "Musik-Job nicht gefunden.")
    meta = json.loads(row["result_meta"]) if row.get("result_meta") else None
    if isinstance(meta, dict):
        meta.pop("audio_codes", None)
    return {
        "id": row["id"],
        "status": row["status"],
        "message": row.get("message"),
        "title": row.get("title"),
        "caption": row.get("caption"),
        "lyrics": row.get("lyrics"),
        "result_meta": meta,
        "audio_url": f"/api/v1/music/jobs/{row['id']}/audio" if row.get("file") else None,
        "created_at": row.get("created_at"),
        "finished_at": row.get("finished_at"),
    }


@router.get("/api/v1/music/jobs/{song_id}/audio")
def external_music_job_audio(song_id: str, request: Request):
    _require_scope(request, "music")
    owner = request.state.user["account_id"]
    row = db.one("SELECT file, title FROM songs WHERE id=? AND owner=?", (song_id, owner))
    if not row or not row.get("file"):
        raise HTTPException(404, "Audiodatei nicht verfügbar.")
    path = db.songs_dir() / row["file"]
    if not path.is_file():
        raise HTTPException(404, "Audiodatei nicht gefunden.")
    return FileResponse(path)


# ---------------------------------------------------------------- Video-KI API

class ExternalVideoIn(BaseModel):
    prompt: str = Field(..., min_length=3, max_length=1500)
    model_id: str = "wan21-t2v-1.3b"
    mode: str = "t2v"
    negative_prompt: str = ""
    width: int = 832
    height: int = 480
    fps: int = 16
    num_frames: int = 49
    steps: int = 24
    guidance_scale: float = 5.0
    seed: int = -1
    memory_profile: str = "low_vram"
    title: str = ""


@router.post("/api/v1/video/generate", status_code=202)
def external_video_generate(req: ExternalVideoIn, request: Request):
    _require_scope(request, "video")
    owner = request.state.user["account_id"]
    spec = video_models.get_model_spec(req.model_id)
    job = video_queue.enqueue_job(
        owner,
        req.mode,
        req.title.strip() or req.prompt.strip()[:60],
        {
            "model_id": req.model_id,
            "prompt": req.prompt.strip(),
            "negative_prompt": req.negative_prompt,
            "width": req.width,
            "height": req.height,
            "fps": req.fps,
            "num_frames": min(req.num_frames, int(spec.get("max_frames") or 81)),
            "steps": req.steps,
            "guidance_scale": req.guidance_scale,
            "seed": req.seed,
            "init_image_path": "",
        },
        model_id=req.model_id,
        memory_profile=req.memory_profile,
    )
    return {**job, "poll_url": f"/api/v1/video/jobs/{job['id']}"}


@router.get("/api/v1/video/jobs/{job_id}")
def external_video_job_status(job_id: str, request: Request):
    _require_scope(request, "video")
    owner = request.state.user["account_id"]
    row = db.one("SELECT * FROM video_jobs WHERE id=? AND owner=?", (job_id, owner))
    if not row:
        raise HTTPException(404, "Video-Job nicht gefunden.")
    return video_queue.job_out(row)
