"""SAL Zeitstempel & @Mentions — Klickbare Zeitstempel-Kommentare & @Markierungen für Channels/Accounts."""
import html
import re
from pathlib import Path
from typing import Dict, List, Set

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, Field

ASSET_DIR = Path(__file__).resolve().parent

FEATURE_META = {
    "id": "sal_smart_comments",
    "name": "SAL Zeitstempel & @Mentions",
    "version": "1.1.0",
    "description": (
        "Klickbare Zeitstempel-Kommentare (MM:SS / HH:MM:SS) mit Direkt-Einsprung im Videoplayer, "
        "'Aktuelle Zeit einfügen'-Button sowie @Markierungen für Channels & Accounts in Kommentaren "
        "und Videobeschreibungen inkl. Autocomplete und Benachrichtigungen."
    ),
    "route_prefixes": ("/api/smart-comments", "/smart-comments/"),
}


class MentionNotifyPayload(BaseModel):
    video_id: str = Field(..., min_length=32, max_length=32)
    text: str = Field(..., min_length=1, max_length=3000)


def _is_plugin_enabled(database) -> bool:
    try:
        from module_manager import is_module_enabled
        with database() as db:
            return bool(is_module_enabled(db, FEATURE_META["id"]))
    except Exception:
        return True


def _is_excluded_path(path: str, prefix: str) -> bool:
    norm = path
    if prefix and (norm == prefix or norm.startswith(prefix + "/")):
        norm = norm[len(prefix):] or "/"
    if norm.startswith(("/api/", "/internal/", "/embed/", "/media/", "/smart-comments/")):
        return True
    return False


def _inject_assets(html_text: str, prefix: str) -> str:
    if "/smart-comments/smartcomments.js" in html_text:
        return html_text
    tags = (
        f'<link rel="stylesheet" href="{html.escape(prefix, quote=True)}/smart-comments/smartcomments.css?v=1.1.0">'
        f'<script src="{html.escape(prefix, quote=True)}/smart-comments/smartcomments.js?v=1.1.0" defer></script>'
    )
    if "</body>" in html_text:
        return html_text.replace("</body>", tags + "</body>", 1)
    return html_text + tags


def install(app, database, current, page, prefix="/SALVideos"):
    router = APIRouter()

    # Bestehende GET-Routen wrappen (Watch-Seiten für Kommentare/Beschreibung + Seiten mit Upload-Dialog)
    @router.get("/smart-comments/smartcomments.css")
    def sc_css_asset():
        f = ASSET_DIR / "smartcomments.css"
        if not f.is_file():
            raise HTTPException(404)
        return Response(content=f.read_text(encoding="utf-8"), media_type="text/css; charset=utf-8")

    @router.get("/smart-comments/smartcomments.js")
    def sc_js_asset():
        f = ASSET_DIR / "smartcomments.js"
        if not f.is_file():
            raise HTTPException(404)
        return Response(content=f.read_text(encoding="utf-8"), media_type="application/javascript; charset=utf-8")

    @router.get("/api/smart-comments/suggest")
    def api_suggest_mentions(q: str = ""):
        needle = re.sub(r"[^A-Za-z0-9_.-]", "", (q or "").strip())
        if not needle:
            return JSONResponse({"ok": True, "items": []})
        like = f"%{needle.lower()}%"
        items: List[Dict[str, str]] = []
        seen: Set[str] = set()
        with database() as db:
            ch_rows = db.execute(
                """SELECT id, name, title, avatar
                   FROM channels
                   WHERE LOWER(name) LIKE ? OR LOWER(title) LIKE ?
                   ORDER BY LOWER(title) ASC
                   LIMIT 8""",
                (like, like),
            ).fetchall()
            for r in ch_rows:
                handle = str(r["name"] or "").strip()
                if not handle or handle.lower() in seen:
                    continue
                seen.add(handle.lower())
                av = f"{prefix}/channels/{r['id']}/avatar" if str(r["avatar"] or "").strip() else ""
                items.append({
                    "kind": "channel",
                    "handle": handle,
                    "title": str(r["title"] or handle),
                    "avatar_url": av,
                })

            u_rows = db.execute(
                """SELECT id, username
                   FROM users
                   WHERE status = 'active' AND LOWER(username) LIKE ?
                   ORDER BY LOWER(username) ASC
                   LIMIT 6""",
                (like,),
            ).fetchall()
            for u in u_rows:
                uname = str(u["username"] or "").strip()
                if not uname or uname.lower() in seen:
                    continue
                seen.add(uname.lower())
                items.append({
                    "kind": "user",
                    "handle": uname,
                    "title": uname,
                    "avatar_url": "",
                })
        return JSONResponse({"ok": True, "items": items[:10]}, headers={"Cache-Control": "no-store"})

    @router.post("/api/smart-comments/notify-mentions")
    def api_notify_mentions(request: Request, payload: MentionNotifyPayload):
        user = current(request)
        if not user:
            return JSONResponse({"ok": False})
        if not re.fullmatch(r"[a-f0-9]{32}", payload.video_id):
            raise HTTPException(404)
        handles = {
            h.rstrip(".,!?;:").lower()
            for h in re.findall(r"@([A-Za-z0-9_.-]{2,40})", payload.text)
        }
        handles.discard("")
        if not handles:
            return JSONResponse({"ok": True, "notified": 0})

        sender_uid = int(user["id"])
        sender_name = str(user.get("username") or "Jemand")
        notified_uids: Set[int] = set()
        target_url = f"{prefix}/watch/{payload.video_id}"

        with database() as db:
            vrow = db.execute("SELECT title FROM videos WHERE id = ?", (payload.video_id,)).fetchone()
            vtitle = str(vrow["title"]) if vrow and vrow["title"] else "einem Video"

            for handle in list(handles)[:10]:
                # Channel-Inhaber finden
                ch = db.execute("SELECT user_id, name FROM channels WHERE LOWER(name) = ?", (handle,)).fetchone()
                if ch:
                    uid = int(ch["user_id"])
                    if uid != sender_uid and uid not in notified_uids:
                        notified_uids.add(uid)
                        db.execute(
                            "INSERT INTO notifications (user_id, message, target_url) VALUES (?, ?, ?)",
                            (uid, f"{sender_name} hat @{ch['name']} in einem Kommentar bei „{vtitle}“ markiert.", target_url),
                        )
                    continue
                # Oder Account/Benutzer direkt finden
                urow = db.execute("SELECT id, username FROM users WHERE status = 'active' AND LOWER(username) = ?", (handle,)).fetchone()
                if urow:
                    uid = int(urow["id"])
                    if uid != sender_uid and uid not in notified_uids:
                        notified_uids.add(uid)
                        db.execute(
                            "INSERT INTO notifications (user_id, message, target_url) VALUES (?, ?, ?)",
                            (uid, f"{sender_name} hat dich (@{urow['username']}) in einem Kommentar bei „{vtitle}“ markiert.", target_url),
                        )

        return JSONResponse({"ok": True, "notified": len(notified_uids)})


    @router.get("/api/smart-comments/profile/{handle}")
    def api_mention_profile(handle: str):
        clean = re.sub(r"[^A-Za-z0-9_.-]", "", (handle or "").strip())
        if not clean:
            return JSONResponse({"ok": True, "found": False})
        with database() as db:
            ch = db.execute(
                """SELECT c.id, c.name, c.title, c.description, c.avatar,
                          (SELECT COUNT(*) FROM channel_subscriptions cs WHERE cs.channel_id = c.id) + COALESCE(c.subscriber_boost, 0) AS subs,
                          (SELECT COUNT(*) FROM videos v WHERE v.channel_id = c.id AND v.visibility = 'public') AS vcnt
                   FROM channels c
                   WHERE LOWER(c.name) = LOWER(?)
                   LIMIT 1""",
                (clean,),
            ).fetchone()
            if ch:
                desc = " ".join(str(ch["description"] or "").split())[:200]
                av = f"{prefix}/channels/{ch['id']}/avatar" if str(ch["avatar"] or "").strip() else ""
                return JSONResponse(
                    {
                        "ok": True,
                        "found": True,
                        "kind": "channel",
                        "handle": str(ch["name"]),
                        "title": str(ch["title"] or ch["name"]),
                        "avatar_url": av,
                        "description": desc,
                        "subscribers": int(ch["subs"] or 0),
                        "videos_count": int(ch["vcnt"] or 0),
                    },
                    headers={"Cache-Control": "public, max-age=60"},
                )

            u = db.execute(
                "SELECT id, username FROM users WHERE status = 'active' AND LOWER(username) = LOWER(?) LIMIT 1",
                (clean,),
            ).fetchone()
            if u:
                return JSONResponse(
                    {
                        "ok": True,
                        "found": True,
                        "kind": "user",
                        "handle": str(u["username"]),
                        "title": str(u["username"]),
                        "avatar_url": "",
                        "description": "",
                        "subscribers": 0,
                        "videos_count": 0,
                    },
                    headers={"Cache-Control": "public, max-age=60"},
                )
        return JSONResponse({"ok": True, "found": False})

    app.include_router(router)
