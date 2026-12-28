"""Create and mix locally spoken trailer introductions."""
import asyncio
import os
import shutil
import tempfile
import wave
from pathlib import Path
from typing import Literal

import httpx
from fastapi import APIRouter, Form, HTTPException, Request, UploadFile
from pydantic import BaseModel, Field

from . import covers, db, native_studio, studio_media

router = APIRouter()
MAX_MUSIC = 40 * 1024 * 1024
MAX_SCRIPT_LENGTH = 8000
_rendering = asyncio.Lock()


def tools() -> tuple[str | None, Path | None, str | None]:
    piper_bin = native_studio.binary("piper")
    piper = shutil.which(os.environ.get("MUSIC_PIPER_BIN") or (str(piper_bin) if piper_bin.is_file() else "piper"))
    model_path = os.environ.get("MUSIC_PIPER_MODEL", "").strip()
    model = Path(model_path).expanduser() if model_path else db.DATA / "studio-models/voices/de_DE-thorsten-medium.onnx"
    if not model.is_file() or not model.with_suffix(model.suffix + ".json").is_file():
        model = None
    ffmpeg = shutil.which("ffmpeg")
    manifest = native_studio.runtime_dir() / "ffmpeg-path"
    if not ffmpeg and manifest.is_file():
        ffmpeg = shutil.which(manifest.read_text(encoding="utf-8").strip())
    return piper, model, ffmpeg


@router.get("/api/studio")
def studio_settings():
    piper, model, ffmpeg = tools()
    return {
        "narration_ready": bool(piper and model and ffmpeg),
        "draft_ready": bool(covers.openai_key()),
        "image_providers": covers.providers(),
        "image_profile": covers.active_profile().name,
        "image_queue": covers.image_queue.status(),
    }


@router.get("/api/trailers/tracks")
def tracks(request: Request):
    return db.query(
        "SELECT id, COALESCE(NULLIF(title,''), substr(caption, 1, 90)) AS title "
        "FROM songs WHERE owner=? AND status='done' AND file IS NOT NULL ORDER BY created_at DESC LIMIT 500",
        (request.state.user["account_id"],),
    )


class Brief(BaseModel):
    brief: str = Field(min_length=3, max_length=1200)
    target_seconds: int = Field(60, ge=15, le=240)


@router.post("/api/trailers/draft")
async def draft(data: Brief):
    brief = data.brief.strip()
    if len(brief) < 3:
        raise HTTPException(422, "Bitte ein kurzes Briefing angeben.")
    key = covers.openai_key()
    if not key:
        raise HTTPException(503, "Für den Textentwurf ist ein OpenAI-Schlüssel erforderlich.")
    try:
        async with httpx.AsyncClient(timeout=45) as client:
            response = await client.post(
                "https://api.openai.com/v1/responses",
                headers={"Authorization": f"Bearer {key}"},
                json={
                    "model": "gpt-5-mini",
                    "instructions": (
                        "Entwirf einen kurzen, gut sprechbaren Sprechertext für Werbung oder einen Trailer. "
                        f"Verwende die Sprache des Briefings. Ziele auf ungefähr {data.target_seconds} Sekunden Sprechzeit. Nenne nur Fakten aus dem Briefing. "
                        "Antworte ausschließlich mit dem Sprechertext, ohne Regieanweisungen oder Überschriften."
                    ),
                    "input": brief,
                    "reasoning": {"effort": "minimal"},
                    "max_output_tokens": 900,
                    "store": False,
                },
            )
        output = response.raise_for_status().json()["output"]
        text = " ".join(
            part["text"] for item in output if item.get("type") == "message"
            for part in item.get("content", []) if part.get("type") == "output_text"
        ).strip()
        if not text:
            raise ValueError("Empty script")
    except (httpx.HTTPError, ValueError, KeyError, TypeError) as exc:
        raise HTTPException(502, "Der Textentwurf konnte nicht erstellt werden. Prüfe den OpenAI-Zugang.") from exc
    return {"text": text[:2000]}


def audio_format(header: bytes) -> str:
    if header[:4] in (b"RIFF", b"RF64") and header[8:12] == b"WAVE":
        return "wav"
    if header.startswith(b"fLaC"):
        return "flac"
    if header.startswith(b"ID3") or (len(header) >= 2 and header[0] == 0xff and header[1] & 0xe0 == 0xe0):
        return "mp3"
    raise HTTPException(415, "Bitte eine WAV-, MP3- oder FLAC-Datei auswählen.")


async def save_music(upload: UploadFile, path: Path) -> str:
    first_chunk = await upload.read(1024 * 1024)
    format_name = audio_format(first_chunk)
    total = len(first_chunk)
    with path.open("wb") as file:
        file.write(first_chunk)
        while chunk := await upload.read(1024 * 1024):
            total += len(chunk)
            if total > MAX_MUSIC:
                raise HTTPException(413, "Die Hintergrundmusik darf höchstens 40 MB groß sein.")
            file.write(chunk)
    return format_name


async def run_tool(args: list[str], error: str, text: str | None = None):
    try:
        proc = await asyncio.create_subprocess_exec(
            *args, stdin=asyncio.subprocess.PIPE if text is not None else asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL,
            env={**os.environ, "PYTHONIOENCODING": "utf-8"} if text is not None else None,
        )
    except OSError as exc:
        raise HTTPException(503, error) from exc
    try:
        await asyncio.wait_for(proc.communicate(text.encode("utf-8") if text is not None else None), timeout=150)
    except (TimeoutError, asyncio.CancelledError) as exc:
        if proc.returncode is None:
            proc.kill()
        await proc.wait()
        if isinstance(exc, asyncio.CancelledError):
            raise
        raise HTTPException(504, error) from exc
    if proc.returncode:
        raise HTTPException(422, error)


async def mix(
    ffmpeg: str, voice: Path, music: Path | None, music_format: str, volume: int,
    voice_style: Literal["trailer", "neutral"], output: Path,
):
    try:
        with wave.open(str(voice), "rb") as wav:
            duration = wav.getnframes() / wav.getframerate()
            sample_rate = wav.getframerate()
    except (OSError, EOFError, wave.Error, ZeroDivisionError) as exc:
        raise HTTPException(502, "Piper hat keine gültige Sprachdatei erzeugt.") from exc
    # The trailer profile is intentionally a little slower than the raw Piper
    # output.  Apply the limit to the delivered narration, not only the input.
    output_duration = duration / 0.92 if voice_style == "trailer" else duration
    if not 0 < output_duration <= 240:
        raise HTTPException(422, "Die gesprochene Ansage darf höchstens vier Minuten lang sein.")
    args = [ffmpeg, "-hide_banner", "-loglevel", "error", "-nostdin", "-i", str(voice)]
    # Piper's Thorsten voice is deliberately neutral. Its WAV can use a sample
    # rate other than 48 kHz, therefore the pitch shift must start from its real
    # rate. A fixed 44.1 kHz value makes a 22.05 kHz Piper file sound twice as
    # fast. The final atempo deliberately leaves the result 8% slower.
    if voice_style == "trailer":
        lower_rate = max(8000, round(sample_rate * 0.90))
        voice_filter = (
            f"asetrate={lower_rate},aresample=48000,atempo={sample_rate / lower_rate:.5f},atempo=0.92,highpass=f=55,"
            "equalizer=f=145:t=q:w=1.15:g=4,equalizer=f=3300:t=q:w=1.2:g=1.5,"
            "acompressor=threshold=0.10:ratio=3.2:attack=12:release=180:makeup=2,"
            "aformat=channel_layouts=stereo,volume=0.92"
        )
    else:
        voice_filter = "aresample=48000,aformat=channel_layouts=stereo,volume=0.85"
    if music is not None:
        length = output_duration + 1.25
        fade = max(0.0, length - 0.65)
        args += ["-stream_loop", "-1", "-protocol_whitelist", "file", "-f", music_format, "-i", str(music)]
        filters = (
            f"[0:a]{voice_filter},adelay=450:all=1,apad=pad_dur=0.8[voice];"
            f"[1:a]aresample=48000,aformat=channel_layouts=stereo,atrim=duration={length:.3f},"
            f"volume={volume / 100:.2f},afade=t=in:d=0.28,afade=t=out:st={fade:.3f}:d=0.65[bed];"
            "[voice][bed]amix=inputs=2:duration=first:normalize=0,alimiter=limit=0.94:level=0:latency=1[mix]"
        )
        args += ["-filter_complex", filters, "-map", "[mix]"]
    else:
        args += ["-af", voice_filter]
    args += ["-vn", "-ar", "48000", "-ac", "2", "-c:a", "pcm_s16le", str(output)]
    await run_tool(args, "Die Sprach- und Musikspuren konnten nicht gemischt werden.")


@router.post("/api/trailers/render")
async def render(
    request: Request,
    # Long narrations are useful for image films and campaign videos.  The
    # resulting audio is still capped to four minutes in ``mix``.
    script: str = Form(max_length=MAX_SCRIPT_LENGTH),
    title: str = Form("", max_length=120),
    song_id: str = Form("", max_length=32),
    music: UploadFile | None = None,
    volume: int = Form(18, ge=0, le=45),
    voice_style: Literal["trailer", "neutral"] = Form("trailer"),
    folder_id: str = Form("", max_length=32),
    target_seconds: int = Form(60, ge=15, le=240),
):
    script = script.strip()
    if not script:
        raise HTTPException(422, "Bitte einen Sprechertext eingeben.")
    piper, model, ffmpeg = tools()
    if not piper or not model or not ffmpeg:
        raise HTTPException(503, "Piper, Sprachmodell oder FFmpeg sind auf dem Server noch nicht eingerichtet.")
    if music and music.filename and song_id:
        raise HTTPException(422, "Bitte Musik aus der Bibliothek oder eine Datei wählen.")
    if _rendering.locked():
        raise HTTPException(409, "Eine Ansage wird bereits erstellt. Bitte warte kurz.")

    async with _rendering:
        with tempfile.TemporaryDirectory(prefix="mg-trailer-") as workdir:
            folder = Path(workdir)
            background = None
            format_name = ""
            if music and music.filename:
                background = folder / "background"
                format_name = await save_music(music, background)
            elif song_id:
                row = db.one(
                    "SELECT file FROM songs WHERE id=? AND owner=? AND status='done' AND file IS NOT NULL",
                    (song_id, request.state.user["account_id"]),
                )
                if not row:
                    raise HTTPException(404, "Song nicht gefunden.")
                background = db.songs_dir() / row["file"]
                try:
                    with background.open("rb") as file:
                        format_name = audio_format(file.read(12))
                except FileNotFoundError as exc:
                    raise HTTPException(404, "Audiodatei nicht gefunden.") from exc
            voice = folder / "voice.wav"
            output = folder / "trailer.wav"
            await run_tool([piper, "-m", str(model), "-f", str(voice)], "Piper konnte den Sprechertext nicht vertonen.", script)
            await mix(ffmpeg, voice, background, format_name, volume, voice_style, output)
            owner = request.state.user["account_id"]
            row = await asyncio.to_thread(
                studio_media.save, owner, "trailer", title.strip() or script, output,
                input_data={"script": script, "title": title.strip(), "song_id": song_id, "volume": volume, "voice_style": voice_style, "target_seconds": target_seconds},
                folder_id=folder_id,
            )
    return studio_media.generation_response(row, request)
