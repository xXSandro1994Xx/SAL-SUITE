"""SAL Social Link Preview & Inline Player v1.2.0 — Zuverlässige Video-Vorschau & Startseiten-Logo/-Beschreibung."""
import datetime as dt
import html
import io
import mimetypes
import os
import re
from pathlib import Path
from typing import Any, Dict, Optional, Tuple
from urllib.parse import quote, urlparse

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, Response

ASSET_DIR = Path(__file__).resolve().parent
DATA_DIR = Path(os.environ.get("SAL_VIDEO_DATA_DIR", "/data")).resolve()

FEATURE_META = {
    "id": "sal_social_preview",
    "name": "SAL Social Link Preview & Inline Player",
    "version": "1.2.0",
    "description": (
        "Erzeugt Open-Graph-, Twitter-Card- und oEmbed-Linkvorschauen für Videos (inkl. zuverlässiger "
        "Thumbnail-Erkennung, quadratischer 1:1-Vorschau & Inline-Player) sowie für die Startseite "
        "mit allgemeiner Beschreibung und Logo aus den Allgemeinen Einstellungen."
    ),
    "route_prefixes": (
        "/api/social-preview",
        "/social-preview/",
    ),
}

_THUMB_SUBDIRS = ("thumbnails", "thumbs", "images", "media", "uploads", "videos", "posters", "avatars", "")
_IMAGE_EXTS = (".jpg", ".jpeg", ".png", ".webp")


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
    if norm.startswith(("/api/", "/internal/", "/embed/", "/media/", "/social-preview/", "/admin")):
        return True
    return False


def _get_origin_from_scope(scope: Dict[str, Any]) -> str:
    headers = {k.lower(): v.decode("latin1", errors="ignore") for k, v in (scope.get("headers") or [])}
    proto = headers.get(b"x-forwarded-proto", "").split(",")[0].strip() or scope.get("scheme", "https")
    host = headers.get(b"x-forwarded-host", "").split(",")[0].strip() or headers.get(b"host", "").strip()
    if not host:
        server = scope.get("server")
        if server:
            host = f"{server[0]}:{server[1]}"
        else:
            host = "localhost"
    return f"{proto}://{host}"


def _is_public_and_released(vdict: Dict[str, Any]) -> bool:
    vis = str(vdict.get("visibility") or vdict.get("status") or "public").strip().lower()
    if vis in ("private", "privat", "draft", "entwurf", "hidden", "deleted"):
        return False
    if "is_private" in vdict and int(vdict.get("is_private") or 0) == 1:
        return False
    for col in ("scheduled_at", "publish_at", "release_at", "premiere_at"):
        val = vdict.get(col)
        if not val:
            continue
        s = str(val).strip().replace("Z", "+00:00")
        try:
            parsed = dt.datetime.fromisoformat(s)
            now = dt.datetime.now(parsed.tzinfo) if parsed.tzinfo else dt.datetime.now()
            if parsed > now:
                return False
        except Exception:
            pass
    return True


def _abs_url(origin: str, prefix: str, raw_url: str) -> str:
    u = (raw_url or "").strip()
    if not u:
        return ""
    if u.startswith(("http://", "https://")):
        return u
    if u.startswith("/"):
        return f"{origin}{u}"
    return f"{origin}{prefix}/{u.lstrip('/')}"


def _clean_text(text: str, max_len: int = 160) -> str:
    no_tags = re.sub(r"<[^>]+>", " ", text or "")
    unesc = html.unescape(no_tags)
    flat = re.sub(r"\s+", " ", unesc).strip()
    if len(flat) > max_len:
        return flat[: max_len - 1].rstrip() + "…"
    return flat


def _load_general_settings(db) -> Dict[str, str]:
    """Liest allgemeine Einstellungen (Titel, Beschreibung, Logo) flexibel aus video_settings."""
    settings: Dict[str, str] = {}
    try:
        rows = db.execute("SELECT key, value FROM video_settings").fetchall()
        for r in rows:
            k = str(r["key"] or "").strip().lower()
            v = str(r["value"] or "").strip()
            if k and v:
                settings[k] = v
    except Exception:
        pass

    def _pick(*keys: str) -> str:
        for k in keys:
            if settings.get(k):
                return settings[k]
        return ""

    site_name = _pick("site_name", "site_title", "platform_name", "app_name", "brand_name", "title") or "SAL Video"
    site_desc = _pick(
        "site_description",
        "general_description",
        "meta_description",
        "home_description",
        "description",
        "site_tagline",
        "tagline",
        "subtitle",
        "about",
    )
    site_logo = _pick(
        "site_logo",
        "logo_url",
        "logo_path",
        "logo",
        "brand_logo",
        "header_logo",
        "site_icon",
        "favicon",
    )
    return {
        "site_name": _clean_text(site_name, 80) or "SAL Video",
        "site_description": _clean_text(site_desc, 160),
        "site_logo": site_logo,
    }


def _resolve_local_file(raw_ref: str) -> Optional[Path]:
    u = (raw_ref or "").strip()
    if not u or u.startswith(("http://", "https://", "data:")):
        return None
    parsed_path = urlparse(u).path.strip()
    if not parsed_path:
        return None

    # 1. Direkter relativer Pfad unter DATA_DIR (z. B. "thumbnails/abc.jpg" oder "/data/thumbnails/abc.jpg")
    rel_clean = parsed_path.lstrip("/")
    for strip_prefix in ("data/", "SALVideos/", "media/", "static/"):
        if rel_clean.startswith(strip_prefix):
            rel_clean = rel_clean[len(strip_prefix):]
    if rel_clean:
        direct = (DATA_DIR / rel_clean).resolve()
        if (direct == DATA_DIR or DATA_DIR in direct.parents) and direct.is_file():
            return direct

    # 2. Dateiname in typischen Unterordnern von DATA_DIR suchen
    name = Path(parsed_path).name
    if not name:
        return None
    for sub in _THUMB_SUBDIRS:
        cand_dir = (DATA_DIR / sub).resolve() if sub else DATA_DIR
        cand = (cand_dir / name).resolve()
        if (cand_dir in cand.parents) and cand.is_file():
            return cand
    return None


def _find_video_thumb_path(vdict: Dict[str, Any], video_id: str) -> Optional[Path]:
    for col in ("thumbnail", "thumb", "thumbnail_path", "poster", "cover", "preview_image"):
        val = str(vdict.get(col) or "").strip()
        if val:
            found = _resolve_local_file(val)
            if found:
                return found

    # Fallback: Nach <video_id>.<ext> in typischen Thumbnail-Ordnern suchen
    for sub in ("thumbnails", "thumbs", "images", "posters", "videos", ""):
        cand_dir = (DATA_DIR / sub).resolve() if sub else DATA_DIR
        if not cand_dir.is_dir():
            continue
        for ext in _IMAGE_EXTS:
            cand = (cand_dir / f"{video_id}{ext}").resolve()
            if cand_dir in cand.parents and cand.is_file():
                return cand
    return None


def _find_video_thumb_raw_url(vdict: Dict[str, Any]) -> str:
    for col in ("thumbnail", "thumb", "thumbnail_path", "poster", "cover", "preview_image"):
        val = str(vdict.get(col) or "").strip()
        if val:
            return val
    return ""


def _extract_page_meta(html_text: str) -> Tuple[str, str, str, str]:
    """Extrahiert (title, description, image, logo) aus bestehendem HTML als Fallback."""
    m_title = re.search(r"<title[^>]*>(.*?)</title>", html_text, flags=re.IGNORECASE | re.DOTALL)
    title = _clean_text(m_title.group(1), 100) if m_title else "SAL Video"

    m_desc = re.search(
        r'<meta\s+[^>]*name=["\']description["\'][^>]*content=["\']([^"\']+)["\']',
        html_text,
        flags=re.IGNORECASE,
    )
    desc = _clean_text(m_desc.group(1), 155) if m_desc else ""
    if not desc:
        m_p = re.search(r"<main[^>]*>.*?<p[^>]*>(.*?)</p>", html_text, flags=re.IGNORECASE | re.DOTALL)
        if m_p:
            desc = _clean_text(m_p.group(1), 155)

    # Bestehendes og:image oder <video poster="..."> zuerst prüfen
    img = ""
    m_og = re.search(
        r'<meta\s+[^>]*property=["\']og:image["\'][^>]*content=["\']([^"\']+)["\']',
        html_text,
        flags=re.IGNORECASE,
    )
    if m_og:
        img = m_og.group(1).strip()
    if not img:
        m_poster = re.search(r'<video\s+[^>]*poster=["\']([^"\']+)["\']', html_text, flags=re.IGNORECASE)
        if m_poster:
            img = m_poster.group(1).strip()
    if not img:
        m_img = re.search(
            r'<img\s+[^>]*src=["\']([^"\']+(?:\.(?:jpg|jpeg|png|webp)|/thumb|/thumbnail|/avatar|/banner)[^"\']*)["\']',
            html_text,
            flags=re.IGNORECASE,
        )
        if m_img:
            img = m_img.group(1).strip()

    # Logo aus Header/Brand-Element oder Favicon als Fallback
    logo = ""
    m_logo = re.search(
        r'<img\s+[^>]*(?:class|id|alt)=["\'][^"\']*logo[^"\']*["\'][^>]*src=["\']([^"\']+)["\']',
        html_text,
        flags=re.IGNORECASE,
    )
    if not m_logo:
        m_logo = re.search(
            r'<img\s+[^>]*src=["\']([^"\']*logo[^"\']*)["\']',
            html_text,
            flags=re.IGNORECASE,
        )
    if m_logo:
        logo = m_logo.group(1).strip()
    elif not logo:
        m_ico = re.search(
            r'<link\s+[^>]*rel=["\'][^"\']*icon[^"\']*["\'][^>]*href=["\']([^"\']+)["\']',
            html_text,
            flags=re.IGNORECASE,
        )
        if m_ico:
            logo = m_ico.group(1).strip()

    return title, desc, img, logo


def _format_social_title(raw_title: str, channel_name: str = "", site_name: str = "SAL Video") -> str:
    t = _clean_text(raw_title, 90)
    c = _clean_text(channel_name, 50)
    brand = _clean_text(site_name, 40) or "SAL Video"
    t = re.sub(r"\s*[-·|]\s*SAL\s*Videos?\s*$", "", t, flags=re.IGNORECASE).strip()
    if c:
        return f"{t} · {c} - {brand}"
    if t and t.lower() != brand.lower():
        return f"{t} - {brand}"
    return brand


def _render_square_jpeg(fpath: Path, size: int = 1080) -> Optional[bytes]:
    try:
        from PIL import Image
        with Image.open(fpath) as im:
            im = im.convert("RGB")
            w, h = im.size
            side = min(w, h)
            left = (w - side) // 2
            top = (h - side) // 2
            sq = im.crop((left, top, left + side, top + side))
            sq = sq.resize((size, size), Image.Resampling.LANCZOS)
            buf = io.BytesIO()
            sq.save(buf, format="JPEG", quality=88, optimize=True)
            return buf.getvalue()
    except Exception:
        return None


def _build_meta_tags(
    origin: str,
    prefix: str,
    page_url: str,
    title: str,
    description: str,
    image_url: str,
    site_name: str = "SAL Video",
    video_id: Optional[str] = None,
    can_stream: bool = False,
    square_image: bool = True,
) -> str:
    esc = lambda s: html.escape(str(s or ""), quote=True)
    img_w = "1080" if square_image else "1280"
    img_h = "1080" if square_image else "720"

    lines = [
        "<!-- SAL Social Link Preview v1.2.0 -->",
        f'<meta property="og:site_name" content="{esc(site_name)}">',
        f'<meta property="og:url" content="{esc(page_url)}">',
        f'<meta property="og:title" content="{esc(title)}">',
        f'<meta property="og:description" content="{esc(description)}">',
    ]

    if image_url:
        lines.extend([
            f'<meta property="og:image" content="{esc(image_url)}">',
            f'<meta property="og:image:secure_url" content="{esc(image_url)}">',
            f'<meta property="og:image:width" content="{img_w}">',
            f'<meta property="og:image:height" content="{img_h}">',
        ])

    if video_id and can_stream:
        media_url = f"{origin}{prefix}/api/social-preview/media/{video_id}"
        player_url = f"{origin}{prefix}/social-preview/player/{video_id}"
        oembed_url = f"{origin}{prefix}/api/social-preview/oembed?url={quote(page_url, safe='')}&format=json"

        lines.extend([
            '<meta property="og:type" content="video.other">',
            f'<meta property="og:video" content="{esc(media_url)}">',
            f'<meta property="og:video:url" content="{esc(media_url)}">',
            f'<meta property="og:video:secure_url" content="{esc(media_url)}">',
            '<meta property="og:video:type" content="video/mp4">',
            '<meta property="og:video:width" content="1280">',
            '<meta property="og:video:height" content="720">',
            f'<meta property="og:video" content="{esc(player_url)}">',
            '<meta property="og:video:type" content="text/html">',
            '<meta property="og:video:width" content="1280">',
            '<meta property="og:video:height" content="720">',
            '<meta name="twitter:card" content="player">',
            f'<meta name="twitter:title" content="{esc(title)}">',
            f'<meta name="twitter:description" content="{esc(description)}">',
            f'<meta name="twitter:player" content="{esc(player_url)}">',
            '<meta name="twitter:player:width" content="1280">',
            '<meta name="twitter:player:height" content="720">',
            f'<meta name="twitter:player:stream" content="{esc(media_url)}">',
            '<meta name="twitter:player:stream:content_type" content="video/mp4">',
            f'<link rel="alternate" type="application/json+oembed" href="{esc(oembed_url)}" title="{esc(title)}">',
        ])
        if image_url:
            lines.append(f'<meta name="twitter:image" content="{esc(image_url)}">')
    else:
        lines.extend([
            '<meta property="og:type" content="website">',
            '<meta name="twitter:card" content="summary">',
            f'<meta name="twitter:title" content="{esc(title)}">',
            f'<meta name="twitter:description" content="{esc(description)}">',
        ])
        if image_url:
            lines.append(f'<meta name="twitter:image" content="{esc(image_url)}">')

    return "\n".join(lines) + "\n"


def _strip_existing_social_meta(html_text: str) -> str:
    html_text = re.sub(
        r'<meta\s+[^>]*(?:property=["\']og:[^"\']+["\']|name=["\']twitter:[^"\']+["\'])[^>]*>\s*',
        "",
        html_text,
        flags=re.IGNORECASE,
    )
    return html_text


def _inject_meta(html_text: str, meta_block: str) -> str:
    if "<!-- SAL Social Link Preview" in html_text:
        return html_text
    cleaned = _strip_existing_social_meta(html_text)
    if "</head>" in cleaned:
        return cleaned.replace("</head>", meta_block + "</head>", 1)
    if "<head>" in cleaned:
        return cleaned.replace("<head>", "<head>\n" + meta_block, 1)
    return meta_block + cleaned


def render_metadata(text, prefix, scope, database):
    req_path = scope.get('path', '/')
    norm = req_path
    if prefix and (norm == prefix or norm.startswith(prefix + "/")):
        norm = norm[len(prefix):] or "/"
    m_watch = re.fullmatch(r"/watch/([A-Za-z0-9_-]{8,64})", norm)
    watch_vid = m_watch.group(1) if m_watch else None
    is_home = norm in ("/", "/index", "/home")

    origin = _get_origin_from_scope(scope)
    page_url = f"{origin}{req_path}"
    raw_title, html_desc, html_img, html_logo = _extract_page_meta(text)

    with database() as db:
        gset = _load_general_settings(db)
        site_name = gset["site_name"]
        site_desc = gset["site_description"] or "Videos, Musik, Podcasts & Community auf SAL Video."
        site_logo_raw = gset["site_logo"] or html_logo
        site_logo_local = _resolve_local_file(site_logo_raw)
        site_logo_url = (
            f"{origin}{prefix}/api/social-preview/logo"
            if site_logo_local
            else _abs_url(origin, prefix, site_logo_raw)
        )

        channel_name = ""
        desc = html_desc or site_desc
        img_abs = _abs_url(origin, prefix, html_img) or site_logo_url
        can_stream = False
        square_img = True

        if is_home:
            # Startseite: Allgemeine Beschreibung & Logo aus den Allgemeinen Einstellungen
            final_title = site_name
            desc = site_desc
            img_abs = site_logo_url or img_abs
            square_img = True
        elif watch_vid:
            vrow = db.execute("SELECT * FROM videos WHERE id = ?", (watch_vid,)).fetchone()
            if vrow:
                vdict = dict(vrow)
                if vdict.get("title"):
                    raw_title = str(vdict["title"])
                if vdict.get("description"):
                    desc = _clean_text(str(vdict["description"]), 155)
                else:
                    desc = site_desc
                if vdict.get("channel_id"):
                    crow = db.execute("SELECT name FROM channels WHERE id = ?", (int(vdict["channel_id"]),)).fetchone()
                    if crow and crow["name"]:
                        channel_name = str(crow["name"])

                # Nur auf /api/social-preview/thumb verweisen, wenn die Datei lokal existiert!
                local_thumb = _find_video_thumb_path(vdict, watch_vid)
                if local_thumb:
                    img_abs = f"{origin}{prefix}/api/social-preview/thumb/{watch_vid}"
                else:
                    raw_thumb = _find_video_thumb_raw_url(vdict)
                    img_abs = (
                        _abs_url(origin, prefix, raw_thumb)
                        or _abs_url(origin, prefix, html_img)
                        or site_logo_url
                    )
                can_stream = _is_public_and_released(vdict)
            final_title = _format_social_title(raw_title, channel_name, site_name)
            if vrow and html_img.endswith(f"/api/videos/{watch_vid}/preview.jpg"):
                final_title = raw_title
                desc = " ".join((vdict.get("description") or f"{raw_title} auf SAL Videos ansehen.").split())
                if len(desc) > 160:
                    desc = desc[:157].rstrip() + "..."
                img_abs = f"{origin}{prefix}/api/videos/{watch_vid}/preview.jpg"
                can_stream = False
        else:
            final_title = _format_social_title(raw_title, "", site_name)

    meta_block = _build_meta_tags(
        origin=origin,
        prefix=prefix,
        page_url=page_url,
        title=final_title,
        description=desc,
        image_url=img_abs,
        site_name=site_name,
        video_id=watch_vid,
        can_stream=can_stream,
        square_image=square_img,
    )
    return _inject_meta(text, meta_block)


def install(app, database, current, page, prefix="/SALVideos"):
    router = APIRouter()



    @router.get("/api/social-preview/logo")
    def api_sp_logo():
        with database() as db:
            gset = _load_general_settings(db)
        fpath = _resolve_local_file(gset.get("site_logo", ""))
        if not fpath:
            raise HTTPException(404, "Logo nicht gefunden.")
        if fpath.suffix.lower() in _IMAGE_EXTS:
            sq = _render_square_jpeg(fpath, 1080)
            if sq:
                return Response(content=sq, media_type="image/jpeg", headers={"Cache-Control": "public, max-age=86400"})
        mime, _ = mimetypes.guess_type(str(fpath))
        return FileResponse(str(fpath), media_type=mime or "image/png", headers={"Cache-Control": "public, max-age=86400"})

    @router.get("/api/social-preview/thumb/{video_id}")
    def api_sp_square_thumb(video_id: str):
        if not re.fullmatch(r"[A-Za-z0-9_-]{8,64}", video_id):
            raise HTTPException(404)
        with database() as db:
            vrow = db.execute("SELECT * FROM videos WHERE id = ?", (video_id,)).fetchone()
        if not vrow:
            raise HTTPException(404)
        fpath = _find_video_thumb_path(dict(vrow), video_id)
        if not fpath:
            raise HTTPException(404)

        sq = _render_square_jpeg(fpath, 1080)
        if sq:
            return Response(
                content=sq,
                media_type="image/jpeg",
                headers={"Cache-Control": "public, max-age=86400"},
            )
        mime, _ = mimetypes.guess_type(str(fpath))
        return FileResponse(str(fpath), media_type=mime or "image/jpeg", headers={"Cache-Control": "public, max-age=86400"})

    @router.get("/api/social-preview/media/{video_id}")
    def api_sp_media(video_id: str):
        if not re.fullmatch(r"[A-Za-z0-9_-]{8,64}", video_id):
            raise HTTPException(404)
        with database() as db:
            vrow = db.execute("SELECT * FROM videos WHERE id = ?", (video_id,)).fetchone()
        if not vrow:
            raise HTTPException(404)
        vdict = dict(vrow)
        if not _is_public_and_released(vdict):
            raise HTTPException(403, "Video ist privat oder noch nicht veröffentlicht.")
        fname = str(vdict.get("filename") or "")
        vdir = (DATA_DIR / "videos").resolve()
        fpath = (vdir / fname).resolve()
        if not fname or vdir not in fpath.parents or not fpath.is_file():
            raise HTTPException(404, "Videodatei nicht gefunden.")
        mime, _ = mimetypes.guess_type(str(fpath))
        return FileResponse(str(fpath), media_type=mime or "video/mp4")

    @router.get("/social-preview/player/{video_id}")
    def sp_embed_player(video_id: str, request: Request):
        if not re.fullmatch(r"[A-Za-z0-9_-]{8,64}", video_id):
            raise HTTPException(404)
        with database() as db:
            vrow = db.execute("SELECT * FROM videos WHERE id = ?", (video_id,)).fetchone()
        if not vrow:
            raise HTTPException(404)
        vdict = dict(vrow)
        if not _is_public_and_released(vdict):
            raise HTTPException(403, "Video ist privat oder noch nicht veröffentlicht.")

        origin = f"{request.headers.get('x-forwarded-proto', request.url.scheme)}://{request.headers.get('x-forwarded-host', request.url.netloc)}"
        media_url = f"{origin}{prefix}/api/social-preview/media/{video_id}"
        local_thumb = _find_video_thumb_path(vdict, video_id)
        poster = (
            f"{origin}{prefix}/api/social-preview/thumb/{video_id}"
            if local_thumb
            else _abs_url(origin, prefix, _find_video_thumb_raw_url(vdict))
        )
        title = html.escape(str(vdict.get("title") or "SAL Video"))
        poster_attr = f' poster="{html.escape(poster, quote=True)}"' if poster else ""

        doc = f"""<!doctype html>
<html lang="de">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width,initial-scale=1">
  <title>{title}</title>
  <style>
    html,body{{margin:0;padding:0;width:100%;height:100%;background:#000;overflow:hidden;display:flex;align-items:center;justify-content:center}}
    video{{width:100%;height:100%;object-fit:contain;background:#000}}
  </style>
</head>
<body>
  <video controls playsinline preload="metadata"{poster_attr} src="{html.escape(media_url, quote=True)}"></video>
</body>
</html>"""
        return HTMLResponse(
            content=doc,
            headers={
                "Content-Security-Policy": "frame-ancestors *",
                "Cache-Control": "public, max-age=300",
            },
        )

    @router.get("/api/social-preview/oembed")
    def api_sp_oembed(request: Request, url: str = "", format: str = "json"):
        if format.lower() != "json":
            raise HTTPException(501, "Nur JSON-Format unterstützt.")
        parsed = urlparse(url)
        m = re.search(r"/watch/([A-Za-z0-9_-]{8,64})", parsed.path or "")
        if not m:
            raise HTTPException(404, "Kein gültiger Video-Link.")
        vid = m.group(1)
        with database() as db:
            gset = _load_general_settings(db)
            vrow = db.execute("SELECT * FROM videos WHERE id = ?", (vid,)).fetchone()
            if not vrow:
                raise HTTPException(404)
            vdict = dict(vrow)
            if not _is_public_and_released(vdict):
                raise HTTPException(403, "Video ist privat oder noch nicht veröffentlicht.")
            author = gset["site_name"]
            if vdict.get("channel_id"):
                crow = db.execute("SELECT name FROM channels WHERE id = ?", (int(vdict["channel_id"]),)).fetchone()
                if crow and crow["name"]:
                    author = str(crow["name"])

        origin = f"{request.headers.get('x-forwarded-proto', request.url.scheme)}://{request.headers.get('x-forwarded-host', request.url.netloc)}"
        player_url = f"{origin}{prefix}/social-preview/player/{vid}"
        local_thumb = _find_video_thumb_path(vdict, vid)
        thumb_url = (
            f"{origin}{prefix}/api/social-preview/thumb/{vid}"
            if local_thumb
            else _abs_url(origin, prefix, _find_video_thumb_raw_url(vdict))
        )
        title = _format_social_title(str(vdict.get("title") or "SAL Video"), author, gset["site_name"])
        iframe = (
            f'<iframe src="{html.escape(player_url, quote=True)}" width="1280" height="720" '
            f'frameborder="0" allow="autoplay; fullscreen; picture-in-picture" allowfullscreen></iframe>'
        )
        return JSONResponse(
            {
                "version": "1.0",
                "type": "video",
                "provider_name": gset["site_name"],
                "provider_url": origin,
                "title": title,
                "author_name": author,
                "width": 1280,
                "height": 720,
                "thumbnail_url": thumb_url,
                "thumbnail_width": 1080,
                "thumbnail_height": 1080,
                "html": iframe,
            },
            headers={"Cache-Control": "public, max-age=300"},
        )

    app.include_router(router)
