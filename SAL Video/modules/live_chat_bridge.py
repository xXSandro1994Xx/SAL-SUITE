"""Multi-Plattform Live-Chat-Integration (YouTube, Facebook & Browser-Bridge wie Social Stream Ninja)."""
import hmac
import json
import logging
import re
import secrets
import threading
import time
from typing import Any, Callable, Dict, List, Optional, Tuple
from urllib.parse import parse_qs, urlsplit

import httpx
from fastapi import Form, HTTPException, Request
from fastapi.responses import JSONResponse, Response

logger = logging.getLogger(__name__)

VALID_PLATFORMS = {"sal", "youtube", "facebook", "twitch", "tiktok"}

_POLL_THREADS: Dict[int, Dict[str, Any]] = {}
_POLL_LOCK = threading.Lock()


_PG_CHAT_BRIDGE_READY = False
_PG_CHAT_BRIDGE_LOCK = threading.Lock()


def ensure_live_chat_bridge_tables(db) -> None:
    global _PG_CHAT_BRIDGE_READY
    is_pg = hasattr(db, "_pool")
    if is_pg and _PG_CHAT_BRIDGE_READY:
        return
    if is_pg:
        _PG_CHAT_BRIDGE_LOCK.acquire()
        if _PG_CHAT_BRIDGE_READY:
            _PG_CHAT_BRIDGE_LOCK.release()
            return
    try:
        _ensure_live_chat_bridge_tables_inner(db)
        if is_pg:
            _PG_CHAT_BRIDGE_READY = True
    finally:
        if is_pg:
            _PG_CHAT_BRIDGE_LOCK.release()


def _ensure_live_chat_bridge_tables_inner(db) -> None:
    cols = {row["name"] for row in db.execute("PRAGMA table_info(channel_live_chat)")}
    for column, definition in (
        ("source_platform", "TEXT NOT NULL DEFAULT 'sal'"),
        ("source_external_id", "TEXT NOT NULL DEFAULT ''"),
        ("source_avatar_url", "TEXT NOT NULL DEFAULT ''"),
    ):
        if column not in cols:
            db.execute(f"ALTER TABLE channel_live_chat ADD COLUMN {column} {definition}")
    db.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS idx_live_chat_external "
        "ON channel_live_chat(channel_id, source_platform, source_external_id) "
        "WHERE source_external_id <> ''"
    )
    db.execute(
        """
        CREATE TABLE IF NOT EXISTS channel_live_chat_sources (
            channel_id INTEGER PRIMARY KEY,
            youtube_enabled INTEGER NOT NULL DEFAULT 0,
            youtube_video_id TEXT NOT NULL DEFAULT '',
            facebook_enabled INTEGER NOT NULL DEFAULT 0,
            facebook_video_id TEXT NOT NULL DEFAULT '',
            facebook_access_token_enc TEXT NOT NULL DEFAULT '',
            bridge_token TEXT NOT NULL DEFAULT '',
            youtube_status TEXT NOT NULL DEFAULT '',
            facebook_status TEXT NOT NULL DEFAULT '',
            updated_at INTEGER NOT NULL DEFAULT 0
        )
        """
    )
    db.execute(
        """
        CREATE TABLE IF NOT EXISTS channel_live_chat_source_items (
            id INTEGER PRIMARY KEY,
            channel_id INTEGER NOT NULL,
            platform TEXT NOT NULL,
            label TEXT NOT NULL DEFAULT '',
            source_url TEXT NOT NULL DEFAULT '',
            video_id TEXT NOT NULL DEFAULT '',
            access_token_enc TEXT NOT NULL DEFAULT '',
            enabled INTEGER NOT NULL DEFAULT 1,
            status TEXT NOT NULL DEFAULT '',
            updated_at INTEGER NOT NULL DEFAULT 0
        )
        """
    )
    db.execute(
        "CREATE INDEX IF NOT EXISTS idx_live_chat_source_items_ch "
        "ON channel_live_chat_source_items(channel_id, platform, id)"
    )


def _migrate_legacy_sources_for_channel(db, channel_id: int) -> None:
    """Migriert bestehende Einzel-Quellen aus channel_live_chat_sources einmalig in die Multi-Quellen-Tabelle."""
    has_items = db.execute(
        "SELECT 1 FROM channel_live_chat_source_items WHERE channel_id=? LIMIT 1",
        (channel_id,),
    ).fetchone()
    if has_items:
        return
    legacy = db.execute(
        "SELECT * FROM channel_live_chat_sources WHERE channel_id=?",
        (channel_id,),
    ).fetchone()
    if not legacy:
        return
    now_ts = int(time.time())
    if legacy["youtube_enabled"] or (legacy["youtube_video_id"] or "").strip():
        vid = str(legacy["youtube_video_id"] or "").strip()
        db.execute(
            """
            INSERT INTO channel_live_chat_source_items
            (channel_id, platform, label, source_url, video_id, access_token_enc, enabled, status, updated_at)
            VALUES (?, 'youtube', ?, ?, ?, '', ?, ?, ?)
            """,
            (
                channel_id,
                f"YouTube ({vid})" if vid else "YouTube (Verbundener Kanal)",
                f"https://www.youtube.com/watch?v={vid}" if vid else "",
                vid,
                1 if legacy["youtube_enabled"] else 0,
                str(legacy["youtube_status"] or ""),
                now_ts,
            ),
        )
    if legacy["facebook_enabled"] or (legacy["facebook_video_id"] or "").strip():
        vid = str(legacy["facebook_video_id"] or "").strip()
        db.execute(
            """
            INSERT INTO channel_live_chat_source_items
            (channel_id, platform, label, source_url, video_id, access_token_enc, enabled, status, updated_at)
            VALUES (?, 'facebook', ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                channel_id,
                f"Facebook ({vid})" if vid else "Facebook Live",
                f"https://www.facebook.com/watch/?v={vid}" if vid else "",
                vid,
                str(legacy["facebook_access_token_enc"] or ""),
                1 if legacy["facebook_enabled"] else 0,
                str(legacy["facebook_status"] or ""),
                now_ts,
            ),
        )


def extract_youtube_video_id(raw: str) -> str:
    text = (raw or "").strip()
    if not text:
        return ""
    if re.fullmatch(r"[A-Za-z0-9_-]{11}", text):
        return text
    try:
        parsed = urlsplit(text)
    except ValueError:
        return ""
    host = (parsed.hostname or "").lower()
    if host in {"youtu.be", "www.youtu.be"}:
        cand = parsed.path.strip("/").split("/")[0]
        return cand if re.fullmatch(r"[A-Za-z0-9_-]{11}", cand) else ""
    if host.endswith("youtube.com") or host.endswith("youtube-nocookie.com"):
        qs = parse_qs(parsed.query)
        if "v" in qs and re.fullmatch(r"[A-Za-z0-9_-]{11}", qs["v"][0]):
            return qs["v"][0]
        m = re.search(r"/(?:live|embed|shorts|v)/([A-Za-z0-9_-]{11})", parsed.path)
        if m:
            return m.group(1)
    return ""


def extract_facebook_video_id(raw: str) -> str:
    text = (raw or "").strip()
    if not text:
        return ""
    if re.fullmatch(r"[0-9]{6,30}", text):
        return text
    m = re.search(r"/(?:videos|live|reel|watch|live_videos)(?:/[^/?#]+)?/([0-9]{6,30})", text)
    if m:
        return m.group(1)
    try:
        qs = parse_qs(urlsplit(text).query)
        for key in ("v", "video_id", "story_fbid"):
            if key in qs and re.fullmatch(r"[0-9]{6,30}", qs[key][0]):
                return qs[key][0]
    except ValueError:
        pass
    m2 = re.search(r"(?<![0-9])([0-9]{10,30})(?![0-9])", text)
    return m2.group(1) if m2 else ""


def resolve_facebook_video_id(raw: str) -> Tuple[str, str]:
    """Extrahiert die Facebook-Video-ID und löst Kurz-/Share-Links (fb.watch, /share/v/...) per Redirect auf."""
    text = (raw or "").strip()
    if not text:
        return "", ""
    direct = extract_facebook_video_id(text)
    if direct:
        clean_url = text if text.startswith(("http://", "https://")) else f"https://www.facebook.com/watch/?v={direct}"
        return direct, clean_url
    candidate_url = text
    if not candidate_url.startswith(("http://", "https://")):
        if any(dom in candidate_url.lower() for dom in ("facebook.com", "fb.watch", "fb.com")):
            candidate_url = "https://" + candidate_url.lstrip("/")
        else:
            return "", ""
    try:
        parsed = urlsplit(candidate_url)
        host = (parsed.hostname or "").lower()
        if not (host == "fb.watch" or host.endswith(".fb.watch") or host == "facebook.com" or host.endswith(".facebook.com") or host == "fb.com" or host.endswith(".fb.com")):
            return "", ""
    except ValueError:
        return "", ""
    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36",
        "Accept-Language": "de-DE,de;q=0.9,en;q=0.8",
    }
    final_url = candidate_url
    try:
        with httpx.Client(timeout=6.0, follow_redirects=True, headers=headers, trust_env=False) as client:
            res = client.get(candidate_url)
            final_url = str(res.url)
            vid = extract_facebook_video_id(final_url)
            if vid:
                return vid, final_url
            html = res.text[:200000]
            for pat in (
                r'<meta[^>]+property=["\']og:url["\'][^>]+content=["\']([^"\']+)["\']',
                r'"video_id"\s*:\s*"([0-9]{8,30})"',
                r'"live_video_id"\s*:\s*"([0-9]{8,30})"',
                r'"target_id"\s*:\s*"([0-9]{8,30})"',
                r'/videos/([0-9]{8,30})',
            ):
                m = re.search(pat, html)
                if m:
                    found = extract_facebook_video_id(m.group(1)) or m.group(1)
                    if re.fullmatch(r"[0-9]{6,30}", found):
                        return found, final_url
    except Exception as exc:
        logger.debug("Facebook URL resolution failed for %s: %s", candidate_url, exc)
    return "", final_url


def _sanitize_avatar_url(raw: str) -> str:
    url = (raw or "").strip()[:500]
    if not url:
        return ""
    try:
        parsed = urlsplit(url)
        if parsed.scheme == "https" and parsed.netloc:
            return url
    except ValueError:
        pass
    return ""


def _extract_yt_message_text(runs: List[Dict[str, Any]]) -> str:
    parts: List[str] = []
    for run in runs or []:
        if not isinstance(run, dict):
            continue
        if "text" in run and isinstance(run["text"], str):
            parts.append(run["text"])
        elif "emoji" in run and isinstance(run["emoji"], dict):
            emoji = run["emoji"]
            shortcuts = emoji.get("shortcuts") or []
            if emoji.get("isCustomEmoji") and shortcuts:
                parts.append(str(shortcuts[0]))
            elif isinstance(emoji.get("emojiId"), str) and not emoji.get("isCustomEmoji"):
                parts.append(emoji["emojiId"])
            elif shortcuts:
                parts.append(str(shortcuts[0]))
    return "".join(parts).strip()


def parse_youtube_innertube_actions(payload: Dict[str, Any]) -> Tuple[List[Dict[str, str]], str, int]:
    """Parst Nachrichten, nächstes Continuation-Token & Poll-Intervall aus YouTube InnerTube get_live_chat."""
    messages: List[Dict[str, str]] = []
    cont_root = payload.get("continuationContents", {}).get("liveChatContinuation", {})
    for action in cont_root.get("actions") or []:
        if not isinstance(action, dict):
            continue
        item = (action.get("addChatItemAction") or {}).get("item") or {}
        renderer = item.get("liveChatTextMessageRenderer") or item.get("liveChatPaidMessageRenderer")
        if not isinstance(renderer, dict):
            continue
        ext_id = str(renderer.get("id") or "").strip()[:160]
        author = str((renderer.get("authorName") or {}).get("simpleText") or "YouTube").strip()[:60] or "YouTube"
        text = _extract_yt_message_text((renderer.get("message") or {}).get("runs") or [])
        purchase = str((renderer.get("purchaseAmountText") or {}).get("simpleText") or "").strip()
        if purchase:
            text = f"💛 {purchase}: {text}" if text else f"💛 Super Chat ({purchase})"
        if not text:
            continue
        thumbs = (renderer.get("authorPhoto") or {}).get("thumbnails") or []
        avatar = _sanitize_avatar_url(str(thumbs[-1].get("url") or "")) if thumbs and isinstance(thumbs[-1], dict) else ""
        messages.append({
            "external_id": ext_id or f"yt-{int(time.time()*1000)}-{secrets.token_hex(3)}",
            "author": author,
            "body": text[:500],
            "avatar_url": avatar,
        })

    next_continuation = ""
    timeout_ms = 4000
    for cont in cont_root.get("continuations") or []:
        if not isinstance(cont, dict):
            continue
        for key in ("invalidationContinuationData", "timedContinuationData", "reloadContinuationData"):
            data = cont.get(key)
            if isinstance(data, dict) and data.get("continuation"):
                next_continuation = str(data["continuation"])
                t_ms = data.get("timeoutMs")
                if isinstance(t_ms, (int, float)) and t_ms > 0:
                    timeout_ms = int(t_ms)
                break
        if next_continuation:
            break
    return messages, next_continuation, max(2500, min(timeout_ms, 12000))


def insert_external_chat_messages(
    database: Callable,
    channel_id: int,
    platform: str,
    messages: List[Dict[str, str]],
) -> int:
    plat = (platform or "").strip().lower()
    if plat not in VALID_PLATFORMS or plat == "sal" or not messages:
        return 0
    inserted = 0
    with database() as db:
        ensure_live_chat_bridge_tables(db)
        for msg in messages[:40]:
            body = str(msg.get("body") or msg.get("text") or "").strip()[:500]
            if not body:
                continue
            author = re.sub(r"[\r\n\t]+", " ", str(msg.get("author") or plat.title())).strip()[:60] or plat.title()
            ext_id = str(msg.get("external_id") or "").strip()[:160]
            avatar = _sanitize_avatar_url(str(msg.get("avatar_url") or ""))
            cur = db.execute(
                """
                INSERT OR IGNORE INTO channel_live_chat
                (channel_id, user_id, body, guest_id, guest_name, source_platform, source_external_id, source_avatar_url)
                VALUES (?, 0, ?, '', ?, ?, ?, ?)
                """,
                (channel_id, body, author, plat, ext_id, avatar),
            )
            if cur.rowcount:
                inserted += 1
    return inserted


def _update_source_status(database: Callable, channel_id: int, field: str, status_text: str) -> None:
    if field not in {"youtube_status", "facebook_status"}:
        return
    try:
        with database() as db:
            db.execute(
                f"UPDATE channel_live_chat_sources SET {field}=?, updated_at=? WHERE channel_id=?",
                (status_text[:240], int(time.time()), channel_id),
            )
    except Exception:
        pass


def _youtube_oauth_access_token(database: Callable, cipher_fn: Callable, channel_id: int) -> Optional[str]:
    try:
        with database() as db:
            cfg = {
                r["key"]: r["value"]
                for r in db.execute(
                    "SELECT key,value FROM video_settings WHERE key IN ('youtube_client_id','youtube_client_secret')"
                )
            }
            conn = db.execute(
                "SELECT refresh_token FROM youtube_channel_connections WHERE channel_id=?",
                (channel_id,),
            ).fetchone()
        if not conn or not cfg.get("youtube_client_id") or not cfg.get("youtube_client_secret"):
            return None
        c = cipher_fn()
        client_secret = c.decrypt(cfg["youtube_client_secret"].encode()).decode()
        refresh_token = c.decrypt(conn["refresh_token"].encode()).decode()
        with httpx.Client(timeout=15, trust_env=False) as client:
            res = client.post(
                "https://oauth2.googleapis.com/token",
                data={
                    "client_id": cfg["youtube_client_id"],
                    "client_secret": client_secret,
                    "refresh_token": refresh_token,
                    "grant_type": "refresh_token",
                },
            )
            res.raise_for_status()
            return str(res.json().get("access_token") or "")
    except Exception as exc:
        logger.debug("YouTube OAuth refresh failed for channel %s: %s", channel_id, exc)
        return None


def _update_item_status(database: Callable, item_id: int, message: str) -> None:
    if not item_id:
        return
    try:
        with database() as db:
            db.execute(
                "UPDATE channel_live_chat_source_items SET status=?, updated_at=? WHERE id=?",
                (message[:240], int(time.time()), item_id),
            )
    except Exception:
        pass


def _run_youtube_poller(
    stop_event: threading.Event,
    database: Callable,
    cipher_fn: Callable,
    channel_id: int,
    video_id: str,
    item_id: int = 0,
) -> None:
    def set_status(msg: str) -> None:
        if item_id:
            _update_item_status(database, item_id, msg)
        _update_source_status(database, channel_id, "youtube_status", msg)

    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36",
        "Accept-Language": "de-DE,de;q=0.9,en;q=0.8",
        "Cookie": "CONSENT=YES+cb.20240101-01-p0.de+FX+111",
    }

    def run_innertube(vid: str) -> bool:
        set_status(f"Verbinde mit YouTube-Chat ({vid}) …")
        with httpx.Client(timeout=15, headers=headers, follow_redirects=True, trust_env=False) as client:
            page_res = client.get(f"https://www.youtube.com/live_chat?is_popout=1&v={vid}")
            if page_res.status_code != 200:
                return False
            html = page_res.text
            key_m = re.search(r'"INNERTUBE_API_KEY"\s*:\s*"([^"]+)"', html)
            ver_m = re.search(r'"INNERTUBE_CLIENT_VERSION"\s*:\s*"([^"]+)"', html)
            cont_m = re.search(
                r'"(?:invalidationContinuationData|timedContinuationData|reloadContinuationData)"\s*:\s*\{[^}]*"continuation"\s*:\s*"([^"]+)"',
                html,
            )
            if not key_m or not cont_m:
                return False
            api_key = key_m.group(1)
            client_version = ver_m.group(1) if ver_m else "2.20240620.00.00"
            continuation = cont_m.group(1)
            set_status(f"🟢 Aktiv (YouTube {vid})")
            first_batch = True
            while not stop_event.is_set():
                try:
                    res = client.post(
                        f"https://www.youtube.com/youtubei/v1/live_chat/get_live_chat?key={api_key}",
                        json={
                            "context": {
                                "client": {
                                    "clientName": "WEB",
                                    "clientVersion": client_version,
                                    "hl": "de",
                                }
                            },
                            "continuation": continuation,
                        },
                    )
                    if res.status_code != 200:
                        set_status(f"YouTube antwortet mit HTTP {res.status_code} – verbinde neu …")
                        return False
                    msgs, next_cont, delay_ms = parse_youtube_innertube_actions(res.json())
                    if msgs:
                        # Beim allerersten Batch nur die letzten 8 historischen Nachrichten übernehmen
                        batch = msgs[-8:] if first_batch else msgs
                        insert_external_chat_messages(database, channel_id, "youtube", batch)
                    first_batch = False
                    if not next_cont:
                        set_status("YouTube-Chat beendet oder nicht aktiv.")
                        return True
                    continuation = next_cont
                    stop_event.wait(delay_ms / 1000.0)
                except Exception:
                    stop_event.wait(5.0)
            return True

    def run_data_api(vid: str) -> None:
        token = _youtube_oauth_access_token(database, cipher_fn, channel_id)
        if not token:
            set_status(
                "Bitte YouTube-Live-Link eingeben oder YouTube-Kanal im Studio verbinden."
                if not vid else
                f"YouTube-Chat ({vid}) aktuell nicht live/erreichbar – erneut versuchen oder Browser-Bridge nutzen."
            )
            return
        auth = {"Authorization": "Bearer " + token}
        live_chat_id = ""
        with httpx.Client(timeout=15, trust_env=False) as client:
            if vid:
                r = client.get(
                    "https://www.googleapis.com/youtube/v3/videos",
                    params={"part": "liveStreamingDetails", "id": vid},
                    headers=auth,
                )
                if r.status_code == 200:
                    items = r.json().get("items") or []
                    if items:
                        live_chat_id = str((items[0].get("liveStreamingDetails") or {}).get("activeLiveChatId") or "")
            if not live_chat_id:
                r = client.get(
                    "https://www.googleapis.com/youtube/v3/liveBroadcasts",
                    params={"part": "snippet", "broadcastStatus": "active", "mine": "true"},
                    headers=auth,
                )
                if r.status_code == 200:
                    items = r.json().get("items") or []
                    if items:
                        live_chat_id = str((items[0].get("snippet") or {}).get("liveChatId") or "")
            if not live_chat_id:
                set_status("Kein aktiver YouTube-Livestream gefunden.")
                return
            set_status("🟢 Aktiv (YouTube-Kanal API)")
            page_token = ""
            first_batch = True
            token_ts = time.monotonic()
            while not stop_event.is_set():
                if time.monotonic() - token_ts > 2700:
                    fresh = _youtube_oauth_access_token(database, cipher_fn, channel_id)
                    if fresh:
                        auth = {"Authorization": "Bearer " + fresh}
                        token_ts = time.monotonic()
                params: Dict[str, Any] = {"liveChatId": live_chat_id, "part": "snippet,authorDetails", "maxResults": 50}
                if page_token:
                    params["pageToken"] = page_token
                try:
                    res = client.get("https://www.googleapis.com/youtube/v3/liveChat/messages", params=params, headers=auth)
                    if res.status_code != 200:
                        stop_event.wait(8.0)
                        continue
                    data = res.json()
                    page_token = str(data.get("nextPageToken") or page_token)
                    wait_s = max(4.0, min(15.0, float(data.get("pollingIntervalMillis") or 5000) / 1000.0))
                    out = []
                    for item in data.get("items") or []:
                        sn = item.get("snippet") or {}
                        au = item.get("authorDetails") or {}
                        text = str(sn.get("displayMessage") or "").strip()
                        if not text:
                            continue
                        out.append({
                            "external_id": str(item.get("id") or ""),
                            "author": str(au.get("displayName") or "YouTube"),
                            "body": text,
                            "avatar_url": str(au.get("profileImageUrl") or ""),
                        })
                    if out:
                        insert_external_chat_messages(database, channel_id, "youtube", out[-8:] if first_batch else out)
                    first_batch = False
                    stop_event.wait(wait_s)
                except Exception:
                    stop_event.wait(6.0)

    while not stop_event.is_set():
        if video_id:
            ok = False
            try:
                ok = run_innertube(video_id)
            except Exception as exc:
                logger.debug("YouTube InnerTube error: %s", exc)
            if ok or stop_event.is_set():
                break
            try:
                run_data_api(video_id)
            except Exception:
                pass
            stop_event.wait(12.0)
        else:
            try:
                run_data_api("")
            except Exception as exc:
                logger.debug("YouTube API poll error: %s", exc)
            stop_event.wait(15.0)


def _run_facebook_poller(
    stop_event: threading.Event,
    database: Callable,
    channel_id: int,
    video_id: str,
    access_token: str,
    item_id: int = 0,
) -> None:
    def set_status(msg: str) -> None:
        if item_id:
            _update_item_status(database, item_id, msg)
        _update_source_status(database, channel_id, "facebook_status", msg)

    if not access_token:
        set_status("🧲 Browser-Bridge bereit (kein Meta-Token nötig – Facebook-Tab öffnen & Lesezeichen klicken)")
        return
    if not video_id:
        set_status("Video-ID nicht erkannt – bitte direkten Facebook-Live-Link eingeben oder 1-Klick Browser-Bridge nutzen.")
        return
    set_status(f"Verbinde mit Facebook Live ({video_id}) …")
    seen_after = ""
    first_batch = True
    use_stream_filter = True
    with httpx.Client(timeout=15, trust_env=False) as client:
        while not stop_event.is_set():
            params: Dict[str, Any] = {
                "order": "chronological",
                "fields": "id,from{id,name},message,created_time",
                "limit": 50,
            }
            if use_stream_filter:
                params["filter"] = "stream"
            if seen_after:
                params["after"] = seen_after
            try:
                res = client.get(
                    f"https://graph.facebook.com/v21.0/{video_id}/comments",
                    params=params,
                    headers={"Authorization": "Bearer " + access_token},
                )
                if res.status_code == 400 and use_stream_filter:
                    use_stream_filter = False
                    continue
                if res.status_code != 200:
                    err_msg = ""
                    try:
                        err_obj = res.json().get("error") or {}
                        err_msg = str(err_obj.get("message") or "")
                        err_code = err_obj.get("code")
                        if err_code in {190, 200, 10, 100}:
                            err_msg = f"{err_msg} (Tipp: Für Profile/Gruppen ohne Page-Token einfach unten die 1-Klick Browser-Bridge im Facebook-Tab nutzen!)"
                    except Exception:
                        pass
                    set_status(
                        f"Facebook API ({res.status_code}): {err_msg or 'Token/Rechte prüfen – alternativ 1-Klick Browser-Bridge nutzen.'}"
                    )
                    stop_event.wait(15.0)
                    continue
                data = res.json()
                set_status(f"🟢 Aktiv (Facebook Graph API · {video_id})")
                items = data.get("data") or []
                out = []
                for c in items:
                    text = str(c.get("message") or "").strip()
                    if not text:
                        continue
                    author = str((c.get("from") or {}).get("name") or "Facebook")
                    out.append({
                        "external_id": f"{video_id}:{c.get('id') or ''}",
                        "author": author,
                        "body": text,
                        "avatar_url": "",
                    })
                if out:
                    insert_external_chat_messages(database, channel_id, "facebook", out[-8:] if first_batch else out)
                first_batch = False
                cursors = (data.get("paging") or {}).get("cursors") or {}
                if cursors.get("after"):
                    seen_after = str(cursors["after"])
            except Exception as exc:
                set_status(f"Verbindung wird wiederhergestellt … ({str(exc)[:80]})")
            stop_event.wait(4.5)


def sync_channel_pollers(database: Callable, cipher_fn: Callable, channel_id: int) -> None:
    with database() as db:
        ensure_live_chat_bridge_tables(db)
        _migrate_legacy_sources_for_channel(db, channel_id)
        items = db.execute(
            "SELECT * FROM channel_live_chat_source_items WHERE channel_id=? ORDER BY id ASC",
            (channel_id,),
        ).fetchall()
    with _POLL_LOCK:
        existing = _POLL_THREADS.pop(channel_id, None)
        if existing:
            existing["stop"].set()
        if not items:
            return
        stop_ev = threading.Event()
        threads = []
        for item in items:
            item_id = int(item["id"])
            plat = str(item["platform"] or "").lower()
            if not item["enabled"]:
                continue
            vid = str(item["video_id"] or "").strip()
            if plat == "youtube":
                t_yt = threading.Thread(
                    target=_run_youtube_poller,
                    args=(stop_ev, database, cipher_fn, channel_id, vid, item_id),
                    daemon=True,
                    name=f"sal-yt-chat-{channel_id}-{item_id}",
                )
                t_yt.start()
                threads.append(t_yt)
            elif plat == "facebook":
                fb_token = ""
                if item["access_token_enc"]:
                    try:
                        fb_token = cipher_fn().decrypt(str(item["access_token_enc"]).encode()).decode()
                    except Exception:
                        fb_token = ""
                if fb_token:
                    t_fb = threading.Thread(
                        target=_run_facebook_poller,
                        args=(stop_ev, database, channel_id, vid, fb_token, item_id),
                        daemon=True,
                        name=f"sal-fb-chat-{channel_id}-{item_id}",
                    )
                    t_fb.start()
                    threads.append(t_fb)
                else:
                    _update_item_status(
                        database,
                        item_id,
                        "🧲 Browser-Bridge bereit (kein Meta-Token nötig – Facebook-Tab öffnen & Lesezeichen klicken)",
                    )
        if threads:
            _POLL_THREADS[channel_id] = {"stop": stop_ev, "threads": threads}


def build_browser_bridge_script(bridge_url: str) -> str:
    """Erzeugt ein stabiles Browser-Bridge-Skript (wie Social Stream Ninja) für mehrere Facebook-, YouTube-, Twitch- & TikTok-Tabs gleichzeitig."""
    endpoint = json.dumps(bridge_url)
    return (
        "(()=>{if(window.__salChatBridge){alert('SAL Chat-Bridge läuft bereits in diesem Tab!');return}"
        f"const ENDPOINT={endpoint};"
        "const h=location.hostname.toLowerCase();"
        "const plat=h.includes('facebook')||h.includes('fb.watch')?'facebook':h.includes('youtube')?'youtube':h.includes('twitch')?'twitch':h.includes('tiktok')?'tiktok':'';"
        "if(!plat){alert('Bitte direkt im offenen Facebook-, YouTube-, Twitch- oder TikTok-Livestream-Tab starten!');return}"
        "const tabHash=Math.abs((location.pathname+location.search).split('').reduce((a,c)=>((a<<5)-a+c.charCodeAt(0))|0,0)).toString(36);"
        "const seen=new Set();let sent=0;let firstScan=true;"
        "const badge=document.createElement('div');badge.style.cssText='position:fixed;bottom:14px;right:14px;z-index:2147483647;background:#be123c;color:#fff;font:700 12px/1.3 system-ui;padding:8px 13px;border-radius:999px;box-shadow:0 8px 24px #000a;cursor:pointer';"
        "badge.title='Klicken zum Beenden der SAL Chat-Bridge';badge.textContent='● SAL Chat-Bridge ('+plat+') verbunden · 0';document.body.appendChild(badge);"
        "function hashStr(s){return Math.abs(s.split('').reduce((a,c)=>((a<<5)-a+c.charCodeAt(0))|0,0)).toString(36)}"
        "function sendBatch(list){if(!list.length)return;fetch(ENDPOINT,{method:'POST',mode:'cors',headers:{'Content-Type':'application/json'},body:JSON.stringify({platform:plat,messages:list})}).then(r=>{if(r.ok){sent+=list.length;badge.style.background='#047857';badge.textContent='● SAL Chat-Bridge ('+plat+') aktiv · '+sent}else{badge.style.background='#b45309';badge.textContent='⚠ SAL Bridge HTTP '+r.status}}).catch(()=>{badge.style.background='#b91c1c';badge.textContent='⚠ SAL Bridge Netzwerkfehler (HTTPS prüfen)'})}"
        "const fbNoise=/^(gefällt mir|like|antworten|reply|teilen|share|kommentieren|comment|verbergen|hide|mehr anzeigen|see more|alle kommentare|live-chat|schreibe einen kommentar|write a comment|top-kommentare|neueste|bearbeitet|\\d+\\s*(sek\\.?|min\\.?|std\\.?|s|m|h|w|d))$/i;"
        "function scanFb(){const out=[];"
        "const roots=document.querySelectorAll('[role=article],[aria-label*=\"Kommentar\"],[aria-label*=\"Comment\"],[data-visualcompletion=\"ignore-dynamic\"] ul>li,div[role=\"complementary\"] div[dir=\"auto\"]');"
        "roots.forEach(el=>{const box=el.closest('[role=article]')||el.closest('li')||el.parentElement;if(!box||box.dataset.salSeen)return;"
        "const authorEl=box.querySelector('a[role=link] span[dir=auto],a[role=link] strong,a[role=link],h3 span,strong,span.x193iq5w>a');"
        "const author=(authorEl?.textContent||'').replace(/\\s+/g,' ').trim();"
        "const txtNodes=Array.from(box.querySelectorAll('div[dir=auto],span[dir=auto]'));"
        "const parts=[];txtNodes.forEach(n=>{if(authorEl&&(n===authorEl||authorEl.contains(n)||n.contains(authorEl)))return;const t=(n.textContent||'').replace(/\\s+/g,' ').trim();if(!t||t===author||fbNoise.test(t)||t.length>450)return;if(!parts.some(p=>p===t||p.includes(t)))parts.push(t)});"
        "const txt=parts.join(' ').trim();if(!author||!txt||author.length>65||fbNoise.test(author))return;"
        "const key=tabHash+'|'+author+'|'+txt;if(seen.has(key))return;seen.add(key);box.dataset.salSeen='1';"
        "out.push({author:author.slice(0,60),text:txt.slice(0,500),external_id:'fb-'+tabHash+'-'+hashStr(key)})});return out}"
        "function scanYt(){const out=[];const docs=[document];const fr=document.querySelector('iframe#chatframe,iframe[src*=\"live_chat\"]');try{if(fr&&fr.contentDocument)docs.push(fr.contentDocument)}catch(_){}"
        "docs.forEach(d=>d.querySelectorAll('yt-live-chat-text-message-renderer,yt-live-chat-paid-message-renderer').forEach(el=>{const id=el.id||el.getAttribute('id')||'';const a=(el.querySelector('#author-name')?.textContent||'').trim();const m=(el.querySelector('#message')?.textContent||'').trim();if(!a||!m)return;const key=id||(tabHash+'|'+a+'|'+m);if(seen.has(key))return;seen.add(key);const img=el.querySelector('#img')?.src||'';out.push({author:a.slice(0,60),text:m.slice(0,500),external_id:'yt-'+tabHash+'-'+(id||hashStr(key)),avatar_url:img})}));return out}"
        "function scan(){let batch=[];"
        "if(plat==='facebook')batch=scanFb();"
        "else if(plat==='youtube')batch=scanYt();"
        "else if(plat==='twitch'){document.querySelectorAll('.chat-line__message,[data-a-target=chat-line-message]').forEach(el=>{if(el.dataset.salSeen)return;const a=(el.querySelector('.chat-author__display-name,[data-a-target=chat-message-username]')?.textContent||'').trim();const m=(el.querySelector('[data-a-target=chat-line-message-body],.message')?.textContent||'').trim();if(!a||!m)return;const key=tabHash+'|'+a+'|'+m;if(seen.has(key))return;seen.add(key);el.dataset.salSeen='1';batch.push({author:a.slice(0,60),text:m.slice(0,500),external_id:'tw-'+tabHash+'-'+hashStr(key)})})}"
        "else if(plat==='tiktok'){document.querySelectorAll('[data-e2e=chat-message]').forEach(el=>{if(el.dataset.salSeen)return;const a=(el.querySelector('[data-e2e=message-owner-name]')?.textContent||'').trim();const m=(el.textContent||'').replace(a,'').trim();if(!a||!m)return;const key=tabHash+'|'+a+'|'+m;if(seen.has(key))return;seen.add(key);el.dataset.salSeen='1';batch.push({author:a.slice(0,60),text:m.slice(0,500),external_id:'tt-'+tabHash+'-'+hashStr(key)})})}"
        "if(firstScan){firstScan=false;batch=batch.slice(-5)}"
        "sendBatch(batch.slice(-12))}"
        "const t=setInterval(scan,1500);scan();"
        "badge.onclick=()=>{clearInterval(t);badge.remove();delete window.__salChatBridge};"
        "window.__salChatBridge={stop:()=>badge.click()}})();"
    )


def _ensure_bridge_token(database: Callable, channel_id: int) -> str:
    with database() as db:
        ensure_live_chat_bridge_tables(db)
        row = db.execute(
            "SELECT bridge_token FROM channel_live_chat_sources WHERE channel_id=?",
            (channel_id,),
        ).fetchone()
        if row and row["bridge_token"]:
            return str(row["bridge_token"])
        token = secrets.token_urlsafe(24)
        db.execute(
            """
            INSERT INTO channel_live_chat_sources (channel_id, bridge_token, updated_at)
            VALUES (?, ?, ?)
            ON CONFLICT(channel_id) DO UPDATE SET bridge_token=excluded.bridge_token, updated_at=excluded.updated_at
            """,
            (channel_id, token, int(time.time())),
        )
        return token


def install_live_chat_bridge_routes(
    app,
    database: Callable,
    require_live_channel: Callable,
    cipher_fn: Callable,
    prefix: str,
) -> None:
    def _cors_headers() -> Dict[str, str]:
        return {
            "Access-Control-Allow-Origin": "*",
            "Access-Control-Allow-Methods": "POST, OPTIONS",
            "Access-Control-Allow-Headers": "Content-Type",
            "Cache-Control": "no-store",
        }

    def _resolve_bridge_url(request: Request, db, cid: int, token: str) -> str:
        from modules.mail_service import resolve_public_base_url
        base = resolve_public_base_url(request, db, prefix).rstrip("/")
        if request.headers.get("x-sal-direct-alias") == "video" and prefix and base.endswith(prefix):
            base = base[:-len(prefix)].rstrip("/")
        if base.startswith("http://") and not any(h in base for h in ("localhost", "127.0.0.1")):
            base = "https://" + base[7:]
        return f"{base}/api/live/{cid}/chat/bridge/{token}"

    def _build_sources_payload(request: Request, cid: int) -> Dict[str, Any]:
        token = _ensure_bridge_token(database, cid)
        with database() as db:
            ensure_live_chat_bridge_tables(db)
            _migrate_legacy_sources_for_channel(db, cid)
            row = db.execute(
                "SELECT * FROM channel_live_chat_sources WHERE channel_id=?",
                (cid,),
            ).fetchone()
            yt_conn = db.execute(
                "SELECT youtube_title FROM youtube_channel_connections WHERE channel_id=?",
                (cid,),
            ).fetchone()
            item_rows = db.execute(
                "SELECT * FROM channel_live_chat_source_items WHERE channel_id=? ORDER BY id ASC",
                (cid,),
            ).fetchall()
            bridge_url = _resolve_bridge_url(request, db, cid, token)
        items_out = [
            {
                "id": int(it["id"]),
                "platform": str(it["platform"]),
                "label": str(it["label"] or ""),
                "source_url": str(it["source_url"] or ""),
                "video_id": str(it["video_id"] or ""),
                "has_token": bool(it["access_token_enc"]),
                "enabled": bool(it["enabled"]),
                "status": str(it["status"] or ("Aktiv" if it["enabled"] else "Pausiert")),
            }
            for it in item_rows
        ]
        script = build_browser_bridge_script(bridge_url)
        return {
            "items": items_out,
            "youtube_enabled": bool(row["youtube_enabled"]) if row else False,
            "youtube_video_id": str(row["youtube_video_id"]) if row else "",
            "youtube_status": str(row["youtube_status"]) if row else "",
            "youtube_connected_title": str(yt_conn["youtube_title"]) if yt_conn else "",
            "facebook_enabled": bool(row["facebook_enabled"]) if row else False,
            "facebook_video_id": str(row["facebook_video_id"]) if row else "",
            "facebook_has_token": bool(row and row["facebook_access_token_enc"]),
            "facebook_status": str(row["facebook_status"]) if row else "",
            "bridge_url": bridge_url,
            "bookmarklet": "javascript:" + script,
            "bridge_script": script,
        }

    @app.get("/studio/live/chat-sources")
    def get_live_chat_sources(request: Request):
        _, channel = require_live_channel(request)
        cid = int(channel["id"])
        return JSONResponse(_build_sources_payload(request, cid), headers={"Cache-Control": "no-store"})

    @app.post("/studio/live/chat-sources/items")
    def add_live_chat_source_item(
        request: Request,
        platform: str = Form(...),
        label: str = Form(""),
        source_url: str = Form(""),
        access_token: str = Form(""),
    ):
        _, channel = require_live_channel(request)
        cid = int(channel["id"])
        plat = (platform or "").strip().lower()
        if plat not in {"youtube", "facebook"}:
            raise HTTPException(422, "Bitte YouTube oder Facebook als Plattform auswählen.")
        raw_input = (source_url or "").strip()
        clean_label = (label or "").strip()[:80]
        clean_token = (access_token or "").strip()[:1000]
        vid = ""
        final_url = raw_input
        if plat == "youtube":
            if raw_input:
                vid = extract_youtube_video_id(raw_input)
                if not vid:
                    raise HTTPException(422, "Ungültiger YouTube-Live-Link oder ungültige Video-ID.")
                final_url = f"https://www.youtube.com/watch?v={vid}"
            if not clean_label:
                clean_label = f"YouTube ({vid})" if vid else "YouTube (Verbundener Kanal)"
            init_status = "Wird verbunden …"
        else:
            if raw_input:
                vid, resolved_url = resolve_facebook_video_id(raw_input)
                if resolved_url:
                    final_url = resolved_url
                elif vid:
                    final_url = f"https://www.facebook.com/watch/?v={vid}"
                if not vid and not final_url.startswith(("http://", "https://")):
                    raise HTTPException(422, "Bitte eine gültige Facebook-Live-URL (z. B. https://www.facebook.com/... oder fb.watch/...) oder Video-ID eingeben.")
            if not clean_label:
                clean_label = f"Facebook ({vid})" if vid else "Facebook Live"
            if clean_token:
                if not vid:
                    raise HTTPException(422, "Für den direkten Facebook-API-Abruf konnte keine numerische Video-ID im Link gefunden werden. Bitte direkten Video-Link mit ID eingeben – oder ohne Token die 1-Klick Browser-Bridge nutzen.")
                init_status = "Verbinde mit Facebook Graph API …"
            else:
                init_status = "🧲 Browser-Bridge bereit (kein Meta-Token nötig – Facebook-Tab öffnen & Lesezeichen klicken)"

        token_enc = cipher_fn().encrypt(clean_token.encode()).decode() if clean_token else ""
        with database() as db:
            ensure_live_chat_bridge_tables(db)
            _migrate_legacy_sources_for_channel(db, cid)
            count = db.execute(
                "SELECT count(*) FROM channel_live_chat_source_items WHERE channel_id=?",
                (cid,),
            ).fetchone()[0]
            if count >= 20:
                raise HTTPException(422, "Maximal 20 Chat-Quellen pro Kanal möglich.")
            db.execute(
                """
                INSERT INTO channel_live_chat_source_items
                (channel_id, platform, label, source_url, video_id, access_token_enc, enabled, status, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, 1, ?, ?)
                """,
                (cid, plat, clean_label, final_url[:500], vid, token_enc, init_status, int(time.time())),
            )
        sync_channel_pollers(database, cipher_fn, cid)
        return JSONResponse(_build_sources_payload(request, cid), headers={"Cache-Control": "no-store"})

    @app.post("/studio/live/chat-sources/items/{item_id}/toggle")
    def toggle_live_chat_source_item(item_id: int, request: Request):
        _, channel = require_live_channel(request)
        cid = int(channel["id"])
        with database() as db:
            ensure_live_chat_bridge_tables(db)
            row = db.execute(
                "SELECT id, enabled, platform, access_token_enc FROM channel_live_chat_source_items WHERE id=? AND channel_id=?",
                (item_id, cid),
            ).fetchone()
            if not row:
                raise HTTPException(404, "Chat-Quelle nicht gefunden.")
            new_enabled = 0 if row["enabled"] else 1
            new_status = (
                "Pausiert"
                if not new_enabled else (
                    "Wird verbunden …"
                    if row["platform"] == "youtube" or row["access_token_enc"] else
                    "🧲 Browser-Bridge bereit (kein Meta-Token nötig)"
                )
            )
            db.execute(
                "UPDATE channel_live_chat_source_items SET enabled=?, status=?, updated_at=? WHERE id=? AND channel_id=?",
                (new_enabled, new_status, int(time.time()), item_id, cid),
            )
        sync_channel_pollers(database, cipher_fn, cid)
        return JSONResponse(_build_sources_payload(request, cid), headers={"Cache-Control": "no-store"})

    @app.post("/studio/live/chat-sources/items/{item_id}/delete")
    def delete_live_chat_source_item(item_id: int, request: Request):
        _, channel = require_live_channel(request)
        cid = int(channel["id"])
        with database() as db:
            ensure_live_chat_bridge_tables(db)
            db.execute(
                "DELETE FROM channel_live_chat_source_items WHERE id=? AND channel_id=?",
                (item_id, cid),
            )
        sync_channel_pollers(database, cipher_fn, cid)
        return JSONResponse(_build_sources_payload(request, cid), headers={"Cache-Control": "no-store"})

    @app.post("/studio/live/chat-sources/rotate-token")
    def rotate_live_chat_bridge_token(request: Request):
        _, channel = require_live_channel(request)
        cid = int(channel["id"])
        new_token = secrets.token_urlsafe(24)
        with database() as db:
            ensure_live_chat_bridge_tables(db)
            db.execute(
                """
                INSERT INTO channel_live_chat_sources (channel_id, bridge_token, updated_at)
                VALUES (?, ?, ?)
                ON CONFLICT(channel_id) DO UPDATE SET bridge_token=excluded.bridge_token, updated_at=excluded.updated_at
                """,
                (cid, new_token, int(time.time())),
            )
        return JSONResponse(_build_sources_payload(request, cid), headers={"Cache-Control": "no-store"})

    @app.post("/studio/live/chat-sources")
    def save_live_chat_sources(
        request: Request,
        youtube_enabled: str = Form("0"),
        youtube_video: str = Form(""),
        facebook_enabled: str = Form("0"),
        facebook_video: str = Form(""),
        facebook_token: str = Form(""),
        clear_facebook_token: str = Form("0"),
        rotate_bridge_token: str = Form("0"),
    ):
        _, channel = require_live_channel(request)
        cid = int(channel["id"])
        cur_token = _ensure_bridge_token(database, cid)
        new_token = secrets.token_urlsafe(24) if rotate_bridge_token in {"1", "true", "on"} else cur_token
        with database() as db:
            ensure_live_chat_bridge_tables(db)
            db.execute(
                """
                INSERT INTO channel_live_chat_sources (channel_id, bridge_token, updated_at)
                VALUES (?, ?, ?)
                ON CONFLICT(channel_id) DO UPDATE SET bridge_token=excluded.bridge_token, updated_at=excluded.updated_at
                """,
                (cid, new_token, int(time.time())),
            )
        sync_channel_pollers(database, cipher_fn, cid)
        return JSONResponse(_build_sources_payload(request, cid), headers={"Cache-Control": "no-store"})

    @app.options("/api/live/{channel_id}/chat/bridge/{bridge_token}")
    def live_chat_bridge_preflight(channel_id: int, bridge_token: str):
        return Response(status_code=204, headers=_cors_headers())

    @app.post("/api/live/{channel_id}/chat/bridge/{bridge_token}")
    async def live_chat_bridge_ingest(channel_id: int, bridge_token: str, request: Request):
        with database() as db:
            ensure_live_chat_bridge_tables(db)
            row = db.execute(
                "SELECT bridge_token FROM channel_live_chat_sources WHERE channel_id=?",
                (channel_id,),
            ).fetchone()
        if not row or not row["bridge_token"] or not hmac.compare_digest(str(row["bridge_token"]), bridge_token):
            return JSONResponse({"detail": "Ungültiger Bridge-Token."}, status_code=403, headers=_cors_headers())
        try:
            payload = await request.json()
        except Exception:
            return JSONResponse({"detail": "Ungültiges JSON."}, status_code=400, headers=_cors_headers())
        if not isinstance(payload, dict):
            return JSONResponse({"detail": "Ungültige Nutzdaten."}, status_code=400, headers=_cors_headers())

        default_platform = str(payload.get("platform") or "").strip().lower()
        raw_list = payload.get("messages") if isinstance(payload.get("messages"), list) else [payload]
        by_platform: Dict[str, List[Dict[str, str]]] = {}
        for item in raw_list[:30]:
            if not isinstance(item, dict):
                continue
            plat = str(item.get("platform") or default_platform).strip().lower()
            if plat not in VALID_PLATFORMS or plat == "sal":
                continue
            by_platform.setdefault(plat, []).append(item)

        total_inserted = 0
        for plat, msgs in by_platform.items():
            total_inserted += insert_external_chat_messages(database, channel_id, plat, msgs)
        return JSONResponse({"ok": True, "inserted": total_inserted}, headers=_cors_headers())
