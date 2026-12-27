"""Shared settings and external sources for karaoke events."""
import base64
import hashlib
import html as html_lib
import io
import json
import logging
import os
import re
import secrets
import subprocess
import tempfile
from pathlib import Path
import time
from urllib.parse import urlsplit, parse_qs
from contextlib import closing

import httpx
from fastapi import HTTPException
from PIL import Image, ImageOps

from modules.karaoke_processor import (
    DEFAULT_WHISPER_MODEL,
    ENGINES,
    WHISPER_MODELS,
    enqueue_karaoke_job,
    set_active_whisper_model,
)

DEFAULT_PROCESSING_POLICY = {
    "live_engine": "light",
    "live_override": True,
    "batch_engine": "ai",
    "whisper_model": DEFAULT_WHISPER_MODEL,
    "upgrade_light_tracks": True,
    "process_missing_tracks": True,
    "schedule_enabled": True,
    "window_start": "02:00",
    "window_end": "07:00",
    "pause_during_live": True,
    "max_per_window": 8,
}
_TIME_RE = re.compile(r"^(?:[01]\d|2[0-3]):[0-5]\d$")

DEFAULT_PROMPTS = [
    "Das Mikrofon fühlt sich einsam – wer traut sich als Erstes ans Gold? 🎤",
    "Keine falschen Töne, nur echte Gefühle! QR-Code scannen & loslegen ✨",
    "Wer heute nicht singt, kriegt morgen einen Ohrwurm! Jetzt eintragen 🎶",
    "Applaus ist sicher, Ausreden zählen nicht – Bühne frei für dich! 🔥",
    "Duett-Partner gesucht? QR-Code scannen & jemanden im Raum einladen! 🤝",
]


def setup_sources(db):
    db.execute("CREATE TABLE IF NOT EXISTS karaoke_defaults (name TEXT PRIMARY KEY, content TEXT NOT NULL)")
    db.execute("""CREATE TABLE IF NOT EXISTS karaoke_requests (
        id TEXT PRIMARY KEY, channel_id INTEGER NOT NULL, owner_id INTEGER NOT NULL,
        event_code TEXT NOT NULL, guest TEXT NOT NULL, sender TEXT NOT NULL,
        youtube_id TEXT NOT NULL, title TEXT NOT NULL, status TEXT NOT NULL,
        created INTEGER NOT NULL, video_id TEXT NOT NULL DEFAULT '',
        error_message TEXT NOT NULL DEFAULT '')""")
    try:
        cols = {r["name"] for r in db.execute("PRAGMA table_info(karaoke_requests)").fetchall()}
        if "error_message" not in cols:
            db.execute("ALTER TABLE karaoke_requests ADD COLUMN error_message TEXT NOT NULL DEFAULT ''")
    except Exception:
        try:
            db.execute("ALTER TABLE karaoke_requests ADD COLUMN IF NOT EXISTS error_message TEXT NOT NULL DEFAULT ''")
        except Exception:
            pass
    db.execute("CREATE INDEX IF NOT EXISTS karaoke_requests_event ON karaoke_requests(event_code, created)")


def platform_prompts(db):
    row = db.execute("SELECT content FROM karaoke_defaults WHERE name='prompts'").fetchone()
    return json.loads(row["content"]) if row else DEFAULT_PROMPTS


_YT_SEARCH_CACHE: dict[tuple, tuple[float, dict]] = {}
_YT_ID_RE = re.compile(r"^[a-zA-Z0-9_-]{11}$")
_ISO_DUR_RE = re.compile(r"^PT(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?$")

DEFAULT_YT_FILTER = {
    "priority": "karaoke_first",  # karaoke_first | official_first | karaoke_only | official_only | none
    "min_duration_sec": 120,      # 2 Min
    "max_duration_sec": 420,      # 7 Min
    "enforce_duration": True,
    "exclude_keywords": [
        "full album",
        "1 hour",
        "2 hour",
        "playlist",
        "megamix",
        "nonstop",
        "reaction",
        "interview",
        "podcast",
        "shorts",
        "tutorial",
    ],
    "require_guest_preview": False,
    "auto_defer_unready": True,
}

_YT_PRIORITIES = ("karaoke_first", "official_first", "karaoke_only", "official_only", "none")
_KARAOKE_RE = re.compile(
    r"\b(karaoke|instrumental|sing[\s-]?along|backing\s*track|karafun|sing\s*king|cc\s*karaoke|ohne\s*gesang|playback)\b",
    re.IGNORECASE,
)
_OFFICIAL_RE = re.compile(
    r"\b(official\s*(music\s*)?video|official\s*audio|offizielles\s*video|official\s*lyric\s*video|vevo)\b",
    re.IGNORECASE,
)


def normalize_yt_filter(cfg) -> dict:
    raw = cfg.get("yt_filter") if isinstance(cfg, dict) else None
    out = dict(DEFAULT_YT_FILTER)
    out["exclude_keywords"] = list(DEFAULT_YT_FILTER["exclude_keywords"])
    if isinstance(raw, dict):
        if raw.get("priority") in _YT_PRIORITIES:
            out["priority"] = raw["priority"]
        try:
            out["min_duration_sec"] = max(0, min(600, int(raw.get("min_duration_sec", out["min_duration_sec"]))))
        except (TypeError, ValueError):
            pass
        try:
            out["max_duration_sec"] = max(60, min(1800, int(raw.get("max_duration_sec", out["max_duration_sec"]))))
        except (TypeError, ValueError):
            pass
        if out["max_duration_sec"] < out["min_duration_sec"]:
            out["max_duration_sec"] = max(out["min_duration_sec"] + 60, 420)
        for bkey in ("enforce_duration", "require_guest_preview", "auto_defer_unready"):
            if bkey in raw:
                out[bkey] = bool(raw[bkey])
        if "exclude_keywords" in raw:
            ek = raw["exclude_keywords"]
            if isinstance(ek, str):
                ek = [part.strip() for part in re.split(r"[,\n;]+", ek) if part.strip()]
            if isinstance(ek, list):
                out["exclude_keywords"] = [str(x).strip().lower()[:40] for x in ek if str(x).strip()][:30]
    return out


def _parse_iso_duration(raw: str) -> int:
    m = _ISO_DUR_RE.match(str(raw or "").strip().upper())
    if not m:
        return 0
    h, mn, s = (int(x) if x else 0 for x in m.groups())
    return h * 3600 + mn * 60 + s


def classify_yt_item(title: str, channel: str = "") -> tuple[bool, bool, str]:
    hay = f"{title} {channel}"
    is_karaoke = bool(_KARAOKE_RE.search(hay))
    is_official = bool(_OFFICIAL_RE.search(hay)) or channel.strip().lower().endswith(" - topic")
    tag = "karaoke" if is_karaoke else ("official" if is_official else "")
    return is_karaoke, is_official, tag


def filter_and_rank_youtube_results(items: list[dict], yt_filter: dict | None, limit: int = 8) -> dict:
    flt = normalize_yt_filter({"yt_filter": yt_filter or {}})
    prio = flt["priority"]
    enforce_dur = flt["enforce_duration"]
    min_s = flt["min_duration_sec"]
    max_s = flt["max_duration_sec"]
    excludes = [kw.lower() for kw in flt["exclude_keywords"] if kw]

    kept: list[tuple[int, int, dict]] = []
    filtered_out = 0

    for idx, raw_item in enumerate(items or []):
        item = dict(raw_item)
        title = str(item.get("title") or "")
        channel = str(item.get("channel") or "")
        low = f"{title} {channel}".lower()
        dur_sec = int(item.get("duration_sec") or 0)
        is_karaoke, is_official, version_tag = classify_yt_item(title, channel)
        item["is_karaoke"] = is_karaoke
        item["is_official"] = is_official
        item["version_tag"] = version_tag

        if any(kw in low for kw in excludes):
            filtered_out += 1
            continue
        if enforce_dur and dur_sec > 0 and (dur_sec < min_s or dur_sec > max_s):
            filtered_out += 1
            continue

        score = 0
        if prio == "karaoke_first":
            score = 20 if is_karaoke else (10 if is_official else 0)
        elif prio == "official_first":
            score = 20 if is_official else (10 if is_karaoke else 0)
        elif prio == "karaoke_only":
            score = 30 if is_karaoke else (-10 if not is_official else -5)
        elif prio == "official_only":
            score = 30 if is_official else (-10 if not is_karaoke else -5)
        # Mild bonus for typical song length (2..6 min) when duration is known
        if 120 <= dur_sec <= 360:
            score += 2
        kept.append((score, -idx, item))

    if prio == "karaoke_only":
        only = [x for x in kept if x[2]["is_karaoke"]]
        if only:
            filtered_out += len(kept) - len(only)
            kept = only
    elif prio == "official_only":
        only = [x for x in kept if x[2]["is_official"]]
        if only:
            filtered_out += len(kept) - len(only)
            kept = only

    if prio != "none":
        kept.sort(key=lambda t: (t[0], t[1]), reverse=True)
    return {
        "items": [t[2] for t in kept[:limit]],
        "filtered_out": filtered_out,
    }


def youtube_api_key(db) -> str:
    """Liest den YouTube Data API v3 Key aus der DB (Karaoke-Zentrale) mit Env-Fallback."""
    row = db.execute("SELECT content FROM karaoke_defaults WHERE name='youtube_api_key'").fetchone()
    if row and row["content"]:
        val = str(row["content"]).strip()
        if val.startswith('"') and val.endswith('"'):
            try:
                val = str(json.loads(val)).strip()
            except ValueError:
                pass
        if val:
            return val
    return os.getenv("YOUTUBE_API_KEY", "").strip()


def save_youtube_session(db, raw):
    if not isinstance(raw, str) or len(raw) > 131072:
        raise HTTPException(422, "Bitte eine YouTube-Cookie-Datei (max. 128 KiB) auswählen.")
    rows = []
    now = time.time()
    has_login = False
    for line in raw.splitlines():
        line = line.removeprefix("#HttpOnly_")
        if not line or line.startswith("#"):
            continue
        fields = line.split("\t")
        if len(fields) != 7:
            raise HTTPException(422, "Cookie-Datei im Netscape-Format erforderlich.")
        domain, subdomains, path, secure, expires, name, value = fields
        if not re.fullmatch(r"\.?(?:[a-z0-9-]+\.)*youtube\.com", domain):
            continue
        if (subdomains != ("TRUE" if domain.startswith(".") else "FALSE")
                or secure not in ("TRUE", "FALSE") or not path.startswith("/")
                or not re.fullmatch(r"[0-9]{1,12}", expires)):
            raise HTTPException(422, "Ungültiger YouTube-Cookie-Eintrag.")
        if int(expires) and int(expires) <= now:
            continue
        rows.append(line)
        if name in {"SID", "SAPISID", "__Secure-3PSID", "__Secure-1PSID"} and value:
            has_login = True
    if not has_login:
        raise HTTPException(422, "Keine gültigen YouTube-Anmeldecookies gefunden.")
    db.execute("""INSERT INTO karaoke_defaults(name,content) VALUES('youtube_session',?)
        ON CONFLICT(name) DO UPDATE SET content=excluded.content""",
        ("# Netscape HTTP Cookie File\n" + "\n".join(rows) + "\n",))


def youtube_api_key_info(db) -> dict:
    """Gibt maskierte Status-Infos zum konfigurierten YouTube API Key zurück."""
    row = db.execute("SELECT content FROM karaoke_defaults WHERE name='youtube_api_key'").fetchone()
    db_val = ""
    if row and row["content"]:
        db_val = str(row["content"]).strip()
        if db_val.startswith('"') and db_val.endswith('"'):
            try:
                db_val = str(json.loads(db_val)).strip()
            except ValueError:
                pass
    env_val = os.getenv("YOUTUBE_API_KEY", "").strip()
    active = db_val or env_val
    source = "db" if db_val else ("env" if env_val else "none")
    masked = ""
    if active:
        masked = f"{active[:4]}••••{active[-4:]}" if len(active) >= 10 else "••••••••"
    return {"configured": bool(active), "source": source, "masked": masked}


def save_youtube_api_key(db, raw_key: str = "", clear: bool = False) -> dict:
    """Speichert oder entfernt den YouTube Data API v3 Key dauerhaft in karaoke_defaults."""
    if clear:
        db.execute("DELETE FROM karaoke_defaults WHERE name='youtube_api_key'")
        _YT_SEARCH_CACHE.clear()
        return youtube_api_key_info(db)
    cleaned = str(raw_key or "").strip()
    if not cleaned:
        return youtube_api_key_info(db)
    if len(cleaned) < 10 or len(cleaned) > 200 or any(ch.isspace() for ch in cleaned):
        raise HTTPException(422, "Ungültiger YouTube API Key (10–200 Zeichen, keine Leerzeichen).")
    db.execute(
        """INSERT INTO karaoke_defaults(name,content) VALUES('youtube_api_key',?)
           ON CONFLICT(name) DO UPDATE SET content=excluded.content""",
        (cleaned,),
    )
    _YT_SEARCH_CACHE.clear()
    return youtube_api_key_info(db)


def _fmt_yt_duration(seconds) -> str:
    try:
        sec = int(float(seconds))
    except (TypeError, ValueError):
        return ""
    if sec <= 0:
        return ""
    m, s = divmod(sec, 60)
    h, m = divmod(m, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"


def search_youtube(api_key: str, query: str, limit: int = 8, yt_filter: dict | None = None) -> dict:
    """Sucht YouTube-Videos per YouTube Data API v3 (wenn Key hinterlegt) mit automatischem yt-dlp-Fallback."""
    q = str(query or "").strip()
    if len(q) < 2:
        return {"items": [], "source": "none", "has_api_key": bool(api_key), "api_error": "", "filtered_out": 0}
    q = q[:120]
    lim = max(1, min(15, int(limit or 8)))
    flt = normalize_yt_filter({"yt_filter": yt_filter or {}})
    search_q = q
    low_q = q.lower()
    if flt["priority"] == "karaoke_only" and "karaoke" not in low_q and "instrumental" not in low_q:
        search_q = f"{q} karaoke"[:120]
    elif flt["priority"] == "official_only" and "official" not in low_q:
        search_q = f"{q} official video"[:120]
    fetch_lim = min(15, max(lim, 12))
    cache_key = (bool(api_key), search_q.casefold(), fetch_lim)
    now = time.time()
    cached = _YT_SEARCH_CACHE.get(cache_key)
    raw_res = cached[1] if (cached and (now - cached[0]) < 180) else None

    if raw_res is None:
        items: list[dict] = []
        source = "none"
        api_error = ""

        if api_key:
            try:
                r = httpx.get(
                    "https://www.googleapis.com/youtube/v3/search",
                    params={
                        "part": "snippet",
                        "type": "video",
                        "videoEmbeddable": "true",
                        "maxResults": fetch_lim,
                        "q": search_q,
                        "key": api_key,
                    },
                    timeout=6.0,
                )
                if r.status_code == 200:
                    payload = r.json()
                    for entry in payload.get("items") or []:
                        vid = str(((entry.get("id") or {}).get("videoId")) or "").strip()
                        if not _YT_ID_RE.fullmatch(vid):
                            continue
                        snip = entry.get("snippet") or {}
                        thumbs = snip.get("thumbnails") or {}
                        thumb = (
                            (thumbs.get("medium") or {}).get("url")
                            or (thumbs.get("high") or {}).get("url")
                            or (thumbs.get("default") or {}).get("url")
                            or f"https://i.ytimg.com/vi/{vid}/mqdefault.jpg"
                        )
                        items.append({
                            "youtube_id": vid,
                            "title": html_lib.unescape(str(snip.get("title") or "").strip())[:140] or f"YouTube · {vid}",
                            "channel": html_lib.unescape(str(snip.get("channelTitle") or "").strip())[:80],
                            "thumbnail": str(thumb),
                            "duration": "",
                            "duration_sec": 0,
                        })
                    if items:
                        try:
                            vr = httpx.get(
                                "https://www.googleapis.com/youtube/v3/videos",
                                params={
                                    "part": "contentDetails",
                                    "id": ",".join(it["youtube_id"] for it in items),
                                    "key": api_key,
                                },
                                timeout=5.0,
                            )
                            if vr.status_code == 200:
                                dur_map = {
                                    str(v.get("id") or ""): _parse_iso_duration(((v.get("contentDetails") or {}).get("duration")) or "")
                                    for v in (vr.json().get("items") or [])
                                }
                                for it in items:
                                    dsec = dur_map.get(it["youtube_id"], 0)
                                    it["duration_sec"] = dsec
                                    it["duration"] = _fmt_yt_duration(dsec)
                        except Exception as exc:
                            logging.warning("YouTube Data API v3 Dauer-Abruf fehlgeschlagen: %s", exc)
                    source = "api"
                else:
                    try:
                        err_msg = ((r.json().get("error") or {}).get("message")) or f"HTTP {r.status_code}"
                    except ValueError:
                        err_msg = f"HTTP {r.status_code}"
                    api_error = str(err_msg)[:180]
                    logging.warning("YouTube Data API v3 Fehler (%s): %s", r.status_code, api_error)
            except Exception as exc:
                api_error = str(exc)[:160]
                logging.warning("YouTube Data API v3 nicht erreichbar: %s", exc)

        if source != "api":
            try:
                proc = subprocess.run(
                    [
                        "yt-dlp",
                        "--flat-playlist",
                        "--dump-single-json",
                        "--no-warnings",
                        "--skip-download",
                        f"ytsearch{fetch_lim}:{search_q}",
                    ],
                    capture_output=True,
                    text=True,
                    timeout=10,
                    check=False,
                )
                if proc.returncode == 0 and proc.stdout.strip():
                    data = json.loads(proc.stdout)
                    for entry in (data.get("entries") or [])[:fetch_lim]:
                        if not isinstance(entry, dict):
                            continue
                        vid = str(entry.get("id") or "").strip()
                        if not _YT_ID_RE.fullmatch(vid):
                            continue
                        thumb = ""
                        thumbs = entry.get("thumbnails") or []
                        if isinstance(thumbs, list) and thumbs:
                            thumb = str(thumbs[-1].get("url") or "")
                        if not thumb:
                            thumb = f"https://i.ytimg.com/vi/{vid}/mqdefault.jpg"
                        try:
                            dsec = max(0, int(float(entry.get("duration") or 0)))
                        except (TypeError, ValueError):
                            dsec = 0
                        items.append({
                            "youtube_id": vid,
                            "title": str(entry.get("title") or "").strip()[:140] or f"YouTube · {vid}",
                            "channel": str(entry.get("channel") or entry.get("uploader") or "").strip()[:80],
                            "thumbnail": thumb,
                            "duration": _fmt_yt_duration(dsec),
                            "duration_sec": dsec,
                        })
                    source = "ytdlp"
            except Exception as exc:
                logging.warning("yt-dlp YouTube-Suche fehlgeschlagen: %s", exc)

        raw_res = {
            "items": items,
            "source": source,
            "has_api_key": bool(api_key),
            "api_error": api_error,
        }
        if items:
            if len(_YT_SEARCH_CACHE) >= 200:
                _YT_SEARCH_CACHE.clear()
            _YT_SEARCH_CACHE[cache_key] = (now, raw_res)

    ranked = filter_and_rank_youtube_results(raw_res.get("items") or [], flt, limit=lim)
    return {
        "items": ranked["items"],
        "filtered_out": ranked["filtered_out"],
        "source": raw_res.get("source", "none"),
        "has_api_key": bool(raw_res.get("has_api_key")),
        "api_error": raw_res.get("api_error", ""),
    }


def processing_policy(db):
    """Lädt die persistenten Verarbeitungs- & Zeitplan-Einstellungen aus der DB (überschreibt nichts bei Builds)."""
    row = db.execute("SELECT content FROM karaoke_defaults WHERE name='processing_policy'").fetchone()
    cfg = dict(DEFAULT_PROCESSING_POLICY)
    customized = False
    if row and row["content"]:
        try:
            saved = json.loads(row["content"])
            if isinstance(saved, dict):
                customized = True
                for k, v in saved.items():
                    if k in cfg:
                        cfg[k] = v
        except ValueError:
            pass
    if cfg["live_engine"] not in ENGINES:
        cfg["live_engine"] = DEFAULT_PROCESSING_POLICY["live_engine"]
    if cfg["batch_engine"] not in ENGINES:
        cfg["batch_engine"] = DEFAULT_PROCESSING_POLICY["batch_engine"]
    if cfg.get("whisper_model") not in WHISPER_MODELS:
        cfg["whisper_model"] = DEFAULT_PROCESSING_POLICY["whisper_model"]
    set_active_whisper_model(cfg["whisper_model"])
    if not _TIME_RE.match(str(cfg["window_start"])):
        cfg["window_start"] = DEFAULT_PROCESSING_POLICY["window_start"]
    if not _TIME_RE.match(str(cfg["window_end"])):
        cfg["window_end"] = DEFAULT_PROCESSING_POLICY["window_end"]
    try:
        cfg["max_per_window"] = max(1, min(100, int(cfg["max_per_window"])))
    except (TypeError, ValueError):
        cfg["max_per_window"] = DEFAULT_PROCESSING_POLICY["max_per_window"]
    cfg["customized"] = customized
    return cfg


def save_processing_policy(db, data):
    cur = processing_policy(db)
    cur.pop("customized", None)
    if data.get("live_engine") in ENGINES:
        cur["live_engine"] = data["live_engine"]
    if data.get("batch_engine") in ENGINES:
        cur["batch_engine"] = data["batch_engine"]
    if data.get("whisper_model") in WHISPER_MODELS:
        cur["whisper_model"] = data["whisper_model"]
        set_active_whisper_model(cur["whisper_model"])
    for bkey in ("live_override", "upgrade_light_tracks", "process_missing_tracks", "schedule_enabled", "pause_during_live"):
        if bkey in data:
            cur[bkey] = bool(data[bkey])
    for tkey in ("window_start", "window_end"):
        if tkey in data:
            val = str(data.get(tkey) or "").strip()
            if not _TIME_RE.match(val):
                raise HTTPException(422, f"Ungültige Uhrzeit für {tkey} (Format HH:MM).")
            cur[tkey] = val
    if "max_per_window" in data:
        try:
            cur["max_per_window"] = max(1, min(100, int(data["max_per_window"])))
        except (TypeError, ValueError):
            raise HTTPException(422, "Maximale Songs pro Zeitfenster muss zwischen 1 und 100 liegen.")
    db.execute(
        """INSERT INTO karaoke_defaults(name,content) VALUES('processing_policy',?)
           ON CONFLICT(name) DO UPDATE SET content=excluded.content""",
        (json.dumps(cur, ensure_ascii=False),),
    )
    cur["customized"] = True
    return cur


def effective_live_engine(db, channel_id, requested_mode):
    """Nutzt während eines laufenden Karaoke-Abends die konfigurierte Live-Engine, falls aktiviert."""
    mode = requested_mode if requested_mode in ENGINES else "light"
    pol = processing_policy(db)
    if not pol.get("live_override"):
        return mode
    row = db.execute("SELECT state FROM karaoke_channels WHERE channel_id=?", (channel_id,)).fetchone()
    if row and row["state"]:
        try:
            st = json.loads(row["state"])
            if st and st.get("event"):
                return pol["live_engine"]
        except ValueError:
            pass
    return mode


def in_time_window(now_hhmm, start_hhmm, end_hhmm):
    """Prüft, ob now_hhmm im Zeitfenster [start_hhmm, end_hhmm) liegt (inkl. Über-Nacht-Fenster wie 23:00–06:00)."""
    if start_hhmm == end_hhmm:
        return True
    if start_hhmm < end_hhmm:
        return start_hhmm <= now_hhmm < end_hhmm
    return now_hhmm >= start_hhmm or now_hhmm < end_hhmm


def lines(value):
    rows = [s.strip() for s in str(value).splitlines() if s.strip()]
    if len(rows)>100 or any(len(s)>160 for s in rows):
        raise HTTPException(422,"Maximal 100 Sprüche mit je 160 Zeichen.")
    return list(dict.fromkeys(rows))


def prompts(db,cfg):
    own = cfg.get("prompts", lines(cfg.get("empty_prompt","")))
    mode = cfg.get("prompt_mode","own" if own else "platform")
    return (platform_prompts(db) if mode != "own" else []) + (own if mode != "platform" else [])


def libraries(cfg,cid):
    return cfg.get("libraries") or [cfg.get("library") or cid]


def set_libraries(db,cfg,cid,values):
    if not isinstance(values,list) or not 1 <= len(values) <= 24 or any(type(v)!=int or not 0<=v<=2147483647 for v in values):
        raise HTTPException(422,"Bitte 1 bis 24 Bibliotheken auswählen.")
    ids = list(dict.fromkeys(v or cid for v in values))
    if cfg.get("event") and set(ids)!=set(libraries(cfg,cid)):
        raise HTTPException(409,"Bibliotheken zwischen den Abenden wechseln.")
    for v in ids:
        if v!=cid and not db.execute("SELECT id FROM channels WHERE id=? AND channel_visibility='public'",(v,)).fetchone():
            raise HTTPException(422,"Nur öffentliche Fremdkanäle auswählbar.")
    cfg.update(libraries=ids,library=ids[0] if ids[0]!=cid else 0)


def save_image(folder, value):
    if not value:
        return ""
    if not isinstance(value,str) or len(value)>4000000:
        raise HTTPException(422,"Bild zu groß.")
    try:
        with Image.open(io.BytesIO(base64.b64decode(value,validate=True)),formats=["PNG","JPEG","WEBP"]) as img:
            if img.width*img.height>12000000:
                raise ValueError()
            img.thumbnail((1920,1080))
            buf=io.BytesIO()
            ImageOps.exif_transpose(img).convert("RGB").save(buf,"JPEG",quality=88)
    except (ValueError,OSError,Image.DecompressionBombError) as err:
        raise HTTPException(422,"Ungültiges Hintergrundbild.") from err
    blob=buf.getvalue()
    key=hashlib.sha256(blob).hexdigest()
    directory=folder.parent/"karaoke-backgrounds"
    directory.mkdir(exist_ok=True,parents=True)
    (directory/(key+".jpg")).write_bytes(blob)
    return key


def youtube_id(url):
    try:
        u=urlsplit(str(url).strip())
        host=u.hostname
        parts=u.path.strip("/").split("/")
        if u.scheme in ("https","http") and not u.username and not u.port:
            if host=="youtu.be" and len(parts)==1:
                key=parts[0]
            elif host in ("youtube.com","www.youtube.com","m.youtube.com","music.youtube.com"):
                if u.path=="/watch":
                    key=parse_qs(u.query).get("v",[""])[0]
                elif len(parts)==2 and parts[0] in ("shorts","embed","live"):
                    key=parts[1]
                else:
                    key=""
            else:
                key=""
            if re.fullmatch(r"[a-zA-Z0-9_-]{11}",key):
                return key
    except ValueError:
        pass
    raise HTTPException(422,"Bitte einen direkten YouTube-Videolink eintragen.")


def suggest(db,cid,owner,e,secret,data,cfg=None):
    person=next((k for k,g in e["guests"].items() if secret and g["secret"]==secret),None)
    if not person:
        raise HTTPException(403,"Bitte erst als Gast anmelden.")
    raw_id=str(data.get("youtube_id") or "").strip()
    key=raw_id if _YT_ID_RE.fullmatch(raw_id) else youtube_id(data.get("url"))
    flt=normalize_yt_filter(cfg or {})
    if flt["enforce_duration"]:
        try:
            dsec=int(data.get("duration_sec") or 0)
        except (TypeError,ValueError):
            dsec=0
        if dsec>0 and (dsec<flt["min_duration_sec"] or dsec>flt["max_duration_sec"]):
            raise HTTPException(
                422,
                f"Songlänge außerhalb des erlaubten Bereichs ({flt['min_duration_sec']//60}–{flt['max_duration_sec']//60} Min.).",
            )
    pending=db.execute("SELECT guest,youtube_id FROM karaoke_requests WHERE event_code=? AND status IN ('pending','importing','added')",(e["join"],)).fetchall()
    if any(v["youtube_id"]==key for v in pending):
        raise HTTPException(409,"Dieses Video wurde bereits vorgeschlagen.")
    if any(x.get("key")==key for x in (e.get("queue") or [])+(e.get("away") or [])):
        raise HTTPException(409,"Dieser Song steht schon auf der Warteliste.")
    if sum(v["guest"]==person for v in pending)>=5:
        raise HTTPException(409,"Maximal fünf Vorschläge pro Gast.")
    now=int(time.time())
    req_id=secrets.token_hex(16)
    title=str(data.get("title") or "").strip()[:140] or "YouTube · "+key
    db.execute("""INSERT INTO karaoke_requests(id,channel_id,owner_id,event_code,guest,sender,youtube_id,title,status,created)
        VALUES(?,?,?,?,?,?,?,?,?,?)""",(req_id,cid,owner,e["join"],person,e["guests"][person]["name"],key,
          title,"pending",now))
    # Direkt in die Warteliste einreihen, damit die eingereichte Reihenfolge erhalten bleibt
    q=e.setdefault("queue",[])
    e["sequence"]=e.get("sequence",0)+1
    q.append({
        "id":secrets.token_hex(8),
        "people":[person],
        "video":"",
        "title":title,
        "key":key,
        "youtube_id":key,
        "request_id":req_id,
        "order":e["sequence"],
        "submitted_at":now,
        "seconds":None,
    })
    return {"id":req_id,"youtube_id":key,"title":title,"status":"pending"}


def direct_import_request(db,background,importer,database,cid,owner_id,uid,e,sender_name,data):
    """Ermöglicht DJ/Host, einen YouTube-Treffer direkt freizugeben und herunterzuladen/aufzubereiten."""
    if not importer:
        raise HTTPException(503,"In der Vorschau ist der YouTube-Import ausgeschaltet.")
    raw_id=str(data.get("youtube_id") or "").strip()
    key=raw_id if _YT_ID_RE.fullmatch(raw_id) else youtube_id(data.get("url"))
    if db.execute("SELECT 1 FROM youtube_import_jobs WHERE status IN ('queued','running') LIMIT 1").fetchone():
        raise HTTPException(409,"Ein YouTube-Import läuft bereits. Bitte kurz warten.")
    existing=db.execute(
        "SELECT id,status FROM karaoke_requests WHERE event_code=? AND youtube_id=? ORDER BY created DESC LIMIT 1",
        (e["join"],key),
    ).fetchone()
    if existing and existing["status"] in ("importing","added"):
        raise HTTPException(409,"Dieser Song wird bereits importiert oder ist schon in der Songliste.")
    req_id=existing["id"] if existing and existing["status"] in ("pending","error","rejected") else secrets.token_hex(16)
    title=str(data.get("title") or "").strip()[:140] or "YouTube · "+key
    if existing and existing["status"] in ("pending","error","rejected"):
        db.execute("UPDATE karaoke_requests SET status='importing', title=?, error_message='' WHERE id=?",(title,req_id))
        item=dict(db.execute("SELECT * FROM karaoke_requests WHERE id=?",(req_id,)).fetchone())
    else:
        item={
            "id":req_id,"channel_id":cid,"owner_id":owner_id,"event_code":e["join"],
            "guest":"__host__","sender":str(sender_name or "DJ / Bühne")[:48],
            "youtube_id":key,"title":title,"status":"importing","created":int(time.time()),"video_id":"",
        }
        db.execute("""INSERT INTO karaoke_requests(id,channel_id,owner_id,event_code,guest,sender,youtube_id,title,status,created)
            VALUES(?,?,?,?,?,?,?,?,?,?)""",(item["id"],cid,owner_id,e["join"],item["guest"],item["sender"],key,
              title,"importing",item["created"]))
    job=secrets.token_hex(16)
    db.execute("INSERT INTO youtube_import_jobs(id,user_id,channel_id,status) VALUES(?,?,?,'queued')",(job,uid,cid))
    background.add_task(import_request,importer,database,job,item)
    return {"id":req_id,"youtube_id":key,"title":title,"status":"importing"}


def review(db,background,importer,database,cid,uid,e,data):
    item=db.execute("SELECT * FROM karaoke_requests WHERE event_code=? AND id=?",(e["join"],str(data.get("id")))).fetchone()
    if not item or item["status"] not in ("pending","error"):
        raise HTTPException(409,"Anfrage bereits bearbeitet.")
    if data["op"]=="reject":
        db.execute("UPDATE karaoke_requests SET status='rejected' WHERE id=?",(item["id"],))
        q=e.get("queue") or []
        before=len(q)
        q[:]=[x for x in q if x.get("request_id")!=item["id"] and not (not x.get("video") and x.get("youtube_id")==item["youtube_id"])]
        if len(q)!=before and item["guest"] and item["guest"]!="__host__":
            notifs=e.setdefault("notifications",[])
            notifs.append({
                "id":secrets.token_hex(6),
                "person":item["guest"],
                "text":f"❌ Dein Wunschsong „{item['title']}“ wurde abgelehnt und von der Warteliste entfernt.",
                "ts":int(time.time()),
            })
            if len(notifs)>60:
                del notifs[:-60]
        return
    if not importer:
        raise HTTPException(503,"In der Vorschau ist der YouTube-Import ausgeschaltet.")
    if db.execute("SELECT 1 FROM youtube_import_jobs WHERE status IN ('queued','running') LIMIT 1").fetchone():
        raise HTTPException(409,"Ein YouTube-Import läuft bereits. Bitte später bestätigen.")
    job=secrets.token_hex(16)
    db.execute("INSERT INTO youtube_import_jobs(id,user_id,channel_id,status) VALUES(?,?,?,'queued')",(job,uid,cid))
    db.execute("UPDATE karaoke_requests SET status='importing', error_message='' WHERE id=?",(item["id"],))
    background.add_task(import_request,importer,database,job,dict(item))


def _auto_queue_imported_request(db, cid, item, row):
    """Verknüpft den heruntergeladenen Song an der ursprünglichen Wartelisten-Position des Gastes (oder reiht ihn neu ein)."""
    person = str(item.get("guest") or "").strip()
    if not person or person == "__host__":
        return
    krow = db.execute("SELECT owner_id, state FROM karaoke_channels WHERE channel_id=?", (cid,)).fetchone()
    if not krow or not krow["state"]:
        return
    try:
        cfg = json.loads(krow["state"])
    except ValueError:
        return
    e = cfg.get("event")
    if not e or e.get("join") != item.get("event_code") or person not in (e.get("guests") or {}):
        return
    from modules.karaoke import advance, eligible, schedule
    now = int(time.time())
    song_obj = {"id": row["id"], "youtube_id": item["youtube_id"], "title": row["title"]}
    notifs = e.setdefault("notifications", [])
    q = e.setdefault("queue", [])
    existing = next(
        (
            x for x in q
            if x.get("request_id") == item.get("id")
            or (not x.get("video") and x.get("youtube_id") == item.get("youtube_id") and person in (x.get("people") or []))
        ),
        None,
    )
    if existing is not None:
        existing["video"] = row["id"]
        existing["title"] = row["title"]
        existing["key"] = item["youtube_id"] or row["id"]
        existing["youtube_id"] = item["youtube_id"]
        if not existing.get("submitted_at"):
            existing["submitted_at"] = int(item.get("created") or now)
        msg = f"🎉 Dein Wunschsong „{row['title']}“ wurde heruntergeladen! Sobald Lyrics & Spuren fertig sind, bist du an deiner Position dran."
    else:
        try:
            song_key = eligible(e, cfg, song_obj, [person], now)
            e["sequence"] = e.get("sequence", 0) + 1
            q.append({
                "id": secrets.token_hex(8),
                "people": [person],
                "video": row["id"],
                "title": row["title"],
                "key": song_key,
                "youtube_id": item["youtube_id"],
                "request_id": item.get("id", ""),
                "order": e["sequence"],
                "submitted_at": int(item.get("created") or now),
                "seconds": None,
            })
            if len(q) == 1:
                advance(e, cfg, now)
            elif cfg.get("locked") or cfg.get("no_consecutive", True):
                q[1:] = schedule(
                    {**e, "queue": q[1:], "history": e["history"] + q[:1]},
                    cfg.get("gap", 3) if cfg.get("locked") else 0,
                    cfg.get("no_consecutive", True),
                )
            msg = f"🎉 Dein Wunschsong „{row['title']}“ wurde freigegeben und automatisch auf die Warteliste gesetzt!"
        except HTTPException:
            msg = f"✅ Dein Wunschsong „{row['title']}“ ist jetzt in der Songliste verfügbar!"
    notifs.append({"id": secrets.token_hex(6), "person": person, "text": msg, "ts": now})
    if len(notifs) > 60:
        del notifs[:-60]
    db.execute(
        "UPDATE karaoke_channels SET state=? WHERE channel_id=?",
        (json.dumps(cfg, ensure_ascii=False), cid),
    )


def _friendly_import_error(raw: str) -> str:
    txt = str(raw or "").strip()
    if not txt:
        return "Unbekannter Fehler beim YouTube-Import (bitte erneut versuchen oder Server-Log prüfen)."
    low = txt.lower()
    hint = ""
    if "not a bot" in low or "confirm you're not a bot" in low or "confirm you’re not a bot" in low:
        hint = "YouTube Bot-Schutz aktiv (zu viele Abrufe ohne Login) – kurz warten oder anderes Video wählen."
    elif "confirm your age" in low or "age-restricted" in low or "sign in to confirm your age" in low:
        hint = "Altersbeschränktes YouTube-Video – kann ohne Login nicht geladen werden."
    elif "http error 429" in low or "too many requests" in low:
        hint = "YouTube Rate-Limit (HTTP 429) – bitte kurz warten und erneut versuchen."
    elif "private video" in low or "members-only" in low or "join this channel" in low:
        hint = "YouTube-Video ist privat oder nur für Kanalmitglieder."
    elif "video unavailable" in low or "not available in your country" in low or "geo" in low and "block" in low:
        hint = "YouTube-Video nicht verfügbar oder regional gesperrt – anderes Video wählen."
    elif "requested format is not available" in low:
        hint = "Kein passendes Video-/Audioformat von YouTube erhalten – erneut versuchen oder anderes Video wählen."
    elif "timed out" in low or "timeout" in low or "connection reset" in low or "temporary failure" in low:
        hint = "Zeitüberschreitung / Netzwerkfehler bei YouTube – bitte erneut versuchen."
    elif "no space left" in low:
        hint = "Kein freier Speicherplatz auf dem Server."
    snippet = txt[-320:] if len(txt) > 320 else txt
    return f"{hint} | Detail: {snippet}" if hint else snippet


def import_request(importer,database,job,item):
    key,cid=item["youtube_id"],item["channel_id"]
    exc_msg=""
    try:
        with closing(database()) as db:
            session = db.execute("SELECT content FROM karaoke_defaults WHERE name='youtube_session'").fetchone()
        args = (job, "https://www.youtube.com/watch?v="+key, "video", cid, None, False, True)
        if session:
            with tempfile.TemporaryDirectory() as private_dir:
                cookies = Path(private_dir) / "cookies.txt"
                cookies.write_text(session["content"], encoding="utf-8")
                importer(*args, karaoke_cookie_file=str(cookies))
        else:
            importer(*args)
    except Exception as exc:
        logging.exception("Karaoke-Import fehlgeschlagen")
        exc_msg=str(exc).strip()[:500] or type(exc).__name__
    with closing(database()) as db, db:
        row=db.execute("""SELECT v.id,v.title FROM videos v JOIN channels c ON c.id=v.channel_id
            WHERE v.channel_id=? AND c.user_id=? AND v.youtube_id=? AND COALESCE(v.is_movie,0)=0 AND COALESCE(v.is_short,0)=0""",
            (cid,item["owner_id"],key)).fetchone()
        err_text=""
        if not row:
            jrow=db.execute("SELECT message FROM youtube_import_jobs WHERE id=?",(job,)).fetchone()
            jmsg=(jrow["message"] if jrow and jrow["message"] else "").strip()
            raw_err=jmsg if (jmsg and not jmsg.startswith("Import abgeschlossen")) else (exc_msg or jmsg)
            err_text=_friendly_import_error(raw_err)
        db.execute("UPDATE karaoke_requests SET status=?,video_id=?,title=?,error_message=? WHERE id=?",
                   ("added" if row else "error",row["id"] if row else "",row["title"] if row else item["title"],err_text,item["id"]))
        if row:
            try:
                _auto_queue_imported_request(db, cid, item, row)
            except Exception:
                logging.exception("Automatisches Einreihen nach YouTube-Import fehlgeschlagen")
        else:
            db.execute("UPDATE youtube_import_jobs SET status='failed', message=? WHERE id=?",(err_text[:600],job))


def music_connection():
    base=os.getenv("SAL_MUSIC_API_URL","").strip().rstrip("/")
    key=os.getenv("SAL_MUSIC_API_KEY","").strip()
    if not base or not key:
        raise HTTPException(503,"SAL Music ist nicht verbunden.")
    return base,{"Authorization":"Bearer "+key}


def music_track(track_id):
    base,headers=music_connection()
    try:
        r=httpx.get(f"{base}/api/platform/video/karaoke/{track_id}",headers=headers,timeout=6,trust_env=False)
        r.raise_for_status()
        return r.json()
    except (httpx.HTTPError,ValueError) as exc:
        raise HTTPException(502,"SAL-Music-Titel nicht verfügbar oder nicht freigegeben.") from exc


def download_music(track_id,path):
    base,_=music_connection()
    with httpx.stream("GET",f"{base}/stream/public/{track_id}",timeout=60,trust_env=False) as response:
        response.raise_for_status()
        with path.open("wb") as stream:
            for block in response.iter_bytes():
                if stream.tell()+len(block)>250*1024**2:
                    raise ValueError("Audiolimit überschritten")
                stream.write(block)


def sync_lyrics(track_id,lyrics):
    try:
        base,headers=music_connection()
        text="\n".join(line["text"] for line in lyrics)
        r=httpx.put(f"{base}/api/platform/video/karaoke/{track_id}",headers=headers,json={"lyrics":text},timeout=10,trust_env=False)
        r.raise_for_status()
        return " · SAL Music: "+("Text ergänzt" if r.json()["updated"] else "vorhandenen Text erhalten")
    except Exception:
        logging.exception("Lyrics-Synchronisierung fehlgeschlagen")
        return " · SAL Music: Synchronisierung fehlgeschlagen"


def music_job(folder,video,track,engine,cid):
    enqueue_karaoke_job(folder,video,folder,track["title"],artist=track["artist"],mode=engine,
                        channel_id=cid,music_id=track["id"])

