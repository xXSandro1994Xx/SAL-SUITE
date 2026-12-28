"""SAL AI Intelligence Suite – Central AI Router & Multimodal Tool Executor."""
from __future__ import annotations

import asyncio
import base64
import re
import uuid
from pathlib import Path

from .. import covers, daw, db
from ..video_studio import queue_worker as video_queue
from . import storage

_CODING_HINTS = re.compile(
    r"\b(code|python|javascript|typescript|html|css|sql|bash|docker|nginx|fastapi|react|bug|fehler|refactor|funktion|script|skript|regex|api|git|traceback|error)\b",
    re.IGNORECASE,
)
_IMG_EDIT_HINTS = re.compile(
    r"(hintergrund|dunkler|heller|entfern|albumcover|cover|bearbeit|retusch|farb|stil ändern|mach daraus|background|darker|remove background|make it look)",
    re.IGNORECASE,
)
_VIDEO_HINTS = re.compile(
    r"(erstelle.*video|mach.*video|video.*erstell|animiere|animieren|sekunden.*video|musikvideo|generate.*video|animate)",
    re.IGNORECASE,
)
_IMG_GEN_HINTS = re.compile(
    r"(erstelle.*bild|generiere.*bild|zeichne|male mir|bild von|generate.*image|create.*image|erstelle.*cover)",
    re.IGNORECASE,
)
_TRANSCRIBE_HINTS = re.compile(r"(transkrib|text aus audio|was wird gesungen|was wird gesagt|untertitel)", re.IGNORECASE)


def route_request(prompt: str, attachments: list[dict], conv_mode: str = "chat", manual_model: str = "auto") -> dict:
    """Entscheidet anhand von Anfrage, Anhängen und Modus, welches Modell & Werkzeug genutzt wird."""
    cfg = storage.get_llm_settings(mask_secret=False)
    has_image = any(a["kind"] == "image" for a in attachments)
    has_audio = any(a["kind"] == "audio" for a in attachments)
    has_doc = any(a["kind"] == "document" for a in attachments)
    p = (prompt or "").strip()

    # Multimodale Tool-Erkennung (funktioniert direkt im normalen Chat wie bei Gemini)
    if has_image and _VIDEO_HINTS.search(p):
        return {"tool": "image_to_video", "model": "wan21-vace-1.3b", "label": "Video-KI (Image-to-Video)"}
    if has_image and _IMG_EDIT_HINTS.search(p):
        return {"tool": "image_edit", "model": "image-ai", "label": "Bild-KI (Bildbearbeitung / Cover)"}
    if has_audio and _TRANSCRIBE_HINTS.search(p):
        return {"tool": "audio_transcribe", "model": "whisper-small", "label": "Whisper (Audio-Transkription)"}
    if not has_image and _VIDEO_HINTS.search(p) and conv_mode != "coding":
        return {"tool": "text_to_video", "model": "wan21-t2v-1.3b", "label": "Video-KI (Wan 2.1 T2V)"}
    if not has_image and _IMG_GEN_HINTS.search(p) and conv_mode != "coding":
        return {"tool": "text_to_image", "model": "sdxl-base", "label": "Bild-KI (SDXL)"}

    # Manuelle Modellwahl überschreibt LLM-Auswahl
    if manual_model and manual_model != "auto":
        return {
            "tool": "vision" if has_image else ("document" if has_doc else ("coding" if conv_mode == "coding" else "chat")),
            "model": manual_model,
            "label": f"Manuell ({manual_model})",
        }

    if has_image:
        return {"tool": "vision", "model": cfg["default_vision_model"], "label": f"Vision-KI ({cfg['default_vision_model']})"}
    if conv_mode == "coding" or _CODING_HINTS.search(p):
        return {"tool": "coding", "model": cfg["default_coding_model"], "label": f"Coding-KI ({cfg['default_coding_model']})"}
    if has_doc:
        return {"tool": "document", "model": cfg["default_chat_model"], "label": f"Dokumenten-KI ({cfg['default_chat_model']})"}
    return {"tool": "chat", "model": cfg["default_chat_model"], "label": f"Sprachmodell ({cfg['default_chat_model']})"}


async def execute_tool_if_applicable(
    route: dict,
    owner: str,
    prompt: str,
    attachments: list[dict],
) -> tuple[str, list[dict]] | None:
    """Führt direkte multimodale Werkzeuge (Bildbearbeitung, Bild-/Videogenerierung, Transkription) aus
    und liefert (antwort_text, media_list) zurück — oder None für normales LLM-Streaming."""
    tool = route["tool"]

    if tool == "image_edit":
        img_att = next((a for a in attachments if a["kind"] == "image"), None)
        if not img_att:
            return None
        path = storage.safe_under(storage.chat_files_dir(), img_att["file"])
        raw = path.read_bytes()
        ext = path.suffix.lstrip(".") or "png"
        prov_map = covers.providers()
        provider = "native" if prov_map.get("native") else ("local" if prov_map.get("local") else "openai")
        png, used_fb, warning = await covers.generate_image_bytes(
            provider, prompt, [(raw, ext, img_att["mime"])],
            label="chat-img-edit", allow_fallback=True, fallback_title=prompt[:40],
        )
        mid = uuid.uuid4().hex[:14]
        out_p = storage.chat_media_dir() / f"{mid}.png"
        out_p.write_bytes(png)
        msg = "Ich habe dein Bild entsprechend deiner Anweisung bearbeitet."
        if used_fb and warning:
            msg += f"\n\n*Hinweis:* {warning}"
        return msg, [{"kind": "image", "title": "Bearbeitetes Bild", "url": f"/api/chat/media/{mid}.png"}]

    if tool == "text_to_image":
        job = video_queue.enqueue_job(
            owner, "image", prompt[:60],
            {"model_id": "sdxl-base", "prompt": prompt, "width": 1024, "height": 1024, "steps": 28, "guidance_scale": 7.0},
            model_id="sdxl-base",
        )
        return (
            f"Ich habe deine Bildgenerierung (**SDXL**) in die GPU-Warteschlange eingereiht (Auftrag `{job['id']}`).\n"
            f"Sobald das Bild fertig ist, findest du es direkt in der **Video Studio → Medienbibliothek** (und im Tab **Render-Warteschlange**).",
            [{"kind": "job", "job_id": job["id"], "title": job["title"]}],
        )

    if tool in ("text_to_video", "image_to_video"):
        init_path = ""
        if tool == "image_to_video":
            img_att = next((a for a in attachments if a["kind"] == "image"), None)
            if img_att:
                init_path = str(storage.safe_under(storage.chat_files_dir(), img_att["file"]))
        model_id = "wan21-vace-1.3b" if tool == "image_to_video" else "wan21-t2v-1.3b"
        job = video_queue.enqueue_job(
            owner, "i2v" if tool == "image_to_video" else "t2v", prompt[:60],
            {
                "model_id": model_id,
                "prompt": prompt,
                "width": 832,
                "height": 480,
                "fps": 16,
                "num_frames": 49,
                "steps": 30,
                "guidance_scale": 5.0,
                "init_image_path": init_path,
            },
            model_id=model_id,
        )
        return (
            f"Ich habe die Videogenerierung (**{model_id}**, 832×480, 49 Frames) in die GPU-Warteschlange eingereiht (Auftrag `{job['id']}`).\n"
            f"Du kannst den Fortschritt live im **Video Studio → Render-Warteschlange** verfolgen.",
            [{"kind": "job", "job_id": job["id"], "title": job["title"]}],
        )

    if tool == "audio_transcribe":
        aud_att = next((a for a in attachments if a["kind"] == "audio"), None)
        if not aud_att:
            return None
        path = storage.safe_under(storage.chat_files_dir(), aud_att["file"])
        res = await asyncio.to_thread(daw.auto_detect_lyrics, path, 120.0, "", "")
        segs = res.get("segments") or []
        if not segs:
            return "Ich konnte leider keinen klaren Text aus der Audiodatei erkennen. Prüfe, ob Whisper im Audio Studio installiert ist.", []
        lines = "\n".join(f"- `[{int(s['start']//60)}:{int(s['start']%60):02d}]` {s['text']}" for s in segs)
        return f"### Transkription ({res.get('source', 'Whisper')})\n\n{lines}", []

    return None


def load_image_attachments_b64(attachments: list[dict]) -> list[str]:
    out = []
    for a in attachments:
        if a["kind"] != "image":
            continue
        p = storage.safe_under(storage.chat_files_dir(), a["file"])
        if p.is_file():
            out.append(base64.b64encode(p.read_bytes()).decode("ascii"))
    return out[:3]
