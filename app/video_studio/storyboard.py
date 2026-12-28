"""SAL AI Video Studio – Automatic Music Video Storyboard & Beat-Synced Scene Planner."""
from __future__ import annotations

import json
import math
import re
import uuid

from fastapi import HTTPException

from .. import db
from . import storage

MUSIC_VIDEO_STYLES: dict[str, dict] = {
    "Realistisch": {
        "visual": "photorealistic 35mm cinema film still, natural skin textures, handheld documentary camera, authentic lighting",
        "palette": "naturalistic cinema grading, warm highlights, deep film shadows",
    },
    "Cinematic": {
        "visual": "epic anamorphic widescreen cinema, dramatic volumetric light rays, shallow depth of field, Hollywood film production",
        "palette": "rich teal and amber cinema color grading",
    },
    "Anime": {
        "visual": "high-budget Japanese anime feature film style, expressive lighting, detailed painterly backgrounds, fluid motion",
        "palette": "vibrant anime sky blues, sakura pinks, glowing rim lights",
    },
    "Animation": {
        "visual": "stylized 3D animated feature film, Pixar/Spider-Verse inspired lighting, expressive stylized characters",
        "palette": "saturated luminous storytelling palette",
    },
    "Emotional": {
        "visual": "intimate close-up cinema, soft golden-hour window light, rain reflections, poetic slow motion",
        "palette": "warm nostalgic sepia, soft indigo shadows",
    },
    "Pop": {
        "visual": "glossy modern pop music video, vibrant studio color gels, crisp fashion lighting, dynamic camera choreography",
        "palette": "electric neon pink, turquoise, crisp studio whites",
    },
    "Dance": {
        "visual": "high-energy club & stage visuals, synchronized laser beams, dynamic tracking camera, energetic dancers",
        "palette": "electric violet, laser cyan, pulsating gold strobes",
    },
    "Schlager": {
        "visual": "sun-drenched coastal & summer festival atmosphere, warm golden sunset, joyful crowd, sparkling lights",
        "palette": "warm sunny gold, Mediterranean turquoise, soft coral",
    },
    "Abstrakt": {
        "visual": "mesmerizing abstract audio-reactive 3D liquid glass & light sculptures, surreal geometric motion",
        "palette": "iridescent chrome, deep obsidian, neon plasma gradients",
    },
    "Natur": {
        "visual": "breathtaking 8K nature cinematography, misty mountains, ocean waves, golden forest sunbeams, drone aerial shots",
        "palette": "emerald forest greens, golden sunlight, deep ocean blue",
    },
    "Konzert": {
        "visual": "live stadium concert cinematography, dramatic stage spotlights, haze, silhouetted audience with glowing lights",
        "palette": "dramatic stage amber, electric blue backlight, smoky contrast",
    },
    "Lyrics Video": {
        "visual": "atmospheric dark moody background motion loop with subtle floating particles, clean negative space for kinetic lyrics",
        "palette": "deep midnight violet, soft cyan glow, high-contrast clean backdrop",
    },
}

CAMERA_BY_SECTION = {
    "Intro": "Langsamer Zoom-In (Establishing Shot)",
    "Verse": "Sanfte seitliche Kamerafahrt (Dolly)",
    "Pre-Chorus": "Dynamischer Push-In mit steigender Spannung",
    "Chorus": "Weite dynamische Orbit-Fahrt / energische Schnitte",
    "Bridge": "Langsame atmosphärische Zeitlupe / Close-Up",
    "Instrumental": "Epische Drohnen- / Weitwinkel-Kamerafahrt",
    "Outro": "Sanfter Zoom-Out in den Sonnenuntergang / Ausblenden",
}

DEFAULT_NEGATIVE_PROMPT = (
    "blurry, distorted face, extra limbs, low quality, watermark, text overlay, logo, "
    "flickering artifacts, overexposed, static frozen frame"
)


def _parse_lyrics_sections(lyrics: str, total_duration: float) -> list[dict]:
    """Zerlegt Songtext in Songabschnitte (Intro, Verse, Pre-Chorus, Chorus, Bridge, Outro)."""
    raw = (lyrics or "").strip()
    if not raw or raw.lower() == "[instrumental]":
        # Instrumentaler Song: gleichmäßige Struktur nach Dauer aufbauen
        dur = max(12.0, total_duration or 60.0)
        plan = [
            ("Intro", 0.0, 0.12),
            ("Verse", 0.12, 0.34),
            ("Chorus", 0.34, 0.56),
            ("Bridge", 0.56, 0.72),
            ("Chorus", 0.72, 0.90),
            ("Outro", 0.90, 1.0),
        ]
        return [
            {"section": sec, "start": round(dur * a, 2), "end": round(dur * b, 2), "lyrics": ""}
            for sec, a, b in plan
            if dur * (b - a) >= 3.0
        ]

    blocks: list[dict] = []
    cur_sec = "Verse"
    cur_lines: list[str] = []
    for ln in raw.splitlines():
        s = ln.strip()
        if not s:
            continue
        m = re.fullmatch(r"\[([^\]]+)\]", s)
        if m:
            if cur_lines:
                blocks.append({"section": cur_sec, "lyrics": " / ".join(cur_lines)})
                cur_lines = []
            tag = m.group(1).strip().lower()
            if "intro" in tag:
                cur_sec = "Intro"
            elif "pre" in tag:
                cur_sec = "Pre-Chorus"
            elif "chorus" in tag or "refrain" in tag or "hook" in tag:
                cur_sec = "Chorus"
            elif "bridge" in tag:
                cur_sec = "Bridge"
            elif "outro" in tag:
                cur_sec = "Outro"
            elif "instr" in tag or "solo" in tag:
                cur_sec = "Instrumental"
            else:
                cur_sec = "Verse"
        else:
            cur_lines.append(s)
    if cur_lines:
        blocks.append({"section": cur_sec, "lyrics": " / ".join(cur_lines)})

    if not blocks:
        return _parse_lyrics_sections("", total_duration)

    dur = max(15.0, total_duration or 90.0)
    weights = [max(1, len(b["lyrics"].split())) for b in blocks]
    tot_w = sum(weights)
    t = 0.0
    out = []
    for b, w in zip(blocks, weights):
        span = dur * (w / tot_w)
        out.append({"section": b["section"], "start": round(t, 2), "end": round(min(dur, t + span), 2), "lyrics": b["lyrics"]})
        t += span
    return out


def _beat_quantize(sec: float, bpm: int) -> float:
    """Richtet Szenenwechsel sauber auf Takte (4 Beats) aus."""
    if bpm < 50 or bpm > 220:
        return round(sec, 2)
    bar_sec = (60.0 / bpm) * 4.0
    return round(round(sec / bar_sec) * bar_sec, 2)


def generate_music_video_storyboard(
    owner: str,
    song_id: str,
    *,
    title: str = "",
    style: str = "Cinematic",
    aspect_ratio: str = "16:9",
    character_desc: str = "",
    color_palette: str = "",
    reference_media: str | None = None,
    model_id: str = "wan21-t2v-1.3b",
    scene_length_sec: float = 5.0,
) -> dict:
    """Erstellt ein vollständiges Musikvideo-Projekt mit kurzen, beat-synchronen KI-Szenen aus einem Song."""
    song = db.one("SELECT * FROM songs WHERE id=? AND owner=?", (song_id, owner))
    if not song or song["status"] != "done" or not song.get("file"):
        raise HTTPException(404, "Fertiger Song aus der Musikbibliothek nicht gefunden.")

    res_meta = json.loads(song["result_meta"]) if song.get("result_meta") else {}
    params = json.loads(song["params"]) if song.get("params") else {}
    bpm = int(res_meta.get("bpm") or params.get("bpm") or 120)
    duration = float(res_meta.get("duration") or params.get("duration") or 60.0)
    if duration <= 5.0:
        # Echte Dauer per ffprobe ermitteln
        probe = storage.probe_media_ffmpeg(db.songs_dir() / song["file"])
        if probe["duration"] > 5.0:
            duration = probe["duration"]
    lyrics = (res_meta.get("lyrics") or song.get("lyrics") or "").strip()
    caption = (song.get("caption") or "").strip()
    song_title = (title.strip() or song.get("title") or caption.split(",")[0] or "Musikvideo")[:100]

    # Falls bereits ein DAW-Projekt mit erkannten Lyrics existiert, dessen Lyrics nutzen
    daw_row = db.one("SELECT lyrics_json FROM daw_projects WHERE source_song_id=? AND owner=? ORDER BY updated_at DESC LIMIT 1", (song_id, owner))
    if not lyrics and daw_row and daw_row.get("lyrics_json"):
        try:
            segs = json.loads(daw_row["lyrics_json"]).get("segments") or []
            if segs:
                lyrics = "\n".join(str(s.get("text") or "") for s in segs if s.get("text"))
        except Exception:
            pass

    style_cfg = MUSIC_VIDEO_STYLES.get(style, MUSIC_VIDEO_STYLES["Cinematic"])
    palette = color_palette.strip() or style_cfg["palette"]
    char_prefix = f"Consistent main character: {character_desc.strip()}. " if character_desc.strip() else ""

    ar_dims = {"16:9": (1280, 720), "9:16": (720, 1280), "1:1": (1024, 1024)}
    w, h = ar_dims.get(aspect_ratio, (1280, 720))

    pid = uuid.uuid4().hex[:14]
    ts = storage.now()

    # Audio-Spur des Songs direkt als Referenz in der Projekt-Timeline verknüpfen
    timeline = {
        "tracks": [
            {"id": "v1", "type": "video", "name": "Video 1 (KI-Szenen)", "muted": False, "clips": []},
            {"id": "v2", "type": "image", "name": "Overlay / Bilder", "muted": False, "clips": []},
            {"id": "t1", "type": "text", "name": "Titel & Untertitel", "muted": False, "clips": []},
            {
                "id": "a1",
                "type": "audio",
                "name": f"Song: {song_title}",
                "muted": False,
                "volume": 1.0,
                "clips": [
                    {
                        "id": f"song_{song_id}",
                        "source": "song",
                        "song_id": song_id,
                        "title": song_title,
                        "start": 0.0,
                        "duration": round(duration, 2),
                        "trim_start": 0.0,
                        "volume": 1.0,
                    }
                ],
            },
        ]
    }

    db.execute(
        """
        INSERT INTO video_projects(
            id, owner, title, kind, source_song_id, style, character_desc, color_palette,
            reference_media, aspect_ratio, fps, width, height, timeline_json, created_at, updated_at
        ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
        """,
        (
            pid, owner, f"{song_title} (Musikvideo)", "music_video", song_id, style,
            character_desc.strip(), palette, reference_media, aspect_ratio, 24, w, h,
            json.dumps(timeline), ts, ts,
        ),
    )

    # Abschnitte in kurze, unabhängig generierbare Szenen (ca. 4–6 Sekunden, auf Takte ausgerichtet) aufteilen
    sections = _parse_lyrics_sections(lyrics, duration)
    target_len = max(3.5, min(7.0, float(scene_length_sec)))
    scenes_out = []
    idx = 0
    for sec in sections:
        t0 = sec["start"]
        t1 = sec["end"]
        sec_dur = max(3.0, t1 - t0)
        n_sub = max(1, int(round(sec_dur / target_len)))
        sub_dur = sec_dur / n_sub
        lyr_parts = [p.strip() for p in sec["lyrics"].split("/") if p.strip()]
        for k in range(n_sub):
            s_start = _beat_quantize(t0 + k * sub_dur, bpm) if idx > 0 else 0.0
            s_end = round(min(duration, _beat_quantize(t0 + (k + 1) * sub_dur, bpm) if (k < n_sub - 1) else t1), 2)
            if s_end - s_start < 2.0:
                s_end = round(min(duration, s_start + target_len), 2)
            snippet = lyr_parts[k % len(lyr_parts)] if lyr_parts else ""
            cam = CAMERA_BY_SECTION.get(sec["section"], "Sanfte Kamerabewegung")
            mood_hint = f"Inspired by lyrics '{snippet[:90]}'. " if snippet else f"Musical mood: {caption[:90]}. "
            prompt = (
                f"{style_cfg['visual']}. {char_prefix}"
                f"Music video {sec['section']} scene. {mood_hint}"
                f"Color palette: {palette}. Camera: {cam}. Smooth cinematic motion, high detail."
            )
            sid = uuid.uuid4().hex[:14]
            db.execute(
                """
                INSERT INTO video_scenes(
                    id, project_id, owner, idx, section, start_sec, end_sec, lyrics_snippet,
                    prompt, negative_prompt, camera_motion, model_id, seed, status, updated_at
                ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                """,
                (
                    sid, pid, owner, idx, sec["section"], s_start, s_end, snippet[:200],
                    prompt, DEFAULT_NEGATIVE_PROMPT, cam, model_id, -1, "draft", ts,
                ),
            )
            scenes_out.append(db.one("SELECT * FROM video_scenes WHERE id=?", (sid,)))
            idx += 1

    proj = db.one("SELECT * FROM video_projects WHERE id=?", (pid,))
    return {
        "project": {**proj, "timeline": json.loads(proj["timeline_json"])},
        "scenes": scenes_out,
        "song_meta": {"title": song_title, "bpm": bpm, "duration": round(duration, 2), "has_lyrics": bool(lyrics)},
    }
