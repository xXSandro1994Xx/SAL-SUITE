"""One serialized queue per channel. All mutations lock the channel before checking roles."""
import hashlib
import base64
import io
import json
import re
import subprocess
import math
from contextlib import closing, contextmanager
from urllib.parse import urlsplit
from urllib.parse import quote
import secrets
import time
from pathlib import Path

from fastapi import BackgroundTasks, HTTPException, Request
from modules import karaoke_sources as sources
from modules.karaoke_processor import ENGINES
from fastapi.responses import FileResponse, HTMLResponse, Response, RedirectResponse

from modules.packages import effective_user_entitlements
from modules.karaoke_processor import ai_capabilities, enqueue_karaoke_job, parse_song_metadata, read_track_meta, save_manual_lyrics, save_track_sync, select_lyrics_variant, track_dir


def check(ok, message="Keine Berechtigung.", status=403):
    if not ok:
        raise HTTPException(status, message)


def number(value, lower=1, upper=2147483647):
    check(type(value) is int and lower <= value <= upper, "Ungültige Zahl.", 422)
    return value


def label(value):
    check(isinstance(value, str) and 0 < len(value.strip()) <= 48, "Bitte einen Namen mit maximal 48 Zeichen eingeben.", 422)
    return value.strip()


DEFAULT_STAGE_SCALE = {
    "lyrics": 100,
    "current": 100,
    "current_duo": 100,
    "next": 100,
    "qr": 100,
    "crew": 100,
    "pause_current": 100,
    "pause_current_duo": 100,
    "pause_next": 100,
    "pause_qr": 100,
    "pause_crew": 100,
}


def normalize_stage_scale(cfg):
    raw = cfg.get("stage_scale") if isinstance(cfg, dict) else None
    out = dict(DEFAULT_STAGE_SCALE)
    if isinstance(raw, dict):
        for k in out:
            try:
                val = int(raw.get(k, 100))
                out[k] = max(50, min(180, val))
            except (TypeError, ValueError):
                pass
    return out


_CREW_ROLES = ("DJ", "Techniker", "Moderation")


def normalize_dj_profile(cfg):
    raw = cfg.get("dj_profile") if isinstance(cfg, dict) else None
    if not isinstance(raw, dict):
        return {"name": "", "photo": "", "crew": []}
    raw_crew = raw.get("crew")
    crew = []
    if isinstance(raw_crew, list):
        for entry in raw_crew[:3]:
            if not isinstance(entry, dict):
                continue
            role = str(entry.get("role") or "DJ").strip()
            if role not in _CREW_ROLES:
                role = "DJ"
            name = str(entry.get("name") or "").strip()[:48]
            photo = str(entry.get("photo") or "")
            if name or photo:
                crew.append({"role": role, "name": name, "photo": photo})
    elif raw.get("name") or raw.get("photo"):
        crew.append({
            "role": "DJ",
            "name": str(raw.get("name") or "").strip()[:48],
            "photo": str(raw.get("photo") or ""),
        })
    first = next((c for c in crew if c["name"]), crew[0] if crew else None)
    return {
        "name": first["name"] if first else str(raw.get("name") or "").strip()[:48],
        "photo": first["photo"] if first else str(raw.get("photo") or ""),
        "crew": crew,
    }


def initial():
    return dict(grant="package", until=0, library=0, djs={}, locked=True, separate=False,
                no_consecutive=True, lyric_highlight=True, lyrics_visible=True, stage_scale=dict(DEFAULT_STAGE_SCALE),
                yt_filter=dict(sources.DEFAULT_YT_FILTER),
                engine="light", empty_prompt="", dj_profile={"name": "", "photo": "", "crew": []},
                limit=2, minutes=60, gap=3, max_skips=3, dj_can_remove=True, event=None, log=[], archive=[])


def setup(db):
    sources.setup_sources(db)
    db.execute("UPDATE karaoke_requests SET status='error' WHERE status='importing'")
    db.execute("""CREATE TABLE IF NOT EXISTS karaoke_photos (
        event_code TEXT NOT NULL, person TEXT NOT NULL, jpeg TEXT NOT NULL,
        PRIMARY KEY(event_code,person))""")
    db.execute("""CREATE TABLE IF NOT EXISTS karaoke_channels (
        channel_id INTEGER PRIMARY KEY, owner_id INTEGER NOT NULL,
        state TEXT NOT NULL, join_code TEXT UNIQUE, screen_code TEXT UNIQUE, slug TEXT)""")
    try:
        cols = {r["name"] for r in db.execute("PRAGMA table_info(karaoke_channels)").fetchall()}
        if "slug" not in cols:
            db.execute("ALTER TABLE karaoke_channels ADD COLUMN slug TEXT")
    except Exception:
        try:
            db.execute("ALTER TABLE karaoke_channels ADD COLUMN IF NOT EXISTS slug TEXT")
        except Exception:
            pass
    try:
        db.execute("CREATE UNIQUE INDEX IF NOT EXISTS karaoke_channels_slug_idx ON karaoke_channels(slug) WHERE slug IS NOT NULL AND slug <> ''")
    except Exception:
        pass


_RESERVED_SLUGS = {
    "admin", "host", "dj", "join", "screen", "review", "channel-stage",
    "qr", "qr-slug", "api", "list", "tracks", "preview",
    "background", "wait-music", "youtube-search", "k", "go", "print",
    "manifest.webmanifest", "sw.js", "icon-192.png", "icon-512.png",
}


def clean_slug(value: str) -> str:
    s = re.sub(r"[^a-z0-9-]+", "-", str(value or "").strip().lower()).strip("-")
    s = re.sub(r"-{2,}", "-", s)
    if not s:
        return ""
    check(2 <= len(s) <= 48 and bool(re.fullmatch(r"[a-z0-9][a-z0-9-]{0,46}[a-z0-9]", s)),
          "Kurzlink muss 2–48 Zeichen lang sein (nur a–z, 0–9 und Bindestrich).", 422)
    check(s not in _RESERVED_SLUGS, "Dieser Kurzlink ist reserviert.", 422)
    return s


def clean_photo(value):
    from PIL import Image, ImageOps
    check(isinstance(value, str) and len(value) <= 120000, "Profilbild ist zu groß.", 422)
    try:
        raw = base64.b64decode(value, validate=True)
        with Image.open(io.BytesIO(raw), formats=["JPEG","PNG","WEBP"]) as img:
            check(max(img.size) <= 512, "Profilbild ist zu groß.", 422)
            photo = ImageOps.fit(ImageOps.exif_transpose(img).convert("RGB"), (144,144))
            buf = io.BytesIO()
            photo.save(buf, "JPEG", quality=84)
            return base64.b64encode(buf.getvalue()).decode("ascii")
    except (ValueError, OSError, Image.DecompressionBombError) as error:
        raise HTTPException(422, "Profilbild nicht lesbar.") from error


def _video_has_song_cols(db) -> bool:
    try:
        cols = {r["name"] for r in db.execute("PRAGMA table_info(videos)").fetchall()}
        return "song_title" in cols and "song_artist" in cols
    except Exception:
        return False


def track_info(cfg, video, title, db_song="", db_artist=""):
    override = cfg.get("tracks", {}).get(video)
    if override:
        return override
    s_db = (db_song or "").strip()
    a_db = (db_artist or "").strip()
    if s_db or a_db:
        parsed_song, parsed_artist = parse_song_metadata(title)
        return dict(song=s_db or parsed_song or title, artist=a_db or ("" if s_db else parsed_artist))
    song, artist = parse_song_metadata(title)
    return dict(song=song or title, artist=artist)


def normalize_wait_music(cfg):
    wm = cfg.get("wait_music")
    if isinstance(wm, dict):
        items = []
        seen = set()
        for raw in wm.get("items") or []:
            if not isinstance(raw, dict):
                continue
            t = str(raw.get("type") or "")
            ref = str(raw.get("ref") or "").strip()
            if t not in ("video", "upload", "sal_music") or not ref:
                continue
            key = f"{t}:{ref}"
            if key in seen:
                continue
            seen.add(key)
            iid = str(raw.get("id") or "").strip()[:32] or hashlib.sha1(key.encode()).hexdigest()[:12]
            items.append({
                "id": iid,
                "type": t,
                "ref": ref,
                "title": str(raw.get("title") or ref).strip()[:160],
                "visibility": str(raw.get("visibility") or ""),
            })
        mode = "rotate" if wm.get("mode") == "rotate" else "single"
        selected = str(wm.get("selected") or "")
        if items and not any(it["id"] == selected for it in items):
            selected = items[0]["id"]
        return {
            "enabled": bool(wm.get("enabled", bool(items))),
            "mode": mode,
            "selected": selected,
            "items": items,
        }
    legacy = int(cfg.get("music") or 0)
    if legacy > 0:
        iid = f"sal_{legacy}"
        return {
            "enabled": True,
            "mode": "single",
            "selected": iid,
            "items": [{"id": iid, "type": "sal_music", "ref": str(legacy), "title": f"SAL Music · Titel {legacy}", "visibility": ""}],
        }
    return {"enabled": False, "mode": "single", "selected": "", "items": []}


def karaoke_video_is_active(db, video_id: str) -> bool:
    """Erlaubt das Abspielen eines privaten Videos, solange es in einem laufenden Karaoke-Abend in der Warteliste oder Wartemusik steht."""
    try:
        rows = db.execute("SELECT state FROM karaoke_channels WHERE join_code IS NOT NULL").fetchall()
    except Exception:
        return False
    for row in rows:
        try:
            cfg = json.loads(row["state"])
            ev = cfg.get("event")
            if not ev:
                continue
            for item in ev.get("queue") or []:
                if item.get("video") == video_id:
                    return True
            wm = normalize_wait_music(cfg)
            if wm.get("enabled"):
                for item in wm.get("items") or []:
                    if item.get("type") == "video" and item.get("ref") == video_id:
                        return True
        except Exception:
            continue
    return False


def songs(db, channel):
    has_song_cols = _video_has_song_cols(db)
    extra = ", v.song_title, v.song_artist" if has_song_cols else ", '' AS song_title, '' AS song_artist"
    rows = db.execute(f"""SELECT v.id, v.title, v.youtube_id, v.visibility,v.channel_id{extra}
        FROM videos v JOIN channels c ON v.channel_id=c.id
        WHERE c.id=? AND c.channel_visibility!='private' AND v.visibility IN ('public', 'private')
        AND COALESCE(v.is_movie,0)=0 AND v.is_short=0 ORDER BY v.title""", (channel,))
    return {r["id"]: dict(r) for r in rows}


def catalog_for(db, cfg, cid):
    result = {}
    for lib in sources.libraries(cfg,cid):
        if lib != cid and not db.execute("SELECT id FROM channels WHERE id=? AND channel_visibility='public'",(lib,)).fetchone():
            continue
        result.update(songs(db,lib))
    for key,track in cfg.get("music_tracks",{}).items():
        result[key] = dict(id=key, title=track["artist"]+" – "+track["title"], song_title=track["title"],
                           song_artist=track["artist"], youtube_id="", music_id=track["id"])
    if cid not in sources.libraries(cfg,cid):
        added = {r["video_id"] for r in db.execute("""SELECT video_id FROM karaoke_requests
            WHERE channel_id=? AND status='added'""",(cid,))}
        if added:
            result.update({k:v for k,v in songs(db,cid).items() if k in added})
    return dict(sorted(result.items(),key=lambda pair:pair[1]["title"].casefold()))


def schedule(e, gap, no_consecutive=True):
    pending = sorted(e["queue"], key=lambda item: item.get("order", 0))
    past = e["history"][-max(gap, 1):] if (gap or no_consecutive) else []
    result = []
    while pending:
        index = -1
        if gap:
            recent = {p for item in past[-gap:] for p in item["people"]}
            index = next((i for i, item in enumerate(pending) if recent.isdisjoint(item["people"])), -1)
        if index < 0 and no_consecutive and past:
            last_people = set(past[-1]["people"])
            index = next((i for i, item in enumerate(pending) if last_people.isdisjoint(item["people"])), -1)
        if index < 0:
            index = 0
        item = pending.pop(index)
        result.append(item)
        past.append(item)
    return result


def eligible(e, cfg, song, people, now):
    active = e["queue"] + e["away"]
    check(all(sum(p in x["people"] for x in active) < 2 for p in people),
          "Maximal zwei offene Anmeldungen pro Person.", 409)
    key = song["youtube_id"] or song["id"]
    check(not any(x["key"] == key for x in active), "Dieser Song steht schon auf der Liste.", 409)
    played = [x for x in e["history"] if x["key"] == key]
    check(len(played) < cfg["limit"], "Tageslimit für diesen Song erreicht.", 409)
    if played:
        left = played[-1]["end"] + cfg["minutes"] * 60 - now
        check(left <= 0, f"Dieser Song ist in {(left+59)//60} Minuten wieder frei.", 409)
    return key


def advance(e, cfg, now):
    if not e["playing"] and e["queue"]:
        if cfg["locked"] or cfg.get("no_consecutive", True):
            e["queue"] = schedule(e, cfg["gap"] if cfg["locked"] else 0, cfg.get("no_consecutive", True))
        e["called"] = now


def queue_item_readiness(item, folder, req_by_id=None, req_by_yt=None):
    req = None
    if req_by_id and item.get("request_id"):
        req = req_by_id.get(item["request_id"])
    if not req and req_by_yt and item.get("youtube_id"):
        req = req_by_yt.get(item["youtube_id"])
    req_status = (req or {}).get("status", "")
    err_msg = (req or {}).get("error_message", "")
    yt_id = item.get("youtube_id") or (req or {}).get("youtube_id", "")
    req_id = item.get("request_id") or (req or {}).get("id", "")
    submitted_at = int(item.get("submitted_at") or (req or {}).get("created") or 0)
    video_id = str(item.get("video") or "").strip()

    if not video_id:
        if req_status == "error":
            reason = "Import fehlgeschlagen"
        elif req_status == "importing":
            reason = "Download läuft …"
        else:
            reason = "Wartet auf Freigabe & Download"
        return {
            "ready": False,
            "not_ready_reason": reason,
            "request_id": req_id,
            "request_status": req_status or "pending",
            "error_message": err_msg,
            "youtube_id": yt_id,
            "submitted_at": submitted_at,
            "track_status": "none",
            "track_progress": 0,
            "track_stage": "",
            "has_stems": False,
            "has_lyrics": False,
            "native_karaoke": False,
        }

    tm = read_track_meta(folder, video_id)
    t_status = tm.get("status", "none")
    has_stems = bool(tm.get("has_stems"))
    has_lyrics = bool(tm.get("has_lyrics"))
    native_karaoke = bool(tm.get("native_karaoke"))
    ready = True
    reason = ""
    if t_status in ("queued", "processing"):
        ready = False
        pct = int(tm.get("progress") or 0)
        stg = tm.get("stage") or "Spuren & Lyrics"
        reason = f"{stg} ({pct} %)"
    elif req_id and not has_lyrics and not native_karaoke:
        ready = False
        reason = "Lyrics noch nicht bereit"

    return {
        "ready": ready,
        "not_ready_reason": reason,
        "request_id": req_id,
        "request_status": req_status,
        "error_message": err_msg or (tm.get("message", "") if t_status == "error" else ""),
        "youtube_id": yt_id,
        "submitted_at": submitted_at,
        "track_status": t_status,
        "track_progress": int(tm.get("progress") or 0),
        "track_stage": tm.get("stage", ""),
        "has_stems": has_stems,
        "has_lyrics": has_lyrics,
        "native_karaoke": native_karaoke,
    }


def defer_unready_head(e, cfg, folder, req_by_id=None, req_by_yt=None) -> bool:
    """Verschiebt den vordersten Song um eine Position nach hinten, solange Video oder Lyrics noch nicht bereit sind."""
    if not e or e.get("playing"):
        return False
    q = e.get("queue") or []
    if len(q) < 2:
        return False
    if not sources.normalize_yt_filter(cfg).get("auto_defer_unready", True):
        return False
    head_info = queue_item_readiness(q[0], folder, req_by_id, req_by_yt)
    if head_info["ready"]:
        return False
    ready_idx = next(
        (i for i in range(1, len(q)) if queue_item_readiness(q[i], folder, req_by_id, req_by_yt)["ready"]),
        -1,
    )
    if ready_idx <= 0:
        return False
    unready_head = q[0]
    unready_head["auto_deferred"] = int(unready_head.get("auto_deferred", 0)) + 1
    ready_item = q.pop(ready_idx)
    q.insert(0, ready_item)
    return True


def duration(db, video, folder):
    name = db.execute("SELECT filename FROM videos WHERE id=?", (video,)).fetchone()
    if name and re.fullmatch(r"[a-f0-9]{32}\.(mp4|webm)", name["filename"] or ""):
        try:
            raw = subprocess.check_output(["ffprobe", "-v", "error", "-show_entries", "format=duration",
                                           "-of", "csv=p=0", str(folder / name["filename"])], timeout=4)
            return max(1, math.ceil(float(raw)))
        except (OSError, ValueError, OverflowError, subprocess.SubprocessError):
            pass
    return None


def action(cfg, e, data, actor, guest, catalog, now, probe=lambda video: None, staff=False):
    op = data.get("op")
    owner = actor in ("owner", "admin")
    host = actor in ("owner", "dj", "admin")
    mod = actor == "moderator"
    host_or_mod = host or mod
    free = owner or (host and not cfg["locked"]) or (mod and not cfg["locked"])
    can_remove = owner or ((actor in ("dj", "moderator")) and cfg.get("dj_can_remove", True))
    can_add_closed = host_or_mod or staff
    q = e["queue"]
    guests = e["guests"]
    me = next((p for p, g in guests.items() if g["secret"] == guest), None)
    if op == "manual":
        check(host_or_mod)
        manual_name = label(data.get("name"))
        me = next((p for p, g in guests.items() if not g["secret"] and
                   g["name"].casefold() == manual_name.casefold()), None)
    if op == "join" or (op == "manual" and not me):
        manual = op == "manual"
        check(host_or_mod if manual else guest and not me)
        name = label(data.get("name"))
        check(len(guests) < 500 and all(g["name"].casefold() != name.casefold() for g in guests.values()),
              "Name vergeben oder Abend voll.", 409)
        me = secrets.token_hex(8)
        guests[me] = dict(name=name, secret=None if manual else guest, visible=not manual and data.get("visible") is True)
        if not manual:
            return me
    if op == "profile":
        check(me)
        new_name = label(data.get("name"))
        check(all(p == me or g["name"].casefold() != new_name.casefold() for p, g in guests.items()),
              "Dieser Name ist bereits vergeben.", 409)
        guests[me]["name"] = new_name
        if "visible" in data:
            guests[me]["visible"] = data.get("visible") is True
        return me
    groups = e.setdefault("groups", {})
    if op == "rename_group":
        group = groups.get(str(data.get("id")))
        check(group and ((me and me in group["people"]) or host_or_mod))
        group["group_name"] = label(data.get("group_name"))
        return
    if op == "delete_chat":
        check(host_or_mod)
        msg_id = str(data.get("id") or "")
        chat_list = e.setdefault("chat", [])
        e["chat"] = [m for m in chat_list if m.get("id") != msg_id]
        return
    if op == "mute_guest":
        check(host_or_mod)
        target_id = str(data.get("id") or "")
        check(target_id and target_id in guests, "Gast nicht gefunden.", 404)
        muted = e.setdefault("muted_guests", [])
        if data.get("kick") is True:
            guests.pop(target_id, None)
            if target_id in muted:
                muted.remove(target_id)
            if not e.get("playing"):
                e["queue"] = [x for x in q if target_id not in x["people"]]
            elif len(q) > 1:
                e["queue"] = [q[0]] + [x for x in q[1:] if target_id not in x["people"]]
            e["away"] = [x for x in e.get("away", []) if target_id not in x["people"]]
            return {"kicked": True}
        if "muted" in data:
            want_mute = bool(data.get("muted"))
        else:
            want_mute = target_id not in muted
        if want_mute and target_id not in muted:
            muted.append(target_id)
        elif not want_mute and target_id in muted:
            muted.remove(target_id)
        return {"muted": want_mute}
    if op == "announce":
        check(host_or_mod)
        text = str(data.get("text") or "").strip()[:240]
        if not text:
            e["announcement"] = None
            return
        sender_name = str(data.get("_staff_name") or "").strip() or (
            "Moderation" if mod else ((cfg.get("dj_profile") or {}).get("name") or "DJ / Bühne")
        )
        e["announcement"] = {"text": text, "by": sender_name, "ts": now}
        chat_list = e.setdefault("chat", [])
        chat_list.append(dict(
            id=secrets.token_hex(6),
            ts=now,
            sender="__host__",
            name=f"📣 {sender_name}",
            host=True,
            scope="room",
            target="",
            text=text,
        ))
        if len(chat_list) > 120:
            del chat_list[:-120]
        return
    if op == "chat":
        text = str(data.get("text") or "").strip()
        check(0 < len(text) <= 240, "Bitte 1 bis 240 Zeichen eingeben.", 422)
        scope = str(data.get("scope") or "room")
        check(scope in ("room", "duet", "group"))
        target = str(data.get("target") or "")
        if host_or_mod and not me:
            default_label = "Moderation" if mod else ((cfg.get("dj_profile") or {}).get("name") or "DJ / Bühne")
            sender_id, sender_name, is_host_sender = "__host__", default_label, True
        else:
            check(me or actor == "public_user")
            if me and me in e.get("muted_guests", []):
                raise HTTPException(403, "Du wurdest im Chat stummgeschaltet.")
            sender_id = me or str(data.get("_public_uid") or "viewer")
            sender_name = guests[me]["name"] if me else str(data.get("_public_name") or "Zuschauer")
            is_host_sender = False
        if scope == "duet":
            check(target and target != sender_id and (target in guests or target == "__host__"))
        elif scope == "group":
            grp = groups.get(target)
            check(grp and (is_host_sender or (me and me in grp["people"])))
        chat_list = e.setdefault("chat", [])
        chat_list.append(dict(
            id=secrets.token_hex(6),
            ts=now,
            sender=sender_id,
            name=sender_name,
            host=is_host_sender,
            scope=scope,
            target=target,
            text=text,
        ))
        if len(chat_list) > 120:
            del chat_list[:-120]
        return
    if op == "leave":
        if host and not me:
            me = str(data.get("_host_person") or "") or None
        group = groups.get(str(data.get("id")))
        check(me and group and me in group["people"])
        if me == group["people"][0]:
            del groups[data["id"]]
        else:
            group["people"].remove(me)
        return
    if op in ("add", "manual", "accept", "decline", "participate"):
        if op in ("add", "accept", "participate") and e.get("queue_closed") and not can_add_closed:
            raise HTTPException(409, "Die Songliste ist geschlossen. Es werden nur noch die aktuellen Songs abgearbeitet.")
        if op == "participate" and host and not me:
            hpid = str(data.get("_host_person") or "").strip()
            hname = str(data.get("_host_name") or "").strip()[:48] or "DJ / Bühne"
            if hpid:
                if hpid not in guests:
                    guests[hpid] = dict(name=hname, secret=None, visible=False)
                else:
                    guests[hpid]["name"] = hname
                me = hpid
        check(me)
        people = [me]
        video = str(data.get("video"))
        if op == "participate":
            group = groups.get(str(data.get("id")))
            check(group and me not in group["people"], "Suche nicht mehr verfügbar.", 409)
            video = group["video"]
            people = group["people"] + [me]
        if op in ("accept", "decline"):
            invite = e["invites"].get(str(data.get("id")))
            check(invite and invite["to"] == me)
            del e["invites"][data["id"]]
            if op == "decline":
                return
            people.append(invite["by"])
            video = invite["video"]
        check(video in catalog, "Song nicht verfügbar.", 404)
        song = catalog[video]
        key = eligible(e, cfg, song, people, now)
        ident = secrets.token_hex(8)
        if op == "participate":
            if len(people) < group["size"]:
                group["people"] = people
                return
            del groups[data["id"]]
        if op == "add" and data.get("size"):
            check(not any(me == g["people"][0] for g in groups.values()), "Du hast bereits eine offene Suche.", 409)
            gname = str(data.get("group_name") or "").strip()[:48] or f"{guests[me]['name']}s Gruppe"
            groups[ident] = dict(people=people, video=video, title=song["title"], size=number(data["size"], 2, 6), group_name=gname)
            return
        other = str(data.get("partner") or "")
        if other and op == "add":
            check(other != me and other in guests and guests[other]["visible"])
            check(sum(i["by"] == me for i in e["invites"].values()) < 3, "Zu viele offene Anfragen.", 409)
            e["invites"][ident] = dict(by=me, to=other, video=video, title=song["title"])
            return
        e["sequence"] = e.get("sequence", 0) + 1
        q.append(dict(id=ident, people=people, video=video, title=song["title"], key=key,
                      youtube_id=song.get("youtube_id", ""), order=e["sequence"],
                      submitted_at=now, seconds=probe(video)))
        if len(q) == 1:
            advance(e, cfg, now)
        elif cfg["locked"] or cfg.get("no_consecutive", True):
            q[1:] = schedule({**e, "queue": q[1:], "history": e["history"] + q[:1]}, cfg["gap"] if cfg["locked"] else 0, cfg.get("no_consecutive", True))
        return
    if op == "ready":
        item = next((x for x in e["away"] if x["id"] == data.get("id") and me in x["people"]), None)
        check(item or host_or_mod)
        if not item:
            item = next((x for x in e["away"] if x["id"] == data.get("id")), None)
            check(item)
        e["away"].remove(item)
        e["sequence"] = e.get("sequence", 0) + 1
        item["order"] = e["sequence"]
        q.append(item)
        if len(q) == 1:
            advance(e, cfg, now)
        return
    check(host_or_mod)
    if op == "automatic":
        check(host and cfg.get("automatic"))
        e["run"] = data.get("run") is True
        if e["run"] and not e["playing"]:
            e["called"] = now
        return
    if op == "vocal":
        check(host)
        e["vocal_level"] = number(data.get("level"), 0, 100)
        return
    check(q and data.get("head") == q[0]["id"], "Liste geändert. Bitte erneut prüfen.", 409)
    if op in ("move", "remove"):
        check(free if op == "move" else can_remove)
        index = next((i for i, x in enumerate(q) if x["id"] == data.get("id")), -1)
        first = int(e["playing"])
        check(index >= first)
        item = q.pop(index)
        if op == "move":
            q.insert(number(data.get("position"), first, len(q)), item)
        if not e["playing"]:
            e["called"] = now
        return
    if op == "start":
        check(host)
        check(not e["playing"] and q[0].get("video") and q[0]["video"] in catalog,
              "Dieser Song wurde noch nicht heruntergeladen oder ist nicht startbereit.", 409)
        seconds = q[0].get("seconds")
        e.update(playing=True, started=now, paused=False, offset=0, length=max(1,seconds-2) if seconds else 90)
    elif op in ("pause", "resume"):
        check(host)
        check(e["playing"] and e["paused"] == (op == "resume"))
        if op == "pause":
            e["offset"] += now - e["started"]
        e.update(paused=op == "pause", started=now)
    elif op == "skip":
        check(not e["playing"], "Song läuft bereits.", 409)
        max_skips = int(cfg.get("max_skips", 3))
        item = q.pop(0)
        skips = int(item.get("skips", 0)) + 1
        item["skips"] = skips
        notifs = e.setdefault("notifications", [])
        if skips > max_skips:
            msg = (
                f"Dein Auftritt „{item['title']}“ wurde nach {max_skips}× Nach-hinten-Schieben automatisch von der Liste entfernt."
                if max_skips > 0
                else f"Dein Auftritt „{item['title']}“ wurde von der Liste entfernt, da du nicht an der Bühne warst."
            )
            for p in item["people"]:
                notifs.append({"id": secrets.token_hex(6), "person": p, "text": msg, "ts": now})
            if len(notifs) > 60:
                del notifs[:-60]
            advance(e, cfg, now)
            return {
                "removed": True,
                "skips": skips,
                "max_skips": max_skips,
                "message": (
                    f"„{item['title']}“ wurde nach {max_skips}× Nach-hinten-Schieben automatisch entfernt."
                    if max_skips > 0
                    else f"„{item['title']}“ wurde von der Liste entfernt."
                ),
            }
        e["sequence"] = e.get("sequence", 0) + 1
        item["order"] = e["sequence"]
        if q:
            if cfg["locked"] or cfg.get("no_consecutive", True):
                q[:] = schedule(e, cfg["gap"] if cfg["locked"] else 0, cfg.get("no_consecutive", True))
            q.append(item)
        else:
            q.append(item)
        e["called"] = now
        msg = f"Du warst nicht an der Bühne – „{item['title']}“ wurde ans Ende der Warteliste geschoben ({skips}/{max_skips})."
        for p in item["people"]:
            notifs.append({"id": secrets.token_hex(6), "person": p, "text": msg, "ts": now})
        if len(notifs) > 60:
            del notifs[:-60]
        return {
            "removed": False,
            "skips": skips,
            "max_skips": max_skips,
            "message": f"„{item['title']}“ wurde auf die letzte Warteposition geschoben ({skips}/{max_skips}).",
        }
    elif op == "absent":
        check(not e["playing"] and now >= e["called"] + 90, "Aufruf läuft noch.", 409)
        e["away"].append(q.pop(0))
        advance(e, cfg, now)
    elif op == "finish":
        check(host)
        check(e["playing"])
        check(free or e["offset"] + (0 if e["paused"] else now - e["started"]) >= e["length"],
              "Gesperrte Reihenfolge. Der Song läuft noch.", 409)
        e["history"].append(dict(q.pop(0), end=now))
        e.update(playing=False, paused=False)
        advance(e, cfg, now)
    else:
        raise HTTPException(422, "Unbekannte Aktion.")

def read_state(db, cid, write=False):
    channel = db.execute("SELECT user_id,title FROM channels WHERE id=?", (cid,)).fetchone()
    check(channel, "Kanal fehlt.", 404)
    uid = channel["user_id"]
    if write:
        db.execute("""INSERT INTO karaoke_channels(channel_id,owner_id,state) VALUES(?,?,?)
            ON CONFLICT(channel_id) DO NOTHING""", (cid, uid, json.dumps(initial())))
        db.execute("UPDATE karaoke_channels SET owner_id=owner_id WHERE channel_id=?", (cid,))
    row = db.execute("SELECT state FROM karaoke_channels WHERE channel_id=? AND owner_id=?", (cid, uid)).fetchone()
    return channel, json.loads(row["state"]) if row else initial()


def allowed(db, channel, cfg):
    if cfg["grant"] == "off":
        return False
    if cfg["grant"] == "free" and (not cfg["until"] or cfg["until"] > time.time()):
        return True
    owner = db.execute("SELECT creator_addon_slug,karaoke_addon FROM users WHERE id=?", (channel["user_id"],)).fetchone()
    return bool(owner and (owner["creator_addon_slug"] == "karaoke" or owner["karaoke_addon"]) and
                "karaoke" in effective_user_entitlements(db, channel["user_id"])["addon_slugs"])


def _render_karaoke_icon_png(size: int) -> bytes:
    """Erzeugt ein klares Mikrofon/Bühnen-PWA-Icon via Pillow."""
    from PIL import Image, ImageDraw

    img = Image.new("RGBA", (size, size), (15, 17, 26, 255))
    draw = ImageDraw.Draw(img)
    pad = int(size * 0.06)
    rad = int(size * 0.22)
    # Hintergrund-Karte mit Verlauf-Optik (konzentrischer Bühnen-Spot)
    draw.rounded_rectangle([pad, pad, size - pad, size - pad], radius=rad, fill=(22, 31, 56, 255), outline=(116, 234, 211, 220), width=max(3, size // 42))
    cx, cy = size // 2, size // 2
    spot_r = int(size * 0.34)
    draw.ellipse([cx - spot_r, int(size * 0.14), cx + spot_r, int(size * 0.14) + spot_r * 2], fill=(101, 85, 216, 85))
    # Mikrofon-Kopf
    mw = int(size * 0.22)
    mh = int(size * 0.34)
    mx0, my0 = cx - mw // 2, int(size * 0.20)
    mx1, my1 = cx + mw // 2, my0 + mh
    draw.rounded_rectangle([mx0, my0, mx1, my1], radius=mw // 2, fill=(116, 234, 211, 255))
    # Mikrofon-Gitterlinien
    line_w = max(2, size // 64)
    for frac in (0.35, 0.5, 0.65):
        ly = my0 + int(mh * frac)
        draw.line([mx0 + int(mw * 0.22), ly, mx1 - int(mw * 0.22), ly], fill=(15, 23, 42, 200), width=line_w)
    # Mikrofon-Bügel (U-Bogen)
    arc_w = int(size * 0.36)
    arc_h = int(size * 0.32)
    ax0, ay0 = cx - arc_w // 2, int(size * 0.33)
    ax1, ay1 = cx + arc_w // 2, ay0 + arc_h
    stroke = max(5, size // 22)
    draw.arc([ax0, ay0, ax1, ay1], start=0, end=180, fill=(248, 250, 252, 255), width=stroke)
    # Ständer & Fuß
    stem_top = ay1 - stroke // 2
    stem_bot = int(size * 0.78)
    draw.line([cx, stem_top, cx, stem_bot], fill=(248, 250, 252, 255), width=stroke)
    foot_w = int(size * 0.28)
    draw.line([cx - foot_w // 2, stem_bot, cx + foot_w // 2, stem_bot], fill=(116, 234, 211, 255), width=stroke)
    buf = io.BytesIO()
    img.save(buf, format="PNG", optimize=True)
    return buf.getvalue()


_PWA_ICON_CACHE = {}


def install_karaoke(app, database, current, admin, prefix, folder, importer=None, role_lookup=None):
    html = Path(__file__).with_name("karaoke.html").read_text(encoding="utf-8").replace("__PREFIX__", prefix)
    dj_html_path = Path(__file__).with_name("karaoke_dj.html")

    def _read_dj_html():
        if dj_html_path.is_file():
            return dj_html_path.read_text(encoding="utf-8").replace("__PREFIX__", prefix)
        return html

    @contextmanager
    def transaction():
        with closing(database()) as db, db:
            yield db

    @app.get("/karaoke/manifest.webmanifest")
    def karaoke_manifest():
        manifest = {
            "name": "SAL Karaoke",
            "short_name": "SAL Karaoke",
            "description": "Live-Karaoke für Gäste: Songs suchen, anmelden, Duette & Chat.",
            "start_url": f"{prefix}/karaoke",
            "scope": f"{prefix}/karaoke",
            "display": "standalone",
            "orientation": "portrait-primary",
            "theme_color": "#0f111a",
            "background_color": "#0f111a",
            "lang": "de",
            "icons": [
                {"src": f"{prefix}/karaoke/icon-192.png", "sizes": "192x192", "type": "image/png", "purpose": "any maskable"},
                {"src": f"{prefix}/karaoke/icon-512.png", "sizes": "512x512", "type": "image/png", "purpose": "any maskable"},
            ],
        }
        return Response(
            json.dumps(manifest, ensure_ascii=False),
            media_type="application/manifest+json; charset=utf-8",
            headers={"Cache-Control": "public, max-age=3600"},
        )

    @app.get("/karaoke/dj/manifest.webmanifest")
    def karaoke_dj_manifest():
        manifest = {
            "name": "SAL Karaoke DJ & Mod",
            "short_name": "Karaoke DJ",
            "description": "DJ- & Moderatoren-Konsole für Warteliste, Text-Sync, Gesangsmixer & Chat-Moderation.",
            "start_url": f"{prefix}/karaoke/dj",
            "scope": f"{prefix}/karaoke",
            "display": "standalone",
            "orientation": "any",
            "theme_color": "#0f111a",
            "background_color": "#0f111a",
            "lang": "de",
            "icons": [
                {"src": f"{prefix}/karaoke/icon-192.png", "sizes": "192x192", "type": "image/png", "purpose": "any maskable"},
                {"src": f"{prefix}/karaoke/icon-512.png", "sizes": "512x512", "type": "image/png", "purpose": "any maskable"},
            ],
        }
        return Response(
            json.dumps(manifest, ensure_ascii=False),
            media_type="application/manifest+json; charset=utf-8",
            headers={"Cache-Control": "public, max-age=3600"},
        )

    @app.get("/karaoke/icon-{size}.png")
    def karaoke_pwa_icon(size: int):
        check(size in (192, 512), "Icon-Größe nicht unterstützt.", 404)
        png = _PWA_ICON_CACHE.get(size)
        if not png:
            png = _render_karaoke_icon_png(size)
            _PWA_ICON_CACHE[size] = png
        return Response(png, media_type="image/png", headers={"Cache-Control": "public, max-age=86400"})

    @app.get("/karaoke/sw.js")
    def karaoke_service_worker():
        sw_js = f"""const CACHE_NAME = 'sal-karaoke-pwa-v1';
const SHELL_ASSETS = [
  '{prefix}/karaoke/icon-192.png',
  '{prefix}/karaoke/icon-512.png',
  '{prefix}/karaoke/manifest.webmanifest',
  '{prefix}/karaoke/dj/manifest.webmanifest'
];

self.addEventListener('install', event => {{
  event.waitUntil(
    caches.open(CACHE_NAME).then(cache => cache.addAll(SHELL_ASSETS).catch(() => {{}}))
  );
  self.skipWaiting();
}});

self.addEventListener('activate', event => {{
  event.waitUntil(
    caches.keys().then(keys => Promise.all(keys.filter(k => k !== CACHE_NAME).map(k => caches.delete(k))))
  );
  self.clients.claim();
}});

self.addEventListener('fetch', event => {{
  const req = event.request;
  if (req.method !== 'GET') return;
  const url = new URL(req.url);
  if (url.pathname.includes('/karaoke/api/') || url.pathname.includes('/karaoke/list/') || url.pathname.includes('/karaoke/tracks/') || url.pathname.includes('/karaoke/youtube-search/')) {{
    event.respondWith(
      fetch(req).catch(() => new Response(JSON.stringify({{ detail: 'Offline – keine Verbindung zum Karaoke-Server.' }}), {{
        status: 503,
        headers: {{ 'Content-Type': 'application/json' }}
      }}))
    );
    return;
  }}
  if (req.mode === 'navigate' || (req.headers.get('accept') || '').includes('text/html')) {{
    event.respondWith(
      fetch(req).then(res => {{
        const copy = res.clone();
        caches.open(CACHE_NAME).then(c => c.put(req, copy).catch(() => {{}}));
        return res;
      }}).catch(() => caches.match(req).then(cached => cached || new Response(
        '<!doctype html><html lang="de"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>SAL Karaoke Offline</title><style>body{{margin:0;min-height:100vh;display:grid;place-items:center;background:#0f111a;color:#f8fafc;font:16px/1.5 system-ui;text-align:center;padding:24px}}.box{{max-width:400px;background:#161f34;border:1px solid #334155;border-radius:18px;padding:24px}}button{{margin-top:14px;padding:10px 18px;border:0;border-radius:10px;background:#74ead3;color:#061a21;font-weight:700;cursor:pointer}}</style></head><body><div class="box"><div style="font-size:40px">🎤</div><h2>Keine Internetverbindung</h2><p>SAL Karaoke braucht eine aktive Verbindung zum Abend. Bitte WLAN oder Mobilfunk prüfen.</p><button onclick="location.reload()">Erneut versuchen</button></div></body></html>',
        {{ status: 503, headers: {{ 'Content-Type': 'text/html; charset=utf-8' }} }}
      )))
    );
    return;
  }}
  event.respondWith(
    caches.match(req).then(cached => cached || fetch(req).then(res => {{
      if (res.ok && SHELL_ASSETS.some(p => url.pathname.endsWith(p))) {{
        const copy = res.clone();
        caches.open(CACHE_NAME).then(c => c.put(req, copy).catch(() => {{}}));
      }}
      return res;
    }}))
  );
}});
"""
        return Response(
            sw_js,
            media_type="application/javascript; charset=utf-8",
            headers={"Cache-Control": "no-cache", "Service-Worker-Allowed": f"{prefix}/karaoke"},
        )

    @app.get("/karaoke/dj")
    @app.get("/karaoke/dj/{ref}")
    def dj_console_shell(request: Request):
        if not current(request):
            path = request.url.path
            dest = prefix + path[path.index("/karaoke"):]
            return RedirectResponse(prefix + "/login?next=" + quote(dest, safe=""), status_code=303)
        return HTMLResponse(_read_dj_html(), headers={"Referrer-Policy": "no-referrer", "Cache-Control": "no-store"})

    @app.get("/karaoke")
    @app.get("/karaoke/admin")
    @app.get("/karaoke/host/{ref}")
    @app.get("/karaoke/review/{ref}")
    @app.get("/karaoke/join/{ref}")
    @app.get("/karaoke/screen/{ref}")
    @app.get("/karaoke/channel-stage/{ref}")
    def shell(request: Request):
        path = request.url.path
        if "/join/" not in path and "/screen/" not in path and "/channel-stage/" not in path:
            if not current(request):
                dest = prefix + path[path.index("/karaoke"):]
                return RedirectResponse(prefix + "/login?next=" + quote(dest, safe=""), status_code=303)
            if path.endswith("/admin"):
                admin(request)
        return HTMLResponse(html, headers={"Referrer-Policy": "no-referrer", "Cache-Control": "no-store"})

    @app.get("/karaoke/background/{key}")
    def background_image(key: str):
        check(re.fullmatch("[a-f0-9]{64}",key), "Bild fehlt.",404)
        path=folder.parent/"karaoke-backgrounds"/(key+".jpg")
        check(path.is_file(),"Bild fehlt.",404)
        return FileResponse(path,media_type="image/jpeg")

    _WAIT_AUDIO_EXTS = {
        ".mp3": "audio/mpeg",
        ".m4a": "audio/mp4",
        ".aac": "audio/aac",
        ".wav": "audio/wav",
        ".ogg": "audio/ogg",
        ".opus": "audio/opus",
        ".flac": "audio/flac",
        ".webm": "audio/webm",
    }

    @app.get("/karaoke/wait-music/{cid}/{filename}")
    def wait_music_file(cid: int, filename: str):
        check(re.fullmatch(r"[a-f0-9]{16,32}\.(mp3|m4a|aac|wav|ogg|opus|flac|webm)", filename), "Audiodatei fehlt.", 404)
        path = folder.parent / "karaoke-waitmusic" / str(cid) / filename
        check(path.is_file(), "Audiodatei fehlt.", 404)
        media_type = _WAIT_AUDIO_EXTS.get(path.suffix.lower(), "application/octet-stream")
        return FileResponse(path, media_type=media_type, headers={"Cache-Control": "public, max-age=3600"})

    @app.get("/karaoke/channel-videos/{cid}")
    def karaoke_channel_videos(cid: int, request: Request):
        user = current(request)
        check(user, "Bitte anmelden.", 401)
        elevated = False
        try:
            elevated = bool(admin(request))
        except HTTPException as error:
            if error.status_code != 403:
                raise
        with transaction() as db:
            channel, cfg = read_state(db, cid)
            check(elevated or user["id"] == channel["user_id"] or str(user["id"]) in cfg["djs"], "Keine Berechtigung.", 403)
            has_song_cols = _video_has_song_cols(db)
            extra = ", song_title, song_artist" if has_song_cols else ", '' AS song_title, '' AS song_artist"
            rows = db.execute(
                f"""SELECT id, title, visibility{extra}
                    FROM videos
                    WHERE channel_id=? AND visibility IN ('public', 'private')
                      AND COALESCE(is_movie,0)=0 AND is_short=0
                    ORDER BY title COLLATE NOCASE""",
                (cid,),
            ).fetchall()
        items = []
        for r in rows:
            ti = track_info(cfg, r["id"], r["title"] or "", r["song_title"], r["song_artist"])
            items.append({
                "id": r["id"],
                "title": r["title"] or "",
                "song": ti["song"],
                "artist": ti["artist"],
                "visibility": r["visibility"] or "private",
            })
        return {"videos": items}

    @app.post("/karaoke/wait-music/{cid}/upload")
    async def karaoke_wait_music_upload(cid: int, request: Request):
        user = current(request)
        check(user, "Bitte anmelden.", 401)
        elevated = False
        try:
            elevated = bool(admin(request))
        except HTTPException as error:
            if error.status_code != 403:
                raise
        form = await request.form()
        uploads = [f for f in form.getlist("files") if hasattr(f, "filename") and getattr(f, "filename", "")]
        check(bool(uploads), "Bitte mindestens eine Audiodatei auswählen.", 422)
        check(len(uploads) <= 15, "Maximal 15 Dateien gleichzeitig hochladen.", 422)
        with transaction() as db:
            channel, cfg = read_state(db, cid, write=True)
            check(elevated or user["id"] == channel["user_id"], "Nur Kanalinhaber oder Admin dürfen Wartemusik hochladen.", 403)
            wm = normalize_wait_music(cfg)
            existing_uploads = sum(1 for it in wm["items"] if it["type"] == "upload")
            check(existing_uploads + len(uploads) <= 40, "Maximal 40 hochgeladene Wartemusik-Songs pro Kanal.", 422)
            dest_dir = folder.parent / "karaoke-waitmusic" / str(cid)
            dest_dir.mkdir(parents=True, exist_ok=True)
            added = []
            for up in uploads:
                orig_name = str(up.filename or "song.mp3")
                ext = Path(orig_name).suffix.lower()
                check(ext in _WAIT_AUDIO_EXTS, f"Nicht unterstütztes Audioformat ({ext or '?'}). Erlaubt: MP3, M4A, WAV, OGG, FLAC, AAC, OPUS, WEBM.", 422)
                raw = await up.read()
                check(0 < len(raw) <= 40 * 1024 * 1024, f"Datei „{orig_name}“ ist leer oder größer als 40 MB.", 422)
                safe_name = f"{secrets.token_hex(12)}{ext}"
                (dest_dir / safe_name).write_bytes(raw)
                stem = Path(orig_name).stem.strip()[:140] or "Hochgeladener Song"
                item = {
                    "id": "up_" + secrets.token_hex(6),
                    "type": "upload",
                    "ref": safe_name,
                    "title": stem,
                    "visibility": "",
                }
                wm["items"].append(item)
                added.append(item)
            if not wm["selected"] and wm["items"]:
                wm["selected"] = wm["items"][0]["id"]
            wm["enabled"] = True
            if len(wm["items"]) > 1 and len(added) > 1:
                wm["mode"] = "rotate"
            cfg["wait_music"] = wm
            e = cfg.get("event")
            db.execute(
                "UPDATE karaoke_channels SET owner_id=?,state=?,join_code=?,screen_code=? WHERE channel_id=?",
                (channel["user_id"], json.dumps(cfg, ensure_ascii=False), e and e["join"], e["screen"] if e and cfg["separate"] else None, cid),
            )
        return {"ok": True, "added": added, "wait_music": wm}

    @app.get("/karaoke/tracks/{video_id}/meta")
    def karaoke_track_meta(video_id: str):
        check(bool(re.fullmatch(r"[A-Za-z0-9_-]{1,64}", video_id)), "Ungültige Video-ID.", 422)
        return read_track_meta(folder, video_id)

    @app.get("/karaoke/tracks/{video_id}/{stem}")
    def karaoke_track_stem(video_id: str, stem: str):
        check(bool(re.fullmatch(r"[A-Za-z0-9_-]{1,64}", video_id)) and stem in ("instrumental", "vocals"), "Ungültige Spur.", 404)
        fpath = track_dir(folder, video_id) / f"{stem}.m4a"
        check(fpath.is_file(), "Karaoke-Spur nicht vorhanden.", 404)
        return FileResponse(fpath, media_type="audio/mp4", headers={"Cache-Control": "public, max-age=3600"})

    def authorize_track(request, user, video_id, data):
        try:
            admin(request)
            return
        except HTTPException as error:
            if error.status_code!=403:
                raise
        with transaction() as db:
            row=db.execute("SELECT channel_id FROM videos WHERE id=?", (video_id,)).fetchone()
            cid=number(data.get("channel_id") or (row["channel_id"] if row else None))
            channel,cfg=read_state(db,cid)
            if row and row["channel_id"]==cid:
                if user["id"]==channel["user_id"] or (role_lookup and role_lookup(db,cid,user["id"]) in ("admin","uploader")):
                    return
            check(allowed(db,channel,cfg) and (channel["user_id"]==user["id"] or str(user["id"]) in cfg["djs"])
                  and video_id in catalog_for(db,cfg,cid))

    @app.post("/karaoke/tracks/{video_id}/process")
    def karaoke_track_process(video_id: str, request: Request, data: dict):
        user = current(request)
        check(user, "Bitte anmelden.", 401)
        check(bool(re.fullmatch(r"[A-Za-z0-9_-]{1,64}", video_id)), "Ungültige Video-ID.", 422)
        authorize_track(request,user,video_id,data)
        req_mode = str(data.get("mode") or "light")
        if req_mode not in ENGINES:
            req_mode = "light"
        with transaction() as db:
            has_song_cols = _video_has_song_cols(db)
            extra = ", song_title, song_artist" if has_song_cols else ", '' AS song_title, '' AS song_artist"
            vrow = db.execute(f"SELECT id, title, filename, channel_id{extra} FROM videos WHERE id=?", (video_id,)).fetchone()
            check(vrow, "Video nicht gefunden.", 404)
            vpath = folder / (vrow["filename"] or "")
            check(vpath.is_file(), "Lokale Videodatei fehlt.", 404)
            title = (vrow["song_title"] or "").strip() or (vrow["title"] or "")
            artist = (vrow["song_artist"] or "").strip()
            eff_mode = sources.effective_live_engine(db, int(data.get("channel_id") or vrow["channel_id"]), req_mode)
        return enqueue_karaoke_job(folder, video_id, vpath, title, artist=artist, mode=eff_mode, channel_id=vrow["channel_id"])

    @app.post("/karaoke/tracks/{video_id}/lyrics")
    def karaoke_track_save_lyrics(video_id: str, request: Request, data: dict):
        user = current(request)
        check(user, "Bitte anmelden.", 401)
        check(bool(re.fullmatch(r"[A-Za-z0-9_-]{1,64}", video_id)), "Ungültige Video-ID.", 422)
        authorize_track(request,user,video_id,data)
        lrc = str(data.get("lrc") or "")
        lines = save_manual_lyrics(folder, video_id, lrc)
        sync = sources.sync_lyrics(int(video_id[6:]),lines) if re.fullmatch(r"music_\d+",video_id) and lines else ""
        return {"ok": True, "count": len(lines), "lyrics": lines,"sync":sync}

    @app.post("/karaoke/tracks/{video_id}/lyrics/generate")
    def karaoke_track_generate_lyrics(video_id: str, request: Request, data: dict):
        user = current(request)
        check(user, "Bitte anmelden.", 401)
        check(bool(re.fullmatch(r"[A-Za-z0-9_-]{1,64}", video_id)), "Ungültige Video-ID.", 422)
        authorize_track(request, user, video_id, data)
        force_ai = bool((data or {}).get("force_ai"))
        if video_id.startswith("music_") and video_id[6:].isdigit():
            track = sources.music_track(int(video_id[6:]))
            return enqueue_karaoke_job(
                folder, video_id, folder, track["title"], artist=track["artist"],
                mode="light", channel_id=data.get("channel_id"), music_id=track["id"], lyrics_only=True,
                force_ai_lyrics=force_ai,
            )
        with transaction() as db:
            has_song_cols = _video_has_song_cols(db)
            extra = ", song_title, song_artist" if has_song_cols else ", '' AS song_title, '' AS song_artist"
            vrow = db.execute(f"SELECT id, title, filename, channel_id{extra} FROM videos WHERE id=?", (video_id,)).fetchone()
            check(vrow, "Video nicht gefunden.", 404)
            vpath = folder / (vrow["filename"] or "")
            check(vpath.is_file(), "Lokale Videodatei fehlt.", 404)
            title = (vrow["song_title"] or "").strip() or (vrow["title"] or "")
            artist = (vrow["song_artist"] or "").strip()
        return enqueue_karaoke_job(
            folder, video_id, vpath, title, artist=artist,
            mode="light", channel_id=vrow["channel_id"], lyrics_only=True,
            force_ai_lyrics=force_ai,
        )

    @app.post("/karaoke/tracks/{video_id}/sync")
    def karaoke_track_save_sync(video_id: str, request: Request, data: dict):
        user = current(request)
        check(user, "Bitte anmelden.", 401)
        check(bool(re.fullmatch(r"[A-Za-z0-9_-]{1,64}", video_id)), "Ungültige Video-ID.", 422)
        authorize_track(request, user, video_id, data or {})
        saved = save_track_sync(
            folder,
            video_id,
            lyric_offset=(data or {}).get("lyric_offset", 0.0),
            lyric_rate=(data or {}).get("lyric_rate", 1.0),
        )
        return {"ok": True, **saved}

    @app.post("/karaoke/tracks/{video_id}/lyrics/select")
    def karaoke_track_select_lyrics(video_id: str, request: Request, data: dict):
        user = current(request)
        check(user, "Bitte anmelden.", 401)
        check(bool(re.fullmatch(r"[A-Za-z0-9_-]{1,64}", video_id)), "Ungültige Video-ID.", 422)
        authorize_track(request, user, video_id, data)
        src = str(data.get("source") or "").strip().lower()
        check(src in ("lrclib", "whisper"), "Bitte 'lrclib' oder 'whisper' wählen.", 422)
        try:
            lines = select_lyrics_variant(folder, video_id, src)
        except FileNotFoundError as exc:
            raise HTTPException(404, str(exc)) from exc
        sync = sources.sync_lyrics(int(video_id[6:]), lines) if re.fullmatch(r"music_\d+", video_id) and lines else ""
        return {"ok": True, "source": src, "count": len(lines), "sync": sync}

    @app.get("/karaoke/preview/{video_id}", response_class=HTMLResponse)
    def karaoke_stage_preview(video_id: str, request: Request):
        import base64
        import qrcode
        from html import escape as h_esc

        user = current(request)
        check(user, "Bitte anmelden.", 401)
        check(bool(re.fullmatch(r"[A-Za-z0-9_-]{1,64}", video_id)), "Ungültige Video-ID.", 422)
        with transaction() as db:
            has_song_cols = _video_has_song_cols(db)
            extra = ", v.song_title, v.song_artist" if has_song_cols else ", '' AS song_title, '' AS song_artist"
            vrow = db.execute(
                f"""SELECT v.id, v.title, v.filename, v.channel_id{extra},
                           c.title AS channel_title, c.name AS channel_name, c.user_id AS owner_id, c.avatar AS channel_avatar
                    FROM videos v JOIN channels c ON c.id=v.channel_id WHERE v.id=?""",
                (video_id,),
            ).fetchone()
            check(vrow, "Video nicht gefunden.", 404)
            is_admin = not request.session.get("impersonator_id") and bool(
                user["is_admin"] or request.session.get("admin_until", 0) > time.time()
            )
            role = role_lookup(db, int(vrow["channel_id"]), int(user["id"])) if role_lookup else ("owner" if int(vrow["owner_id"]) == int(user["id"]) else None)
            check(is_admin or role in ("owner", "admin", "moderator"), "Kein Zugriff auf dieses Video.", 403)
            krow = db.execute("SELECT state FROM karaoke_channels WHERE channel_id=?", (vrow["channel_id"],)).fetchone()
            cfg = json.loads(krow["state"]) if krow and krow["state"] else initial()
            ch_obj = {"id": vrow["channel_id"], "user_id": vrow["owner_id"]}
            check(is_admin or allowed(db, ch_obj, cfg), "Karaoke-Modul ist für diesen Kanal nicht freigeschaltet.", 403)

        meta = read_track_meta(folder, video_id)
        ti = track_info(cfg, video_id, vrow["title"] or "", vrow["song_title"], vrow["song_artist"])
        singer_name = (vrow["channel_title"] or vrow["channel_name"] or "Kanal").strip()
        singer_initial = singer_name[:1].upper() or "K"
        avatar_url = f"{prefix}/channels/{vrow['channel_id']}/avatar" if vrow["channel_avatar"] else ""
        proto = (request.headers.get("x-forwarded-proto") or request.url.scheme or "https").split(",")[0].strip()
        host_hdr = (request.headers.get("x-forwarded-host") or request.headers.get("host") or "").split(",")[0].strip()
        platform_url = f"{proto}://{host_hdr}/" if host_hdr else str(request.base_url)

        qr_obj = qrcode.QRCode(error_correction=qrcode.constants.ERROR_CORRECT_M, box_size=12, border=4)
        qr_obj.add_data(platform_url)
        qr_obj.make(fit=True)
        qr_buf = io.BytesIO()
        qr_obj.make_image(fill_color="black", back_color="white").save(qr_buf, format="PNG")
        qr_b64 = base64.b64encode(qr_buf.getvalue()).decode("ascii")

        ver = int(meta.get("updated_at") or time.time())
        video_src = f"{prefix}/media/{video_id}"
        inst_src = f"{prefix}/karaoke/tracks/{video_id}/instrumental?v={ver}" if meta.get("has_stems") else ""
        voc_src = f"{prefix}/karaoke/tracks/{video_id}/vocals?v={ver}" if meta.get("has_stems") else ""
        avatar_html = (
            f'<img class="av" src="{h_esc(avatar_url)}" alt="">'
            if avatar_url
            else f'<span class="av av-init">{h_esc(singer_initial)}</span>'
        )
        lyrics_json = json.dumps(meta.get("lyrics") or [], ensure_ascii=False).replace("</", "<\\/")
        lrclib_json = json.dumps(meta.get("lrclib_lyrics") or [], ensure_ascii=False).replace("</", "<\\/")
        whisper_json = json.dumps(meta.get("whisper_lyrics") or [], ensure_ascii=False).replace("</", "<\\/")
        active_src = str(meta.get("lyrics_source") or "")
        has_lrclib = bool(meta.get("has_lrclib"))
        has_whisper = bool(meta.get("has_whisper"))
        has_both = has_lrclib and has_whisper
        has_stems_js = "true" if meta.get("has_stems") else "false"
        html = f'''<!doctype html><html lang="de"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Karaoke-Vorschau · {h_esc(ti["song"])}</title>
<style>
*{{box-sizing:border-box}}
body{{margin:0;background:#070b14;color:#f8fafc;font:15px/1.4 system-ui,-apple-system,sans-serif;min-height:100vh;display:grid;grid-template-rows:1fr auto}}
#stage{{position:relative;width:100%;height:calc(100vh - 96px);min-height:420px;background:radial-gradient(ellipse at center,#182640,#070b14 75%);overflow:hidden;display:flex;align-items:center;justify-content:center}}
#stage:fullscreen{{height:100vh}}
#player{{width:100%;height:100%;object-fit:contain;background:#000}}
#current{{position:absolute;top:18px;left:18px;z-index:4;background:rgba(7,11,20,.78);backdrop-filter:blur(10px);border:1px solid rgba(148,163,184,.25);border-radius:16px;padding:12px 16px;display:flex;align-items:center;gap:14px;max-width:min(70vw,680px)}}
.av{{width:52px;height:52px;border-radius:50%;object-fit:cover;border:2px solid #38bdf8;flex:none}}
.av-init{{display:grid;place-items:center;background:#1e293b;color:#38bdf8;font-weight:800;font-size:22px}}
.meta-grid{{display:flex;flex-wrap:wrap;gap:14px;align-items:center}}
.meta-col small{{display:block;font-size:10.5px;letter-spacing:.08em;color:#7dd3fc;font-weight:700;text-transform:uppercase}}
.meta-col strong{{font-size:16px;color:#fff}}
#stageQr{{position:absolute;top:18px;right:18px;z-index:4;background:#fff;color:#0f172a;border-radius:16px;padding:14px;width:clamp(180px,19vw,320px);text-align:center;box-shadow:0 0 0 4px rgba(0,0,0,.78),0 14px 34px rgba(0,0,0,.65)}}
#stageQr img{{width:100%;height:auto;display:block;border-radius:6px;image-rendering:pixelated}}
#stageQr span{{display:block;margin-top:6px;font-size:13px;font-weight:800;color:#0f172a}}
#stageQr small{{display:block;font-size:10.5px;color:#475569;word-break:break-all}}
#stageLyrics{{position:absolute;left:50%;top:55%;transform:translate(-50%,-50%);z-index:5;width:min(78vw,1000px);text-align:center;pointer-events:none;text-shadow:0 3px 16px rgba(0,0,0,.95),0 0 4px #000}}
.k-lyr-cur{{font-size:clamp(24px,3.5vw,48px);font-weight:850;color:#fff;background:rgba(7,11,20,.64);padding:10px 22px;border-radius:16px;display:inline-block;margin-bottom:10px;line-height:1.22}}
.k-lyr-next{{font-size:clamp(16px,2.1vw,26px);font-weight:650;color:#cbd5e1;opacity:.92;background:rgba(7,11,20,.45);padding:4px 14px;border-radius:10px;display:inline-block}}
.k-w-done{{color:#facc15;text-shadow:0 0 14px rgba(250,204,21,.55),0 3px 14px #000}}
.k-w-now{{color:#38bdf8;text-shadow:0 0 16px rgba(56,189,248,.85),0 3px 14px #000}}
.k-w-todo{{color:#ffffff}}
.k-cmp-wrap{{display:grid;gap:10px}}
.k-cmp-row{{background:rgba(7,11,20,.76);border:1px solid rgba(148,163,184,.3);border-radius:14px;padding:8px 16px}}
.k-cmp-row.is-lrc{{border-color:#38bdf8}}
.k-cmp-row.is-ai{{border-color:#34d399}}
.k-cmp-tag{{display:inline-block;font-size:11px;font-weight:800;letter-spacing:.06em;text-transform:uppercase;padding:2px 8px;border-radius:999px;margin-bottom:4px}}
.k-cmp-row.is-lrc .k-cmp-tag{{background:#0c4a6e;color:#7dd3fc}}
.k-cmp-row.is-ai .k-cmp-tag{{background:#064e3b;color:#6ee7b7}}
.k-cmp-txt{{font-size:clamp(18px,2.4vw,30px);font-weight:800;color:#fff}}
button.is-active{{background:#0284c7;border-color:#38bdf8;color:#fff}}
button.is-ok{{background:#059669;border-color:#34d399;color:#fff}}
button:disabled{{opacity:.45;cursor:not-allowed}}
#bar{{background:#0f172a;border-top:1px solid #1e293b;padding:12px 18px;display:flex;flex-wrap:wrap;gap:12px;align-items:center;justify-content:space-between}}
.grp{{display:flex;flex-wrap:wrap;gap:8px;align-items:center}}
.mixer{{display:inline-flex;align-items:center;gap:8px;background:#162033;border:1px solid #2b3c57;border-radius:10px;padding:6px 10px;font-size:13px}}
.mixer input[type=range]{{width:110px;accent-color:#38bdf8}}
button,a.btn{{appearance:none;border:1px solid #334155;background:#1e293b;color:#f8fafc;border-radius:9px;padding:7px 12px;font-weight:700;font-size:13px;cursor:pointer;text-decoration:none;display:inline-flex;align-items:center;gap:6px}}
button.primary{{background:#6555d8;border-color:#818cf8}}
button:hover,a.btn:hover{{filter:brightness(1.12)}}
#seek{{width:min(240px,36vw);accent-color:#6555d8}}
.pill{{font-size:12px;padding:3px 9px;border-radius:999px;background:#1e293b;color:#94a3b8;border:1px solid #334155}}
.pill.ok{{background:#052e16;color:#86efac;border-color:#166534}}
</style></head><body>
<div id="stage">
  <video id="player" playsinline src="{h_esc(video_src)}"></video>
  <div id="current">
    {avatar_html}
    <div class="meta-grid">
      <div class="meta-col"><small>Jetzt singt</small><strong>{h_esc(singer_name)}</strong></div>
      <div class="meta-col"><small>Song</small><strong>{h_esc(ti["song"])}</strong></div>
      <div class="meta-col"><small>Originalinterpret</small><strong>{h_esc(ti["artist"] or "Unbekannt")}</strong></div>
    </div>
  </div>
  <div id="stageQr">
    <img src="data:image/png;base64,{qr_b64}" alt="Plattform QR-Code">
    <span>SAL Videos</span>
    <small>{h_esc(host_hdr or "Plattform")}</small>
  </div>
  <div id="stageLyrics"></div>
</div>
<audio id="stemInst" preload="auto" src="{h_esc(inst_src)}"></audio>
<audio id="stemVoc" preload="auto" src="{h_esc(voc_src)}"></audio>
<div id="bar">
  <div class="grp">
    <button type="button" id="playBtn" class="primary">▶ Start</button>
    <input type="range" id="seek" min="0" max="100" value="0" step="0.1">
    <span id="timeTxt" style="font-variant-numeric:tabular-nums;font-size:13px;color:#cbd5e1">0:00 / 0:00</span>
    <span class="pill {'ok' if meta.get('has_stems') else ''}">{'🎧 Spuren bereit (' + h_esc(ENGINES.get(meta.get('mode','light'), meta.get('mode','light'))) + ')' if meta.get('has_stems') else '⚪ Originalton (noch ohne Spuren)'}</span>
  </div>
  <div class="grp">
    <div class="mixer" {'hidden' if not meta.get('has_stems') else ''}>
      <span>🎹 Instrumental: <strong id="instPct">100 %</strong></span>
      <input type="range" id="instSlider" min="0" max="100" value="100">
    </div>
    <div class="mixer" {'hidden' if not meta.get('has_stems') else ''}>
      <span>🎤 Gesang: <strong id="vocPct">35 %</strong></span>
      <input type="range" id="vocSlider" min="0" max="100" value="35">
      <button type="button" onclick="setVoc(0)">0 %</button>
      <button type="button" onclick="setVoc(35)">35 %</button>
      <button type="button" onclick="setVoc(100)">100 %</button>
    </div>
    <div class="mixer" {'hidden' if not (meta.get('lyrics') or has_lrclib or has_whisper) else ''}>
      <span>⏱ Sync: <strong id="offTxt">0.00 s</strong> · <strong id="rateTxt">1.000×</strong></span>
      <button type="button" onclick="nudgeOff(-0.5)">−0.5</button>
      <button type="button" onclick="nudgeOff(-0.1)">−0.1</button>
      <button type="button" onclick="nudgeOff(-0.05)">−0.05</button>
      <button type="button" onclick="resetSync()">↺ 0</button>
      <button type="button" onclick="nudgeOff(0.05)">+0.05</button>
      <button type="button" onclick="nudgeOff(0.1)">+0.1</button>
      <button type="button" onclick="nudgeOff(0.5)">+0.5</button>
      <button type="button" onclick="nudgeRate(-0.001)" title="Langsamer">−0.001×</button>
      <button type="button" onclick="nudgeRate(0.001)" title="Schneller">+0.001×</button>
      <button type="button" class="primary" id="tapSyncBtn" onclick="tapAnchorSync()" title="Tippen wenn die aktuelle/nächste Zeile gesungen wird (2× im Abstand >20s berechnet automatisch Drift)">🎯 Jetzt singt diese Zeile</button>
      <span id="syncSaveSt" style="font-size:11.5px;color:#86efac"></span>
      <button type="button" id="btnHlToggle" onclick="toggleHighlight()">🎨 Farblauf: An</button>
      <button type="button" id="btnLyrVisToggle" onclick="toggleLyrVis()">📝 Lyrics: An</button>
    </div>
    <div class="mixer" id="lyrCmpBox">
      <span>📝 Text:</span>
      <button type="button" id="btnModeActive" onclick="setLyrView('active')">Aktiv</button>
      <button type="button" id="btnModeLrc" onclick="setLyrView('lrclib')" {'' if has_lrclib else 'disabled'}>🌐 LRCLIB</button>
      <button type="button" id="btnModeAi" onclick="setLyrView('whisper')" {'' if has_whisper else 'disabled'}>🤖 KI</button>
      <button type="button" id="btnModeBoth" onclick="setLyrView('both')" {'' if has_both else 'disabled'}>⚖️ Beide</button>
      <button type="button" id="btnActLrc" class="is-ok" onclick="activateLyr('lrclib')" {'hidden' if not has_lrclib else ''}>✓ LRCLIB übernehmen</button>
      <button type="button" id="btnActAi" class="is-ok" onclick="activateLyr('whisper')" {'hidden' if not has_whisper else ''}>✓ KI übernehmen</button>
      <button type="button" id="btnForceAi" style="background:#7c3aed;border-color:#a78bfa" onclick="forceAiLyrics()">🤖 KI erzwingen (ohne LRC)</button>
      <span id="actStatus" style="font-size:12px;color:#7dd3fc"></span>
    </div>
    <button type="button" id="fsBtn">⛶ Vollbild</button>
    <a class="btn" href="{h_esc(prefix)}/studio?tab=videos">← Studio</a>
  </div>
</div>
<script>
const PREFIX={json.dumps(prefix)};
const VIDEO_ID={json.dumps(video_id)};
const HAS_STEMS={has_stems_js};
let LYRICS={lyrics_json};
const LRC_LYRICS={lrclib_json};
const AI_LYRICS={whisper_json};
let lyrView={json.dumps('both' if has_both else 'active')};
let activeSrc={json.dumps(active_src)};
const v=document.getElementById('player');
const inst=document.getElementById('stemInst');
const voc=document.getElementById('stemVoc');
const playBtn=document.getElementById('playBtn');
const seek=document.getElementById('seek');
const timeTxt=document.getElementById('timeTxt');
const lyrBox=document.getElementById('stageLyrics');
const instSlider=document.getElementById('instSlider');
const vocSlider=document.getElementById('vocSlider');
let lyricOffset={float(meta.get('lyric_offset') or 0.0)};
let lyricRate={float(meta.get('lyric_rate') or 1.0)};
let syncAnchor1=null;
let syncSaveTimer=null;
let lyricHighlight=true;
let lyricsVisible=true;
try{{const saved=localStorage.getItem('sal_k_off_'+VIDEO_ID);if(saved!==null&&Number.isFinite(Number(saved))&&lyricOffset===0)lyricOffset=Number(saved)}}catch{{}}
try{{const sr=localStorage.getItem('sal_k_rate_'+VIDEO_ID);if(sr!==null&&Number.isFinite(Number(sr))&&lyricRate===1)lyricRate=Number(sr)}}catch{{}}
try{{const sh=localStorage.getItem('sal_k_hl');if(sh==='0')lyricHighlight=false}}catch{{}}
function updateLyrVisBtn(){{
  const b=document.getElementById('btnLyrVisToggle');
  if(!b)return;
  b.textContent=lyricsVisible?'📝 Lyrics: An':'📝 Lyrics: Aus';
  b.classList.toggle('is-active',lyricsVisible);
}}
function toggleLyrVis(){{
  lyricsVisible=!lyricsVisible;
  updateLyrVisBtn();
  renderLyrics();
}}
function updateHlBtn(){{
  const b=document.getElementById('btnHlToggle');
  if(!b)return;
  b.textContent=lyricHighlight?'🎨 Farblauf: An':'🎨 Farblauf: Aus';
  b.classList.toggle('is-active',lyricHighlight);
}}
function toggleHighlight(){{
  lyricHighlight=!lyricHighlight;
  try{{localStorage.setItem('sal_k_hl',lyricHighlight?'1':'0')}}catch{{}}
  updateHlBtn();
  renderLyrics();
}}
function renderKaraokeLine(cur,t){{
  if(!lyricHighlight)return esc(cur.text);
  if(Array.isArray(cur.words)&&cur.words.length){{
    return cur.words.map(w=>{{
      const ws=Number(w.t)||0, we=Math.max(ws+0.08,Number(w.e)||(ws+0.25));
      const cls=t>=we?'k-w-done':(t>=ws?'k-w-now':'k-w-todo');
      return `<span class="${{cls}}">${{esc(w.w)}}</span>`;
    }}).join(' ');
  }}
  const rawTxt=String(cur.text||'').trim();
  const words=rawTxt.split(/\\s+/).filter(Boolean);
  if(!words.length)return '';
  const start=Number(cur.time)||0;
  const rawEnd=Math.max(start+0.4,Number(cur.end)||(start+4));
  const estDur=Math.max(0.85,rawTxt.length*0.085+0.45);
  const effDur=Math.max(0.4,Math.min(rawEnd-start,estDur));
  const frac=Math.max(0,Math.min(1,(t-start)/effDur));
  const total=words.reduce((a,w)=>a+w.length+1,0)||1;
  let acc=0;
  return words.map(w=>{{
    const wStart=acc/total;
    const wEnd=(acc+w.length+1)/total;
    acc+=w.length+1;
    const cls=frac>=wEnd?'k-w-done':(frac>=wStart?'k-w-now':'k-w-todo');
    return `<span class="${{cls}}">${{esc(w)}}</span>`;
  }}).join(' ');
}}
function esc(s){{return String(s??'').replace(/[&<>"']/g,c=>({{'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}}[c]))}}
function fmt(s){{s=Math.max(0,Math.floor(s||0));return Math.floor(s/60)+':'+String(s%60).padStart(2,'0')}}
function setInst(pct){{
  const n=Math.max(0,Math.min(100,Number(pct)||0));
  instSlider.value=String(n);
  document.getElementById('instPct').textContent=n+' %';
  inst.volume=n/100;
}}
function setVoc(pct){{
  const n=Math.max(0,Math.min(100,Number(pct)||0));
  vocSlider.value=String(n);
  document.getElementById('vocPct').textContent=n+' %';
  voc.volume=n/100;
}}
function persistSync(){{
  clearTimeout(syncSaveTimer);
  syncSaveTimer=setTimeout(async()=>{{
    const st=document.getElementById('syncSaveSt');
    try{{
      const res=await fetch(PREFIX+'/karaoke/tracks/'+encodeURIComponent(VIDEO_ID)+'/sync',{{
        method:'POST',credentials:'same-origin',
        headers:{{'Content-Type':'application/json','X-Karaoke':'1'}},
        body:JSON.stringify({{lyric_offset:lyricOffset,lyric_rate:lyricRate}})
      }});
      if(res.ok&&st){{st.textContent='✓ Gespeichert';setTimeout(()=>{{if(st.textContent==='✓ Gespeichert')st.textContent=''}},2200)}}
    }}catch(_){{}}
  }},350);
}}
function applySyncUi(save=true){{
  lyricOffset=Math.round((Number(lyricOffset)||0)*100)/100;
  lyricRate=Math.max(0.98,Math.min(1.02,Math.round((Number(lyricRate)||1)*1000)/1000));
  document.getElementById('offTxt').textContent=(lyricOffset>0?'+':'')+lyricOffset.toFixed(2)+' s';
  const rt=document.getElementById('rateTxt');
  if(rt)rt.textContent=lyricRate.toFixed(3)+'×';
  try{{
    localStorage.setItem('sal_k_off_'+VIDEO_ID,String(lyricOffset));
    localStorage.setItem('sal_k_rate_'+VIDEO_ID,String(lyricRate));
  }}catch{{}}
  renderLyrics();
  if(save)persistSync();
}}
function setOff(val){{lyricOffset=Number(val)||0;applySyncUi(true)}}
function nudgeOff(d){{lyricOffset+=d;applySyncUi(true)}}
function nudgeRate(d){{lyricRate+=d;applySyncUi(true)}}
function resetSync(){{lyricOffset=0;lyricRate=1;syncAnchor1=null;applySyncUi(true)}}
function tapAnchorSync(){{
  const list=lyrView==='lrclib'?LRC_LYRICS:lyrView==='whisper'?AI_LYRICS:LYRICS;
  if(!list||!list.length)return;
  const nowV=v.currentTime||0;
  const curT=(nowV*lyricRate)+lyricOffset;
  let target=list[0];
  let bestDist=Infinity;
  for(const ln of list){{
    const d=Math.abs((Number(ln.time)||0)-curT);
    if(d<bestDist){{bestDist=d;target=ln}}
  }}
  const lineStart=Number(target.time)||0;
  const st=document.getElementById('syncSaveSt');
  if(syncAnchor1&&Math.abs(nowV-syncAnchor1.vTime)>=20&&Math.abs(lineStart-syncAnchor1.lTime)>=15){{
    const calcRate=(lineStart-syncAnchor1.lTime)/(nowV-syncAnchor1.vTime);
    if(calcRate>=0.98&&calcRate<=1.02){{
      lyricRate=Math.round(calcRate*1000)/1000;
      lyricOffset=Math.round((lineStart-(nowV*lyricRate))*100)/100;
      syncAnchor1=null;
      applySyncUi(true);
      if(st)st.textContent='🎯 Drift+Offset kalibriert!';
      return;
    }}
  }}
  lyricOffset=Math.round((lineStart-(nowV*lyricRate))*100)/100;
  syncAnchor1={{vTime:nowV,lTime:lineStart}};
  applySyncUi(true);
  if(st)st.textContent='🎯 Anker 1 gesetzt (in >20s erneut tippen für Drift)';
}}
if(HAS_STEMS){{v.muted=true;setInst(100);setVoc(35)}}else{{v.muted=false}}
applySyncUi(false);
instSlider.oninput=e=>setInst(e.target.value);
vocSlider.oninput=e=>setVoc(e.target.value);
function syncStems(force=false){{
  if(!HAS_STEMS)return;
  if(force||Math.abs(inst.currentTime-v.currentTime)>0.28)inst.currentTime=v.currentTime;
  if(force||Math.abs(voc.currentTime-v.currentTime)>0.28)voc.currentTime=v.currentTime;
}}
function findLine(list, t){{
  if(!list||!list.length)return {{cur:null,nxt:null}};
  let idx=-1;
  for(let i=0;i<list.length;i++){{if(t>=list[i].time)idx=i;else break}}
  if(idx<0)return {{cur:null,nxt:list[0]&&list[0].time-t<8?list[0]:null}};
  return {{cur:list[idx],nxt:list[idx+1]||null}};
}}
function setLyrView(mode){{
  lyrView=mode;
  for(const [id,k] of [['btnModeActive','active'],['btnModeLrc','lrclib'],['btnModeAi','whisper'],['btnModeBoth','both']]){{
    const b=document.getElementById(id);
    if(b)b.classList.toggle('is-active',mode===k);
  }}
  renderLyrics();
}}
async function forceAiLyrics(){{
  const st=document.getElementById('actStatus');
  const btn=document.getElementById('btnForceAi');
  if(btn)btn.disabled=true;
  if(st)st.textContent='⏳ Starte reine KI-Texterkennung (ohne LRCLIB) …';
  try{{
    const res=await fetch(PREFIX+'/karaoke/tracks/'+encodeURIComponent(VIDEO_ID)+'/lyrics/generate',{{
      method:'POST',credentials:'same-origin',
      headers:{{'Content-Type':'application/json','X-Karaoke':'1'}},
      body:JSON.stringify({{force_ai:true}})
    }});
    const d=await res.json().catch(()=>({{}}));
    if(!res.ok)throw Error(d.detail||('HTTP '+res.status));
    const poll=setInterval(async()=>{{
      try{{
        const mr=await fetch(PREFIX+'/karaoke/tracks/'+encodeURIComponent(VIDEO_ID)+'/meta',{{credentials:'same-origin',cache:'no-store'}});
        const md=await mr.json().catch(()=>({{}}));
        if(md.status==='processing'||md.status==='queued'){{
          if(st)st.textContent='⏳ '+(md.progress||0)+' % · '+(md.stage||md.message||'KI erkennt Text …');
        }}else{{
          clearInterval(poll);
          if(btn)btn.disabled=false;
          if(md.status==='ready'){{
            if(st)st.textContent='✅ KI-Songtext fertig – lade neu …';
            setTimeout(()=>location.reload(),700);
          }}else{{
            if(st)st.textContent='❌ '+(md.message||'KI-Texterkennung fehlgeschlagen');
          }}
        }}
      }}catch(_){{}}
    }},2500);
  }}catch(err){{
    if(btn)btn.disabled=false;
    if(st)st.textContent='Fehler: '+err.message;
  }}
}}
async function activateLyr(source){{
  const st=document.getElementById('actStatus');
  if(st)st.textContent='Speichere …';
  try{{
    const res=await fetch(PREFIX+'/karaoke/tracks/'+encodeURIComponent(VIDEO_ID)+'/lyrics/select',{{
      method:'POST',credentials:'same-origin',
      headers:{{'Content-Type':'application/json','X-Karaoke':'1'}},
      body:JSON.stringify({{source}})
    }});
    const d=await res.json().catch(()=>({{}}));
    if(!res.ok)throw Error(d.detail||('HTTP '+res.status));
    LYRICS=source==='lrclib'?LRC_LYRICS:AI_LYRICS;
    activeSrc=source;
    if(st)st.textContent='✅ '+(source==='lrclib'?'LRCLIB':'KI (Whisper)')+' ist jetzt aktiv!';
    setLyrView(source);
  }}catch(err){{
    if(st)st.textContent='Fehler: '+err.message;
  }}
}}
function renderLyrics(){{
  if(!lyricsVisible){{lyrBox.innerHTML='';return}}
  const t=(v.currentTime*lyricRate)+lyricOffset;
  if(lyrView==='both'&&(LRC_LYRICS.length||AI_LYRICS.length)){{
    const a=findLine(LRC_LYRICS,t),b=findLine(AI_LYRICS,t);
    const lrcTxt=a.cur?esc(a.cur.text):(a.nxt?'🎵 '+esc(a.nxt.text):'—');
    const aiTxt=b.cur?esc(b.cur.text):(b.nxt?'🎵 '+esc(b.nxt.text):'—');
    lyrBox.innerHTML=`<div class="k-cmp-wrap">
      <div class="k-cmp-row is-lrc"><span class="k-cmp-tag">🌐 LRCLIB${{activeSrc.startsWith('lrclib')?' · AKTIV':''}}</span><div class="k-cmp-txt">${{lrcTxt}}</div></div>
      <div class="k-cmp-row is-ai"><span class="k-cmp-tag">🤖 KI (Whisper)${{activeSrc.startsWith('whisper')?' · AKTIV':''}}</span><div class="k-cmp-txt">${{aiTxt}}</div></div>
    </div>`;
    return;
  }}
  const list=lyrView==='lrclib'?LRC_LYRICS:lyrView==='whisper'?AI_LYRICS:LYRICS;
  const r=findLine(list,t);
  if(!r.cur){{
    lyrBox.innerHTML=r.nxt?`<div class="k-lyr-next">🎵 ${{esc(r.nxt.text)}}</div>`:'';
    return;
  }}
  lyrBox.innerHTML=`<div class="k-lyr-cur">${{renderKaraokeLine(r.cur,t)}}</div>`+(r.nxt?`<br><div class="k-lyr-next">${{esc(r.nxt.text)}}</div>`:'');
}}
updateHlBtn();
updateLyrVisBtn();
setLyrView(lyrView);
playBtn.onclick=()=>{{
  if(v.paused){{
    v.play().then(()=>{{
      playBtn.textContent='⏸ Pause';
      if(HAS_STEMS){{syncStems(true);inst.play().catch(()=>{{}});voc.play().catch(()=>{{}})}}
    }}).catch(()=>{{}});
  }}else{{
    v.pause();inst.pause();voc.pause();
    playBtn.textContent='▶ Start';
  }}
}};
v.onended=()=>{{inst.pause();voc.pause();playBtn.textContent='▶ Nochmal'}};
v.onloadedmetadata=()=>{{seek.max=String(v.duration||100);timeTxt.textContent=fmt(0)+' / '+fmt(v.duration)}};
seek.oninput=()=>{{v.currentTime=Number(seek.value)||0;syncStems(true);renderLyrics()}};
setInterval(()=>{{
  if(!v.paused){{
    seek.value=String(v.currentTime||0);
    timeTxt.textContent=fmt(v.currentTime)+' / '+fmt(v.duration);
    syncStems(false);
    renderLyrics();
  }}
}},100);
document.getElementById('fsBtn').onclick=()=>{{
  const st=document.getElementById('stage');
  if(document.fullscreenElement)document.exitFullscreen();
  else st.requestFullscreen().catch(()=>{{}});
}};
</script></body></html>'''
        return HTMLResponse(html, headers={"Cache-Control": "no-store"})

    @app.get("/karaoke/youtube-search/{mode}/{ref}")
    def karaoke_youtube_search(mode: str, ref: str, request: Request, q: str = ""):
        check(mode in ("host", "join"), "Ungültiger Modus.", 400)
        query = str(q or "").strip()
        if len(query) < 2:
            return {"items": [], "source": "none", "has_api_key": False, "api_error": ""}
        user = current(request) if mode == "host" else None
        elevated = False
        if mode == "host":
            check(user and re.fullmatch("[0-9]{1,10}", ref), "Bitte anmelden.", 401)
            try:
                elevated = bool(admin(request))
            except HTTPException as error:
                if error.status_code != 403:
                    raise
        with transaction() as db:
            if mode == "host":
                cid = int(ref)
            else:
                row = db.execute("SELECT channel_id FROM karaoke_channels WHERE join_code=?", (ref,)).fetchone()
                check(row, "Dieser Abend ist beendet.", 404)
                cid = row["channel_id"]
            channel, cfg = read_state(db, cid)
            e = cfg.get("event")
            check(e and allowed(db, channel, cfg), "Aktuell läuft kein Karaoke-Abend.", 404)
            if mode == "host":
                is_mod = bool(role_lookup and role_lookup(db, cid, user["id"]) == "moderator")
                if not elevated and user["id"] != channel["user_id"] and str(user["id"]) not in cfg["djs"] and not is_mod:
                    raise HTTPException(403, "Keine Berechtigung.")
            else:
                check(e["join"] == ref, "Abend beendet.", 404)
            api_key = sources.youtube_api_key(db)
            yt_filter = sources.normalize_yt_filter(cfg)
            cat_map = catalog_for(db, cfg, cid)
            catalog_yt = {v["youtube_id"]: vid for vid, v in cat_map.items() if v.get("youtube_id")}
            req_rows = db.execute(
                "SELECT youtube_id, status, video_id, COALESCE(error_message,'') AS error_message FROM karaoke_requests WHERE event_code=? ORDER BY created ASC",
                (e["join"],),
            ).fetchall()
            req_map = {r["youtube_id"]: {"status": r["status"], "video_id": r["video_id"], "error_message": r["error_message"]} for r in req_rows}
        res = sources.search_youtube(api_key, query, limit=8, yt_filter=yt_filter)
        enriched = []
        for item in res.get("items") or []:
            yt_id = item["youtube_id"]
            cat_vid = catalog_yt.get(yt_id, "")
            req_info = req_map.get(yt_id) or {}
            enriched.append({
                **item,
                "in_catalog": bool(cat_vid),
                "catalog_video_id": cat_vid,
                "request_status": req_info.get("status", ""),
                "error_message": req_info.get("error_message", ""),
            })
        return {
            "items": enriched,
            "filtered_out": int(res.get("filtered_out") or 0),
            "yt_filter": yt_filter,
            "source": res.get("source", "none"),
            "has_api_key": bool(res.get("has_api_key")),
            "api_error": res.get("api_error", ""),
        }

    def _public_origin(request: Request, origin: str = "") -> str:
        base = str(request.base_url).rstrip("/")
        if origin:
            check(len(origin) < 260 and re.fullmatch(r"https?://[A-Za-z0-9.:-]+", origin))
            check(urlsplit(origin).netloc.lower() in {request.headers.get("host", "").lower(),
                  request.headers.get("x-forwarded-host", "").split(",")[0].strip().lower()})
            return origin
        proto = (request.headers.get("x-forwarded-proto") or request.url.scheme or "https").split(",")[0].strip()
        host_hdr = (request.headers.get("x-forwarded-host") or request.headers.get("host") or "").split(",")[0].strip()
        return f"{proto}://{host_hdr}" if host_hdr else base

    @app.get("/karaoke/k/{slug}")
    def permanent_join_redirect(slug: str, request: Request):
        from html import escape as h_esc
        cleaned = str(slug or "").strip().lower()
        check(bool(re.fullmatch(r"[a-z0-9][a-z0-9-]{0,46}[a-z0-9]", cleaned)), "Ungültiger Karaoke-Link.", 404)
        with transaction() as db:
            row = db.execute(
                """SELECT k.channel_id, k.join_code, k.state, c.title, c.user_id
                   FROM karaoke_channels k JOIN channels c ON c.id = k.channel_id
                   WHERE lower(k.slug) = ?""",
                (cleaned,),
            ).fetchone()
            check(row, "Dieser Karaoke-Link existiert nicht.", 404)
            cfg = json.loads(row["state"]) if row["state"] else initial()
            ch_obj = {"id": row["channel_id"], "user_id": row["user_id"]}
            if row["join_code"] and cfg.get("event") and allowed(db, ch_obj, cfg):
                return RedirectResponse(f"{prefix}/karaoke/join/{row['join_code']}", status_code=302)
            ch_title = row["title"] or "Karaoke"
        wait_html = f"""<!doctype html><html lang="de"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta http-equiv="refresh" content="12">
<title>🎤 {h_esc(ch_title)} · Karaoke</title>
<style>
body{{margin:0;min-height:100vh;display:grid;place-items:center;padding:24px;background:radial-gradient(ellipse at top,#1c2a4a,#070b14 70%);color:#f8fafc;font:16px/1.5 system-ui,-apple-system,sans-serif;text-align:center}}
.card{{max-width:440px;width:100%;background:#0f172a;border:1px solid #2b3c57;border-radius:20px;padding:28px 24px;box-shadow:0 18px 44px rgba(0,0,0,.55)}}
h1{{margin:8px 0 10px;font-size:24px}}
p{{color:#cbd5e1;margin:0 0 18px}}
button{{appearance:none;border:0;background:#6555d8;color:#fff;font-weight:700;font-size:15px;padding:12px 20px;border-radius:12px;cursor:pointer}}
</style></head><body><div class="card">
<div style="font-size:44px">🎤</div>
<h1>{h_esc(ch_title)}</h1>
<p>Aktuell ist noch kein Karaoke-Abend geöffnet. Sobald der DJ startet, wirst du hier automatisch weitergeleitet.</p>
<button type="button" onclick="location.reload()">🔄 Jetzt prüfen</button>
</div></body></html>"""
        return HTMLResponse(wait_html, headers={"Cache-Control": "no-store"})

    @app.get("/karaoke/qr-slug/{slug}")
    def qr_slug(slug: str, request: Request, origin: str = ""):
        import qrcode
        cleaned = str(slug or "").strip().lower()
        check(bool(re.fullmatch(r"[a-z0-9][a-z0-9-]{0,46}[a-z0-9]", cleaned)), "Ungültiger Kurzlink.", 404)
        base = _public_origin(request, origin)
        buf = io.BytesIO()
        qr_obj = qrcode.QRCode(
            error_correction=qrcode.constants.ERROR_CORRECT_H,
            box_size=16,
            border=4,
        )
        qr_obj.add_data(f"{base}{prefix}/karaoke/k/{cleaned}")
        qr_obj.make(fit=True)
        qr_obj.make_image(fill_color="black", back_color="white").save(buf, format="PNG")
        return Response(buf.getvalue(), media_type="image/png", headers={"Cache-Control": "public, max-age=300"})

    @app.get("/karaoke/print/{cid}", response_class=HTMLResponse)
    def karaoke_print_flyer(cid: int, request: Request):
        from html import escape as h_esc
        user = current(request)
        check(user, "Bitte anmelden.", 401)
        elevated = False
        try:
            elevated = bool(admin(request))
        except HTTPException as error:
            if error.status_code != 403:
                raise
        with transaction() as db:
            channel, cfg = read_state(db, cid)
            check(elevated or user["id"] == channel["user_id"] or str(user["id"]) in cfg["djs"], "Keine Berechtigung.", 403)
            row = db.execute("SELECT slug FROM karaoke_channels WHERE channel_id=?", (cid,)).fetchone()
            slug = (row["slug"] if row and row["slug"] else cfg.get("slug") or "").strip().lower()
            check(bool(slug), "Bitte zuerst in den Karaoke-Einstellungen einen dauerhaften Kurzlink (Slug) speichern.", 404)
            ch_title = channel["title"] or "Karaoke"
        origin = _public_origin(request)
        full_url = f"{origin}{prefix}/karaoke/k/{slug}"
        qr_src = f"{prefix}/karaoke/qr-slug/{slug}"
        flyer_html = f"""<!doctype html><html lang="de"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Karaoke-Aushang · {h_esc(ch_title)}</title>
<style>
*{{box-sizing:border-box}}
body{{margin:0;background:#e2e8f0;color:#0f172a;font:16px/1.45 system-ui,-apple-system,Segoe UI,sans-serif}}
.noprint{{max-width:794px;margin:16px auto 0;padding:12px 16px;background:#0f172a;color:#f8fafc;border-radius:14px;display:flex;flex-wrap:wrap;gap:10px;align-items:center;justify-content:space-between}}
.noprint input{{background:#1e293b;color:#fff;border:1px solid #334155;border-radius:8px;padding:7px 10px;min-width:220px;font-size:14px}}
.noprint button{{appearance:none;border:0;background:#6555d8;color:#fff;font-weight:700;padding:9px 16px;border-radius:10px;cursor:pointer;font-size:14px}}
.sheet{{width:210mm;min-height:285mm;margin:16px auto 24px;background:#fff;padding:18mm 18mm 14mm;border-radius:10px;box-shadow:0 12px 36px rgba(15,23,42,.18);display:flex;flex-direction:column;align-items:center;text-align:center}}
.badge{{display:inline-block;padding:6px 16px;border-radius:999px;background:#0f172a;color:#fff;font-size:13px;font-weight:800;letter-spacing:.12em;text-transform:uppercase}}
h1{{margin:14px 0 6px;font-size:38px;line-height:1.1;color:#0f172a}}
.sub{{margin:0 0 18px;font-size:19px;color:#334155;font-weight:600}}
.qr-frame{{padding:14px;border:4px solid #0f172a;border-radius:22px;background:#fff;margin:4px 0 12px}}
.qr-frame img{{width:88mm;height:88mm;display:block;image-rendering:pixelated}}
.url-box{{font-family:ui-monospace,Consolas,monospace;font-size:16px;font-weight:700;background:#f1f5f9;border:1px solid #cbd5e1;padding:8px 16px;border-radius:10px;color:#0f172a;word-break:break-all;margin-bottom:20px}}
.steps{{width:100%;display:grid;grid-template-columns:1fr 1fr;gap:12px;text-align:left;margin-top:4px}}
.step{{border:2px solid #e2e8f0;border-radius:14px;padding:12px 14px;background:#f8fafc}}
.step strong{{display:block;font-size:16px;color:#0f172a;margin-bottom:3px}}
.step span{{font-size:14px;color:#334155}}
.note{{margin-top:16px;width:100%;padding:10px 14px;border-radius:12px;border:2px dashed #94a3b8;font-size:15px;color:#0f172a;font-weight:600}}
.note:empty{{display:none}}
.foot{{margin-top:auto;padding-top:14px;font-size:12px;color:#64748b}}
@page{{size:A4 portrait;margin:0}}
@media print{{
  body{{background:#fff}}
  .noprint{{display:none!important}}
  .sheet{{margin:0;box-shadow:none;border-radius:0;width:210mm;min-height:297mm}}
}}
</style></head><body>
<div class="noprint">
  <div style="display:flex;gap:8px;align-items:center;flex-wrap:wrap">
    <label style="font-size:13px">Optionaler Hinweis (z. B. WLAN): <input id="customNoteInp" placeholder="z. B. WLAN: Bar-Gast · Passwort: …" oninput="document.getElementById('customNote').textContent=this.value"></label>
  </div>
  <button type="button" onclick="window.print()">🖨️ Drucken / als PDF speichern</button>
</div>
<main class="sheet">
  <span class="badge">🎤 KARAOKE LIVE</span>
  <h1>{h_esc(ch_title)}</h1>
  <p class="sub">QR-Code scannen, Song aussuchen &amp; einfach mitsingen!</p>
  <div class="qr-frame">
    <img src="{h_esc(qr_src)}" alt="Dauerhafter Karaoke QR-Code">
  </div>
  <div class="url-box">{h_esc(full_url)}</div>
  <div class="steps">
    <div class="step"><strong>1. QR-Code scannen</strong><span>Handy-Kamera auf den Code halten und den Link öffnen – keine App und kein Konto nötig.</span></div>
    <div class="step"><strong>2. Namen eingeben</strong><span>Deinen Anzeigenamen wählen (optional mit Foto für die Bühne).</span></div>
    <div class="step"><strong>3. Song wählen oder wünschen</strong><span>Direkt aus der Songliste eintragen oder per YouTube-Suche beim DJ anfragen.</span></div>
    <div class="step"><strong>4. Bühne frei!</strong><span>Du siehst live auf deinem Handy, wann du dran bist – auch Duette sind möglich.</span></div>
  </div>
  <div id="customNote" class="note"></div>
  <div class="foot">Dauerhafter Karaoke-Zugang · Gültig für alle kommenden Abende</div>
</main>
</body></html>"""
        return HTMLResponse(flyer_html, headers={"Cache-Control": "no-store"})

    @app.get("/karaoke/qr/{code}")
    def qr(code: str, request: Request, origin: str = ""):
        import qrcode
        check(re.fullmatch(r"[\w-]{20,40}", code))
        buf = io.BytesIO()
        base = str(request.base_url).rstrip("/")
        if origin:
            check(len(origin) < 260 and re.fullmatch(r"https?://[A-Za-z0-9.:-]+", origin))
            check(urlsplit(origin).netloc.lower() in {request.headers.get("host","").lower(),
                  request.headers.get("x-forwarded-host","").split(",")[0].strip().lower()})
            base = origin
        qr_obj = qrcode.QRCode(
            error_correction=qrcode.constants.ERROR_CORRECT_M,
            box_size=12,
            border=4,
        )
        qr_obj.add_data(base + prefix + "/karaoke/join/" + code)
        qr_obj.make(fit=True)
        qr_obj.make_image(fill_color="black", back_color="white").save(buf, format="PNG")
        return Response(buf.getvalue(), media_type="image/png")

    @app.get("/karaoke/list/{mode}")
    def overview(mode: str, request: Request):
        user = admin(request) if mode == "admin" else current(request)
        check(user, "Bitte bei SAL Videos anmelden.", 401)
        try:
            is_admin = bool(admin(request))
        except HTTPException as error:
            if error.status_code != 403:
                raise
            is_admin = False
        result = []
        paid = {}
        with transaction() as db:
            for r in db.execute("""SELECT c.id,c.title,c.user_id,c.name,c.channel_visibility,u.username,k.state,
                    u.creator_addon_slug,u.karaoke_addon
                    FROM channels c JOIN users u ON u.id=c.user_id LEFT JOIN karaoke_channels k
                    ON k.channel_id=c.id AND k.owner_id=c.user_id ORDER BY c.title"""):
                cfg = json.loads(r["state"]) if r["state"] else initial()
                own = user["id"] == r["user_id"]
                dj = str(user["id"]) in cfg["djs"]
                moderator = bool(role_lookup and not own and not dj and role_lookup(db,r["id"],user["id"])=="moderator")
                if mode == "admin" or own or dj or moderator:
                    uid = r["user_id"]
                    if uid not in paid:
                        paid[uid] = bool((r["creator_addon_slug"] == "karaoke" or r["karaoke_addon"]) and
                                         "karaoke" in effective_user_entitlements(db, uid)["addon_slugs"])
                    free = cfg["grant"] == "free" and (not cfg["until"] or cfg["until"] > time.time())
                    enabled = cfg["grant"] != "off" and (free or paid[uid])
                    result.append(dict(id=r["id"], title=r["title"], name=r["name"], owner=r["username"],
                                       role="admin" if (mode == "admin" or (is_admin and not own)) else "owner" if own else "moderator" if moderator else "dj",
                                       is_owner=own, enabled=enabled, moderator=moderator, libraries=sources.libraries(cfg,r["id"]),
                                       public=r["channel_visibility"]=="public", live=bool(cfg["event"]),
                                       grant=cfg["grant"], until=cfg["until"], library=cfg["library"],
                                       no_consecutive=cfg.get("no_consecutive", True),
                                       engine=cfg.get("engine", "light")))
        return dict(rows=result, admin=is_admin, ai_caps=ai_capabilities(), engines=ENGINES)

    @app.post("/karaoke/api/{mode}/{ref}")
    def api(mode: str, ref: str, request: Request, data: dict, background: BackgroundTasks):
        check(request.headers.get("x-karaoke") == "1")
        check(mode in ("admin", "host", "join", "screen", "channel-stage","review"))
        user = admin(request) if mode == "admin" else current(request) if mode in ("host", "channel-stage","review") else None
        join_user = current(request) if mode == "join" else None
        elevated = False
        if mode in ("host","review") and user:
            try:
                elevated = bool(admin(request))
            except HTTPException as error:
                if error.status_code != 403:
                    raise
        join_elevated = False
        if mode == "join" and join_user:
            try:
                join_elevated = bool(admin(request))
            except HTTPException as error:
                if error.status_code != 403:
                    raise
        op = data.get("op", "read")
        write = op != "read"
        now = int(time.time())
        token = request.headers.get("x-guest", "")
        secret = hashlib.sha256(token.encode()).hexdigest() if re.fullmatch("[a-f0-9]{64}", token) else ""
        with transaction() as db:
            if mode in ("admin", "host", "channel-stage","review"):
                check((user or mode == "channel-stage") and re.fullmatch("[0-9]{1,10}", ref))
                cid = int(ref)
            else:
                col = "join_code" if mode == "join" else "screen_code"
                row = db.execute(f"SELECT channel_id FROM karaoke_channels WHERE {col}=?", (ref,)).fetchone()
                check(row, "Dieser Abend ist beendet.", 404)
                cid = row["channel_id"]
            channel, cfg = read_state(db, cid, write)
            e = cfg["event"]
            actor = mode
            action_result = None
            is_staff = mode == "host"
            if mode == "join" and join_user:
                ch_role = role_lookup(db, cid, join_user["id"]) if role_lookup else None
                is_staff = bool(
                    join_elevated
                    or join_user["id"] == channel["user_id"]
                    or str(join_user["id"]) in cfg["djs"]
                    or ch_role in ("moderator", "admin")
                )
            if mode == "admin":
                check(op == "grant" and data.get("grant") in ("free", "package", "off"))
                sources.set_libraries(db,cfg,cid,data.get("libraries",[data.get("library",0)]))
                cfg.update(grant=data["grant"], until=number(data.get("until"), 0, 9999999999))
                if "no_consecutive" in data:
                    cfg["no_consecutive"] = bool(data.get("no_consecutive"))
                if data.get("engine") in ENGINES:
                    cfg["engine"] = data["engine"]
            else:
                if mode == "review":
                    check(elevated or user["id"]==channel["user_id"] or str(user["id"]) in cfg["djs"] or
                          (role_lookup and role_lookup(db,cid,user["id"])=="moderator"))
                    check(e and allowed(db,channel,cfg),"Kein laufender Abend.",404)
                    if not write:
                        rows=db.execute("""SELECT id,title,youtube_id,sender,status,video_id,created,COALESCE(error_message,'') AS error_message FROM karaoke_requests
                            WHERE event_code=? ORDER BY created ASC""",(e["join"],)).fetchall()
                        items_out=[]
                        for r in rows:
                            d_row=dict(r)
                            if d_row.get("video_id"):
                                tm=read_track_meta(folder,d_row["video_id"])
                                d_row["track_status"]=tm.get("status","none")
                                d_row["track_progress"]=tm.get("progress",0)
                                d_row["track_stage"]=tm.get("stage","")
                                d_row["track_message"]=tm.get("message","")
                                d_row["has_stems"]=bool(tm.get("has_stems"))
                                d_row["has_lyrics"]=bool(tm.get("has_lyrics"))
                            items_out.append(d_row)
                        return dict(title=e["name"],items=items_out)
                    check(op in ("approve","reject"))
                    sources.review(db,background,importer,database,cid,user["id"],e,data)
                    db.execute(
                        "UPDATE karaoke_channels SET state=? WHERE channel_id=?",
                        (json.dumps(cfg, ensure_ascii=False), cid),
                    )
                    return {"ok":True}
                if mode == "host":
                    if elevated:
                        actor = "admin"
                    elif user["id"] == channel["user_id"]:
                        actor = "owner"
                    elif str(user["id"]) in cfg["djs"]:
                        actor = "dj"
                    elif role_lookup and role_lookup(db, cid, user["id"]) == "moderator":
                        actor = "moderator"
                    else:
                        raise HTTPException(403, "Keine Berechtigung.")
                elif mode == "channel-stage":
                    check(e and allowed(db, channel, cfg), "Aktuell läuft kein Karaoke-Abend.", 404)
                    if op != "read":
                        check(op == "chat", "Nur Chat-Nachrichten erlaubt.", 403)
                        actor = "public_user"
                        data["_public_uid"] = f"u:{user['id']}" if user else f"g:{secret[:10] or 'anon'}"
                        data["_public_name"] = user["username"] if user else label(data.get("guest_name") or "Zuschauer")
                else:
                    check(e and e[mode] == ref, "Abend beendet.", 404)
                    check(mode == "join" or not write)
                if mode != "channel-stage":
                    check(allowed(db, channel, cfg), "Karaoke benötigt eine Kanalfreigabe oder das Creator-Paket.", 403)
                if op == "suggest":
                    check(mode=="join")
                    check(not e.get("queue_closed") or is_staff, "Die Songliste ist geschlossen. Neue Song-Anmeldungen sind nicht mehr möglich.", 409)
                    sources.suggest(db,cid,channel["user_id"],e,secret,data,cfg=cfg)
                elif op in ("approve", "reject"):
                    check(mode=="host" and e)
                    sources.review(db,background,importer,database,cid,user["id"],e,data)
                elif op == "yt_filter":
                    check(actor in ("owner", "admin"))
                    cfg["yt_filter"] = sources.normalize_yt_filter({"yt_filter": data})
                elif op == "youtube_import":
                    check(mode=="host" and e)
                    dj_name=(cfg.get("dj_profile") or {}).get("name") or (user["username"] if user else "DJ")
                    sources.direct_import_request(db,background,importer,database,cid,channel["user_id"],user["id"],e,dj_name,data)
                elif op == "display":
                    check(mode=="host" and data.get("display") in ("video","image","color"))
                    check(re.fullmatch("#[0-9a-fA-F]{6}",str(data.get("color",""))),"Farbe ungültig.",422)
                    check(data["display"]!="image" or cfg.get("backdrop"),"Bitte zuerst ein Hintergrundbild speichern.",409)
                    cfg.update(display=data["display"],color=data["color"])
                elif op == "visuals":
                    check(actor in ("owner","admin"))
                    check(data.get("prompt_mode") in ("platform","own","both"))
                    cfg.update(prompts=sources.lines(data.get("prompts","")),prompt_mode=data["prompt_mode"])
                    for field in ("waiting","backdrop"):
                        if field in data:
                            cfg[field]=sources.save_image(folder,data[field])
                elif op == "music_add":
                    check(actor in ("owner","admin","dj"))
                    track_id=number(data.get("track"))
                    track=sources.music_track(track_id)
                    video="music_"+str(track_id)
                    cfg.setdefault("music_tracks",{})[video]=track
                    background.add_task(sources.music_job,folder,video,track,cfg.get("engine","light"),cid)
                elif op == "lyric_highlight":
                    check(actor in ("owner", "admin", "dj"))
                    cfg["lyric_highlight"] = bool(data.get("enabled", True))
                elif op == "lyrics_visible":
                    check(actor in ("owner", "admin", "dj"))
                    cfg["lyrics_visible"] = bool(data.get("enabled", True))
                elif op == "lyric_sync":
                    check(actor in ("owner", "admin", "dj") and e)
                    vid_sync = str(data.get("video") or (e["queue"][0]["video"] if e.get("queue") else "") or "").strip()
                    check(bool(re.fullmatch(r"[A-Za-z0-9_-]{1,64}", vid_sync)), "Ungültige Video-ID.", 422)
                    saved_sync = save_track_sync(
                        folder,
                        vid_sync,
                        lyric_offset=data.get("offset", data.get("lyric_offset", 0.0)),
                        lyric_rate=data.get("rate", data.get("lyric_rate", 1.0)),
                    )
                    e["lyric_sync"] = {
                        "video": vid_sync,
                        "offset": saved_sync["lyric_offset"],
                        "rate": saved_sync["lyric_rate"],
                        "ts": now,
                    }
                    action_result = saved_sync
                elif op == "set_slug":
                    check(actor in ("owner", "admin"))
                    new_slug = clean_slug(data.get("slug", ""))
                    if new_slug:
                        clash = db.execute(
                            "SELECT channel_id FROM karaoke_channels WHERE lower(slug)=? AND channel_id!=?",
                            (new_slug, cid),
                        ).fetchone()
                        check(not clash, "Dieser Kurzlink wird bereits von einem anderen Kanal genutzt.", 409)
                    cfg["slug"] = new_slug
                    db.execute("UPDATE karaoke_channels SET slug=? WHERE channel_id=?", (new_slug or None, cid))
                elif op == "stage_scale":
                    check(actor in ("owner", "admin", "dj"))
                    cur_sc = normalize_stage_scale(cfg)
                    for k in DEFAULT_STAGE_SCALE:
                        if k in data:
                            try:
                                cur_sc[k] = max(50, min(180, int(data[k])))
                            except (TypeError, ValueError):
                                pass
                    cfg["stage_scale"] = cur_sc
                elif op == "dj_settings":
                    check(actor in ("owner", "admin", "dj"))
                    if "no_consecutive" in data:
                        cfg["no_consecutive"] = bool(data.get("no_consecutive"))
                    if "lyric_highlight" in data:
                        cfg["lyric_highlight"] = bool(data.get("lyric_highlight"))
                    if "empty_prompt" in data and actor in ("owner", "admin"):
                        cfg["empty_prompt"] = str(data.get("empty_prompt") or "").strip()[:160]
                elif op == "dj_profile":
                    check(actor in ("owner", "admin", "dj"))
                    prev = normalize_dj_profile(cfg)
                    if isinstance(data.get("crew"), list):
                        prev_crew = prev["crew"]
                        new_crew = []
                        for idx, raw_item in enumerate(data["crew"][:3]):
                            if not isinstance(raw_item, dict):
                                continue
                            role = str(raw_item.get("role") or "DJ").strip()
                            if role not in _CREW_ROLES:
                                role = "DJ"
                            name = str(raw_item.get("name") or "").strip()[:48]
                            raw_photo = raw_item.get("photo")
                            if raw_photo == "__keep__":
                                photo = prev_crew[idx]["photo"] if idx < len(prev_crew) else ""
                            elif raw_photo:
                                photo = clean_photo(raw_photo)
                            else:
                                photo = ""
                            if name or photo:
                                new_crew.append({"role": role, "name": name, "photo": photo})
                        first = next((c for c in new_crew if c["name"]), new_crew[0] if new_crew else None)
                        cfg["dj_profile"] = {
                            "name": first["name"] if first else "",
                            "photo": first["photo"] if first else "",
                            "crew": new_crew,
                        }
                    else:
                        dp = cfg.setdefault("dj_profile", {"name": "", "photo": "", "crew": []})
                        if "name" in data:
                            dp["name"] = str(data.get("name") or "").strip()[:48]
                        if "photo" in data:
                            dp["photo"] = clean_photo(data["photo"]) if data["photo"] else ""
                        dp["crew"] = [{"role": "DJ", "name": dp.get("name", ""), "photo": dp.get("photo", "")}] if (dp.get("name") or dp.get("photo")) else []
                elif op == "wait_music":
                    check(actor in ("owner", "admin"))
                    old_wm = normalize_wait_music(cfg)
                    old_uploads = {it["ref"] for it in old_wm["items"] if it["type"] == "upload"}
                    raw_items = data.get("items")
                    check(isinstance(raw_items, list) and len(raw_items) <= 60, "Maximal 60 Wartemusik-Titel erlaubt.", 422)
                    clean_items = []
                    seen = set()
                    for raw in raw_items:
                        if not isinstance(raw, dict):
                            continue
                        t = str(raw.get("type") or "")
                        ref_val = str(raw.get("ref") or "").strip()
                        if t not in ("video", "upload", "sal_music") or not ref_val:
                            continue
                        key = f"{t}:{ref_val}"
                        if key in seen:
                            continue
                        if t == "video":
                            vrow = db.execute("SELECT id, title, visibility FROM videos WHERE id=? AND channel_id=?", (ref_val, cid)).fetchone()
                            if not vrow:
                                continue
                            title_val = str(raw.get("title") or vrow["title"] or ref_val).strip()[:160]
                            vis_val = str(vrow["visibility"] or "private")
                        elif t == "upload":
                            if not re.fullmatch(r"[a-f0-9]{16,32}\.(mp3|m4a|aac|wav|ogg|opus|flac|webm)", ref_val):
                                continue
                            if not (folder.parent / "karaoke-waitmusic" / str(cid) / ref_val).is_file():
                                continue
                            title_val = str(raw.get("title") or ref_val).strip()[:160]
                            vis_val = ""
                        else:
                            if not ref_val.isdigit():
                                continue
                            title_val = str(raw.get("title") or f"SAL Music · Titel {ref_val}").strip()[:160]
                            vis_val = ""
                        seen.add(key)
                        iid = str(raw.get("id") or "").strip()[:32] or hashlib.sha1(key.encode()).hexdigest()[:12]
                        clean_items.append({"id": iid, "type": t, "ref": ref_val, "title": title_val, "visibility": vis_val})
                    new_uploads = {it["ref"] for it in clean_items if it["type"] == "upload"}
                    for removed_file in old_uploads - new_uploads:
                        (folder.parent / "karaoke-waitmusic" / str(cid) / removed_file).unlink(missing_ok=True)
                    wm_mode = "rotate" if data.get("mode") == "rotate" else "single"
                    wm_sel = str(data.get("selected") or "")
                    if clean_items and not any(it["id"] == wm_sel for it in clean_items):
                        wm_sel = clean_items[0]["id"]
                    cfg["wait_music"] = {
                        "enabled": bool(data.get("enabled")) and bool(clean_items),
                        "mode": wm_mode,
                        "selected": wm_sel,
                        "items": clean_items,
                    }
                    # Legacy Feld synchron halten
                    first_sal = next((int(it["ref"]) for it in clean_items if it["type"] == "sal_music" and it["ref"].isdigit()), 0)
                    cfg["music"] = first_sal if cfg["wait_music"]["enabled"] else 0
                elif op == "queue_closed":
                    check(actor in ("owner", "admin") and e and e["join"] == data.get("event"))
                    e["queue_closed"] = data.get("closed") is True
                elif op in ("settings", "assign", "revoke", "open", "close"):
                    check(actor in ("owner", "admin") or (op == "open" and actor == "dj"))
                    if op == "settings":
                        eng = data.get("engine") if data.get("engine") in ENGINES else cfg.get("engine", "light")
                        cfg.update(automatic=data.get("automatic") is True, delay=number(data.get("delay",30),10,180),
                                   music=number(data.get("music",0),0),
                                   no_consecutive=data.get("no_consecutive") is not False,
                                   engine=eng,
                                   empty_prompt=str(data.get("empty_prompt") or "").strip()[:160])
                        if e and not cfg["automatic"]:
                            e["run"] = False
                        cfg.update(locked=data.get("locked") is not False, separate=data.get("separate") is True,
                                   limit=number(data.get("limit"), 1, 20), minutes=number(data.get("minutes"), 0, 720),
                                   gap=number(data.get("gap"), 0, 20),
                                   max_skips=number(data.get("max_skips", cfg.get("max_skips", 3)), 0, 20),
                                   dj_can_remove=data.get("dj_can_remove", cfg.get("dj_can_remove", True)) is not False)
                        if e and not cfg["separate"]:
                            e["screen"] = secrets.token_urlsafe(20)
                    elif op == "assign":
                        dj = db.execute("SELECT id,username FROM users WHERE lower(username)=lower(?) AND status='active'",
                                        (label(data.get("name")),)).fetchone()
                        check(dj and dj["id"] != channel["user_id"], "Anderen aktiven SAL-Nutzer angeben.", 422)
                        cfg["djs"][str(dj["id"])] = dj["username"]
                    elif op == "revoke":
                        cfg["djs"].pop(str(data.get("id")), None)
                    elif op == "open":
                        check(not e, "Abend läuft bereits.", 409)
                        e = cfg["event"] = dict(name=label(data.get("name")), join=secrets.token_urlsafe(20),
                            screen=secrets.token_urlsafe(20), guests={}, queue=[], invites={}, history=[], away=[],
                            chat=[], playing=False, paused=False, called=0, queue_closed=False)
                    else:
                        check(e and e["join"] == data.get("event"))
                        cfg["archive"] = ([dict(name=e["name"], end=now, guests=len(e["guests"]),
                                               songs=len(e["history"]))] + cfg["archive"])[:50]
                        db.execute("DELETE FROM karaoke_photos WHERE event_code=?", (e["join"],))
                        e = cfg["event"] = None
                elif op == "track":
                    check(mode == "host" and e and e["join"] == data.get("event"))
                    video = str(data.get("video"))
                    check(video in catalog_for(db,cfg,cid), "Song nicht verfügbar.", 404)
                    song, artist = data.get("song"), data.get("artist")
                    check(isinstance(song,str) and 0 < len(song.strip()) <= 200 and
                          isinstance(artist,str) and len(artist) <= 120, "Titel oder Interpret ungültig.", 422)
                    cfg.setdefault("tracks", {})[video] = dict(song=song.strip(),artist=artist.strip())
                    if _video_has_song_cols(db):
                        db.execute("UPDATE videos SET song_title=?, song_artist=? WHERE id=? AND channel_id=?", (song.strip(), artist.strip(), video,cid))
                elif write:
                    check(e and (mode != "host" or e["join"] == data.get("event")), "Abend hat gewechselt.", 409)
                    if mode == "host" and user:
                        data["_staff_name"] = user["username"]
                    if mode == "host" and user and op in ("participate", "leave"):
                        data["_host_person"] = f"dj_{user['id']}"
                        data["_host_name"] = (cfg.get("dj_profile") or {}).get("name") or user["username"]
                    catalog = catalog_for(db,cfg,cid) if op in ("add", "manual", "accept", "start", "participate") else {}
                    action_result = action(cfg, e, data, actor, secret, catalog, now, lambda vid: duration(db, vid, folder), staff=is_staff)
                    person = action_result if isinstance(action_result, str) else None
                    if mode == "host" and op == "participate" and (cfg.get("dj_profile") or {}).get("photo") and data.get("_host_person"):
                        db.execute("""INSERT INTO karaoke_photos(event_code,person,jpeg) VALUES(?,?,?)
                                      ON CONFLICT(event_code,person) DO UPDATE SET jpeg=excluded.jpeg""",
                                   (e["join"], data["_host_person"], cfg["dj_profile"]["photo"]))
                    if op in ("join", "profile") and person and data.get("photo"):
                        db.execute("""INSERT INTO karaoke_photos(event_code,person,jpeg) VALUES(?,?,?)
                                      ON CONFLICT(event_code,person) DO UPDATE SET jpeg=excluded.jpeg""",
                                   (e["join"],person,clean_photo(data["photo"])))
            if write:
                if e and not e.get("playing") and len(e.get("queue") or []) >= 2:
                    rrows = db.execute(
                        "SELECT id,youtube_id,status,created,COALESCE(error_message,'') AS error_message FROM karaoke_requests WHERE event_code=? ORDER BY created ASC",
                        (e["join"],),
                    ).fetchall()
                    r_by_id = {r["id"]: dict(r) for r in rrows}
                    r_by_yt = {r["youtube_id"]: dict(r) for r in rrows}
                    defer_unready_head(e, cfg, folder, r_by_id, r_by_yt)
                if user:
                    cfg["log"] = [[now, user["username"], op, data.get("head") if isinstance(data.get("head"), str) else "",
                                   cfg["locked"]]] + cfg["log"][:199]
                db.execute("""UPDATE karaoke_channels SET owner_id=?,state=?,join_code=?,screen_code=? WHERE channel_id=?""",
                           (channel["user_id"], json.dumps(cfg, ensure_ascii=False), e and e["join"],
                            e["screen"] if e and cfg["separate"] else None, cid))
                resp = {"ok": True}
                if isinstance(action_result, dict):
                    resp.update(action_result)
                return resp
            out = dict(role=actor, title=channel["title"], locked=cfg["locked"], separate=cfg["separate"],
                       no_consecutive=cfg.get("no_consecutive", True),
                       lyric_highlight=cfg.get("lyric_highlight", True),
                       lyrics_visible=cfg.get("lyrics_visible", True),
                       max_skips=int(cfg.get("max_skips", 3)),
                       dj_can_remove=bool(cfg.get("dj_can_remove", True)),
                       slug=cfg.get("slug", ""),
                       stage_scale=normalize_stage_scale(cfg),
                       yt_filter=sources.normalize_yt_filter(cfg),
                       engine=cfg.get("engine", "light"),
                       ai_caps=ai_capabilities(), empty_prompt=cfg.get("empty_prompt", ""),
                       dj_profile=normalize_dj_profile(cfg), now=now)
            out.update(display=cfg.get("display","video"),color=cfg.get("color","#000000"),
                       waiting=cfg.get("waiting",""),backdrop=cfg.get("backdrop",""))
            active_prompts=sources.prompts(db,cfg)
            out["prompt"]=active_prompts[(now//12)%len(active_prompts)] if active_prompts else ""
            req_rows_all = []
            req_by_id = {}
            req_by_yt = {}
            if e:
                req_rows_all = db.execute(
                    """SELECT id,title,youtube_id,sender,guest,status,video_id,created,COALESCE(error_message,'') AS error_message FROM karaoke_requests
                       WHERE event_code=? ORDER BY created ASC LIMIT 80""",
                    (e["join"],),
                ).fetchall()
                req_by_id = {r["id"]: dict(r) for r in req_rows_all}
                req_by_yt = {r["youtube_id"]: dict(r) for r in req_rows_all}
                if not e.get("playing") and len(e.get("queue") or []) >= 2:
                    if defer_unready_head(e, cfg, folder, req_by_id, req_by_yt):
                        db.execute(
                            "UPDATE karaoke_channels SET state=? WHERE channel_id=?",
                            (json.dumps(cfg, ensure_ascii=False), cid),
                        )
            if mode=="host":
                out.update(engines=ENGINES, platform_prompts=sources.platform_prompts(db),
                           prompts=cfg.get("prompts",sources.lines(cfg.get("empty_prompt",""))),
                           prompt_mode=cfg.get("prompt_mode","own" if cfg.get("empty_prompt") else "platform"))
                if e:
                    out["pending"]=sum(1 for r in req_rows_all if r["status"]=="pending")
                    req_out=[]
                    for r in req_rows_all:
                        d_row=dict(r)
                        if d_row.get("video_id"):
                            tm=read_track_meta(folder,d_row["video_id"])
                            d_row["track_status"]=tm.get("status","none")
                            d_row["track_progress"]=tm.get("progress",0)
                            d_row["track_stage"]=tm.get("stage","")
                            d_row["track_message"]=tm.get("message","")
                            d_row["has_stems"]=bool(tm.get("has_stems"))
                            d_row["has_lyrics"]=bool(tm.get("has_lyrics"))
                        req_out.append(d_row)
                    out["pending_items"]=req_out
            if mode == "host" and not e:
                titles=[db.execute("SELECT title FROM channels WHERE id=?", (source,)).fetchone() for source in sources.libraries(cfg,cid)]
                out.update(library=" + ".join(r["title"] for r in titles if r), count=len(catalog_for(db,cfg,cid)))
            out.update(channel_id=cid, automatic=cfg.get("automatic",False), delay=cfg.get("delay",30),
                       music=cfg.get("music",0), wait_music=normalize_wait_music(cfg))
            if actor in ("owner", "admin"):
                out.update({k: cfg[k] for k in ("limit", "minutes", "gap", "log", "archive", "djs")})
            if e:
                people = e["guests"]
                me = next((p for p, g in people.items() if secret and g["secret"] == secret), None)
                out.update({k: e[k] for k in ("name", "queue", "playing", "paused", "called", "join")})
                catalog_map = catalog_for(db,cfg,cid)
                out["catalog_size"]=len(catalog_map)
                out["queue"] = [
                    dict(
                        x,
                        **track_info(
                            cfg,
                            x.get("video") or "",
                            x["title"],
                            (catalog_map.get(x.get("video") or "") or {}).get("song_title", ""),
                            (catalog_map.get(x.get("video") or "") or {}).get("song_artist", ""),
                        ),
                        **queue_item_readiness(x, folder, req_by_id, req_by_yt),
                    )
                    for x in e["queue"]
                ]
                out["photos"] = {}
                if mode != "join" and e["queue"]:
                    for person in e["queue"][0]["people"]:
                        row = db.execute("SELECT jpeg FROM karaoke_photos WHERE event_code=? AND person=?",
                                         (e["join"],person)).fetchone()
                        if row:
                            out["photos"][person] = row["jpeg"]
                if me:
                    my_photo = db.execute("SELECT jpeg FROM karaoke_photos WHERE event_code=? AND person=?", (e["join"], me)).fetchone()
                    if my_photo:
                        out["my_photo"] = my_photo["jpeg"]
                out["names"] = {p: g["name"] for p, g in people.items()
                                if g["visible"] or p == me or any(p in x["people"] for x in e["queue"])}
                out["position"] = (e["offset"] + (0 if e["paused"] else now-e["started"])) if e["playing"] else 0
                out["vocal_level"] = int(e.get("vocal_level", 35))
                out["lyric_sync"] = e.get("lyric_sync")
                out["muted_guests"] = list(e.get("muted_guests") or [])
                out["announcement"] = e.get("announcement")
                out["run"] = out["automatic"] and e.get("run",False)
                out["queue_closed"] = bool(e.get("queue_closed", False))
                out["can_add_when_closed"] = bool(is_staff)
                if mode == "host" and cfg["separate"]:
                    out["screen"] = e["screen"]
                if mode == "host":
                    out["manualAway"] = {x["id"]: people[x["people"][0]]["name"] for x in e["away"]
                                         if x.get("people") and x["people"][0] in people}
                    out["groups"] = {key: dict(group, names=[people[p]["name"] for p in group["people"]])
                                     for key, group in e.get("groups", {}).items()}
                    out["host_me"] = f"dj_{user['id']}" if user else ""
                if mode != "screen" and data.get("catalog"):
                    out["songs"] = [
                        dict(
                            id=x["id"],
                            title=x["title"],
                            youtube_id=x.get("youtube_id", ""),
                            visibility=x.get("visibility", "public"),
                            key=x["youtube_id"] or x["id"],
                            **track_info(cfg, x["id"], x["title"], x.get("song_title", ""), x.get("song_artist", "")),
                        )
                        for x in catalog_map.values()
                    ]
                if mode not in ("screen", "channel-stage"):
                    out["played"] = {}
                    out["reserved"] = [x["key"] for x in e["away"] + e["queue"]]
                    out["limit"] = cfg["limit"]
                    for x in e["history"]:
                        count = out["played"].get(x["key"], [0])[0]
                        out["played"][x["key"]] = [count + 1, x["end"] + cfg["minutes"] * 60]
                my_groups = {gid for gid, g in e.get("groups", {}).items() if me and me in g["people"]}
                all_chat = e.get("chat", [])
                out["chat"] = [
                    m for m in all_chat
                    if m["scope"] == "room"
                    or mode == "host"
                    or (m["scope"] == "duet" and me and (m["sender"] == me or m["target"] == me))
                    or (m["scope"] == "group" and m["target"] in my_groups)
                ][-120:]
                if mode in ("host", "join"):
                    queued_people = {p for x in e["queue"] for p in x["people"]}
                    dj_name = (cfg.get("dj_profile") or {}).get("name") or "DJ / Bühne"
                    chat_guests = []
                    if mode == "join":
                        chat_guests.append({"id": "__host__", "name": dj_name, "is_host": True, "in_queue": False})
                    for pid, g in people.items():
                        if mode == "join" and pid == me:
                            continue
                        chat_guests.append({
                            "id": pid,
                            "name": g["name"],
                            "is_host": False,
                            "manual": g["secret"] is None,
                            "in_queue": pid in queued_people,
                        })
                    out["chat_guests"] = chat_guests
                    out["guest_count"] = len(people)
                if mode == "join":
                    out["requests"]=[dict(r) for r in db.execute("SELECT title,status,youtube_id,video_id,created,COALESCE(error_message,'') AS error_message FROM karaoke_requests WHERE event_code=? AND guest=? ORDER BY created ASC",(e["join"],me or ""))]
                    out["notifications"]=[n for n in e.get("notifications",[]) if me and n.get("person")==me][-10:]
                    out["groups"] = {key:dict(group, names=[people[p]["name"] for p in group["people"]])
                                     for key,group in e.get("groups",{}).items()}
                    out.update(me=me, me_visible=bool(me and people[me]["visible"]),
                               partners={p:g["name"] for p,g in people.items() if p != me and g["visible"]},
                               away=[x for x in e["away"] if me in x["people"]], invites={})
                    for key, invite in e["invites"].items():
                        if invite["to"] == me:
                            out["invites"][key] = dict(name=people[invite["by"]]["name"], title=invite["title"])
            return out

