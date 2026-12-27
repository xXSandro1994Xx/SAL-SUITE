"""SAL Music SEO & Growth Automation integration."""

from __future__ import annotations

import json
import os
from typing import Any, Callable, Dict, List

from fastapi import Request
from sqlalchemy import text

from app.modules.sal_seo_suite import (
    SEO_SETTING_KEY,
    absolute_url,
    build_jsonld_music_album,
    build_jsonld_music_recording,
    build_jsonld_person,
    build_jsonld_website,
    build_seo_head_html,
    install_fastapi_seo_routes,
    render_related_links_html,
    resolve_base_url,
)

MUSIC_SEO_DEFAULTS: Dict[str, Any] = {
    "site_name": "SAL Music",
    "default_title": "SAL Music – Songs, Alben, Songtexte & Releases",
    "default_description": "Streame und entdecke Songs, Alben, Künstler und Songtexte auf SAL Music.",
    "default_keywords": "SAL Music, Songs, Alben, Songtexte, Lyrics, Musik Streaming, Releases",
    "canonical_base_url": os.environ.get("SAL_MUSIC_PUBLIC_URL", "").strip().rstrip("/"),
    "og_badge_text": "SAL Music",
    "og_accent_color": "#0bb6fa",
    "og_bg_start": "#0b1120",
    "og_bg_end": "#0f2942",
    "hub_title": "SAL Music – Offizieller Musik-Hub",
    "hub_subtitle": "Alle Releases, Alben, Songtexte, Videos & Kanäle auf einen Blick.",
}


def _ensure_music_seo_table(db: Any) -> None:
    db.execute(
        text(
            "CREATE TABLE IF NOT EXISTS music_module_settings ("
            "key VARCHAR(120) PRIMARY KEY, value TEXT NOT NULL DEFAULT '')"
        )
    )


def install_music_seo(
    app: Any,
    session_local: Callable[[], Any],
    require_admin_fn: Callable[[Request, Any], Any],
    strip_lrc_fn: Callable[[Any], str],
) -> Dict[str, Any]:
    def load_cfg() -> Dict[str, Any]:
        db = session_local()
        try:
            _ensure_music_seo_table(db)
            row = db.execute(
                text("SELECT value FROM music_module_settings WHERE key = :k"),
                {"k": SEO_SETTING_KEY},
            ).fetchone()
            if row and row[0]:
                return json.loads(row[0])
        except Exception:
            pass
        finally:
            db.close()
        return {}

    def save_cfg(cfg: Dict[str, Any]) -> None:
        db = session_local()
        try:
            _ensure_music_seo_table(db)
            payload = json.dumps(cfg, ensure_ascii=False)
            existing = db.execute(
                text("SELECT 1 FROM music_module_settings WHERE key = :k"),
                {"k": SEO_SETTING_KEY},
            ).fetchone()
            if existing:
                db.execute(
                    text("UPDATE music_module_settings SET value = :v WHERE key = :k"),
                    {"k": SEO_SETTING_KEY, "v": payload},
                )
            else:
                db.execute(
                    text("INSERT INTO music_module_settings (key, value) VALUES (:k, :v)"),
                    {"k": SEO_SETTING_KEY, "v": payload},
                )
            db.commit()
        finally:
            db.close()

    def require_admin(request: Request):
        db = session_local()
        try:
            return require_admin_fn(request, db)
        finally:
            db.close()

    def sitemap_provider(base_url: str, cfg: Dict[str, Any]) -> List[Dict[str, Any]]:
        urls: List[Dict[str, Any]] = [
            {"loc": absolute_url(base_url, "/discover"), "changefreq": "daily", "priority": "0.9"},
            {"loc": absolute_url(base_url, "/artists"), "changefreq": "daily", "priority": "0.8"},
            {"loc": absolute_url(base_url, "/labels"), "changefreq": "weekly", "priority": "0.7"},
        ]
        db = session_local()
        try:
            try:
                rows = db.execute(
                    text(
                        "SELECT id, created_at FROM tracks "
                        "WHERE status = 'approved' ORDER BY id DESC LIMIT 2000"
                    )
                ).fetchall()
                for tid, created in rows:
                    urls.append(
                        {
                            "loc": absolute_url(base_url, f"/tracks/{tid}"),
                            "lastmod": created,
                            "changefreq": "weekly",
                            "priority": "0.8",
                        }
                    )
            except Exception:
                db.rollback()
            try:
                rows = db.execute(text("SELECT id, created_at FROM albums ORDER BY id DESC LIMIT 1000")).fetchall()
                for aid, created in rows:
                    urls.append(
                        {
                            "loc": absolute_url(base_url, f"/albums/{aid}"),
                            "lastmod": created,
                            "changefreq": "weekly",
                            "priority": "0.7",
                        }
                    )
            except Exception:
                db.rollback()
            try:
                rows = db.execute(text("SELECT id, handle FROM artists ORDER BY id DESC LIMIT 1000")).fetchall()
                for arid, handle in rows:
                    path = f"/@{handle}" if handle else f"/artists/{arid}"
                    urls.append({"loc": absolute_url(base_url, path), "changefreq": "weekly", "priority": "0.7"})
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
                        "SELECT t.id, t.title, t.genre, t.lyrics, t.created_at, a.name "
                        "FROM tracks t LEFT JOIN artists a ON a.id = t.artist_id "
                        "WHERE t.status = 'approved' ORDER BY t.id DESC LIMIT :lim"
                    ),
                    {"lim": limit},
                ).fetchall()
                for tid, title, genre, lyrics, created, artist_name in rows:
                    desc_parts = [p for p in [artist_name, genre] if p]
                    lyr_preview = strip_lrc_fn(lyrics)[:200] if lyrics else ""
                    if lyr_preview:
                        desc_parts.append(lyr_preview)
                    items.append(
                        {
                            "title": f"{artist_name} – {title}" if artist_name else (title or f"Track {tid}"),
                            "link": absolute_url(base_url, f"/tracks/{tid}"),
                            "description": " · ".join(desc_parts) or title or "",
                            "pub_date": created,
                            "category": genre or "Musik",
                            "enclosure_url": f"/tracks/{tid}/cover",
                            "enclosure_type": "image/webp",
                        }
                    )
            except Exception:
                db.rollback()
        finally:
            db.close()
        return items

    seo_handle = install_fastapi_seo_routes(
        app,
        platform_name="SAL Music",
        platform_defaults=MUSIC_SEO_DEFAULTS,
        load_config=load_cfg,
        save_config=save_cfg,
        require_admin=require_admin,
        sitemap_provider=sitemap_provider,
        rss_provider=rss_provider,
    )

    def build_page_seo(request: Request, template_name: str, context: Dict[str, Any]) -> Dict[str, str]:
        cfg = seo_handle["get_config"]()
        if not cfg.get("enabled", True):
            return {"seo_head_html": "", "seo_related_html": ""}
        base = resolve_base_url(cfg, seo_handle["req_base"](request))
        path = request.url.path or "/"
        jsonld: List[Dict[str, Any]] = [build_jsonld_website(cfg, base, "/search?q={search_term_string}")]
        meta: Dict[str, Any] = {"path": path, "og_type": "website"}

        if template_name == "track.html" and context.get("track") is not None:
            tr = context["track"]
            artist_name = getattr(getattr(tr, "artist", None), "name", "") or "Unbekannt"
            album_title = getattr(getattr(tr, "album", None), "title", "") or ""
            genre = getattr(tr, "genre", "") or ""
            plain_lyrics = strip_lrc_fn(getattr(tr, "lyrics", None) or getattr(tr, "lyrics_synced", None) or "")
            tr_desc = getattr(tr, "description", "") or ""
            desc_bits = [f"{tr.title} von {artist_name}"]
            if genre:
                desc_bits.append(f"Genre: {genre}")
            if album_title:
                desc_bits.append(f"Album: {album_title}")
            if tr_desc:
                desc_bits.append(tr_desc[:140])
            elif plain_lyrics:
                desc_bits.append("Mit Songtext: " + plain_lyrics[:120].replace("\n", " "))
            meta.update(
                {
                    "title": f"{tr.title} – {artist_name}",
                    "description": " · ".join(desc_bits)[:300],
                    "keywords": ", ".join([x for x in [tr.title, artist_name, genre, album_title, "Songtext", "Lyrics"] if x]),
                    "og_type": "music.song",
                    "badge": genre or "Song",
                }
            )
            if getattr(tr, "cover_filename", None) or getattr(tr, "source_cover_url", None):
                meta["og_image"] = f"/tracks/{tr.id}/og.jpg"
            jsonld.append(
                build_jsonld_music_recording(
                    name=tr.title,
                    url=absolute_url(base, path),
                    artist_name=artist_name,
                    album_name=album_title,
                    genre=genre,
                    duration_sec=getattr(tr, "duration_seconds", None),
                    lyrics_text=plain_lyrics,
                    description=tr_desc or meta["description"],
                    image_url=absolute_url(base, f"/tracks/{tr.id}/og.jpg") if meta.get("og_image") else "",
                    date_published=getattr(tr, "release_date", None) or getattr(tr, "created_at", None),
                )
            )
        elif template_name == "album.html" and context.get("album") is not None:
            alb = context["album"]
            artist_name = getattr(getattr(alb, "artist", None), "name", "") or "Unbekannt"
            meta.update(
                {
                    "title": f"{alb.title} – {artist_name}",
                    "description": f"Album {alb.title} von {artist_name} auf SAL Music anhören.",
                    "og_type": "music.album",
                    "og_image": f"/albums/{alb.id}/og.jpg",
                    "badge": "Album",
                }
            )
            tr_list = [
                {"name": t.title, "url": absolute_url(base, f"/tracks/{t.id}")}
                for t in (context.get("tracks") or [])
                if getattr(t, "title", None)
            ]
            jsonld.append(
                build_jsonld_music_album(
                    name=alb.title,
                    url=absolute_url(base, path),
                    artist_name=artist_name,
                    tracks=tr_list,
                    date_published=getattr(alb, "release_date", None) or getattr(alb, "created_at", None),
                    description=meta["description"],
                )
            )
        elif context.get("artist") is not None and template_name in ("artist.html", "artist_about.html", "artist_catalog.html"):
            art = context["artist"]
            bio = getattr(art, "bio", "") or f"Offizielle Künstler-Seite von {art.name} auf SAL Music."
            meta.update(
                {
                    "title": art.name,
                    "description": bio[:280],
                    "og_type": "profile",
                    "badge": "Artist",
                }
            )
            if getattr(art, "profile_image_filename", None):
                meta["og_image"] = f"/media/{art.profile_image_filename}"
            jsonld.append(
                build_jsonld_person(
                    name=art.name,
                    url=absolute_url(base, path),
                    description=bio[:500],
                    image_url=absolute_url(base, meta["og_image"]) if meta.get("og_image") else "",
                    job_title="Musiker / Artist",
                )
            )

        is_admin_tpl = template_name in ("admin.html", "login.html", "register.html")
        head_html = "" if is_admin_tpl else build_seo_head_html(cfg, base, page_meta=meta, jsonld_items=jsonld)
        rel_html = "" if is_admin_tpl else render_related_links_html(cfg, base)
        return {"seo_head_html": head_html, "seo_related_html": rel_html}

    seo_handle["build_page_seo"] = build_page_seo
    return seo_handle
