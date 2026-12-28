"""FastAPI-Backend: Job-Queue, Bibliothek, Einstellungen."""
import asyncio
import ipaddress
import json
import logging
import os
import random
import re
import shutil
import subprocess
import sys
import tempfile
import uuid
import zipfile
from contextlib import asynccontextmanager
from datetime import datetime
from pathlib import Path

from fastapi import FastAPI, File, Form, Header, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from starlette.background import BackgroundTask

from . import accounts, artist_ai, auth, branding, covers, daw, db, external_api, gpu_dsp, intelligence, mediathek, news, sal_sso, sharing, studio_media, trailers, updater, video_studio
from .engines import DIT_MODELS, EngineError, extract_instrumental, make_engine
from .klang import hoehen_ausgleichen
from .messages import tr

log = logging.getLogger("uvicorn.error")

STATIC = db.ROOT / "static"
_wakeup = asyncio.Event()
_running: dict = {}   # laufender Auftrag: {"sid", "task", "engine"} – zum Abbrechen


def now() -> str:
    return datetime.now().isoformat(timespec="seconds")


# ---------------------------------------------------------------- Worker

class WachHalten:
    """Verhindert den Ruhezustand, solange Songs gerechnet werden (sonst bleibt die Berechnung
    nach 10-20 Minuten Inaktivität einfach stehen). Mac: caffeinate, Windows: SetThreadExecutionState."""
    def __init__(self):
        self._proc = None

    def an(self):
        try:
            if sys.platform == "darwin" and self._proc is None:
                self._proc = subprocess.Popen(["caffeinate", "-i", "-w", str(os.getpid())],
                                              stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            elif sys.platform == "win32":
                import ctypes
                ctypes.windll.kernel32.SetThreadExecutionState(0x80000000 | 0x00000001)   # ES_CONTINUOUS | ES_SYSTEM_REQUIRED
        except Exception:  # noqa: BLE001 – Wachhalten ist Komfort, kein Grund zum Abbruch
            pass

    def aus(self):
        try:
            if self._proc is not None:
                self._proc.terminate(); self._proc = None
            elif sys.platform == "win32":
                import ctypes
                ctypes.windll.kernel32.SetThreadExecutionState(0x80000000)   # ES_CONTINUOUS
        except Exception:  # noqa: BLE001
            pass


_wach = WachHalten()


async def _unload_ollama_vram() -> None:
    """Gibt vor der Musik-Synthese eventuell von Ollama belegten GPU-VRAM (RTX 3080 10 GB) sofort frei."""
    import httpx
    try:
        async with httpx.AsyncClient(timeout=3.0) as c:
            ps = await c.get("http://127.0.0.1:11434/api/ps")
            if ps.status_code != 200:
                return
            for m in (ps.json().get("models") or []):
                name = m.get("name") or m.get("model")
                if name:
                    await c.post("http://127.0.0.1:11434/api/generate", json={"model": name, "keep_alive": 0})
    except Exception:  # noqa: BLE001
        pass


async def worker():
    """Arbeitet die Queue strikt nacheinander ab (eine GPU, ein Job)."""
    while True:
        job = db.one("SELECT * FROM songs WHERE status='queued' ORDER BY created_at, id LIMIT 1")
        if not job:
            _wach.aus()
            _wakeup.clear()
            await _wakeup.wait()
            continue
        _wach.an()
        await _unload_ollama_vram()
        sid = job["id"]
        if not db.execute(
            "UPDATE songs SET status='running', message='0:00', started_at=? WHERE id=? AND status='queued'",
            (now(), sid),
        ):
            continue
        engine = make_engine(db.get_settings())

        async def progress(msg: str):
            db.execute("UPDATE songs SET message=? WHERE id=? AND status='running'", (msg, sid))

        try:
            params = json.loads(job["params"])
            gen = asyncio.create_task(engine.generate(params, progress))
            _running.update(sid=sid, task=gen, engine=engine)
            try:
                audio, ext, meta = await gen
            except asyncio.CancelledError:
                if not gen.cancelled() or asyncio.current_task().cancelling():
                    raise                   # die App selbst wird beendet
                await engine.cancel()       # vom Nutzer abgebrochen (Status steht schon auf "cancelled")
                continue
            finally:
                _running.clear()
            if ext == "wav" and db.get_settings().get("highs") == "on":
                audio = await asyncio.to_thread(hoehen_ausgleichen, audio)
            fname = f"{sid}.{ext}"
            (db.songs_dir() / fname).write_bytes(audio)
            if db.one("SELECT status FROM songs WHERE id=?", (sid,))["status"] == "running":
                db.execute(
                    "UPDATE songs SET status='done', message=NULL, file=?, engine=?, result_meta=?, finished_at=? WHERE id=?",
                    (fname, engine.name, json.dumps(meta), now(), sid),
                )
        except (EngineError, Exception) as e:  # noqa: BLE001 – Fehler landen sichtbar im UI
            text = str(e) or e.__class__.__name__
            if "ConnectError" in repr(e) or "connect" in text.lower():
                text = f"Modellserver nicht erreichbar ({db.get_settings()['server_url']}). Läuft ace-server?"
            db.execute("UPDATE songs SET status='error', message=?, finished_at=? WHERE id=?", (text, now(), sid))


@asynccontextmanager
async def lifespan(app: FastAPI):
    auth.init()
    auth.init_account_ids()
    sal_sso.init()
    db.init()
    accounts.init()
    external_api.init()
    sharing.init()
    studio_media.init()
    daw.init()
    mediathek.init()
    artist_ai.init()
    video_studio.init()
    intelligence.init()
    news.init()
    for old in db.DATA.glob("mg-*.zip"):   # Reste abgebrochener Downloads
        old.unlink(missing_ok=True)
    if sys.platform == "darwin":   # Symbole der Start-Dateien erneuern (Git/ZIP setzen sie zurück)
        subprocess.Popen(["bash", str(Path(__file__).resolve().parent.parent / "scripts" / "symbole.sh")],
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    task = asyncio.create_task(worker())
    video_studio.start_worker()
    _wakeup.set()
    yield
    task.cancel()
    video_studio.stop_worker()


app = FastAPI(title=branding.APP_NAME, lifespan=lifespan)


@app.get("/api/site/branding")
def site_branding():
    return branding.branding_payload()


@app.get("/api/site/local-ca.crt")
def download_local_ca():
    ca_path = db.DATA / "certs" / "SAL-AI-Local-CA.crt"
    if not ca_path.is_file():
        raise HTTPException(404, "Lokales CA-Zertifikat wurde noch nicht erstellt.")
    return FileResponse(ca_path, media_type="application/x-x509-ca-cert", filename="SAL-AI-Local-CA.crt")


@app.exception_handler(Exception)
async def unexpected_error(request, exc):
    """Unerwartete Fehler: ins Log schreiben und eine verständliche Meldung in der Sprache der Oberfläche liefern."""
    log.exception("Unerwarteter Fehler bei %s %s", request.method, request.url.path)
    return JSONResponse(status_code=500, content={"detail": tr(request.headers.get("x-lang", "en"), "unexpected", e=type(exc).__name__)})

app.include_router(updater.router)
app.include_router(auth.router)
app.include_router(sal_sso.router)
app.include_router(external_api.router)
app.include_router(covers.router)
app.include_router(accounts.router)
app.include_router(sharing.router)
app.include_router(trailers.router)
app.include_router(studio_media.router)
app.include_router(daw.router)
app.include_router(mediathek.router)
app.include_router(artist_ai.router)
app.include_router(video_studio.router)
app.include_router(intelligence.router)
app.include_router(news.router)


@app.middleware("http")
async def no_cache(request, call_next):
    """Oberfläche nie aus dem Browser-Cache laden, sonst sieht man alte Stände."""
    resp = await call_next(request)
    if request.url.path == "/" or request.url.path.startswith("/static/"):
        resp.headers["Cache-Control"] = "no-cache"
    return resp


PUBLIC_ASSETS = {"/static/style.css", "/static/sal-icon.png", "/static/favicon.svg", "/static/login.js", "/static/site.js", "/static/news.js"}
ADMIN_PATHS = {"/api/users", "/api/shutdown"}
ALLOWED_HOSTS = {
    "localhost", "127.0.0.1", "[::1]",
    "sal-ai-studio", "sal-ai-studio.local",
    "sal-ai", "sal-ai.local",
    "salai", "salai.local",
    "ai.sal-sys.de", "aistudio.sal-sys.de", "aistudio.sal-sys-de",
} | {
    host.strip().lower()
    for host in os.environ.get("MUSIC_ALLOWED_HOSTS", "").split(",")
    if host.strip()
}
HOST_HEADER = re.compile(r"(\[[0-9a-fA-F:.]+\]|[a-zA-Z0-9_.-]+)(?::[0-9]+)?")


def _host_allowed(host_name: str) -> bool:
    if "*" in ALLOWED_HOSTS:
        return True
    h = host_name.strip("[]").lower()
    if h in ALLOWED_HOSTS:
        return True
    try:
        ip = ipaddress.ip_address(h)
        return ip.is_loopback or ip.is_private
    except ValueError:
        return False


@app.middleware("http")
async def zugang(request, call_next):
    host = HOST_HEADER.fullmatch(request.headers.get("host", ""))
    if host is None or not _host_allowed(host[1]):
        return PlainTextResponse("Invalid host header", status_code=400)

    path = request.url.path
    method = request.method

    # Externe REST-API v1 (/api/v1/*) mit Bearer / X-API-Key (für andere SAL-Dienste, ohne Browser-Cookie/CSRF)
    if path.startswith("/api/v1/") and external_api.extract_api_token(request):
        api_user = external_api.authenticate_api_request(request)
        if api_user is None:
            return JSONResponse({"detail": "Ungültiger API-Schlüssel."}, status_code=401)
        request.state.user = api_user
        response = await call_next(request)
        response.headers["Cache-Control"] = "no-store"
        return response

    if method not in ("GET", "HEAD", "OPTIONS") and request.headers.get("x-music-request") != "1":
        return JSONResponse({"detail": "Ungültige Anfrage."}, status_code=403)
    if method in ("GET", "HEAD") and (sharing.PUBLIC_PATH.fullmatch(path) or daw.PUBLIC_ANALYSIS_PATH.fullmatch(path)):
        return await call_next(request)
    if method == "POST" and sharing.PUBLIC_POST_PATH.fullmatch(path):
        return await call_next(request)
    if path in PUBLIC_ASSETS or path.startswith("/api/site/") or (path in (auth.LOGIN_PAGE, "/sso/start", "/sso/callback") and method in ("GET", "HEAD")):
        return await call_next(request)

    if path == auth.LOGIN_API and method == "POST":
        response = await call_next(request)
    else:
        user = auth.current_user(request)
        if user is None:
            if path == "/" and method in ("GET", "HEAD"):
                return RedirectResponse(auth.LOGIN_PAGE, status_code=303, headers={"Cache-Control": "no-store"})
            return JSONResponse({"detail": "Bitte anmelden."}, status_code=401)
        if user["role"] != "admin" and (
            path in ADMIN_PATHS or path.startswith(("/api/update/", "/api/users/", "/api/admin/"))
            or (path == "/api/settings" and method != "GET")
        ):
            return JSONResponse({"detail": "Administratorrechte erforderlich."}, status_code=403)

        request.state.user = user
        response = await call_next(request)

    response.headers["Cache-Control"] = "no-store"
    return response


@app.get(auth.LOGIN_PAGE)
def login_page():
    return FileResponse(STATIC / "login.html", headers={"Cache-Control": "no-store"})


# ---------------------------------------------------------------- Modelle

class GenerateRequest(BaseModel):
    prompt: str = ""               # Idee / Beschreibung für den Song
    style: str = ""                # Stilrichtung (Genre-Tags)
    caption: str = ""              # nur für ältere Songs: fertiger Text; sonst aus style + prompt gebaut
    lyrics: str = ""
    instrumental: bool = True
    keep_caption: bool = True      # True = Modell schreibt die Beschreibung nicht um
    title: str = ""
    duration: float = 0            # 0 = Modell entscheidet
    bpm: int = 0
    keyscale: str = ""
    timesignature: str = ""
    vocal_language: str = ""
    seed: int = -1                 # -1 = zufällig (wird trotzdem gespeichert)
    variants: int = Field(1, ge=1, le=50)
    inference_steps: int = 0
    lm_temperature: float | None = None
    group_id: str | None = None    # für "weitere Variante" einer bestehenden Gruppe
    folder_id: str | None = None   # Ordner der Bibliothek, in dem die neuen Songs landen
    use_artist_profile: bool = True
    use_voice_profile: bool = False
    style_profile_id: str = ""     # optionales zugewiesenes Stil-/Melodie-Profil
    dit: str = ""                  # optional pro Song: standard | xl | turbo
    lm_model: str = ""             # optional pro Song: acestep-5Hz-lm-*.gguf


class SongPatch(BaseModel):
    favorite: bool | None = None
    title: str | None = None
    folder_id: str | None = None   # None/"" = unsortiert (nur ausgewertet, wenn mitgeschickt)


class FolderIn(BaseModel):
    name: str


def letters(owner: str) -> dict:
    """Versionen derselben Songgruppe heißen V1, V2, V3 … über alle Ordner hinweg."""
    groups: dict = {}
    for r in db.query("SELECT id, group_id FROM songs WHERE owner=? ORDER BY created_at, id", (owner,)):
        groups.setdefault(r["group_id"], []).append(r["id"])
    return {sid: f"V{i + 1}" for ids in groups.values() for i, sid in enumerate(ids)}


def folder_where(folder: str) -> tuple[str, list]:
    """Filter der Bibliothek: "" = alle, "none" = unsortiert, sonst Ordner-ID."""
    if folder == "none":
        return " AND folder_id IS NULL", []
    if folder:
        return " AND folder_id=?", [folder]
    return "", []


SONG_COLUMNS = "songs.*, EXISTS(SELECT 1 FROM song_covers WHERE song_id=songs.id) AS has_cover"


def song_out(r: dict, letter: dict | None = None) -> dict:
    r.pop("owner", None)
    r["letter"] = (letter or {}).get(r["id"], "")
    r["params"] = json.loads(r["params"])
    r["params"].pop("parent_audio_codes", None)
    r["result_meta"] = json.loads(r["result_meta"]) if r["result_meta"] else None
    if isinstance(r["result_meta"], dict):
        r["result_meta"].pop("audio_codes", None)
    r["favorite"] = bool(r["favorite"])
    r["url"] = f"/api/songs/{r['id']}/audio" if r["file"] else None
    r["cover_url"] = f"/api/songs/{r['id']}/cover" if r.pop("has_cover") else None
    r["parent_song_id"] = r.get("parent_song_id") or None
    r["remix_mode"] = r.get("remix_mode") or None
    r["has_reference_beat"] = bool(r.get("reference_beat_path"))
    r["has_vocal_take"] = bool(r.get("vocal_take_path"))
    r.pop("reference_beat_path", None)
    r.pop("vocal_take_path", None)
    return r


# ---------------------------------------------------------------- API

@app.post("/api/generate")
async def generate(req: GenerateRequest, request: Request, x_lang: str = Header("de")):
    owner = request.state.user["account_id"]
    known_group = req.group_id and db.one("SELECT id FROM songs WHERE group_id=? AND owner=?", (req.group_id, owner))
    group = req.group_id if known_group else uuid.uuid4().hex[:12]
    lyrics = "[Instrumental]" if req.instrumental else req.lyrics.strip()
    parts = [p.strip().strip(",") for p in (req.style, req.prompt) if p.strip()]
    caption = ", ".join(parts) if parts else req.caption.strip()
    if not caption:
        raise HTTPException(422, tr(x_lang, "no_prompt"))
    base = req.model_dump(exclude={"variants", "group_id", "folder_id", "instrumental", "title", "keep_caption", "use_artist_profile", "use_voice_profile", "style_profile_id"})
    caption, base = artist_ai.apply_artist_and_voice_conditioning(
        owner,
        caption,
        base,
        use_artist_profile=req.use_artist_profile,
        use_voice_profile=req.use_voice_profile,
        is_instrumental=req.instrumental,
        style_profile_id=req.style_profile_id,
    )
    base["caption"] = caption
    base["use_cot_caption"] = not req.keep_caption
    base["lyrics"] = lyrics
    folder = req.folder_id if req.folder_id and db.one("SELECT id FROM folders WHERE id=? AND owner=?", (req.folder_id, owner)) else None
    ids = []
    for i in range(req.variants):
        # Erste Variante nimmt den festen Seed, weitere zählen hoch -> alles reproduzierbar
        seed = random.randint(0, 2**31 - 1) if req.seed < 0 else req.seed + i
        params = {**base, "seed": seed}
        sid = uuid.uuid4().hex[:12]
        db.execute(
            "INSERT INTO songs(id, group_id, created_at, status, title, caption, lyrics, seed, params, folder_id, owner) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?)",
            (sid, group, now(), "queued", req.title.strip() or None, caption, lyrics, seed, json.dumps(params), folder, owner),
        )
        ids.append(sid)
    _wakeup.set()
    return {"group_id": group, "ids": ids}


@app.get("/api/songs")
def list_songs(request: Request, q: str = "", favorites: bool = False, group: str = "", folder: str = ""):
    owner = request.state.user["account_id"]
    sql, args = f"SELECT {SONG_COLUMNS} FROM songs WHERE owner=?", [owner]
    if q:
        sql += " AND (caption LIKE ? OR lyrics LIKE ? OR title LIKE ?)"
        args += [f"%{q}%"] * 3
    if favorites:
        sql += " AND favorite=1"
    if group:
        sql += " AND group_id=?"
        args.append(group)
    fw, fa = folder_where(folder)
    sql += fw + " ORDER BY created_at DESC, id DESC LIMIT 500"
    lt = letters(owner)
    return [song_out(r, lt) for r in db.query(sql, tuple(args + fa))]


@app.get("/api/songs/{sid}")
def get_song(sid: str, request: Request):
    owner = request.state.user["account_id"]
    r = db.one(f"SELECT {SONG_COLUMNS} FROM songs WHERE id=? AND owner=?", (sid, owner))
    if not r:
        raise HTTPException(404)
    return song_out(r)


@app.patch("/api/songs/{sid}")
def patch_song(sid: str, p: SongPatch, request: Request):
    owner = request.state.user["account_id"]
    get_song(sid, request)
    if p.favorite is not None:
        db.execute("UPDATE songs SET favorite=? WHERE id=? AND owner=?", (int(p.favorite), sid, owner))
    if p.title is not None:
        db.execute("UPDATE songs SET title=? WHERE id=? AND owner=?", (p.title.strip() or None, sid, owner))
    if "folder_id" in p.model_fields_set:
        if p.folder_id and not db.one("SELECT id FROM folders WHERE id=? AND owner=?", (p.folder_id, owner)):
            raise HTTPException(404)
        db.execute("UPDATE songs SET folder_id=? WHERE id=? AND owner=?", (p.folder_id or None, sid, owner))
    return get_song(sid, request)


@app.post("/api/songs/{sid}/remix")
async def create_remix(
    sid: str,
    request: Request,
    title: str = Form(""),
    lyrics: str = Form(""),
    prompt: str = Form(""),
    style: str = Form(""),
    vocal_language: str = Form("de"),
    remix_mode: str = Form("same_beat_new_lyrics"),
    extract_beat: bool = Form(True),
    vocal_take: UploadFile | None = File(None),
    x_lang: str = Header("de"),
):
    """Erstellt einen neuen Remix auf Basis desselben Beats (ohne den Original-Track zu überschreiben)."""
    owner = request.state.user["account_id"]
    parent = db.one("SELECT * FROM songs WHERE id=? AND owner=?", (sid, owner))
    if not parent:
        raise HTTPException(404)
    if parent["status"] != "done" or not parent["file"]:
        raise HTTPException(409, "Ein Remix kann erst aus einem fertigen Song erstellt werden.")
    parent_audio = db.songs_dir() / parent["file"]
    if not parent_audio.is_file():
        raise HTTPException(404, "Die Audiodatei des Original-Songs wurde nicht gefunden.")

    mode = remix_mode if remix_mode in ("same_beat_new_lyrics", "ai_vocal_over_original_beat", "vocal_take_over_beat") else "ai_vocal_over_original_beat"
    parent_params = json.loads(parent["params"]) if parent["params"] else {}
    parent_meta = json.loads(parent["result_meta"]) if parent["result_meta"] else {}

    new_sid = uuid.uuid4().hex[:12]
    remixes_dir = db.remixes_dir()

    # Referenz-Beat / Instrumental bestimmen oder extrahieren (Original bleibt unberührt)
    had_vocals = (parent.get("lyrics") or "").strip() != "[Instrumental]"
    beat_ext = parent_audio.suffix or ".wav"
    beat_dst = remixes_dir / f"{new_sid}_beat{'.wav' if (extract_beat and had_vocals) else beat_ext}"
    if parent.get("reference_beat_path") and Path(parent["reference_beat_path"]).is_file():
        beat_path = Path(parent["reference_beat_path"])
        beat_method = "reused_parent_beat"
    elif extract_beat:
        beat_path, beat_method = await asyncio.to_thread(extract_instrumental, parent_audio, beat_dst, had_vocals)
    else:
        shutil.copy2(parent_audio, beat_dst)
        beat_path, beat_method = beat_dst, "copied_original"

    # Optionaler Vocal-Take
    vocal_path_str = None
    if vocal_take and vocal_take.filename:
        data = await vocal_take.read()
        if len(data) > 60 * 1024 * 1024:
            raise HTTPException(413, tr(x_lang, "too_big"))
        if data:
            vext = Path(vocal_take.filename).suffix.lower()
            if vext not in (".wav", ".mp3", ".flac", ".m4a", ".ogg"):
                raise HTTPException(415, tr(x_lang, "audio_only"))
            vpath = remixes_dir / f"{new_sid}_vocal{vext}"
            vpath.write_bytes(data)
            vocal_path_str = str(vpath)

    if mode == "vocal_take_over_beat" and not vocal_path_str:
        raise HTTPException(422, "Für den Modus 'Eigener Vocal-Take über Beat' bitte eine Vocal-Audiodatei hochladen.")

    # Kontext des Originals bewahren: Original-Stil/Caption beibehalten und ggf. um Remix-Wunsch ergänzen
    orig_caption = (parent.get("caption") or "").strip()
    clean_style = style.strip() or parent_params.get("style") or ""
    clean_prompt = prompt.strip() or parent_params.get("prompt") or ""
    parts = [p.strip().strip(",") for p in (orig_caption, clean_style, clean_prompt) if p.strip()]
    # Doppelte Bestandteile vermeiden
    dedup_parts: list[str] = []
    seen_low: set[str] = set()
    for p in parts:
        pl = p.lower()
        if pl not in seen_low:
            seen_low.add(pl)
            dedup_parts.append(p)
    caption = ", ".join(dedup_parts) if dedup_parts else "Remix"
    clean_lyrics = lyrics.strip()
    clean_title = title.strip() or f"{parent.get('title') or caption[:40]} (Remix)"

    seed = int(parent.get("seed") if parent.get("seed") is not None else random.randint(0, 2**31 - 1))
    params = {
        **parent_params,
        "style": clean_style,
        "prompt": clean_prompt,
        "caption": caption,
        "lyrics": clean_lyrics,
        "vocal_language": vocal_language.strip() or parent_params.get("vocal_language") or "de",
        "bpm": int(parent_meta.get("bpm") or parent_params.get("bpm") or 0),
        "keyscale": parent_meta.get("keyscale") or parent_params.get("keyscale") or "",
        "timesignature": str(parent_meta.get("timesignature") or parent_params.get("timesignature") or ""),
        "duration": float(parent_meta.get("duration") or parent_params.get("duration") or 0),
        "seed": seed,
        "parent_song_id": sid,
        "parent_audio_codes": parent_meta.get("audio_codes") or "",
        "remix_mode": mode,
        "reference_beat_path": str(beat_path),
        "vocal_take_path": vocal_path_str,
        "beat_extraction": beat_method,
    }

    db.execute(
        "INSERT INTO songs(id, group_id, created_at, status, title, caption, lyrics, seed, params, folder_id, owner, "
        "parent_song_id, remix_mode, reference_beat_path, vocal_take_path) "
        "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (
            new_sid, parent["group_id"], now(), "queued", clean_title, caption, clean_lyrics, seed,
            json.dumps(params), parent.get("folder_id"), owner,
            sid, mode, str(beat_path), vocal_path_str,
        ),
    )
    _wakeup.set()
    row = db.one(f"SELECT {SONG_COLUMNS} FROM songs WHERE id=? AND owner=?", (new_sid, owner))
    return {**song_out(row, letters(owner)), "beat_extraction": beat_method}


@app.get("/api/songs/{sid}/remixes")
def list_remixes(sid: str, request: Request):
    owner = request.state.user["account_id"]
    get_song(sid, request)
    lt = letters(owner)
    rows = db.query(
        f"SELECT {SONG_COLUMNS} FROM songs WHERE owner=? AND parent_song_id=? ORDER BY created_at DESC, id DESC",
        (owner, sid),
    )
    return [song_out(r, lt) for r in rows]


@app.post("/api/remix/upload")
async def create_remix_from_upload(
    request: Request,
    beat_file: UploadFile = File(...),
    title: str = Form(""),
    lyrics: str = Form(""),
    prompt: str = Form(""),
    style: str = Form(""),
    vocal_language: str = Form("de"),
    remix_mode: str = Form("same_beat_new_lyrics"),
    extract_beat: bool = Form(True),
    vocal_take: UploadFile | None = File(None),
    x_lang: str = Header("de"),
):
    """Startet einen Remix direkt aus einer hochgeladenen Beat-/Song-Datei."""
    owner = request.state.user["account_id"]
    raw_beat = await beat_file.read()
    if not raw_beat:
        raise HTTPException(400, "Die Beat-Datei ist leer.")
    if len(raw_beat) > 60 * 1024 * 1024:
        raise HTTPException(413, tr(x_lang, "too_big"))
    bext = Path(beat_file.filename or "beat.wav").suffix.lower()
    if bext not in (".wav", ".mp3", ".flac", ".m4a", ".ogg"):
        raise HTTPException(415, tr(x_lang, "audio_only"))

    mode = remix_mode if remix_mode in ("same_beat_new_lyrics", "ai_vocal_over_original_beat", "vocal_take_over_beat") else "ai_vocal_over_original_beat"
    new_sid = uuid.uuid4().hex[:12]
    remixes_dir = db.remixes_dir()
    raw_path = remixes_dir / f"{new_sid}_src{bext}"
    raw_path.write_bytes(raw_beat)

    if extract_beat:
        beat_dst = remixes_dir / f"{new_sid}_beat.wav"
        beat_path, beat_method = await asyncio.to_thread(extract_instrumental, raw_path, beat_dst, True)
    else:
        beat_path, beat_method = raw_path, "uploaded_beat"

    vocal_path_str = None
    if vocal_take and vocal_take.filename:
        vdata = await vocal_take.read()
        if len(vdata) > 60 * 1024 * 1024:
            raise HTTPException(413, tr(x_lang, "too_big"))
        if vdata:
            vext = Path(vocal_take.filename).suffix.lower()
            if vext not in (".wav", ".mp3", ".flac", ".m4a", ".ogg"):
                raise HTTPException(415, tr(x_lang, "audio_only"))
            vpath = remixes_dir / f"{new_sid}_vocal{vext}"
            vpath.write_bytes(vdata)
            vocal_path_str = str(vpath)

    if mode == "vocal_take_over_beat" and not vocal_path_str:
        raise HTTPException(422, "Für den Modus 'Eigener Vocal-Take über Beat' bitte eine Vocal-Audiodatei hochladen.")

    clean_style = style.strip()
    clean_prompt = prompt.strip()
    parts = [p.strip().strip(",") for p in (clean_style, clean_prompt) if p.strip()]
    base_name = Path(beat_file.filename or "Beat").stem
    caption = ", ".join(parts) if parts else f"Remix of {base_name}"
    clean_lyrics = lyrics.strip()
    clean_title = title.strip() or f"{base_name} (Remix)"
    seed = random.randint(0, 2**31 - 1)
    group = uuid.uuid4().hex[:12]

    params = {
        "style": clean_style,
        "prompt": clean_prompt,
        "caption": caption,
        "lyrics": clean_lyrics,
        "vocal_language": vocal_language.strip() or "de",
        "seed": seed,
        "remix_mode": mode,
        "reference_beat_path": str(beat_path),
        "vocal_take_path": vocal_path_str,
        "beat_extraction": beat_method,
    }
    db.execute(
        "INSERT INTO songs(id, group_id, created_at, status, title, caption, lyrics, seed, params, owner, "
        "remix_mode, reference_beat_path, vocal_take_path) "
        "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (
            new_sid, group, now(), "queued", clean_title, caption, clean_lyrics, seed,
            json.dumps(params), owner, mode, str(beat_path), vocal_path_str,
        ),
    )
    _wakeup.set()
    row = db.one(f"SELECT {SONG_COLUMNS} FROM songs WHERE id=? AND owner=?", (new_sid, owner))
    return {**song_out(row, letters(owner)), "beat_extraction": beat_method}


@app.post("/api/songs/{sid}/retry")
async def retry_song(sid: str, request: Request):
    owner = request.state.user["account_id"]
    get_song(sid, request)
    db.execute("UPDATE songs SET status='queued', message=NULL WHERE id=? AND owner=? AND status IN ('error','cancelled')", (sid, owner))
    _wakeup.set()
    return get_song(sid, request)


@app.delete("/api/songs/{sid}")
async def delete_song(sid: str, request: Request):
    owner = request.state.user["account_id"]
    r = db.one("SELECT * FROM songs WHERE id=? AND owner=?", (sid, owner))
    if not r:
        raise HTTPException(404)
    if r["status"] == "queued":
        db.execute("UPDATE songs SET status='cancelled' WHERE id=? AND owner=?", (sid, owner))
        return {"cancelled": True}
    if r["status"] == "running":
        db.execute("UPDATE songs SET status='cancelled', message=NULL, finished_at=? WHERE id=? AND owner=?", (now(), sid, owner))
        if _running.get("sid") == sid:
            _running["task"].cancel()
        return {"cancelled": True}
    if r["file"]:
        (db.songs_dir() / r["file"]).unlink(missing_ok=True)
    for old in (db.DATA / "export").glob(f"{sid}_*.mp3"):   # umgewandelte MP3-Kopien des Downloads
        old.unlink(missing_ok=True)
    db.execute("DELETE FROM songs WHERE id=? AND owner=?", (sid, owner))
    return {"deleted": True}


MP3_KBPS = 192


def _mp3_tool() -> Path | None:
    """Der MP3-Wandler der Engine (mp3-codec), wenn er mitgeliefert wurde."""
    b = db.ROOT / "engine" / "acestep.cpp" / "build"
    for p in (b / "mp3-codec", b / "mp3-codec.exe", b / "Release" / "mp3-codec.exe", b / "bin" / "mp3-codec.exe"):
        if p.is_file():
            return p
    return None


def _export_file(r: dict, lang: str = "de") -> Path:
    """Datei für den Download: das Original (WAV) oder, wenn unter Einstellungen MP3 gewählt ist, eine umgewandelte Kopie.
    Die Bibliothek behält immer das verlustfreie Original; die MP3 liegt nur als Zwischenspeicher in data/export."""
    src = db.songs_dir() / r["file"]
    if db.get_settings().get("export_format") != "mp3" or src.suffix.lower() == ".mp3":
        return src
    tool = _mp3_tool()
    if not tool:
        raise HTTPException(500, tr(lang, "mp3_failed"))
    cache = db.DATA / "export"
    cache.mkdir(exist_ok=True)
    out = cache / f"{r['id']}_{MP3_KBPS}.mp3"
    if out.is_file() and out.stat().st_mtime >= src.stat().st_mtime:
        return out
    part = cache / f"{r['id']}_{MP3_KBPS}.part.mp3"
    try:
        res = subprocess.run([str(tool), "-i", str(src), "-o", str(part), "-b", str(MP3_KBPS)],
                             capture_output=True, timeout=180)
    except (OSError, subprocess.TimeoutExpired) as e:
        log.warning("MP3-Wandler %s ließ sich nicht ausführen: %r", tool, e)   # z. B. Virenscanner oder fehlende Rechte
        part.unlink(missing_ok=True)
        raise HTTPException(500, tr(lang, "mp3_failed"))
    if res.returncode or not part.is_file() or part.stat().st_size < 1000:
        log.warning("MP3-Wandler %s: Rückgabewert %s, Ausgabe %s Byte, Quelle %s, Meldung: %s", tool, res.returncode,
                    part.stat().st_size if part.is_file() else "keine", src,
                    (res.stderr or b"").decode("utf-8", "replace").strip()[-400:])
        part.unlink(missing_ok=True)
        raise HTTPException(500, tr(lang, "mp3_failed"))
    part.replace(out)
    return out


@app.get("/api/songs/{sid}/audio")
def song_audio(sid: str, request: Request, download: bool = False, x_lang: str = Header("de")):
    r = db.one("SELECT * FROM songs WHERE id=? AND owner=?", (sid, request.state.user["account_id"]))
    if not r or not r["file"]:
        raise HTTPException(404)
    path = _export_file(r, x_lang) if download else db.songs_dir() / r["file"]
    name = None
    if download:
        base = r["title"] or r["caption"][:40]
        base = re.sub(r"[^\w\- ]+", "", base).strip().replace(" ", "_") or "song"
        name = f"{base}_{r['seed']}{path.suffix}"
    return FileResponse(path, filename=name)


# ---------------------------------------------------------------- Ordner

@app.get("/api/folders")
def list_folders(request: Request):
    owner = request.state.user["account_id"]
    counts = {r["folder_id"]: r["n"] for r in db.query("SELECT folder_id, COUNT(*) AS n FROM songs WHERE owner=? GROUP BY folder_id", (owner,))}
    folders = db.query("SELECT id, name FROM folders WHERE owner=? ORDER BY LOWER(name)", (owner,))
    known = {f["id"] for f in folders}
    for f in folders:
        f["count"] = counts.get(f["id"], 0)
    # Songs, deren Ordner es nicht mehr gibt, zählen als unsortiert
    return {"folders": folders, "all": sum(counts.values()), "none": sum(n for k, n in counts.items() if k not in known)}


@app.post("/api/folders")
def create_folder(f: FolderIn, request: Request, x_lang: str = Header("de")):
    name = f.name.strip()[:60]
    if not name:
        raise HTTPException(422, tr(x_lang, "no_name"))
    fid = uuid.uuid4().hex[:12]
    db.execute("INSERT INTO folders(id, name, created_at, owner) VALUES(?,?,?,?)", (fid, name, now(), request.state.user["account_id"]))
    return {"id": fid, "name": name}


@app.patch("/api/folders/{fid}")
def rename_folder(fid: str, f: FolderIn, request: Request, x_lang: str = Header("de")):
    name = f.name.strip()[:60]
    if not name:
        raise HTTPException(422, tr(x_lang, "no_name"))
    if not db.execute("UPDATE folders SET name=? WHERE id=? AND owner=?", (name, fid, request.state.user["account_id"])):
        raise HTTPException(404)
    return {"id": fid, "name": name}


@app.delete("/api/folders/{fid}")
def delete_folder(fid: str, request: Request):
    """Löscht nur den Ordner; seine Songs werden wieder unsortiert."""
    owner = request.state.user["account_id"]
    with db.transaction() as con:
        if not con.execute("DELETE FROM folders WHERE id=? AND owner=?", (fid, owner)).rowcount:
            raise HTTPException(404)
        con.execute("UPDATE songs SET folder_id=NULL WHERE folder_id=? AND owner=?", (fid, owner))
    return {"deleted": True}


@app.get("/api/download")
def download_zip(request: Request, folder: str = "", x_lang: str = Header("de")):
    """Alle fertigen Songs der Ansicht (alle / unsortiert / ein Ordner) als ZIP mit lesbaren Dateinamen."""
    owner = request.state.user["account_id"]
    fw, fa = folder_where(folder)
    rows = db.query("SELECT * FROM songs WHERE owner=? AND status='done' AND file IS NOT NULL" + fw + " ORDER BY created_at, id", (owner, *fa))
    rows = [r for r in rows if (db.songs_dir() / r["file"]).is_file()]
    if not rows:
        raise HTTPException(404, tr(x_lang, "no_done_songs"))
    clean = lambda s: re.sub(r"[^\w\- ]+", "", s).strip()   # noqa: E731
    f = db.one("SELECT name FROM folders WHERE id=? AND owner=?", (folder, owner)) if folder not in ("", "none") else None
    zip_name = clean(f["name"] if f else branding.APP_NAME) or branding.APP_NAME
    lt, used = letters(owner), set()
    tmp = tempfile.NamedTemporaryFile(prefix="mg-", suffix=".zip", dir=db.DATA, delete=False)
    with zipfile.ZipFile(tmp, "w", zipfile.ZIP_STORED) as z:   # WAV und MP3 lassen sich kaum packen -> nur bündeln
        for r in rows:
            path = _export_file(r, x_lang)
            base = " ".join(x for x in (clean(r["title"] or r["caption"][:40]) or "Song", lt.get(r["id"], "")) if x)
            name = f"{base}{path.suffix}"
            if name.lower() in used:
                name = f"{base} {r['seed']}{path.suffix}"
            used.add(name.lower())
            z.write(path, f"{zip_name}/{name}")
    tmp.close()
    return FileResponse(tmp.name, filename=f"{zip_name}.zip", media_type="application/zip",
                        background=BackgroundTask(Path(tmp.name).unlink, missing_ok=True))


@app.get("/api/queue")
def queue(request: Request):
    owner = request.state.user["account_id"]
    rows = db.query("SELECT id, status, message, caption FROM songs WHERE owner=? AND status IN ('queued','running') ORDER BY created_at, id", (owner,))
    files = []
    for row in db.query("SELECT file FROM songs WHERE owner=? AND file IS NOT NULL", (owner,)):
        try:
            files.append((db.songs_dir() / row["file"]).stat().st_size)
        except FileNotFoundError:
            continue
    return {"running": [r for r in rows if r["status"] == "running"], "queued": len([r for r in rows if r["status"] == "queued"]),
            "library": {"count": len(files), "bytes": sum(files)}}


@app.get("/api/settings")
def get_settings(request: Request):
    if request.state.user['role'] != 'admin':
        return {"export_format": db.get_settings()["export_format"], "cover_providers": covers.providers()}
    safe = {k: v for k, v in db.get_settings().items() if k not in covers.SENSITIVE_SETTINGS}
    return {**safe, "cover_providers": covers.providers(), "lm_device": db.lm_device(), "mp3_available": _mp3_tool() is not None, "songs_dir_default": str(db.SONGS_DIR),
            "dit_xl_available": (db.MODELS_DIR / DIT_MODELS["xl"]).is_file(),
            "db_info": db.db_info(), "gpu_dsp": gpu_dsp.gpu_dsp_status()}


@app.put("/api/settings")
def put_settings(values: dict, x_lang: str = Header("de")):
    for k in ("timeout_minutes", "poll_interval"):   # Zahlen prüfen: ein Textwert würde später jede Erzeugung abbrechen
        if k in values:
            try:
                values[k] = float(values[k])
                if not values[k] > 0:
                    raise ValueError
            except (TypeError, ValueError):
                raise HTTPException(422, tr(x_lang, "bad_number", field=k))
            if k == "timeout_minutes" and values[k].is_integer():
                values[k] = int(values[k])
    if "dit" in values:
        if values["dit"] not in DIT_MODELS:
            values["dit"] = "standard"
        if values["dit"] == "xl" and not (db.MODELS_DIR / DIT_MODELS["xl"]).is_file():
            raise HTTPException(400, tr(x_lang, "xl_missing"))
    if "highs" in values:
        values["highs"] = "on" if values["highs"] == "on" else "off"
    if "export_format" in values:
        values["export_format"] = "mp3" if values["export_format"] == "mp3" else "wav"
        if values["export_format"] == "mp3" and not _mp3_tool():
            raise HTTPException(400, tr(x_lang, "mp3_failed"))
    if "lm_device" in values:   # steht nicht in der Datenbank, sondern in data/engine.conf (gilt nach OFF und ON)
        dev = values.pop("lm_device")
        db.set_lm_device("cpu" if dev == "cpu" else "auto")
    if "songs_dir" in values:
        values["songs_dir"] = _move_songs(str(values["songs_dir"] or "").strip(), x_lang)
    return db.save_settings(values)


def _move_songs(new: str, lang: str) -> str:
    """Song-Ordner wechseln: prüfen, anlegen, vorhandene Songs hinüber verschieben. Gibt den zu speichernden Wert zurück."""
    old_dir = db.songs_dir()
    new_dir = Path(new).expanduser() if new else db.SONGS_DIR
    if new and not new_dir.is_absolute():
        raise HTTPException(400, tr(lang, "path_abs"))
    try:
        new_dir.mkdir(parents=True, exist_ok=True)
        probe = new_dir / ".schreibtest"
        probe.write_text("ok"); probe.unlink()
    except OSError as e:
        raise HTTPException(400, tr(lang, "folder_unusable", e=e.strerror or e)) from e
    if new_dir.resolve() != old_dir.resolve():
        busy = db.one("SELECT COUNT(*) AS n FROM songs WHERE status IN ('queued','running')")["n"]
        if busy:
            raise HTTPException(409, tr(lang, "busy"))
        for r in db.query("SELECT file FROM songs WHERE file IS NOT NULL"):
            src = old_dir / r["file"]
            if src.is_file() and not (new_dir / r["file"]).exists():
                try:
                    shutil.move(str(src), str(new_dir / r["file"]))
                except OSError as e:
                    raise HTTPException(400, tr(lang, "move_failed", f=r["file"], e=e)) from e
    return "" if new_dir.resolve() == db.SONGS_DIR.resolve() else str(new_dir)


@app.post("/api/analyze")
async def analyze(audio: UploadFile, x_lang: str = Header("de")):
    """Song hochladen -> Modell liefert Stil, Tempo, Tonart, Lyrics als Vorschlag fürs Formular."""
    if not (audio.content_type or "").startswith("audio/") and not audio.filename.lower().endswith((".wav", ".mp3", ".flac", ".m4a", ".ogg")):
        raise HTTPException(415, tr(x_lang, "audio_only"))
    data = await audio.read()
    if len(data) > 60 * 1024 * 1024:
        raise HTTPException(413, tr(x_lang, "too_big"))
    engine = make_engine(db.get_settings())
    try:
        result = await engine.analyze(data, audio.filename or "upload")
    except EngineError as e:
        raise HTTPException(502, str(e) or "Analyse fehlgeschlagen") from e
    return {
        "caption": result.get("caption", ""),
        "lyrics": result.get("lyrics", ""),
        "bpm": result.get("bpm") or 0,
        "keyscale": result.get("keyscale") or "",
        "timesignature": result.get("timesignature") or "",
        "vocal_language": result.get("vocal_language") or "",
        "duration": result.get("duration") or 0,
    }


@app.post("/api/shutdown")
async def shutdown(x_lang: str = Header()):   # Pflicht-Header: fremde Webseiten können ihn nicht mitschicken
    candidates = ("sal-ai-ctl.sh",)
    script = next((db.ROOT / c for c in candidates if (db.ROOT / c).is_file()), None)
    if script is None:
        raise HTTPException(404, tr(x_lang, "script_missing", name=candidates[0]))
    cmd = ["/bin/sh", "-c", 'sleep 0.5; exec bash "$0" stop', str(script)]
    flags = {"start_new_session": True}
    subprocess.Popen(cmd, cwd=db.ROOT, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, **flags)
    return {"ok": True}


@app.get("/api/health")
async def health():
    s = db.get_settings()
    try:
        return await make_engine(s).health()
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "error": str(e) or e.__class__.__name__}


# ---------------------------------------------------------------- Musik-Modell-Katalog & Downloader

HF_MUSIC_BASE = "https://huggingface.co/Serveurperso/ACE-Step-1.5-GGUF/resolve/666ac70204440867d8c01ba4b119cc79c95b370a"

MUSIC_MODEL_CATALOG = [
    {
        "id": "standard",
        "kind": "dit",
        "filename": "acestep-v15-sft-Q8_0.gguf",
        "name": "ACE-Step 1.5 Standard SFT (2B)",
        "size_mb": 2550,
        "recommended": True,
        "badge": "⭐ Empfohlen (RTX 3080)",
        "recommendation": "Beste Balance aus Klangqualität, Gesang & Stabilität auf 10 GB VRAM.",
    },
    {
        "id": "xl",
        "kind": "dit",
        "filename": "acestep-v15-xl-sft-Q8_0.gguf",
        "name": "ACE-Step 1.5 XL SFT (4B)",
        "size_mb": 5060,
        "recommended": False,
        "badge": "🏆 Beste Studio-Qualität",
        "recommendation": "Noch detailreichere Instrumente & klarerer Gesang – auf RTX 3080 im Split-Modus (LM auf CPU) nutzen!",
    },
    {
        "id": "turbo",
        "kind": "dit",
        "filename": "acestep-v15-turbo-Q8_0.gguf",
        "name": "ACE-Step 1.5 Turbo (2B · Schnell)",
        "size_mb": 2550,
        "recommended": False,
        "badge": "⚡ Schnell-Modus",
        "recommendation": "Sehr schnelle Entwürfe & Ideen-Tests (10–15 Schritte), etwas weniger Detailtiefe als SFT.",
    },
    {
        "id": "lm-0.6b",
        "kind": "lm",
        "filename": "acestep-5Hz-lm-0.6B-Q8_0.gguf",
        "name": "Song-Planer LM 0.6B",
        "size_mb": 710,
        "recommended": False,
        "badge": "⚡ Ultra-Sparsam",
        "recommendation": "Minimaler Speicherbedarf, ideal für sehr schnelle Tests.",
    },
    {
        "id": "lm-1.7b",
        "kind": "lm",
        "filename": "acestep-5Hz-lm-1.7B-Q8_0.gguf",
        "name": "Song-Planer LM 1.7B",
        "size_mb": 1980,
        "recommended": True,
        "badge": "⭐ Empfohlen (Allrounder)",
        "recommendation": "Starke Melodien, saubere Songstruktur & sehr stabil auf RTX 3080.",
    },
    {
        "id": "lm-4b",
        "kind": "lm",
        "filename": "acestep-5Hz-lm-4B-Q8_0.gguf",
        "name": "Song-Planer LM 4B",
        "size_mb": 4460,
        "recommended": False,
        "badge": "🏆 Beste Songstruktur",
        "recommendation": "Komplexere Arrangements & beste Text-Treue – im Split-Modus auf deinen 32 GB RAM laufen lassen!",
    },
]

_music_dl_state: dict[str, dict] = {}


@app.get("/api/music/models")
def list_music_models():
    s = db.get_settings()
    out = []
    for m in MUSIC_MODEL_CATALOG:
        fpath = db.MODELS_DIR / m["filename"]
        st = _music_dl_state.get(m["id"], {})
        out.append({
            **m,
            "installed": fpath.is_file() and fpath.stat().st_size > 10_000_000,
            "downloading": bool(st.get("running")),
            "progress": st.get("progress", ""),
            "error": st.get("error", ""),
        })
    return {
        "models": out,
        "active_dit": s.get("dit", "standard"),
        "active_lm": s.get("lm_model", ""),
        "lm_device": db.lm_device(),
    }


@app.post("/api/music/models/{model_id}/install")
async def install_music_model(model_id: str, request: Request):
    if request.state.user["role"] != "admin":
        raise HTTPException(403, "Nur Administratoren dürfen Musik-Modelle herunterladen.")
    spec = next((m for m in MUSIC_MODEL_CATALOG if m["id"] == model_id), None)
    if not spec:
        raise HTTPException(404, "Unbekanntes Musik-Modell.")
    cur = _music_dl_state.get(model_id, {})
    if cur.get("running"):
        return {"started": True, "progress": cur.get("progress", "Läuft bereits …")}

    db.MODELS_DIR.mkdir(parents=True, exist_ok=True)
    dst = db.MODELS_DIR / spec["filename"]
    if dst.is_file() and dst.stat().st_size > 10_000_000:
        return {"started": False, "installed": True, "progress": "Bereits installiert."}

    _music_dl_state[model_id] = {"running": True, "progress": f"Lade {spec['filename']} ({spec['size_mb']} MB) …", "error": ""}

    async def _dl():
        import httpx
        part = dst.with_suffix(dst.suffix + ".part")
        url = f"{HF_MUSIC_BASE}/{spec['filename']}"
        try:
            async with httpx.AsyncClient(timeout=None, follow_redirects=True) as c:
                async with c.stream("GET", url) as resp:
                    if resp.status_code >= 400:
                        raise RuntimeError(f"HTTP {resp.status_code} beim Laden von {spec['filename']}")
                    total = int(resp.headers.get("content-length") or 0)
                    done = 0
                    with part.open("wb") as f:
                        async for chunk in resp.aiter_bytes(1024 * 1024):
                            f.write(chunk)
                            done += len(chunk)
                            if total:
                                pct = int(done * 100 / total)
                                _music_dl_state[model_id]["progress"] = f"{pct} % ({done // (1024*1024)} / {total // (1024*1024)} MB)"
            part.replace(dst)
            _music_dl_state[model_id] = {"running": False, "progress": "Installiert!", "error": ""}
        except Exception as exc:  # noqa: BLE001
            part.unlink(missing_ok=True)
            _music_dl_state[model_id] = {"running": False, "progress": "", "error": str(exc)}

    asyncio.create_task(_dl())
    return {"started": True, "progress": _music_dl_state[model_id]["progress"]}


@app.get("/")
def index():
    return FileResponse(STATIC / "index.html")


app.mount("/static", StaticFiles(directory=STATIC), name="static")
