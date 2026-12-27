"""SAL Video SEO & Growth Automation integration."""

from __future__ import annotations

import json
import os
import re
from typing import Any, Callable, Dict, List

from fastapi import Request
from fastapi.responses import Response
from starlette.middleware.base import BaseHTTPMiddleware

from modules.sal_seo_suite import (
    SEO_HEAD_MARKER,
    SEO_SETTING_KEY,
    absolute_url,
    build_jsonld_person,
    build_jsonld_podcast_episode,
    build_jsonld_video,
    build_jsonld_website,
    build_seo_head_html,
    inject_into_html,
    install_fastapi_seo_routes,
    render_related_links_html,
    resolve_base_url,
)

VIDEO_SEO_DEFAULTS: Dict[str, Any] = {
    "site_name": "SAL Video",
    "default_title": "SAL Video – Videos, Podcasts, Livestreams & Karaoke",
    "default_description": "Schaue Videos, Shorts, Podcasts, Livestreams und Karaoke auf SAL Video.",
    "default_keywords": "SAL Video, Videos, Podcasts, Livestreams, Shorts, Karaoke, Musikvideos",
    "canonical_base_url": os.environ.get("SAL_VIDEO_PUBLIC_URL", "").strip().rstrip("/"),
    "og_badge_text": "SAL Video",
    "og_accent_color": "#ef4444",
    "og_bg_start": "#111827",
    "og_bg_end": "#3b0764",
    "hub_title": "SAL Video – Offizieller Video- & Podcast-Hub",
    "hub_subtitle": "Alle Videos, Podcasts, Livestreams, Songs & Kanäle an einem Ort.",
}


def install_video_seo(
    app: Any,
    database: Callable[[], Any],
    require_admin: Callable[[Request], Any],
    prefix: str = "",
) -> Dict[str, Any]:
    def load_cfg() -> Dict[str, Any]:
        try:
            with database() as db:
                row = db.execute("SELECT value FROM video_settings WHERE key=?", (SEO_SETTING_KEY,)).fetchone()
                if row and row["value"]:
                    return json.loads(row["value"])
        except Exception:
            pass
        return {}

    def save_cfg(cfg: Dict[str, Any]) -> None:
        payload = json.dumps(cfg, ensure_ascii=False)
        with database() as db:
            db.execute(
                "INSERT INTO video_settings(key,value) VALUES (?,?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (SEO_SETTING_KEY, payload),
            )

    def sitemap_provider(base_url: str, cfg: Dict[str, Any]) -> List[Dict[str, Any]]:
        urls: List[Dict[str, Any]] = [
            {"loc": absolute_url(base_url, "/shorts"), "changefreq": "daily", "priority": "0.8"},
            {"loc": absolute_url(base_url, "/explore/channels"), "changefreq": "daily", "priority": "0.8"},
            {"loc": absolute_url(base_url, "/karaoke"), "changefreq": "weekly", "priority": "0.7"},
        ]
        try:
            with database() as db:
                try:
                    rows = db.execute(
                        "SELECT id, created_at FROM videos "
                        "WHERE COALESCE(visibility, 'public') = 'public' "
                        "ORDER BY id DESC LIMIT 2000"
                    ).fetchall()
                    for r in rows:
                        urls.append(
                            {
                                "loc": absolute_url(base_url, f"/watch/{r['id']}"),
                                "lastmod": r["created_at"],
                                "changefreq": "weekly",
                                "priority": "0.8",
                            }
                        )
                except Exception:
                    pass
                try:
                    rows = db.execute("SELECT name FROM channels ORDER BY id DESC LIMIT 1000").fetchall()
                    for r in rows:
                        if r["name"]:
                            urls.append(
                                {
                                    "loc": absolute_url(base_url, f"/@{r['name']}"),
                                    "changefreq": "weekly",
                                    "priority": "0.7",
                                }
                            )
                except Exception:
                    pass
                try:
                    rows = db.execute("SELECT id, created_at FROM podcasts ORDER BY id DESC LIMIT 500").fetchall()
                    for r in rows:
                        urls.append(
                            {
                                "loc": absolute_url(base_url, f"/podcasts/{r['id']}"),
                                "lastmod": r["created_at"],
                                "changefreq": "weekly",
                                "priority": "0.8",
                            }
                        )
                except Exception:
                    pass
        except Exception:
            pass
        return urls

    def rss_provider(base_url: str, cfg: Dict[str, Any]) -> List[Dict[str, Any]]:
        items: List[Dict[str, Any]] = []
        limit = int(cfg.get("rss_limit", 30) or 30)
        try:
            with database() as db:
                try:
                    rows = db.execute(
                        "SELECT v.id, v.title, v.description, v.created_at, c.title AS channel_title "
                        "FROM videos v LEFT JOIN channels c ON c.id = v.channel_id "
                        "WHERE COALESCE(v.visibility, 'public') = 'public' "
                        "ORDER BY v.id DESC LIMIT ?",
                        (limit,),
                    ).fetchall()
                    for r in rows:
                        ch = r["channel_title"] or ""
                        title = f"{r['title']} – {ch}" if ch else (r["title"] or f"Video {r['id']}")
                        items.append(
                            {
                                "title": title,
                                "link": absolute_url(base_url, f"/watch/{r['id']}"),
                                "description": (r["description"] or title)[:400],
                                "pub_date": r["created_at"],
                                "category": "Video",
                            }
                        )
                except Exception:
                    pass
                try:
                    prows = db.execute(
                        "SELECT id, title, description, created_at FROM podcasts ORDER BY id DESC LIMIT ?",
                        (min(limit, 15),),
                    ).fetchall()
                    for r in prows:
                        items.append(
                            {
                                "title": f"Podcast: {r['title']}",
                                "link": absolute_url(base_url, f"/podcasts/{r['id']}"),
                                "description": (r["description"] or r["title"] or "")[:400],
                                "pub_date": r["created_at"],
                                "category": "Podcast",
                            }
                        )
                except Exception:
                    pass
        except Exception:
            pass
        return items[:limit]

    save_path = f"{prefix}/api/admin/seo" if prefix else "/api/admin/seo"
    ping_path = f"{prefix}/api/admin/seo/indexnow-ping" if prefix else "/api/admin/seo/indexnow-ping"

    seo_handle = install_fastapi_seo_routes(
        app,
        platform_name="SAL Video",
        platform_defaults=VIDEO_SEO_DEFAULTS,
        load_config=load_cfg,
        save_config=save_cfg,
        require_admin=require_admin,
        sitemap_provider=sitemap_provider,
        rss_provider=rss_provider,
        save_path=save_path,
        ping_path=ping_path,
    )

    _SKIP_PREFIXES = ("/admin", "/api/", "/internal/", "/login", "/register", "/embed/", "/studio")
    _TITLE_RE = re.compile(r"<title>(.*?)</title>", re.IGNORECASE | re.DOTALL)
    _WATCH_RE = re.compile(r"^/watch/([a-f0-9]{32}|\d+)")
    _POD_RE = re.compile(r"^/podcasts/(\d+)")

    class _VideoSeoInjectMiddleware(BaseHTTPMiddleware):
        async def dispatch(self, request: Request, call_next):
            resp = await call_next(request)
            path = request.url.path or "/"
            if (
                request.method != "GET"
                or resp.status_code != 200
                or not (resp.headers.get("content-type", "").lower().startswith("text/html"))
                or any(path.startswith(p) for p in _SKIP_PREFIXES)
                or path == "/hub"
            ):
                return resp
            cfg = seo_handle["get_config"]()
            if not cfg.get("enabled", True):
                return resp
            body_chunks = []
            async for chunk in resp.body_iterator:
                body_chunks.append(chunk)
            raw = b"".join(body_chunks)
            try:
                html_str = raw.decode("utf-8")
            except Exception:
                return Response(content=raw, status_code=resp.status_code, headers=dict(resp.headers))
            if SEO_HEAD_MARKER in html_str:
                return Response(content=raw, status_code=resp.status_code, headers=dict(resp.headers))

            try:
                base = resolve_base_url(cfg, seo_handle["req_base"](request))
                m = _TITLE_RE.search(html_str)
                page_title = m.group(1).strip() if m else cfg.get("default_title", "SAL Video")
                jsonld: List[Dict[str, Any]] = [build_jsonld_website(cfg, base, "/search?q={search_term_string}")]
                meta: Dict[str, Any] = {"title": page_title, "path": path, "og_type": "website"}

                wm = _WATCH_RE.match(path)
                pm = _POD_RE.match(path)
                if wm:
                    vid = wm.group(1)
                    meta["og_type"] = "video.other"
                    meta["badge"] = "Video"
                    meta["og_image"] = f"/api/videos/{vid}/preview.jpg"
                    try:
                        with database() as db:
                            row = db.execute(
                                "SELECT v.title, v.description, v.created_at, c.title AS ch_title "
                                "FROM videos v LEFT JOIN channels c ON c.id = v.channel_id WHERE v.id=?",
                                (vid,),
                            ).fetchone()
                            if row:
                                meta["title"] = row["title"] or page_title
                                meta["description"] = " ".join((row["description"] or "").split())[:280] or f"{meta['title']} auf SAL Videos ansehen."
                                jsonld.append(
                                    build_jsonld_video(
                                        name=meta["title"],
                                        url=absolute_url(base, path),
                                        description=meta["description"],
                                        thumbnail_url=absolute_url(base, f"/api/videos/{vid}/preview.jpg"),
                                        upload_date=row["created_at"],
                                        author_name=row["ch_title"] or "",
                                        embed_url=absolute_url(base, f"/embed/{vid}"),
                                    )
                                )
                    except Exception:
                        pass
                elif pm:
                    pid = int(pm.group(1))
                    meta["og_type"] = "article"
                    meta["badge"] = "Podcast"
                    try:
                        with database() as db:
                            row = db.execute(
                                "SELECT title, description, created_at FROM podcasts WHERE id=?",
                                (pid,),
                            ).fetchone()
                            if row:
                                meta["title"] = row["title"] or page_title
                                meta["description"] = (row["description"] or "")[:280]
                                jsonld.append(
                                    build_jsonld_podcast_episode(
                                        name=meta["title"],
                                        url=absolute_url(base, path),
                                        series_name=cfg.get("site_name", "SAL Video Podcasts"),
                                        description=meta["description"],
                                        date_published=row["created_at"],
                                    )
                                )
                    except Exception:
                        pass
                elif path.startswith("/@"):
                    meta["og_type"] = "profile"
                    meta["badge"] = "Kanal"
                    jsonld.append(build_jsonld_person(name=page_title, url=absolute_url(base, path)))

                # Avoid duplicating og:title/og:description/og:image when watch() already rendered them
                eff_cfg = dict(cfg)
                if 'property="og:image"' in html_str:
                    eff_cfg["og_enabled"] = False
                head_snippet = build_seo_head_html(eff_cfg, base, page_meta=meta, jsonld_items=jsonld)
                rel_html = render_related_links_html(cfg, base)
                patched = inject_into_html(html_str, head_snippet, rel_html)
                headers = dict(resp.headers)
                headers.pop("content-length", None)
                return Response(content=patched.encode("utf-8"), status_code=resp.status_code, headers=headers, media_type="text/html")
            except Exception:
                return Response(content=raw, status_code=resp.status_code, headers=dict(resp.headers), media_type="text/html")

    app.add_middleware(_VideoSeoInjectMiddleware)
    return seo_handle
