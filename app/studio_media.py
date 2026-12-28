"""Store and serve private studio images and trailers, routed through the sequential image queue."""
from __future__ import annotations

import json
import re
import uuid
from datetime import datetime
from pathlib import Path

from fastapi import APIRouter, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel

from . import covers, db

router = APIRouter()
MEDIA_KINDS = {"image": ("png", "image/png"), "trailer": ("wav", "audio/wav")}


def now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def init() -> None:
    db.DATA.mkdir(exist_ok=True)
    db.studio_media_dir().mkdir(parents=True, exist_ok=True)
    with db.transaction() as con:
        con.executescript("""
            CREATE TABLE IF NOT EXISTS studio_media (
                id TEXT PRIMARY KEY,
                owner TEXT NOT NULL,
                kind TEXT NOT NULL,
                title TEXT NOT NULL,
                file TEXT NOT NULL,
                mime TEXT NOT NULL,
                created_at TEXT NOT NULL,
                folder_id TEXT,
                input_data TEXT
            );
            CREATE INDEX IF NOT EXISTS idx_studio_media_owner_kind
                ON studio_media(owner, kind, created_at);
            CREATE TABLE IF NOT EXISTS studio_folders (
                id TEXT PRIMARY KEY,
                owner TEXT NOT NULL,
                kind TEXT NOT NULL,
                name TEXT NOT NULL,
                created_at TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_studio_folders_owner_kind
                ON studio_folders(owner, kind, name);
        """)
        for col in ("folder_id", "input_data"):
            db.ensure_column("studio_media", col, "TEXT", con)


def _clean_title(title: str, fallback: str) -> str:
    return " ".join(title.split())[:120] or fallback


def _download_name(title: str, extension: str) -> str:
    base = re.sub(r"[^\w\- ]+", "", title).strip().replace(" ", "_") or "studio"
    return f"{base}.{extension}"


def save_item(
    owner: str,
    kind: str,
    title: str,
    data: bytes | Path,
    folder_id: str = "",
    input_data: dict | None = None,
) -> dict:
    raw = data.read_bytes() if isinstance(data, Path) else data
    extension, mime = MEDIA_KINDS[kind]
    item_id = uuid.uuid4().hex[:16]
    filename = f"{item_id}.{extension}"
    folder = (
        folder_id
        if folder_id and db.one("SELECT id FROM studio_folders WHERE id=? AND owner=? AND kind=?", (folder_id, owner, kind))
        else None
    )
    created_at = now()
    (db.studio_media_dir() / filename).write_bytes(raw)
    db.execute(
        "INSERT INTO studio_media(id, owner, kind, title, file, mime, created_at, folder_id, input_data) "
        "VALUES(?,?,?,?,?,?,?,?,?)",
        (item_id, owner, kind, _clean_title(title, kind), filename, mime, created_at, folder, json.dumps(input_data) if input_data else None),
    )
    return {
        "id": item_id,
        "kind": kind,
        "title": _clean_title(title, kind),
        "file": filename,
        "mime": mime,
        "created_at": created_at,
        "folder_id": folder,
        "url": f"/api/studio/media/{item_id}",
    }


save = save_item


def generation_response(item: dict, request: Request):
    if "application/json" in (request.headers.get("accept") or ""):
        return JSONResponse(item)
    path = db.studio_media_dir() / item["file"]
    ext = MEDIA_KINDS[item["kind"]][0]
    return FileResponse(path, media_type=item["mime"], filename=_download_name(item["title"], ext))


class StudioFolderIn(BaseModel):
    name: str


@router.get("/api/studio/folders")
def list_studio_folders(request: Request, kind: str = "image"):
    if kind not in MEDIA_KINDS:
        raise HTTPException(422, "Unbekannter Medientyp.")
    owner = request.state.user["account_id"]
    return db.query(
        "SELECT id, name FROM studio_folders WHERE owner=? AND kind=? ORDER BY LOWER(name)",
        (owner, kind),
    )


@router.post("/api/studio/folders")
def create_studio_folder(payload: StudioFolderIn, request: Request, kind: str = "image"):
    if kind not in MEDIA_KINDS:
        raise HTTPException(422, "Unbekannter Medientyp.")
    name = " ".join(payload.name.split())[:60]
    if not name:
        raise HTTPException(422, "Bitte einen Ordnernamen angeben.")
    fid = uuid.uuid4().hex[:12]
    db.execute(
        "INSERT INTO studio_folders(id, owner, kind, name, created_at) VALUES(?,?,?,?,?)",
        (fid, request.state.user["account_id"], kind, name, now()),
    )
    return {"id": fid, "name": name}


@router.get("/api/studio/media")
def list_media(request: Request, kind: str = "image", folder: str = ""):
    if kind not in MEDIA_KINDS:
        raise HTTPException(422, "Unbekannter Medientyp.")
    owner = request.state.user["account_id"]
    sql = "SELECT id, kind, title, created_at, folder_id FROM studio_media WHERE owner=? AND kind=?"
    args: list = [owner, kind]
    if folder == "none":
        sql += " AND folder_id IS NULL"
    elif folder:
        sql += " AND folder_id=?"
        args.append(folder)
    sql += " ORDER BY created_at DESC, id DESC LIMIT 200"
    rows = db.query(sql, tuple(args))
    for row in rows:
        row["url"] = f"/api/studio/media/{row['id']}"
    return rows


@router.get("/api/studio/media/{item_id}")
def get_media(item_id: str, request: Request, download: bool = False, details: bool = False):
    owner = request.state.user["account_id"]
    item = db.one("SELECT * FROM studio_media WHERE id=? AND owner=?", (item_id, owner))
    if not item:
        raise HTTPException(404)
    if details:
        return {
            "id": item["id"],
            "kind": item["kind"],
            "title": item["title"],
            "created_at": item["created_at"],
            "folder_id": item["folder_id"],
            "input_data": json.loads(item["input_data"]) if item["input_data"] else {},
        }
    path = db.studio_media_dir() / item["file"]
    if not path.is_file():
        raise HTTPException(404)
    ext = MEDIA_KINDS[item["kind"]][0]
    filename = _download_name(item["title"], ext) if download else None
    return FileResponse(path, media_type=item["mime"], filename=filename)


@router.delete("/api/studio/media/{item_id}")
def delete_media(item_id: str, request: Request):
    owner = request.state.user["account_id"]
    item = db.one("SELECT file FROM studio_media WHERE id=? AND owner=?", (item_id, owner))
    if not item:
        raise HTTPException(404)
    (db.studio_media_dir() / item["file"]).unlink(missing_ok=True)
    db.execute("DELETE FROM studio_media WHERE id=? AND owner=?", (item_id, owner))
    return {"deleted": True}


@router.post("/api/studio/images")
async def create_studio_image(
    request: Request,
    provider: str = Form("native"),
    description: str = Form(...),
    title: str = Form(""),
    folder_id: str = Form(""),
    img_format: str = Form("cover"),
    design_style: str = Form("ai_neon_script"),
    artist_name: str = Form(""),
    subtitle: str = Form(""),
    images: list[UploadFile] | None = File(None),
    use_visual_style: bool = Form(True),
    use_person_identity: bool = Form(True),
):
    desc = description.strip()
    if len(desc) < 3 or len(desc) > 1200:
        raise HTTPException(422, "Die Bildbeschreibung muss zwischen 3 und 1200 Zeichen lang sein.")
    uploaded = [u for u in (images or []) if u and u.filename]
    if len(uploaded) > 3:
        raise HTTPException(422, "Bitte höchstens drei Referenzbilder hochladen.")
    refs = [await covers.read_upload(upload) for upload in uploaded]

    fmt_key = img_format if img_format in covers.FORMAT_DIMENSIONS else "cover"
    width, height = covers.FORMAT_DIMENSIONS[fmt_key]
    style_key = design_style if design_style in covers.COVER_STYLE_PRESETS else "ai_neon_script"

    styled_prompt = desc
    extra_parts: list[str] = []
    if fmt_key == "banner":
        extra_parts.append(
            "Widescreen artist header banner (16:6 panoramic composition): expressive portrait on the left third, atmospheric twilight/bokeh backdrop on the right with integrated glowing typography."
        )
    elif fmt_key == "landscape":
        extra_parts.append("Widescreen 16:9 cinematic music thumbnail composition.")
    if style_key in covers.COVER_STYLE_PRESETS and style_key != "overlay_styled":
        extra_parts.append(covers.COVER_STYLE_PRESETS[style_key])
    if title.strip() and style_key != "overlay_styled":
        extra_parts.append(
            f"Integrate the exact title '{title.strip()}' directly into the artwork as glowing hand-lettered neon script typography matching the scene's light and colors."
        )
    if artist_name.strip():
        extra_parts.append(f"Include artist name '{artist_name.strip()}' in sleek modern lettering with a subtle glowing gradient underline.")
    if subtitle.strip():
        extra_parts.append(f"Include stylish release/tagline text '{subtitle.strip()}'.")
    if extra_parts:
        styled_prompt = f"{desc.rstrip('.')}. {' '.join(extra_parts)}"

    from . import artist_ai
    owner = request.state.user["account_id"]
    desc_enriched, refs = artist_ai.apply_visual_and_person_conditioning(
        owner, styled_prompt, refs,
        use_visual_style=use_visual_style,
        use_person_identity=use_person_identity,
    )
    if not refs:
        raise HTTPException(
            422,
            "Bitte mindestens ein Referenzbild hochladen oder im Profil unter 'Bild-KI Training' eigene Fotos / ChatGPT-Stilbilder hinterlegen.",
        )

    clean_title = _clean_title(title, desc[:50])
    png, used_fallback, warning = await covers.generate_image_bytes(
        provider,
        desc_enriched,
        refs,
        label=f"studio:{clean_title[:24]}",
        allow_fallback=True,
        fallback_title=clean_title,
        width=width,
        height=height,
    )
    if not used_fallback and title.strip() and style_key != "ai_neon_script":
        from . import cover_layout
        import asyncio
        png = await asyncio.to_thread(
            cover_layout.compose,
            png,
            title.strip()[:100],
            None,
            None,
            artist_name.strip()[:80],
            subtitle.strip()[:100],
            style_key,
        )

    owner = request.state.user["account_id"]
    item = save_item(
        owner,
        "image",
        clean_title,
        png,
        folder_id=folder_id,
        input_data={
            "title": clean_title,
            "description": desc,
            "provider": provider,
            "img_format": fmt_key,
            "design_style": style_key,
            "profile": covers.active_profile().name,
            "fallback_used": used_fallback,
        },
    )
    if warning:
        item["warning"] = warning
    item["fallback_used"] = used_fallback
    return JSONResponse(item)
