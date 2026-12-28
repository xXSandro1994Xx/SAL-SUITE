"""Generate and store song covers with hardware profiles, health checks, fallback covers,
and a strict sequential render queue (max. 1 active image job)."""
from __future__ import annotations

import asyncio
import base64
import logging
import os
import re
import uuid
from collections import deque
from datetime import datetime
from typing import Awaitable, Callable

import httpx
from fastapi import APIRouter, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import Response
from pydantic import BaseModel

from . import comfy_cover, cover_layout, db, native_studio

router = APIRouter()
log = logging.getLogger("uvicorn.error")

IMAGE_MODES = ("both", "local", "openai")
PROVIDERS = ("native", "local", "openai")
HARDWARE_PROFILES = tuple(comfy_cover.HARDWARE_PROFILES.keys())
MAX_UPLOAD_BYTES = 10 * 1024 * 1024
IMAGE_TYPES = {
    b"\x89PNG\r\n\x1a\n": ("png", "image/png"),
    b"\xff\xd8\xff": ("jpg", "image/jpeg"),
}
SENSITIVE_SETTINGS = {"image_api_key", "sal_sso_secret", "sal_agency_api_key"}


class SequentialImageQueue:
    """Entkoppelte, strikt sequenzielle Bild-Queue (max. 1 aktiver Render-Job).

    Verhindert paralleles Volllaufen von RAM/VRAM, wenn mehrere Cover- oder Studio-Bild-Jobs
    gleichzeitig eingehen.
    """

    def __init__(self, max_queue_size: int = 16):
        self._lock = asyncio.Lock()
        self._max_queue_size = max_queue_size
        self._waiting: deque[dict] = deque()
        self._active: dict | None = None
        self._completed = 0
        self._failed = 0

    def status(self) -> dict:
        return {
            "max_concurrent": 1,
            "busy": self._active is not None,
            "active_job": self._active,
            "queued": len(self._waiting),
            "waiting_jobs": list(self._waiting),
            "completed": self._completed,
            "failed": self._failed,
        }

    async def run(self, label: str, provider: str, work: Callable[[], Awaitable[bytes]]) -> bytes:
        if len(self._waiting) >= self._max_queue_size:
            raise HTTPException(
                429,
                "Die Bild-Warteschlange ist voll. Bitte warte kurz, bis laufende Bildaufträge abgeschlossen sind.",
            )
        ticket = {
            "id": uuid.uuid4().hex[:10],
            "label": label,
            "provider": provider,
            "enqueued_at": datetime.now().isoformat(timespec="seconds"),
        }
        self._waiting.append(ticket)
        try:
            async with self._lock:
                try:
                    self._waiting.remove(ticket)
                except ValueError:
                    pass
                self._active = {**ticket, "started_at": datetime.now().isoformat(timespec="seconds")}
                try:
                    result = await work()
                    self._completed += 1
                    return result
                except Exception:
                    self._failed += 1
                    raise
                finally:
                    self._active = None
        except BaseException:
            try:
                self._waiting.remove(ticket)
            except ValueError:
                pass
            raise


image_queue = SequentialImageQueue()


def _bool_setting(key: str, env_key: str, default: bool) -> bool:
    raw = db.get_settings().get(key)
    if raw in ("on", "true", "1", True):
        return True
    if raw in ("off", "false", "0", False):
        return False
    env = os.environ.get(env_key, "").strip().lower()
    if env in ("1", "true", "yes", "on"):
        return True
    if env in ("0", "false", "no", "off"):
        return False
    return default


def active_profile_name() -> str:
    val = str(db.get_settings().get("image_profile") or "").strip().lower()
    if val in HARDWARE_PROFILES:
        return val
    return comfy_cover.resolve_profile().name


def active_profile() -> comfy_cover.ProfileConfig:
    return comfy_cover.resolve_profile(
        profile_name=active_profile_name(),
        fp8_override=_bool_setting("image_fp8", "SAL_AI_IMAGE_FP8", comfy_cover.resolve_profile(active_profile_name()).fp8),
        fast_disk_override=_bool_setting(
            "image_fast_disk",
            "SAL_AI_IMAGE_FAST_DISK",
            comfy_cover.resolve_profile(active_profile_name()).fast_disk,
        ),
    )


def fallback_cover_enabled() -> bool:
    return _bool_setting("image_fallback_cover", "SAL_AI_IMAGE_FALLBACK_COVER", True)


def now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def image_mode() -> str:
    mode = db.get_settings().get("image_mode", "")
    if mode not in IMAGE_MODES:
        try:
            from . import accounts
            mode = accounts.config("cover_mode") or "both"
        except Exception:  # noqa: BLE001
            mode = "both"
    return mode if mode in IMAGE_MODES else "both"


def env_key() -> str:
    return os.environ.get("OPENAI_API_KEY", "").strip()


def api_key() -> str:
    saved = db.get_settings().get("image_api_key", "").strip()
    if not saved:
        try:
            from . import accounts
            saved = (accounts.config("openai_api_key") or "").strip()
        except Exception:  # noqa: BLE001
            saved = ""
    return saved or env_key()


openai_key = api_key


def providers() -> dict[str, bool]:
    mode = image_mode()
    return {
        "native": mode in ("both", "local") and native_studio.ready(),
        "local": mode in ("both", "local") and comfy_cover.configured(),
        "openai": mode in ("both", "openai") and bool(api_key()),
    }


def admin_settings() -> dict:
    saved = db.get_settings().get("image_api_key", "").strip()
    prof = active_profile()
    return {
        "mode": image_mode(),
        "has_key": bool(saved),
        "has_env_key": bool(os.environ.get("OPENAI_API_KEY", "").strip()),
        "has_native": native_studio.ready(),
        "has_comfyui": comfy_cover.configured(),
        "has_local": native_studio.ready() or comfy_cover.configured(),
        "providers": providers(),
        "hardware_profile": prof.name,
        "available_profiles": {k: v["label"] for k, v in comfy_cover.HARDWARE_PROFILES.items()},
        "fp8_enabled": prof.fp8,
        "fast_disk": prof.fast_disk,
        "fallback_cover": fallback_cover_enabled(),
        "queue": image_queue.status(),
    }


class ImageSettingsIn(BaseModel):
    mode: str | None = None
    api_key: str = ""
    clear_key: bool = False
    hardware_profile: str | None = None
    fp8_enabled: bool | None = None
    fast_disk: bool | None = None
    fallback_cover: bool | None = None


@router.get("/api/admin/image-settings")
def get_image_settings():
    return admin_settings()


@router.get("/api/image/models")
def get_image_models():
    return native_studio.list_image_models()


@router.post("/api/image/models/{mid}/install")
def install_image_model(mid: str, request: Request):
    if request.state.user.get("role") != "admin":
        raise HTTPException(403, "Nur Administratoren dürfen Bildmodelle installieren.")
    return native_studio.start_image_model_install(mid)


class ImageModelSelectIn(BaseModel):
    model_id: str


@router.put("/api/image/models/select")
def select_image_model(payload: ImageModelSelectIn, request: Request):
    if request.state.user.get("role") != "admin":
        raise HTTPException(403, "Nur Administratoren dürfen das aktive Bildmodell ändern.")
    if payload.model_id not in native_studio.IMAGE_MODEL_CATALOG:
        raise HTTPException(422, "Unbekanntes Bildmodell.")
    if not native_studio.is_model_installed(payload.model_id):
        raise HTTPException(409, "Dieses Bildmodell muss zuerst heruntergeladen werden.")
    db.save_settings({"native_image_model": payload.model_id})
    return native_studio.list_image_models()


@router.put("/api/admin/image-settings")
def put_image_settings(payload: ImageSettingsIn):
    updates: dict[str, str] = {}
    if payload.mode is not None:
        if payload.mode not in IMAGE_MODES:
            raise HTTPException(422, "Ungültiger Bilddienst-Modus.")
        updates["image_mode"] = payload.mode
    if payload.clear_key:
        updates["image_api_key"] = ""
    elif payload.api_key.strip():
        updates["image_api_key"] = payload.api_key.strip()
    if payload.hardware_profile is not None:
        if payload.hardware_profile not in HARDWARE_PROFILES:
            raise HTTPException(422, f"Ungültiges Hardware-Profil. Erlaubt: {', '.join(HARDWARE_PROFILES)}")
        updates["image_profile"] = payload.hardware_profile
    if payload.fp8_enabled is not None:
        updates["image_fp8"] = "on" if payload.fp8_enabled else "off"
    if payload.fast_disk is not None:
        updates["image_fast_disk"] = "on" if payload.fast_disk else "off"
    if payload.fallback_cover is not None:
        updates["image_fallback_cover"] = "on" if payload.fallback_cover else "off"
    if updates:
        db.save_settings(updates)
    return admin_settings()


@router.get("/api/studio/images/health")
async def image_health():
    """Health-Check für alle Bild-Backends + aktives Hardware-Profil + Queue-Status."""
    prof = active_profile()
    comfy = await comfy_cover.check_health(prof.name)
    native = native_studio.check_health(prof.name)
    openai_ok = bool(api_key())
    return {
        "ok": comfy["ok"] or native["ok"] or openai_ok or fallback_cover_enabled(),
        "profile": {
            "name": prof.name,
            "tiled_vae": prof.tiled_vae,
            "vae_tile_size": prof.vae_tile_size,
            "fp8": prof.fp8,
            "offload_mode": prof.offload_mode,
            "fast_disk": prof.fast_disk,
            "unload_after_job": prof.unload_after_job,
        },
        "fallback_cover": fallback_cover_enabled(),
        "providers": {
            "native": native,
            "local": comfy,
            "openai": {"ok": openai_ok, "configured": openai_ok},
        },
        "queue": image_queue.status(),
    }


def _detect_image(data: bytes) -> tuple[str, str]:
    for magic, info in IMAGE_TYPES.items():
        if data.startswith(magic):
            return info
    if len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "webp", "image/webp"
    raise HTTPException(415, "Bitte ein PNG-, JPEG- oder WebP-Bild hochladen.")


async def read_upload(upload: UploadFile) -> tuple[bytes, str, str]:
    chunks = bytearray()
    while chunk := await upload.read(65536):
        chunks.extend(chunk)
        if len(chunks) > MAX_UPLOAD_BYTES:
            raise HTTPException(413, "Das Referenzbild darf höchstens 10 MB groß sein.")
    data = bytes(chunks)
    if not data:
        raise HTTPException(400, "Das Referenzbild ist leer.")
    extension, mime = _detect_image(data)
    return data, extension, mime


_GENRE_VISUALS = (
    (("synthwave", "80s", "retro", "neon", "cyber"), "retro-futuristic neon twilight, electric magenta and cyan rim lighting, glossy reflections, cinematic 35mm film grain"),
    (("hip hop", "rap", "trap", "boom bap", "drill"), "bold urban editorial photography, moody night street lights, dramatic chiaroscuro contrast, golden and deep indigo tones"),
    (("techno", "house", "dance", "edm", "rave", "club", "electronic"), "sculptural volumetric laser light beams, deep midnight backdrop with vibrant electric blue and amber glow, modern album art"),
    (("rock", "metal", "punk", "grunge", "guitar"), "high-contrast gritty editorial artwork, dramatic storm lighting, textured analog film aesthetic, ember orange and charcoal palette"),
    (("acoustic", "folk", "country", "piano", "ballad", "ballade"), "warm golden-hour natural photography, intimate shallow depth of field, soft sunlit dust motes, warm amber and earthy tones"),
    (("jazz", "soul", "neo-soul", "r&b", "blues"), "velvety late-night lounge mood, warm tungsten spotlight, deep burgundy, gold and smoked teal palette, classic Blue Note elegance"),
    (("lo-fi", "chill", "ambient", "dreamy", "downtempo"), "atmospheric dreamy twilight illustration, soft glowing window light, misty pastel violet and warm peach horizon"),
    (("orchestral", "cinematic", "epic", "classical", "choir"), "sweeping epic film-still composition, dramatic volumetric clouds and god-rays, rich teal and burnished gold color grading"),
    (("pop", "indie", "upbeat", "summer"), "vibrant modern streaming single cover, crisp studio color-gel lighting, bold clean silhouette, saturated contemporary palette"),
)


def _song_art_direction(song: dict, include_title: bool = True) -> tuple[str, str]:
    """Leitet eine zum Song passende visuelle Bildsprache (Motiv, Licht, Farben) aus Stil, Tempo & Text ab."""
    import json as _json

    title = (song.get("title") or "").strip()
    caption = (song.get("caption") or "").strip()
    lyrics = (song.get("lyrics") or "").strip()
    meta = {}
    if song.get("result_meta"):
        try:
            meta = _json.loads(song["result_meta"]) if isinstance(song["result_meta"], str) else dict(song["result_meta"])
        except Exception:
            meta = {}
    bpm = int(meta.get("bpm") or 0)
    keyscale = str(meta.get("keyscale") or "")

    haystack = f"{title} {caption}".lower()
    art_style = "modern high-impact streaming single cover photography, cinematic studio lighting, rich harmonious color palette"
    for keywords, visual in _GENRE_VISUALS:
        if any(k in haystack for k in keywords):
            art_style = visual
            break

    mood_bits = []
    if "minor" in keyscale.lower() or "moll" in keyscale.lower():
        mood_bits.append("emotional moody atmosphere")
    elif "major" in keyscale.lower() or "dur" in keyscale.lower():
        mood_bits.append("radiant uplifting atmosphere")
    if bpm >= 124:
        mood_bits.append("dynamic kinetic energy")
    elif 0 < bpm <= 88:
        mood_bits.append("calm intimate stillness")

    parts = []
    # WICHTIG: Bei Text-Layer-Modus den Songtitel NICHT wörtlich in den FLUX-Prompt schreiben,
    # da FLUX.2 sonst den Titel als fehlerhaften Neon-Hintergrundtext doppelt ins Bild malt!
    if include_title and title:
        parts.append(f"Song title mood: '{title}'")
    if caption:
        parts.append(f"Musical style: {caption}")
    if include_title and lyrics and lyrics != "[Instrumental]":
        cleaned = re.sub(r"\[[^\]]*\]", " ", lyrics)
        lines = [ln.strip() for ln in cleaned.splitlines() if len(ln.strip()) >= 6]
        if lines:
            parts.append(f"Visual imagery inspired by lyrics: {' / '.join(lines[:4])[:220]}")
    if mood_bits:
        parts.append("Atmosphere: " + ", ".join(mood_bits))
    theme = ". ".join(parts) if parts else "Atmospheric modern music single cover"
    return theme, art_style


def _song_theme(song: dict) -> str:
    theme, _ = _song_art_direction(song)
    return theme


FORMAT_DIMENSIONS: dict[str, tuple[int, int]] = {
    "cover": (1024, 1024),
    "banner": (1536, 576),
    "landscape": (1344, 768),
}

COVER_STYLE_PRESETS: dict[str, str] = {
    "overlay_neon_script": (
        "Rich vibrant streaming-single artwork with glowing cinematic stage/twilight lighting, sparkling bokeh light particles, "
        "vivid cyan, magenta and warm gold light beams, expressive portrait composition with clean lower third for typography. "
        "STRICTLY NO TEXT, NO LETTERS, NO WORDS, NO NUMBERS, NO LOGOS, NO WATERMARKS anywhere in the generated image."
    ),
    "ai_neon_script": (
        "Rich vibrant streaming-single artwork with glowing cinematic lighting, sparkling bokeh light particles, "
        "dreamy twilight atmosphere, and integrated hand-lettered glowing neon calligraphy typography with soft cyan/magenta/gold light trails and lens flare accents."
    ),
    "ai_pop_rainbow": (
        "Vibrant modern pop music artwork framed by a luminous glowing rainbow-neon circular energy ring, "
        "magical starry sparkles, festival/city night bokeh, vivid saturated colors, clean lower third for typography. "
        "STRICTLY NO TEXT, NO LETTERS, NO WORDS, NO LOGOS anywhere in the generated image."
    ),
    "ai_cinematic_gold": (
        "Emotional cinematic film-still music cover with warm golden-hour & cool twilight contrast, "
        "window or city-light reflections, dramatic depth of field, clean lower third for typography. "
        "STRICTLY NO TEXT, NO LETTERS, NO WORDS, NO LOGOS anywhere in the generated image."
    ),
    "ai_banner_promo": (
        "Professional widescreen artist header banner composition: place the expressive artist portrait on the left third with warm cozy/cinematic lighting, "
        "and compose an atmospheric glowing twilight skyline/bokeh backdrop on the right two-thirds with clean space for title typography. "
        "STRICTLY NO TEXT, NO LETTERS, NO WORDS, NO LOGOS anywhere in the generated image."
    ),
    "overlay_styled": (
        "Clean high-contrast modern streaming artwork with dramatic studio lighting, rich atmospheric depth, and calm negative space for title typography. "
        "STRICTLY NO TEXT, NO LETTERS, NO WORDS, NO NUMBERS, NO WATERMARKS in the generated image."
    ),
}


def _cover_prompt(
    song: dict,
    description: str,
    title: str,
    has_logos: bool,
    *,
    cover_style: str = "ai_neon_script",
    img_format: str = "cover",
    artist_name: str = "",
    subtitle: str = "",
) -> str:
    clean = description.strip()[:400]
    style_key = cover_style if cover_style in COVER_STYLE_PRESETS else "overlay_neon_script"
    theme, art_style = _song_art_direction(song, include_title=(style_key == "ai_neon_script"))
    visual_focus = f"{clean}. Song context: {theme}" if clean else theme
    if img_format == "banner" and style_key == "ai_neon_script":
        style_desc = COVER_STYLE_PRESETS["ai_banner_promo"]
    else:
        style_desc = COVER_STYLE_PRESETS[style_key]

    format_note = (
        "Widescreen panoramic artist header banner (16:6 aspect ratio), artist positioned on the left side, integrated glowing title design on the right side."
        if img_format == "banner"
        else (
            "Widescreen 16:9 music video / YouTube thumbnail composition with strong cinematic depth."
            if img_format == "landscape"
            else "Eye-catching square album/single cover artwork with strong central composition and high contrast."
        )
    )

    typo_instructions = ""
    if style_key == "ai_neon_script":
        typo_parts = []
        if title:
            typo_parts.append(
                f"Integrate the exact song title '{title}' once as glowing neon calligraphy typography (do not duplicate the text)."
            )
        if artist_name.strip():
            typo_parts.append(
                f"Include the artist name '{artist_name.strip()}' once in clean sleek lettering."
            )
        if subtitle.strip():
            typo_parts.append(
                f"Include the secondary subtitle '{subtitle.strip()}' once."
            )
        if not typo_parts:
            typo_parts.append("STRICTLY NO TEXT, NO LETTERS, NO WORDS, NO WATERMARKS in the generated image.")
        typo_instructions = " ".join(typo_parts)
    else:
        typo_instructions = (
            "STRICTLY NO TEXT, NO LETTERS, NO WORDS, NO NUMBERS, NO LOGOS in the generated image. "
            + ("Keep the right half clean and atmospheric for widescreen title typography." if img_format == "banner" else "Keep the lower 30% slightly darker and uncluttered for glowing neon title typography.")
        )

    logo_note = " Keep the bottom left and bottom right corners calm for small label/artist logos." if has_logos else ""
    return (
        "Create a professional streaming-ready music artwork inspired by the uploaded reference image. "
        "Preserve the exact face, hair, and identity of the person in the reference image while transforming lighting, color grading, environment, and atmosphere to match the song. "
        f"Format: {format_note} "
        f"Design style: {style_desc} "
        f"Musical art direction: {art_style}. "
        f"Visual theme: {visual_focus}. "
        f"{typo_instructions}{logo_note}"
    ).strip()


async def _openai_generate(prompt: str, images: list[tuple[bytes, str, str]], width: int = 1024, height: int = 1024) -> bytes:
    key = api_key()
    if not key:
        raise HTTPException(503, "Für OpenAI ist kein API-Schlüssel eingerichtet.")
    oai_size = "1536x1024" if width > height else "1024x1024"
    files = [("image[]", (f"ref-{i}.{ext}", data, mime)) for i, (data, ext, mime) in enumerate(images)]
    try:
        async with httpx.AsyncClient(timeout=180.0) as client:
            res = await client.post(
                "https://api.openai.com/v1/images/edits",
                headers={"Authorization": f"Bearer {key}"},
                data={"model": "gpt-image-1", "prompt": prompt, "size": oai_size},
                files=files,
            )
    except httpx.HTTPError as exc:
        log.warning("OpenAI-Bilddienst nicht erreichbar: %s", exc)
        raise HTTPException(503, "OpenAI ist gerade nicht erreichbar.") from exc
    if res.status_code >= 400:
        log.warning("OpenAI-Bilddienst Fehler %s: %s", res.status_code, res.text[:400])
        raise HTTPException(502, "OpenAI konnte kein Bild erstellen.")
    item = (res.json().get("data") or [{}])[0]
    if item.get("b64_json"):
        return base64.b64decode(item["b64_json"])
    if item.get("url"):
        async with httpx.AsyncClient(timeout=60.0) as client:
            img = await client.get(item["url"])
            if img.status_code == 200:
                return img.content
    raise HTTPException(502, "OpenAI hat kein Bild zurückgeliefert.")


async def generate_image_bytes(
    provider: str,
    prompt: str,
    images: list[tuple[bytes, str, str]],
    *,
    label: str = "image",
    allow_fallback: bool = False,
    fallback_title: str = "",
    fallback_subtitle: str = "",
    width: int = 1024,
    height: int = 1024,
) -> tuple[bytes, bool, str]:
    """Führt einen Bildauftrag über die sequenzielle Queue aus.

    Rückgabe: (png_bytes, used_fallback, warning_message)
    """
    if provider not in PROVIDERS:
        raise HTTPException(422, "Unbekannter Bilddienst.")
    avail = providers()
    prof = active_profile()

    async def _run_provider() -> bytes:
        if provider == "native":
            return await native_studio.generate(
                prompt, images, profile_name=prof.name, fp8_override=prof.fp8, fast_disk_override=prof.fast_disk,
                width=width, height=height,
            )
        if provider == "local":
            return await comfy_cover.generate(
                prompt, images, profile_name=prof.name, fp8_override=prof.fp8, fast_disk_override=prof.fast_disk
            )
        return await _openai_generate(prompt, images, width=width, height=height)

    if not avail.get(provider):
        if allow_fallback and fallback_cover_enabled():
            ref_bytes = images[0][0] if images else None
            log.warning("[SAL AI Image] Provider '%s' nicht verfügbar -> Fallback-Cover wird erzeugt.", provider)
            png = await asyncio.to_thread(
                cover_layout.render_fallback_cover, fallback_title, fallback_subtitle or "SAL AI", ref_bytes
            )
            return png, True, f"Bilddienst '{provider}' nicht verfügbar – Fallback-Cover wurde erzeugt."
        raise HTTPException(503, f"Der Bilddienst '{provider}' ist auf diesem Server nicht eingerichtet.")

    try:
        raw = await image_queue.run(label, provider, _run_provider)
        return raw, False, ""
    except HTTPException as exc:
        if allow_fallback and fallback_cover_enabled():
            ref_bytes = images[0][0] if images else None
            log.warning(
                "[SAL AI Image] Provider '%s' fehlgeschlagen (%s) -> Fallback-Cover wird erzeugt.",
                provider,
                exc.detail,
            )
            png = await asyncio.to_thread(
                cover_layout.render_fallback_cover, fallback_title, fallback_subtitle or "SAL AI", ref_bytes
            )
            return png, True, f"{exc.detail} Fallback-Cover wurde stattdessen erzeugt."
        raise


@router.post("/api/songs/{sid}/cover")
async def create_cover(
    sid: str,
    request: Request,
    provider: str = Form("local"),
    cover_title: str = Form(""),
    artist_name: str = Form(""),
    subtitle: str = Form(""),
    cover_style: str = Form("overlay_neon_script"),
    img_format: str = Form("cover"),
    text_color: str = Form("#38bdf8"),
    accent_color: str = Form("#ec4899"),
    text_position: str = Form("bottom"),
    description: str = Form(""),
    image: UploadFile | None = File(None),
    artist_logo: UploadFile | None = File(None),
    label_logo: UploadFile | None = File(None),
    use_visual_style: bool = Form(True),
    use_person_identity: bool = Form(True),
):
    owner = request.state.user["account_id"]
    song = db.one("SELECT * FROM songs WHERE id=? AND owner=?", (sid, owner))
    if not song:
        raise HTTPException(404)
    if song["status"] != "done":
        raise HTTPException(409, "Ein Cover kann erst für fertige Songs erstellt werden.")

    ref_images: list[tuple[bytes, str, str]] = []
    if image and image.filename:
        ref_images.append(await read_upload(image))
    clean_title = cover_title.strip()[:100]
    clean_artist = artist_name.strip()[:80]
    clean_sub = subtitle.strip()[:100]
    style_key = cover_style if cover_style in COVER_STYLE_PRESETS else "ai_neon_script"
    fmt_key = img_format if img_format in FORMAT_DIMENSIONS else "cover"
    width, height = FORMAT_DIMENSIONS[fmt_key]

    artist_img = None
    label_img = None
    if artist_logo and artist_logo.filename:
        raw_logo, _, _ = await read_upload(artist_logo)
        artist_img = await asyncio.to_thread(cover_layout.load_image, raw_logo)
    if label_logo and label_logo.filename:
        raw_logo, _, _ = await read_upload(label_logo)
        label_img = await asyncio.to_thread(cover_layout.load_image, raw_logo)

    prompt = _cover_prompt(
        song,
        description,
        clean_title,
        bool(artist_img or label_img),
        cover_style=style_key,
        img_format=fmt_key,
        artist_name=clean_artist,
        subtitle=clean_sub,
    )
    from . import artist_ai
    prompt, ref_images = artist_ai.apply_visual_and_person_conditioning(
        owner, prompt, ref_images,
        use_visual_style=use_visual_style,
        use_person_identity=use_person_identity,
    )
    if not ref_images:
        raise HTTPException(
            422,
            "Bitte ein Referenzbild hochladen oder zuerst im Profil unter 'Bild-KI Training' eigene Fotos / Stilbilder hinterlegen.",
        )

    subtitle_hint = clean_artist or (song.get("caption") or "").split(",")[0].strip()[:40] or "SAL AI"
    raw_bg, used_fallback, warning = await generate_image_bytes(
        provider,
        prompt,
        ref_images,
        label=f"cover:{sid}",
        allow_fallback=True,
        fallback_title=clean_title or (song.get("title") or ""),
        fallback_subtitle=subtitle_hint,
        width=width,
        height=height,
    )

    # Sauberen textfreien Hintergrund für sofortiges Text-Layer-Restyling sichern
    bg_dir = db.DATA / "cover_backgrounds"
    bg_dir.mkdir(parents=True, exist_ok=True)
    if not used_fallback:
        (bg_dir / f"{sid}_bg.png").write_bytes(raw_bg)

    # Bei allen fehlerfreien Design-Modi rendert cover_layout.py die exakte Neon-Handschrift + Regenbogen-Balken!
    # Nur bei 'ai_neon_script' (reiner KI-Text) verzichten wir aufs Overlay.
    overlay_title = "" if (used_fallback or style_key == "ai_neon_script") else clean_title
    final_png = await asyncio.to_thread(
        cover_layout.compose,
        raw_bg,
        overlay_title,
        artist_img,
        label_img,
        clean_artist if overlay_title else "",
        clean_sub if overlay_title else "",
        style_key,
        text_color,
        accent_color,
        text_position,
    )

    db.execute(
        "INSERT INTO song_covers(song_id, png) VALUES(?,?) "
        "ON CONFLICT(song_id) DO UPDATE SET png=excluded.png",
        (sid, final_png),
    )
    return {
        "cover_url": f"/api/songs/{sid}/cover?v={uuid.uuid4().hex[:8]}",
        "fallback_used": used_fallback,
        "warning": warning,
        "profile": active_profile().name,
    }


@router.post("/api/songs/{sid}/cover/restyle")
async def restyle_cover_text_layer(
    sid: str,
    request: Request,
    cover_title: str = Form(""),
    artist_name: str = Form(""),
    subtitle: str = Form(""),
    cover_style: str = Form("overlay_neon_script"),
    text_color: str = Form("#38bdf8"),
    accent_color: str = Form("#ec4899"),
    text_position: str = Form("bottom"),
    artist_logo: UploadFile | None = File(None),
    label_logo: UploadFile | None = File(None),
):
    """Aktualisiert NUR den Text-Layer (Text, Farben, Position, Stil) in 0,2s auf dem gespeicherten Hintergrund – ohne FLUX neu zu rechnen!"""
    owner = request.state.user["account_id"]
    if not db.one("SELECT id FROM songs WHERE id=? AND owner=?", (sid, owner)):
        raise HTTPException(404)
    bg_file = db.DATA / "cover_backgrounds" / f"{sid}_bg.png"
    if not bg_file.is_file():
        raise HTTPException(409, "Bitte erstelle zuerst einmal ein Cover, danach kannst du den Text-Layer jederzeit sofort anpassen.")
    artist_img = None
    label_img = None
    if artist_logo and artist_logo.filename:
        raw_logo, _, _ = await read_upload(artist_logo)
        artist_img = await asyncio.to_thread(cover_layout.load_image, raw_logo)
    if label_logo and label_logo.filename:
        raw_logo, _, _ = await read_upload(label_logo)
        label_img = await asyncio.to_thread(cover_layout.load_image, raw_logo)

    final_png = await asyncio.to_thread(
        cover_layout.compose,
        bg_file.read_bytes(),
        cover_title.strip()[:100],
        artist_img,
        label_img,
        artist_name.strip()[:80],
        subtitle.strip()[:100],
        cover_style,
        text_color,
        accent_color,
        text_position,
    )
    db.execute(
        "INSERT INTO song_covers(song_id, png) VALUES(?,?) "
        "ON CONFLICT(song_id) DO UPDATE SET png=excluded.png",
        (sid, final_png),
    )
    return {"cover_url": f"/api/songs/{sid}/cover?v={uuid.uuid4().hex[:8]}"}


@router.get("/api/songs/{sid}/cover")
def get_cover(sid: str, request: Request, download: bool = False):
    owner = request.state.user["account_id"]
    song = db.one("SELECT title FROM songs WHERE id=? AND owner=?", (sid, owner))
    if not song:
        raise HTTPException(404)
    cover = db.one("SELECT png FROM song_covers WHERE song_id=?", (sid,))
    if not cover or not cover.get("png"):
        raise HTTPException(404)
    headers = {}
    if download:
        safe = re.sub(r"[^\w\- ]+", "", song.get("title") or sid).strip().replace(" ", "_") or "cover"
        headers["Content-Disposition"] = f'attachment; filename="{safe}.png"'
    return Response(bytes(cover["png"]), media_type="image/png", headers=headers)
