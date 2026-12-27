# ==============================================================================
# SAL Suite - Zentrales News-System (Client / Empfangen + Lokale News)
# ------------------------------------------------------------------------------
# Verwaltet lokale News pro Ziel-Plattform (videos, music, chat, social, cloud,
# photos, artist, backend) und empfängt globale News über den Lizenz-Server.
# ==============================================================================

from __future__ import annotations

from datetime import datetime, timezone
from html import escape as e
import json
from typing import Any

from fastapi import Depends, HTTPException, Request
from fastapi.responses import JSONResponse
from sqlalchemy import Boolean, Column, Integer, String, Text

NEWS_PLATFORMS: list[tuple[str, str]] = [
    ("videos", "🎬 SAL Videos"),
    ("music", "🎵 SAL Music"),
    ("chat", "💬 SAL Chat"),
    ("social", "🌐 SAL Social"),
    ("cloud", "☁️ SAL Cloud"),
    ("photos", "🖼️ SAL Photos"),
    ("artist", "🎤 SAL Artist & News-Seiten"),
    ("backend", "⚙️ SAL Backend (News-Board)"),
]
VALID_PLATFORM_KEYS = {k for k, _ in NEWS_PLATFORMS}
RECEIVED_GLOBAL_NEWS_KEY = "sal.news.received_global.v1"


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def load_received_global_news(db, Setting) -> list[dict[str, Any]]:
    row = db.get(Setting, RECEIVED_GLOBAL_NEWS_KEY)
    if not row or not row.value:
        return []
    try:
        data = json.loads(row.value)
        return data if isinstance(data, list) else []
    except Exception:
        return []


def save_received_global_news(db, Setting, items: list[dict[str, Any]]) -> None:
    clean = [x for x in (items or []) if isinstance(x, dict)][:50]
    row = db.get(Setting, RECEIVED_GLOBAL_NEWS_KEY)
    raw = json.dumps(clean, ensure_ascii=False)
    if row:
        row.value = raw
    else:
        db.add(Setting(key=RECEIVED_GLOBAL_NEWS_KEY, value=raw))
    db.commit()


def build_platform_news_widget_html(items: list[dict[str, Any]]) -> str:
    """Renders a compact News button top-right (left of create/profile menu) with a drawer."""
    if not items:
        return ""
    cards = []
    for it in items[:15]:
        title = e(str(it.get("title") or "Neuigkeit"))
        body = e(str(it.get("body") or ""))
        dt_s = e(str(it.get("created_at") or "")[:10])
        src = e(str(it.get("source") or "SAL News"))
        lnk = str(it.get("link_url") or "").strip()
        lnk_html = (
            f'<div style="margin-top:6px"><a href="{e(lnk)}" target="_blank" rel="noopener" '
            'style="color:#60a5fa;font-weight:700;text-decoration:none">Mehr lesen →</a></div>'
            if lnk.startswith(("https://", "http://", "/"))
            else ""
        )
        cards.append(
            '<div style="padding:10px 12px;border-radius:10px;background:#1e293b;border:1px solid #334155;margin-bottom:8px">'
            f'<div style="font-size:11px;color:#94a3b8">{dt_s} · {src}</div>'
            f'<div style="font-weight:700;color:#f8fafc;margin:3px 0">{title}</div>'
            f'<div style="font-size:12.5px;color:#cbd5e1;line-height:1.45">{body}</div>'
            f'{lnk_html}</div>'
        )
    count = len(items)
    return (
        '<div id="salNewsWidget" style="position:fixed;top:12px;right:190px;z-index:99990;font-family:system-ui,-apple-system,sans-serif">'
        '<button type="button" aria-label="Neuigkeiten" '
        'onclick="var p=document.getElementById(\'salNewsPanel\');p.style.display=(p.style.display===\'block\'?\'none\':\'block\')" '
        'style="display:inline-flex;align-items:center;gap:6px;padding:7px 12px;border-radius:999px;border:1px solid rgba(148,163,184,.35);'
        'background:rgba(15,23,42,.88);color:#f8fafc;font-size:13px;font-weight:700;cursor:pointer;box-shadow:0 6px 18px rgba(0,0,0,.22);backdrop-filter:blur(6px)">'
        f'<span>📰</span><span>News</span><span style="background:#2563eb;color:#fff;border-radius:999px;padding:1px 6px;font-size:11px">{count}</span></button>'
        '<div id="salNewsPanel" style="display:none;position:absolute;right:0;top:44px;width:min(360px,90vw);max-height:70vh;overflow:auto;'
        'background:#0f172a;color:#f8fafc;border:1px solid #334155;border-radius:14px;padding:14px;box-shadow:0 18px 45px rgba(0,0,0,.45)">'
        '<div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:10px">'
        '<strong>📰 Aktuelle News</strong>'
        '<button type="button" onclick="document.getElementById(\'salNewsPanel\').style.display=\'none\'" '
        'style="background:none;border:0;color:#94a3b8;font-size:18px;cursor:pointer">×</button></div>'
        + "".join(cards)
        + "</div></div>"
    )


def install_news_hub(app, Base, engine, get_db, Setting):
    class NewsItem(Base):
        __tablename__ = "sal_news_items"
        id = Column(Integer, primary_key=True, autoincrement=True)
        title = Column(String(200), nullable=False)
        body = Column(Text, nullable=False, default="")
        link_url = Column(String(500), nullable=False, default="")
        targets_json = Column(Text, nullable=False, default="[]")
        distribute_global = Column(Boolean, nullable=False, default=False)
        author = Column(String(80), nullable=False, default="admin")
        is_active = Column(Boolean, nullable=False, default=True)
        created_at = Column(String(64), nullable=False, default="")

    Base.metadata.create_all(bind=engine, tables=[NewsItem.__table__])

    def _serialize(row: NewsItem) -> dict[str, Any]:
        try:
            targets = json.loads(row.targets_json or "[]")
            if not isinstance(targets, list):
                targets = []
        except Exception:
            targets = []
        return {
            "id": row.id,
            "title": row.title,
            "body": row.body,
            "link_url": row.link_url or "",
            "targets": targets,
            "distribute_global": False,
            "author": row.author or "admin",
            "is_active": bool(row.is_active),
            "source": "Lokal",
            "created_at": row.created_at or "",
        }

    def _collect_feed(db, platform: str = "", limit: int = 25) -> list[dict[str, Any]]:
        plat = (platform or "").strip().lower()
        rows = db.query(NewsItem).filter(NewsItem.is_active.is_(True)).order_by(NewsItem.id.desc()).limit(100).all()
        items: list[dict[str, Any]] = []
        for r in rows:
            d = _serialize(r)
            if not plat or not d["targets"] or plat in d["targets"]:
                items.append(d)
        for g in load_received_global_news(db, Setting):
            targets = g.get("targets") if isinstance(g.get("targets"), list) else []
            if not plat or not targets or plat in targets:
                items.append({
                    "id": f"global-{g.get('id', '')}",
                    "title": str(g.get("title") or ""),
                    "body": str(g.get("body") or ""),
                    "link_url": str(g.get("link_url") or ""),
                    "targets": targets,
                    "distribute_global": True,
                    "author": str(g.get("author") or "SAL Team"),
                    "is_active": True,
                    "source": "SAL Suite (Global)",
                    "created_at": str(g.get("created_at") or ""),
                })
        items.sort(key=lambda x: str(x.get("created_at") or ""), reverse=True)
        return items[: max(1, min(100, int(limit or 25)))]

    @app.get("/internal/news/feed")
    @app.get("/api/news/v1/feed")
    def news_feed(platform: str = "", limit: int = 20, db=Depends(get_db)):
        items = _collect_feed(db, platform=platform, limit=limit)
        return JSONResponse({
            "ok": True,
            "items": items,
            "widget_html": build_platform_news_widget_html(items),
        })

    @app.get("/internal/news/all")
    def news_list_all(db=Depends(get_db)):
        rows = db.query(NewsItem).order_by(NewsItem.id.desc()).limit(100).all()
        return JSONResponse({
            "ok": True,
            "can_send_global": False,
            "platforms": NEWS_PLATFORMS,
            "local_items": [_serialize(r) for r in rows],
            "received_global": load_received_global_news(db, Setting),
        })

    @app.post("/internal/news/create")
    async def news_create(request: Request, db=Depends(get_db)):
        payload = await request.json()
        title = str(payload.get("title") or "").strip()[:200]
        body = str(payload.get("body") or "").strip()[:4000]
        if not title:
            raise HTTPException(422, "Titel fehlt.")
        link_url = str(payload.get("link_url") or "").strip()[:500]
        if link_url and not link_url.startswith(("https://", "http://", "/")):
            link_url = ""
        raw_targets = payload.get("targets") or []
        targets = [str(t).strip().lower() for t in raw_targets if str(t).strip().lower() in VALID_PLATFORM_KEYS]
        row = NewsItem(
            title=title,
            body=body,
            link_url=link_url,
            targets_json=json.dumps(targets),
            distribute_global=False,
            author=str(payload.get("author") or "admin")[:80],
            is_active=True,
            created_at=_now_iso(),
        )
        db.add(row)
        db.commit()
        return JSONResponse({"ok": True, "item": _serialize(row)})

    @app.post("/internal/news/toggle")
    async def news_toggle(request: Request, db=Depends(get_db)):
        payload = await request.json()
        row = db.get(NewsItem, int(payload.get("id") or 0))
        if not row:
            raise HTTPException(404)
        row.is_active = not bool(row.is_active)
        db.commit()
        return JSONResponse({"ok": True, "is_active": bool(row.is_active)})

    @app.post("/internal/news/delete")
    async def news_delete(request: Request, db=Depends(get_db)):
        payload = await request.json()
        row = db.get(NewsItem, int(payload.get("id") or 0))
        if row:
            db.delete(row)
            db.commit()
        return JSONResponse({"ok": True})

    app.state.sal_collect_news_feed = _collect_feed
    return True
