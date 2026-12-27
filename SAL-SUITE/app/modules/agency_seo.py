"""SAL Agency / Suite SEO & Growth Automation integration."""

from __future__ import annotations

import json
import os
import re
from typing import Any, Callable, Dict, List

from fastapi import HTTPException, Request
from fastapi.responses import Response
from sqlalchemy import text
from starlette.middleware.base import BaseHTTPMiddleware

from modules.sal_seo_suite import (
    SEO_HEAD_MARKER,
    SEO_SETTING_KEY,
    absolute_url,
    build_jsonld_article,
    build_jsonld_person,
    build_jsonld_website,
    build_seo_head_html,
    inject_into_html,
    install_fastapi_seo_routes,
    render_related_links_html,
    resolve_base_url,
)

AGENCY_SEO_DEFAULTS: Dict[str, Any] = {
    "site_name": "SAL Agency & Suite",
    "default_title": "SAL Agency – Künstler, News & Plattformen",
    "default_description": "Offizielle SAL Agency Plattform mit Künstler-Websites, News, Releases, Link-Hubs und mehr.",
    "default_keywords": "SAL Agency, SAL Unternehmensgruppe, Künstler, Musik, News, Releases",
    "canonical_base_url": os.environ.get("SAL_PUBLIC_URL", "").strip().rstrip("/"),
    "og_badge_text": "SAL Agency",
    "og_accent_color": "#6366f1",
    "hub_title": "SAL Agency – Offizieller Link-Hub",
}


def install_agency_seo(
    app: Any,
    session_local: Callable[[], Any],
    setting_model: Any,
    get_current_user: Callable[[Request, Any], Any],
) -> Dict[str, Any]:
    def load_cfg() -> Dict[str, Any]:
        db = session_local()
        try:
            row = db.query(setting_model).filter_by(key=SEO_SETTING_KEY).first()
            if row and row.value:
                return json.loads(row.value)
        except Exception:
            pass
        finally:
            db.close()
        return {}

    def save_cfg(cfg: Dict[str, Any]) -> None:
        db = session_local()
        try:
            payload = json.dumps(cfg, ensure_ascii=False)
            row = db.query(setting_model).filter_by(key=SEO_SETTING_KEY).first()
            if row:
                row.value = payload
            else:
                db.add(setting_model(key=SEO_SETTING_KEY, value=payload))
            db.commit()
        finally:
            db.close()

    def require_admin(request: Request):
        db = session_local()
        try:
            user = get_current_user(request, db)
            if not user or getattr(user, "role", "") != "admin":
                raise HTTPException(status_code=403, detail="Admin erforderlich")
            return user
        finally:
            db.close()

    def sitemap_provider(base_url: str, cfg: Dict[str, Any]) -> List[Dict[str, Any]]:
        urls: List[Dict[str, Any]] = [
            {"loc": absolute_url(base_url, "/sal-agency"), "changefreq": "daily", "priority": "0.9"},
            {"loc": absolute_url(base_url, "/news"), "changefreq": "daily", "priority": "0.8"},
        ]
        db = session_local()
        try:
            # Artist Websites
            try:
                rows = db.execute(
                    text("SELECT slug, updated_at FROM artist_websites WHERE is_published = true OR is_published = 1 LIMIT 500")
                ).fetchall()
                for slug, upd in rows:
                    if slug:
                        urls.append({"loc": absolute_url(base_url, f"/@{slug}"), "lastmod": upd, "changefreq": "weekly", "priority": "0.8"})
                        urls.append({"loc": absolute_url(base_url, f"/@{slug}/news"), "lastmod": upd, "changefreq": "weekly", "priority": "0.7"})
            except Exception:
                db.rollback()
            # Artist Link Hubs
            try:
                rows = db.execute(text("SELECT slug FROM agency_artist_link_pages LIMIT 500")).fetchall()
                for (slug,) in rows:
                    if slug:
                        urls.append({"loc": absolute_url(base_url, f"/artist-links/{slug}"), "changefreq": "weekly", "priority": "0.7"})
            except Exception:
                db.rollback()
            # Agency News / Blog Articles
            try:
                rows = db.execute(
                    text("SELECT permalink, updated_at FROM agency_website_news WHERE is_published = true OR is_published = 1 ORDER BY id DESC LIMIT 500")
                ).fetchall()
                for permalink, upd in rows:
                    if permalink:
                        urls.append({"loc": absolute_url(base_url, f"/news/{permalink}"), "lastmod": upd, "changefreq": "monthly", "priority": "0.7"})
            except Exception:
                db.rollback()
        finally:
            db.close()
        return urls

    def rss_provider(base_url: str, cfg: Dict[str, Any]) -> List[Dict[str, Any]]:
        items: List[Dict[str, Any]] = []
        limit = int(cfg.get("rss_limit", 30) or 30)
        db = session_local()
        try:
            try:
                rows = db.execute(
                    text(
                        "SELECT title, permalink, summary, body, created_at "
                        "FROM agency_website_news "
                        "WHERE is_published = true OR is_published = 1 "
                        "ORDER BY id DESC LIMIT :lim"
                    ),
                    {"lim": limit},
                ).fetchall()
                for title, permalink, summary, body, created_at in rows:
                    desc = summary or re.sub(r"<[^>]+>", " ", str(body or ""))[:320]
                    items.append(
                        {
                            "title": title or "News",
                            "link": absolute_url(base_url, f"/news/{permalink}" if permalink else "/news"),
                            "description": desc,
                            "pub_date": created_at,
                            "category": "News",
                        }
                    )
            except Exception:
                db.rollback()
        finally:
            db.close()
        return items

    seo_handle = install_fastapi_seo_routes(
        app,
        platform_name="SAL Agency & Suite",
        platform_defaults=AGENCY_SEO_DEFAULTS,
        load_config=load_cfg,
        save_config=save_cfg,
        require_admin=require_admin,
        sitemap_provider=sitemap_provider,
        rss_provider=rss_provider,
    )

    _PUBLIC_PREFIXES = ("/sal-agency", "/sal-record", "/news", "/@", "/artist-links/")
    _TITLE_RE = re.compile(r"<title>(.*?)</title>", re.IGNORECASE | re.DOTALL)

    class _AgencySeoInjectMiddleware(BaseHTTPMiddleware):
        async def dispatch(self, request: Request, call_next):
            resp = await call_next(request)
            path = request.url.path or "/"
            if (
                request.method != "GET"
                or resp.status_code != 200
                or not (resp.headers.get("content-type", "").lower().startswith("text/html"))
                or not any(path.startswith(p) for p in _PUBLIC_PREFIXES)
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
            base = resolve_base_url(cfg, seo_handle["req_base"](request))
            m = _TITLE_RE.search(html_str)
            page_title = m.group(1).strip() if m else cfg.get("default_title", "SAL Agency")
            jsonld = [build_jsonld_website(cfg, base)]
            og_type = "website"
            if "/news/" in path:
                og_type = "article"
                jsonld.append(
                    build_jsonld_article(
                        headline=page_title,
                        url=absolute_url(base, path),
                        description=cfg.get("default_description", ""),
                        publisher_name=cfg.get("org_name", "SAL Unternehmensgruppe"),
                    )
                )
            elif path.startswith("/@"):
                og_type = "profile"
                jsonld.append(
                    build_jsonld_person(
                        name=page_title,
                        url=absolute_url(base, path),
                        description=cfg.get("default_description", ""),
                    )
                )
            head_snippet = build_seo_head_html(
                cfg,
                base,
                page_meta={"title": page_title, "path": path, "og_type": og_type},
                jsonld_items=jsonld,
                include_title_tag=False,
            )
            rel_html = render_related_links_html(cfg, base)
            patched = inject_into_html(html_str, head_snippet, rel_html)
            headers = dict(resp.headers)
            headers.pop("content-length", None)
            return Response(content=patched.encode("utf-8"), status_code=resp.status_code, headers=headers, media_type="text/html")

    app.add_middleware(_AgencySeoInjectMiddleware)
    return seo_handle
