"""SAL AI Intelligence Suite – Persistent storage for KI Chat, Coding KI, Attachments & Long-Term Memory."""
from __future__ import annotations

import csv
import io
import json
import logging
import re
import uuid
import xml.etree.ElementTree as ET
import zipfile
from datetime import datetime
from pathlib import Path

from fastapi import HTTPException

from .. import db

log = logging.getLogger("sal-ai.intelligence.storage")

IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".webp"}
DOC_EXTS = {".pdf", ".txt", ".md", ".docx", ".xlsx", ".csv", ".zip", ".json", ".py", ".js", ".ts", ".html", ".css", ".sql", ".sh", ".yaml", ".yml"}
AUDIO_EXTS = {".mp3", ".wav", ".flac", ".ogg", ".m4a"}
VIDEO_EXTS = {".mp4", ".webm", ".mov"}
ALLOWED_CHAT_EXTS = IMAGE_EXTS | DOC_EXTS | AUDIO_EXTS | VIDEO_EXTS
MAX_CHAT_UPLOAD_BYTES = 120 * 1024 * 1024

DEFAULT_LLM_SETTINGS = {
    "provider": "auto",                  # auto | ollama | llamacpp | openai_compat
    "ollama_url": "http://127.0.0.1:11434",
    "llamacpp_url": "http://127.0.0.1:8080",
    "openai_base_url": "",
    "openai_api_key": "",
    "default_chat_model": "qwen3:8b",
    "default_coding_model": "qwen2.5-coder:7b",
    "default_vision_model": "qwen2.5vl:7b",
    "context_size": 8192,
    "gpu_layers": 99,
    "kv_cache_quant": "q8_0",
    "memory_enabled": True,
    "auto_memory_extract": True,
    "temperature": 0.7,
}


def now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def chat_files_dir() -> Path:
    d = db.DATA / "intelligence" / "attachments"
    d.mkdir(parents=True, exist_ok=True)
    return d


def chat_media_dir() -> Path:
    d = db.DATA / "intelligence" / "media"
    d.mkdir(parents=True, exist_ok=True)
    return d


def safe_under(base: Path, filename: str) -> Path:
    clean = Path(filename).name
    if not clean or clean in (".", "..") or "/" in filename or "\\" in filename:
        raise HTTPException(400, "Ungültiger Dateiname.")
    res = (base / clean).resolve()
    if not str(res).startswith(str(base.resolve())):
        raise HTTPException(403, "Pfadzugriff verweigert.")
    return res


def init() -> None:
    chat_files_dir()
    chat_media_dir()
    with db.transaction() as con:
        con.executescript(
            """
            CREATE TABLE IF NOT EXISTS llm_settings (
                key   TEXT PRIMARY KEY,
                value TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS chat_folders (
                id         TEXT PRIMARY KEY,
                owner      TEXT NOT NULL,
                name       TEXT NOT NULL,
                created_at TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_chat_folders_owner ON chat_folders(owner, name);

            CREATE TABLE IF NOT EXISTS chat_conversations (
                id         TEXT PRIMARY KEY,
                owner      TEXT NOT NULL,
                folder_id  TEXT,
                title      TEXT NOT NULL,
                mode       TEXT NOT NULL DEFAULT 'chat', -- chat | coding
                model_id   TEXT NOT NULL DEFAULT 'auto',
                pinned     INTEGER NOT NULL DEFAULT 0,
                archived   INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_chat_conv_owner ON chat_conversations(owner, mode, archived, pinned, updated_at);

            CREATE TABLE IF NOT EXISTS chat_messages (
                id               TEXT PRIMARY KEY,
                conversation_id  TEXT NOT NULL REFERENCES chat_conversations(id) ON DELETE CASCADE,
                role             TEXT NOT NULL, -- user | assistant | system
                content          TEXT NOT NULL,
                model_used       TEXT DEFAULT '',
                tool_used        TEXT DEFAULT '',
                attachments_json TEXT,
                media_json       TEXT,
                created_at       TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_chat_msg_conv ON chat_messages(conversation_id, created_at);

            CREATE TABLE IF NOT EXISTS chat_attachments (
                id              TEXT PRIMARY KEY,
                owner           TEXT NOT NULL,
                conversation_id TEXT,
                filename        TEXT NOT NULL,
                mime            TEXT NOT NULL,
                kind            TEXT NOT NULL, -- image | document | audio | video
                file            TEXT NOT NULL,
                extracted_text  TEXT DEFAULT '',
                size_bytes      INTEGER NOT NULL DEFAULT 0,
                created_at      TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_chat_att_owner ON chat_attachments(owner, created_at);

            CREATE TABLE IF NOT EXISTS ai_memories (
                id                     TEXT PRIMARY KEY,
                owner                  TEXT NOT NULL,
                category               TEXT NOT NULL DEFAULT 'general',
                content                TEXT NOT NULL,
                source_conversation_id TEXT,
                importance             INTEGER NOT NULL DEFAULT 5,
                created_at             TEXT NOT NULL,
                updated_at             TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_ai_mem_owner ON ai_memories(owner, importance, updated_at);
            """
        )


def get_llm_settings(mask_secret: bool = False) -> dict:
    s = dict(DEFAULT_LLM_SETTINGS)
    for r in db.query("SELECT key, value FROM llm_settings"):
        if r["key"] in DEFAULT_LLM_SETTINGS:
            try:
                s[r["key"]] = json.loads(r["value"])
            except Exception:
                pass
    if mask_secret:
        s["has_openai_key"] = bool(s.get("openai_api_key"))
        s["openai_api_key"] = ""
    return s


def save_llm_settings(updates: dict) -> dict:
    for k, v in updates.items():
        if k not in DEFAULT_LLM_SETTINGS:
            continue
        if k == "openai_api_key" and v == "":
            continue
        db.execute(
            "INSERT INTO llm_settings(key, value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (k, json.dumps(v)),
        )
    return get_llm_settings(mask_secret=True)


def extract_document_text(path: Path, ext: str, limit: int = 16000) -> str:
    """Extrahiert Text aus TXT, CSV, DOCX, XLSX, ZIP und PDF (sicher, ohne Shell-Injection)."""
    try:
        if ext in (".txt", ".md", ".json", ".py", ".js", ".ts", ".html", ".css", ".sql", ".sh", ".yaml", ".yml"):
            return path.read_text(encoding="utf-8", errors="replace")[:limit]
        if ext == ".csv":
            rows = []
            with path.open("r", encoding="utf-8", errors="replace") as f:
                for i, row in enumerate(csv.reader(f)):
                    if i >= 150:
                        break
                    rows.append(" | ".join(row))
            return "\n".join(rows)[:limit]
        if ext == ".docx":
            with zipfile.ZipFile(path) as zf:
                xml_data = zf.read("word/document.xml")
            root = ET.fromstring(xml_data)
            texts = [el.text for el in root.iter() if el.tag.endswith("}t") and el.text]
            return " ".join(texts)[:limit]
        if ext == ".xlsx":
            with zipfile.ZipFile(path) as zf:
                shared: list[str] = []
                if "xl/sharedStrings.xml" in zf.namelist():
                    sr = ET.fromstring(zf.read("xl/sharedStrings.xml"))
                    for si in sr:
                        shared.append("".join(t.text or "" for t in si.iter() if t.tag.endswith("}t")))
                sheets = [n for n in zf.namelist() if n.startswith("xl/worksheets/sheet") and n.endswith(".xml")]
                lines = []
                for sh in sheets[:3]:
                    root = ET.fromstring(zf.read(sh))
                    for row in root.iter():
                        if not row.tag.endswith("}row"):
                            continue
                        vals = []
                        for c in row:
                            t = c.attrib.get("t")
                            v_el = next((ch for ch in c if ch.tag.endswith("}v")), None)
                            if v_el is not None and v_el.text is not None:
                                if t == "s" and v_el.text.isdigit() and int(v_el.text) < len(shared):
                                    vals.append(shared[int(v_el.text)])
                                else:
                                    vals.append(v_el.text)
                        if vals:
                            lines.append(" | ".join(vals))
                        if len(lines) >= 150:
                            break
                return "\n".join(lines)[:limit]
        if ext == ".zip":
            with zipfile.ZipFile(path) as zf:
                names = zf.namelist()[:80]
                return "ZIP-Inhalt:\n" + "\n".join(f"- {n}" for n in names)
        if ext == ".pdf":
            try:
                from pypdf import PdfReader  # type: ignore
                reader = PdfReader(str(path))
                return "\n".join((p.extract_text() or "") for p in reader.pages[:25])[:limit]
            except Exception:
                # Fallback: lesbare ASCII/UTF-8 Textfragmente
                raw = path.read_bytes()
                chunks = re.findall(rb"[A-Za-z0-9\xC0-\xFF ,.;:!?()\-]{16,}", raw)
                return b"\n".join(chunks[:200]).decode("latin-1", "replace")[:limit]
    except Exception as exc:
        log.info("Dokument-Textextraktion Hinweis (%s): %s", ext, exc)
    return ""


def save_attachment(owner: str, filename: str, raw: bytes, conversation_id: str | None = None) -> dict:
    if not raw:
        raise HTTPException(422, "Datei ist leer.")
    if len(raw) > MAX_CHAT_UPLOAD_BYTES:
        raise HTTPException(413, "Datei überschreitet 120 MB.")
    ext = Path(filename or "file.txt").suffix.lower()
    if ext not in ALLOWED_CHAT_EXTS:
        raise HTTPException(415, f"Dateityp '{ext}' wird im Chat nicht unterstützt.")

    if ext in IMAGE_EXTS:
        kind = "image"
        mime = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".webp": "image/webp"}[ext]
    elif ext in AUDIO_EXTS:
        kind = "audio"
        mime = {".mp3": "audio/mpeg", ".wav": "audio/wav", ".flac": "audio/flac", ".ogg": "audio/ogg", ".m4a": "audio/mp4"}[ext]
    elif ext in VIDEO_EXTS:
        kind = "video"
        mime = {".mp4": "video/mp4", ".webm": "video/webm", ".mov": "video/quicktime"}[ext]
    else:
        kind = "document"
        mime = "application/octet-stream"

    aid = uuid.uuid4().hex[:14]
    fname = f"{aid}{ext}"
    dst = chat_files_dir() / fname
    dst.write_bytes(raw)
    extracted = extract_document_text(dst, ext) if kind == "document" else ""
    ts = now()
    db.execute(
        """
        INSERT INTO chat_attachments(id, owner, conversation_id, filename, mime, kind, file, extracted_text, size_bytes, created_at)
        VALUES(?,?,?,?,?,?,?,?,?,?)
        """,
        (aid, owner, conversation_id, Path(filename).name[:120], mime, kind, fname, extracted, len(raw), ts),
    )
    return {
        "id": aid,
        "filename": Path(filename).name[:120],
        "mime": mime,
        "kind": kind,
        "size_bytes": len(raw),
        "has_text": bool(extracted),
        "url": f"/api/chat/attachments/{aid}",
    }
