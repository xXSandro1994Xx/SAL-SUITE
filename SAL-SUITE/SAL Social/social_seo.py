"""SAL Social (Flask) SEO & Growth Automation integration."""

from __future__ import annotations

import json
import os
import re
from typing import Any, Callable, Dict, List

from flask import request
from sqlalchemy import text

from sal_seo_suite import (
    SEO_HEAD_MARKER,
    SEO_SETTING_KEY,
    absolute_url,
    build_jsonld_person,
    build_jsonld_social_post,
    build_jsonld_website,
    build_seo_head_html,
    inject_into_html,
    install_flask_seo_routes,
    render_related_links_html,
    resolve_base_url,
)

SOCIAL_SEO_DEFAULTS: Dict[str, Any] = {
    "site_name": "SAL Social",
    "default_title": "SAL Social – Community, Beiträge, Fanpages & Forum",
    "default_description": "Vernetze dich auf SAL Social mit Künstlern, Fanpages, Forum-Beiträgen, Gruppen und Livestreams.",
    "default_keywords": "SAL Social, Community, Fanpages, Forum, Gruppen, Beiträge, Livestream",
    "canonical_base_url": os.environ.get("SAL_SOCIAL_PUBLIC_URL", "").strip().rstrip("/"),
    "og_badge_text": "SAL Social",
    "og_accent_color": "#10b981",
    "og_bg_start": "#06161d",
    "og_bg_end": "#0f2e2b",
    "hub_title": "SAL Social – Offizieller Community-Hub",
    "hub_subtitle": "Community, Musik, Videos, News & alle offiziellen SAL Kanäle.",
}


def install_social_seo(
    app: Any,
    db: Any,
    setting_model: Any,
    current_user_fn: Callable[[], Any],
) -> Dict[str, Any]:
    def load_cfg() -> Dict[str, Any]:
        try:
            row = setting_model.query.filter_by(key=SEO_SETTING_KEY).first()
            if row and row.value:
                return json.loads(row.value)
        except Exception:
            pass
        return {}

    def save_cfg(cfg: Dict[str, Any]) -> None:
        payload = json.dumps(cfg, ensure_ascii=False)
        row = setting_model.query.filter_by(key=SEO_SETTING_KEY).first()
        if row:
            row.value = payload
        else:
            db.session.add(setting_model(key=SEO_SETTING_KEY, value=payload))
        db.session.commit()

    def is_admin() -> bool:
        u = current_user_fn()
        return bool(u and getattr(u, "is_admin", False))

    def sitemap_provider(base_url: str, cfg: Dict[str, Any]) -> List[Dict[str, Any]]:
        urls: List[Dict[str, Any]] = [
            {"loc": absolute_url(base_url, "/willkommen"), "changefreq": "weekly", "priority": "0.9"},
            {"loc": absolute_url(base_url, "/entdecken"), "changefreq": "daily", "priority": "0.8"},
            {"loc": absolute_url(base_url, "/seiten"), "changefreq": "daily", "priority": "0.8"},
            {"loc": absolute_url(base_url, "/forum"), "changefreq": "daily", "priority": "0.8"},
            {"loc": absolute_url(base_url, "/gruppen"), "changefreq": "daily", "priority": "0.7"},
        ]
        try:
            rows = db.session.execute(
                text("SELECT nickname FROM users WHERE nickname IS NOT NULL AND nickname != '' ORDER BY id DESC LIMIT 1000")
            ).fetchall()
            for (nick,) in rows:
                urls.append({"loc": absolute_url(base_url, f"/@{nick}"), "changefreq": "weekly", "priority": "0.7"})
        except Exception:
            db.session.rollback()
        try:
            rows = db.session.execute(
                text("SELECT id, created_at FROM posts WHERE visibility = 'public' ORDER BY id DESC LIMIT 1500")
            ).fetchall()
            for pid, created in rows:
                urls.append(
                    {
                        "loc": absolute_url(base_url, f"/post/{pid}"),
                        "lastmod": created,
                        "changefreq": "weekly",
                        "priority": "0.7",
                    }
                )
        except Exception:
            db.session.rollback()
        try:
            rows = db.session.execute(
                text("SELECT id, created_at FROM forum_topics ORDER BY id DESC LIMIT 500")
            ).fetchall()
            for tid, created in rows:
                urls.append(
                    {
                        "loc": absolute_url(base_url, f"/forum/{tid}"),
                        "lastmod": created,
                        "changefreq": "weekly",
                        "priority": "0.7",
                    }
                )
        except Exception:
            db.session.rollback()
        return urls

    def rss_provider(base_url: str, cfg: Dict[str, Any]) -> List[Dict[str, Any]]:
        items: List[Dict[str, Any]] = []
        limit = int(cfg.get("rss_limit", 30) or 30)
        try:
            rows = db.session.execute(
                text(
                    "SELECT p.id, p.content, p.created_at, u.display_name, u.nickname "
                    "FROM posts p LEFT JOIN users u ON u.id = p.user_id "
                    "WHERE p.visibility = 'public' ORDER BY p.id DESC LIMIT :lim"
                ),
                {"lim": limit},
            ).fetchall()
            for pid, content, created, dname, nick in rows:
                author = dname or nick or "SAL Social"
                txt = re.sub(r"<[^>]+>", " ", str(content or "")).strip()
                items.append(
                    {
                        "title": f"{author}: {txt[:90]}" if txt else f"Beitrag #{pid} von {author}",
                        "link": absolute_url(base_url, f"/post/{pid}"),
                        "description": txt[:400] or f"Beitrag von {author}",
                        "pub_date": created,
                        "category": "Beitrag",
                    }
                )
        except Exception:
            db.session.rollback()
        return items

    seo_handle = install_flask_seo_routes(
        app,
        platform_name="SAL Social",
        platform_defaults=SOCIAL_SEO_DEFAULTS,
        load_config=load_cfg,
        save_config=save_cfg,
        is_admin_fn=is_admin,
        sitemap_provider=sitemap_provider,
        rss_provider=rss_provider,
    )

    _SKIP_PREFIXES = ("/admin", "/api/", "/internal/", "/login", "/register", "/moderation", "/inbox", "/hub")
    _TITLE_RE = re.compile(r"<title>(.*?)</title>", re.IGNORECASE | re.DOTALL)

    @app.after_request
    def _social_seo_after_request(response):
        path = request.path or "/"
        if (
            request.method != "GET"
            or response.status_code != 200
            or not (response.mimetype or "").startswith("text/html")
            or any(path.startswith(p) for p in _SKIP_PREFIXES)
        ):
            return response
        cfg = seo_handle["get_config"]()
        if not cfg.get("enabled", True):
            return response
        try:
            html_str = response.get_data(as_text=True)
        except Exception:
            return response
        if SEO_HEAD_MARKER in html_str:
            return response
        base = resolve_base_url(cfg, seo_handle["req_base"]())
        m = _TITLE_RE.search(html_str)
        page_title = m.group(1).strip() if m else cfg.get("default_title", "SAL Social")
        jsonld = [build_jsonld_website(cfg, base, "/entdecken?q={search_term_string}")]
        og_type = "website"
        if path.startswith("/@"):
            og_type = "profile"
            jsonld.append(build_jsonld_person(name=page_title, url=absolute_url(base, path)))
        elif path.startswith("/post/"):
            og_type = "article"
            jsonld.append(
                build_jsonld_social_post(
                    headline=page_title,
                    text=cfg.get("default_description", ""),
                    url=absolute_url(base, path),
                )
            )
        head_snippet = build_seo_head_html(
            cfg,
            base,
            page_meta={"title": page_title, "path": path, "og_type": og_type},
            jsonld_items=jsonld,
        )
        rel_html = render_related_links_html(cfg, base)
        response.set_data(inject_into_html(html_str, head_snippet, rel_html))
        return response

    return seo_handle
