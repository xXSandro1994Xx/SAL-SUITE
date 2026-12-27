"""SAL Agency Plugin: Künstler News & Blog Pro v1.1.0 — WordPress-Editor, Private Cloud (.KuenstlerWebsite), Social Meta & WXR-Bild-Import."""
import html
import mimetypes
import os
import re
import secrets
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime
from pathlib import Path
from typing import List, Optional, Tuple

from fastapi import APIRouter, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse
from sqlalchemy import text

PLUGIN_NAME = "Künstler News & Blog Pro (WordPress-Style)"
PLUGIN_VERSION = "1.5.4"
PLUGIN_DESCRIPTION = (
    "Eigenes News- & Blog-System pro Künstler mit interaktivem WordPress-Editor (anklickbare Menüleiste + "
    "Visuell/Quellcode-Umschalter), Private-Cloud-Upload (.KuenstlerWebsite), Kategorien (AJAX), "
    "SEO & Social-Media-Meta-Tags (Facebook/X) sowie WordPress-XML-Import inkl. automatischem Bild-Download."
)
PLUGIN_NAV = None
PLUGIN_ADMIN = None
PLUGIN_META = {
    "id": "artist_news_pro",
    "name": PLUGIN_NAME,
    "version": PLUGIN_VERSION,
    "author": "SAL Agency",
    "description": PLUGIN_DESCRIPTION,
    "nav_tab": None,
    "admin_sec": None,
    "route_prefixes": ("/api/artist-news-pro", "/agency/artist-news-pro"),
}

UPLOADS_ROOT = Path(os.getenv("SAL_UPLOADS_DIR", "/app/uploads")).resolve()
FALLBACK_UPLOAD_DIR = UPLOADS_ROOT / "artist_news_pro"
HIDDEN_CLOUD_FOLDER = ".KuenstlerWebsite"
ALLOWED_IMG_EXTS = {".jpg", ".jpeg", ".png", ".webp", ".gif"}
MAX_IMG_BYTES = 10 * 1024 * 1024

router = APIRouter()


def _safe_rollback(db) -> None:
    try:
        db.rollback()
    except Exception:
        pass


def _slugify(value: str) -> str:
    s = (value or "").strip().lower()
    for a, b in (("ä", "ae"), ("ö", "oe"), ("ü", "ue"), ("ß", "ss")):
        s = s.replace(a, b)
    s = re.sub(r"[^a-z0-9]+", "-", s).strip("-")
    return s[:120] or f"beitrag-{secrets.token_hex(3)}"


def _fmt_dt(val) -> str:
    if hasattr(val, "strftime"):
        return val.strftime("%d.%m.%Y %H:%M")
    return str(val or "")


def ensure_news_tables(db) -> None:
    db.execute(text("""
        CREATE TABLE IF NOT EXISTS agency_newspro_settings (
            artist_id INTEGER PRIMARY KEY,
            enabled BOOLEAN NOT NULL DEFAULT FALSE,
            blog_title VARCHAR(140) NOT NULL DEFAULT 'News & Blog',
            intro_text TEXT NOT NULL DEFAULT 'Aktuelle Neuigkeiten, Hintergründe und Artikel.',
            updated_at TIMESTAMP DEFAULT NOW()
        );
    """))
    db.execute(text("""
        CREATE TABLE IF NOT EXISTS agency_newspro_categories (
            id SERIAL PRIMARY KEY,
            artist_id INTEGER NOT NULL,
            name VARCHAR(100) NOT NULL,
            slug VARCHAR(120) NOT NULL,
            is_default BOOLEAN NOT NULL DEFAULT FALSE,
            created_at TIMESTAMP DEFAULT NOW(),
            UNIQUE (artist_id, name)
        );
    """))
    db.execute(text("""
        CREATE TABLE IF NOT EXISTS agency_newspro_posts (
            id SERIAL PRIMARY KEY,
            artist_id INTEGER NOT NULL,
            category_id INTEGER NULL,
            category_name VARCHAR(100) NOT NULL DEFAULT 'Allgemein',
            title VARCHAR(240) NOT NULL,
            slug VARCHAR(160) NOT NULL,
            legacy_path VARCHAR(300) NOT NULL DEFAULT '',
            excerpt TEXT NOT NULL DEFAULT '',
            content_html TEXT NOT NULL DEFAULT '',
            featured_image VARCHAR(300) NOT NULL DEFAULT '',
            seo_title VARCHAR(200) NOT NULL DEFAULT '',
            seo_description VARCHAR(320) NOT NULL DEFAULT '',
            seo_keywords VARCHAR(240) NOT NULL DEFAULT '',
            social_title VARCHAR(200) NOT NULL DEFAULT '',
            social_description VARCHAR(320) NOT NULL DEFAULT '',
            social_image VARCHAR(300) NOT NULL DEFAULT '',
            status VARCHAR(20) NOT NULL DEFAULT 'published',
            published_at TIMESTAMP DEFAULT NOW(),
            created_at TIMESTAMP DEFAULT NOW(),
            updated_at TIMESTAMP DEFAULT NOW(),
            UNIQUE (artist_id, slug)
        );
    """))
    db.execute(text("""
        CREATE TABLE IF NOT EXISTS agency_newspro_comments (
            id SERIAL PRIMARY KEY,
            post_id INTEGER NOT NULL REFERENCES agency_newspro_posts(id) ON DELETE CASCADE,
            artist_id INTEGER NOT NULL,
            author_name VARCHAR(100) NOT NULL,
            is_artist BOOLEAN NOT NULL DEFAULT FALSE,
            body TEXT NOT NULL,
            created_at TIMESTAMP DEFAULT NOW()
        );
    """))
    for sql_mig in (
        "ALTER TABLE agency_newspro_posts ADD COLUMN IF NOT EXISTS social_title VARCHAR(200) NOT NULL DEFAULT '';",
        "ALTER TABLE agency_newspro_posts ADD COLUMN IF NOT EXISTS social_description VARCHAR(320) NOT NULL DEFAULT '';",
        "ALTER TABLE agency_newspro_posts ADD COLUMN IF NOT EXISTS social_image VARCHAR(300) NOT NULL DEFAULT '';",
        "ALTER TABLE agency_newspro_categories ADD COLUMN IF NOT EXISTS show_in_filter BOOLEAN NOT NULL DEFAULT TRUE;",
    ):
        try:
            db.execute(text(sql_mig))
        except Exception:
            _safe_rollback(db)
    db.commit()


def _ensure_private_cloud_folder(db, owner_id: int) -> Optional[int]:
    """Erstellt oder findet den versteckten Ordner '.KuenstlerWebsite' in der Privaten Cloud des Benutzers."""
    try:
        row = db.execute(
            text(
                "SELECT id FROM agency_personal_cloud_items "
                "WHERE owner_id = :oid AND parent_id IS NULL AND name = :name AND is_folder = 1 "
                "ORDER BY id ASC LIMIT 1"
            ),
            {"oid": int(owner_id), "name": HIDDEN_CLOUD_FOLDER},
        ).fetchone()
        if row:
            return int(row[0])
        res = db.execute(
            text(
                "INSERT INTO agency_personal_cloud_items (owner_id, parent_id, name, is_folder, storage_key, size) "
                "VALUES (:oid, NULL, :name, 1, '', 0) RETURNING id"
            ),
            {"oid": int(owner_id), "name": HIDDEN_CLOUD_FOLDER},
        ).fetchone()
        db.commit()
        return int(res[0]) if res else None
    except Exception:
        _safe_rollback(db)
        return None


def _save_image_to_private_cloud(db, owner_id: int, orig_filename: str, raw_bytes: bytes) -> str:
    """Speichert ein Bild in der Privaten Cloud unter '.KuenstlerWebsite' und gibt die öffentliche Medien-URL zurück."""
    ext = Path(orig_filename or "bild.jpg").suffix.lower()
    if ext not in ALLOWED_IMG_EXTS:
        ext = ".jpg"
    clean_base = re.sub(r"[^A-Za-z0-9._-]+", "_", Path(orig_filename or f"bild{ext}").name).strip("_")
    if not clean_base.lower().endswith(ext):
        clean_base = f"{Path(clean_base).stem or 'bild'}{ext}"
    clean_base = clean_base[:180]

    folder_id = _ensure_private_cloud_folder(db, owner_id)
    if folder_id is not None:
        try:
            storage_key = secrets.token_hex(32)
            cloud_dir = (UPLOADS_ROOT / "private-cloud" / str(int(owner_id))).resolve()
            cloud_dir.mkdir(parents=True, exist_ok=True)
            (cloud_dir / storage_key).write_bytes(raw_bytes)
            db.execute(
                text(
                    "INSERT INTO agency_personal_cloud_items (owner_id, parent_id, name, is_folder, storage_key, size) "
                    "VALUES (:oid, :pid, :name, 0, :skey, :sz)"
                ),
                {
                    "oid": int(owner_id),
                    "pid": int(folder_id),
                    "name": clean_base,
                    "skey": storage_key,
                    "sz": len(raw_bytes),
                },
            )
            db.commit()
            return f"/api/artist-news-pro/cloud-media/{int(owner_id)}/{storage_key}"
        except Exception:
            _safe_rollback(db)

    # Fallback auf lokalen Upload-Ordner
    FALLBACK_UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
    fname = f"news_{int(owner_id)}_{secrets.token_hex(8)}{ext}"
    (FALLBACK_UPLOAD_DIR / fname).write_bytes(raw_bytes)
    return f"/api/artist-news-pro/media/{fname}"


def _download_external_image_to_cloud(db, owner_id: int, img_url: str) -> Optional[str]:
    """Lädt ein Bild von einer externen URL (z. B. altes WordPress) herunter und speichert es in .KuenstlerWebsite."""
    u = (img_url or "").strip()
    if not u.startswith(("http://", "https://")):
        return None
    try:
        req = urllib.request.Request(u, headers={"User-Agent": "SAL-Agency-WP-Importer/1.1"})
        with urllib.request.urlopen(req, timeout=8) as resp:
            ctype = (resp.headers.get("Content-Type") or "").lower()
            raw = resp.read(MAX_IMG_BYTES + 1)
            if not raw or len(raw) > MAX_IMG_BYTES:
                return None
            url_name = Path(urllib.parse.urlparse(u).path).name or "wp_image.jpg"
            ext = Path(url_name).suffix.lower()
            if ext not in ALLOWED_IMG_EXTS:
                if "png" in ctype:
                    ext = ".png"
                elif "webp" in ctype:
                    ext = ".webp"
                elif "gif" in ctype:
                    ext = ".gif"
                else:
                    ext = ".jpg"
                url_name = f"{Path(url_name).stem or 'wp_image'}{ext}"
            return _save_image_to_private_cloud(db, owner_id, url_name, raw)
    except Exception:
        return None


def _ensure_default_category(db, artist_id: int) -> int:
    ensure_news_tables(db)
    row = db.execute(
        text("SELECT id FROM agency_newspro_categories WHERE artist_id = :aid AND lower(name) = 'allgemein' LIMIT 1"),
        {"aid": artist_id},
    ).fetchone()
    if row:
        return int(row[0])
    db.execute(
        text(
            "INSERT INTO agency_newspro_categories (artist_id, name, slug, is_default) "
            "VALUES (:aid, 'Allgemein', 'allgemein', TRUE) ON CONFLICT (artist_id, name) DO NOTHING"
        ),
        {"aid": artist_id},
    )
    db.commit()
    row2 = db.execute(
        text("SELECT id FROM agency_newspro_categories WHERE artist_id = :aid AND lower(name) = 'allgemein' LIMIT 1"),
        {"aid": artist_id},
    ).fetchone()
    return int(row2[0]) if row2 else 0


def _get_settings(db, artist_id: int) -> dict:
    ensure_news_tables(db)
    _ensure_default_category(db, artist_id)
    row = db.execute(
        text("SELECT enabled, blog_title, intro_text FROM agency_newspro_settings WHERE artist_id = :aid"),
        {"aid": artist_id},
    ).fetchone()
    if not row:
        return {
            "enabled": False,
            "blog_title": "News & Blog",
            "intro_text": "Aktuelle Neuigkeiten, Hintergründe und Artikel.",
        }
    return {
        "enabled": bool(row[0]),
        "blog_title": str(row[1] or "News & Blog"),
        "intro_text": str(row[2] or ""),
    }


def _get_categories(db, artist_id: int) -> List[dict]:
    _ensure_default_category(db, artist_id)
    rows = db.execute(
        text(
            "SELECT id, name, slug, is_default, COALESCE(show_in_filter, TRUE) FROM agency_newspro_categories "
            "WHERE artist_id = :aid ORDER BY is_default DESC, lower(name) ASC"
        ),
        {"aid": artist_id},
    ).fetchall()
    return [
        {
            "id": int(r[0]),
            "name": html.unescape(str(r[1])),
            "raw_name": str(r[1]),
            "slug": str(r[2]),
            "is_default": bool(r[3]),
            "show_in_filter": bool(r[4]),
        }
        for r in rows
    ]


def _user_can_manage_artist(db, user, artist_id: int) -> bool:
    if not user:
        return False
    if getattr(user, "role", "") == "admin":
        return True
    try:
        row = db.execute(
            text("SELECT 1 FROM agency_artist_managers WHERE user_id = :uid AND artist_id = :aid LIMIT 1"),
            {"uid": int(user.id), "aid": int(artist_id)},
        ).fetchone()
        return bool(row)
    except Exception:
        _safe_rollback(db)
        return False


def _get_artist_by_id(db, artist_id: int) -> Optional[dict]:
    try:
        row = db.execute(
            text(
                "SELECT a.id, a.name, w.slug, w.published, w.primary_domain "
                "FROM agency_artists a "
                "LEFT JOIN agency_artist_websites w ON w.artist_id = a.id "
                "WHERE a.id = :aid LIMIT 1"
            ),
            {"aid": int(artist_id)},
        ).fetchone()
        if not row:
            return None
        return {
            "id": int(row[0]),
            "name": str(row[1] or f"Künstler #{row[0]}"),
            "slug": str(row[2] or ""),
            "published": bool(row[3]),
            "primary_domain": str(row[4] or ""),
        }
    except Exception:
        _safe_rollback(db)
        return None


def _get_artist_by_slug(db, slug: str) -> Optional[dict]:
    try:
        row = db.execute(
            text(
                "SELECT a.id, a.name, w.slug, w.published, w.primary_domain "
                "FROM agency_artist_websites w "
                "JOIN agency_artists a ON a.id = w.artist_id "
                "WHERE lower(w.slug) = lower(:slug) AND w.published = TRUE LIMIT 1"
            ),
            {"slug": slug.strip()},
        ).fetchone()
        if not row:
            return None
        return {
            "id": int(row[0]),
            "name": str(row[1] or ""),
            "slug": str(row[2] or ""),
            "published": bool(row[3]),
            "primary_domain": str(row[4] or ""),
        }
    except Exception:
        _safe_rollback(db)
        return None


def _public_root(request: Request, slug: str, primary_domain: str = "") -> str:
    if request.scope.get("sal_custom_domain"):
        return ""
    req_host = (request.headers.get("x-forwarded-host") or request.headers.get("host") or "").split(",")[0].split(":")[0].strip().lower()
    pdom = (primary_domain or "").strip().lower()
    if pdom and req_host == pdom:
        return ""
    # Wenn der ursprüngliche Pfad nicht mit /@ begann (z. B. Nginx-Proxy auf Custom-Domain), kein /@slug voranstellen
    raw_uri = (request.headers.get("x-original-uri") or request.headers.get("x-forwarded-uri") or "").strip()
    if raw_uri and not raw_uri.startswith("/@"):
        return ""
    return f"/@{slug}"


def _featured_img_url(featured_image: str) -> str:
    val = (featured_image or "").strip()
    if not val:
        return ""
    if val.startswith(("http://", "https://", "/")):
        return val
    return f"/api/artist-news-pro/media/{urllib.parse.quote(val)}"




def _extract_youtube_id(url: str) -> str:
    u = (url or "").strip()
    patterns = (
        r"(?:youtube\.com/watch\?(?:[^#]*&)?v=)([A-Za-z0-9_-]{11})",
        r"(?:youtu\.be/)([A-Za-z0-9_-]{11})",
        r"(?:youtube\.com/(?:shorts|embed|live)/)([A-Za-z0-9_-]{11})",
        r"(?:youtube-nocookie\.com/embed/)([A-Za-z0-9_-]{11})",
    )
    for pat in patterns:
        m = re.search(pat, u, flags=re.IGNORECASE)
        if m:
            return m.group(1)
    return ""


def _extract_vimeo_id(url: str) -> str:
    m = re.search(r"vimeo\.com/(?:video/)?(\d{6,12})", (url or "").strip(), flags=re.IGNORECASE)
    return m.group(1) if m else ""


def _build_sal_video_embed_url(url: str) -> str:
    """Erkennt SAL Videos Links (z. B. https://example.local/watch/<id> oder /SALVideos/watch/<id>)."""
    u = html.unescape((url or "").strip())
    # 1. Mit /SALVideos/watch/<id> oder /SALVideos/embed/<id>
    m_pref = re.search(r"^(https?://[^/\s]+)?(/SALVideos)/(?:watch|embed)/([a-f0-9]{32})\b", u, flags=re.IGNORECASE)
    if m_pref:
        origin = (m_pref.group(1) or "").rstrip("/")
        vid = m_pref.group(3).lower()
        return f"{origin}/SALVideos/embed/{vid}?interactive=1"

    # 2. Custom-Domain wie https://example.local/watch/<id> oder /watch/<32-hex-id>
    m_std = re.search(r"^(https?://[^/\s]+)?/(?:watch|embed)/([a-f0-9]{32})\b", u, flags=re.IGNORECASE)
    if m_std:
        origin = (m_std.group(1) or "").rstrip("/")
        vid = m_std.group(2).lower()
        if origin:
            return f"{origin}/embed/{vid}?interactive=1"
        return f"/SALVideos/embed/{vid}?interactive=1"

    return ""


def _render_embed_html(raw_url: str) -> Optional[str]:
    """Wandelt YouTube-, Vimeo-, SAL-Videos- oder direkte Video-URLs in einen responsiven Player um."""
    u = html.unescape(re.sub(r"<[^>]+>", "", raw_url or "")).strip()
    if not u:
        return None

    # 1. SAL Videos
    sal_embed = _build_sal_video_embed_url(u)
    if sal_embed:
        return (
            '<div class="np-embed-box">'
            f'<iframe src="{html.escape(sal_embed, quote=True)}" loading="lazy" '
            'allow="autoplay; fullscreen; picture-in-picture" allowfullscreen '
            'title="SAL Video Player"></iframe>'
            '</div>'
        )

    # 2. YouTube
    yt_id = _extract_youtube_id(u)
    if yt_id:
        yt_src = f"https://www.youtube-nocookie.com/embed/{yt_id}"
        return (
            '<div class="np-embed-box">'
            f'<iframe src="{html.escape(yt_src, quote=True)}" loading="lazy" '
            'allow="accelerometer; autoplay; clipboard-write; encrypted-media; gyroscope; picture-in-picture; web-share" '
            'referrerpolicy="strict-origin-when-cross-origin" allowfullscreen '
            'title="YouTube Video"></iframe>'
            '</div>'
        )

    # 3. Vimeo
    vm_id = _extract_vimeo_id(u)
    if vm_id:
        vm_src = f"https://player.vimeo.com/video/{vm_id}"
        return (
            '<div class="np-embed-box">'
            f'<iframe src="{html.escape(vm_src, quote=True)}" loading="lazy" '
            'allow="autoplay; fullscreen; picture-in-picture" allowfullscreen '
            'title="Vimeo Video"></iframe>'
            '</div>'
        )

    # 4. Direkte MP4 / WebM Datei
    if re.search(r"\.(?:mp4|webm)(?:[?#].*)?$", u, flags=re.IGNORECASE):
        return (
            '<div class="np-embed-box">'
            f'<video controls playsinline preload="metadata" src="{html.escape(u, quote=True)}"></video>'
            '</div>'
        )

    return None


def _wpautop(raw_html: str) -> str:
    """Konvertiert doppelte Zeilenumbrüche (wie bei WordPress-Exporten) in <p>-Absätze und einzelne in <br>."""
    txt = str(raw_html or "").replace("\r\n", "\n").replace("\r", "\n").strip()
    if not txt:
        return ""
    if re.search(r"<(?:p|div)\b", txt, flags=re.IGNORECASE):
        return txt
    blocks = re.split(r"\n{2,}", txt)
    out = []
    block_tags = re.compile(r"^\s*<(?:h[1-6]|ul|ol|li|blockquote|table|hr|figure|pre|iframe|section|article|div)\b", re.IGNORECASE)
    for blk in blocks:
        b = blk.strip()
        if not b:
            continue
        if block_tags.match(b):
            out.append(b)
        else:
            out.append("<p>" + b.replace("\n", "<br>\n") + "</p>")
    return "\n".join(out)


def _render_post_content_with_embeds(content_html: str) -> str:
    """Verarbeitet [embed]...[/embed]-Shortcodes sowie automatische SAL-Videos- & YouTube-Embeds."""
    text_out = _wpautop(str(content_html or ""))
    if not text_out:
        return ""

    # 0. WordPress [caption id="..." align="alignleft|alignright|aligncenter" width="..."]<img ...> Text[/caption]
    def _repl_caption(m):
        attrs = m.group(1) or ""
        inner = (m.group(2) or "").strip()
        m_align = re.search(r'align=["\']?(alignleft|alignright|aligncenter|alignnone)["\']?', attrs, flags=re.IGNORECASE)
        align_cls = m_align.group(1).lower() if m_align else "alignnone"
        m_width = re.search(r'width=["\']?(\d{2,4})["\']?', attrs, flags=re.IGNORECASE)
        w_style = f' style="max-width:{int(m_width.group(1))}px"' if m_width else ""

        # Bild (optional in <a>...</a> gewrappt) vom Bildunterschrift-Text trennen
        m_media = re.search(r'(<a\s+[^>]*>\s*<img\s+[^>]+>\s*</a>|<img\s+[^>]+>)', inner, flags=re.IGNORECASE | re.DOTALL)
        if m_media:
            media_html = m_media.group(1)
            caption_txt = (inner[:m_media.start()] + inner[m_media.end():]).strip()
            cap_html = f'<figcaption>{caption_txt}</figcaption>' if caption_txt else ""
            return f'<figure class="np-caption np-{align_cls}"{w_style}>{media_html}{cap_html}</figure>'
        return f'<figure class="np-caption np-{align_cls}"{w_style}>{inner}</figure>'

    text_out = re.sub(
        r"(?:<p[^>]*>\s*)?\[caption([^\]]*)\](.*?)\[/caption\](?:\s*</p>)?",
        _repl_caption,
        text_out,
        flags=re.IGNORECASE | re.DOTALL,
    )

    # 1. WordPress [embed]...[/embed] (optional mit Attributen und optional in <p>...</p> gewrappt)
    def _repl_shortcode(m):
        inner = (m.group(1) or "").strip()
        # Falls im Editor ein <a href="..."> daraus wurde, zuerst href ziehen
        m_href = re.search(r'href=["\']([^"\']+)["\']', inner, flags=re.IGNORECASE)
        candidate = m_href.group(1) if m_href else inner
        rendered = _render_embed_html(candidate)
        return rendered if rendered else m.group(0)

    text_out = re.sub(
        r"(?:<p[^>]*>\s*)?\[embed(?:\s+[^\]]*)?\](.*?)\[/embed\](?:\s*</p>)?",
        _repl_shortcode,
        text_out,
        flags=re.IGNORECASE | re.DOTALL,
    )

    # 2. Alleinstehende SAL-Videos-Links (auch als <a href="..."> oder Klartext) automatisch als Player einbinden
    # 2a. <p><a href="...watch/<32hex>">...</a></p> oder einzelnes <a> auf SAL-Videos-Watch-URL
    def _repl_sal_anchor(m):
        url = m.group(1)
        rendered = _render_embed_html(url)
        return rendered if rendered else m.group(0)

    text_out = re.sub(
        r'(?:<p[^>]*>\s*)?<a\s+[^>]*href=["\']((?:https?://[^"\']+)?(?:/SALVideos)?/watch/[a-f0-9]{32}[^"\']*)["\'][^>]*>.*?</a>(?:\s*</p>)?',
        _repl_sal_anchor,
        text_out,
        flags=re.IGNORECASE | re.DOTALL,
    )

    # 2b. Alleinstehende Klartext-URLs für SAL Videos (nicht innerhalb von HTML-Attributen wie src="..." / href="...")
    def _repl_sal_plain(m):
        url = m.group(1)
        rendered = _render_embed_html(url)
        return rendered if rendered else m.group(0)

    text_out = re.sub(
        r'(?<![="\'])(https?://[^\s<>"\']+(?:/SALVideos)?/watch/[a-f0-9]{32}[^\s<>"\']*)',
        _repl_sal_plain,
        text_out,
        flags=re.IGNORECASE,
    )

    # 3. Alleinstehende YouTube-Links in einem eigenen Absatz <p>https://www.youtube.com/watch?v=...</p> (WordPress oEmbed-Verhalten)
    def _repl_standalone_yt(m):
        inner = m.group(1).strip()
        m_href = re.search(r'^<a\s+[^>]*href=["\']([^"\']+)["\'][^>]*>.*</a>$', inner, flags=re.IGNORECASE | re.DOTALL)
        candidate = m_href.group(1) if m_href else inner
        if _extract_youtube_id(candidate) or _extract_vimeo_id(candidate):
            rendered = _render_embed_html(candidate)
            if rendered:
                return rendered
        return m.group(0)

    text_out = re.sub(
        r"<p[^>]*>\s*((?:<a\s+[^>]*>)?https?://(?:www\.)?(?:youtube\.com|youtu\.be|vimeo\.com)/[^\s<]+(?:</a>)?)\s*</p>",
        _repl_standalone_yt,
        text_out,
        flags=re.IGNORECASE,
    )

    return text_out


def _render_website_sidebar(artist: dict, enabled: bool) -> str:
    aid = artist["id"]
    path = f"/agency/artists/{aid}/website"
    site_open = f"https://{artist['primary_domain']}" if artist.get("primary_domain") else (f"/@{artist['slug']}" if artist.get("slug") else "")
    pub_link = (
        f'<hr style="border:0;border-top:1px solid #334155;margin:8px 0">'
        f'<a href="{html.escape(site_open, quote=True)}" target="_blank" rel="noopener noreferrer">Website öffnen ↗</a>'
        if site_open and artist.get("published") else ""
    )
    return f"""
    <nav class="admin-subnav" aria-label="Website und Shop verwalten">
        <a href="/agency/artists/{aid}/releases" style="background:#1e3a8a;color:#fff;font-weight:700;margin-bottom:8px">← Zurück zur Künstlerverwaltung</a>
        <div class="admin-menu-title">Website verwalten</div>
        <a href="{path}">Website &amp; Kontakt</a>
        <a href="{path}/mail">Mail-Server</a>
        <a href="{path}/module">Module</a>
        <a href="{path}/menue">Menü verwalten</a>
        <a href="{path}/seiten/startseite">Startseite</a>
        <a href="{path}/seiten/geschichte">Meine Geschichte</a>
        <a href="{path}/seiten/musik">Musik</a>
        <a href="{path}/seiten/videos">Videos</a>
        <a href="{path}/fotos">Fotos / Galerie</a>
        <a href="/agency/website-news?artist_id={aid}">Website-News</a>
        <a href="{path}/blog" class="active" aria-current="page">News &amp; Blog Pro</a>
        <hr style="border:0;border-top:1px solid #334155;margin:8px 0">
        <div class="admin-menu-title">Künstler-Shop</div>
        <a href="/agency/artists/{aid}/shop">Shop-Einstellungen</a>
        <a href="/agency/artists/{aid}/shop?section=products">Artikel</a>
        <a href="/agency/artists/{aid}/shop?section=categories">Kategorien</a>
        <a href="/agency/artists/{aid}/shop?section=orders">Bestellungen</a>
        {pub_link}
    </nav>
    """


WP_EDITOR_CSS = """
<style>
.wp-ed-shell{border:1px solid #cbd5e1;border-radius:8px;overflow:visible;background:#fff;margin-top:6px}
.wp-ed-menubar{display:flex;justify-content:space-between;align-items:center;gap:8px;padding:4px 8px;background:#f8fafc;border-bottom:1px solid #e2e8f0;font-size:12px;color:#334155;flex-wrap:wrap;border-radius:8px 8px 0 0}
.wp-ed-menus{display:flex;gap:2px;flex-wrap:wrap}
.wp-menu-wrap{position:relative}
.wp-menu-btn{background:transparent !important;color:#334155 !important;border:1px solid transparent !important;border-radius:4px !important;padding:4px 8px !important;font-size:12px !important;font-weight:600 !important;cursor:pointer}
.wp-menu-btn:hover,.wp-menu-wrap.is-open .wp-menu-btn{background:#e2e8f0 !important;color:#0f172a !important}
.wp-menu-drop{display:none;position:absolute;left:0;top:100%;min-width:190px;background:#fff;border:1px solid #cbd5e1;border-radius:8px;box-shadow:0 12px 28px rgba(15,23,42,.18);padding:4px;z-index:200}
.wp-menu-wrap.is-open .wp-menu-drop{display:flex;flex-direction:column;gap:2px}
.wp-menu-item{background:transparent !important;color:#0f172a !important;border:none !important;border-radius:5px !important;padding:6px 10px !important;font-size:12px !important;font-weight:500 !important;text-align:left;cursor:pointer;justify-content:flex-start !important;width:100%}
.wp-menu-item:hover{background:#eff6ff !important;color:#1d4ed8 !important}
.wp-mode-tabs{display:inline-flex;border:1px solid #cbd5e1;border-radius:6px;overflow:hidden}
.wp-mode-tab{background:#fff !important;color:#475569 !important;border:none !important;border-radius:0 !important;padding:4px 10px !important;font-size:11.5px !important;font-weight:700 !important;cursor:pointer}
.wp-mode-tab.is-active{background:#2563eb !important;color:#fff !important}
.wp-ed-toolbar{display:flex;flex-wrap:wrap;gap:4px;padding:6px 8px;background:#f1f5f9;border-bottom:1px solid #cbd5e1;align-items:center}
.wp-ed-toolbar select{padding:4px 6px;font-size:12px;border:1px solid #cbd5e1;border-radius:4px;background:#fff;color:#0f172a;margin:0}
.wp-ed-btn{background:#fff !important;color:#0f172a !important;border:1px solid #cbd5e1 !important;border-radius:4px !important;padding:4px 8px !important;font-size:12px !important;font-weight:700 !important;cursor:pointer;min-width:28px;justify-content:center}
.wp-ed-btn:hover{background:#e2e8f0 !important;border-color:#94a3b8 !important}
.wp-ed-sep{width:1px;height:20px;background:#cbd5e1;margin:0 3px}
.wp-ed-canvas{min-height:320px;max-height:620px;overflow-y:auto;padding:16px 18px;font-family:Arial,sans-serif;font-size:16px;line-height:1.65;color:#0f172a;outline:none;white-space:pre-wrap}
.wp-ed-canvas p,.wp-ed-canvas div{margin:0 0 12px;min-height:1.2em}
.wp-ed-canvas p:last-child,.wp-ed-canvas div:last-child{margin-bottom:0}
.wp-ed-canvas img{max-width:100%;height:auto;border-radius:8px}
.wp-ed-canvas blockquote{border-left:4px solid #2563eb;margin:10px 0;padding:6px 14px;background:#f8fafc;color:#334155}
.wp-ed-canvas table{width:100%;border-collapse:collapse;margin:10px 0}
.wp-ed-canvas td,.wp-ed-canvas th{border:1px solid #cbd5e1;padding:6px 10px}
.wp-ed-html{width:100%;min-height:320px;border:0;padding:14px;font-family:ui-monospace,Consolas,monospace;font-size:13px;background:#0f172a;color:#e2e8f0;display:none}
.wp-ed-footer{display:flex;justify-content:space-between;align-items:center;padding:6px 12px;background:#f8fafc;border-top:1px solid #e2e8f0;font-size:11.5px;color:#64748b;border-radius:0 0 8px 8px}
</style>
"""


def _render_backpanel(artist: dict, db, edit_post_id: int = 0, msg: str = "") -> str:
    aid = artist["id"]
    aname = artist["name"]
    settings = _get_settings(db, aid)
    categories = _get_categories(db, aid)

    posts = db.execute(
        text(
            "SELECT id, category_name, title, slug, status, featured_image, published_at, legacy_path "
            "FROM agency_newspro_posts WHERE artist_id = :aid ORDER BY published_at DESC, id DESC LIMIT 150"
        ),
        {"aid": aid},
    ).fetchall()

    recent_comments = db.execute(
        text(
            "SELECT c.id, p.title, c.author_name, c.body, c.created_at "
            "FROM agency_newspro_comments c "
            "JOIN agency_newspro_posts p ON p.id = c.post_id "
            "WHERE c.artist_id = :aid ORDER BY c.id DESC LIMIT 40"
        ),
        {"aid": aid},
    ).fetchall()
    comment_rows = "".join(
        f"""<tr>
            <td><strong>{html.escape(str(c[2]))}</strong></td>
            <td>{html.escape(str(c[1]))}</td>
            <td style="white-space:pre-wrap;font-size:12.5px;">{html.escape(str(c[3]))}</td>
            <td style="font-size:12px;color:#64748b;">{_fmt_dt(c[4])}</td>
            <td>
                <form method="post" action="/agency/artists/{aid}/website/blog/comment-delete" style="margin:0;" onsubmit="return confirm('Kommentar wirklich löschen?');">
                    <input type="hidden" name="comment_id" value="{int(c[0])}">
                    <button type="submit" class="btn-danger" style="padding:4px 8px;font-size:11.5px;">🗑</button>
                </form>
            </td>
        </tr>"""
        for c in recent_comments
    )

    edit_post = None
    if edit_post_id:
        row = db.execute(
            text(
                "SELECT id, category_id, title, slug, excerpt, content_html, featured_image, "
                "seo_title, seo_description, seo_keywords, social_title, social_description, social_image, status, published_at "
                "FROM agency_newspro_posts WHERE id = :pid AND artist_id = :aid LIMIT 1"
            ),
            {"pid": int(edit_post_id), "aid": aid},
        ).fetchone()
        if row:
            edit_post = {
                "id": int(row[0]),
                "category_id": int(row[1] or 0),
                "title": str(row[2] or ""),
                "slug": str(row[3] or ""),
                "excerpt": str(row[4] or ""),
                "content_html": str(row[5] or ""),
                "featured_image": str(row[6] or ""),
                "seo_title": str(row[7] or ""),
                "seo_description": str(row[8] or ""),
                "seo_keywords": str(row[9] or ""),
                "social_title": str(row[10] or ""),
                "social_description": str(row[11] or ""),
                "social_image": str(row[12] or ""),
                "status": str(row[13] or "published"),
                "published_at": row[14],
            }

    cur_cat_id = edit_post["category_id"] if edit_post else 0
    cat_opts = "".join(
        f'<option value="{c["id"]}" {"selected" if (c["id"] == cur_cat_id or (not cur_cat_id and c["is_default"])) else ""}>{html.escape(c["name"])}</option>'
        for c in categories
    )

    public_origin = (
        f"https://{artist['primary_domain']}"
        if artist.get("primary_domain")
        else (f"/@{artist['slug']}" if artist.get("slug") else "")
    )
    public_base = f"{public_origin}/news/" if public_origin else ""
    public_btn = (
        f'<a href="{html.escape(public_base, quote=True)}" target="_blank" rel="noopener" class="btn btn-secondary" style="padding:6px 12px;font-size:12px;">🌐 News auf Website öffnen ↗</a>'
        if public_base else ""
    )
    status_badge = (
        '<span class="badge bg-green">🟢 Auf Website aktiv</span>'
        if settings["enabled"]
        else '<span class="badge bg-slate">⚪ Aktuell deaktiviert</span>'
    )
    alert_html = f'<div class="alert">✅ {html.escape(msg)}</div>' if msg else ""

    pub_dt_val = ""
    if edit_post and edit_post["published_at"] and hasattr(edit_post["published_at"], "strftime"):
        pub_dt_val = edit_post["published_at"].strftime("%Y-%m-%dT%H:%M")

    post_rows = ""
    for p in posts:
        pid, pcat, ptitle, pslug, pstatus, pimg, pdate, plegacy = p
        st_b = '<span class="badge bg-green">Veröffentlicht</span>' if pstatus == "published" else '<span class="badge bg-amber">Entwurf</span>'
        view_u = f"{public_origin}/{urllib.parse.quote(str(pslug))}/" if public_origin else ""
        view_a = f'<a href="{html.escape(view_u, quote=True)}" target="_blank" class="btn btn-secondary" style="padding:4px 8px;font-size:11.5px;">Ansehen ↗</a>' if view_u else ""
        thumb = f'<img src="{html.escape(_featured_img_url(str(pimg)), quote=True)}" alt="" style="width:52px;height:36px;object-fit:cover;border-radius:4px;">' if pimg else '—'
        post_rows += f"""
        <tr>
            <td>{thumb}</td>
            <td>
                <strong>{html.escape(str(ptitle))}</strong><br>
                <small style="color:#64748b;">Permalink: <code>/{html.escape(str(pslug))}/</code>{f' · WP-Alt: <code>{html.escape(str(plegacy))}</code>' if plegacy else ''}</small>
            </td>
            <td><span class="badge bg-cyan">{html.escape(html.unescape(str(pcat)))}</span></td>
            <td>{st_b}</td>
            <td style="font-size:12px;color:#64748b;">{_fmt_dt(pdate)}</td>
            <td style="white-space:nowrap;">
                <a href="/agency/artists/{aid}/website/blog?edit_id={pid}" class="btn btn-cyan" style="padding:4px 8px;font-size:11.5px;">✏️ Bearbeiten</a>
                {view_a}
                <form method="post" action="/agency/artists/{aid}/website/blog/delete" style="display:inline;margin:0;" onsubmit="return confirm('Beitrag wirklich löschen?');">
                    <input type="hidden" name="post_id" value="{pid}">
                    <button type="submit" class="btn-danger" style="padding:4px 8px;font-size:11.5px;">🗑</button>
                </form>
            </td>
        </tr>"""

    cur_img_preview = ""
    if edit_post and edit_post["featured_image"]:
        cur_img_preview = f'<div style="margin-top:6px;"><img src="{html.escape(_featured_img_url(edit_post["featured_image"]), quote=True)}" alt="" style="max-height:80px;border-radius:6px;border:1px solid #cbd5e1;"></div>'

    cur_soc_preview = ""
    if edit_post and edit_post["social_image"]:
        cur_soc_preview = f'<div style="margin-top:6px;"><img src="{html.escape(_featured_img_url(edit_post["social_image"]), quote=True)}" alt="" style="max-height:70px;border-radius:6px;border:1px solid #cbd5e1;"></div>'

    sidebar = _render_website_sidebar(artist, settings["enabled"])
    return f"""
    {WP_EDITOR_CSS}
    {alert_html}
    <div class="admin-workspace">
        {sidebar}
        <div>
            <div class="card">
                <div style="display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:12px;margin-bottom:14px;">
                    <div>
                        <h2 style="margin:0;">📰 News &amp; Blog Pro · {html.escape(aname)}</h2>
                        <div style="margin-top:6px;display:flex;gap:8px;align-items:center;flex-wrap:wrap;">
                            {status_badge}
                            {public_btn}
                        </div>
                    </div>
                    <div style="display:flex;gap:8px;flex-wrap:wrap;">
                        <button type="button" class="btn-cyan" id="np-open-cats-btn">🏷️ Kategorien (AJAX)</button>
                        <button type="button" class="btn-purple" id="np-open-import-btn">📥 WordPress-Import (XML)</button>
                    </div>
                </div>

                <details style="margin-bottom:16px;background:#f8fafc;border:1px solid #cbd5e1;border-radius:10px;padding:10px 14px;">
                    <summary style="cursor:pointer;font-weight:700;font-size:13px;">⚙️ Blog-Einstellungen &amp; Modul-Status</summary>
                    <form method="post" action="/agency/artists/{aid}/website/blog/settings" style="display:flex;flex-direction:column;gap:10px;margin-top:10px;">
                        <label style="display:inline-flex;align-items:center;gap:8px;font-weight:700;cursor:pointer;">
                            <input type="checkbox" name="enabled" value="1" {"checked" if settings["enabled"] else ""} style="width:auto;">
                            News &amp; Blog Pro auf der Künstler-Website aktivieren
                        </label>
                        <div style="display:grid;grid-template-columns:1fr 2fr;gap:10px;">
                            <label style="font-size:12px;font-weight:700;">Titel / Menüname:
                                <input name="blog_title" value="{html.escape(settings['blog_title'], quote=True)}" style="width:100%;margin-top:4px;">
                            </label>
                            <label style="font-size:12px;font-weight:700;">Einleitungstext:
                                <input name="intro_text" value="{html.escape(settings['intro_text'], quote=True)}" style="width:100%;margin-top:4px;">
                            </label>
                        </div>
                        <div><button type="submit" class="btn-success">💾 Einstellungen speichern</button></div>
                    </form>
                </details>

                <div style="background:#f8fafc;border:1px solid #cbd5e1;border-radius:12px;padding:16px;margin-bottom:20px;">
                    <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:10px;">
                        <h3 style="margin:0;">{"✏️ Beitrag bearbeiten (#" + str(edit_post["id"]) + ")" if edit_post else "➕ Neuen Beitrag schreiben"}</h3>
                        {f'<a href="/agency/artists/{aid}/website/blog" class="btn btn-secondary" style="padding:5px 10px;font-size:12px;">+ Neuen Beitrag beginnen</a>' if edit_post else ''}
                    </div>

                    <form method="post" action="/agency/artists/{aid}/website/blog/save" enctype="multipart/form-data" id="np-post-form" style="display:flex;flex-direction:column;gap:12px;margin:0;">
                        <input type="hidden" name="post_id" value="{edit_post['id'] if edit_post else 0}">
                        <div style="display:grid;grid-template-columns:2fr 1fr 1fr;gap:10px;">
                            <label style="font-size:12px;font-weight:700;">Beitrags-Titel *
                                <input name="title" id="np-title-inp" value="{html.escape(edit_post['title'] if edit_post else '', quote=True)}" required maxlength="240" placeholder="Titel des Artikels …" style="width:100%;margin-top:4px;">
                            </label>
                            <label style="font-size:12px;font-weight:700;">Kategorie
                                <select name="category_id" data-np-cat-select style="width:100%;margin-top:4px;">{cat_opts}</select>
                            </label>
                            <label style="font-size:12px;font-weight:700;">Status
                                <select name="status" style="width:100%;margin-top:4px;">
                                    <option value="published" {"selected" if (not edit_post or edit_post["status"] == "published") else ""}>🟢 Veröffentlicht</option>
                                    <option value="draft" {"selected" if (edit_post and edit_post["status"] == "draft") else ""}>📝 Entwurf</option>
                                </select>
                            </label>
                        </div>

                        <div style="display:grid;grid-template-columns:1.4fr 1fr 1fr;gap:10px;align-items:start;">
                            <label style="font-size:12px;font-weight:700;">Permalink / URL-Slug
                                <input name="slug" id="np-slug-inp" value="{html.escape(edit_post['slug'] if edit_post else '', quote=True)}" maxlength="160" placeholder="wird-automatisch-erzeugt" style="width:100%;margin-top:4px;font-family:monospace;">
                            </label>
                            <label style="font-size:12px;font-weight:700;">Beitragsbild (→ Private Cloud <code>.KuenstlerWebsite</code>)
                                <input type="file" name="featured_image_file" accept="image/*" style="width:100%;margin-top:4px;background:#fff;">
                                {cur_img_preview}
                            </label>
                            <label style="font-size:12px;font-weight:700;">Veröffentlichungsdatum
                                <input type="datetime-local" name="published_at" value="{html.escape(pub_dt_val, quote=True)}" style="width:100%;margin-top:4px;">
                            </label>
                        </div>

                        <div>
                            <label style="font-size:12px;font-weight:700;">Inhalt (WordPress-Style Editor)</label>
                            <input type="file" id="wp-inline-img-upload" accept="image/*" style="display:none;">
                            <div class="wp-ed-shell">
                                <div class="wp-ed-menubar">
                                    <div class="wp-ed-menus">
                                        <div class="wp-menu-wrap">
                                            <button type="button" class="wp-menu-btn">Datei ▾</button>
                                            <div class="wp-menu-drop">
                                                <button type="button" class="wp-menu-item" data-wp-action="clear_doc">📄 Neues Dokument (leeren)</button>
                                                <button type="button" class="wp-menu-item" data-wp-action="save_form">💾 Beitrag speichern</button>
                                            </div>
                                        </div>
                                        <div class="wp-menu-wrap">
                                            <button type="button" class="wp-menu-btn">Bearbeiten ▾</button>
                                            <div class="wp-menu-drop">
                                                <button type="button" class="wp-menu-item" data-wp-cmd="undo">↶ Rückgängig</button>
                                                <button type="button" class="wp-menu-item" data-wp-cmd="redo">↷ Wiederholen</button>
                                                <button type="button" class="wp-menu-item" data-wp-cmd="selectAll">⬜ Alles markieren</button>
                                            </div>
                                        </div>
                                        <div class="wp-menu-wrap">
                                            <button type="button" class="wp-menu-btn">Anzeigen ▾</button>
                                            <div class="wp-menu-drop">
                                                <button type="button" class="wp-menu-item" data-wp-mode="visual">📝 Visuelle Ansicht</button>
                                                <button type="button" class="wp-menu-item" data-wp-mode="html">&lt;/&gt; HTML-Quellcode</button>
                                            </div>
                                        </div>
                                        <div class="wp-menu-wrap">
                                            <button type="button" class="wp-menu-btn">Einfügen ▾</button>
                                            <div class="wp-menu-drop">
                                                <button type="button" class="wp-menu-item" data-wp-action="upload_image">☁️ Bild hochladen (.KuenstlerWebsite)</button>
                                                <button type="button" class="wp-menu-item" data-wp-action="image">🖼️ Bild per URL einfügen</button>
                                                <button type="button" class="wp-menu-item" data-wp-action="link">🔗 Link einfügen</button>
                                                <button type="button" class="wp-menu-item" data-wp-action="embed_video">🎬 Video einbetten (YouTube / SAL Videos)</button>
                                                <button type="button" class="wp-menu-item" data-wp-cmd="insertHorizontalRule">— Trennlinie</button>
                                                <button type="button" class="wp-menu-item" data-wp-action="toc">📑 Inhaltsverzeichnis (TOC)</button>
                                            </div>
                                        </div>
                                        <div class="wp-menu-wrap">
                                            <button type="button" class="wp-menu-btn">Format ▾</button>
                                            <div class="wp-menu-drop">
                                                <button type="button" class="wp-menu-item" data-wp-cmd="bold"><b>Fett</b></button>
                                                <button type="button" class="wp-menu-item" data-wp-cmd="italic"><i>Kursiv</i></button>
                                                <button type="button" class="wp-menu-item" data-wp-cmd="underline"><u>Unterstrichen</u></button>
                                                <button type="button" class="wp-menu-item" data-wp-block-btn="h2">Überschrift 2</button>
                                                <button type="button" class="wp-menu-item" data-wp-block-btn="h3">Überschrift 3</button>
                                                <button type="button" class="wp-menu-item" data-wp-block-btn="blockquote">❝ Zitat</button>
                                                <button type="button" class="wp-menu-item" data-wp-cmd="removeFormat">🧹 Formatierung entfernen</button>
                                            </div>
                                        </div>
                                        <div class="wp-menu-wrap">
                                            <button type="button" class="wp-menu-btn">Werkzeuge ▾</button>
                                            <div class="wp-menu-drop">
                                                <button type="button" class="wp-menu-item" data-wp-mode="html">&lt;/&gt; Quellcode bearbeiten</button>
                                                <button type="button" class="wp-menu-item" data-wp-action="wordcount">📊 Wortanzahl anzeigen</button>
                                            </div>
                                        </div>
                                        <div class="wp-menu-wrap">
                                            <button type="button" class="wp-menu-btn">Tabelle ▾</button>
                                            <div class="wp-menu-drop">
                                                <button type="button" class="wp-menu-item" data-wp-action="table">▦ Neue Tabelle (2×2)</button>
                                            </div>
                                        </div>
                                    </div>
                                    <div class="wp-mode-tabs">
                                        <button type="button" class="wp-mode-tab is-active" data-wp-mode="visual">📝 Visuell</button>
                                        <button type="button" class="wp-mode-tab" data-wp-mode="html">&lt;/&gt; Quellcode</button>
                                    </div>
                                </div>

                                <div class="wp-ed-toolbar" id="wp-ed-toolbar">
                                    <select data-wp-block title="Absatzformat">
                                        <option value="p">Absatz</option>
                                        <option value="h1">Überschrift 1</option>
                                        <option value="h2">Überschrift 2</option>
                                        <option value="h3">Überschrift 3</option>
                                        <option value="h4">Überschrift 4</option>
                                    </select>
                                    <button type="button" class="wp-ed-btn" data-wp-cmd="bold" title="Fett"><b>B</b></button>
                                    <button type="button" class="wp-ed-btn" data-wp-cmd="italic" title="Kursiv"><i>I</i></button>
                                    <button type="button" class="wp-ed-btn" data-wp-cmd="underline" title="Unterstrichen"><u>U</u></button>
                                    <button type="button" class="wp-ed-btn" data-wp-block-btn="blockquote" title="Zitat">❝</button>
                                    <span class="wp-ed-sep"></span>
                                    <button type="button" class="wp-ed-btn" data-wp-cmd="insertUnorderedList" title="Aufzählung">• Liste</button>
                                    <button type="button" class="wp-ed-btn" data-wp-cmd="insertOrderedList" title="Nummerierte Liste">1. Liste</button>
                                    <button type="button" class="wp-ed-btn" data-wp-cmd="justifyLeft" title="Linksbündig">⬅</button>
                                    <button type="button" class="wp-ed-btn" data-wp-cmd="justifyCenter" title="Zentriert">⬌</button>
                                    <button type="button" class="wp-ed-btn" data-wp-cmd="justifyRight" title="Rechtsbündig">➡</button>
                                    <span class="wp-ed-sep"></span>
                                    <button type="button" class="wp-ed-btn" data-wp-action="link" title="Link einfügen">🔗</button>
                                    <button type="button" class="wp-ed-btn" data-wp-cmd="unlink" title="Link entfernen">⛓️‍💥</button>
                                    <button type="button" class="wp-ed-btn" data-wp-cmd="undo" title="Rückgängig">↶</button>
                                    <button type="button" class="wp-ed-btn" data-wp-cmd="redo" title="Wiederholen">↷</button>
                                    <button type="button" class="wp-ed-btn" data-wp-action="toc" title="Inhaltsverzeichnis einfügen">TOC</button>
                                    <span class="wp-ed-sep"></span>
                                    <select data-wp-font title="Schriftart">
                                        <option value="Arial">Arial</option>
                                        <option value="Georgia">Georgia</option>
                                        <option value="Verdana">Verdana</option>
                                        <option value="Courier New">Monospace</option>
                                    </select>
                                    <select data-wp-size title="Schriftgröße">
                                        <option value="3">16px</option>
                                        <option value="2">13px</option>
                                        <option value="4">18px</option>
                                        <option value="5">24px</option>
                                        <option value="6">32px</option>
                                    </select>
                                    <input type="color" data-wp-color value="#0f172a" title="Textfarbe" style="width:28px;height:26px;padding:1px;border:1px solid #cbd5e1;border-radius:4px;cursor:pointer;">
                                    <button type="button" class="wp-ed-btn" data-wp-action="table" title="Tabelle einfügen">▦ Tabelle</button>
                                    <button type="button" class="wp-ed-btn" data-wp-action="upload_image" title="Bild in Private Cloud hochladen & einfügen">☁️ Bild-Upload</button>
                                    <button type="button" class="wp-ed-btn" data-wp-cmd="insertHorizontalRule" title="Trennlinie">—</button>
                                    <button type="button" class="wp-ed-btn" data-wp-cmd="removeFormat" title="Formatierung entfernen">🧹</button>
                                </div>
                                <div class="wp-ed-canvas" id="wp-ed-canvas" contenteditable="true">{_wpautop(edit_post["content_html"]) if edit_post else ""}</div>
                                <textarea class="wp-ed-html" id="wp-ed-html" name="content_html">{html.escape(edit_post["content_html"] if edit_post else "")}</textarea>
                                <div class="wp-ed-footer">
                                    <span id="wp-ed-wordcount">Wortanzahl: 0</span>
                                    <span id="wp-ed-upload-msg">Medien-Uploads landen in Private Cloud → <code>.KuenstlerWebsite</code></span>
                                </div>
                            </div>
                        </div>

                        <label style="font-size:12px;font-weight:700;">Kurzbeschreibung / Auszug (optional)
                            <textarea name="excerpt" rows="2" placeholder="Kurze Zusammenfassung für die Übersicht …">{html.escape(edit_post['excerpt'] if edit_post else '')}</textarea>
                        </label>

                        <details style="background:#fff;border:1px solid #e2e8f0;border-radius:8px;padding:10px 12px;">
                            <summary style="cursor:pointer;font-weight:700;font-size:12.5px;">🔍 SEO &amp; 📱 Social Media (Facebook, X / Twitter, WhatsApp, Discord)</summary>
                            <div style="display:grid;grid-template-columns:1fr 1fr;gap:10px;margin-top:10px;">
                                <label style="font-size:12px;font-weight:700;">SEO-Titel (Google)
                                    <input name="seo_title" value="{html.escape(edit_post['seo_title'] if edit_post else '', quote=True)}" maxlength="200" placeholder="Leer = Beitragstitel" style="width:100%;margin-top:4px;">
                                </label>
                                <label style="font-size:12px;font-weight:700;">Fokus-Keywords
                                    <input name="seo_keywords" value="{html.escape(edit_post['seo_keywords'] if edit_post else '', quote=True)}" maxlength="240" style="width:100%;margin-top:4px;">
                                </label>
                                <label style="font-size:12px;font-weight:700;grid-column:1 / -1;">SEO Meta-Beschreibung
                                    <textarea name="seo_description" rows="2" maxlength="320" placeholder="Max. 160 Zeichen empfohlen" style="margin-top:4px;">{html.escape(edit_post['seo_description'] if edit_post else '')}</textarea>
                                </label>
                                <hr style="grid-column:1 / -1;border:0;border-top:1px solid #e2e8f0;margin:4px 0;">
                                <label style="font-size:12px;font-weight:700;">Social-Media-Titel (Facebook &amp; X / Twitter)
                                    <input name="social_title" value="{html.escape(edit_post['social_title'] if edit_post else '', quote=True)}" maxlength="200" placeholder="Leer = SEO-Titel / Beitragstitel" style="width:100%;margin-top:4px;">
                                </label>
                                <label style="font-size:12px;font-weight:700;">Social-Media-Vorschaubild (optional, sonst Beitragsbild)
                                    <input type="file" name="social_image_file" accept="image/*" style="width:100%;margin-top:4px;background:#fff;">
                                    {cur_soc_preview}
                                </label>
                                <label style="font-size:12px;font-weight:700;grid-column:1 / -1;">Social-Media-Beschreibung (Facebook &amp; X / Twitter)
                                    <textarea name="social_description" rows="2" maxlength="320" placeholder="Leer = SEO-Beschreibung / Auszug" style="margin-top:4px;">{html.escape(edit_post['social_description'] if edit_post else '')}</textarea>
                                </label>
                            </div>
                        </details>

                        <div><button type="submit" class="btn-success" style="padding:9px 18px;">💾 Beitrag speichern</button></div>
                    </form>
                </div>

                <h3>📄 Alle Beiträge ({len(posts)})</h3>
                <div style="overflow-x:auto;">
                    <table>
                        <thead><tr><th>Bild</th><th>Titel &amp; Permalink</th><th>Kategorie</th><th>Status</th><th>Datum</th><th>Aktionen</th></tr></thead>
                        <tbody>{post_rows or '<tr><td colspan="6" style="text-align:center;color:#64748b;padding:20px;">Noch keine Beiträge vorhanden.</td></tr>'}</tbody>
                    </table>
                </div>

                <h3 style="margin-top:22px;">💬 Neueste Kommentare ({len(recent_comments)})</h3>
                <div style="overflow-x:auto;">
                    <table>
                        <thead><tr><th>Name</th><th>Beitrag</th><th>Kommentar</th><th>Datum</th><th>Aktion</th></tr></thead>
                        <tbody>{comment_rows or '<tr><td colspan="5" style="text-align:center;color:#64748b;padding:16px;">Noch keine Kommentare vorhanden.</td></tr>'}</tbody>
                    </table>
                </div>
            </div>
        </div>
    </div>

    <dialog id="np-cats-modal" style="width:min(480px,94vw);padding:0;border-radius:12px;border:1px solid #cbd5e1;box-shadow:0 20px 50px rgba(15,23,42,.35);">
        <div style="display:flex;justify-content:space-between;align-items:center;padding:12px 16px;background:#0f172a;color:#fff;font-weight:700;">
            <span>🏷️ News-Kategorien verwalten</span>
            <button type="button" id="np-cats-close" style="background:transparent;border:1px solid #475569;color:#fff;padding:3px 9px;">✕</button>
        </div>
        <div style="padding:16px;max-height:76vh;overflow-y:auto;">
            <form id="np-add-cat-form" style="display:flex;gap:8px;margin-bottom:10px;">
                <input type="text" id="np-new-cat-name" placeholder="Neue Kategorie (z. B. Tagebuch, Releases)" maxlength="100" required style="flex:1;">
                <button type="submit" class="btn-success">＋ Hinzufügen</button>
            </form>
            <div style="display:flex;justify-content:space-between;align-items:center;gap:8px;flex-wrap:wrap;margin-bottom:10px;padding:8px 10px;background:#f1f5f9;border-radius:8px;font-size:12px;">
                <span style="color:#334155;">☑️ = als Filter-Button auf der News-Seite anzeigen</span>
                <div style="display:flex;gap:6px;">
                    <button type="button" class="btn btn-secondary" id="np-cats-all-on" style="padding:3px 8px;font-size:11px;">Alle an</button>
                    <button type="button" class="btn btn-secondary" id="np-cats-all-off" style="padding:3px 8px;font-size:11px;">Alle aus</button>
                </div>
            </div>
            <div id="np-cats-msg" style="font-size:12px;font-weight:700;margin-bottom:8px;color:#15803d;"></div>
            <div id="np-cats-list" style="display:flex;flex-direction:column;gap:6px;">Lade …</div>
        </div>
    </dialog>

    <dialog id="np-import-modal" style="width:min(540px,94vw);padding:0;border-radius:12px;border:1px solid #cbd5e1;box-shadow:0 20px 50px rgba(15,23,42,.35);">
        <div style="display:flex;justify-content:space-between;align-items:center;padding:12px 16px;background:#0f172a;color:#fff;font-weight:700;">
            <span>📥 WordPress-Beiträge importieren (WXR / XML)</span>
            <button type="button" id="np-import-close" style="background:transparent;border:1px solid #475569;color:#fff;padding:3px 9px;">✕</button>
        </div>
        <div style="padding:16px;">
            <p style="margin:0 0 12px;font-size:13px;color:#475569;line-height:1.5;">
                Exportiere in WordPress unter <b>Werkzeuge → Daten exportieren → Beiträge</b> die <code>.xml</code>-Datei und lade sie hier hoch.
                Beitragsbilder und eingebettete Bilder werden – sofern dein altes WordPress noch erreichbar ist – automatisch heruntergeladen und in deiner Privaten Cloud unter <code>.KuenstlerWebsite</code> gespeichert.
            </p>
            <form method="post" action="/agency/artists/{aid}/website/blog/import-wp" enctype="multipart/form-data" style="display:flex;flex-direction:column;gap:12px;margin:0;">
                <input type="file" name="wp_xml" accept=".xml,text/xml,application/xml" required>
                <div style="display:flex;justify-content:flex-end;gap:8px;">
                    <button type="submit" class="btn-success">📥 Jetzt importieren</button>
                </div>
            </form>
        </div>
    </dialog>

    <script>
    (() => {{
        const artistId = {aid};
        const canvas = document.getElementById('wp-ed-canvas');
        const htmlArea = document.getElementById('wp-ed-html');
        const wcEl = document.getElementById('wp-ed-wordcount');
        const upMsgEl = document.getElementById('wp-ed-upload-msg');
        const inlineFileInp = document.getElementById('wp-inline-img-upload');
        const form = document.getElementById('np-post-form');
        let htmlMode = false;
        try {{ document.execCommand('defaultParagraphSeparator', false, 'p'); }} catch (_) {{}}

        function closeAllMenus() {{
            document.querySelectorAll('.wp-menu-wrap.is-open').forEach(w => w.classList.remove('is-open'));
        }}
        document.querySelectorAll('.wp-menu-btn').forEach(btn => {{
            btn.addEventListener('click', ev => {{
                ev.stopPropagation();
                const wrap = btn.closest('.wp-menu-wrap');
                const wasOpen = wrap.classList.contains('is-open');
                closeAllMenus();
                if (!wasOpen) wrap.classList.add('is-open');
            }});
        }});
        document.addEventListener('click', closeAllMenus);

        function updateWordCount() {{
            const txt = (htmlMode ? htmlArea.value.replace(/<[^>]+>/g, ' ') : (canvas.innerText || '')).trim();
            const count = txt ? txt.split(/\\s+/).length : 0;
            wcEl.textContent = 'Wortanzahl: ' + count;
            return count;
        }}
        function syncToTextarea() {{
            if (!htmlMode) htmlArea.value = canvas.innerHTML;
            updateWordCount();
        }}
        function setEditorMode(mode) {{
            const wantHtml = mode === 'html';
            if (wantHtml && !htmlMode) {{
                htmlArea.value = canvas.innerHTML;
                canvas.style.display = 'none';
                htmlArea.style.display = 'block';
                htmlMode = true;
            }} else if (!wantHtml && htmlMode) {{
                canvas.innerHTML = htmlArea.value;
                htmlArea.style.display = 'none';
                canvas.style.display = 'block';
                htmlMode = false;
            }}
            document.querySelectorAll('.wp-mode-tab').forEach(t => t.classList.toggle('is-active', t.dataset.wpMode === mode));
            updateWordCount();
        }}
        document.querySelectorAll('[data-wp-mode]').forEach(btn => {{
            btn.addEventListener('click', () => {{ setEditorMode(btn.dataset.wpMode); closeAllMenus(); }});
        }});

        canvas.addEventListener('input', syncToTextarea);
        htmlArea.addEventListener('input', updateWordCount);
        form.addEventListener('submit', syncToTextarea);
        updateWordCount();

        // Auto-Slug bei neuem Beitrag
        const titleInp = document.getElementById('np-title-inp');
        const slugInp = document.getElementById('np-slug-inp');
        if (titleInp && slugInp && !slugInp.value) {{
            titleInp.addEventListener('input', () => {{
                if (slugInp.dataset.manual === '1') return;
                slugInp.value = titleInp.value.toLowerCase()
                    .replace(/ä/g,'ae').replace(/ö/g,'oe').replace(/ü/g,'ue').replace(/ß/g,'ss')
                    .replace(/[^a-z0-9]+/g,'-').replace(/^-+|-+$/g,'').slice(0,120);
            }});
            slugInp.addEventListener('input', () => {{ slugInp.dataset.manual = '1'; }});
        }}

        // Alle Editor-Befehle (Toolbar + Menüleiste)
        document.querySelectorAll('[data-wp-cmd]').forEach(btn => {{
            btn.addEventListener('click', () => {{
                closeAllMenus();
                if (htmlMode) return;
                canvas.focus();
                document.execCommand(btn.dataset.wpCmd, false, null);
                syncToTextarea();
            }});
        }});
        document.querySelector('[data-wp-block]')?.addEventListener('change', function() {{
            if (htmlMode) return;
            canvas.focus();
            document.execCommand('formatBlock', false, '<' + this.value + '>');
            syncToTextarea();
        }});
        document.querySelectorAll('[data-wp-block-btn]').forEach(btn => {{
            btn.addEventListener('click', () => {{
                closeAllMenus();
                if (htmlMode) return;
                canvas.focus();
                document.execCommand('formatBlock', false, '<' + btn.dataset.wpBlockBtn + '>');
                syncToTextarea();
            }});
        }});
        document.querySelector('[data-wp-font]')?.addEventListener('change', function() {{
            if (htmlMode) return;
            canvas.focus();
            document.execCommand('fontName', false, this.value);
            syncToTextarea();
        }});
        document.querySelector('[data-wp-size]')?.addEventListener('change', function() {{
            if (htmlMode) return;
            canvas.focus();
            document.execCommand('fontSize', false, this.value);
            syncToTextarea();
        }});
        document.querySelector('[data-wp-color]')?.addEventListener('input', function() {{
            if (htmlMode) return;
            canvas.focus();
            document.execCommand('foreColor', false, this.value);
            syncToTextarea();
        }});

        inlineFileInp?.addEventListener('change', async () => {{
            const f = inlineFileInp.files && inlineFileInp.files[0];
            if (!f) return;
            upMsgEl.textContent = '⏳ Lade Bild in Private Cloud (.KuenstlerWebsite) hoch …';
            try {{
                const fd = new FormData();
                fd.append('file', f);
                const r = await fetch(`/api/artist-news-pro/${{artistId}}/upload-media`, {{ method: 'POST', body: fd, credentials: 'same-origin' }});
                const d = await r.json();
                if (r.ok && d.ok && d.url) {{
                    if (htmlMode) {{
                        htmlArea.value += `<p><img src="${{d.url}}" alt=""></p>`;
                    }} else {{
                        canvas.focus();
                        document.execCommand('insertImage', false, d.url);
                    }}
                    syncToTextarea();
                    upMsgEl.textContent = '✓ Bild in .KuenstlerWebsite gespeichert & eingefügt!';
                }} else {{
                    upMsgEl.textContent = d.detail || 'Upload fehlgeschlagen.';
                }}
            }} catch (_) {{
                upMsgEl.textContent = 'Upload-Verbindungsfehler.';
            }} finally {{
                inlineFileInp.value = '';
            }}
        }});

        document.querySelectorAll('[data-wp-action]').forEach(btn => {{
            btn.addEventListener('click', () => {{
                closeAllMenus();
                const act = btn.dataset.wpAction;
                if (act === 'clear_doc') {{
                    if (confirm('Aktuellen Editor-Inhalt wirklich leeren?')) {{
                        canvas.innerHTML = '';
                        htmlArea.value = '';
                        updateWordCount();
                    }}
                    return;
                }}
                if (act === 'save_form') {{
                    syncToTextarea();
                    form.requestSubmit();
                    return;
                }}
                if (act === 'wordcount') {{
                    alert('Aktuelle Wortanzahl: ' + updateWordCount());
                    return;
                }}
                if (act === 'upload_image') {{
                    inlineFileInp?.click();
                    return;
                }}
                if (htmlMode) return;
                canvas.focus();
                if (act === 'link') {{
                    const url = prompt('Link-URL eingeben (https://...):', 'https://');
                    if (url) document.execCommand('createLink', false, url);
                }} else if (act === 'embed_video') {{
                    const url = prompt('YouTube-, Vimeo- oder SAL-Videos-Link eingeben:', 'https://');
                    if (url && url.trim()) {{
                        document.execCommand('insertHTML', false, '<p>[embed]' + url.trim().replace(/</g,'&lt;') + '[/embed]</p><p><br></p>');
                    }}
                }} else if (act === 'image') {{
                    const url = prompt('Bild-URL eingeben (https://...):');
                    if (url) document.execCommand('insertImage', false, url);
                }} else if (act === 'table') {{
                    document.execCommand('insertHTML', false, '<table><thead><tr><th>Spalte 1</th><th>Spalte 2</th></tr></thead><tbody><tr><td>Text</td><td>Text</td></tr></tbody></table><p><br></p>');
                }} else if (act === 'toc') {{
                    const headings = Array.from(canvas.querySelectorAll('h2, h3')).map(h => h.textContent.trim()).filter(Boolean);
                    const lis = headings.length ? headings.map(h => '<li>' + h.replace(/</g,'&lt;') + '</li>').join('') : '<li>Abschnitt 1</li>';
                    document.execCommand('insertHTML', false, '<div style="padding:10px 14px;border:1px solid #cbd5e1;border-radius:8px;margin:10px 0;"><strong>Inhaltsverzeichnis</strong><ul>' + lis + '</ul></div><p><br></p>');
                }}
                syncToTextarea();
            }});
        }});

        // Kategorien AJAX-Popup & Import-Popup
        const catDlg = document.getElementById('np-cats-modal');
        const catList = document.getElementById('np-cats-list');
        const catMsg = document.getElementById('np-cats-msg');
        const catInp = document.getElementById('np-new-cat-name');
        const impDlg = document.getElementById('np-import-modal');

        function esc(s) {{ return String(s ?? '').replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;'); }}

        async function loadCats() {{
            const r = await fetch(`/api/artist-news-pro/${{artistId}}/categories`, {{ cache: 'no-store' }});
            if (!r.ok) return;
            const d = await r.json();
            const cats = d.categories || [];
            document.querySelectorAll('select[data-np-cat-select]').forEach(sel => {{
                const cur = sel.value;
                sel.innerHTML = cats.map(c => `<option value="${{c.id}}">${{esc(c.name)}}</option>`).join('');
                if (cats.some(c => String(c.id) === String(cur))) sel.value = cur;
            }});
            catList.innerHTML = cats.map(c => `
                <div style="display:flex;justify-content:space-between;align-items:center;gap:8px;padding:7px 10px;border:1px solid #e2e8f0;border-radius:8px;background:#f8fafc;">
                    <label style="display:inline-flex;align-items:center;gap:8px;cursor:pointer;flex:1;margin:0;">
                        <input type="checkbox" data-toggle-cat="${{c.id}}" ${{c.show_in_filter ? 'checked' : ''}} style="width:16px;height:16px;">
                        <span><strong>${{esc(c.name)}}</strong> ${{c.is_default ? '<small style="color:#64748b;">(Standard)</small>' : ''}}</span>
                    </label>
                    ${{c.is_default ? '' : `<button type="button" class="btn-danger" data-del-cat="${{c.id}}" style="padding:3px 8px;font-size:11px;">🗑</button>`}}
                </div>
            `).join('');
            catList.querySelectorAll('[data-toggle-cat]').forEach(cb => {{
                cb.addEventListener('change', async () => {{
                    const fd = new FormData();
                    fd.append('category_id', cb.dataset.toggleCat);
                    fd.append('show_in_filter', cb.checked ? '1' : '0');
                    const res = await fetch(`/api/artist-news-pro/${{artistId}}/categories/visibility`, {{ method: 'POST', body: fd }});
                    if (res.ok) {{ catMsg.textContent = '✓ Sichtbarkeit gespeichert.'; }}
                }});
            }});
            catList.querySelectorAll('[data-del-cat]').forEach(btn => {{
                btn.addEventListener('click', async () => {{
                    const fd = new FormData();
                    fd.append('category_id', btn.dataset.delCat);
                    const res = await fetch(`/api/artist-news-pro/${{artistId}}/categories/delete`, {{ method: 'POST', body: fd }});
                    if (res.ok) {{ catMsg.textContent = 'Kategorie entfernt.'; await loadCats(); }}
                }});
            }});
        }}

        document.getElementById('np-open-cats-btn')?.addEventListener('click', () => {{ catMsg.textContent = ''; catDlg.showModal(); loadCats(); }});
        document.getElementById('np-cats-close')?.addEventListener('click', () => catDlg.close());
        catDlg?.addEventListener('click', ev => {{ if (ev.target === catDlg) catDlg.close(); }});

        document.getElementById('np-open-import-btn')?.addEventListener('click', () => impDlg.showModal());
        document.getElementById('np-import-close')?.addEventListener('click', () => impDlg.close());
        impDlg?.addEventListener('click', ev => {{ if (ev.target === impDlg) impDlg.close(); }});

        document.getElementById('np-cats-all-on')?.addEventListener('click', async () => {{
            const fd = new FormData();
            fd.append('mode', 'all_on');
            const r = await fetch(`/api/artist-news-pro/${{artistId}}/categories/visibility`, {{ method: 'POST', body: fd }});
            if (r.ok) {{ catMsg.textContent = '✓ Alle Kategorien eingeblendet.'; await loadCats(); }}
        }});
        document.getElementById('np-cats-all-off')?.addEventListener('click', async () => {{
            const fd = new FormData();
            fd.append('mode', 'all_off');
            const r = await fetch(`/api/artist-news-pro/${{artistId}}/categories/visibility`, {{ method: 'POST', body: fd }});
            if (r.ok) {{ catMsg.textContent = '✓ Alle Kategorien ausgeblendet.'; await loadCats(); }}
        }});

        document.getElementById('np-add-cat-form')?.addEventListener('submit', async ev => {{
            ev.preventDefault();
            if (!catInp.value.trim()) return;
            const fd = new FormData();
            fd.append('name', catInp.value.trim());
            const r = await fetch(`/api/artist-news-pro/${{artistId}}/categories`, {{ method: 'POST', body: fd }});
            if (r.ok) {{ catInp.value = ''; catMsg.textContent = '✓ Kategorie hinzugefügt!'; await loadCats(); }}
        }});
    }})();
    </script>
    """


MODULE_TOGGLE_JS = r"""(() => {
  if (window.__salNpModuleToggleBound) return;
  window.__salNpModuleToggleBound = true;
  document.addEventListener('change', async (ev) => {
    const cb = ev.target.closest('input[data-np-module-toggle]');
    if (!cb) return;
    const aid = cb.dataset.npArtistId;
    const badge = document.querySelector('[data-np-module-badge]');
    const manageLink = document.querySelector('[data-np-manage-link]');
    const sideLink = document.querySelector('[data-np-sidebar-link]');
    const want = cb.checked;
    cb.disabled = true;
    try {
      const fd = new FormData();
      fd.append('enabled', want ? '1' : '0');
      const r = await fetch(`/api/artist-news-pro/${encodeURIComponent(aid)}/toggle`, {
        method: 'POST',
        body: fd,
        credentials: 'same-origin',
      });
      if (r.ok) {
        if (badge) {
          badge.textContent = want ? 'Aktiv' : 'Aus';
          badge.style.background = want ? '#dcfce7' : '#f1f5f9';
          badge.style.color = want ? '#166534' : '#64748b';
        }
        if (manageLink) manageLink.style.display = want ? '' : 'none';
        if (sideLink) sideLink.style.display = want ? '' : 'none';
      } else {
        cb.checked = !want;
      }
    } catch (_) {
      cb.checked = !want;
    } finally {
      cb.disabled = false;
    }
  });
})();
"""


def _patch_agency_html(body_txt: str, artist_id: int, enabled: bool) -> str:
    path = f"/agency/artists/{artist_id}/website"

    if f'{path}/blog' not in body_txt and 'aria-label="Website und Shop verwalten"' in body_txt:
        disp = "" if enabled else ' style="display:none"'
        side_link = f'<a href="{path}/blog" data-np-sidebar-link="1"{disp}>News &amp; Blog Pro</a>'
        body_txt = re.sub(
            r'(<a href="/agency/website-news\?artist_id=\d+"[^>]*>Website-News</a>)',
            lambda m: m.group(1) + side_link,
            body_txt,
            count=1,
        )

    if "data-np-module-toggle" not in body_txt and "Website-Seiten &amp; Module" in body_txt:
        checked = " checked" if enabled else ""
        badge = (
            '<span data-np-module-badge style="background:#dcfce7;color:#166534;padding:2px 8px;border-radius:999px;font-size:12px;font-weight:700">Aktiv</span>'
            if enabled else
            '<span data-np-module-badge style="background:#f1f5f9;color:#64748b;padding:2px 8px;border-radius:999px;font-size:12px;font-weight:700">Aus</span>'
        )
        manage_disp = "" if enabled else ' style="display:none"'
        card = (
            '<label style="display:flex;align-items:flex-start;gap:12px;padding:14px;border:1px solid #dbe3ec;border-radius:12px;background:#fff;cursor:pointer">'
            f'<input type="checkbox" data-np-module-toggle="1" data-np-artist-id="{artist_id}"{checked} style="width:18px;height:18px;margin-top:2px">'
            f'<span style="flex:1"><strong style="display:flex;align-items:center;gap:8px;flex-wrap:wrap">News &amp; Blog Pro {badge}</strong>'
            f'<small style="display:block;color:#64748b;margin-top:3px">WordPress-ähnliches Blog- &amp; News-System mit Editor, Kategorien, SEO, Social-Meta, Private-Cloud-Upload &amp; WordPress-Import.'
            f'<span data-np-manage-link{manage_disp}> · <a href="{path}/blog">Blog verwalten →</a></span>'
            '</small></span></label>'
        )
        marker = '<h2 style="margin:14px 0 0">🛍️ Shop-Anbieter &amp; Print-on-Demand</h2>'
        if marker in body_txt:
            body_txt = body_txt.replace(marker, card + marker, 1)
        script_tag = '<script src="/api/artist-news-pro/module-toggle.js?v=1.5.4" defer></script>'
        if script_tag not in body_txt:
            body_txt = body_txt.replace("</body>", script_tag + "</body>", 1) if "</body>" in body_txt else (body_txt + script_tag)

    return body_txt


def _patch_public_nav(body_txt: str, root: str, label: str = "News", active: bool = False) -> str:
    href_slash = f"{root}/news/"
    href_plain = f"{root}/news"
    act_attr = ' aria-current="page"' if active else ""
    link = f'<a href="{html.escape(href_slash, quote=True)}"{act_attr}>{html.escape(label)}</a>'

    def _repl(m):
        nav_inner = m.group(1)
        # Falls der Standard-Link "News" bereits in der Navigation existiert, nur ggf. aktiv markieren
        if f'href="{href_plain}"' in nav_inner or f'href="{href_slash}"' in nav_inner:
            if active:
                nav_inner = re.sub(
                    rf'(<a\s+href="{re.escape(href_plain)}/?")(?![^>]*aria-current)',
                    r'\1 aria-current="page"',
                    nav_inner,
                    count=1,
                )
            return nav_inner + m.group(2)
        return nav_inner + link + m.group(2)

    return re.sub(
        r'(<nav\s+aria-label="Website"[^>]*>.*?)(</nav>)',
        _repl,
        body_txt,
        count=1,
        flags=re.DOTALL,
    )


def _render_public_blog_response(
    aw,
    aname: str,
    root: str,
    content: str,
    title: str,
    desc: str,
    image: str = "",
    nav_label: str = "Blog",
    social_title: str = "",
    social_desc: str = "",
    social_image: str = "",
    keywords: str = "",
    origin: str = "",
    db=None,
    artist_id: int = 0,
) -> HTMLResponse:
    from types import SimpleNamespace
    eff_soc_title = (social_title or title).strip()
    eff_soc_desc = (social_desc or desc).strip()[:200]
    eff_soc_img = (social_image or image).strip()
    if eff_soc_img.startswith("/") and origin:
        eff_soc_img = origin.rstrip("/") + eff_soc_img

    resp = aw.public_page(
        SimpleNamespace(name=aname),
        root,
        content,
        page="kontakt",
        title=title,
        description=desc[:160],
        image=eff_soc_img,
        logo=f"{root}/bild",
        extra_style=BLOG_PUBLIC_CSS,
    )
    patched_html = resp.body.decode("utf-8").replace(' aria-current="page">Kontakt</a>', '>Kontakt</a>', 1)
    patched_html = _patch_public_nav(patched_html, root, label=nav_label, active=True)
    # Header-Banner direkt einbinden, falls aktiviert (unabhängig von der Plugin-Ladereihenfolge)
    if db is not None and artist_id and "sal-hb-hero" not in patched_html:
        try:
            hb_row = db.execute(
                text(
                    "SELECT enabled, banner_image, logo_image, tagline, banner_height, focal_pos, logo_shape, show_on_subpages "
                    "FROM agency_artist_header_banners WHERE artist_id = :aid LIMIT 1"
                ),
                {"aid": int(artist_id)},
            ).fetchone()
            if hb_row and bool(hb_row[0]) and str(hb_row[1] or "").strip() and bool(hb_row[7]):
                b_img = str(hb_row[1]).strip()
                l_img = str(hb_row[2] or "").strip() or f"{root}/bild"
                tag_txt = str(hb_row[3] or "").strip()
                h_px = max(160, min(520, int(hb_row[4] or 280)))
                h_mob = max(150, int(round(h_px * 0.62)))
                focal = str(hb_row[5] or "center") if str(hb_row[5] or "center") in ("top", "center", "bottom") else "center"
                l_rad = "999px" if str(hb_row[6] or "circle") == "circle" else "20px"
                home_href = root or "/"
                hb_css = (
                    "<style>"
                    ".site-nav .brand,header .brand,.topbar .brand{display:none !important}"
                    ".site-nav,header .nav-row{justify-content:center !important}"
                    ".sal-hb-hero{position:relative;max-width:1120px;margin:10px auto 12px;padding:0 16px}"
                    f".sal-hb-cover{{position:relative;width:100%;height:{h_px}px;border-radius:18px;overflow:hidden;border:1px solid rgba(255,255,255,0.12);background:#0f172a;box-shadow:0 16px 40px rgba(0,0,0,0.35)}}"
                    f".sal-hb-cover img{{width:100%;height:100%;object-fit:cover;object-position:center {focal};display:block}}"
                    '.sal-hb-cover::after{content:"";position:absolute;inset:0;background:linear-gradient(180deg,rgba(11,15,28,0.05) 35%,rgba(11,15,28,0.72) 100%);pointer-events:none}'
                    ".sal-hb-overlay{position:relative;z-index:2;display:flex;align-items:flex-end;gap:18px;padding:0 24px;margin-top:-66px}"
                    f".sal-hb-logo-link{{width:132px;height:132px;border-radius:{l_rad};overflow:hidden;flex:none;border:4px solid #161426;background:#1e1b33;box-shadow:0 12px 30px rgba(0,0,0,0.55);display:block}}"
                    ".sal-hb-logo-link img{width:100%;height:100%;object-fit:cover;display:block}"
                    ".sal-hb-meta{padding-bottom:8px;min-width:0}"
                    ".sal-hb-meta strong{display:block;font-size:clamp(20px,3vw,28px);line-height:1.15;color:#fff;text-shadow:0 2px 10px rgba(0,0,0,0.55)}"
                    ".sal-hb-meta span{display:block;margin-top:4px;font-size:13.5px;color:rgba(248,250,252,0.82)}"
                    f"@media(max-width:680px){{.sal-hb-cover{{height:{h_mob}px;border-radius:14px}}.sal-hb-overlay{{padding:0 14px;margin-top:-46px;gap:12px}}.sal-hb-logo-link{{width:92px;height:92px;border-width:3px}}}}"
                    "</style>"
                )
                hb_html = (
                    '<section class="sal-hb-hero" aria-label="Header-Banner">'
                    f'<div class="sal-hb-cover"><img src="{html.escape(b_img, quote=True)}" alt="{html.escape(aname, quote=True)}"></div>'
                    '<div class="sal-hb-overlay">'
                    f'<a class="sal-hb-logo-link" href="{html.escape(home_href, quote=True)}" aria-label="{html.escape(aname, quote=True)}">'
                    f'<img src="{html.escape(l_img, quote=True)}" alt=""></a>'
                    f'<div class="sal-hb-meta"><strong>{html.escape(aname)}</strong>'
                    + (f'<span>{html.escape(tag_txt)}</span>' if tag_txt else "")
                    + '</div></div></section>'
                )
                if "</head>" in patched_html:
                    patched_html = patched_html.replace("</head>", hb_css + "</head>", 1)
                if re.search(r"<header\b[^>]*>", patched_html, flags=re.IGNORECASE):
                    patched_html = re.sub(r"(<header\b[^>]*>)", lambda m: hb_html + m.group(1), patched_html, count=1, flags=re.IGNORECASE)
                elif "<main>" in patched_html:
                    patched_html = patched_html.replace("<main>", hb_html + "<main>", 1)
        except Exception:
            _safe_rollback(db)

    # Social-Media-Meta-Tags (Facebook / OpenGraph & X / Twitter) sauber in <head> einsetzen
    esc = lambda s: html.escape(str(s or ""), quote=True)
    extra_meta = [
        '<meta property="og:type" content="article">',
        f'<meta property="og:title" content="{esc(eff_soc_title)}">',
        f'<meta property="og:description" content="{esc(eff_soc_desc)}">',
        '<meta name="twitter:card" content="summary_large_image">',
        f'<meta name="twitter:title" content="{esc(eff_soc_title)}">',
        f'<meta name="twitter:description" content="{esc(eff_soc_desc)}">',
    ]
    if eff_soc_img:
        extra_meta.append(f'<meta property="og:image" content="{esc(eff_soc_img)}">')
        extra_meta.append(f'<meta name="twitter:image" content="{esc(eff_soc_img)}">')
    if keywords.strip():
        extra_meta.append(f'<meta name="keywords" content="{esc(keywords.strip())}">')
    meta_block = "\n".join(extra_meta) + "\n"
    if "</head>" in patched_html:
        patched_html = patched_html.replace("</head>", meta_block + "</head>", 1)

    clean_headers = {k: v for k, v in resp.headers.items() if k.lower() not in ("content-length", "content-security-policy")}
    clean_headers["Content-Security-Policy"] = (
        "default-src 'none'; connect-src 'self'; img-src 'self' https: data:; media-src 'self' https:; "
        "script-src 'self'; style-src 'unsafe-inline'; "
        "frame-src 'self' https://www.youtube-nocookie.com https://www.youtube.com https://player.vimeo.com https:; "
        "form-action 'self'; base-uri 'none'; frame-ancestors 'none'"
    )
    return HTMLResponse(content=patched_html, status_code=200, headers=clean_headers)


_RESERVED_SLUGS = {
    "geschichte", "musik", "videos", "fotos", "kontakt", "shop",
    "news", "blog", "forum", "kummerkasten", "impressum", "bild", "go",
}


def _install_route_hooks(app, SessionLocal, serve_index_fn, serve_post_fn) -> None:
    for route in list(getattr(app.router, "routes", [])):
        rpath = getattr(route, "path", "")
        methods = getattr(route, "methods", set()) or set()
        if "GET" not in methods or not rpath:
            continue
        is_backpanel = (
            rpath.startswith("/agency/artists/{artist_id}/website")
            or rpath.startswith("/agency/artists/{artist_id}/shop")
            or rpath == "/agency/website-news"
        )
        is_public_news = rpath == "/@{slug}/news"
        is_public_subpage = rpath == "/@{slug}/{page}"
        is_public = rpath in ("/@{slug}", "/@{slug}/{page}", "/@{slug}/impressum", "/@{slug}/kummerkasten", "/@{slug}/forum")
        if not (is_backpanel or is_public or is_public_news):
            continue
        if getattr(route, "_sal_np_v13_hooked", False):
            continue
        orig_app = getattr(route, "app", None)
        if orig_app is None:
            continue

        def _make_wrapped(wrapped_orig, bp_flag, pub_flag, news_flag, subpage_flag):
            async def np_wrapped(scope, receive, send):
                if scope.get("type") != "http":
                    await wrapped_orig(scope, receive, send)
                    return

                req_path = scope.get("path", "")

                # 1. /@{slug}/news -> wenn News Pro für diesen Künstler aktiv ist, direkt News Pro Übersicht ausliefern
                if news_flag:
                    m_slug = re.match(r"^/@([^/]+)/news/?$", req_path)
                    if m_slug:
                        slug = urllib.parse.unquote(m_slug.group(1))
                        db = SessionLocal()
                        try:
                            art = _get_artist_by_slug(db, slug)
                            enabled = bool(art and _get_settings(db, art["id"])["enabled"])
                        finally:
                            db.close()
                        if enabled:
                            req = Request(scope, receive)
                            kat = req.query_params.get("kategorie", "")
                            resp = serve_index_fn(slug, req, kategorie=kat)
                            await resp(scope, receive, send)
                            return

                # 2. /@{slug}/{page} -> wenn page kein reservierter System-Slug ist und als veröffentlichter Beitrag existiert
                if subpage_flag:
                    m_sp = re.match(r"^/@([^/]+)/([^/]+)/?$", req_path)
                    if m_sp:
                        slug = urllib.parse.unquote(m_sp.group(1))
                        cand = urllib.parse.unquote(m_sp.group(2)).strip()
                        if cand and cand.lower() not in _RESERVED_SLUGS:
                            db = SessionLocal()
                            has_post = False
                            try:
                                art = _get_artist_by_slug(db, slug)
                                if art and _get_settings(db, art["id"])["enabled"]:
                                    row = db.execute(
                                        text(
                                            "SELECT 1 FROM agency_newspro_posts "
                                            "WHERE artist_id = :aid AND status = 'published' AND lower(slug) = lower(:ps) LIMIT 1"
                                        ),
                                        {"aid": art["id"], "ps": cand},
                                    ).fetchone()
                                    has_post = bool(row)
                            finally:
                                db.close()
                            if has_post:
                                req = Request(scope, receive)
                                resp = serve_post_fn(slug, cand, req)
                                await resp(scope, receive, send)
                                return

                start_message = None
                chunks = []

                async def capture_send(message):
                    nonlocal start_message
                    if message["type"] == "http.response.start":
                        start_message = message
                    elif message["type"] == "http.response.body":
                        chunks.append(message.get("body", b""))
                        if not message.get("more_body", False):
                            raw = b"".join(chunks)
                            status = start_message.get("status", 200) if start_message else 200
                            headers = list(start_message.get("headers", [])) if start_message else []
                            ctype = ""
                            for k, v in headers:
                                if k.lower() == b"content-type":
                                    ctype = v.decode("latin1", errors="ignore").lower()
                                    break
                            if status == 200 and "text/html" in ctype:
                                try:
                                    body_txt = raw.decode("utf-8")
                                    if bp_flag:
                                        m_aid = re.search(r"/agency/artists/(\d+)/", req_path)
                                        if not m_aid:
                                            qs = (scope.get("query_string") or b"").decode("latin1", errors="ignore")
                                            mq = re.search(r"(?:^|&)artist_id=(\d+)", qs)
                                            aid = int(mq.group(1)) if mq else 0
                                        else:
                                            aid = int(m_aid.group(1))
                                        if aid > 0:
                                            db = SessionLocal()
                                            try:
                                                st = _get_settings(db, aid)
                                                body_txt = _patch_agency_html(body_txt, aid, st["enabled"])
                                            finally:
                                                db.close()
                                    elif pub_flag:
                                        m_slug = re.match(r"^/@([^/]+)", req_path)
                                        if m_slug:
                                            slug = urllib.parse.unquote(m_slug.group(1))
                                            db = SessionLocal()
                                            try:
                                                art = _get_artist_by_slug(db, slug)
                                                if art:
                                                    st = _get_settings(db, art["id"])
                                                    if st["enabled"]:
                                                        root = "" if scope.get("sal_custom_domain") else f"/@{art['slug']}"
                                                        body_txt = _patch_public_nav(body_txt, root, label="News", active=False)
                                            finally:
                                                db.close()
                                    raw = body_txt.encode("utf-8")
                                    headers = [(k, v) for k, v in headers if k.lower() != b"content-length"]
                                    headers.append((b"content-length", str(len(raw)).encode("ascii")))
                                    start_message = {**start_message, "headers": headers}
                                except Exception:
                                    pass
                            if start_message is not None:
                                await send(start_message)
                            await send({"type": "http.response.body", "body": raw, "more_body": False})
                    else:
                        await send(message)

                await wrapped_orig(scope, receive, capture_send)

            return np_wrapped

        route.app = _make_wrapped(orig_app, is_backpanel, is_public, is_public_news, is_public_subpage)
        route._sal_np_v13_hooked = True


BLOG_PUBLIC_CSS = """
.np-wrap{max-width:960px;margin:0 auto;padding:12px 0 44px}
.np-hero{background:rgba(255,255,255,0.04);border:1px solid rgba(255,255,255,0.12);border-radius:16px;padding:22px;margin-bottom:20px}
.np-chips{display:flex;gap:8px;flex-wrap:wrap;margin-bottom:18px}
.np-chip{padding:6px 13px;border-radius:999px;border:1px solid rgba(255,255,255,0.18);text-decoration:none;color:inherit;font-size:12.5px;font-weight:700}
.np-chip.is-active{background:var(--accent,#f6b488);color:#111;border-color:transparent}
.np-grid{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:18px}
@media(max-width:900px){.np-grid{grid-template-columns:repeat(2,minmax(0,1fr))}}
@media(max-width:600px){.np-grid{grid-template-columns:1fr}}
.np-card{display:flex;flex-direction:column;text-decoration:none;color:inherit;background:rgba(255,255,255,0.04);border:1px solid rgba(255,255,255,0.11);border-radius:14px;overflow:hidden;transition:border-color .15s,transform .15s}
.np-card:hover{border-color:var(--accent,#f6b488);transform:translateY(-2px)}
.np-card-img{width:100%;aspect-ratio:16/9;object-fit:cover;background:rgba(15,23,42,0.7);display:block}
.np-card-placeholder{width:100%;aspect-ratio:16/9;background:linear-gradient(135deg,rgba(246,180,136,0.14),rgba(15,23,42,0.85));display:flex;align-items:center;justify-content:center;font-size:28px;opacity:.75}
.np-comments{margin-top:26px}
.np-comment-card{background:rgba(255,255,255,0.04);border:1px solid rgba(255,255,255,0.11);border-radius:14px;padding:14px 16px;margin-bottom:10px}
.np-comment-card.is-artist{border-left:3px solid #38bdf8;background:rgba(56,189,248,0.07)}
.np-comment-form{background:rgba(255,255,255,0.04);border:1px solid rgba(255,255,255,0.12);border-radius:14px;padding:18px;margin-top:16px}
.np-comment-form label{display:flex;flex-direction:column;gap:5px;font-size:13px;font-weight:700}
.np-comment-form input,.np-comment-form textarea{width:100%;padding:10px 12px;border-radius:10px;border:1px solid rgba(255,255,255,0.18);background:rgba(15,23,42,0.65);color:inherit;font:inherit}
.np-ok{padding:12px 15px;border-radius:12px;background:rgba(34,197,94,0.18);border:1px solid rgba(34,197,94,0.45);margin-bottom:14px;font-weight:700}
.np-card-body{padding:14px 16px;display:flex;flex-direction:column;gap:7px;flex:1}
.np-tag{display:inline-block;width:fit-content;padding:3px 9px;border-radius:999px;font-size:11px;font-weight:700;background:rgba(246,180,136,0.18);color:var(--accent,#f6b488)}
.np-article{background:rgba(255,255,255,0.04);border:1px solid rgba(255,255,255,0.11);border-radius:16px;padding:24px}
.np-article-img{width:100%;max-height:420px;object-fit:cover;border-radius:12px;margin-bottom:18px}
.np-content{line-height:1.7;font-size:15.5px;white-space:pre-wrap}
.np-content p,.np-content div{margin:0 0 14px;min-height:1em}
.np-content p:last-child{margin-bottom:0}
.np-content img{max-width:100%;height:auto;border-radius:10px}
.np-content table{width:100%;border-collapse:collapse;margin:14px 0}
.np-content td,.np-content th{border:1px solid rgba(255,255,255,0.2);padding:8px 10px}
.np-content blockquote{border-left:3px solid var(--accent,#f6b488);margin:14px 0;padding:8px 16px;background:rgba(255,255,255,0.04)}
.np-embed-box{position:relative;width:100%;aspect-ratio:16/9;margin:18px 0;border-radius:12px;overflow:hidden;background:#000;border:1px solid rgba(255,255,255,0.12)}
.np-embed-box iframe,.np-embed-box video{position:absolute;inset:0;width:100%;height:100%;border:0;display:block;background:#000}
.np-content::after{content:"";display:block;clear:both}
.np-caption{margin:14px 0;padding:8px;border-radius:12px;background:rgba(255,255,255,0.04);border:1px solid rgba(255,255,255,0.1);max-width:100%}
.np-caption img{display:block;width:100%;height:auto;border-radius:8px;margin:0}
.np-caption figcaption{margin-top:6px;font-size:12.5px;line-height:1.4;opacity:.8;text-align:center}
.np-caption.np-alignleft{float:left;margin:4px 18px 14px 0}
.np-caption.np-alignright{float:right;margin:4px 0 14px 18px}
.np-caption.np-aligncenter{margin:16px auto;text-align:center}
@media(max-width:640px){.np-caption.np-alignleft,.np-caption.np-alignright{float:none;margin:14px auto;max-width:100% !important}}
"""


def _import_wp_wxr(db, artist_id: int, owner_id: int, xml_bytes: bytes) -> Tuple[int, int]:
    """Importiert Beiträge, Kategorien, SEO/Social-Meta, Permalinks und lädt Bilder lokal in .KuenstlerWebsite."""
    ensure_news_tables(db)
    def_cat_id = _ensure_default_category(db, artist_id)

    root = ET.fromstring(xml_bytes)
    ns = {
        "wp": "http://wordpress.org/export/1.2/",
        "content": "http://purl.org/rss/1.0/modules/content/",
        "excerpt": "http://wordpress.org/export/1.2/excerpt/",
    }
    channel = root.find("channel")
    if channel is None:
        return 0, 0

    attachments: dict[str, str] = {}
    items = channel.findall("item")
    for it in items:
        ptype = (it.findtext("wp:post_type", "", ns) or "").strip().lower()
        if ptype == "attachment":
            pid = (it.findtext("wp:post_id", "", ns) or "").strip()
            aurl = (it.findtext("wp:attachment_url", "", ns) or it.findtext("guid") or "").strip()
            if pid and aurl:
                attachments[pid] = aurl

    url_cache: dict[str, str] = {}
    downloaded_images = 0

    def _localize_img(url: str) -> str:
        nonlocal downloaded_images
        u = (url or "").strip()
        if not u.startswith(("http://", "https://")):
            return u
        if u in url_cache:
            return url_cache[u]
        local = _download_external_image_to_cloud(db, owner_id, u)
        if local:
            url_cache[u] = local
            downloaded_images += 1
            return local
        url_cache[u] = u
        return u

    imported = 0
    for it in items:
        ptype = (it.findtext("wp:post_type", "", ns) or "").strip().lower()
        if ptype != "post":
            continue
        wp_status = (it.findtext("wp:status", "", ns) or "publish").strip().lower()
        if wp_status in ("trash", "auto-draft", "inherit"):
            continue

        title = (it.findtext("title") or "Ohne Titel").strip()[:240]
        raw_slug = (it.findtext("wp:post_name", "", ns) or "").strip()
        slug = _slugify(raw_slug or title)
        link = (it.findtext("link") or "").strip()
        legacy_path = urllib.parse.urlparse(link).path.strip() if link else ""
        content_html = (it.findtext("content:encoded", "", ns) or "").strip()
        excerpt = (it.findtext("excerpt:encoded", "", ns) or "").strip()
        post_date_str = (it.findtext("wp:post_date", "", ns) or "").strip()
        pub_dt = None
        if post_date_str and post_date_str != "0000-00-00 00:00:00":
            try:
                pub_dt = datetime.strptime(post_date_str, "%Y-%m-%d %H:%M:%S")
            except ValueError:
                pub_dt = None

        # Eingebettete Bilder im HTML-Inhalt herunterladen & umschreiben
        if content_html:
            def _repl_img(m):
                orig_u = m.group(2)
                new_u = _localize_img(orig_u)
                return m.group(1) + new_u + m.group(3)
            content_html = re.sub(r'(<img\s+[^>]*src=["\'])(https?://[^"\']+)(["\'])', _repl_img, content_html, flags=re.IGNORECASE)

        cat_name = "Allgemein"
        cat_id = def_cat_id
        for c_el in it.findall("category"):
            if (c_el.attrib.get("domain") or "").lower() == "category" and (c_el.text or "").strip():
                cat_name = html.unescape(c_el.text.strip())[:100]
                break
        if cat_name.lower() != "allgemein":
            db.execute(
                text(
                    "INSERT INTO agency_newspro_categories (artist_id, name, slug, is_default) "
                    "VALUES (:aid, :n, :s, FALSE) ON CONFLICT (artist_id, name) DO NOTHING"
                ),
                {"aid": artist_id, "n": cat_name, "s": _slugify(cat_name)},
            )
            crow = db.execute(
                text("SELECT id FROM agency_newspro_categories WHERE artist_id = :aid AND lower(name) = lower(:n) LIMIT 1"),
                {"aid": artist_id, "n": cat_name},
            ).fetchone()
            if crow:
                cat_id = int(crow[0])

        seo_title = seo_desc = seo_kw = ""
        soc_title = soc_desc = soc_img = featured_img = ""
        for pm in it.findall("wp:postmeta", ns):
            mk = (pm.findtext("wp:meta_key", "", ns) or "").strip()
            mv = (pm.findtext("wp:meta_value", "", ns) or "").strip()
            if mk in ("_yoast_wpseo_title", "rank_math_title") and mv:
                seo_title = mv[:200]
            elif mk in ("_yoast_wpseo_metadesc", "rank_math_description") and mv:
                seo_desc = mv[:320]
            elif mk in ("_yoast_wpseo_focuskw", "rank_math_focus_keyword") and mv:
                seo_kw = mv[:240]
            elif mk in ("_yoast_wpseo_opengraph-title", "rank_math_facebook_title") and mv:
                soc_title = mv[:200]
            elif mk in ("_yoast_wpseo_opengraph-description", "rank_math_facebook_description") and mv:
                soc_desc = mv[:320]
            elif mk in ("_yoast_wpseo_opengraph-image", "rank_math_facebook_image") and mv:
                soc_img = _localize_img(mv)[:300]
            elif mk == "_thumbnail_id" and mv in attachments:
                featured_img = _localize_img(attachments[mv])[:300]

        status = "published" if wp_status == "publish" else "draft"
        db.execute(
            text("""
                INSERT INTO agency_newspro_posts
                (artist_id, category_id, category_name, title, slug, legacy_path, excerpt, content_html,
                 featured_image, seo_title, seo_description, seo_keywords, social_title, social_description, social_image,
                 status, published_at, updated_at)
                VALUES (:aid, :cid, :cname, :t, :slug, :leg, :exc, :html, :img, :st, :sd, :sk, :soct, :socd, :soci,
                        :stat, COALESCE(:pdt, NOW()), NOW())
                ON CONFLICT (artist_id, slug) DO UPDATE SET
                    category_id = EXCLUDED.category_id,
                    category_name = EXCLUDED.category_name,
                    title = EXCLUDED.title,
                    legacy_path = EXCLUDED.legacy_path,
                    excerpt = EXCLUDED.excerpt,
                    content_html = EXCLUDED.content_html,
                    featured_image = CASE WHEN EXCLUDED.featured_image != '' THEN EXCLUDED.featured_image ELSE agency_newspro_posts.featured_image END,
                    seo_title = EXCLUDED.seo_title,
                    seo_description = EXCLUDED.seo_description,
                    seo_keywords = EXCLUDED.seo_keywords,
                    social_title = EXCLUDED.social_title,
                    social_description = EXCLUDED.social_description,
                    social_image = CASE WHEN EXCLUDED.social_image != '' THEN EXCLUDED.social_image ELSE agency_newspro_posts.social_image END,
                    status = EXCLUDED.status,
                    published_at = EXCLUDED.published_at,
                    updated_at = NOW()
            """),
            {
                "aid": artist_id, "cid": cat_id, "cname": cat_name, "t": title, "slug": slug,
                "leg": legacy_path[:300], "exc": excerpt[:1000], "html": content_html, "img": featured_img,
                "st": seo_title, "sd": seo_desc, "sk": seo_kw, "soct": soc_title, "socd": soc_desc, "soci": soc_img,
                "stat": status, "pdt": pub_dt,
            },
        )
        imported += 1

    db.commit()
    return imported, downloaded_images


def register_plugin(app, SessionLocal, get_current_user):
    FALLBACK_UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
    db_init = SessionLocal()
    try:
        ensure_news_tables(db_init)
    finally:
        db_init.close()


    @router.get("/api/artist-news-pro/module-toggle.js")
    def api_np_module_toggle_js():
        return HTMLResponse(content=MODULE_TOGGLE_JS, media_type="application/javascript; charset=utf-8", headers={"Cache-Control": "no-cache"})

    @router.get("/api/artist-news-pro/cloud-media/{owner_id}/{storage_key}")
    def api_np_cloud_media(owner_id: int, storage_key: str):
        if not re.fullmatch(r"[a-f0-9]{64}", storage_key):
            raise HTTPException(404)
        db = SessionLocal()
        try:
            row = db.execute(
                text(
                    "SELECT i.name FROM agency_personal_cloud_items i "
                    "JOIN agency_personal_cloud_items p ON p.id = i.parent_id "
                    "WHERE i.owner_id = :oid AND i.storage_key = :skey AND p.name = :fname LIMIT 1"
                ),
                {"oid": int(owner_id), "skey": storage_key, "fname": HIDDEN_CLOUD_FOLDER},
            ).fetchone()
            if not row:
                raise HTTPException(404)
            orig_name = str(row[0] or "image.jpg")
        finally:
            db.close()

        cloud_dir = (UPLOADS_ROOT / "private-cloud" / str(int(owner_id))).resolve()
        fpath = (cloud_dir / storage_key).resolve()
        if cloud_dir not in fpath.parents or not fpath.is_file():
            raise HTTPException(404)
        mime, _ = mimetypes.guess_type(orig_name)
        return FileResponse(str(fpath), media_type=mime or "image/jpeg", headers={"Cache-Control": "public, max-age=86400"})

    @router.get("/api/artist-news-pro/media/{filename}")
    def api_np_media(filename: str):
        clean = Path(filename).name
        if not clean or clean != filename or Path(clean).suffix.lower() not in ALLOWED_IMG_EXTS:
            raise HTTPException(404)
        fpath = (FALLBACK_UPLOAD_DIR / clean).resolve()
        if FALLBACK_UPLOAD_DIR not in fpath.parents or not fpath.is_file():
            raise HTTPException(404)
        mime, _ = mimetypes.guess_type(str(fpath))
        return FileResponse(str(fpath), media_type=mime or "image/jpeg", headers={"Cache-Control": "public, max-age=86400"})

    @router.post("/api/artist-news-pro/{artist_id}/upload-media")
    async def api_np_upload_media(artist_id: int, file: UploadFile = File(...), request: Request = None):
        db = SessionLocal()
        try:
            user = get_current_user(request, db)
            if not _user_can_manage_artist(db, user, artist_id):
                raise HTTPException(403, "Keine Berechtigung.")
            raw = await file.read(MAX_IMG_BYTES + 1)
            if not raw or len(raw) > MAX_IMG_BYTES:
                raise HTTPException(400, "Bild ist leer oder größer als 10 MB.")
            url = _save_image_to_private_cloud(db, int(user.id), file.filename or "bild.jpg", raw)
            return JSONResponse({"ok": True, "url": url})
        finally:
            db.close()

    @router.post("/api/artist-news-pro/{artist_id}/toggle")
    def api_np_toggle(artist_id: int, enabled: str = Form("0"), request: Request = None):
        db = SessionLocal()
        try:
            user = get_current_user(request, db)
            if not _user_can_manage_artist(db, user, artist_id):
                raise HTTPException(403, "Keine Berechtigung.")
            ensure_news_tables(db)
            _ensure_default_category(db, artist_id)
            want = enabled.strip().lower() in ("1", "true", "yes", "on")
            db.execute(
                text("""
                    INSERT INTO agency_newspro_settings (artist_id, enabled, updated_at)
                    VALUES (:aid, :en, NOW())
                    ON CONFLICT (artist_id) DO UPDATE SET enabled = EXCLUDED.enabled, updated_at = NOW()
                """),
                {"aid": artist_id, "en": want},
            )
            db.commit()
            return JSONResponse({"ok": True, "enabled": want})
        finally:
            db.close()

    @router.get("/api/artist-news-pro/{artist_id}/categories")
    def api_np_cats(artist_id: int, request: Request):
        db = SessionLocal()
        try:
            user = get_current_user(request, db)
            if not _user_can_manage_artist(db, user, artist_id):
                raise HTTPException(403)
            return JSONResponse({"ok": True, "categories": _get_categories(db, artist_id)}, headers={"Cache-Control": "no-store"})
        finally:
            db.close()

    @router.post("/api/artist-news-pro/{artist_id}/categories")
    def api_np_add_cat(artist_id: int, name: str = Form(...), request: Request = None):
        db = SessionLocal()
        try:
            user = get_current_user(request, db)
            if not _user_can_manage_artist(db, user, artist_id):
                raise HTTPException(403)
            clean = name.strip()[:100]
            if not clean:
                raise HTTPException(400)
            _ensure_default_category(db, artist_id)
            db.execute(
                text(
                    "INSERT INTO agency_newspro_categories (artist_id, name, slug, is_default) "
                    "VALUES (:aid, :n, :s, FALSE) ON CONFLICT (artist_id, name) DO NOTHING"
                ),
                {"aid": artist_id, "n": clean, "s": _slugify(clean)},
            )
            db.commit()
            return JSONResponse({"ok": True, "categories": _get_categories(db, artist_id)})
        finally:
            db.close()

    @router.post("/api/artist-news-pro/{artist_id}/categories/visibility")
    def api_np_cat_visibility(
        artist_id: int,
        category_id: int = Form(0),
        show_in_filter: str = Form("1"),
        mode: str = Form(""),
        request: Request = None,
    ):
        db = SessionLocal()
        try:
            user = get_current_user(request, db)
            if not _user_can_manage_artist(db, user, artist_id):
                raise HTTPException(403)
            ensure_news_tables(db)
            if mode == "all_on":
                db.execute(
                    text("UPDATE agency_newspro_categories SET show_in_filter = TRUE WHERE artist_id = :aid"),
                    {"aid": int(artist_id)},
                )
            elif mode == "all_off":
                db.execute(
                    text("UPDATE agency_newspro_categories SET show_in_filter = FALSE WHERE artist_id = :aid"),
                    {"aid": int(artist_id)},
                )
            elif category_id:
                want = show_in_filter.strip().lower() in ("1", "true", "yes", "on")
                db.execute(
                    text("UPDATE agency_newspro_categories SET show_in_filter = :vis WHERE id = :cid AND artist_id = :aid"),
                    {"vis": want, "cid": int(category_id), "aid": int(artist_id)},
                )
            db.commit()
            return JSONResponse({"ok": True, "categories": _get_categories(db, artist_id)})
        finally:
            db.close()

    @router.post("/api/artist-news-pro/{artist_id}/categories/delete")
    def api_np_del_cat(artist_id: int, category_id: int = Form(...), request: Request = None):
        db = SessionLocal()
        try:
            user = get_current_user(request, db)
            if not _user_can_manage_artist(db, user, artist_id):
                raise HTTPException(403)
            def_id = _ensure_default_category(db, artist_id)
            if int(category_id) == def_id:
                raise HTTPException(400)
            db.execute(
                text("UPDATE agency_newspro_posts SET category_id = :def_id, category_name = 'Allgemein' WHERE artist_id = :aid AND category_id = :cid"),
                {"def_id": def_id, "aid": artist_id, "cid": int(category_id)},
            )
            db.execute(
                text("DELETE FROM agency_newspro_categories WHERE id = :cid AND artist_id = :aid AND is_default = FALSE"),
                {"cid": int(category_id), "aid": artist_id},
            )
            db.commit()
            return JSONResponse({"ok": True, "categories": _get_categories(db, artist_id)})
        finally:
            db.close()

    # --- Backpanel ---
    @router.get("/agency/artists/{artist_id}/website/blog", response_class=HTMLResponse)
    def artist_blog_backpanel(artist_id: int, request: Request, edit_id: int = 0, msg: str = ""):
        db = SessionLocal()
        try:
            user = get_current_user(request, db)
            if not user:
                return RedirectResponse("/", status_code=303)
            if not _user_can_manage_artist(db, user, artist_id):
                raise HTTPException(403)
            artist = _get_artist_by_id(db, artist_id)
            if not artist:
                raise HTTPException(404)
            content = _render_backpanel(artist, db, edit_post_id=edit_id, msg=msg)
            import main as app_main
            return HTMLResponse(app_main.render_layout(user, db, "artists", content), headers={"Cache-Control": "no-store"})
        finally:
            db.close()

    @router.post("/agency/artists/{artist_id}/website/blog/settings")
    def artist_blog_save_settings(artist_id: int, enabled: str = Form(""), blog_title: str = Form("News & Blog"), intro_text: str = Form(""), request: Request = None):
        db = SessionLocal()
        try:
            user = get_current_user(request, db)
            if not _user_can_manage_artist(db, user, artist_id):
                raise HTTPException(403)
            ensure_news_tables(db)
            _ensure_default_category(db, artist_id)
            db.execute(
                text("""
                    INSERT INTO agency_newspro_settings (artist_id, enabled, blog_title, intro_text, updated_at)
                    VALUES (:aid, :en, :bt, :intro, NOW())
                    ON CONFLICT (artist_id) DO UPDATE SET enabled = EXCLUDED.enabled, blog_title = EXCLUDED.blog_title, intro_text = EXCLUDED.intro_text, updated_at = NOW()
                """),
                {"aid": artist_id, "en": bool(enabled), "bt": blog_title.strip()[:140] or "News & Blog", "intro": intro_text.strip()[:500]},
            )
            db.commit()
        finally:
            db.close()
        return RedirectResponse(f"/agency/artists/{artist_id}/website/blog?msg=Einstellungen+gespeichert", status_code=303)

    @router.post("/agency/artists/{artist_id}/website/blog/save")
    async def artist_blog_save_post(
        artist_id: int,
        post_id: int = Form(0),
        title: str = Form(...),
        category_id: int = Form(0),
        status: str = Form("published"),
        slug: str = Form(""),
        published_at: str = Form(""),
        content_html: str = Form(""),
        excerpt: str = Form(""),
        seo_title: str = Form(""),
        seo_description: str = Form(""),
        seo_keywords: str = Form(""),
        social_title: str = Form(""),
        social_description: str = Form(""),
        featured_image_file: UploadFile = File(None),
        social_image_file: UploadFile = File(None),
        request: Request = None,
    ):
        feat_raw = await featured_image_file.read(MAX_IMG_BYTES + 1) if (featured_image_file and featured_image_file.filename) else b""
        soc_raw = await social_image_file.read(MAX_IMG_BYTES + 1) if (social_image_file and social_image_file.filename) else b""

        db = SessionLocal()
        try:
            user = get_current_user(request, db)
            if not _user_can_manage_artist(db, user, artist_id):
                raise HTTPException(403)
            uploaded_feat = (
                _save_image_to_private_cloud(db, int(user.id), featured_image_file.filename, feat_raw)
                if feat_raw and len(feat_raw) <= MAX_IMG_BYTES else ""
            )
            uploaded_soc = (
                _save_image_to_private_cloud(db, int(user.id), social_image_file.filename, soc_raw)
                if soc_raw and len(soc_raw) <= MAX_IMG_BYTES else ""
            )

            def_id = _ensure_default_category(db, artist_id)
            cid = int(category_id) if category_id else def_id
            crow = db.execute(
                text("SELECT id, name FROM agency_newspro_categories WHERE id = :cid AND artist_id = :aid"),
                {"cid": cid, "aid": artist_id},
            ).fetchone()
            c_id, c_name = (int(crow[0]), str(crow[1])) if crow else (def_id, "Allgemein")
            clean_slug = _slugify(slug or title)
            clean_status = "draft" if status == "draft" else "published"
            pub_dt = None
            if published_at.strip():
                try:
                    pub_dt = datetime.fromisoformat(published_at.strip())
                except ValueError:
                    pub_dt = None

            if post_id and int(post_id) > 0:
                db.execute(
                    text("""
                        UPDATE agency_newspro_posts
                        SET category_id=:cid, category_name=:cname, title=:t, slug=:slug, excerpt=:exc,
                            content_html=:html,
                            featured_image=CASE WHEN :fimg != '' THEN :fimg ELSE featured_image END,
                            seo_title=:st, seo_description=:sd, seo_keywords=:sk,
                            social_title=:soct, social_description=:socd,
                            social_image=CASE WHEN :simg != '' THEN :simg ELSE social_image END,
                            status=:stat, published_at=COALESCE(:pdt, published_at), updated_at=NOW()
                        WHERE id=:pid AND artist_id=:aid
                    """),
                    {"cid": c_id, "cname": c_name, "t": title.strip()[:240], "slug": clean_slug, "exc": excerpt.strip()[:1000],
                     "html": content_html, "fimg": uploaded_feat, "st": seo_title.strip()[:200], "sd": seo_description.strip()[:320],
                     "sk": seo_keywords.strip()[:240], "soct": social_title.strip()[:200], "socd": social_description.strip()[:320],
                     "simg": uploaded_soc, "stat": clean_status, "pdt": pub_dt, "pid": int(post_id), "aid": artist_id},
                )
            else:
                dup = db.execute(
                    text("SELECT 1 FROM agency_newspro_posts WHERE artist_id = :aid AND slug = :s LIMIT 1"),
                    {"aid": artist_id, "s": clean_slug},
                ).fetchone()
                if dup:
                    clean_slug = f"{clean_slug}-{secrets.token_hex(2)}"
                db.execute(
                    text("""
                        INSERT INTO agency_newspro_posts
                        (artist_id, category_id, category_name, title, slug, excerpt, content_html,
                         featured_image, seo_title, seo_description, seo_keywords,
                         social_title, social_description, social_image, status, published_at)
                        VALUES (:aid, :cid, :cname, :t, :slug, :exc, :html, :fimg, :st, :sd, :sk,
                                :soct, :socd, :simg, :stat, COALESCE(:pdt, NOW()))
                    """),
                    {"aid": artist_id, "cid": c_id, "cname": c_name, "t": title.strip()[:240], "slug": clean_slug,
                     "exc": excerpt.strip()[:1000], "html": content_html, "fimg": uploaded_feat,
                     "st": seo_title.strip()[:200], "sd": seo_description.strip()[:320], "sk": seo_keywords.strip()[:240],
                     "soct": social_title.strip()[:200], "socd": social_description.strip()[:320], "simg": uploaded_soc,
                     "stat": clean_status, "pdt": pub_dt},
                )
            db.commit()
        finally:
            db.close()
        return RedirectResponse(f"/agency/artists/{artist_id}/website/blog?msg=Beitrag+gespeichert", status_code=303)

    @router.post("/agency/artists/{artist_id}/website/blog/delete")
    def artist_blog_delete(artist_id: int, post_id: int = Form(...), request: Request = None):
        db = SessionLocal()
        try:
            user = get_current_user(request, db)
            if not _user_can_manage_artist(db, user, artist_id):
                raise HTTPException(403)
            db.execute(text("DELETE FROM agency_newspro_posts WHERE id = :pid AND artist_id = :aid"), {"pid": int(post_id), "aid": artist_id})
            db.commit()
        finally:
            db.close()
        return RedirectResponse(f"/agency/artists/{artist_id}/website/blog?msg=Beitrag+geloescht", status_code=303)

    @router.post("/agency/artists/{artist_id}/website/blog/import-wp")
    async def artist_blog_import_wp(artist_id: int, wp_xml: UploadFile = File(...), request: Request = None):
        xml_bytes = await wp_xml.read(30 * 1024 * 1024)
        db = SessionLocal()
        try:
            user = get_current_user(request, db)
            if not _user_can_manage_artist(db, user, artist_id):
                raise HTTPException(403)
            count, imgs = _import_wp_wxr(db, artist_id, int(user.id), xml_bytes)
        except Exception as exc:
            _safe_rollback(db)
            return RedirectResponse(
                f"/agency/artists/{artist_id}/website/blog?msg=" + urllib.parse.quote(f"Import-Fehler: {exc}"),
                status_code=303,
            )
        finally:
            db.close()
        return RedirectResponse(
            f"/agency/artists/{artist_id}/website/blog?msg=" + urllib.parse.quote(f"{count} Beiträge und {imgs} Bilder in .KuenstlerWebsite importiert!"),
            status_code=303,
        )

    # --- Öffentliche Blog-Seiten & WordPress-Permalink-Support ---
    public_router = APIRouter()

    @public_router.get("/@{slug}/news/", response_class=HTMLResponse)
    def public_blog_index(slug: str, request: Request, kategorie: str = ""):
        from modules import agency_artist_website as aw

        db = SessionLocal()
        try:
            art = _get_artist_by_slug(db, slug)
            if not art:
                raise HTTPException(404)
            settings = _get_settings(db, art["id"])
            if not settings["enabled"]:
                raise HTTPException(404)
            categories = _get_categories(db, art["id"])
            if kategorie.strip():
                rows = db.execute(
                    text(
                        "SELECT p.title, p.slug, p.category_name, p.excerpt, p.content_html, p.featured_image, p.published_at, "
                        "(SELECT COUNT(*) FROM agency_newspro_comments c WHERE c.post_id = p.id) AS ccnt "
                        "FROM agency_newspro_posts p "
                        "WHERE p.artist_id = :aid AND p.status = 'published' AND lower(p.category_name) = lower(:cat) "
                        "ORDER BY p.published_at DESC, p.id DESC LIMIT 100"
                    ),
                    {"aid": art["id"], "cat": kategorie.strip()},
                ).fetchall()
            else:
                rows = db.execute(
                    text(
                        "SELECT p.title, p.slug, p.category_name, p.excerpt, p.content_html, p.featured_image, p.published_at, "
                        "(SELECT COUNT(*) FROM agency_newspro_comments c WHERE c.post_id = p.id) AS ccnt "
                        "FROM agency_newspro_posts p "
                        "WHERE p.artist_id = :aid AND p.status = 'published' "
                        "ORDER BY p.published_at DESC, p.id DESC LIMIT 100"
                    ),
                    {"aid": art["id"]},
                ).fetchall()
        finally:
            db.close()

        root = _public_root(request, art["slug"], art.get("primary_domain", ""))
        base_b = f"{root}/news/"
        aname = art["name"]
        origin = f"{request.headers.get('x-forwarded-proto', request.url.scheme)}://{request.headers.get('x-forwarded-host', request.url.netloc)}"
        visible_cats = [c for c in categories if c.get("show_in_filter", True)]
        if visible_cats:
            chips = f'<a class="np-chip{" is-active" if not kategorie else ""}" href="{base_b}">Alle Kategorien</a>' + "".join(
                f'<a class="np-chip{" is-active" if html.unescape(kategorie).lower() == c["name"].lower() else ""}" href="{base_b}?kategorie={urllib.parse.quote(c["raw_name"])}">{html.escape(c["name"])}</a>'
                for c in visible_cats
            )
            chips_block = f'<div class="np-chips">{chips}</div>'
        else:
            chips_block = ""

        cards = ""
        for r in rows:
            ptitle, pslug, pcat, pexc, phtml, pimg, pdate, ccnt = r
            plain = pexc.strip() if (pexc or "").strip() else re.sub(r"<[^>]+>", " ", str(phtml or ""))
            plain = " ".join(plain.split())
            short = (plain[:125].rstrip() + "…") if len(plain) > 125 else plain
            img_tag = (
                f'<img class="np-card-img" src="{html.escape(_featured_img_url(str(pimg)), quote=True)}" alt="" loading="lazy">'
                if pimg else '<div class="np-card-placeholder" aria-hidden="true">📰</div>'
            )
            cards += f"""
            <a class="np-card" href="{root}/{urllib.parse.quote(str(pslug))}/">
                {img_tag}
                <div class="np-card-body">
                    <span class="np-tag">{html.escape(html.unescape(str(pcat)))}</span>
                    <strong style="font-size:16px;line-height:1.35">{html.escape(str(ptitle))}</strong>
                    <p style="margin:0;font-size:13px;opacity:.8;line-height:1.5">{html.escape(short)}</p>
                    <div style="margin-top:auto;padding-top:6px;display:flex;justify-content:space-between;font-size:11.5px;opacity:.68">
                        <span>{_fmt_dt(pdate)}</span>
                        <span>💬 {int(ccnt or 0)}</span>
                    </div>
                </div>
            </a>"""

        content = f"""
        <style>{BLOG_PUBLIC_CSS}</style>
        <section class="np-wrap">
            <div style="display:flex;justify-content:space-between;align-items:baseline;flex-wrap:wrap;gap:10px;margin-bottom:14px">
                <h1 style="margin:0;font-size:26px">{html.escape(settings['blog_title'])}</h1>
            </div>
            {chips_block}
            <div class="np-grid">{cards or '<p style="opacity:.75">Noch keine veröffentlichten Beiträge.</p>'}</div>
        </section>
        """
        db_hb = SessionLocal()
        try:
            return _render_public_blog_response(aw, aname, root, content, f"{settings['blog_title']} · {aname}", settings["intro_text"], nav_label=settings["blog_title"], origin=origin, db=db_hb, artist_id=art["id"])
        finally:
            db_hb.close()

    def _serve_single_post(slug: str, post_slug: str, request: Request):
        from modules import agency_artist_website as aw

        db = SessionLocal()
        try:
            art = _get_artist_by_slug(db, slug)
            if not art:
                raise HTTPException(404)
            settings = _get_settings(db, art["id"])
            if not settings["enabled"]:
                raise HTTPException(404)
            row = db.execute(
                text(
                    "SELECT id, title, slug, category_name, excerpt, content_html, featured_image, "
                    "seo_title, seo_description, seo_keywords, social_title, social_description, social_image, published_at "
                    "FROM agency_newspro_posts "
                    "WHERE artist_id = :aid AND status = 'published' AND lower(slug) = lower(:ps) LIMIT 1"
                ),
                {"aid": art["id"], "ps": post_slug.strip("/")},
            ).fetchone()
            if not row:
                raise HTTPException(404)
            post_id = int(row[0])
            comments = db.execute(
                text(
                    "SELECT author_name, is_artist, body, created_at "
                    "FROM agency_newspro_comments WHERE post_id = :pid ORDER BY id ASC LIMIT 200"
                ),
                {"pid": post_id},
            ).fetchall()
        finally:
            db.close()

        root = _public_root(request, art["slug"], art.get("primary_domain", ""))
        aname = art["name"]
        origin = f"{request.headers.get('x-forwarded-proto', request.url.scheme)}://{request.headers.get('x-forwarded-host', request.url.netloc)}"
        _, ptitle, pslug, pcat, pexc, phtml, pimg, seo_t, seo_d, seo_kw, soc_t, soc_d, soc_i, pdate = row
        img_url = _featured_img_url(str(pimg)) if pimg else ""
        soc_img_url = _featured_img_url(str(soc_i)) if soc_i else img_url
        img_tag = f'<img class="np-article-img" src="{html.escape(img_url, quote=True)}" alt="">' if img_url else ""
        page_title = str(seo_t).strip() or f"{ptitle} · {aname}"
        page_desc = str(seo_d).strip() or str(pexc).strip() or re.sub(r"<[^>]+>", " ", str(phtml or ""))[:160]

        comment_items = []
        for c in comments:
            art_badge = ' <span class="np-tag" style="margin-left:6px;background:rgba(56,189,248,0.22);color:#93c5fd">🎤 Künstler</span>' if c[1] else ""
            art_cls = " is-artist" if c[1] else ""
            comment_items.append(
                f'<article class="np-comment-card{art_cls}">'
                f'<div style="display:flex;justify-content:space-between;align-items:center;gap:8px;margin-bottom:6px;flex-wrap:wrap">'
                f'<span><strong>{html.escape(str(c[0]))}</strong>{art_badge}</span>'
                f'<span style="font-size:12px;opacity:.7">{_fmt_dt(c[3])}</span></div>'
                f'<div style="white-space:pre-wrap;line-height:1.55;font-size:14.5px">{html.escape(str(c[2]))}</div>'
                f'</article>'
            )
        comments_html = "".join(comment_items) or '<p style="opacity:.75;margin:10px 0 16px">Noch keine Kommentare. Schreibe gerne den ersten Kommentar!</p>'
        comment_ok_box = '<div class="np-ok">✅ Dein Kommentar wurde veröffentlicht!</div>' if request.query_params.get("comment_sent") == "1" else ""

        content = f"""
        <style>{BLOG_PUBLIC_CSS}</style>
        <section class="np-wrap">
            <p style="margin:0 0 14px"><a href="{root}/news/" style="color:var(--accent,#f6b488);text-decoration:none;font-weight:700">← Alle News</a></p>
            <article class="np-article">
                {img_tag}
                <div style="display:flex;gap:10px;align-items:center;flex-wrap:wrap;margin-bottom:10px">
                    <span class="np-tag">{html.escape(html.unescape(str(pcat)))}</span>
                    <span style="font-size:12.5px;opacity:.7">{_fmt_dt(pdate)}</span>
                </div>
                <h1 style="margin:0 0 16px;font-size:28px;line-height:1.25">{html.escape(str(ptitle))}</h1>
                <div class="np-content">{_render_post_content_with_embeds(str(phtml or ""))}</div>
            </article>
            <section class="np-comments" id="kommentare">
                <h2 style="margin:0 0 12px;font-size:20px">💬 Kommentare ({len(comments)})</h2>
                {comment_ok_box}
                {comments_html}
                <div class="np-comment-form">
                    <h3 style="margin:0 0 12px;font-size:16px">✍️ Kommentar schreiben</h3>
                    <form method="post" action="{root}/{urllib.parse.quote(str(pslug))}/kommentar" style="display:grid;gap:12px">
                        <label>Dein Name / Spitzname *
                            <input name="author_name" required maxlength="100" placeholder="z. B. Alex">
                        </label>
                        <label>Dein Kommentar *
                            <textarea name="body" rows="4" required maxlength="3000" placeholder="Was denkst du zu diesem Beitrag?"></textarea>
                        </label>
                        <div><button type="submit" class="button">💬 Kommentar absenden</button></div>
                    </form>
                </div>
            </section>
        </section>
        """
        db_hb = SessionLocal()
        try:
            return _render_public_blog_response(
                aw, aname, root, content, page_title, page_desc,
                image=img_url, nav_label=settings["blog_title"],
                social_title=str(soc_t or "").strip() or page_title,
                social_desc=str(soc_d or "").strip() or page_desc,
                social_image=soc_img_url,
                keywords=str(seo_kw or ""),
                origin=origin,
                db=db_hb,
                artist_id=art["id"],
            )
        finally:
            db_hb.close()

    @public_router.get("/@{slug}/blog")
    @public_router.get("/@{slug}/blog/")
    def public_blog_redirect(slug: str, request: Request):
        root = _public_root(request, slug)
        return RedirectResponse(f"{root}/news/", status_code=301)

    @public_router.get("/@{slug}/blog/{post_slug}")
    @public_router.get("/@{slug}/blog/{post_slug}/")
    def public_blog_post_redirect(slug: str, post_slug: str, request: Request):
        root = _public_root(request, slug)
        return RedirectResponse(f"{root}/{urllib.parse.quote(post_slug.strip('/'))}/", status_code=301)

    @public_router.get("/@{slug}/{year:int}/{month:int}/{day:int}/{post_slug}", response_class=HTMLResponse)
    @public_router.get("/@{slug}/{year:int}/{month:int}/{day:int}/{post_slug}/", response_class=HTMLResponse)
    def public_wp_legacy_ymd(slug: str, year: int, month: int, day: int, post_slug: str, request: Request):
        return _serve_single_post(slug, post_slug, request)

    @public_router.get("/@{slug}/{year:int}/{month:int}/{post_slug}", response_class=HTMLResponse)
    @public_router.get("/@{slug}/{year:int}/{month:int}/{post_slug}/", response_class=HTMLResponse)
    def public_wp_legacy_ym(slug: str, year: int, month: int, post_slug: str, request: Request):
        return _serve_single_post(slug, post_slug, request)

    @public_router.post("/@{slug}/{post_slug}/kommentar")
    @public_router.post("/@{slug}/{post_slug}/kommentar/")
    def public_blog_post_comment(
        slug: str,
        post_slug: str,
        request: Request,
        author_name: str = Form(...),
        body: str = Form(...),
    ):
        db = SessionLocal()
        try:
            art = _get_artist_by_slug(db, slug)
            if not art:
                raise HTTPException(404)
            settings = _get_settings(db, art["id"])
            if not settings["enabled"]:
                raise HTTPException(404)
            prow = db.execute(
                text(
                    "SELECT id, slug FROM agency_newspro_posts "
                    "WHERE artist_id = :aid AND status = 'published' AND lower(slug) = lower(:ps) LIMIT 1"
                ),
                {"aid": art["id"], "ps": post_slug.strip("/")},
            ).fetchone()
            if not prow:
                raise HTTPException(404)
            clean_author = author_name.strip()[:100]
            clean_body = body.strip()[:3000]
            if clean_author and clean_body:
                db.execute(
                    text(
                        "INSERT INTO agency_newspro_comments (post_id, artist_id, author_name, is_artist, body) "
                        "VALUES (:pid, :aid, :aname, FALSE, :b)"
                    ),
                    {"pid": int(prow[0]), "aid": art["id"], "aname": clean_author, "b": clean_body},
                )
                db.commit()
            root = _public_root(request, art["slug"], art.get("primary_domain", ""))
            target_slug = str(prow[1])
        finally:
            db.close()
        return RedirectResponse(f"{root}/{urllib.parse.quote(target_slug)}/?comment_sent=1#kommentare", status_code=303)

    @router.post("/agency/artists/{artist_id}/website/blog/comment-delete")
    def artist_blog_comment_delete(artist_id: int, comment_id: int = Form(...), request: Request = None):
        db = SessionLocal()
        try:
            user = get_current_user(request, db)
            if not _user_can_manage_artist(db, user, artist_id):
                raise HTTPException(403)
            db.execute(
                text("DELETE FROM agency_newspro_comments WHERE id = :cid AND artist_id = :aid"),
                {"cid": int(comment_id), "aid": int(artist_id)},
            )
            db.commit()
        finally:
            db.close()
        return RedirectResponse(f"/agency/artists/{artist_id}/website/blog?msg=Kommentar+geloescht", status_code=303)

    _install_route_hooks(app, SessionLocal, public_blog_index, _serve_single_post)

    app.include_router(router)
    app.include_router(public_router)
    added_routes = app.router.routes[-len(public_router.routes):]
    del app.router.routes[-len(public_router.routes):]
    insert_idx = 0
    for idx, r in enumerate(app.router.routes):
        if getattr(r, "path", "") == "/@{slug}/{page}":
            insert_idx = idx
            break
    for offset, r in enumerate(added_routes):
        app.router.routes.insert(insert_idx + offset, r)
