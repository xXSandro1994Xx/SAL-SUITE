"""SAL AI Intelligence Suite – FastAPI Router for KI Chat, Coding KI, Long-Term Memory & LLM Backends."""
from __future__ import annotations

import json
import uuid

from fastapi import APIRouter, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, StreamingResponse
from pydantic import BaseModel, Field

from .. import db
from . import ai_router, coding_projects, llm_engine, memory, storage

router = APIRouter()
router.include_router(coding_projects.router)


def _owner(request: Request) -> str:
    return request.state.user["account_id"]


def _is_admin(request: Request) -> bool:
    return request.state.user.get("role") == "admin"


# ---------------------------------------------------------------- LLM Backends & Settings


@router.get("/api/llm/status")
async def llm_status():
    return {
        "backends": await llm_engine.discover_backends(),
        "settings": storage.get_llm_settings(mask_secret=True),
    }


class LlmSettingsIn(BaseModel):
    provider: str | None = None
    ollama_url: str | None = None
    llamacpp_url: str | None = None
    openai_base_url: str | None = None
    openai_api_key: str | None = None
    default_chat_model: str | None = None
    default_coding_model: str | None = None
    default_vision_model: str | None = None
    context_size: int | None = Field(None, ge=1024, le=131072)
    gpu_layers: int | None = Field(None, ge=0, le=200)
    kv_cache_quant: str | None = None
    memory_enabled: bool | None = None
    auto_memory_extract: bool | None = None
    temperature: float | None = Field(None, ge=0.0, le=2.0)


@router.put("/api/llm/settings")
def update_llm_settings(req: LlmSettingsIn, request: Request):
    updates = {k: v for k, v in req.model_dump().items() if v is not None}
    return storage.save_llm_settings(updates)


class PullModelIn(BaseModel):
    model: str = Field(..., min_length=2, max_length=120)


@router.post("/api/llm/pull")
async def pull_llm_model(req: PullModelIn, request: Request):
    if not _is_admin(request):
        raise HTTPException(403, "Nur Administratoren dürfen lokale Sprachmodelle installieren.")
    try:
        return await llm_engine.pull_ollama_model(req.model.strip())
    except Exception as exc:
        raise HTTPException(502, str(exc)) from exc


@router.post("/api/llm/embedded/install")
def install_embedded_llm(req: PullModelIn, request: Request):
    if not _is_admin(request):
        raise HTTPException(403, "Nur Administratoren dürfen integrierte KI-Modelle installieren.")
    try:
        return llm_engine.start_embedded_install(req.model.strip())
    except Exception as exc:
        raise HTTPException(422, str(exc)) from exc


@router.delete("/api/llm/embedded/{model_id}")
def remove_embedded_llm(model_id: str, request: Request):
    if not _is_admin(request):
        raise HTTPException(403, "Nur Administratoren dürfen integrierte KI-Modelle entfernen.")
    return llm_engine.remove_embedded_model(model_id)


# ---------------------------------------------------------------- Long-Term Memory


class MemoryIn(BaseModel):
    content: str = Field(..., min_length=2, max_length=400)
    category: str = "general"
    importance: int = Field(7, ge=1, le=10)


@router.get("/api/memory")
def get_memories(request: Request, q: str = ""):
    return memory.list_memories(_owner(request), q)


@router.post("/api/memory", status_code=201)
def create_memory(req: MemoryIn, request: Request):
    return memory.add_memory(_owner(request), req.content, req.category, req.importance)


@router.delete("/api/memory/{mid}")
def remove_memory(mid: str, request: Request):
    return memory.delete_memory(_owner(request), mid)


# ---------------------------------------------------------------- Chat Folders & Conversations


class FolderIn(BaseModel):
    name: str = Field(..., min_length=1, max_length=60)


class ConvCreateIn(BaseModel):
    title: str = "Neuer Chat"
    mode: str = "chat"  # chat | coding
    folder_id: str | None = None
    model_id: str = "auto"


class ConvPatchIn(BaseModel):
    title: str | None = None
    folder_id: str | None = None
    model_id: str | None = None
    pinned: bool | None = None
    archived: bool | None = None


@router.get("/api/chat/folders")
def list_chat_folders(request: Request):
    return db.query("SELECT * FROM chat_folders WHERE owner=? ORDER BY LOWER(name)", (_owner(request),))


@router.post("/api/chat/folders", status_code=201)
def create_chat_folder(req: FolderIn, request: Request):
    fid = uuid.uuid4().hex[:12]
    db.execute(
        "INSERT INTO chat_folders(id, owner, name, created_at) VALUES(?,?,?,?)",
        (fid, _owner(request), req.name.strip()[:60], storage.now()),
    )
    return db.one("SELECT * FROM chat_folders WHERE id=?", (fid,))


@router.delete("/api/chat/folders/{fid}")
def delete_chat_folder(fid: str, request: Request):
    owner = _owner(request)
    db.execute("UPDATE chat_conversations SET folder_id=NULL WHERE folder_id=? AND owner=?", (fid, owner))
    db.execute("DELETE FROM chat_folders WHERE id=? AND owner=?", (fid, owner))
    return {"deleted": True}


@router.get("/api/chat/conversations")
def list_conversations(request: Request, mode: str = "chat", archived: bool = False, q: str = "", folder_id: str = ""):
    owner = _owner(request)
    sql = "SELECT * FROM chat_conversations WHERE owner=? AND mode=? AND archived=?"
    args: list = [owner, mode, 1 if archived else 0]
    if folder_id:
        sql += " AND folder_id=?"
        args.append(folder_id)
    if q.strip():
        sql += " AND (title LIKE ? OR id IN (SELECT conversation_id FROM chat_messages WHERE content LIKE ?))"
        args.extend([f"%{q.strip()}%", f"%{q.strip()}%"])
    sql += " ORDER BY pinned DESC, updated_at DESC LIMIT 120"
    return db.query(sql, tuple(args))


@router.post("/api/chat/conversations", status_code=201)
def create_conversation(req: ConvCreateIn, request: Request):
    cid = uuid.uuid4().hex[:14]
    ts = storage.now()
    mode = "coding" if req.mode == "coding" else "chat"
    db.execute(
        "INSERT INTO chat_conversations(id, owner, folder_id, title, mode, model_id, pinned, archived, created_at, updated_at) "
        "VALUES(?,?,?,?,?,?,?,?,?,?)",
        (cid, _owner(request), req.folder_id or None, req.title.strip()[:100] or "Neuer Chat", mode, req.model_id or "auto", 0, 0, ts, ts),
    )
    return db.one("SELECT * FROM chat_conversations WHERE id=?", (cid,))


@router.get("/api/chat/conversations/{cid}")
def get_conversation(cid: str, request: Request):
    owner = _owner(request)
    conv = db.one("SELECT * FROM chat_conversations WHERE id=? AND owner=?", (cid, owner))
    if not conv:
        raise HTTPException(404)
    msgs = db.query("SELECT * FROM chat_messages WHERE conversation_id=? ORDER BY created_at ASC, id ASC", (cid,))
    for m in msgs:
        m["attachments"] = json.loads(m["attachments_json"]) if m.get("attachments_json") else []
        m["media"] = json.loads(m["media_json"]) if m.get("media_json") else []
    return {**conv, "messages": msgs}


@router.patch("/api/chat/conversations/{cid}")
def patch_conversation(cid: str, req: ConvPatchIn, request: Request):
    owner = _owner(request)
    conv = db.one("SELECT * FROM chat_conversations WHERE id=? AND owner=?", (cid, owner))
    if not conv:
        raise HTTPException(404)
    db.execute(
        "UPDATE chat_conversations SET title=?, folder_id=?, model_id=?, pinned=?, archived=?, updated_at=? WHERE id=? AND owner=?",
        (
            req.title.strip()[:100] if req.title is not None else conv["title"],
            req.folder_id if "folder_id" in req.model_fields_set else conv["folder_id"],
            req.model_id if req.model_id is not None else conv["model_id"],
            int(req.pinned) if req.pinned is not None else conv["pinned"],
            int(req.archived) if req.archived is not None else conv["archived"],
            storage.now(),
            cid,
            owner,
        ),
    )
    return db.one("SELECT * FROM chat_conversations WHERE id=?", (cid,))


@router.delete("/api/chat/conversations/{cid}")
def delete_conversation(cid: str, request: Request):
    db.execute("DELETE FROM chat_conversations WHERE id=? AND owner=?", (cid, _owner(request)))
    return {"deleted": True}


# ---------------------------------------------------------------- Attachments & Generated Media


@router.post("/api/chat/attachments", status_code=201)
async def upload_chat_attachment(request: Request, file: UploadFile = File(...), conversation_id: str = Form("")):
    raw = await file.read()
    return storage.save_attachment(_owner(request), file.filename or "upload.bin", raw, conversation_id or None)


@router.get("/api/chat/attachments/{aid}")
def get_chat_attachment(aid: str, request: Request):
    row = db.one("SELECT * FROM chat_attachments WHERE id=? AND owner=?", (aid, _owner(request)))
    if not row:
        raise HTTPException(404)
    p = storage.safe_under(storage.chat_files_dir(), row["file"])
    if not p.is_file():
        raise HTTPException(404)
    return FileResponse(p, media_type=row["mime"], filename=row["filename"])


@router.get("/api/chat/media/{filename}")
def get_chat_media(filename: str, request: Request):
    p = storage.safe_under(storage.chat_media_dir(), filename)
    if not p.is_file():
        raise HTTPException(404)
    return FileResponse(p, media_type="image/png", headers={"Cache-Control": "no-store"})


# ---------------------------------------------------------------- Streaming Chat & Coding Completion


class ChatSendIn(BaseModel):
    content: str = Field(..., min_length=1, max_length=24000)
    attachment_ids: list[str] = Field(default_factory=list)
    model_id: str = "auto"
    regenerate: bool = False
    coding_project_id: str | None = None
    active_file: str = ""


@router.post("/api/chat/conversations/{cid}/stream")
async def stream_chat_message(cid: str, req: ChatSendIn, request: Request):
    owner = _owner(request)
    conv = db.one("SELECT * FROM chat_conversations WHERE id=? AND owner=?", (cid, owner))
    if not conv:
        raise HTTPException(404)

    # Anhänge auflösen
    atts: list[dict] = []
    for aid in req.attachment_ids[:6]:
        a = db.one("SELECT * FROM chat_attachments WHERE id=? AND owner=?", (aid, owner))
        if a:
            atts.append(a)

    att_summary = [
        {"id": a["id"], "filename": a["filename"], "kind": a["kind"], "mime": a["mime"], "url": f"/api/chat/attachments/{a['id']}"}
        for a in atts
    ]

    if not req.regenerate:
        uid = uuid.uuid4().hex[:14]
        db.execute(
            "INSERT INTO chat_messages(id, conversation_id, role, content, attachments_json, created_at) VALUES(?,?,?,?,?,?)",
            (uid, cid, "user", req.content.strip(), json.dumps(att_summary), storage.now()),
        )
        # Automatischer Titel beim ersten User-Prompt
        if conv["title"] in ("Neuer Chat", "Neuer Coding-Chat"):
            new_title = req.content.strip().splitlines()[0][:58]
            db.execute("UPDATE chat_conversations SET title=?, updated_at=? WHERE id=?", (new_title, storage.now(), cid))
        else:
            db.execute("UPDATE chat_conversations SET updated_at=? WHERE id=?", (storage.now(), cid))
        memory.maybe_extract_memory(owner, req.content, cid)

    route = ai_router.route_request(req.content, atts, conv["mode"], req.model_id or conv["model_id"])

    async def _event_stream():
        yield f"data: {json.dumps({'type': 'meta', 'route': route})}\n\n"
        try:
            # 1. Direkte multimodale Werkzeuge (Bildbearbeitung, Video, Transkription)
            tool_res = await ai_router.execute_tool_if_applicable(route, owner, req.content, atts)
            if tool_res is not None:
                text, media_list = tool_res
                aid = uuid.uuid4().hex[:14]
                db.execute(
                    "INSERT INTO chat_messages(id, conversation_id, role, content, model_used, tool_used, media_json, created_at) "
                    "VALUES(?,?,?,?,?,?,?,?)",
                    (aid, cid, "assistant", text, route["model"], route["label"], json.dumps(media_list), storage.now()),
                )
                yield f"data: {json.dumps({'type': 'delta', 'text': text})}\n\n"
                yield f"data: {json.dumps({'type': 'media', 'media': media_list})}\n\n"
                yield f"data: {json.dumps({'type': 'done', 'message_id': aid, 'model_used': route['model'], 'tool_used': route['label']})}\n\n"
                return

            # 2. LLM Streaming inkl. Langzeitgedächtnis + Dokumenten-Kontext
            mems = memory.retrieve_relevant_memories(owner, req.content, limit=6)
            sys_parts = [
                "Du bist SAL AI, ein präziser, hilfsbereiter lokaler KI-Assistent auf Deutsch (antworte in der Sprache des Nutzers)."
                if conv["mode"] != "coding"
                else "Du bist die SAL AI Coding KI – ein erfahrener Softwarearchitekt. Liefere sauberen, lauffähigen Code in Markdown-Codeblöcken und erkläre kurz und klar."
            ]
            if mems:
                sys_parts.append(
                    "Langzeitgedächtnis über den Benutzer (nutze es natürlich wenn relevant):\n"
                    + "\n".join(f"- [{m['category']}] {m['content']}" for m in mems)
                )
            if req.coding_project_id:
                pctx = coding_projects.build_project_context(req.coding_project_id, owner, req.active_file)
                if pctx:
                    sys_parts.append(pctx)

            history = db.query(
                "SELECT role, content FROM chat_messages WHERE conversation_id=? ORDER BY created_at DESC, id DESC LIMIT 18",
                (cid,),
            )
            history.reverse()
            llm_msgs = [{"role": "system", "content": "\n\n".join(sys_parts)}]
            for hm in history:
                llm_msgs.append({"role": hm["role"], "content": hm["content"]})

            # Extrahierte Dokument-Texte an die letzte User-Nachricht anhängen
            doc_texts = [f"\n\n--- Anhang: {a['filename']} ---\n{a['extracted_text']}" for a in atts if a.get("extracted_text")]
            if doc_texts and llm_msgs and llm_msgs[-1]["role"] == "user":
                llm_msgs[-1]["content"] += "".join(doc_texts)

            imgs_b64 = ai_router.load_image_attachments_b64(atts)
            model_label, token_gen = await llm_engine.stream_chat_completion(llm_msgs, route["model"], images_b64=imgs_b64)
            tool_label = route["label"] + (f" · Gedächtnis ({len(mems)})" if mems else "")

            acc = []
            async for chunk in token_gen:
                if await request.is_disconnected():
                    break
                acc.append(chunk)
                yield f"data: {json.dumps({'type': 'delta', 'text': chunk})}\n\n"

            full_text = "".join(acc).strip() or "(Keine Antwort vom Modell erhalten)"
            aid = uuid.uuid4().hex[:14]
            db.execute(
                "INSERT INTO chat_messages(id, conversation_id, role, content, model_used, tool_used, created_at) VALUES(?,?,?,?,?,?,?)",
                (aid, cid, "assistant", full_text, model_label, tool_label, storage.now()),
            )
            db.execute("UPDATE chat_conversations SET updated_at=? WHERE id=?", (storage.now(), cid))
            yield f"data: {json.dumps({'type': 'done', 'message_id': aid, 'model_used': model_label, 'tool_used': tool_label})}\n\n"
        except Exception as exc:
            yield f"data: {json.dumps({'type': 'error', 'detail': str(exc)})}\n\n"

    return StreamingResponse(_event_stream(), media_type="text/event-stream", headers={"Cache-Control": "no-cache"})


class IdeChatIn(BaseModel):
    messages: list[dict]
    model: str = "auto"


@router.post("/api/ide/chat")
async def ide_chat_stream(req: IdeChatIn, request: Request):
    """Direkter Streaming-Endpunkt für die Windows SAL AI Studio IDE (nutzt das integrierte Server-LLM auf der RTX 3080)."""
    async def _stream():
        try:
            cfg = storage.get_llm_settings(mask_secret=True)
            req_model = (req.model or "auto").strip()
            if req_model in ("", "auto"):
                req_model = cfg.get("default_coding_model") or cfg.get("default_chat_model") or "auto"
            model_label, token_gen = await llm_engine.stream_chat_completion(req.messages, req_model)
            yield f"data: {json.dumps({'type': 'meta', 'model': model_label})}\n\n"
            async for chunk in token_gen:
                if await request.is_disconnected():
                    break
                yield f"data: {json.dumps({'type': 'token', 'content': chunk})}\n\n"
            yield f"data: {json.dumps({'type': 'done'})}\n\n"
        except Exception as exc:
            yield f"data: {json.dumps({'type': 'token', 'content': f'⚠️ Server-LLM Fehler: {exc}'})}\n\n"
            yield f"data: {json.dumps({'type': 'done'})}\n\n"

    return StreamingResponse(_stream(), media_type="text/event-stream", headers={"Cache-Control": "no-cache"})
