"""Anbindung an Modell-Server.

acestep.cpp (ace-server) arbeitet asynchron:
  POST /lm    -> {"id": ...}   LM ergänzt Metadaten, Lyrics und audio_codes
  POST /synth -> {"id": ...}   DiT + VAE rendern Audio
  GET  /job?id=X            -> {"status": ...}
  GET  /job?id=X&result=1   -> Ergebnis (/lm: JSON-Array, /synth: multipart/mixed)
"""
import asyncio
import email
import email.policy
import json
import logging
import re
import shutil
import subprocess
import tempfile
import time
from pathlib import Path
from typing import Awaitable, Callable

import httpx

log = logging.getLogger("uvicorn.error")

Progress = Callable[[str], Awaitable[None]]


def _fmt_time(seconds: int) -> str:
    m, s = divmod(int(seconds), 60)
    return f"{m}:{s:02d}"



async def _get_retry(c: httpx.AsyncClient, base: str, params: dict, tries: int = 4) -> httpx.Response:
    """GET /job mit Wiederholung: bricht die Verbindung zum Modellserver kurz ab (z. B. beim Abholen des fertigen
    Songs), ist das Ergebnis dort weiter abrufbar. Beim Retry mit frischer Verbindung statt gleich als Fehler zu melden."""
    last: Exception | None = None
    for i in range(tries):
        try:
            if i == 0:
                return await c.get(f"{base}/job", params=params)
            async with httpx.AsyncClient(timeout=120) as fresh:
                return await fresh.get(f"{base}/job", params=params)
        except (httpx.ReadError, httpx.RemoteProtocolError, httpx.ReadTimeout, httpx.WriteError) as e:
            last = e
            await asyncio.sleep(1.5 * (i + 1))
    raise EngineError(f"Verbindung zum Modellserver abgebrochen ({last.__class__.__name__}) – bitte erneut versuchen")


class EngineError(Exception):
    pass


# Felder, die wir an ace-server durchreichen (Rest bleibt auf Server-Defaults)
ACE_FIELDS = {
    "caption", "lyrics", "bpm", "duration", "keyscale", "timesignature",
    "vocal_language", "seed", "lm_temperature", "lm_cfg_scale", "inference_steps",
    "guidance_scale", "output_format", "lm_model", "synth_model", "use_cot_caption",
}


# DiT-Modelle: Standard SFT (2B), XL SFT (4B, beste Qualität), Turbo (2B, schnell)
DIT_MODELS = {
    "standard": "acestep-v15-sft-Q8_0.gguf",
    "xl": "acestep-v15-xl-sft-Q8_0.gguf",
    "turbo": "acestep-v15-turbo-Q8_0.gguf",
}


class AceStepCpp:
    name = "acestep_cpp"

    def __init__(self, base_url: str, lm_url: str = "", poll_interval: float = 1.5, timeout_minutes: float = 30,
                 lm_model: str = "", dit: str = "standard"):
        self.dit_model = DIT_MODELS.get(dit, DIT_MODELS["standard"])
        self.base = base_url.rstrip("/")
        # Auf Apple M4 liefert das LM unter Metal Unsinn (0 Codes) -> eigener CPU-Server
        self.lm_base = (lm_url or base_url).rstrip("/")
        self.poll = poll_interval
        self.timeout = timeout_minutes * 60
        # Liegen mehrere Sprachmodelle im Ordner, nähme der Server sonst das erste (alphabetisch)
        self.lm_model = lm_model
        self._job: tuple[str, str] | None = None   # (Server, Job-ID) des gerade laufenden Auftrags
        self._mark: dict | None = None             # Log-Größen zu Beginn der Synthese (für die Fehlerursache)

    async def cancel(self) -> None:
        """Laufenden Auftrag beim Modellserver abbrechen, damit er nicht weiterrechnet."""
        if not self._job:
            return
        base, job_id = self._job
        try:
            async with httpx.AsyncClient(timeout=5) as c:
                await c.post(f"{base}/job", params={"id": job_id, "cancel": 1})
        except httpx.HTTPError:
            pass

    async def health(self) -> dict:
        async with httpx.AsyncClient(timeout=5) as c:
            r = await c.get(f"{self.base}/health")
            r.raise_for_status()
            if self.lm_base != self.base:
                try:
                    (await c.get(f"{self.lm_base}/health")).raise_for_status()
                except Exception as e:
                    raise EngineError(f"LM-Server {self.lm_base} nicht erreichbar") from e
            info = {"ok": True, "health": r.json()}
            try:
                p = await c.get(f"{self.base}/props")
                if p.status_code == 200:
                    info["props"] = p.json()
            except Exception:
                pass
            return info

    async def _wait(self, c: httpx.AsyncClient, base: str, job_id: str, label: str, start: float, progress: Progress) -> httpx.Response:
        self._job = (base, job_id)
        # start = Zeitpunkt des Gesamtauftrags (nicht dieser Phase) -> die Anzeige zählt einfach durch
        while True:
            r = await _get_retry(c, base, {"id": job_id})
            r.raise_for_status()
            status = str(r.json().get("status", "")).lower()
            if status == "done":
                res = await _get_retry(c, base, {"id": job_id, "result": 1})
                res.raise_for_status()
                return res
            if any(w in status for w in ("err", "fail", "cancel")):
                hint = _memory_hint(self._mark) if label == "Synthese" else ""
                raise EngineError(hint or f"{label} fehlgeschlagen: {r.text}")
            elapsed = int(time.monotonic() - start)
            if elapsed > self.timeout:
                await self.cancel()   # Modellserver nicht am alten Auftrag weiterrechnen lassen
                mins = max(1, round(elapsed / 60))
                de, en = ("Minute", "minute") if mins == 1 else ("Minuten", "minutes")
                raise EngineError(f"{label}: Zeitüberschreitung nach {mins} {de}. In den Einstellungen (Zahnrad) die Timeout-Zeit erhöhen, "
                                  f"besonders bei langen Songs. / Timeout after {mins} {en}. Raise the timeout in the settings (gear), "
                                  f"especially for long songs.")
            await progress(_fmt_time(elapsed))
            await asyncio.sleep(self.poll)

    async def generate(self, params: dict, progress: Progress) -> tuple[bytes, str, dict]:
        # Direkter Vocal-Take-Remix über den Referenz-Beat (mit KI-Timing-Sync + GPU-DSP-Mastering)
        if params.get("remix_mode") == "vocal_take_over_beat" and params.get("reference_beat_path") and params.get("vocal_take_path"):
            await progress("GPU-DSP & Timing-Sync …")
            audio, meta = await asyncio.to_thread(
                mix_vocal_take_over_beat,
                Path(params["reference_beat_path"]),
                Path(params["vocal_take_path"]),
                params,
            )
            return audio, "wav", meta

        req = {k: v for k, v in params.items() if k in ACE_FIELDS and v not in (None, "")}
        req.setdefault("use_cot_caption", False)  # Prompt wörtlich übernehmen
        req["output_format"] = "wav16"            # 48 kHz / 16 Bit, verlustfrei
        req["peak_clip"] = 0
        # Per-Song Modell-Auswahl bevorzugen (falls im Generator gewählt), sonst Server-Standard
        req_dit = str(params.get("dit") or "").strip().lower()
        req["synth_model"] = DIT_MODELS.get(req_dit, self.dit_model)
        if req_dit == "turbo" and not req.get("inference_steps"):
            req["inference_steps"] = 12
        if not req.get("inference_steps"):
            req["inference_steps"] = 60           # Höhere Grundqualität (statt 50)
        req_lm = str(params.get("lm_model") or self.lm_model or "").strip()
        if req_lm:
            req["lm_model"] = req_lm

        raw_lyrics = str(params.get("lyrics") or "").strip()
        is_instrumental = raw_lyrics.lower() == "[instrumental]"
        invent = not raw_lyrics

        # Verständlichkeit der Stimme verbessern: saubere Lyrics-Normalisierung + klare Führung (CFG/Guidance)
        if not is_instrumental:
            if raw_lyrics:
                cleaned_lyr = re.sub(r"[*_`~]+", "", raw_lyrics)
                cleaned_lyr = re.sub(r"\n{3,}", "\n\n", cleaned_lyr).strip()
                req["lyrics"] = cleaned_lyr
            req.setdefault("guidance_scale", 7.8)
            req.setdefault("lm_cfg_scale", 2.4)
            # Zu hohe Temperatur führt bei Gesang zu verwaschenen/unverständlichen Silben
            max_temp = INVENTED_LYRICS_TEMPERATURE if invent else EXPLICIT_LYRICS_TEMPERATURE
            cur_temp = float(req.get("lm_temperature") or max_temp)
            req["lm_temperature"] = min(cur_temp, max_temp)

        code = req.get("vocal_language", "")
        lm_req = dict(req)
        if code in LANGUAGE_NAMES:
            lm_req["vocal_language"] = LANGUAGE_NAMES[code]
        start = time.monotonic()   # zählt über beide Phasen (Sprachmodell + Synthese) durch

        # Remix-Kontext bewahren: Bei "same_beat_new_lyrics" oder "ai_vocal_over_original_beat"
        # bevorzugt den extrahierten Instrumental-Beat (ohne alten Gesang!) via /understand analysieren!
        remix_mode = str(params.get("remix_mode") or "")
        is_beat_remix = remix_mode in ("same_beat_new_lyrics", "ai_vocal_over_original_beat") and (
            params.get("reference_beat_path") or params.get("parent_audio_codes")
        )
        enriched = None
        async with httpx.AsyncClient(timeout=60) as c:
            if is_beat_remix:
                ref_codes = ""
                beat_meta: dict = {}
                ref_beat = Path(params["reference_beat_path"]) if params.get("reference_beat_path") else None
                # 1) Immer zuerst den sauberen extrahierten Instrumental-Beat analysieren (enthält keine alten Vocals!)
                if ref_beat and ref_beat.is_file():
                    try:
                        await progress("KI-Beat-Analyse (GPU) …")
                        beat_meta = await self.analyze(ref_beat.read_bytes(), ref_beat.name)
                        ref_codes = str(beat_meta.get("audio_codes") or "").strip()
                    except Exception as exc:
                        log.warning("Remix /understand Analyse des Beats fehlgeschlagen (%s).", exc)
                # 2) Fallback auf parent_audio_codes nur wenn Beat-Analyse keine Codes lieferte
                if not ref_codes:
                    ref_codes = str(params.get("parent_audio_codes") or "").strip()
                if ref_codes:
                    enriched = {
                        "audio_codes": ref_codes,
                        "caption": req.get("caption") or beat_meta.get("caption") or "",
                        "lyrics": req.get("lyrics") or "[Instrumental]",
                        "bpm": int(req.get("bpm") or beat_meta.get("bpm") or 0) or None,
                        "keyscale": req.get("keyscale") or beat_meta.get("keyscale") or "",
                        "timesignature": str(req.get("timesignature") or beat_meta.get("timesignature") or ""),
                        "duration": float(req.get("duration") or beat_meta.get("duration") or 0) or None,
                        "seed": req.get("seed"),
                        "vocal_language": code or "de",
                        "guidance_scale": float(req.get("guidance_scale") or 8.5),
                        "inference_steps": max(65, int(req.get("inference_steps") or 70)),
                    }
                    enriched = {k: v for k, v in enriched.items() if v not in (None, "")}
                else:
                    log.warning("Remix konnte keine Audio-Codes aus Beat extrahieren; nutze LM-Generierung mit Beat-Metadaten.")
                    if beat_meta.get("bpm"):
                        lm_req["bpm"] = int(beat_meta["bpm"])
                    if beat_meta.get("keyscale"):
                        lm_req["keyscale"] = beat_meta["keyscale"]
                    if beat_meta.get("duration"):
                        lm_req["duration"] = float(beat_meta["duration"])

            if enriched is None:
                # 1) Sprachmodell: Songstruktur + Audio-Codes.
                for attempt in range(1 + LM_RETRIES):
                    r = await c.post(f"{self.lm_base}/lm", json=lm_req)
                    if r.status_code >= 400:
                        raise EngineError(f"/lm: HTTP {r.status_code} {r.text[:300]}")
                    res = await self._wait(c, self.lm_base, str(r.json()["id"]), "Sprachmodell", start, progress)
                    enriched = res.json()
                    if isinstance(enriched, list):
                        enriched = enriched[0]
                    if not (invent and code and _missing_vocals(enriched.get("lyrics"))):
                        break
            if code:
                enriched["vocal_language"] = code   # Synthese und Bibliothek bekommen wieder den Code
            if not is_instrumental:
                enriched.setdefault("guidance_scale", float(req.get("guidance_scale") or 7.5))
            if not enriched.get("audio_codes"):
                raise EngineError("Sprachmodell hat keine Audio-Codes geliefert (LM auf Metal? LM-Server auf CPU nutzen)")
            # Die Klangerzeugung schafft höchstens 3000 Codes (600 s bei 5 Codes je Sekunde, 15000 Latent-Frames).
            want = float(params.get("duration") or enriched.get("duration") or 0)
            limit = int(round(min(want if want > 0 else MAX_SECONDS, MAX_SECONDS) * 5))
            codes = [c for c in str(enriched.get("audio_codes") or "").split(",") if c.strip()]
            if len(codes) > limit:
                enriched["audio_codes"] = ",".join(codes[:limit])
            enriched["output_format"] = req["output_format"]
            enriched["peak_clip"] = req["peak_clip"]
            enriched["synth_model"] = req["synth_model"]

            # 2) Synthese
            self._mark = _log_sizes()   # nur Log-Zeilen ab hier zählen für die Fehlerursache
            r = await c.post(f"{self.base}/synth", json=enriched)
            if r.status_code >= 400:
                raise EngineError(f"/synth: HTTP {r.status_code} {r.text[:300]}")
            res = await self._wait(c, self.base, str(r.json()["id"]), "Synthese", start, progress)
            try:
                audio, ext = _extract_audio(res)
            except EngineError:
                hint = _memory_hint(self._mark)
                if hint:
                    raise EngineError(hint)
                raise
        # Nachbearbeitung 1: Bei "ai_vocal_over_original_beat" frischen KI-Gesang extrahieren & auf Original-Beat mastern!
        if remix_mode == "ai_vocal_over_original_beat" and params.get("reference_beat_path"):
            ref_beat = Path(params["reference_beat_path"])
            if ref_beat.is_file():
                await progress("KI-Gesang + Original-Beat Fusion (GPU) …")
                try:
                    audio = await asyncio.to_thread(_fuse_ai_vocals_over_beat, audio, ext, ref_beat, params)
                    ext = "wav"
                except Exception as exc:
                    log.warning("KI-Beat-Fusion übersprungen (%s), nutze direktes Synth-Ergebnis.", exc)

        # Nachbearbeitung 2: Eigene Stimme anwenden (Seed-VC Singing Voice Conversion + GPU-DSP Fallback)
        voice_env = params.get("voice_target_envelope")
        voice_ref = str(params.get("voice_ref_path") or "")
        voice_shift = float(params.get("voice_pitch_shift_semitones") or 0.0)
        if not is_instrumental and (voice_ref or voice_env or abs(voice_shift) >= 0.25):
            await progress("Eigene Stimme anwenden (Voice-Conversion) …")
            try:
                audio = await asyncio.to_thread(
                    _apply_voice_profile_post, audio, ext, voice_env or [], voice_shift, params
                )
                ext = "wav"
            except Exception as exc:
                log.warning("Stimmen-Profil-Matching übersprungen (%s).", exc)

        meta = {k: enriched.get(k) for k in ("bpm", "duration", "keyscale", "timesignature", "vocal_language", "lyrics", "caption", "audio_codes")}
        if params.get("parent_song_id"):
            meta["parent_song_id"] = params["parent_song_id"]
            meta["remix_mode"] = remix_mode or "same_beat_new_lyrics"
        if params.get("reference_beat_path"):
            meta["reference_beat_path"] = params["reference_beat_path"]
        return audio, ext, meta


    async def analyze(self, audio: bytes, filename: str) -> dict:
        """Song hochladen, Modell beschreibt Stil, Tempo, Tonart, Lyrics (/understand, läuft auf dem LM-Server)."""
        async with httpx.AsyncClient(timeout=60) as c:
            r = await c.post(f"{self.lm_base}/understand", files={"audio": (filename, audio)})
            if r.status_code >= 400:
                raise EngineError(f"/understand: HTTP {r.status_code} {r.text[:300]}")
            res = await self._wait(c, self.lm_base, str(r.json()["id"]), "Analyse", time.monotonic(), lambda _msg: asyncio.sleep(0))
            data = _extract_json(res)
            return data[0] if isinstance(data, list) else data


MAX_SECONDS = 600   # Obergrenze der Klangerzeugung (15000 Latent-Frames)

LANGUAGE_NAMES = {
    "en": "English", "de": "German", "fr": "French", "es": "Spanish", "it": "Italian",
    "pt": "Portuguese", "ja": "Japanese", "ko": "Korean", "zh": "Chinese", "ru": "Russian",
}
INVENTED_LYRICS_TEMPERATURE = 0.80
EXPLICIT_LYRICS_TEMPERATURE = 0.78
LM_RETRIES = 2


def _missing_vocals(lyrics) -> bool:
    """Gesang bestellt, aber das Sprachmodell hat keine Worte geliefert (nur "[Instrumental]" oder Abschnittsmarken)."""
    text = re.sub(r"\[[^\]]*\]", "", str(lyrics or ""))
    return not re.search(r"\w", text)


_LOGS = ("ace-server.log", "ace-server.err.log")   # unter Windows landen Fehler in der .err.log


def _log_sizes() -> dict:
    base = Path(__file__).resolve().parent.parent / "data"
    out = {}
    for name in _LOGS:
        try:
            out[name] = (base / name).stat().st_size
        except OSError:
            out[name] = 0
    return out


def _memory_hint(since: dict | None = None) -> str:
    """Steht in den neuen Zeilen der Server-Logs (seit Beginn der Synthese), warum die Klangerzeugung scheiterte?
    Liefert einen verständlichen Satz oder leer. Alte Zeilen aus früheren Läufen zählen nicht."""
    base = Path(__file__).resolve().parent.parent / "data"
    since = since or {}
    tail = ""
    for name in _LOGS:
        try:
            with open(base / name, "rb") as f:
                f.seek(0, 2)
                size = f.tell()
                start = since.get(name, max(0, size - 12000))
                if start > size:      # Log wurde neu begonnen (Server neu gestartet)
                    start = 0
                f.seek(start)
                tail += f.read(200000).decode("utf-8", "replace").lower()
        except OSError:
            continue
    if "exceeds silence_latent" in tail:
        return ("Der Song ist für die Klangerzeugung zu lang (über 10 Minuten). Bitte eine kürzere Länge wählen. "
                "/ The song is too long for the synthesis (over 10 minutes). Please choose a shorter length.")
    if "out of memory" in tail or "failed to allocate" in tail or "outofdevicememory" in tail:
        return ("Der Grafikspeicher reicht für diese Songlänge nicht (out of memory). Kürzeren Song wählen oder die Klangerzeugung "
                "auf der CPU rechnen lassen. / The graphics memory is too small for this song length. Choose a shorter song or run on the CPU.")
    return ""


def _extract_json(res: httpx.Response):
    """/understand liefert wie /synth multipart/mixed: JSON-Teil (Metadaten) + Roh-Latents."""
    ctype = res.headers.get("content-type", "")
    if ctype.startswith("application/json"):
        return res.json()
    if "multipart" not in ctype:
        raise EngineError(f"Unerwartete Antwort von /understand: {ctype}")
    msg = email.message_from_bytes(
        f"Content-Type: {ctype}\r\n\r\n".encode() + res.content, policy=email.policy.HTTP
    )
    for part in msg.iter_parts():
        if part.get_content_type().startswith("application/json"):
            return json.loads(part.get_payload(decode=True))
    raise EngineError("Kein JSON-Teil in der /understand-Antwort gefunden")


def _extract_audio(res: httpx.Response) -> tuple[bytes, str]:
    ctype = res.headers.get("content-type", "")
    if ctype.startswith("audio/"):
        return res.content, _ext_for(ctype)
    if "multipart" not in ctype:
        raise EngineError(f"Unerwartete Antwort von /synth: {ctype}")
    msg = email.message_from_bytes(
        f"Content-Type: {ctype}\r\n\r\n".encode() + res.content, policy=email.policy.HTTP
    )
    for part in msg.iter_parts():
        pt = part.get_content_type()
        if pt.startswith("audio/"):
            return part.get_payload(decode=True), _ext_for(pt)
    raise EngineError("Kein Audio-Teil in der /synth-Antwort gefunden")


def _ext_for(ctype: str) -> str:
    return "mp3" if "mpeg" in ctype or "mp3" in ctype else "wav"


def extract_instrumental(src_path: Path, dst_path: Path, had_vocals: bool = True) -> tuple[Path, str]:
    """Erstellt eine saubere Instrumental-/Beat-Referenz für den Remix (ohne das Original zu verändern).

    Nutzt bevorzugt KI-Stemtrennung (BS-RoFormer/MDX-Net/Demucs aus app.daw) und fällt nur bei Bedarf
    auf spektrale Trennung oder ffmpeg zurück.
    """
    dst_path.parent.mkdir(parents=True, exist_ok=True)
    if not had_vocals:
        shutil.copy2(src_path, dst_path)
        return dst_path, "copied_original"

    try:
        from . import daw
        with tempfile.TemporaryDirectory(prefix="sal-remix-sep-") as tmp:
            sep_mode, _orig, _inst, _vox, _sr = daw.separate_song_stems(src_path, Path(tmp))
            inst_file = Path(tmp) / "instrumental.wav"
            if inst_file.is_file() and inst_file.stat().st_size > 1000:
                shutil.copy2(inst_file, dst_path)
                return dst_path, sep_mode
    except Exception as exc:
        log.warning("KI-Instrumental-Extraktion übersprungen (%s), versuche ffmpeg-Fallback.", exc)

    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        shutil.copy2(src_path, dst_path)
        return dst_path, "copied_no_ffmpeg"

    try:
        res = subprocess.run(
            [
                ffmpeg, "-y", "-i", str(src_path),
                "-af", "stereotools=mlev=0.05:sbal=0,highpass=f=30,alimiter=limit=0.95",
                "-ar", "48000", "-ac", "2", "-c:a", "pcm_s16le",
                str(dst_path),
            ],
            capture_output=True,
            timeout=180,
        )
        if res.returncode == 0 and dst_path.is_file() and dst_path.stat().st_size > 1000:
            return dst_path, "ffmpeg_vocal_reduced"
        log.warning("Instrumental-Extraktion fehlgeschlagen (rc=%s), nutze Original-Beat.", res.returncode)
    except (OSError, subprocess.TimeoutExpired) as exc:
        log.warning("Instrumental-Extraktion übersprungen (%s), nutze Original-Beat.", exc)

    shutil.copy2(src_path, dst_path)
    return dst_path, "fallback_original"


def _fuse_ai_vocals_over_beat(synth_audio: bytes, ext: str, beat_path: Path, params: dict) -> bytes:
    """Extrahiert den neu generierten KI-Gesang (GPU) und verschmilzt ihn sauber mit dem Original-Beat."""
    import numpy as np
    from . import daw, gpu_dsp

    with tempfile.TemporaryDirectory(prefix="sal-remix-fuse-") as tmp:
        tdir = Path(tmp)
        synth_p = tdir / f"synth.{ext}"
        synth_p.write_bytes(synth_audio)
        _mode, _orig, _inst, vox_arr, sr = daw.separate_song_stems(synth_p, tdir / "sep")
        beat_arr, _ = daw._decode_to_wav_array(beat_path, sr)
        n = min(len(beat_arr), len(vox_arr)) if len(beat_arr) > 0 and len(vox_arr) > 0 else max(len(beat_arr), len(vox_arr))
        b = np.zeros((n, 2), dtype=np.float32)
        v = np.zeros((n, 2), dtype=np.float32)
        b[: min(n, len(beat_arr))] = beat_arr[:n]
        v[: min(n, len(vox_arr))] = vox_arr[:n]
        gpu_vox = gpu_dsp.run_vocal_fx_gpu(
            v, sr,
            bpm=float(params.get("bpm") or 120.0),
            autotune=0.15,
            echo=0.12,
            reverb=0.18,
            eq_preset="studio",
            compressor=0.45,
            deesser=0.35,
        )
        if gpu_vox is not None:
            v = gpu_vox[0]
        mixed = b * 0.88 + v * 1.05
        gpu_m = gpu_dsp.run_mastering_gpu(mixed, sr)
        if gpu_m is not None:
            mixed = gpu_m[0]
        out_p = tdir / "fused.wav"
        daw._write_wav(out_p, mixed, sr)
        return out_p.read_bytes()


def _estimate_vocal_f0_hz(vox_arr, sr: int) -> float:
    """Schnelle Median-F0-Schätzung der generierten Gesangsspur für automatisches Tonlagen-Matching."""
    import numpy as np

    mono = vox_arr.mean(axis=1).astype(np.float32) if vox_arr.ndim == 2 else vox_arr.astype(np.float32)
    frame_len = 2048
    hop = 1024
    min_lag = int(sr / 520.0)
    max_lag = int(sr / 75.0)
    rms_g = float(np.sqrt(np.mean(mono * mono) + 1e-12))
    thresh = max(0.01, rms_g * 0.32)
    vals: list[float] = []
    # Maximal 45 Sekunden mittig prüfen (schnell & repräsentativ)
    seg_mono = mono[: min(len(mono), sr * 45)]
    for start in range(0, max(1, len(seg_mono) - frame_len), hop):
        fr = seg_mono[start : start + frame_len]
        if float(np.sqrt(np.mean(fr * fr) + 1e-12)) < thresh:
            continue
        fr = fr - np.mean(fr)
        spec = np.fft.rfft(fr, n=frame_len * 2)
        ac = np.fft.irfft(spec * np.conj(spec))[: max_lag + 1]
        if ac[0] <= 1e-8:
            continue
        ac /= ac[0]
        s = ac[min_lag : max_lag + 1]
        mv = float(np.max(s))
        if mv > 0.52:
            idx = int(np.argmax(s))
            vals.append(sr / max(float(min_lag + idx), 1.0))
    return float(np.median(vals)) if len(vals) >= 6 else 0.0


def _apply_voice_profile_post(
    audio_bytes: bytes, ext: str, target_envelope: list[float], pitch_shift_semitones: float, params: dict
) -> bytes:
    """Wendet das analysierte Stimmen-Profil auf die Gesangsspur an.

    1) Primär: Echte Zero-Shot Singing Voice Conversion (Seed-VC) mit der bereinigten Referenzstimme.
    2) Fallback (falls Seed-VC noch nicht installiert): Automatisches F0-Matching + 32-Band-Timbre-EQ auf GPU.
    """
    import math
    import numpy as np
    from . import daw, gpu_dsp, voice_clone

    with tempfile.TemporaryDirectory(prefix="sal-voice-match-") as tmp:
        tdir = Path(tmp)
        src_p = tdir / f"song.{ext}"
        src_p.write_bytes(audio_bytes)
        _mode, _orig, inst_arr, vox_arr, sr = daw.separate_song_stems(src_p, tdir / "sep")

        v_matched = None
        used_svc = False
        ref_str = str(params.get("voice_ref_path") or "")
        ref_path = Path(ref_str) if ref_str else None
        if ref_path and ref_path.is_file():
            vox_in_p = tdir / "source_vox.wav"
            vox_out_p = tdir / "converted_vox.wav"
            daw._write_wav(vox_in_p, vox_arr, sr)
            svc_res = voice_clone.convert_singing_voice(
                vox_in_p,
                ref_path,
                vox_out_p,
                pitch_shift=int(round(pitch_shift_semitones)),
                auto_f0_adjust=True,
                diffusion_steps=35,
            )
            if svc_res is not None and vox_out_p.is_file():
                v_conv, _ = daw._decode_to_wav_array(vox_out_p, sr)
                if len(v_conv) > sr // 2:
                    v_matched = v_conv
                    used_svc = True

        # Fallback: F0-Tonlagen-Anpassung + GPU-Timbre-DSP
        if v_matched is None:
            eff_shift = float(pitch_shift_semitones or 0.0)
            target_f0 = float(params.get("voice_target_f0_hz") or 0.0)
            if abs(eff_shift) < 0.1 and target_f0 > 60.0:
                src_f0 = _estimate_vocal_f0_hz(vox_arr, sr)
                if src_f0 > 60.0:
                    raw_semi = 12.0 * math.log2(target_f0 / src_f0)
                    # Sanfte Begrenzung auf ±4 Halbtöne im DSP-Fallback, damit Formanten natürlich bleiben
                    eff_shift = max(-4.0, min(4.0, raw_semi * 0.55))
            gpu_vox = gpu_dsp.run_vocal_fx_gpu(
                vox_arr, sr,
                bpm=float(params.get("bpm") or 120.0),
                autotune=0.1,
                echo=0.05,
                reverb=0.12,
                eq_preset="studio",
                compressor=0.35,
                deesser=0.3,
                pitch_shift_semitones=eff_shift,
                target_envelope=target_envelope,
            )
            if gpu_vox is None:
                return audio_bytes
            v_matched = gpu_vox[0]
        else:
            # Nach Seed-VC sanftes Studio-Finishing (Kompressor + leichter Hall/De-Esser)
            gpu_fin = gpu_dsp.run_vocal_fx_gpu(
                v_matched, sr,
                bpm=float(params.get("bpm") or 120.0),
                autotune=0.0,
                echo=0.05,
                reverb=0.14,
                eq_preset="studio",
                compressor=0.35,
                deesser=0.3,
            )
            if gpu_fin is not None:
                v_matched = gpu_fin[0]

        n = min(len(inst_arr), len(v_matched))
        vox_gain = 1.06 if used_svc else 1.02
        mixed = inst_arr[:n] * 0.94 + v_matched[:n] * vox_gain
        gpu_m = gpu_dsp.run_mastering_gpu(mixed, sr)
        if gpu_m is not None:
            mixed = gpu_m[0]
        out_p = tdir / "voiced.wav"
        daw._write_wav(out_p, mixed, sr)
        return out_p.read_bytes()


def mix_vocal_take_over_beat(beat_path: Path, vocal_path: Path, params: dict) -> tuple[bytes, dict]:
    """Mischt einen eigenen Vocal-Take mit KI-Timing-Sync & GPU-DSP-Mastering über den Referenz-Beat."""
    if not beat_path.is_file():
        raise EngineError("Referenz-Beat wurde nicht gefunden.")
    if not vocal_path.is_file():
        raise EngineError("Hochgeladener Vocal-Take wurde nicht gefunden.")

    # Bevorzugt GPU-DSP + DAW-Timing-Sync (statt simplem ffmpeg amix)
    try:
        import numpy as np
        from . import daw, gpu_dsp

        sr = daw.TARGET_SR
        beat_arr, _ = daw._decode_to_wav_array(beat_path, sr)
        vox_arr, _ = daw._decode_to_wav_array(vocal_path, sr)
        gpu_vox = gpu_dsp.run_vocal_fx_gpu(
            vox_arr, sr,
            bpm=float(params.get("bpm") or 120.0),
            autotune=0.35,
            echo=0.14,
            reverb=0.22,
            eq_preset="studio",
            compressor=0.55,
            deesser=0.4,
        )
        dsp_dev = "cpu"
        if gpu_vox is not None:
            vox_arr, dsp_dev = gpu_vox
        n = max(len(beat_arr), len(vox_arr))
        b = np.zeros((n, 2), dtype=np.float32)
        v = np.zeros((n, 2), dtype=np.float32)
        b[: len(beat_arr)] = beat_arr
        v[: len(vox_arr)] = vox_arr
        mixed = b * 0.84 + v * 1.12
        gpu_m = gpu_dsp.run_mastering_gpu(mixed, sr)
        if gpu_m is not None:
            mixed, dsp_dev = gpu_m
        with tempfile.TemporaryDirectory(prefix="sal-remix-gpu-") as tmp:
            out_path = Path(tmp) / "remix.wav"
            daw._write_wav(out_path, mixed, sr)
            meta = {
                "bpm": params.get("bpm") or None,
                "duration": round(n / sr, 2),
                "keyscale": params.get("keyscale") or None,
                "timesignature": params.get("timesignature") or None,
                "vocal_language": params.get("vocal_language") or None,
                "lyrics": params.get("lyrics") or "",
                "caption": params.get("caption") or "",
                "parent_song_id": params.get("parent_song_id"),
                "remix_mode": "vocal_take_over_beat",
                "reference_beat_path": str(beat_path),
                "dsp_device": dsp_dev,
            }
            return out_path.read_bytes(), meta
    except Exception as exc:
        log.warning("GPU-Vocal-Remix Fallback auf ffmpeg (%s).", exc)

    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        raise EngineError("Für das Abmischen eines eigenen Vocal-Takes wird ffmpeg auf dem Server benötigt.")
    with tempfile.TemporaryDirectory(prefix="sal-remix-") as tmp:
        out_path = Path(tmp) / "remix.wav"
        filter_complex = (
            "[0:a]volume=0.82[beat];"
            "[1:a]highpass=f=85,acompressor=threshold=-16dB:ratio=3:attack=10:release=120,volume=1.15[vox];"
            "[beat][vox]amix=inputs=2:duration=first:dropout_transition=2,alimiter=limit=0.96[out]"
        )
        res = subprocess.run(
            [
                ffmpeg, "-y",
                "-i", str(beat_path),
                "-i", str(vocal_path),
                "-filter_complex", filter_complex,
                "-map", "[out]",
                "-ar", "48000", "-ac", "2", "-c:a", "pcm_s16le",
                str(out_path),
            ],
            capture_output=True,
            timeout=240,
        )
        if res.returncode != 0 or not out_path.is_file():
            err = (res.stderr or b"").decode("utf-8", "replace")[-300:]
            raise EngineError(f"Vocal-Remix fehlgeschlagen: {err or 'ffmpeg-Fehler'}")
        meta = {
            "bpm": params.get("bpm") or None,
            "duration": params.get("duration") or None,
            "keyscale": params.get("keyscale") or None,
            "timesignature": params.get("timesignature") or None,
            "vocal_language": params.get("vocal_language") or None,
            "lyrics": params.get("lyrics") or "",
            "caption": params.get("caption") or "",
            "parent_song_id": params.get("parent_song_id"),
            "remix_mode": "vocal_take_over_beat",
            "reference_beat_path": str(beat_path),
        }
        return out_path.read_bytes(), meta


def make_engine(settings: dict):
    return AceStepCpp(settings["server_url"], settings.get("lm_url", ""), settings["poll_interval"],
                      settings["timeout_minutes"], settings.get("lm_model", ""), settings.get("dit", "standard"))
