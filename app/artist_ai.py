"""KI-Songtext-Generierung, Künstler-Stil-Training (eigene Songs) & Stimm-Analyse/Nutzung."""
from __future__ import annotations

import asyncio
import io
import json
import logging
import math
import re
import shutil
import uuid
from collections import Counter
from datetime import datetime
from pathlib import Path

import numpy as np
from fastapi import APIRouter, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import Response
from PIL import Image, ImageOps
from pydantic import BaseModel, Field

from . import daw, db, voice_clone
from .engines import LANGUAGE_NAMES, EngineError, make_engine
from .intelligence import llm_engine

log = logging.getLogger("uvicorn.error")
router = APIRouter()

ALLOWED_AUDIO_EXTS = {".wav", ".mp3", ".flac", ".m4a", ".ogg", ".webm"}
MAX_AUDIO_UPLOAD = 80 * 1024 * 1024


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def init() -> None:
    db.training_dir()
    db.voice_dir()
    db.visual_dir()
    with db.transaction() as con:
        con.executescript(
            """
            CREATE TABLE IF NOT EXISTS artist_training_songs (
                id               TEXT PRIMARY KEY,
                owner            TEXT NOT NULL,
                song_id          TEXT,
                title            TEXT NOT NULL,
                file_path        TEXT NOT NULL,
                duration         REAL NOT NULL DEFAULT 0,
                bpm              REAL NOT NULL DEFAULT 0,
                keyscale         TEXT NOT NULL DEFAULT '',
                energy           REAL NOT NULL DEFAULT 0,
                brightness_hz    REAL NOT NULL DEFAULT 0,
                beat_punch       REAL NOT NULL DEFAULT 0,
                vocal_ratio      REAL NOT NULL DEFAULT 0,
                style_tags       TEXT NOT NULL DEFAULT '',
                lyrics_excerpt   TEXT NOT NULL DEFAULT '',
                audio_codes      TEXT NOT NULL DEFAULT '',
                analysis_json    TEXT NOT NULL DEFAULT '{}',
                created_at       TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_artist_train_owner
                ON artist_training_songs(owner, created_at);

            CREATE TABLE IF NOT EXISTS artist_style_profiles (
                owner               TEXT PRIMARY KEY,
                song_count          INTEGER NOT NULL DEFAULT 0,
                avg_bpm             REAL NOT NULL DEFAULT 0,
                bpm_range           TEXT NOT NULL DEFAULT '',
                dominant_keys       TEXT NOT NULL DEFAULT '',
                signature_style     TEXT NOT NULL DEFAULT '',
                melody_profile      TEXT NOT NULL DEFAULT '',
                beat_profile        TEXT NOT NULL DEFAULT '',
                vocal_style_profile TEXT NOT NULL DEFAULT '',
                structure_pattern   TEXT NOT NULL DEFAULT '',
                prompt_prefix       TEXT NOT NULL DEFAULT '',
                custom_notes        TEXT NOT NULL DEFAULT '',
                use_by_default      INTEGER NOT NULL DEFAULT 1,
                trained_at          TEXT NOT NULL,
                profile_json        TEXT NOT NULL DEFAULT '{}'
            );

            CREATE TABLE IF NOT EXISTS voice_profiles (
                id                     TEXT PRIMARY KEY,
                owner                  TEXT NOT NULL,
                name                   TEXT NOT NULL,
                file_path              TEXT NOT NULL,
                duration               REAL NOT NULL DEFAULT 0,
                f0_mean_hz             REAL NOT NULL DEFAULT 0,
                f0_min_hz              REAL NOT NULL DEFAULT 0,
                f0_max_hz              REAL NOT NULL DEFAULT 0,
                voice_type             TEXT NOT NULL DEFAULT '',
                timbre_desc            TEXT NOT NULL DEFAULT '',
                brightness_hz          REAL NOT NULL DEFAULT 0,
                formants_json          TEXT NOT NULL DEFAULT '[]',
                spectral_envelope_json TEXT NOT NULL DEFAULT '[]',
                vocal_prompt_tags      TEXT NOT NULL DEFAULT '',
                is_active              INTEGER NOT NULL DEFAULT 0,
                created_at             TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_voice_profiles_owner
                ON voice_profiles(owner, created_at);

            CREATE TABLE IF NOT EXISTS artist_image_refs (
                id            TEXT PRIMARY KEY,
                owner         TEXT NOT NULL,
                kind          TEXT NOT NULL,          -- 'style' (ChatGPT/Cover-Stil) | 'person' (Eigenes Aussehen)
                title         TEXT NOT NULL,
                notes         TEXT NOT NULL DEFAULT '',
                file_path     TEXT NOT NULL,
                ext           TEXT NOT NULL DEFAULT 'png',
                mime          TEXT NOT NULL DEFAULT 'image/png',
                palette_json  TEXT NOT NULL DEFAULT '[]',
                brightness    REAL NOT NULL DEFAULT 0.5,
                contrast      REAL NOT NULL DEFAULT 0.5,
                saturation    REAL NOT NULL DEFAULT 0.5,
                style_tags    TEXT NOT NULL DEFAULT '',
                created_at    TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_artist_img_refs_owner
                ON artist_image_refs(owner, kind, created_at);

            CREATE TABLE IF NOT EXISTS artist_visual_profiles (
                owner                TEXT PRIMARY KEY,
                style_count          INTEGER NOT NULL DEFAULT 0,
                person_count         INTEGER NOT NULL DEFAULT 0,
                person_description   TEXT NOT NULL DEFAULT '',
                use_profile_avatar   INTEGER NOT NULL DEFAULT 1,
                color_palette_desc   TEXT NOT NULL DEFAULT '',
                lighting_desc        TEXT NOT NULL DEFAULT '',
                composition_desc     TEXT NOT NULL DEFAULT '',
                style_prompt_prefix  TEXT NOT NULL DEFAULT '',
                person_prompt_prefix TEXT NOT NULL DEFAULT '',
                use_by_default       INTEGER NOT NULL DEFAULT 1,
                trained_at           TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS melody_profiles (
                id                    TEXT PRIMARY KEY,
                name                  TEXT NOT NULL,
                description           TEXT NOT NULL DEFAULT '',
                created_by            TEXT NOT NULL,
                assigned_owner        TEXT NOT NULL DEFAULT '',
                song_count            INTEGER NOT NULL DEFAULT 0,
                avg_bpm               REAL NOT NULL DEFAULT 0,
                bpm_range             TEXT NOT NULL DEFAULT '',
                dominant_keys         TEXT NOT NULL DEFAULT '',
                signature_style       TEXT NOT NULL DEFAULT '',
                melody_profile        TEXT NOT NULL DEFAULT '',
                beat_profile          TEXT NOT NULL DEFAULT '',
                vocal_style_profile   TEXT NOT NULL DEFAULT '',
                prompt_prefix         TEXT NOT NULL DEFAULT '',
                reference_audio_codes TEXT NOT NULL DEFAULT '',
                custom_notes          TEXT NOT NULL DEFAULT '',
                is_default            INTEGER NOT NULL DEFAULT 0,
                trained_at            TEXT NOT NULL DEFAULT '',
                created_at            TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_melody_profiles_assigned
                ON melody_profiles(assigned_owner, created_at);

            CREATE TABLE IF NOT EXISTS melody_profile_songs (
                id            TEXT PRIMARY KEY,
                profile_id    TEXT NOT NULL,
                title         TEXT NOT NULL,
                file_path     TEXT NOT NULL,
                duration      REAL NOT NULL DEFAULT 0,
                bpm           REAL NOT NULL DEFAULT 0,
                keyscale      TEXT NOT NULL DEFAULT '',
                energy        REAL NOT NULL DEFAULT 0,
                brightness_hz REAL NOT NULL DEFAULT 0,
                beat_punch    REAL NOT NULL DEFAULT 0,
                vocal_ratio   REAL NOT NULL DEFAULT 0,
                style_tags    TEXT NOT NULL DEFAULT '',
                audio_codes   TEXT NOT NULL DEFAULT '',
                created_at    TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_melody_profile_songs_pid
                ON melody_profile_songs(profile_id, created_at);
            """
        )
        # Neue Spalten für bereinigte Referenz-WAV, Qualitäts-Metriken & Stimm-Verifikationstest
        db.ensure_column("voice_profiles", "clean_ref_path", "TEXT NOT NULL DEFAULT ''", con)
        db.ensure_column("voice_profiles", "voiced_seconds", "REAL NOT NULL DEFAULT 0", con)
        db.ensure_column("voice_profiles", "quality_score", "REAL NOT NULL DEFAULT 0", con)
        db.ensure_column("voice_profiles", "test_audio_path", "TEXT NOT NULL DEFAULT ''", con)
        db.ensure_column("voice_profiles", "test_text", "TEXT NOT NULL DEFAULT ''", con)


# ---------------------------------------------------------------- Akustische Analyse (Songs & Stimme)

def _analyze_song_acoustics(audio_path: Path) -> dict:
    """Extrahiert reale akustische Merkmale (BPM, Tonart, Energie, Helligkeit, Beat-Punch, Vocal-Anteil)."""
    stereo, sr = daw._decode_to_wav_array(audio_path, daw.TARGET_SR)
    mono = stereo.mean(axis=1).astype(np.float32)
    duration = round(len(mono) / max(sr, 1), 2)

    # DAW-Analyse für BPM & Tonart wiederverwenden
    bpm = 120.0
    key_label = ""
    try:
        ana = daw.analyze_audio_musical(stereo, sr)
        bpm = float(ana.get("bpm") or 120.0)
        key_label = str(ana.get("key_label") or "")
    except Exception:
        pass

    rms = float(np.sqrt(np.mean(mono * mono) + 1e-12))
    energy = round(min(1.0, rms * 3.8), 3)

    # Spektraler Schwerpunkt (Helligkeit) & Beat-Punch (Transienten-Ratio)
    seg = mono[: min(len(mono), sr * 45)]
    n_fft = 4096
    hop = 2048
    centroids: list[float] = []
    low_energies: list[float] = []
    vocal_band_energies: list[float] = []
    total_energies: list[float] = []
    freqs = np.fft.rfftfreq(n_fft, d=1.0 / sr)
    win = np.hanning(n_fft).astype(np.float32)

    for start in range(0, max(1, len(seg) - n_fft), hop):
        frame = seg[start : start + n_fft]
        if len(frame) < n_fft:
            break
        mag = np.abs(np.fft.rfft(frame * win)) + 1e-9
        tot = float(np.sum(mag))
        centroids.append(float(np.sum(freqs * mag) / tot))
        low_energies.append(float(np.sum(mag[(freqs >= 35) & (freqs <= 160)])))
        vocal_band_energies.append(float(np.sum(mag[(freqs >= 250) & (freqs <= 3500)])))
        total_energies.append(tot)

    brightness_hz = round(float(np.median(centroids)) if centroids else 1800.0, 1)
    bass_ratio = float(np.mean(low_energies) / max(float(np.mean(total_energies)), 1e-6)) if total_energies else 0.15
    vocal_ratio = round(
        min(1.0, float(np.mean(vocal_band_energies) / max(float(np.mean(total_energies)), 1e-6)) * 1.4),
        3,
    ) if total_energies else 0.45

    # Transienten / Beat-Punch via Onset-Varianz
    env_win = max(128, int(sr * 0.025))
    n_blocks = len(seg) // env_win
    if n_blocks > 8:
        blocks = seg[: n_blocks * env_win].reshape(n_blocks, env_win)
        b_rms = np.sqrt(np.mean(blocks * blocks, axis=1) + 1e-12)
        diffs = np.maximum(0.0, np.diff(b_rms))
        beat_punch = round(min(1.0, float(np.percentile(diffs, 95) / (float(np.mean(b_rms)) + 1e-6)) * 0.9 + bass_ratio * 1.5), 3)
    else:
        beat_punch = round(min(1.0, bass_ratio * 2.5), 3)

    return {
        "duration": duration,
        "bpm": round(bpm, 1),
        "keyscale": key_label,
        "energy": energy,
        "brightness_hz": brightness_hz,
        "beat_punch": beat_punch,
        "vocal_ratio": vocal_ratio,
        "bass_ratio": round(bass_ratio, 3),
    }


VOICE_TEST_SENTENCES: list[str] = [
    "Perfekt! Ich habe deine Stimme erfolgreich analysiert. Ab sofort erkenne ich deinen eigenen Klang, deine Betonung und deine Tonlage – und spreche diesen neuen Text direkt mit deiner Stimme.",
    "Hallo! Dies ist ein brandneuer Test-Text, den du beim Training gar nicht vorgelesen hast. Wenn du dich jetzt selbst hörst, war die Stimmanalyse ein voller Erfolg.",
    "Willkommen im Studio! Deine Stimme klingt klar, warm und natürlich. Egal ob neuer Songtext, Ansage oder Refrain – ich kann jetzt genau in deinem eigenen Klang sprechen.",
    "Gute Nachrichten: Dein persönliches Stimmprofil ist startklar. Jeder Satz, jede Betonung und jede Pause orientiert sich jetzt direkt an deiner echten Stimme.",
]


def _prepare_clean_voice_ref(mono: np.ndarray, sr: int, out_path: Path | None) -> tuple[np.ndarray, float, float]:
    """Bereinigt eine Stimmprobe (75-Hz-Highpass, Stille-Entfernung, Studio-Normalisierung)
    und speichert ein optimales 12–22 Sekunden Referenz-Clip für Zero-Shot Voice Cloning.

    Gibt `(clean_mono, voiced_seconds, quality_score)` zurück.
    """
    sig = mono.astype(np.float32)
    sig = sig - float(np.mean(sig))

    # 1) Sanfter 75-Hz-Highpass per FFT (entfernt Mikrofon-Rumpeln & Netzbrummen)
    n = len(sig)
    if n >= 1024:
        n_fft = 1 << int(math.ceil(math.log2(n)))
        spec = np.fft.rfft(sig, n=n_fft)
        freqs = np.fft.rfftfreq(n_fft, d=1.0 / sr)
        hp = np.clip((freqs - 55.0) / 35.0, 0.0, 1.0).astype(np.float32)
        sig = np.fft.irfft(spec * hp, n=n_fft)[:n].astype(np.float32)

    # 2) Energie-basiertes VAD / Stille-Trimming in 40ms-Blöcken
    blk = max(128, int(sr * 0.04))
    n_blks = len(sig) // blk
    if n_blks < 4:
        return sig, round(len(sig) / max(sr, 1), 2), 20.0

    blocks = sig[: n_blks * blk].reshape(n_blks, blk)
    rms = np.sqrt(np.mean(blocks * blocks, axis=1) + 1e-12)
    noise_floor = float(np.percentile(rms, 15))
    speech_peak = float(np.percentile(rms, 92))
    thresh = max(0.008, noise_floor * 2.2, speech_peak * 0.14)
    active = rms >= thresh

    # 120ms Padding (3 Blöcke) vor/nach aktiven Sprachblöcken für natürliche Übergänge
    padded = active.copy()
    for shift in (-3, -2, -1, 1, 2, 3):
        if shift < 0:
            padded[:shift] |= active[-shift:]
        else:
            padded[shift:] |= active[:-shift]

    voiced_sec = round(float(np.sum(active)) * (blk / sr), 2)
    kept_blocks = blocks[padded]
    if len(kept_blocks) > 0:
        clean = kept_blocks.reshape(-1).astype(np.float32)
    else:
        clean = sig

    # Qualitäts-Score (0–100) aus reiner Sprachdauer, SNR und Clipping
    snr_db = 20.0 * math.log10((speech_peak + 1e-6) / (noise_floor + 1e-6))
    clip_ratio = float(np.mean(np.abs(sig) > 0.98))
    dur_score = min(45.0, (voiced_sec / 15.0) * 45.0)
    snr_score = min(40.0, max(0.0, (snr_db - 6.0) / 24.0 * 40.0))
    clip_score = max(0.0, 15.0 - clip_ratio * 300.0)
    quality = round(min(100.0, dur_score + snr_score + clip_score), 1)

    # 3) Optimales Referenz-Clip (max. 22 Sekunden klarer Sprache) für Zero-Shot Voice Cloning speichern
    if out_path is not None and len(clean) > sr:
        max_ref_samples = int(sr * 22.0)
        ref_seg = clean[:max_ref_samples] if len(clean) > max_ref_samples else clean
        peak = float(np.max(np.abs(ref_seg)) + 1e-9)
        ref_norm = (ref_seg / peak) * 0.78  # -2.1 dB Headroom
        # Sanftes 30ms Fade-In/Fade-Out
        fade = min(int(sr * 0.03), len(ref_norm) // 6)
        if fade > 8:
            ramp = np.linspace(0.0, 1.0, fade, dtype=np.float32)
            ref_norm[:fade] *= ramp
            ref_norm[-fade:] *= ramp[::-1]
        stereo_ref = np.stack([ref_norm, ref_norm], axis=1)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        daw._write_wav(out_path, stereo_ref, sr)

    return clean, voiced_sec, quality


def _analyze_voice_sample(audio_path: Path, clean_ref_path: Path | None = None) -> dict:
    """Analysiert eine eigene Stimmprobe: Stille-Trimming, Qualitätsprüfung, Oktav-stabile F0, Stimmfach, Formanten & 32-Band-Hüllkurve."""
    stereo, sr = daw._decode_to_wav_array(audio_path, daw.TARGET_SR)
    raw_mono = stereo.mean(axis=1).astype(np.float32)
    duration = round(len(raw_mono) / max(sr, 1), 2)
    if duration < 1.5:
        raise HTTPException(422, "Die Stimmprobe ist zu kurz (mindestens 5 Sekunden deutliche Sprache, empfohlen 15–30 Sekunden).")

    mono, voiced_seconds, quality_score = _prepare_clean_voice_ref(raw_mono, sr, clean_ref_path)
    if voiced_seconds < 2.5:
        raise HTTPException(
            422,
            f"Es wurde zu wenig deutliche Sprache erkannt ({voiced_seconds:.1f}s). "
            "Bitte sprich etwas näher ins Mikrofon und lies den Text vollständig vor.",
        )

    # Oktav-stabile F0-Erkennung per Autokorrelation (bevorzugt ersten starken Peak statt doppelter Periode)
    frame_len = 2048
    hop = 512
    min_lag = int(sr / 520.0)
    max_lag = int(sr / 70.0)
    rms_global = float(np.sqrt(np.mean(mono * mono) + 1e-12))
    rms_thresh = max(0.008, rms_global * 0.24)
    f0_vals: list[float] = []

    for start in range(0, max(1, len(mono) - frame_len), hop):
        frame = mono[start : start + frame_len]
        frm_rms = float(np.sqrt(np.mean(frame * frame) + 1e-12))
        if frm_rms < rms_thresh:
            continue
        f0_frame = frame - np.mean(frame)
        spec = np.fft.rfft(f0_frame, n=frame_len * 2)
        ac = np.fft.irfft(spec * np.conj(spec))[: max_lag + 1]
        if ac[0] <= 1e-8:
            continue
        ac /= ac[0]
        seg = ac[min_lag : max_lag + 1]
        max_val = float(np.max(seg))
        if max_val <= 0.48:
            continue
        # Ersten lokalen Peak wählen, der mindestens 85% des globalen Maximums erreicht (verhindert Oktavfehler nach unten)
        chosen_idx = int(np.argmax(seg))
        peak_floor = max(0.48, max_val * 0.85)
        for j in range(1, len(seg) - 1):
            if seg[j] >= peak_floor and seg[j] >= seg[j - 1] and seg[j] >= seg[j + 1]:
                chosen_idx = j
                break
        lag = float(min_lag + chosen_idx)
        f0_vals.append(sr / max(lag, 1.0))

    if f0_vals:
        f0_arr = np.array(f0_vals, dtype=np.float32)
        # Ausreißer außerhalb 5..95 Perzentil entfernen
        lo, hi = np.percentile(f0_arr, 5), np.percentile(f0_arr, 95)
        f0_clean = f0_arr[(f0_arr >= lo) & (f0_arr <= hi)]
        if len(f0_clean) == 0:
            f0_clean = f0_arr
        f0_mean = round(float(np.median(f0_clean)), 1)
        f0_min = round(float(np.percentile(f0_clean, 10)), 1)
        f0_max = round(float(np.percentile(f0_clean, 90)), 1)
    else:
        f0_mean, f0_min, f0_max = 145.0, 105.0, 220.0

    # Stimmfach bestimmen
    if f0_mean < 110:
        voice_type, voice_en = "Bass", "deep male bass vocals"
    elif f0_mean < 145:
        voice_type, voice_en = "Bariton", "warm male baritone vocals"
    elif f0_mean < 185:
        voice_type, voice_en = "Tenor", "expressive male tenor vocals"
    elif f0_mean < 225:
        voice_type, voice_en = "Alt", "rich warm alto vocals"
    elif f0_mean < 275:
        voice_type, voice_en = "Mezzosopran", "clear expressive mezzo-soprano vocals"
    else:
        voice_type, voice_en = "Sopran", "bright soaring soprano vocals"

    # 32-Band-Spektralhüllkurve (80 Hz .. 12 kHz) für GPU-Timbre-Matching
    n_fft = 4096
    freqs = np.fft.rfftfreq(n_fft, d=1.0 / sr)
    edges = np.logspace(math.log10(80.0), math.log10(min(12000.0, sr * 0.48)), 33)
    win = np.hanning(n_fft).astype(np.float32)
    band_acc = np.zeros(32, dtype=np.float64)
    band_cnt = 0
    centroid_vals: list[float] = []

    for start in range(0, max(1, len(mono) - n_fft), n_fft // 2):
        frame = mono[start : start + n_fft]
        if float(np.sqrt(np.mean(frame * frame) + 1e-12)) < rms_thresh:
            continue
        mag = np.abs(np.fft.rfft(frame * win)) + 1e-9
        centroid_vals.append(float(np.sum(freqs * mag) / np.sum(mag)))
        for bi in range(32):
            m = (freqs >= edges[bi]) & (freqs < edges[bi + 1])
            if np.any(m):
                band_acc[bi] += float(np.mean(mag[m]))
        band_cnt += 1

    if band_cnt > 0:
        env = band_acc / band_cnt
        env = env / (float(np.mean(env)) + 1e-9)
    else:
        env = np.ones(32, dtype=np.float64)

    brightness_hz = round(float(np.median(centroid_vals)) if centroid_vals else 1600.0, 1)

    # Klangfarbe beschreiben
    timbre_parts_de: list[str] = []
    timbre_parts_en: list[str] = [voice_en]
    if brightness_hz < 1300:
        timbre_parts_de.append("warm & voll")
        timbre_parts_en.append("warm dark chest timbre")
    elif brightness_hz < 2200:
        timbre_parts_de.append("ausgewogen & präsent")
        timbre_parts_en.append("balanced clear studio vocal presence")
    else:
        timbre_parts_de.append("hell, luftig & klar")
        timbre_parts_en.append("crisp airy bright vocal timbre")

    span_semitones = 12.0 * math.log2(max(f0_max, 50.0) / max(f0_min, 40.0))
    if span_semitones >= 10:
        timbre_parts_de.append("großer Stimmumfang")
        timbre_parts_en.append("dynamic expressive vocal range")
    else:
        timbre_parts_de.append("intimer, fokussierter Stimmumfang")
        timbre_parts_en.append("intimate focused vocal delivery")

    timbre_desc = f"{voice_type} · {', '.join(timbre_parts_de)} (Ø {f0_mean:.0f} Hz, Umfang {f0_min:.0f}–{f0_max:.0f} Hz)"
    vocal_prompt_tags = ", ".join(timbre_parts_en)

    # Grobe Formant-Schätzung (lokale Maxima im 300–3500 Hz Bereich)
    centers = np.sqrt(edges[:-1] * edges[1:])
    f1 = round(float(centers[int(np.argmax(env[(centers >= 250) & (centers <= 900)])) + int(np.searchsorted(centers, 250))]), 0) if np.any((centers >= 250) & (centers <= 900)) else 500.0
    f2 = round(float(centers[int(np.argmax(env[(centers >= 900) & (centers <= 2400)])) + int(np.searchsorted(centers, 900))]), 0) if np.any((centers >= 900) & (centers <= 2400)) else 1500.0
    f3 = round(float(centers[int(np.argmax(env[(centers >= 2400) & (centers <= 3800)])) + int(np.searchsorted(centers, 2400))]), 0) if np.any((centers >= 2400) & (centers <= 3800)) else 2700.0

    return {
        "duration": duration,
        "voiced_seconds": voiced_seconds,
        "quality_score": quality_score,
        "f0_mean_hz": f0_mean,
        "f0_min_hz": f0_min,
        "f0_max_hz": f0_max,
        "voice_type": voice_type,
        "timbre_desc": timbre_desc,
        "brightness_hz": brightness_hz,
        "formants": [f1, f2, f3],
        "spectral_envelope": [round(float(v), 4) for v in env.tolist()],
        "vocal_prompt_tags": vocal_prompt_tags,
    }


# ---------------------------------------------------------------- KI-Songtext-Generierung (Punkt 1)

class LyricsGenRequest(BaseModel):
    prompt: str = Field("", max_length=1500)
    style: str = Field("", max_length=500)
    title: str = Field("", max_length=160)
    vocal_language: str = Field("de", max_length=16)
    mood: str = Field("", max_length=200)
    structure: str = Field("", max_length=200)
    use_artist_profile: bool = True


async def _collect_llm_text(messages: list[dict]) -> tuple[str, str]:
    """Nutzt das konfigurierte lokale LLM (Embedded GGUF / Ollama / llama.cpp / OpenAI)."""
    model_used, iterator = await llm_engine.stream_chat_completion(messages, "")
    chunks: list[str] = []
    async for token in iterator:
        chunks.append(token)
    text = "".join(chunks).strip()
    # Eventuelle <think>...</think> Blöcke (z. B. Qwen3) sauber entfernen
    text = re.sub(r"<think>.*?</think>", "", text, flags=re.DOTALL | re.IGNORECASE).strip()
    return text, model_used


@router.post("/api/lyrics/generate")
async def generate_lyrics(req: LyricsGenRequest, request: Request):
    """Generiert echte Songtexte mit Struktur ([verse], [chorus], [bridge]) über lokales LLM oder ACE-Step LM."""
    owner = request.state.user["account_id"]
    lang_code = (req.vocal_language or "de").strip().lower()
    lang_name = LANGUAGE_NAMES.get(lang_code, "German" if lang_code == "de" else lang_code)

    artist_hint = ""
    if req.use_artist_profile:
        prof = db.one("SELECT * FROM artist_style_profiles WHERE owner=?", (owner,))
        if prof and prof.get("song_count", 0) > 0:
            artist_hint = (
                f"\nKünstler-Stilprofil (orientiere dich daran): "
                f"Stil={prof.get('signature_style') or ''}, "
                f"Melodie={prof.get('melody_profile') or ''}, "
                f"Beat/Tempo={prof.get('avg_bpm') or ''} BPM ({prof.get('beat_profile') or ''}), "
                f"Gesang={prof.get('vocal_style_profile') or ''}. "
                f"{prof.get('custom_notes') or ''}"
            ).strip()

    topic = req.prompt.strip() or req.title.strip() or "ein moderner, emotionaler Song"
    style = req.style.strip() or "modern pop"
    structure = req.structure.strip() or "[verse] (4–6 Zeilen), [pre-chorus] (2–4 Zeilen), [chorus] (4 Zeilen), [verse 2] (4–6 Zeilen), [chorus], [bridge] (2–4 Zeilen), [chorus], [outro]"

    sys_prompt = (
        "Du bist ein professioneller Songwriter für moderne Musikproduktion (ACE-Step / Studio). "
        f"Schreibe ausschließlich den fertigen Songtext in der Sprache '{lang_name}' ohne Erklärungen oder Einleitung. "
        "Verwende klare Abschnittsmarken in eckigen Klammern wie [verse], [chorus], [bridge], [outro]. "
        "Achte auf starken Rhythmus, eingängige Reime, singbare Silbenlängen und emotionale Bilder."
    )
    user_prompt = (
        f"Titel: {req.title.strip() or '(frei wählen)'}\n"
        f"Thema / Idee: {topic}\n"
        f"Musikstil / Genre: {style}\n"
        f"Stimmung: {req.mood.strip() or 'passend zum Stil'}\n"
        f"Gewünschte Struktur: {structure}"
        + (f"\n{artist_hint}" if artist_hint else "")
    )

    # 1) Primär: Lokales LLM (Embedded GGUF / Ollama / llama.cpp / OpenAI)
    llm_error = ""
    try:
        text, used_model = await _collect_llm_text(
            [{"role": "system", "content": sys_prompt}, {"role": "user", "content": user_prompt}]
        )
        if text and len(text) >= 24:
            return {"lyrics": text, "provider": f"LLM ({used_model})", "language": lang_code}
    except Exception as exc:  # noqa: BLE001
        llm_error = str(exc)
        log.info("[SAL AI Lyrics] LLM nicht verfügbar (%s), versuche ACE-Step /lm Fallback.", llm_error)

    # 2) Fallback: ACE-Step /lm Endpunkt (erzeugt direkt Lyrics passend zum Musikmodell)
    ace_error = ""
    try:
        engine = make_engine(db.get_settings())
        import httpx
        import time

        async def _noop_progress(_m: str) -> None:
            return None

        lm_req = {
            "caption": f"{style}, {topic}, expressive lead vocals, clear singing"[:400],
            "lyrics": "",
            "duration": 120,
            "vocal_language": lang_name,
            "lm_temperature": 0.85,
            "use_cot_caption": False,
        }
        if engine.lm_model:
            lm_req["lm_model"] = engine.lm_model
        async with httpx.AsyncClient(timeout=90) as c:
            r = await c.post(f"{engine.lm_base}/lm", json=lm_req)
            if r.status_code < 400:
                job_id = str(r.json()["id"])
                res = await engine._wait(c, engine.lm_base, job_id, "Songtext-KI", time.monotonic(), _noop_progress)
                data = res.json()
                if isinstance(data, list) and data:
                    data = data[0]
                lyr = str((data or {}).get("lyrics") or "").strip()
                if lyr and lyr.lower() != "[instrumental]":
                    return {"lyrics": lyr, "provider": "ACE-Step LM", "language": lang_code}
                ace_error = "ACE-Step LM hat nur Instrumental geliefert."
            else:
                ace_error = f"HTTP {r.status_code}: {r.text[:140]}"
    except Exception as exc:  # noqa: BLE001
        ace_error = str(exc)
        log.warning("[SAL AI Lyrics] ACE-Step /lm Fallback fehlgeschlagen: %s", exc)

    raise HTTPException(
        503,
        "Kein Sprachmodell für die Text-Generierung aktiv. Bitte installiere im Tab 'KI Chat → ⚙️ LLM & Modelle' ein lokales GGUF-Modell (z. B. Qwen3 4B) oder prüfe den ACE-Step Server."
        + (f" (LLM: {llm_error[:120]} | ACE: {ace_error[:120]})" if (llm_error or ace_error) else ""),
    )


# ---------------------------------------------------------------- Künstler-Stil-Training (Punkt 5)

def _training_song_out(r: dict) -> dict:
    return {
        "id": r["id"],
        "song_id": r.get("song_id"),
        "title": r["title"],
        "duration": r.get("duration", 0),
        "bpm": r.get("bpm", 0),
        "keyscale": r.get("keyscale", ""),
        "energy": r.get("energy", 0),
        "brightness_hz": r.get("brightness_hz", 0),
        "beat_punch": r.get("beat_punch", 0),
        "vocal_ratio": r.get("vocal_ratio", 0),
        "style_tags": r.get("style_tags", ""),
        "created_at": r["created_at"],
    }


def _style_profile_out(r: dict | None) -> dict | None:
    if not r:
        return None
    return {
        "song_count": r.get("song_count", 0),
        "avg_bpm": r.get("avg_bpm", 0),
        "bpm_range": r.get("bpm_range", ""),
        "dominant_keys": r.get("dominant_keys", ""),
        "signature_style": r.get("signature_style", ""),
        "melody_profile": r.get("melody_profile", ""),
        "beat_profile": r.get("beat_profile", ""),
        "vocal_style_profile": r.get("vocal_style_profile", ""),
        "structure_pattern": r.get("structure_pattern", ""),
        "prompt_prefix": r.get("prompt_prefix", ""),
        "custom_notes": r.get("custom_notes", ""),
        "use_by_default": bool(r.get("use_by_default", 1)),
        "trained_at": r.get("trained_at", ""),
    }


@router.get("/api/profile/ai-training")
def get_artist_training(request: Request):
    owner = request.state.user["account_id"]
    songs = db.query(
        "SELECT * FROM artist_training_songs WHERE owner=? ORDER BY created_at DESC LIMIT 100",
        (owner,),
    )
    prof = db.one("SELECT * FROM artist_style_profiles WHERE owner=?", (owner,))
    return {
        "songs": [_training_song_out(s) for s in songs],
        "profile": _style_profile_out(prof),
    }


class AddLibrarySongIn(BaseModel):
    song_id: str


@router.post("/api/profile/ai-training/add-library-song")
async def add_library_song_to_training(payload: AddLibrarySongIn, request: Request):
    owner = request.state.user["account_id"]
    song = db.one("SELECT * FROM songs WHERE id=? AND owner=?", (payload.song_id, owner))
    if not song or song["status"] != "done" or not song.get("file"):
        raise HTTPException(404, "Fertiger Song nicht gefunden.")
    src = db.songs_dir() / song["file"]
    if not src.is_file():
        raise HTTPException(404, "Audiodatei nicht gefunden.")

    tid = uuid.uuid4().hex[:12]
    dst = db.training_dir() / f"{tid}{src.suffix or '.wav'}"
    shutil.copy2(src, dst)

    acoustics = await asyncio.to_thread(_analyze_song_acoustics, dst)
    meta = json.loads(song["result_meta"]) if song.get("result_meta") else {}
    bpm = float(meta.get("bpm") or acoustics["bpm"] or 120.0)
    keyscale = str(meta.get("keyscale") or acoustics["keyscale"] or "")
    style_tags = str(song.get("caption") or "").strip()[:300]
    lyrics_excerpt = str(song.get("lyrics") or "").strip()[:400]
    audio_codes = str(meta.get("audio_codes") or "")
    title = (song.get("title") or style_tags[:50] or f"Song {song['id']}").strip()[:120]

    db.execute(
        """
        INSERT INTO artist_training_songs(
            id, owner, song_id, title, file_path, duration, bpm, keyscale, energy,
            brightness_hz, beat_punch, vocal_ratio, style_tags, lyrics_excerpt, audio_codes, analysis_json, created_at
        ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
        """,
        (
            tid, owner, song["id"], title, str(dst), acoustics["duration"], bpm, keyscale,
            acoustics["energy"], acoustics["brightness_hz"], acoustics["beat_punch"], acoustics["vocal_ratio"],
            style_tags, lyrics_excerpt, audio_codes, json.dumps(acoustics), _now(),
        ),
    )
    return _training_song_out(db.one("SELECT * FROM artist_training_songs WHERE id=?", (tid,)))


@router.post("/api/profile/ai-training/upload")
async def upload_training_song(
    request: Request,
    file: UploadFile = File(...),
    title: str = Form(""),
    style_tags: str = Form(""),
):
    owner = request.state.user["account_id"]
    raw = await file.read()
    if not raw:
        raise HTTPException(400, "Datei ist leer.")
    if len(raw) > MAX_AUDIO_UPLOAD:
        raise HTTPException(413, "Audiodatei darf maximal 80 MB groß sein.")
    ext = Path(file.filename or "song.wav").suffix.lower()
    if ext not in ALLOWED_AUDIO_EXTS:
        raise HTTPException(415, "Bitte WAV, MP3, FLAC, M4A oder OGG hochladen.")

    tid = uuid.uuid4().hex[:12]
    dst = db.training_dir() / f"{tid}{ext}"
    dst.write_bytes(raw)

    acoustics = await asyncio.to_thread(_analyze_song_acoustics, dst)

    # Optional: ACE-Step /understand für tiefere Stil- & Lyrics-Erkennung
    ace_caption = ""
    ace_codes = ""
    ace_lyrics = ""
    try:
        engine = make_engine(db.get_settings())
        res = await engine.analyze(raw, file.filename or dst.name)
        if isinstance(res, dict):
            ace_caption = str(res.get("caption") or "").strip()
            ace_codes = str(res.get("audio_codes") or "").strip()
            ace_lyrics = str(res.get("lyrics") or "").strip()
            if res.get("bpm"):
                acoustics["bpm"] = float(res["bpm"])
            if res.get("keyscale"):
                acoustics["keyscale"] = str(res["keyscale"])
    except Exception:
        pass

    clean_title = title.strip()[:120] or Path(file.filename or "Mein Song").stem[:120]
    merged_tags = ", ".join(p for p in (style_tags.strip(), ace_caption) if p)[:320]

    db.execute(
        """
        INSERT INTO artist_training_songs(
            id, owner, song_id, title, file_path, duration, bpm, keyscale, energy,
            brightness_hz, beat_punch, vocal_ratio, style_tags, lyrics_excerpt, audio_codes, analysis_json, created_at
        ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
        """,
        (
            tid, owner, None, clean_title, str(dst), acoustics["duration"], acoustics["bpm"], acoustics["keyscale"],
            acoustics["energy"], acoustics["brightness_hz"], acoustics["beat_punch"], acoustics["vocal_ratio"],
            merged_tags, ace_lyrics[:400], ace_codes, json.dumps(acoustics), _now(),
        ),
    )
    return _training_song_out(db.one("SELECT * FROM artist_training_songs WHERE id=?", (tid,)))


@router.delete("/api/profile/ai-training/songs/{tid}")
def delete_training_song(tid: str, request: Request):
    owner = request.state.user["account_id"]
    row = db.one("SELECT * FROM artist_training_songs WHERE id=? AND owner=?", (tid, owner))
    if not row:
        raise HTTPException(404, "Trainings-Song nicht gefunden.")
    Path(row["file_path"]).unlink(missing_ok=True)
    db.execute("DELETE FROM artist_training_songs WHERE id=? AND owner=?", (tid, owner))
    return {"deleted": True}


class TrainSettingsIn(BaseModel):
    use_by_default: bool | None = None
    custom_notes: str | None = None


@router.patch("/api/profile/ai-training/settings")
def patch_training_settings(payload: TrainSettingsIn, request: Request):
    owner = request.state.user["account_id"]
    prof = db.one("SELECT * FROM artist_style_profiles WHERE owner=?", (owner,))
    if not prof:
        raise HTTPException(404, "Noch kein trainiertes Stilprofil vorhanden. Bitte zuerst mindestens 1 Song trainieren.")
    use_def = int(payload.use_by_default) if payload.use_by_default is not None else prof["use_by_default"]
    notes = payload.custom_notes.strip()[:500] if payload.custom_notes is not None else prof["custom_notes"]
    db.execute(
        "UPDATE artist_style_profiles SET use_by_default=?, custom_notes=? WHERE owner=?",
        (use_def, notes, owner),
    )
    return _style_profile_out(db.one("SELECT * FROM artist_style_profiles WHERE owner=?", (owner,)))


@router.post("/api/profile/ai-training/train")
async def train_artist_profile(request: Request):
    """Analysiert alle Trainings-Songs und lernt Melodie-, Beat-, Stimm- & Stil-DNA des Künstlers."""
    owner = request.state.user["account_id"]
    songs = db.query("SELECT * FROM artist_training_songs WHERE owner=? ORDER BY created_at DESC", (owner,))
    if not songs:
        raise HTTPException(422, "Bitte füge zuerst mindestens einen eigenen Song zum Training hinzu.")

    bpms = [float(s["bpm"]) for s in songs if float(s.get("bpm") or 0) > 40]
    avg_bpm = round(float(np.mean(bpms)), 1) if bpms else 120.0
    bpm_range = f"{int(round(min(bpms)))}–{int(round(max(bpms)))} BPM" if bpms else "110–130 BPM"

    keys = [str(s["keyscale"]).strip() for s in songs if str(s.get("keyscale") or "").strip()]
    top_keys = ", ".join(k for k, _ in Counter(keys).most_common(3)) or "C Minor"

    avg_energy = float(np.mean([float(s.get("energy") or 0.5) for s in songs]))
    avg_bright = float(np.mean([float(s.get("brightness_hz") or 1800) for s in songs]))
    avg_punch = float(np.mean([float(s.get("beat_punch") or 0.5) for s in songs]))
    avg_vocal = float(np.mean([float(s.get("vocal_ratio") or 0.45) for s in songs]))

    # Häufigste Stil-Tags sammeln
    tag_counter: Counter[str] = Counter()
    for s in songs:
        for tok in re.split(r"[,;/]+", str(s.get("style_tags") or "")):
            clean = tok.strip()
            if 2 <= len(clean) <= 45:
                tag_counter[clean.lower()] += 1
    top_tags = [t for t, _ in tag_counter.most_common(8)]
    signature_style = ", ".join(top_tags) if top_tags else "modern polished studio production"

    # Melodie-, Beat- & Stimm-Profile ableiten
    if avg_bright < 1500:
        melody_profile = "warme, atmosphärische Melodien mit tiefem Charakter"
        melody_en = "warm atmospheric melodic hooks, rich harmonic depth"
    elif avg_bright < 2400:
        melody_profile = "eingängige, ausgewogene Hook-Melodien mit klarem Aufbau"
        melody_en = "catchy balanced melodic hooks, clear modern arrangement"
    else:
        melody_profile = "helle, treibende Lead-Melodien mit strahlenden Höhen"
        melody_en = "bright soaring lead melodies, crisp shimmering highs"

    if avg_punch >= 0.65:
        beat_profile = f"druckvoller, treibender Beat ({bpm_range}, starker Punch & Bass)"
        beat_en = "punchy tight drums, deep driving bass groove"
    elif avg_punch >= 0.42:
        beat_profile = f"grooviger, rhythmisch klarer Beat ({bpm_range})"
        beat_en = "clean rhythmic groove, balanced punchy percussion"
    else:
        beat_profile = f"sanfter, organischer Rhythmus ({bpm_range})"
        beat_en = "smooth organic rhythm, gentle warm percussion"

    if avg_vocal >= 0.55:
        vocal_style_profile = "präsenter, tragender Lead-Gesang im Vordergrund"
        vocal_en = "prominent expressive lead vocals upfront in the mix"
    elif avg_vocal >= 0.35:
        vocal_style_profile = "ausgewogene Balance zwischen Gesang & Instrumental"
        vocal_en = "well-balanced vocals blending seamlessly with the beat"
    else:
        vocal_style_profile = "instrumental-betonter Aufbau mit dezenten Vocals"
        vocal_en = "instrument-forward arrangement with subtle atmospheric vocals"

    structure_pattern = "Intro -> Verse -> Pre-Chorus -> Catchy Chorus -> Verse 2 -> Chorus -> Bridge -> Final Chorus"
    prompt_prefix = ", ".join(p for p in (signature_style, melody_en, beat_en, vocal_en) if p)[:420]

    # Optional: Lokales LLM verfeinert den Prompt-Prefix zu einer kohärenten musikalischen DNA
    try:
        refined, _ = await _collect_llm_text(
            [
                {
                    "role": "system",
                    "content": (
                        "You synthesize a concise English music-generation style prompt (max 35 words, comma-separated tags) "
                        "for ACE-Step based on an artist's analyzed songs. Return ONLY the comma-separated style tags."
                    ),
                },
                {
                    "role": "user",
                    "content": (
                        f"Songs analyzed: {len(songs)}\n"
                        f"Tags: {signature_style}\nAvg BPM: {avg_bpm} ({bpm_range})\nKeys: {top_keys}\n"
                        f"Energy: {avg_energy:.2f}, Beat punch: {avg_punch:.2f}, Brightness: {avg_bright:.0f}Hz, Vocal ratio: {avg_vocal:.2f}"
                    ),
                },
            ]
        )
        if refined and 12 <= len(refined) <= 320 and "\n" not in refined:
            prompt_prefix = refined.strip().strip('"')
    except Exception:
        pass

    existing = db.one("SELECT custom_notes, use_by_default FROM artist_style_profiles WHERE owner=?", (owner,))
    custom_notes = existing["custom_notes"] if existing else ""
    use_def = existing["use_by_default"] if existing else 1
    profile_json = json.dumps(
        {
            "avg_energy": round(avg_energy, 3),
            "avg_brightness_hz": round(avg_bright, 1),
            "avg_beat_punch": round(avg_punch, 3),
            "avg_vocal_ratio": round(avg_vocal, 3),
            "top_tags": top_tags,
        }
    )

    db.execute(
        """
        INSERT INTO artist_style_profiles(
            owner, song_count, avg_bpm, bpm_range, dominant_keys, signature_style,
            melody_profile, beat_profile, vocal_style_profile, structure_pattern,
            prompt_prefix, custom_notes, use_by_default, trained_at, profile_json
        ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
        ON CONFLICT(owner) DO UPDATE SET
            song_count=excluded.song_count,
            avg_bpm=excluded.avg_bpm,
            bpm_range=excluded.bpm_range,
            dominant_keys=excluded.dominant_keys,
            signature_style=excluded.signature_style,
            melody_profile=excluded.melody_profile,
            beat_profile=excluded.beat_profile,
            vocal_style_profile=excluded.vocal_style_profile,
            structure_pattern=excluded.structure_pattern,
            prompt_prefix=excluded.prompt_prefix,
            trained_at=excluded.trained_at,
            profile_json=excluded.profile_json
        """,
        (
            owner, len(songs), avg_bpm, bpm_range, top_keys, signature_style,
            melody_profile, beat_profile, vocal_style_profile, structure_pattern,
            prompt_prefix, custom_notes, use_def, _now(), profile_json,
        ),
    )
    return _style_profile_out(db.one("SELECT * FROM artist_style_profiles WHERE owner=?", (owner,)))


# ---------------------------------------------------------------- Eigene Stimme analysieren & verwenden (Punkt 6)

def _voice_out(r: dict) -> dict:
    test_path = str(r.get("test_audio_path") or "")
    has_test = bool(test_path and Path(test_path).is_file())
    return {
        "id": r["id"],
        "name": r["name"],
        "duration": r.get("duration", 0),
        "voiced_seconds": r.get("voiced_seconds", 0),
        "quality_score": r.get("quality_score", 0),
        "f0_mean_hz": r.get("f0_mean_hz", 0),
        "f0_min_hz": r.get("f0_min_hz", 0),
        "f0_max_hz": r.get("f0_max_hz", 0),
        "voice_type": r.get("voice_type", ""),
        "timbre_desc": r.get("timbre_desc", ""),
        "brightness_hz": r.get("brightness_hz", 0),
        "formants": json.loads(r.get("formants_json") or "[]"),
        "vocal_prompt_tags": r.get("vocal_prompt_tags", ""),
        "has_test_audio": has_test,
        "test_audio_url": f"/api/profile/voice/{r['id']}/test-audio" if has_test else "",
        "test_text": r.get("test_text", "") if has_test else "",
        "is_active": bool(r.get("is_active", 0)),
        "created_at": r["created_at"],
    }


@router.get("/api/profile/voice/status")
def voice_cloning_status(request: Request):
    st = voice_clone.voice_clone_status()
    return {
        **st,
        "test_sentences": VOICE_TEST_SENTENCES,
    }


@router.get("/api/profile/voice")
def list_voice_profiles(request: Request):
    owner = request.state.user["account_id"]
    rows = db.query("SELECT * FROM voice_profiles WHERE owner=? ORDER BY created_at DESC", (owner,))
    return {
        "voices": [_voice_out(r) for r in rows],
        "cloning": voice_clone.voice_clone_status(),
    }


@router.post("/api/profile/voice/analyze")
async def analyze_and_save_voice(
    request: Request,
    file: UploadFile = File(...),
    name: str = Form(""),
):
    owner = request.state.user["account_id"]
    raw = await file.read()
    if not raw or len(raw) < 256:
        raise HTTPException(422, "Die Stimmprobe ist leer.")
    if len(raw) > MAX_AUDIO_UPLOAD:
        raise HTTPException(413, "Die Stimmprobe darf maximal 80 MB groß sein.")
    ext = Path(file.filename or "voice.wav").suffix.lower()
    if ext not in ALLOWED_AUDIO_EXTS:
        ext = ".wav"

    vid = uuid.uuid4().hex[:12]
    dst = db.voice_dir() / f"{vid}{ext}"
    clean_dst = db.voice_dir() / f"{vid}_clean.wav"
    dst.write_bytes(raw)

    try:
        info = await asyncio.to_thread(_analyze_voice_sample, dst, clean_dst)
    except HTTPException:
        dst.unlink(missing_ok=True)
        clean_dst.unlink(missing_ok=True)
        raise
    except Exception as exc:
        dst.unlink(missing_ok=True)
        clean_dst.unlink(missing_ok=True)
        raise HTTPException(422, f"Stimmprobe konnte nicht analysiert werden: {exc}") from exc

    clean_path_str = str(clean_dst) if clean_dst.is_file() else str(dst)
    clean_name = name.strip()[:80] or f"Meine Stimme ({info['voice_type']})"
    with db.transaction() as con:
        con.execute("UPDATE voice_profiles SET is_active=0 WHERE owner=?", (owner,))
        con.execute(
            """
            INSERT INTO voice_profiles(
                id, owner, name, file_path, clean_ref_path, duration, voiced_seconds, quality_score,
                f0_mean_hz, f0_min_hz, f0_max_hz, voice_type, timbre_desc, brightness_hz,
                formants_json, spectral_envelope_json, vocal_prompt_tags, is_active, created_at
            ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
            """,
            (
                vid, owner, clean_name, str(dst), clean_path_str, info["duration"],
                info["voiced_seconds"], info["quality_score"], info["f0_mean_hz"],
                info["f0_min_hz"], info["f0_max_hz"], info["voice_type"], info["timbre_desc"],
                info["brightness_hz"], json.dumps(info["formants"]),
                json.dumps(info["spectral_envelope"]), info["vocal_prompt_tags"], 1, _now(),
            ),
        )
    out = _voice_out(db.one("SELECT * FROM voice_profiles WHERE id=?", (vid,)))
    out["cloning"] = voice_clone.voice_clone_status()
    return out


class VoiceTestSpeechIn(BaseModel):
    text: str = Field("", max_length=600)
    language: str = Field("de", max_length=8)
    exaggeration: float = Field(0.48, ge=0.1, le=1.2)
    cfg_weight: float = Field(0.55, ge=0.1, le=1.0)


@router.post("/api/profile/voice/{vid}/test-speech")
async def generate_voice_test_speech(vid: str, payload: VoiceTestSpeechIn, request: Request):
    """Spricht einen neuen, noch nicht vorgelesenen Test-Text mit der analysierten eigenen Stimme."""
    owner = request.state.user["account_id"]
    row = db.one("SELECT * FROM voice_profiles WHERE id=? AND owner=?", (vid, owner))
    if not row:
        raise HTTPException(404, "Stimmprofil nicht gefunden.")

    ref_path = Path(row.get("clean_ref_path") or row["file_path"])
    if not ref_path.is_file():
        ref_path = Path(row["file_path"])
    if not ref_path.is_file():
        raise HTTPException(404, "Referenz-Stimmdatei fehlt. Bitte Stimme erneut aufnehmen.")

    prev_text = str(row.get("test_text") or "").strip()
    test_text = payload.text.strip()
    if not test_text:
        # Immer einen anderen neuen Test-Text wählen als beim vorherigen Durchlauf
        candidates = [s for s in VOICE_TEST_SENTENCES if s != prev_text] or VOICE_TEST_SENTENCES
        idx = abs(hash(f"{vid}:{prev_text}:{datetime.now().timestamp():.0f}")) % len(candidates)
        test_text = candidates[idx]

    out_wav = db.voice_dir() / f"{vid}_test.wav"
    try:
        meta = await asyncio.to_thread(
            voice_clone.clone_speak,
            ref_path,
            test_text,
            out_wav,
            language=payload.language or "de",
            exaggeration=payload.exaggeration,
            cfg_weight=payload.cfg_weight,
        )
    except voice_clone.VoiceCloneError as exc:
        raise HTTPException(503, str(exc)) from exc

    db.execute(
        "UPDATE voice_profiles SET test_audio_path=?, test_text=? WHERE id=? AND owner=?",
        (str(out_wav), test_text, vid, owner),
    )
    ts = int(datetime.now().timestamp())
    return {
        "ok": True,
        "id": vid,
        "name": row["name"],
        "text": test_text,
        "audio_url": f"/api/profile/voice/{vid}/test-audio?t={ts}",
        **meta,
    }


@router.get("/api/profile/voice/{vid}/test-audio")
def get_voice_test_audio(vid: str, request: Request):
    owner = request.state.user["account_id"]
    row = db.one("SELECT * FROM voice_profiles WHERE id=? AND owner=?", (vid, owner))
    if not row:
        raise HTTPException(404, "Stimmprofil nicht gefunden.")
    p = Path(row.get("test_audio_path") or "")
    if not p.is_file():
        raise HTTPException(404, "Noch keine Stimm-Testdatei erzeugt.")
    return Response(content=p.read_bytes(), media_type="audio/wav", headers={"Cache-Control": "no-store"})


@router.get("/api/profile/voice/{vid}/ref-audio")
def get_voice_ref_audio(vid: str, request: Request):
    owner = request.state.user["account_id"]
    row = db.one("SELECT * FROM voice_profiles WHERE id=? AND owner=?", (vid, owner))
    if not row:
        raise HTTPException(404, "Stimmprofil nicht gefunden.")
    p = Path(row.get("clean_ref_path") or row["file_path"])
    if not p.is_file():
        raise HTTPException(404, "Referenzdatei nicht gefunden.")
    return Response(content=p.read_bytes(), media_type="audio/wav", headers={"Cache-Control": "no-store"})


@router.put("/api/profile/voice/{vid}/activate")
def activate_voice_profile(vid: str, request: Request):
    owner = request.state.user["account_id"]
    with db.transaction() as con:
        con.execute("UPDATE voice_profiles SET is_active=0 WHERE owner=?", (owner,))
        if vid != "none":
            changed = con.execute("UPDATE voice_profiles SET is_active=1 WHERE id=? AND owner=?", (vid, owner)).rowcount
            if not changed:
                raise HTTPException(404, "Stimmprofil nicht gefunden.")
    return list_voice_profiles(request)


class VoiceRenameIn(BaseModel):
    name: str = Field(..., min_length=1, max_length=80)


@router.patch("/api/profile/voice/{vid}")
def rename_voice_profile(vid: str, payload: VoiceRenameIn, request: Request):
    owner = request.state.user["account_id"]
    if not db.execute("UPDATE voice_profiles SET name=? WHERE id=? AND owner=?", (payload.name.strip()[:80], vid, owner)):
        raise HTTPException(404, "Stimmprofil nicht gefunden.")
    return _voice_out(db.one("SELECT * FROM voice_profiles WHERE id=?", (vid,)))


@router.delete("/api/profile/voice/{vid}")
def delete_voice_profile(vid: str, request: Request):
    owner = request.state.user["account_id"]
    row = db.one("SELECT * FROM voice_profiles WHERE id=? AND owner=?", (vid, owner))
    if not row:
        raise HTTPException(404, "Stimmprofil nicht gefunden.")
    Path(row["file_path"]).unlink(missing_ok=True)
    for extra_col in ("clean_ref_path", "test_audio_path"):
        p_str = str(row.get(extra_col) or "")
        if p_str:
            Path(p_str).unlink(missing_ok=True)
    db.execute("DELETE FROM voice_profiles WHERE id=? AND owner=?", (vid, owner))
    return {"deleted": True}


# ---------------------------------------------------------------- Konditionierung für Song-Generierung

def apply_artist_and_voice_conditioning(
    owner: str,
    caption: str,
    params: dict,
    *,
    use_artist_profile: bool = False,
    use_voice_profile: bool = False,
    is_instrumental: bool = False,
    style_profile_id: str = "",
) -> tuple[str, dict]:
    """Reichert Caption & Synthese-Parameter mit dem gewählten/zugewiesenen Melodie-Stilprofil und/oder Stimmprofil an."""
    extra_parts: list[str] = []
    out_params = dict(params)

    # 1) Benanntes/zugewiesenes Stil- & Melodie-Profil (explizit gewählt ODER als Standard zugewiesen)
    chosen_preset = None
    if style_profile_id:
        chosen_preset = db.one(
            "SELECT * FROM melody_profiles WHERE id=? AND (assigned_owner=? OR created_by=? OR assigned_owner='')",
            (style_profile_id, owner, owner),
        )
    elif use_artist_profile:
        chosen_preset = db.one(
            "SELECT * FROM melody_profiles WHERE assigned_owner=? AND is_default=1 AND song_count>0 ORDER BY trained_at DESC LIMIT 1",
            (owner,),
        )
        if not chosen_preset:
            chosen_preset = db.one(
                "SELECT * FROM melody_profiles WHERE assigned_owner=? AND song_count>0 ORDER BY trained_at DESC LIMIT 1",
                (owner,),
            )

    if chosen_preset and (chosen_preset.get("prompt_prefix") or chosen_preset.get("song_count", 0) > 0):
        if chosen_preset.get("prompt_prefix"):
            extra_parts.append(chosen_preset["prompt_prefix"])
        if chosen_preset.get("custom_notes"):
            extra_parts.append(chosen_preset["custom_notes"][:180])
        if not out_params.get("bpm") and chosen_preset.get("avg_bpm"):
            out_params["bpm"] = int(round(float(chosen_preset["avg_bpm"])))
        if not out_params.get("keyscale") and chosen_preset.get("dominant_keys"):
            first_key = chosen_preset["dominant_keys"].split(",")[0].strip()
            if first_key:
                out_params["keyscale"] = first_key
        out_params["applied_style_profile_id"] = chosen_preset["id"]
        out_params["applied_style_profile_name"] = chosen_preset["name"]
        out_params["applied_artist_profile"] = True
    elif use_artist_profile:
        prof = db.one("SELECT * FROM artist_style_profiles WHERE owner=?", (owner,))
        if prof and prof.get("song_count", 0) > 0:
            if prof.get("prompt_prefix"):
                extra_parts.append(prof["prompt_prefix"])
            if not out_params.get("bpm") and prof.get("avg_bpm"):
                out_params["bpm"] = int(round(float(prof["avg_bpm"])))
            if not out_params.get("keyscale") and prof.get("dominant_keys"):
                first_key = prof["dominant_keys"].split(",")[0].strip()
                if first_key:
                    out_params["keyscale"] = first_key
            out_params["applied_artist_profile"] = True

    if use_voice_profile and not is_instrumental:
        voice = db.one("SELECT * FROM voice_profiles WHERE owner=? AND is_active=1", (owner,))
        if not voice:
            voice = db.one("SELECT * FROM voice_profiles WHERE owner=? ORDER BY created_at DESC LIMIT 1", (owner,))
        if voice:
            if voice.get("vocal_prompt_tags"):
                extra_parts.append(voice["vocal_prompt_tags"])
            try:
                env = json.loads(voice.get("spectral_envelope_json") or "[]")
                if env:
                    out_params["voice_target_envelope"] = env
            except Exception:
                pass
            ref_path = str(voice.get("clean_ref_path") or voice.get("file_path") or "")
            if ref_path and Path(ref_path).is_file():
                out_params["voice_ref_path"] = ref_path
            if voice.get("f0_mean_hz"):
                out_params["voice_target_f0_hz"] = float(voice["f0_mean_hz"])
            out_params["voice_profile_id"] = voice["id"]
            out_params["voice_profile_name"] = voice["name"]

    if extra_parts:
        merged = ", ".join(p for p in [caption, *extra_parts] if p and p.strip())
        return merged, out_params
    return caption, out_params


# ---------------------------------------------------------------- Bild-KI Training (ChatGPT-Stilbilder & Eigenes Aussehen)

MAX_IMAGE_REF_BYTES = 12 * 1024 * 1024


def _detect_img_fmt(data: bytes) -> tuple[str, str]:
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "png", "image/png"
    if data.startswith(b"\xff\xd8\xff"):
        return "jpg", "image/jpeg"
    if len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "webp", "image/webp"
    raise HTTPException(415, "Bitte ein PNG-, JPEG- oder WebP-Bild hochladen.")


def _analyze_image_aesthetics(raw: bytes) -> dict:
    """Analysiert Farben, Helligkeit, Kontrast & Sättigung eines Referenzbildes (z. B. ChatGPT-Cover)."""
    with Image.open(io.BytesIO(raw)) as im:
        im = ImageOps.exif_transpose(im).convert("RGB")
        small = im.resize((128, 128), Image.Resampling.BILINEAR)
        arr = np.asarray(small, dtype=np.float32) / 255.0

        # Helligkeit (Luma) & Kontrast
        luma = 0.299 * arr[:, :, 0] + 0.587 * arr[:, :, 1] + 0.114 * arr[:, :, 2]
        brightness = round(float(np.mean(luma)), 3)
        contrast = round(float(np.std(luma) * 2.5), 3)

        # Sättigung
        cmax = np.max(arr, axis=2)
        cmin = np.min(arr, axis=2)
        sat = np.where(cmax > 1e-4, (cmax - cmin) / np.maximum(cmax, 1e-4), 0.0)
        saturation = round(float(np.mean(sat)), 3)

        # Dominante Farbpalette (4 quantisierte Farben)
        pal_im = small.quantize(colors=4, method=Image.Quantize.MEDIANCUT).convert("RGB")
        colors = pal_im.getcolors(maxcolors=16384) or []
        colors.sort(key=lambda x: x[0], reverse=True)
        palette = [f"#{r:02x}{g:02x}{b:02x}" for _, (r, g, b) in colors[:4]]

        # Farbtemperatur (warm vs. kühl)
        r_mean = float(np.mean(arr[:, :, 0]))
        b_mean = float(np.mean(arr[:, :, 2]))
        tags = []
        if brightness < 0.36:
            tags.append("dark moody cinematic lighting")
        elif brightness > 0.65:
            tags.append("bright clean editorial daylight")
        else:
            tags.append("balanced dramatic studio lighting")
        if contrast >= 0.58:
            tags.append("high-contrast chiaroscuro depth")
        else:
            tags.append("smooth atmospheric tonal grading")
        if saturation >= 0.48:
            tags.append("vibrant saturated rich color palette")
        elif saturation <= 0.22:
            tags.append("muted filmic desaturated tones")
        else:
            tags.append("harmonious modern streaming color grading")
        if r_mean - b_mean > 0.08:
            tags.append("warm golden amber undertones")
        elif b_mean - r_mean > 0.08:
            tags.append("cool cyan indigo twilight undertones")

        return {
            "palette": palette,
            "brightness": brightness,
            "contrast": contrast,
            "saturation": saturation,
            "style_tags": ", ".join(tags),
        }


def _img_ref_out(r: dict) -> dict:
    return {
        "id": r["id"],
        "kind": r["kind"],
        "title": r["title"],
        "notes": r.get("notes", ""),
        "palette": json.loads(r.get("palette_json") or "[]"),
        "brightness": r.get("brightness", 0.5),
        "contrast": r.get("contrast", 0.5),
        "saturation": r.get("saturation", 0.5),
        "style_tags": r.get("style_tags", ""),
        "thumb_url": f"/api/profile/visual-training/refs/{r['id']}/thumb",
        "created_at": r["created_at"],
    }


def _visual_profile_out(r: dict | None) -> dict | None:
    if not r:
        return None
    return {
        "style_count": r.get("style_count", 0),
        "person_count": r.get("person_count", 0),
        "person_description": r.get("person_description", ""),
        "use_profile_avatar": bool(r.get("use_profile_avatar", 1)),
        "color_palette_desc": r.get("color_palette_desc", ""),
        "lighting_desc": r.get("lighting_desc", ""),
        "composition_desc": r.get("composition_desc", ""),
        "style_prompt_prefix": r.get("style_prompt_prefix", ""),
        "person_prompt_prefix": r.get("person_prompt_prefix", ""),
        "use_by_default": bool(r.get("use_by_default", 1)),
        "trained_at": r.get("trained_at", ""),
    }


@router.get("/api/profile/visual-training")
def get_visual_training(request: Request):
    owner = request.state.user["account_id"]
    rows = db.query("SELECT * FROM artist_image_refs WHERE owner=? ORDER BY created_at DESC LIMIT 60", (owner,))
    prof = db.one("SELECT * FROM artist_visual_profiles WHERE owner=?", (owner,))
    av = db.one("SELECT avatar IS NOT NULL AS has_avatar FROM profiles JOIN users USING(username) WHERE users.account_id=?", (owner,))
    return {
        "style_refs": [_img_ref_out(r) for r in rows if r["kind"] == "style"],
        "person_refs": [_img_ref_out(r) for r in rows if r["kind"] == "person"],
        "profile": _visual_profile_out(prof),
        "has_avatar": bool(av and av.get("has_avatar")),
    }


@router.post("/api/profile/visual-training/upload")
async def upload_visual_training_ref(
    request: Request,
    file: UploadFile = File(...),
    kind: str = Form("style"),
    title: str = Form(""),
    notes: str = Form(""),
):
    owner = request.state.user["account_id"]
    k = "person" if kind == "person" else "style"
    raw = await file.read(MAX_IMAGE_REF_BYTES + 1)
    if not raw:
        raise HTTPException(400, "Bilddatei ist leer.")
    if len(raw) > MAX_IMAGE_REF_BYTES:
        raise HTTPException(413, "Das Referenzbild darf maximal 12 MB groß sein.")
    ext, mime = _detect_img_fmt(raw)

    aesthetics = await asyncio.to_thread(_analyze_image_aesthetics, raw)
    rid = uuid.uuid4().hex[:12]
    dst = db.visual_dir() / f"{rid}.{ext}"
    dst.write_bytes(raw)

    clean_title = title.strip()[:100] or Path(file.filename or ("Mein Foto" if k == "person" else "ChatGPT Stil-Bild")).stem[:100]
    db.execute(
        """
        INSERT INTO artist_image_refs(
            id, owner, kind, title, notes, file_path, ext, mime,
            palette_json, brightness, contrast, saturation, style_tags, created_at
        ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)
        """,
        (
            rid, owner, k, clean_title, notes.strip()[:300], str(dst), ext, mime,
            json.dumps(aesthetics["palette"]), aesthetics["brightness"], aesthetics["contrast"],
            aesthetics["saturation"], aesthetics["style_tags"], _now(),
        ),
    )
    return _img_ref_out(db.one("SELECT * FROM artist_image_refs WHERE id=?", (rid,)))


@router.get("/api/profile/visual-training/refs/{rid}/thumb")
def get_visual_ref_thumb(rid: str, request: Request):
    owner = request.state.user["account_id"]
    row = db.one("SELECT file_path, mime FROM artist_image_refs WHERE id=? AND owner=?", (rid, owner))
    if not row:
        raise HTTPException(404)
    p = Path(row["file_path"])
    if not p.is_file():
        raise HTTPException(404)
    return Response(p.read_bytes(), media_type=row.get("mime") or "image/png")


@router.delete("/api/profile/visual-training/refs/{rid}")
def delete_visual_ref(rid: str, request: Request):
    owner = request.state.user["account_id"]
    row = db.one("SELECT file_path FROM artist_image_refs WHERE id=? AND owner=?", (rid, owner))
    if not row:
        raise HTTPException(404, "Referenzbild nicht gefunden.")
    Path(row["file_path"]).unlink(missing_ok=True)
    db.execute("DELETE FROM artist_image_refs WHERE id=? AND owner=?", (rid, owner))
    return {"deleted": True}


class VisualTrainIn(BaseModel):
    person_description: str = Field("", max_length=600)
    use_profile_avatar: bool = True
    use_by_default: bool = True


@router.post("/api/profile/visual-training/train")
async def train_visual_profile(payload: VisualTrainIn, request: Request):
    """Trainiert die Bild-KI auf die hochgeladenen ChatGPT-Stilbilder & das eigene Aussehen (Profildaten + Fotos)."""
    owner = request.state.user["account_id"]
    refs = db.query("SELECT * FROM artist_image_refs WHERE owner=? ORDER BY created_at DESC", (owner,))
    style_refs = [r for r in refs if r["kind"] == "style"]
    person_refs = [r for r in refs if r["kind"] == "person"]

    prof_row = db.one(
        "SELECT COALESCE(profiles.display_name, users.username) AS display_name, "
        "COALESCE(profiles.bio, '') AS bio, profiles.avatar IS NOT NULL AS has_avatar "
        "FROM users LEFT JOIN profiles USING(username) WHERE users.account_id=?",
        (owner,),
    )
    has_avatar = bool(prof_row and prof_row.get("has_avatar"))
    person_desc = payload.person_description.strip()

    if not style_refs and not person_refs and not person_desc and not (payload.use_profile_avatar and has_avatar):
        raise HTTPException(
            422,
            "Bitte lade mindestens ein ChatGPT-/Stil-Referenzbild oder ein Foto von dir hoch (oder trage eine Aussehen-Beschreibung ein).",
        )

    # Stil-Merkmale aus allen hochgeladenen Stil-Referenzbildern bündeln
    if style_refs:
        avg_b = float(np.mean([float(r.get("brightness") or 0.5) for r in style_refs]))
        avg_c = float(np.mean([float(r.get("contrast") or 0.5) for r in style_refs]))
        avg_s = float(np.mean([float(r.get("saturation") or 0.5) for r in style_refs]))
        all_pal = []
        notes_list = []
        tag_counts: Counter[str] = Counter()
        for r in style_refs:
            all_pal.extend(json.loads(r.get("palette_json") or "[]")[:2])
            if r.get("notes"):
                notes_list.append(r["notes"].strip())
            for tk in str(r.get("style_tags") or "").split(","):
                if tk.strip():
                    tag_counts[tk.strip()] += 1
        top_tags = [t for t, _ in tag_counts.most_common(5)]
        color_desc = f"Farbpalette {', '.join(all_pal[:6])} (Sättigung {int(avg_s * 100)} %)"
        lighting_desc = (
            "Dunkles, stimmungsvolles Kino-Licht" if avg_b < 0.36
            else ("Helles, klares Editorial-Licht" if avg_b > 0.65 else "Dramatisches Studio-Licht mit Tiefe")
        )
        comp_desc = "Hoher Kontrast & markante Silhouette" if avg_c >= 0.58 else "Weiche atmosphärische Übergänge"
        style_prefix = ", ".join(p for p in (*top_tags, *notes_list[:3]) if p)[:420]
    else:
        color_desc = "Automatisch passend zum Song"
        lighting_desc = "Modernes Studio-Licht"
        comp_desc = "Klare Album-Cover-Komposition"
        style_prefix = ""

    # Personen-/Aussehen-Prompt aus Profildaten + Fotos
    person_bits = []
    if person_refs or (payload.use_profile_avatar and has_avatar):
        person_bits.append(
            "Preserve the exact facial features, likeness, hair, and identity of the person shown in the reference portrait photo"
        )
    if person_desc:
        person_bits.append(f"Person appearance details: {person_desc}")
    person_prefix = ". ".join(person_bits)[:420]

    # Optional: Lokales LLM poliert den Stil-Prompt
    if style_prefix:
        try:
            refined, _ = await _collect_llm_text(
                [
                    {
                        "role": "system",
                        "content": (
                            "Synthesize a concise English visual art-direction prompt (max 35 words) for an album cover image generator "
                            "matching the user's reference style. Return ONLY the art-direction prompt."
                        ),
                    },
                    {"role": "user", "content": f"Reference style traits: {style_prefix}\nColor palette: {color_desc}"},
                ]
            )
            if refined and 10 <= len(refined) <= 320 and "\n" not in refined:
                style_prefix = refined.strip().strip('"')
        except Exception:
            pass

    db.execute(
        """
        INSERT INTO artist_visual_profiles(
            owner, style_count, person_count, person_description, use_profile_avatar,
            color_palette_desc, lighting_desc, composition_desc, style_prompt_prefix,
            person_prompt_prefix, use_by_default, trained_at
        ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)
        ON CONFLICT(owner) DO UPDATE SET
            style_count=excluded.style_count,
            person_count=excluded.person_count,
            person_description=excluded.person_description,
            use_profile_avatar=excluded.use_profile_avatar,
            color_palette_desc=excluded.color_palette_desc,
            lighting_desc=excluded.lighting_desc,
            composition_desc=excluded.composition_desc,
            style_prompt_prefix=excluded.style_prompt_prefix,
            person_prompt_prefix=excluded.person_prompt_prefix,
            use_by_default=excluded.use_by_default,
            trained_at=excluded.trained_at
        """,
        (
            owner, len(style_refs), len(person_refs) + (1 if payload.use_profile_avatar and has_avatar else 0),
            person_desc, int(payload.use_profile_avatar), color_desc, lighting_desc, comp_desc,
            style_prefix, person_prefix, int(payload.use_by_default), _now(),
        ),
    )
    return _visual_profile_out(db.one("SELECT * FROM artist_visual_profiles WHERE owner=?", (owner,)))


def apply_visual_and_person_conditioning(
    owner: str,
    prompt: str,
    images: list[tuple[bytes, str, str]],
    *,
    use_visual_style: bool = True,
    use_person_identity: bool = True,
) -> tuple[str, list[tuple[bytes, str, str]]]:
    """Reichert Bild-Prompts & Referenzbilder mit dem trainierten ChatGPT-Bildstil & dem eigenen Aussehen an."""
    prof = db.one("SELECT * FROM artist_visual_profiles WHERE owner=?", (owner,))
    extra_prompt: list[str] = []
    out_images = list(images)

    if prof and prof.get("use_by_default", 1):
        if use_visual_style and prof.get("style_prompt_prefix"):
            extra_prompt.append(f"Signature visual style: {prof['style_prompt_prefix']}")
        if use_person_identity and prof.get("person_prompt_prefix"):
            extra_prompt.append(prof["person_prompt_prefix"])

    # Bis zu 2 echte Referenzbilder aus dem Profil anhängen (Personenfoto + ChatGPT-Stilbild), max. 3 gesamt
    if use_person_identity and len(out_images) < 3:
        p_ref = db.one(
            "SELECT file_path, ext, mime FROM artist_image_refs WHERE owner=? AND kind='person' ORDER BY created_at DESC LIMIT 1",
            (owner,),
        )
        if p_ref and Path(p_ref["file_path"]).is_file():
            out_images.append((Path(p_ref["file_path"]).read_bytes(), p_ref["ext"], p_ref["mime"]))
        elif not prof or prof.get("use_profile_avatar", 1):
            av = db.one(
                "SELECT avatar FROM profiles JOIN users USING(username) WHERE users.account_id=?",
                (owner,),
            )
            if av and av.get("avatar"):
                out_images.append((bytes(av["avatar"]), "png", "image/png"))

    if use_visual_style and len(out_images) < 3:
        s_ref = db.one(
            "SELECT file_path, ext, mime FROM artist_image_refs WHERE owner=? AND kind='style' ORDER BY created_at DESC LIMIT 1",
            (owner,),
        )
        if s_ref and Path(s_ref["file_path"]).is_file():
            out_images.append((Path(s_ref["file_path"]).read_bytes(), s_ref["ext"], s_ref["mime"]))

    if extra_prompt:
        merged_prompt = f"{prompt.rstrip('.')}. {' '.join(extra_prompt)}."
        return merged_prompt, out_images[:3]
    return prompt, out_images[:3]


# ---------------------------------------------------------------- Zuweisbare Stil- & Melodie-Profile (Multi-Song Auto-Training)

def _user_map_by_account() -> dict[str, dict]:
    rows = db.query(
        "SELECT users.account_id, users.username, COALESCE(profiles.display_name, '') AS display_name "
        "FROM users LEFT JOIN profiles USING(username)"
    )
    return {r["account_id"]: r for r in rows}


def _melody_profile_out(r: dict, umap: dict[str, dict] | None = None) -> dict:
    umap = umap if umap is not None else _user_map_by_account()
    assigned_id = r.get("assigned_owner") or ""
    assigned_u = umap.get(assigned_id) if assigned_id else None
    songs = db.query(
        "SELECT id, title, duration, bpm, keyscale, energy, brightness_hz, beat_punch, vocal_ratio, style_tags, created_at "
        "FROM melody_profile_songs WHERE profile_id=? ORDER BY created_at DESC",
        (r["id"],),
    )
    return {
        "id": r["id"],
        "name": r["name"],
        "description": r.get("description", ""),
        "created_by": r.get("created_by", ""),
        "assigned_owner": assigned_id,
        "assigned_username": assigned_u["username"] if assigned_u else "",
        "assigned_display_name": (assigned_u.get("display_name") or assigned_u["username"]) if assigned_u else "",
        "song_count": r.get("song_count", len(songs)),
        "avg_bpm": r.get("avg_bpm", 0),
        "bpm_range": r.get("bpm_range", ""),
        "dominant_keys": r.get("dominant_keys", ""),
        "signature_style": r.get("signature_style", ""),
        "melody_profile": r.get("melody_profile", ""),
        "beat_profile": r.get("beat_profile", ""),
        "vocal_style_profile": r.get("vocal_style_profile", ""),
        "prompt_prefix": r.get("prompt_prefix", ""),
        "custom_notes": r.get("custom_notes", ""),
        "is_default": bool(r.get("is_default", 0)),
        "trained_at": r.get("trained_at", ""),
        "created_at": r.get("created_at", ""),
        "songs": songs,
    }


def _resolve_assigned_account_id(username: str | None, fallback_owner: str, is_admin: bool) -> str:
    uname = (username or "").strip().lower()
    if not uname:
        return fallback_owner
    if not is_admin:
        return fallback_owner
    row = db.one("SELECT account_id FROM users WHERE username=?", (uname,))
    if not row:
        raise HTTPException(404, f"Benutzer '@{uname}' nicht gefunden.")
    return row["account_id"]


async def _retrain_melody_profile(pid: str) -> dict:
    songs = db.query("SELECT * FROM melody_profile_songs WHERE profile_id=? ORDER BY created_at DESC", (pid,))
    if not songs:
        db.execute(
            "UPDATE melody_profiles SET song_count=0, avg_bpm=0, bpm_range='', dominant_keys='', "
            "signature_style='', melody_profile='', beat_profile='', vocal_style_profile='', prompt_prefix='', trained_at='' WHERE id=?",
            (pid,),
        )
        return _melody_profile_out(db.one("SELECT * FROM melody_profiles WHERE id=?", (pid,)))

    bpms = [float(s["bpm"]) for s in songs if float(s.get("bpm") or 0) > 40]
    avg_bpm = round(float(np.mean(bpms)), 1) if bpms else 120.0
    bpm_range = f"{int(round(min(bpms)))}–{int(round(max(bpms)))} BPM" if bpms else "110–130 BPM"

    keys = [str(s["keyscale"]).strip() for s in songs if str(s.get("keyscale") or "").strip()]
    top_keys = ", ".join(k for k, _ in Counter(keys).most_common(3)) or "A Minor"

    avg_energy = float(np.mean([float(s.get("energy") or 0.5) for s in songs]))
    avg_bright = float(np.mean([float(s.get("brightness_hz") or 1800) for s in songs]))
    avg_punch = float(np.mean([float(s.get("beat_punch") or 0.5) for s in songs]))
    avg_vocal = float(np.mean([float(s.get("vocal_ratio") or 0.45) for s in songs]))

    tag_counter: Counter[str] = Counter()
    best_codes = ""
    for s in songs:
        if not best_codes and s.get("audio_codes"):
            best_codes = str(s["audio_codes"])
        for tok in re.split(r"[,;/]+", str(s.get("style_tags") or "")):
            clean = tok.strip()
            if 2 <= len(clean) <= 45:
                tag_counter[clean.lower()] += 1
    top_tags = [t for t, _ in tag_counter.most_common(10)]
    signature_style = ", ".join(top_tags) if top_tags else "modern melodic studio production"

    if avg_bright < 1500:
        melody_profile = "warme, tiefe & emotionale Melodielinien"
        melody_en = "warm emotional melodic hooks, lush chord progressions, signature recurring motif"
    elif avg_bright < 2400:
        melody_profile = "eingängige, markante Pop-/Hook-Melodien"
        melody_en = "catchy memorable hook melodies, harmonious modern chord structure, clear melodic lead"
    else:
        melody_profile = "helle, treibende & energiegeladene Lead-Melodien"
        melody_en = "bright soaring lead melodies, shimmering synth/guitar hooks, high-energy melodic motif"

    if avg_punch >= 0.65:
        beat_profile = f"druckvoller Beat ({bpm_range}, starker Bass & Punch)"
        beat_en = "punchy tight drums, deep driving bass groove"
    elif avg_punch >= 0.42:
        beat_profile = f"grooviger, klarer Beat ({bpm_range})"
        beat_en = "clean rhythmic groove, balanced modern percussion"
    else:
        beat_profile = f"sanfter, organischer Rhythmus ({bpm_range})"
        beat_en = "smooth organic rhythm, warm subtle percussion"

    if avg_vocal >= 0.55:
        vocal_style_profile = "klarer, präsenter Lead-Gesang im Vordergrund"
        vocal_en = "clear prominent expressive lead vocals upfront in the mix"
    elif avg_vocal >= 0.35:
        vocal_style_profile = "ausgewogener Gesang im Mix"
        vocal_en = "well-balanced clear vocals blending naturally with the melody"
    else:
        vocal_style_profile = "melodie- & instrumental-fokussiert"
        vocal_en = "melody-forward instrumental arrangement with atmospheric vocals"

    prompt_prefix = ", ".join(p for p in (signature_style, melody_en, beat_en, vocal_en) if p)[:440]

    try:
        refined, _ = await _collect_llm_text(
            [
                {
                    "role": "system",
                    "content": (
                        "You synthesize a concise English music-generation style & melody prompt (max 40 words, comma-separated tags) "
                        "for ACE-Step so future songs replicate this artist's characteristic melodies, chord feel, groove and sound. "
                        "Return ONLY the comma-separated tags."
                    ),
                },
                {
                    "role": "user",
                    "content": (
                        f"Songs analyzed: {len(songs)}\nTags: {signature_style}\nAvg BPM: {avg_bpm} ({bpm_range})\n"
                        f"Keys: {top_keys}\nEnergy: {avg_energy:.2f}, Beat punch: {avg_punch:.2f}, Brightness: {avg_bright:.0f}Hz"
                    ),
                },
            ]
        )
        if refined and 12 <= len(refined) <= 360 and "\n" not in refined:
            prompt_prefix = refined.strip().strip('"')
    except Exception:
        pass

    db.execute(
        """
        UPDATE melody_profiles SET
            song_count=?, avg_bpm=?, bpm_range=?, dominant_keys=?, signature_style=?,
            melody_profile=?, beat_profile=?, vocal_style_profile=?, prompt_prefix=?,
            reference_audio_codes=?, trained_at=?
        WHERE id=?
        """,
        (
            len(songs), avg_bpm, bpm_range, top_keys, signature_style,
            melody_profile, beat_profile, vocal_style_profile, prompt_prefix,
            best_codes, _now(), pid,
        ),
    )
    return _melody_profile_out(db.one("SELECT * FROM melody_profiles WHERE id=?", (pid,)))


def _assert_profile_access(pid: str, request: Request, write: bool = False) -> dict:
    row = db.one("SELECT * FROM melody_profiles WHERE id=?", (pid,))
    if not row:
        raise HTTPException(404, "Stil-/Melodie-Profil nicht gefunden.")
    owner = request.state.user["account_id"]
    is_admin = request.state.user.get("role") == "admin"
    if not is_admin:
        if write and row["created_by"] != owner and row["assigned_owner"] != owner:
            raise HTTPException(403, "Keine Berechtigung für dieses Profil.")
        if not write and row["assigned_owner"] not in (owner, "") and row["created_by"] != owner:
            raise HTTPException(403, "Keine Berechtigung für dieses Profil.")
    return row


@router.get("/api/style-profiles")
def list_style_profiles(request: Request):
    owner = request.state.user["account_id"]
    is_admin = request.state.user.get("role") == "admin"
    if is_admin:
        rows = db.query("SELECT * FROM melody_profiles ORDER BY is_default DESC, created_at DESC")
    else:
        rows = db.query(
            "SELECT * FROM melody_profiles WHERE assigned_owner=? OR created_by=? OR assigned_owner='' "
            "ORDER BY is_default DESC, created_at DESC",
            (owner, owner),
        )
    umap = _user_map_by_account()
    return {"profiles": [_melody_profile_out(r, umap) for r in rows]}


class StyleProfileCreateIn(BaseModel):
    name: str = Field(..., min_length=1, max_length=100)
    description: str = Field("", max_length=400)
    assigned_username: str = Field("", max_length=64)
    custom_notes: str = Field("", max_length=500)
    is_default: bool = True


@router.post("/api/style-profiles")
def create_style_profile(payload: StyleProfileCreateIn, request: Request):
    owner = request.state.user["account_id"]
    is_admin = request.state.user.get("role") == "admin"
    assigned_owner = _resolve_assigned_account_id(payload.assigned_username, owner, is_admin)
    pid = uuid.uuid4().hex[:12]
    with db.transaction() as con:
        if payload.is_default and assigned_owner:
            con.execute("UPDATE melody_profiles SET is_default=0 WHERE assigned_owner=?", (assigned_owner,))
        con.execute(
            """
            INSERT INTO melody_profiles(
                id, name, description, created_by, assigned_owner, custom_notes, is_default, created_at
            ) VALUES(?,?,?,?,?,?,?,?)
            """,
            (
                pid, payload.name.strip()[:100], payload.description.strip()[:400],
                owner, assigned_owner, payload.custom_notes.strip()[:500],
                int(payload.is_default), _now(),
            ),
        )
    return _melody_profile_out(db.one("SELECT * FROM melody_profiles WHERE id=?", (pid,)))


class StyleProfilePatchIn(BaseModel):
    name: str | None = Field(None, min_length=1, max_length=100)
    description: str | None = Field(None, max_length=400)
    assigned_username: str | None = Field(None, max_length=64)
    custom_notes: str | None = Field(None, max_length=500)
    prompt_prefix: str | None = Field(None, max_length=500)
    is_default: bool | None = None


@router.patch("/api/style-profiles/{pid}")
def update_style_profile(pid: str, payload: StyleProfilePatchIn, request: Request):
    row = _assert_profile_access(pid, request, write=True)
    is_admin = request.state.user.get("role") == "admin"
    owner = request.state.user["account_id"]
    assigned_owner = row["assigned_owner"]
    if payload.assigned_username is not None and is_admin:
        if payload.assigned_username.strip() == "":
            assigned_owner = ""
        else:
            assigned_owner = _resolve_assigned_account_id(payload.assigned_username, owner, True)
    is_def = int(payload.is_default) if payload.is_default is not None else int(row.get("is_default", 0))
    with db.transaction() as con:
        if is_def and assigned_owner:
            con.execute("UPDATE melody_profiles SET is_default=0 WHERE assigned_owner=? AND id<>?", (assigned_owner, pid))
        con.execute(
            """
            UPDATE melody_profiles SET
                name=?, description=?, assigned_owner=?, custom_notes=?, prompt_prefix=?, is_default=?
            WHERE id=?
            """,
            (
                (payload.name.strip()[:100] if payload.name is not None else row["name"]),
                (payload.description.strip()[:400] if payload.description is not None else row["description"]),
                assigned_owner,
                (payload.custom_notes.strip()[:500] if payload.custom_notes is not None else row["custom_notes"]),
                (payload.prompt_prefix.strip()[:500] if payload.prompt_prefix is not None else row["prompt_prefix"]),
                is_def,
                pid,
            ),
        )
    return _melody_profile_out(db.one("SELECT * FROM melody_profiles WHERE id=?", (pid,)))


@router.post("/api/style-profiles/{pid}/upload-songs")
async def upload_songs_to_style_profile(
    pid: str,
    request: Request,
    files: list[UploadFile] = File(...),
    style_tags: str = Form(""),
):
    """Lädt einen oder mehrere Referenz-Songs hoch, analysiert sie automatisch und trainiert das Melodie-Profil sofort."""
    _assert_profile_access(pid, request, write=True)
    if not files:
        raise HTTPException(400, "Bitte mindestens eine Audiodatei auswählen.")

    added = 0
    for f in files:
        raw = await f.read()
        if not raw or len(raw) > MAX_AUDIO_UPLOAD:
            continue
        ext = Path(f.filename or "song.wav").suffix.lower()
        if ext not in ALLOWED_AUDIO_EXTS:
            continue
        sid = uuid.uuid4().hex[:12]
        dst = db.training_dir() / f"mp_{pid}_{sid}{ext}"
        dst.write_bytes(raw)
        acoustics = await asyncio.to_thread(_analyze_song_acoustics, dst)

        ace_caption = ""
        ace_codes = ""
        try:
            engine = make_engine(db.get_settings())
            res = await engine.analyze(raw, f.filename or dst.name)
            if isinstance(res, dict):
                ace_caption = str(res.get("caption") or "").strip()
                ace_codes = str(res.get("audio_codes") or "").strip()
                if res.get("bpm"):
                    acoustics["bpm"] = float(res["bpm"])
                if res.get("keyscale"):
                    acoustics["keyscale"] = str(res["keyscale"])
        except Exception:
            pass

        clean_title = Path(f.filename or "Song").stem[:120]
        merged_tags = ", ".join(p for p in (style_tags.strip(), ace_caption) if p)[:320]
        db.execute(
            """
            INSERT INTO melody_profile_songs(
                id, profile_id, title, file_path, duration, bpm, keyscale, energy,
                brightness_hz, beat_punch, vocal_ratio, style_tags, audio_codes, created_at
            ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)
            """,
            (
                sid, pid, clean_title, str(dst), acoustics["duration"], acoustics["bpm"], acoustics["keyscale"],
                acoustics["energy"], acoustics["brightness_hz"], acoustics["beat_punch"], acoustics["vocal_ratio"],
                merged_tags, ace_codes, _now(),
            ),
        )
        added += 1

    if added == 0:
        raise HTTPException(415, "Keine gültigen Audiodateien (WAV, MP3, FLAC, M4A, OGG) erkannt.")
    return await _retrain_melody_profile(pid)


@router.post("/api/style-profiles/{pid}/train")
async def train_style_profile(pid: str, request: Request):
    _assert_profile_access(pid, request, write=True)
    return await _retrain_melody_profile(pid)


@router.delete("/api/style-profiles/{pid}/songs/{sid}")
async def delete_style_profile_song(pid: str, sid: str, request: Request):
    _assert_profile_access(pid, request, write=True)
    row = db.one("SELECT file_path FROM melody_profile_songs WHERE id=? AND profile_id=?", (sid, pid))
    if not row:
        raise HTTPException(404, "Song im Profil nicht gefunden.")
    Path(row["file_path"]).unlink(missing_ok=True)
    db.execute("DELETE FROM melody_profile_songs WHERE id=? AND profile_id=?", (sid, pid))
    return await _retrain_melody_profile(pid)


@router.delete("/api/style-profiles/{pid}")
def delete_style_profile(pid: str, request: Request):
    _assert_profile_access(pid, request, write=True)
    songs = db.query("SELECT file_path FROM melody_profile_songs WHERE profile_id=?", (pid,))
    for s in songs:
        Path(s["file_path"]).unlink(missing_ok=True)
    db.execute("DELETE FROM melody_profile_songs WHERE profile_id=?", (pid,))
    db.execute("DELETE FROM melody_profiles WHERE id=?", (pid,))
    return {"deleted": True}
