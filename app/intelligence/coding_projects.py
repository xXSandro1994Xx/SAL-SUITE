"""SAL AI Coding KI – Project Folders, Safe ZIP Import/Export, Multi-File Upload & File Editor API."""
from __future__ import annotations

import io
import logging
import re
import shutil
import uuid
import zipfile
from pathlib import Path

from fastapi import APIRouter, HTTPException, Request, UploadFile
from fastapi.responses import Response
from pydantic import BaseModel, Field

from .. import db
from . import storage

log = logging.getLogger("sal-ai.intelligence.coding")
router = APIRouter()

MAX_ZIP_BYTES = 1024 * 1024 * 1024      # 1 GB pro ZIP-Archiv
MAX_ZIP_FILES = 20_000                  # bis zu 20.000 Dateien pro Projekt / ZIP
MAX_FILE_BYTES = 250 * 1024 * 1024      # 250 MB pro Einzeldatei
MAX_PREVIEW_BYTES = 5 * 1024 * 1024     # 5 MB für Text-Editor-Vorschau


def projects_root() -> Path:
    d = db.DATA / "intelligence" / "coding-projects"
    d.mkdir(parents=True, exist_ok=True)
    return d


def init() -> None:
    projects_root()
    with db.transaction() as con:
        con.executescript(
            """
            CREATE TABLE IF NOT EXISTS coding_projects (
                id              TEXT PRIMARY KEY,
                owner           TEXT NOT NULL,
                name            TEXT NOT NULL,
                conversation_id TEXT NOT NULL,
                created_at      TEXT NOT NULL,
                updated_at      TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_coding_proj_owner ON coding_projects(owner, updated_at);
            """
        )


def _owner(request: Request) -> str:
    return request.state.user["account_id"]


def _get_proj(pid: str, owner: str) -> dict:
    row = db.one("SELECT * FROM coding_projects WHERE id=? AND owner=?", (pid, owner))
    if not row:
        raise HTTPException(404, "Coding-Projekt nicht gefunden.")
    return row


def project_dir(pid: str) -> Path:
    d = projects_root() / pid
    d.mkdir(parents=True, exist_ok=True)
    return d


def safe_rel_path(base: Path, rel: str) -> Path:
    """Schutz vor Path Traversal & Zip-Slip innerhalb eines Coding-Projektordners."""
    norm = rel.replace("\\", "/").strip().lstrip("/")
    if not norm or ".." in norm.split("/"):
        raise HTTPException(400, "Ungültiger Dateipfad.")
    target = (base / norm).resolve()
    base_res = base.resolve()
    if not str(target).startswith(str(base_res)):
        raise HTTPException(403, "Pfadzugriff außerhalb des Projektordners verweigert.")
    return target


def list_project_files_data(pid: str) -> list[dict]:
    base = project_dir(pid)
    files = []
    for p in sorted(base.rglob("*")):
        if p.is_file():
            rel = p.relative_to(base).as_posix()
            files.append({"path": rel, "size": p.stat().st_size})
    return files[:MAX_ZIP_FILES]


def list_project_dirs_data(pid: str) -> list[str]:
    base = project_dir(pid)
    dirs = []
    for p in sorted(base.rglob("*")):
        if p.is_dir():
            rel = p.relative_to(base).as_posix()
            if rel and rel != ".":
                dirs.append(rel)
    return dirs[:MAX_ZIP_FILES]


def build_project_context(pid: str, owner: str, active_file: str = "") -> str:
    """Erstellt einen kompakten Projektkontext (Dateibaum + aktive Datei) für die Coding KI."""
    row = db.one("SELECT name FROM coding_projects WHERE id=? AND owner=?", (pid, owner))
    if not row:
        return ""
    base = project_dir(pid)
    files = list_project_files_data(pid)
    parts = [f"Projektordner: {row['name']} ({len(files)} Dateien)"]
    if files:
        parts.append("Dateien:\n" + "\n".join(f"- {f['path']} ({f['size']} B)" for f in files[:80]))
    if active_file:
        try:
            fp = safe_rel_path(base, active_file)
            if fp.is_file() and fp.stat().st_size <= 200_000:
                txt = fp.read_text(encoding="utf-8", errors="replace")[:12000]
                parts.append(f"\n--- Aktive Datei: {active_file} ---\n```\n{txt}\n```")
        except Exception:
            pass
    return "\n\n".join(parts)


class CodingProjectCreateIn(BaseModel):
    name: str = Field(..., min_length=1, max_length=80)


class CodingFileSaveIn(BaseModel):
    path: str = Field(..., min_length=1, max_length=320)
    content: str = Field("", max_length=5_000_000)


class CodingFolderCreateIn(BaseModel):
    path: str = Field(..., min_length=1, max_length=320)


@router.get("/api/coding/projects")
def list_coding_projects(request: Request):
    owner = _owner(request)
    rows = db.query("SELECT * FROM coding_projects WHERE owner=? ORDER BY updated_at DESC LIMIT 80", (owner,))
    out = []
    for r in rows:
        out.append({**r, "file_count": len(list_project_files_data(r["id"]))})
    return out


@router.post("/api/coding/projects", status_code=201)
def create_coding_project(req: CodingProjectCreateIn, request: Request):
    owner = _owner(request)
    pid = uuid.uuid4().hex[:14]
    cid = uuid.uuid4().hex[:14]
    ts = storage.now()
    name = re.sub(r"\s+", " ", req.name).strip()[:80]
    db.execute(
        "INSERT INTO chat_conversations(id, owner, folder_id, title, mode, model_id, pinned, archived, created_at, updated_at) "
        "VALUES(?,?,?,?,?,?,?,?,?,?)",
        (cid, owner, None, f"Projekt: {name}", "coding", "auto", 0, 0, ts, ts),
    )
    db.execute(
        "INSERT INTO coding_projects(id, owner, name, conversation_id, created_at, updated_at) VALUES(?,?,?,?,?,?)",
        (pid, owner, name, cid, ts, ts),
    )
    project_dir(pid)
    row = db.one("SELECT * FROM coding_projects WHERE id=?", (pid,))
    return {**row, "file_count": 0}


@router.delete("/api/coding/projects/{pid}")
def delete_coding_project(pid: str, request: Request):
    owner = _owner(request)
    row = _get_proj(pid, owner)
    db.execute("DELETE FROM coding_projects WHERE id=? AND owner=?", (pid, owner))
    db.execute("DELETE FROM chat_conversations WHERE id=? AND owner=?", (row["conversation_id"], owner))
    shutil.rmtree(project_dir(pid), ignore_errors=True)
    return {"deleted": True}


@router.get("/api/coding/projects/{pid}/files")
def get_project_files(pid: str, request: Request):
    _get_proj(pid, _owner(request))
    return {"files": list_project_files_data(pid), "dirs": list_project_dirs_data(pid)}


@router.post("/api/coding/projects/{pid}/folder", status_code=201)
def create_project_folder(pid: str, req: CodingFolderCreateIn, request: Request):
    owner = _owner(request)
    _get_proj(pid, owner)
    dp = safe_rel_path(project_dir(pid), req.path)
    dp.mkdir(parents=True, exist_ok=True)
    db.execute("UPDATE coding_projects SET updated_at=? WHERE id=? AND owner=?", (storage.now(), pid, owner))
    return {
        "created": True,
        "path": dp.relative_to(project_dir(pid).resolve()).as_posix(),
        "files": list_project_files_data(pid),
        "dirs": list_project_dirs_data(pid),
    }


@router.delete("/api/coding/projects/{pid}/folder")
def delete_project_folder(pid: str, path: str, request: Request):
    owner = _owner(request)
    _get_proj(pid, owner)
    base = project_dir(pid).resolve()
    dp = safe_rel_path(base, path)
    if dp == base:
        raise HTTPException(400, "Hauptordner kann nicht über diesen Endpunkt gelöscht werden.")
    if dp.is_dir():
        shutil.rmtree(dp, ignore_errors=True)
    db.execute("UPDATE coding_projects SET updated_at=? WHERE id=? AND owner=?", (storage.now(), pid, owner))
    return {"deleted": True, "files": list_project_files_data(pid), "dirs": list_project_dirs_data(pid)}


@router.get("/api/coding/projects/{pid}/file")
def read_project_file(pid: str, path: str, request: Request):
    _get_proj(pid, _owner(request))
    fp = safe_rel_path(project_dir(pid), path)
    if not fp.is_file():
        raise HTTPException(404, "Datei nicht gefunden.")
    if fp.stat().st_size > MAX_PREVIEW_BYTES:
        raise HTTPException(413, "Datei ist größer als 5 MB und kann nicht direkt im Text-Editor geöffnet werden.")
    return {"path": path, "content": fp.read_text(encoding="utf-8", errors="replace")}


@router.put("/api/coding/projects/{pid}/file")
def save_project_file(pid: str, req: CodingFileSaveIn, request: Request):
    owner = _owner(request)
    _get_proj(pid, owner)
    fp = safe_rel_path(project_dir(pid), req.path)
    fp.parent.mkdir(parents=True, exist_ok=True)
    fp.write_text(req.content, encoding="utf-8")
    db.execute("UPDATE coding_projects SET updated_at=? WHERE id=? AND owner=?", (storage.now(), pid, owner))
    return {"saved": True, "path": req.path, "files": list_project_files_data(pid), "dirs": list_project_dirs_data(pid)}


@router.delete("/api/coding/projects/{pid}/file")
def delete_project_file(pid: str, path: str, request: Request):
    owner = _owner(request)
    _get_proj(pid, owner)
    fp = safe_rel_path(project_dir(pid), path)
    if fp.is_file():
        fp.unlink(missing_ok=True)
    db.execute("UPDATE coding_projects SET updated_at=? WHERE id=? AND owner=?", (storage.now(), pid, owner))
    return {"deleted": True, "files": list_project_files_data(pid), "dirs": list_project_dirs_data(pid)}


@router.post("/api/coding/projects/{pid}/upload")
async def upload_project_files(pid: str, request: Request):
    """Lädt Dateien, komplette Ordnerstrukturen (über relative Pfade) oder ZIPs in den Projekt- oder Ziel-Unterordner hoch."""
    owner = _owner(request)
    _get_proj(pid, owner)
    form = await request.form(max_files=MAX_ZIP_FILES, max_fields=MAX_ZIP_FILES * 2)
    target_dir = str(form.get("target_dir") or "")
    raw_paths = [str(x) for x in form.getlist("paths")]
    raw_files = [x for x in form.getlist("files") if hasattr(x, "read")]
    if not raw_files:
        raise HTTPException(400, "Keine Dateien im Upload gefunden.")

    base = project_dir(pid)
    dest_root = safe_rel_path(base, target_dir) if target_dir.strip() else base
    dest_root.mkdir(parents=True, exist_ok=True)
    added = 0

    for idx, up in enumerate(raw_files):
        raw = await up.read()
        rel_in = (raw_paths[idx] if idx < len(raw_paths) and raw_paths[idx] else (getattr(up, "filename", None) or "file.txt"))
        rel_clean = rel_in.replace("\\", "/").strip().lstrip("/")
        if not rel_clean or ".." in rel_clean.split("/") or rel_clean.startswith("__MACOSX/"):
            continue
        fname = Path(rel_clean).name
        if fname.lower().endswith(".zip") and "/" not in rel_clean:
            if not raw:
                continue
            if len(raw) > MAX_ZIP_BYTES:
                raise HTTPException(413, "ZIP-Archiv überschreitet 1 GB.")
            try:
                with zipfile.ZipFile(io.BytesIO(raw)) as zf:
                    infos = zf.infolist()
                    file_infos = [i for i in infos if not i.is_dir()]
                    if len(file_infos) > MAX_ZIP_FILES:
                        raise HTTPException(422, f"ZIP enthält zu viele Dateien (max. {MAX_ZIP_FILES}).")
                    total_unpacked = 0
                    for info in infos:
                        rel = info.filename.replace("\\", "/").lstrip("/")
                        if not rel or rel.startswith("__MACOSX/") or ".." in rel.split("/"):
                            continue
                        if info.is_dir():
                            safe_rel_path(dest_root, rel.rstrip("/")).mkdir(parents=True, exist_ok=True)
                            continue
                        if info.file_size > MAX_FILE_BYTES:
                            continue
                        total_unpacked += info.file_size
                        if total_unpacked > MAX_ZIP_BYTES * 3:
                            raise HTTPException(413, "Entpackter ZIP-Inhalt überschreitet 3 GB.")
                        dst = safe_rel_path(dest_root, rel)
                        dst.parent.mkdir(parents=True, exist_ok=True)
                        dst.write_bytes(zf.read(info))
                        added += 1
            except zipfile.BadZipFile:
                raise HTTPException(415, f"Ungültiges ZIP-Archiv: {fname}")
        else:
            if len(raw) > MAX_FILE_BYTES:
                raise HTTPException(413, f"Datei '{rel_clean}' überschreitet 250 MB.")
            dst = safe_rel_path(dest_root, rel_clean)
            dst.parent.mkdir(parents=True, exist_ok=True)
            dst.write_bytes(raw)
            added += 1

    db.execute("UPDATE coding_projects SET updated_at=? WHERE id=? AND owner=?", (storage.now(), pid, owner))
    return {"added": added, "files": list_project_files_data(pid), "dirs": list_project_dirs_data(pid)}


@router.get("/api/coding/projects/{pid}/export-zip")
def export_project_zip(pid: str, request: Request):
    owner = _owner(request)
    row = _get_proj(pid, owner)
    base = project_dir(pid)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for p in sorted(base.rglob("*")):
            rel = p.relative_to(base).as_posix()
            if p.is_file():
                zf.write(p, rel)
            elif p.is_dir() and not any(p.iterdir()):
                zf.writestr(rel + "/", "")
    safe_name = re.sub(r"[^\w\- ]+", "", row["name"]).strip().replace(" ", "_") or "coding_project"
    return Response(
        content=buf.getvalue(),
        media_type="application/zip",
        headers={"Content-Disposition": f'attachment; filename="{safe_name}.zip"'},
    )
