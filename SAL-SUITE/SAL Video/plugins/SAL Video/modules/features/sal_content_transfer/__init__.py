"""SAL Übertragungen & Co-Inhaber — Videos, Shorts, Livestreams & Podcasts übertragen (mit Zustimmung / Admin-Direkt)."""
import html
import re
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional
from urllib.parse import urlencode

from fastapi import APIRouter, Form, HTTPException, Request
from fastapi.responses import JSONResponse, RedirectResponse, Response
from pydantic import BaseModel, Field

ASSET_DIR = Path(__file__).resolve().parent

FEATURE_META = {
    "id": "sal_content_transfer",
    "name": "SAL Übertragungen & Co-Inhaber",
    "version": "1.1.0",
    "description": (
        "Übertragen von Videos, Shorts, Livestream-Aufnahmen und Podcasts an andere Channels "
        "(Co-Inhaber oder vollständige Eigentumsübertragung mit beidseitiger Zustimmung), "
        "Admin-Direktübertragung ohne Zustimmung sowie Co-Inhaber-Auswahl im Upload-Formular."
    ),
    "route_prefixes": ("/admin/content-transfer", "/api/content-transfer", "/content-transfer/"),
}

ADMIN_PATH = "/admin/content-transfer"

_ADMIN_SECTIONS = [
    ("general", "Allgemeine Einstellungen"),
    ("mail", "Mail Server"),
    ("users", "👥 Benutzer & Mitgliedschaften"),
    ("youtube", "YouTube-Schnittstelle"),
    ("channels", "Channel Verwaltung"),
    ("channel_list", "Kanalliste"),
    ("videos", "Videoliste"),
    ("movies", "🎬 SAL Movies"),
    ("statistics", "Video-Statistiken"),
    ("storage", "💾 Speicher & Komprimierung"),
    ("ads", "Werbekampagnen"),
    ("monetization", "🪙 SAL Coins & Nachweise"),
    ("modules", "🧩 Module & Plugins"),
]

_ADMIN_LAYOUT_CSS = (
    "<style>"
    ".layout main{min-width:0}"
    ".admin-layout{display:grid;grid-template-columns:230px minmax(0,1fr);gap:24px;align-items:start}"
    ".admin-nav{background:#f8fafc;border:1px solid #e2e8f0;border-radius:14px;padding:10px;position:sticky;top:80px}"
    ".admin-nav a{display:block;padding:11px 14px;border-radius:8px;color:#334155;font-weight:600;text-decoration:none}"
    ".admin-nav a.active,.admin-nav a:hover{background:#ffe8ee;color:#be123c}"
    ".admin-content{min-width:0;margin:0}"
    ".admin-content table{width:100%;border-collapse:collapse}"
    ".admin-content th,.admin-content td{text-align:left;padding:10px;border-bottom:1px solid #8884;vertical-align:top}"
    "@media(max-width:820px){.admin-layout{grid-template-columns:150px minmax(0,1fr);gap:14px}.admin-nav{padding:6px}.admin-nav a{padding:9px 8px;font-size:14px}}"
    "</style>"
)


class TransferRequestPayload(BaseModel):
    content_type: str = Field(..., pattern=r"^(video|podcast)$")
    content_id: str = Field(..., min_length=1, max_length=64)
    target_channel: str = Field(..., min_length=1, max_length=80)
    mode: str = Field("co_owner", pattern=r"^(co_owner|full_transfer)$")


def _is_plugin_enabled(database) -> bool:
    try:
        from module_manager import is_module_enabled
        with database() as db:
            return bool(is_module_enabled(db, FEATURE_META["id"]))
    except Exception:
        return True


def _require_admin(request: Request, current):
    user = current(request)
    if not user or request.session.get("impersonator_id"):
        raise HTTPException(403, "Keine Admin-Berechtigung.")
    if not bool(user["is_admin"] or request.session.get("admin_until", 0) > time.time()):
        raise HTTPException(403, "Keine Admin-Berechtigung.")
    return user


def _ensure_tables(db) -> None:
    db.execute(
        """CREATE TABLE IF NOT EXISTS sal_content_co_owners (
            content_type TEXT NOT NULL,
            content_id TEXT NOT NULL,
            channel_id INTEGER NOT NULL,
            added_by_user_id INTEGER NOT NULL,
            created_at TEXT NOT NULL DEFAULT '',
            PRIMARY KEY (content_type, content_id, channel_id)
        )"""
    )
    db.execute(
        """CREATE TABLE IF NOT EXISTS sal_content_transfer_requests (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            content_type TEXT NOT NULL,
            content_id TEXT NOT NULL,
            from_channel_id INTEGER NOT NULL,
            to_channel_id INTEGER NOT NULL,
            mode TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'pending',
            requested_by_user_id INTEGER NOT NULL,
            created_at TEXT NOT NULL DEFAULT '',
            resolved_at TEXT NOT NULL DEFAULT ''
        )"""
    )


def _user_channel_ids(db, user_id: int) -> List[int]:
    rows = db.execute(
        """SELECT c.id FROM channels c
           LEFT JOIN channel_members m ON m.channel_id = c.id AND m.user_id = ?
           WHERE c.user_id = ? OR (m.user_id = ? AND m.role IN ('owner', 'admin'))""",
        (user_id, user_id, user_id),
    ).fetchall()
    return [int(r["id"]) for r in rows]


def _load_content_info(db, content_type: str, content_id: str) -> Optional[Dict[str, Any]]:
    if content_type == "video":
        row = db.execute(
            """SELECT v.id, v.channel_id, v.title, v.visibility, v.created_at,
                      COALESCE(v.is_short, 0) AS is_short, COALESCE(v.is_livestream_recording, 0) AS is_live,
                      (SELECT COUNT(*) FROM video_views vv WHERE vv.video_id = v.id) + COALESCE(v.view_boost, 0) AS views,
                      (SELECT COUNT(*) FROM video_comments vc WHERE vc.video_id = v.id) AS comments
               FROM videos v WHERE v.id = ?""",
            (content_id,),
        ).fetchone()
        if not row:
            return None
        kind = "short" if row["is_short"] else ("livestream" if row["is_live"] else "video")
        return {
            "content_type": "video",
            "content_id": str(row["id"]),
            "channel_id": int(row["channel_id"]),
            "title": str(row["title"]),
            "kind": kind,
            "visibility": str(row["visibility"] or "private"),
            "created_at": str(row["created_at"] or "")[:10],
            "views": int(row["views"] or 0),
            "comments": int(row["comments"] or 0),
        }
    if content_type == "podcast":
        if not str(content_id).isdigit():
            return None
        row = db.execute("SELECT id, channel_id, title, visibility FROM podcasts WHERE id = ?", (int(content_id),)).fetchone()
        if not row:
            return None
        return {
            "content_type": "podcast",
            "content_id": str(row["id"]),
            "channel_id": int(row["channel_id"]),
            "title": str(row["title"]),
            "kind": "podcast",
            "visibility": str(row["visibility"] or "private"),
            "created_at": "",
            "views": 0,
            "comments": 0,
        }
    return None


def _execute_transfer(db, content_type: str, content_id: str, to_channel_id: int, mode: str, actor_uid: int) -> None:
    now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    if mode == "full_transfer":
        if content_type == "video":
            db.execute("UPDATE videos SET channel_id = ? WHERE id = ?", (to_channel_id, content_id))
        elif content_type == "podcast":
            db.execute("UPDATE podcasts SET channel_id = ? WHERE id = ?", (to_channel_id, int(content_id)))
        # Falls der neue Eigentümer vorher Co-Inhaber war, aus Co-Inhaber-Liste bereinigen
        db.execute(
            "DELETE FROM sal_content_co_owners WHERE content_type = ? AND content_id = ? AND channel_id = ?",
            (content_type, content_id, to_channel_id),
        )
    else:
        db.execute(
            """INSERT INTO sal_content_co_owners (content_type, content_id, channel_id, added_by_user_id, created_at)
               VALUES (?, ?, ?, ?, ?)
               ON CONFLICT(content_type, content_id, channel_id) DO NOTHING""",
            (content_type, content_id, to_channel_id, actor_uid, now_str),
        )


def _render_admin_shell(database, prefix: str, content_html: str) -> str:
    disabled_secs = set()
    try:
        from module_manager import get_disabled_admin_sections
        with database() as db:
            disabled_secs = get_disabled_admin_sections(db)
    except Exception:
        pass
    links = [
        f'<a href="{html.escape(prefix, quote=True)}/admin?section={key}">{html.escape(label)}</a>'
        for key, label in _ADMIN_SECTIONS
        if key not in disabled_secs
    ]
    links.append(f'<a href="{html.escape(prefix + ADMIN_PATH, quote=True)}" class="active">🔄 Übertragungen &amp; Co-Inhaber</a>')
    return (
        _ADMIN_LAYOUT_CSS
        + '<div class="admin-layout">'
        + '<nav class="admin-nav" aria-label="Admin-Menü">'
        + "".join(links)
        + '</nav>'
        + '<div class="card admin-content" id="admin-content">'
        + content_html
        + '</div></div>'
    )


def _is_excluded_path(path: str, prefix: str) -> bool:
    norm = path
    if prefix and (norm == prefix or norm.startswith(prefix + "/")):
        norm = norm[len(prefix):] or "/"
    if norm.startswith(("/api/", "/internal/", "/embed/", "/media/", "/content-transfer/")):
        return True
    return False


def _inject_html(html_text: str, prefix: str, is_admin_route: bool) -> str:
    if is_admin_route:
        target_href = f"{prefix}{ADMIN_PATH}"
        if target_href not in html_text:
            link = f'<a href="{html.escape(target_href, quote=True)}">🔄 Übertragungen &amp; Co-Inhaber</a>'
            html_text = re.sub(
                r'(<nav\s+class="admin-nav"[^>]*>.*?)(</nav>)',
                lambda m: m.group(1) + link + m.group(2),
                html_text,
                count=1,
                flags=re.DOTALL,
            )
    if "/content-transfer/transfer.js" not in html_text and ("upload-dialog" in html_text or "studio" in html_text.lower()):
        tags = (
            f'<link rel="stylesheet" href="{html.escape(prefix, quote=True)}/content-transfer/transfer.css?v=1.1.0">'
            f'<script src="{html.escape(prefix, quote=True)}/content-transfer/transfer.js?v=1.1.0" defer></script>'
        )
        if "</body>" in html_text:
            html_text = html_text.replace("</body>", tags + "</body>", 1)
        else:
            html_text += tags
    return html_text


def install(app, database, current, page, prefix="/SALVideos"):
    router = APIRouter()
    try:
        with database() as db:
            _ensure_tables(db)
    except Exception:
        pass

    @router.get("/content-transfer/transfer.css")
    def ct_css_asset():
        f = ASSET_DIR / "transfer.css"
        if not f.is_file():
            raise HTTPException(404)
        return Response(content=f.read_text(encoding="utf-8"), media_type="text/css; charset=utf-8")

    @router.get("/content-transfer/transfer.js")
    def ct_js_asset():
        f = ASSET_DIR / "transfer.js"
        if not f.is_file():
            raise HTTPException(404)
        return Response(content=f.read_text(encoding="utf-8"), media_type="application/javascript; charset=utf-8")

    @router.get("/api/content-transfer/channels")
    def api_search_channels(q: str = "", request: Request = None):
        user = current(request)
        if not user:
            raise HTTPException(401)
        needle = f"%{q.strip().lower()}%"
        with database() as db:
            rows = db.execute(
                "SELECT id, name, title FROM channels WHERE LOWER(name) LIKE ? OR LOWER(title) LIKE ? ORDER BY LOWER(title) ASC LIMIT 12",
                (needle, needle),
            ).fetchall()
        return JSONResponse({"ok": True, "channels": [dict(r) for r in rows]})

    @router.get("/api/content-transfer/overview")
    def api_overview(request: Request):
        user = current(request)
        if not user:
            raise HTTPException(401)
        uid = int(user["id"])
        with database() as db:
            _ensure_tables(db)
            my_cids = _user_channel_ids(db, uid)
            if not my_cids:
                return JSONResponse({"ok": True, "incoming": [], "outgoing": [], "items": []})

            marks = ",".join("?" for _ in my_cids)
            ch_map = {int(r["id"]): dict(r) for r in db.execute("SELECT id, name, title FROM channels").fetchall()}

            # Eingehende Anfragen
            in_rows = db.execute(
                f"SELECT * FROM sal_content_transfer_requests WHERE status = 'pending' AND to_channel_id IN ({marks}) ORDER BY id DESC",
                tuple(my_cids),
            ).fetchall()
            incoming = []
            for r in in_rows:
                info = _load_content_info(db, r["content_type"], r["content_id"])
                if not info:
                    continue
                incoming.append({
                    "id": int(r["id"]),
                    "kind": info["kind"],
                    "title": info["title"],
                    "mode": str(r["mode"]),
                    "from_channel_name": ch_map.get(int(r["from_channel_id"]), {}).get("name", "?"),
                    "to_channel_name": ch_map.get(int(r["to_channel_id"]), {}).get("name", "?"),
                })

            # Gesendete Anfragen
            out_rows = db.execute(
                f"SELECT * FROM sal_content_transfer_requests WHERE status = 'pending' AND from_channel_id IN ({marks}) ORDER BY id DESC",
                tuple(my_cids),
            ).fetchall()
            outgoing = []
            for r in out_rows:
                info = _load_content_info(db, r["content_type"], r["content_id"])
                if not info:
                    continue
                outgoing.append({
                    "id": int(r["id"]),
                    "kind": info["kind"],
                    "title": info["title"],
                    "mode": str(r["mode"]),
                    "to_channel_name": ch_map.get(int(r["to_channel_id"]), {}).get("name", "?"),
                })

            # Co-Inhaber-Map
            co_map: Dict[tuple, List[Dict[str, Any]]] = {}
            for cr in db.execute("SELECT content_type, content_id, channel_id FROM sal_content_co_owners").fetchall():
                k = (str(cr["content_type"]), str(cr["content_id"]))
                cinfo = ch_map.get(int(cr["channel_id"]))
                if cinfo:
                    co_map.setdefault(k, []).append({"id": cinfo["id"], "name": cinfo["name"], "title": cinfo["title"]})

            items = []
            # Eigene Videos/Shorts/Livestreams
            for v in db.execute(
                f"SELECT id, channel_id, title, COALESCE(is_short,0) AS is_short, COALESCE(is_livestream_recording,0) AS is_live FROM videos WHERE channel_id IN ({marks}) ORDER BY created_at DESC LIMIT 80",
                tuple(my_cids),
            ).fetchall():
                kind = "short" if v["is_short"] else ("livestream" if v["is_live"] else "video")
                items.append({
                    "content_type": "video",
                    "content_id": str(v["id"]),
                    "kind": kind,
                    "title": str(v["title"]),
                    "is_owner": True,
                    "co_owners": co_map.get(("video", str(v["id"])), []),
                })
            # Eigene Podcasts
            try:
                for p in db.execute(
                    f"SELECT id, channel_id, title FROM podcasts WHERE channel_id IN ({marks}) ORDER BY id DESC LIMIT 40",
                    tuple(my_cids),
                ).fetchall():
                    items.append({
                        "content_type": "podcast",
                        "content_id": str(p["id"]),
                        "kind": "podcast",
                        "title": str(p["title"]),
                        "is_owner": True,
                        "co_owners": co_map.get(("podcast", str(p["id"])), []),
                    })
            except Exception:
                pass
            # Co-Inhaber-Inhalte
            for cr in db.execute(
                f"SELECT content_type, content_id FROM sal_content_co_owners WHERE channel_id IN ({marks})",
                tuple(my_cids),
            ).fetchall():
                info = _load_content_info(db, cr["content_type"], cr["content_id"])
                if info and info["channel_id"] not in my_cids:
                    items.append({
                        "content_type": info["content_type"],
                        "content_id": info["content_id"],
                        "kind": info["kind"],
                        "title": info["title"],
                        "visibility": info.get("visibility", "private"),
                        "created_at": info.get("created_at", ""),
                        "views": info.get("views", 0),
                        "comments": info.get("comments", 0),
                        "owner_channel": ch_map.get(info["channel_id"], {}).get("name", ""),
                        "is_owner": False,
                        "co_owners": co_map.get((info["content_type"], info["content_id"]), []),
                    })

        return JSONResponse({"ok": True, "incoming": incoming, "outgoing": outgoing, "items": items}, headers={"Cache-Control": "no-store"})

    @router.post("/api/content-transfer/request")
    def api_create_request(request: Request, payload: TransferRequestPayload):
        user = current(request)
        if not user:
            raise HTTPException(401, "Bitte anmelden.")
        uid = int(user["id"])
        target_handle = payload.target_channel.strip().lstrip("@")
        now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        with database() as db:
            _ensure_tables(db)
            info = _load_content_info(db, payload.content_type, payload.content_id)
            if not info:
                raise HTTPException(404, "Inhalt nicht gefunden.")
            my_cids = _user_channel_ids(db, uid)
            if info["channel_id"] not in my_cids:
                raise HTTPException(403, "Du bist nicht Eigentümer dieses Inhalts.")
            target_ch = db.execute("SELECT id, user_id, name FROM channels WHERE LOWER(name) = LOWER(?)", (target_handle,)).fetchone()
            if not target_ch:
                raise HTTPException(404, f"Ziel-Channel @{target_handle} nicht gefunden.")
            to_cid = int(target_ch["id"])
            if to_cid == info["channel_id"]:
                raise HTTPException(422, "Ziel-Channel ist bereits der aktuelle Eigentümer.")

            db.execute(
                """INSERT INTO sal_content_transfer_requests
                   (content_type, content_id, from_channel_id, to_channel_id, mode, status, requested_by_user_id, created_at)
                   VALUES (?, ?, ?, ?, ?, 'pending', ?, ?)""",
                (payload.content_type, payload.content_id, info["channel_id"], to_cid, payload.mode, uid, now_str),
            )
            mode_label = "die vollständige Eigentümerschaft" if payload.mode == "full_transfer" else "eine Co-Inhaberschaft"
            db.execute(
                "INSERT INTO notifications (user_id, message, target_url) VALUES (?, ?, ?)",
                (
                    int(target_ch["user_id"]),
                    f"Anfrage für @{target_ch['name']}: Dir wurde {mode_label} für „{info['title']}“ angeboten. Bitte im Studio zustimmen oder ablehnen.",
                    f"{prefix}/studio?tab=videos",
                ),
            )
        return JSONResponse({"ok": True})

    @router.post("/api/content-transfer/requests/{req_id}/{action}")
    def api_respond_request(req_id: int, action: str, request: Request):
        user = current(request)
        if not user:
            raise HTTPException(401)
        if action not in ("accept", "decline", "cancel"):
            raise HTTPException(422)
        uid = int(user["id"])
        now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        with database() as db:
            _ensure_tables(db)
            req = db.execute("SELECT * FROM sal_content_transfer_requests WHERE id = ? AND status = 'pending'", (req_id,)).fetchone()
            if not req:
                raise HTTPException(404, "Offene Anfrage nicht gefunden.")
            my_cids = _user_channel_ids(db, uid)
            if action == "cancel":
                if int(req["from_channel_id"]) not in my_cids:
                    raise HTTPException(403)
                db.execute("UPDATE sal_content_transfer_requests SET status = 'cancelled', resolved_at = ? WHERE id = ?", (now_str, req_id))
                return JSONResponse({"ok": True})

            if int(req["to_channel_id"]) not in my_cids:
                raise HTTPException(403, "Nur der Ziel-Channel kann dieser Anfrage zustimmen.")
            if action == "decline":
                db.execute("UPDATE sal_content_transfer_requests SET status = 'declined', resolved_at = ? WHERE id = ?", (now_str, req_id))
                return JSONResponse({"ok": True})

            # Accept: Beidseitige Zustimmung liegt vor -> Übertragung ausführen!
            _execute_transfer(db, req["content_type"], req["content_id"], int(req["to_channel_id"]), str(req["mode"]), uid)
            db.execute("UPDATE sal_content_transfer_requests SET status = 'accepted', resolved_at = ? WHERE id = ?", (now_str, req_id))
            db.execute(
                "INSERT INTO notifications (user_id, message, target_url) VALUES (?, ?, ?)",
                (int(req["requested_by_user_id"]), "Deine Übertragungs-/Co-Inhaber-Anfrage wurde angenommen!", f"{prefix}/studio?tab=videos"),
            )
        return JSONResponse({"ok": True})

    # =========================================================================
    # ADMIN CP: Direkte Übertragung & Co-Inhaber OHNE Zustimmung
    # =========================================================================
    @router.get(ADMIN_PATH)
    def admin_transfer_page(request: Request, msg: str = "", err: str = ""):
        user = _require_admin(request, current)
        with database() as db:
            _ensure_tables(db)
            channels = db.execute("SELECT id, name, title FROM channels ORDER BY LOWER(title) ASC").fetchall()
            videos = db.execute(
                """SELECT v.id, v.title, v.channel_id, COALESCE(v.is_short,0) AS is_short, COALESCE(v.is_livestream_recording,0) AS is_live, c.name AS ch_name
                   FROM videos v JOIN channels c ON c.id = v.channel_id
                   ORDER BY v.created_at DESC LIMIT 80"""
            ).fetchall()
            try:
                podcasts = db.execute(
                    "SELECT p.id, p.title, p.channel_id, c.name AS ch_name FROM podcasts p JOIN channels c ON c.id = p.channel_id ORDER BY p.id DESC LIMIT 40"
                ).fetchall()
            except Exception:
                podcasts = []
            co_rows = db.execute(
                """SELECT co.content_type, co.content_id, co.channel_id, c.name AS ch_name
                   FROM sal_content_co_owners co JOIN channels c ON c.id = co.channel_id
                   ORDER BY co.created_at DESC LIMIT 60"""
            ).fetchall()

        ch_opts = "".join(f'<option value="{c["id"]}">{html.escape(str(c["title"]))} (@{html.escape(str(c["name"]))})</option>' for c in channels)
        content_opts = "".join(
            f'<option value="video:{v["id"]}">[{"Short" if v["is_short"] else ("Livestream" if v["is_live"] else "Video")}] {html.escape(str(v["title"]))} (aktuell @{html.escape(str(v["ch_name"]))})</option>'
            for v in videos
        ) + "".join(
            f'<option value="podcast:{p["id"]}">[Podcast] {html.escape(str(p["title"]))} (aktuell @{html.escape(str(p["ch_name"]))})</option>'
            for p in podcasts
        )

        co_table_rows = "".join(
            f"""<tr>
              <td>{html.escape(str(r['content_type']))}</td>
              <td><code>{html.escape(str(r['content_id']))}</code></td>
              <td>@{html.escape(str(r['ch_name']))}</td>
              <td>
                <form method="post" action="{prefix}{ADMIN_PATH}/remove-co" style="margin:0">
                  <input type="hidden" name="content_type" value="{html.escape(str(r['content_type']), quote=True)}">
                  <input type="hidden" name="content_id" value="{html.escape(str(r['content_id']), quote=True)}">
                  <input type="hidden" name="channel_id" value="{r['channel_id']}">
                  <button type="submit" class="danger" style="padding:4px 9px;font-size:12px">Entfernen</button>
                </form>
              </td>
            </tr>"""
            for r in co_rows
        ) or '<tr><td colspan="4">Noch keine Co-Inhaber eingetragen.</td></tr>'

        banners = ""
        if msg:
            banners += f'<div style="background:#ecfdf5;border:1px solid #10b981;color:#065f46;padding:10px 14px;border-radius:10px;margin-bottom:14px;font-weight:600">{html.escape(msg)}</div>'
        if err:
            banners += f'<div style="background:#fef2f2;border:1px solid #ef4444;color:#991b1b;padding:10px 14px;border-radius:10px;margin-bottom:14px;font-weight:600">{html.escape(err)}</div>'

        content = f"""
        <div>
          {banners}
          <h2 style="margin-top:0">🔄 Admin-Direktübertragung &amp; Co-Inhaber</h2>
          <p style="color:#64748b;margin-top:4px">Als Admin kannst du Videos, Shorts, Livestream-Aufnahmen und Podcasts sofort ohne Zustimmung auf einen anderen Channel übertragen oder Co-Inhaber hinzufügen.</p>

          <div class="admin-panel-box" style="background:#f8fafc;border:1px solid #e2e8f0;border-radius:12px;padding:16px;margin:16px 0">
            <h3 style="margin-top:0">⚡ Direkt übertragen / Co-Inhaber zuweisen</h3>
            <form method="post" action="{prefix}{ADMIN_PATH}/execute" style="display:grid;grid-template-columns:repeat(auto-fit,minmax(240px,1fr));gap:12px;align-items:end">
              <label>Inhalt (Video / Short / Livestream / Podcast)
                <select name="content_ref" required>{content_opts}</select>
              </label>
              <label>Ziel-Channel
                <select name="target_channel_id" required>{ch_opts}</select>
              </label>
              <label>Aktion
                <select name="mode">
                  <option value="full_transfer">👑 Eigentümerschaft sofort übertragen</option>
                  <option value="co_owner">👥 Als Co-Inhaber hinzufügen</option>
                </select>
              </label>
              <div><button type="submit" style="padding:10px 16px;font-weight:700">⚡ Sofort ausführen</button></div>
            </form>
          </div>

          <h3>Aktive Co-Inhaber</h3>
          <div style="overflow-x:auto">
            <table>
              <thead><tr><th>Typ</th><th>Inhalts-ID</th><th>Co-Inhaber Channel</th><th>Aktion</th></tr></thead>
              <tbody>{co_table_rows}</tbody>
            </table>
          </div>
        </div>
        """
        resp = page("Admin CP · Übertragungen & Co-Inhaber", _render_admin_shell(database, prefix, content), user["username"])
        resp.headers["Cache-Control"] = "private, no-store"
        return resp

    @router.post(ADMIN_PATH + "/execute")
    def admin_execute_transfer(
        request: Request,
        content_ref: str = Form(...),
        target_channel_id: int = Form(...),
        mode: str = Form("full_transfer"),
    ):
        admin_user = _require_admin(request, current)
        if ":" not in content_ref or mode not in ("full_transfer", "co_owner"):
            return RedirectResponse(prefix + ADMIN_PATH + "?" + urlencode({"err": "Ungültige Auswahl."}), status_code=303)
        ctype, cid = content_ref.split(":", 1)
        with database() as db:
            _ensure_tables(db)
            info = _load_content_info(db, ctype, cid)
            if not info:
                return RedirectResponse(prefix + ADMIN_PATH + "?" + urlencode({"err": "Inhalt nicht gefunden."}), status_code=303)
            _execute_transfer(db, ctype, cid, target_channel_id, mode, int(admin_user["id"]))
        label = "Eigentümerschaft direkt übertragen." if mode == "full_transfer" else "Co-Inhaber direkt hinzugefügt."
        return RedirectResponse(prefix + ADMIN_PATH + "?" + urlencode({"msg": label}), status_code=303)

    @router.post(ADMIN_PATH + "/remove-co")
    def admin_remove_co_owner(
        request: Request,
        content_type: str = Form(...),
        content_id: str = Form(...),
        channel_id: int = Form(...),
    ):
        _require_admin(request, current)
        with database() as db:
            _ensure_tables(db)
            db.execute(
                "DELETE FROM sal_content_co_owners WHERE content_type = ? AND content_id = ? AND channel_id = ?",
                (content_type, content_id, channel_id),
            )
        return RedirectResponse(prefix + ADMIN_PATH + "?" + urlencode({"msg": "Co-Inhaber entfernt."}), status_code=303)

    app.include_router(router)
