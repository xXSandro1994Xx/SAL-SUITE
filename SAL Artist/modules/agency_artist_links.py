import ipaddress
import json
import logging
import os
import re
import threading
from datetime import datetime
from html import escape
from urllib.parse import urlencode, urlsplit
from urllib.request import Request as OutboundRequest, build_opener

from fastapi import Depends, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse, Response
from modules.cloud import CLOUD_DIR, user_has_cloud_access
from sqlalchemy import Boolean, Column, ForeignKey, Integer, LargeBinary, String, Text, func, text
from sqlalchemy.exc import IntegrityError


THEMES = {
    "midnight": ("Mitternacht", "#10152c", "#202b51", "#ffffff", "#b8c6ef", "#c3abff", "#271d4b"),
    "sunset": ("Abendrot", "#3b1427", "#6c2341", "#fff5f9", "#ffd7e7", "#ffc4a2", "#51232a"),
    "daylight": ("Tageslicht", "#edf4fc", "#d9e9fb", "#172945", "#3c5175", "#245bd3", "#ffffff"),
}
SLUG_RE = re.compile(r"[a-z0-9]+(?:[-_][a-z0-9]+)*")
SOURCE_RE = re.compile(r"[a-z][a-z0-9_-]{0,39}")
HOST_RE = re.compile(r"(?:[a-z0-9](?:[a-z0-9-]*[a-z0-9])?\.)+[a-z][a-z0-9-]*[a-z0-9]")
MAX_SOURCES = 100
PUBLIC_HEADERS = {
    "Cache-Control": "no-store",
    "Referrer-Policy": "no-referrer",
    "X-Content-Type-Options": "nosniff",
}

SOCIAL_LABELS = {
    "instagram": ("Instagram", "📸"),
    "tiktok": ("TikTok", "🎵"),
    "youtube": ("YouTube", "▶️"),
    "spotify": ("Spotify", "🎧"),
    "apple_music": ("Apple Music", ""),
    "facebook": ("Facebook", "f"),
    "x": ("X", "𝕏"),
    "twitter": ("X / Twitter", "𝕏"),
    "soundcloud": ("SoundCloud", "☁️"),
    "twitch": ("Twitch", "🎮"),
    "threads": ("Threads", "@"),
    "linkedin": ("LinkedIn", "in"),
    "website": ("Website", "🌐"),
    "sal_video": ("SAL Videos", "🎬"),
    "sal_music": ("SAL Music", "♫"),
    "sal_social": ("SAL Social", "💬"),
}

_GEO_CACHE: dict[str, tuple[str, str, str]] = {}
_GEO_LOCK = threading.Lock()


def clean_slug(value):
    slug = value.strip().lower().lstrip("@")
    if not 2 <= len(slug) <= 64 or not SLUG_RE.fullmatch(slug):
        raise HTTPException(422, "Nutze für den Linknamen 2 bis 64 Zeichen aus a–z, 0–9, Bindestrich oder Unterstrich.")
    return slug


def destination(value):
    value = value.strip()
    try:
        parts = urlsplit(value)
        valid = (parts.scheme == "https" and parts.hostname and parts.username is None
                 and parts.password is None and (parts.port is None or parts.port > 0)
                 and not any(char.isspace() or char == "\\" for char in value))
    except ValueError:
        valid = False
    if not valid:
        raise HTTPException(422, "Bitte eine vollständige HTTPS-Zieladresse ohne Zugangsdaten angeben.")
    return value


def referrer_host(value):
    try:
        parts = urlsplit(value)
        host = (parts.hostname or "").rstrip(".").lower()
        if parts.scheme not in {"https", "http"} or len(host) > 120 or not HOST_RE.fullmatch(host):
            return ""
        try:
            ipaddress.ip_address(host)
        except ValueError:
            return host
    except ValueError:
        pass
    return ""


def clean_referrer(value: str) -> str:
    raw = (value or "").strip()
    if not raw:
        return ""
    try:
        parts = urlsplit(raw)
        if parts.scheme in {"http", "https"} and parts.hostname:
            base = f"{parts.scheme}://{parts.hostname}{parts.path or ''}"
            return base[:480]
    except ValueError:
        pass
    return ""


def extract_client_ip(request: Request) -> str:
    for header in ("cf-connecting-ip", "x-forwarded-for", "x-real-ip"):
        raw = request.headers.get(header, "").strip()
        if raw:
            cand = raw.split(",", 1)[0].strip()
            try:
                ipaddress.ip_address(cand)
                return cand
            except ValueError:
                pass
    if request.client and request.client.host:
        return request.client.host
    return ""


def extract_header_geo(request: Request) -> tuple[str, str, str]:
    country = (
        request.headers.get("cf-ipcountry")
        or request.headers.get("x-vercel-ip-country")
        or request.headers.get("x-geo-country")
        or request.headers.get("x-country-code")
        or ""
    ).strip()[:100]
    if country.upper() in {"XX", "T1"}:
        country = ""
    region = (
        request.headers.get("cf-region")
        or request.headers.get("x-vercel-ip-country-region")
        or request.headers.get("x-geo-region")
        or ""
    ).strip()[:120]
    city = (
        request.headers.get("cf-ipcity")
        or request.headers.get("x-vercel-ip-city")
        or request.headers.get("x-geo-city")
        or ""
    ).strip()[:120]
    return country, region, city


def _is_public_ip(ip_str: str) -> bool:
    try:
        ip_obj = ipaddress.ip_address(ip_str)
        return not (ip_obj.is_private or ip_obj.is_loopback or ip_obj.is_reserved or ip_obj.is_link_local or ip_obj.is_multicast)
    except ValueError:
        return False


def lookup_ip_geo_cached(ip_str: str) -> tuple[str, str, str] | None:
    if not ip_str or not _is_public_ip(ip_str):
        return ("Lokal / Intern", "", "") if ip_str else ("", "", "")
    with _GEO_LOCK:
        return _GEO_CACHE.get(ip_str)


def _fetch_ip_geo_async(ip_str: str, log_id: int, get_db, LinkClickLog):
    try:
        url = f"http://ip-api.com/json/{ip_str}?fields=status,country,regionName,city&lang=de"
        req = OutboundRequest(url, headers={"User-Agent": "SAL-Agency/1.0", "Accept": "application/json"})
        with build_opener().open(req, timeout=2.5) as resp:
            data = json.loads(resp.read(32768))
        if isinstance(data, dict) and data.get("status") == "success":
            country = str(data.get("country") or "")[:100]
            region = str(data.get("regionName") or "")[:120]
            city = str(data.get("city") or "")[:120]
            with _GEO_LOCK:
                if len(_GEO_CACHE) > 2000:
                    _GEO_CACHE.clear()
                _GEO_CACHE[ip_str] = (country, region, city)
            gen = get_db()
            try:
                db = next(gen)
                row = db.get(LinkClickLog, log_id)
                if row:
                    row.country = country
                    row.region = region
                    row.city = city
                    db.commit()
            finally:
                try:
                    gen.close()
                except Exception:
                    pass
    except Exception:
        pass


def traffic_source(request, *, follow=False):
    marketing = request.query_params.get("utm_source", "").strip().lower()
    if SOURCE_RE.fullmatch(marketing):
        return "utm:" + marketing
    url = request.headers.get("referer", "")
    if follow:
        url = request.query_params.get("origin", url)
    host = referrer_host(url)
    public_host = referrer_host(os.getenv("SAL_PUBLIC_URL", ""))
    req_host = (request.headers.get("host", "").split(":", 1)[0].strip().lower() or (request.url.hostname or ""))
    if host and host not in {req_host, public_host}:
        return "host:" + host
    return "direct"


def source_query(source, raw_ref=""):
    params = {}
    if source.startswith("utm:"):
        params["utm_source"] = source[4:]
    elif source.startswith("host:"):
        params["origin"] = raw_ref or ("https://" + source[5:])
    elif raw_ref:
        params["origin"] = raw_ref
    return ("?" + urlencode(params)) if params else ""


def manager_form(action, content, button, *, upload=False):
    enctype = ' enctype="multipart/form-data"' if upload else ''
    return f'<form method="post" action="{action}"{enctype} style="display:grid;gap:10px;max-width:680px">{content}<button type="submit" style="width:fit-content">{button}</button></form>'


def page_markup(artist, listing, links, source, image="", *, raw_ref="", socials=(), go_prefix=""):
    palette = THEMES.get(listing.theme, THEMES["midnight"])
    _, backdrop, accent, text_color, subtle, button, button_text = palette
    suffix = escape(source_query(source, raw_ref), quote=True)
    go_base = go_prefix or f"/@{listing.slug}/go"
    buttons = "".join(
        f'<li><a class="link-btn" href="{escape(go_base, quote=True)}/{link.id}{suffix}">{escape(link.label)}</a></li>'
        for link in links
    )
    description = f'<p class="bio-short">{escape(listing.description)}</p>' if listing.description else ""
    initial = escape("".join(word[0] for word in artist.name.split()[:2]).upper())
    mark = (
        f'<img class="artist-mark" src="{escape(image, quote=True)}" alt="{escape(artist.name)}">'
        if image else f'<div class="artist-mark" aria-hidden="true">{initial}</div>'
    )
    about_text = (getattr(listing, "about_text", "") or "").strip()
    about_title = (getattr(listing, "about_title", "") or "Über mich").strip() or "Über mich"
    about_block = ""
    if about_text:
        about_block = (
            '<div class="about-top">'
            f'<details class="about-drawer"><summary class="about-btn">ℹ️ {escape(about_title)}</summary>'
            f'<div class="about-card"><h2>{escape(about_title)}</h2><p>{escape(about_text)}</p></div>'
            '</details></div>'
        )
    social_html = ""
    if socials:
        s_items = "".join(
            f'<a class="social-pill" href="{escape(s_url, quote=True)}" target="_blank" rel="noopener noreferrer" title="{escape(s_label)}">'
            f'<span aria-hidden="true">{s_icon}</span><span>{escape(s_label)}</span></a>'
            for s_label, s_icon, s_url in socials
        )
        social_html = f'<nav class="social-row" aria-label="Social Media">{s_items}</nav>'
    return f"""<!doctype html>
<html lang="de"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>{escape(listing.title)} · {escape(artist.name)}</title><style>
:root{{color-scheme:light;background:{backdrop};color:{text_color};font:16px/1.55 system-ui,sans-serif}}
*{{box-sizing:border-box}}
body{{margin:0;min-height:100vh;background:radial-gradient(ellipse at top,{accent},transparent 85%)}}
main{{max-width:580px;margin:auto;padding:clamp(24px,6vh,68px) 20px 56px;text-align:center;overflow-wrap:anywhere}}
.about-top{{display:flex;justify-content:center;margin:0 0 22px}}
.about-drawer{{width:100%;max-width:520px}}
.about-btn{{list-style:none;display:inline-flex;align-items:center;justify-content:center;gap:6px;padding:9px 18px;border-radius:999px;border:1px solid {subtle};background:{accent};color:{text_color};font-weight:700;font-size:.92rem;cursor:pointer;transition:transform .14s ease,opacity .14s ease}}
.about-btn::-webkit-details-marker{{display:none}}
.about-btn:hover{{transform:translateY(-1px);opacity:.94}}
.about-card{{margin:14px auto 0;padding:18px 20px;border-radius:16px;border:1px solid {subtle};background:{backdrop};text-align:left;box-shadow:0 16px 40px #0004}}
.about-card h2{{margin:0 0 8px;font-size:1.15rem}}
.about-card p{{margin:0;color:{subtle};white-space:pre-wrap;font-size:.95rem;line-height:1.6}}
.artist-mark{{display:grid;place-items:center;width:116px;height:116px;margin:0 auto 16px;border:3px solid {subtle};border-radius:50%;background:{accent};font-size:2rem;font-weight:800;box-shadow:0 14px 36px #0004}}
img.artist-mark{{object-fit:cover}}
h1{{margin:2px 0 8px;font-size:clamp(1.85rem,6.5vw,2.75rem);line-height:1.1;letter-spacing:-0.025em}}
.artist-name{{margin:0 0 4px;font-weight:700;color:{subtle};font-size:.95rem;letter-spacing:.04em;text-transform:uppercase}}
.bio-short{{margin:10px auto 0;color:{subtle};white-space:pre-wrap;max-width:46ch;font-size:1rem}}
.social-row{{display:flex;flex-wrap:wrap;justify-content:center;gap:8px;margin:18px auto 0;max-width:520px}}
.social-pill{{display:inline-flex;align-items:center;gap:6px;padding:7px 13px;border-radius:999px;border:1px solid {subtle};background:{accent};color:{text_color};text-decoration:none;font-size:.86rem;font-weight:700;transition:transform .14s ease}}
.social-pill:hover{{transform:translateY(-2px)}}
ul.link-items{{margin:26px 0 0;padding:0;list-style:none;display:grid;gap:12px}}
a.link-btn{{display:block;padding:15px 18px;border-radius:14px;background:{button};color:{button_text};text-decoration:none;font-weight:750;font-size:1.02rem;box-shadow:0 8px 22px #0003;transition:transform .14s ease,filter .14s ease}}
a.link-btn:hover{{transform:translateY(-2px);filter:brightness(1.04)}}
a:focus-visible,summary:focus-visible{{outline:3px solid {text_color};outline-offset:4px}}
</style></head><body><main>
{about_block}
{mark}
<p class="artist-name">{escape(artist.name)}</p>
<h1>{escape(listing.title)}</h1>
{description}
{social_html}
<ul class="link-items">{buttons}</ul>
</main></body></html>"""


def install_artist_links(app, base, get_db, editor, portal_page, Artist, workspace=None, ArtistContent=None, ArtistProfile=None, prepare_image=None):
    class LinkList(base):
        __tablename__ = "agency_artist_link_lists"
        id = Column(Integer, primary_key=True)
        artist_id = Column(Integer, ForeignKey(Artist.id, ondelete="CASCADE"), nullable=False, index=True)
        title = Column(String(120), nullable=False)
        slug = Column(String(64), nullable=False, unique=True)
        description = Column(Text, nullable=False, default="")
        about_title = Column(String(120), nullable=False, default="Über mich")
        about_text = Column(Text, nullable=False, default="")
        show_socials = Column(Boolean, nullable=False, default=True)
        theme = Column(String(24), nullable=False, default="midnight")
        published = Column(Boolean, nullable=False, default=False)

    class ListLink(base):
        __tablename__ = "agency_artist_list_links"
        id = Column(Integer, primary_key=True)
        list_id = Column(Integer, ForeignKey(LinkList.id, ondelete="CASCADE"), nullable=False, index=True)
        label = Column(String(100), nullable=False)
        url = Column(String(2048), nullable=False)
        position = Column(Integer, nullable=False, default=10)
        active = Column(Boolean, nullable=False, default=True)

    class LinkListImage(base):
        __tablename__ = "agency_artist_link_list_images"
        list_id = Column(Integer, ForeignKey(LinkList.id, ondelete="CASCADE"), primary_key=True)
        image = Column(LargeBinary, nullable=False)

    class LinkListCloudImage(base):
        __tablename__ = "agency_link_list_cloud_images"
        list_id = Column(Integer, ForeignKey(LinkList.id, ondelete="CASCADE"), primary_key=True)
        item_id = Column(Integer, ForeignKey("cloud_items.id"), nullable=False, index=True)

    class LinkTraffic(base):
        __tablename__ = "agency_artist_link_traffic"
        link_id = Column(Integer, ForeignKey(ListLink.id, ondelete="CASCADE"), primary_key=True)
        source = Column(String(128), primary_key=True)
        clicks = Column(Integer, nullable=False)

    class LinkClickLog(base):
        __tablename__ = "agency_artist_link_click_logs"
        id = Column(Integer, primary_key=True)
        list_id = Column(Integer, ForeignKey(LinkList.id, ondelete="CASCADE"), nullable=False, index=True)
        link_id = Column(Integer, ForeignKey(ListLink.id, ondelete="CASCADE"), nullable=False, index=True)
        ip_address = Column(String(64), nullable=False, default="")
        country = Column(String(100), nullable=False, default="")
        region = Column(String(120), nullable=False, default="")
        city = Column(String(120), nullable=False, default="")
        referrer = Column(String(500), nullable=False, default="")
        source = Column(String(128), nullable=False, default="direct")
        user_agent = Column(String(255), nullable=False, default="")
        clicked_at = Column(String(32), nullable=False, default="")

    _links_schema_done = {"done": False}

    def ensure_links_schema(db):
        if _links_schema_done["done"]:
            return
        bind = db.get_bind()
        try:
            base.metadata.create_all(bind=bind)
        except Exception:
            pass
        stmts = (
            "ALTER TABLE agency_artist_link_lists ADD COLUMN IF NOT EXISTS about_title VARCHAR(120) DEFAULT 'Über mich'",
            "ALTER TABLE agency_artist_link_lists ADD COLUMN IF NOT EXISTS about_text TEXT DEFAULT ''",
            "ALTER TABLE agency_artist_link_lists ADD COLUMN IF NOT EXISTS show_socials BOOLEAN DEFAULT TRUE",
            "UPDATE agency_artist_link_lists SET about_title = COALESCE(NULLIF(about_title, ''), 'Über mich'), about_text = COALESCE(about_text, ''), show_socials = COALESCE(show_socials, TRUE) WHERE about_title IS NULL OR about_text IS NULL OR show_socials IS NULL",
        )
        try:
            with bind.connect() as conn:
                for stmt in stmts:
                    try:
                        conn.execute(text(stmt))
                        conn.commit()
                    except Exception:
                        try:
                            conn.rollback()
                        except Exception:
                            pass
            _links_schema_done["done"] = True
        except Exception:
            logging.getLogger(__name__).exception("ensure_links_schema failed")

    def artist_website_slug(db, artist_id: int) -> str:
        ws_table = base.metadata.tables.get("agency_artist_websites")
        if ws_table is not None and "slug" in ws_table.c:
            try:
                row = db.execute(
                    ws_table.select().where(ws_table.c.artist_id == artist_id)
                ).mappings().first()
                if row and str(row.get("slug") or "").strip():
                    return str(row["slug"]).strip()
            except Exception:
                pass
        art = db.get(Artist, artist_id)
        if art and getattr(art, "name", ""):
            return clean_slug(art.name)
        return f"artist-{artist_id}"

    def artist_primary_origin(db, artist_id: int, fallback_origin: str) -> str:
        ws_table = base.metadata.tables.get("agency_artist_websites")
        if ws_table is not None and "primary_domain" in ws_table.c:
            try:
                row = db.execute(
                    ws_table.select().where(ws_table.c.artist_id == artist_id)
                ).mappings().first()
                if row:
                    pd = str(row.get("primary_domain") or "").strip().lower().rstrip(".")
                    if pd and HOST_RE.fullmatch(pd):
                        return f"https://{pd}"
            except Exception:
                pass
        base_artist = (os.getenv("SAL_ARTIST_PUBLIC_URL") or "").strip().rstrip("/")
        if base_artist:
            return base_artist
        pub = (os.getenv("SAL_PUBLIC_URL") or "").strip().rstrip("/")
        if pub:
            return f"{pub}/ARTIST"
        return fallback_origin.rstrip("/")

    def _has_custom_domain(db, artist_id: int) -> str:
        ws_table = base.metadata.tables.get("agency_artist_websites")
        if ws_table is not None and "primary_domain" in ws_table.c:
            try:
                row = db.execute(
                    ws_table.select().where(ws_table.c.artist_id == artist_id)
                ).mappings().first()
                if row:
                    pd = str(row.get("primary_domain") or "").strip().lower().rstrip(".")
                    if pd and HOST_RE.fullmatch(pd):
                        return pd
            except Exception:
                pass
        return ""

    def public_link_url(db, artist_id: int, slug: str, fallback_origin: str = "") -> str:
        pd = _has_custom_domain(db, artist_id)
        if pd:
            return f"https://{pd}/@{slug}"
        origin = artist_primary_origin(db, artist_id, fallback_origin)
        aslug = artist_website_slug(db, artist_id)
        return f"{origin}/@{aslug}/@{slug}" if origin else f"/@{aslug}/@{slug}"

    def artist_social_profiles(db, artist_id: int) -> list[tuple[str, str, str]]:
        out = []
        seen_urls = set()
        profile = db.get(ArtistProfile, artist_id) if ArtistProfile is not None else None
        content = db.get(ArtistContent, artist_id) if ArtistContent is not None else None
        if content and isinstance(content.links, dict):
            platforms = content.links.get("platforms") or {}
            if isinstance(platforms, dict):
                for key, raw_url in platforms.items():
                    if not isinstance(raw_url, str) or not raw_url.strip().startswith("https://"):
                        continue
                    url = raw_url.strip()
                    if url in seen_urls:
                        continue
                    seen_urls.add(url)
                    label, icon = SOCIAL_LABELS.get(key.lower(), (key.replace("_", " ").title(), "🔗"))
                    out.append((label, icon, url))
            additional = content.links.get("additional") or []
            if isinstance(additional, list):
                for item in additional:
                    if isinstance(item, (list, tuple)) and len(item) >= 2:
                        lbl, raw_url = str(item[0]).strip(), str(item[1]).strip()
                        if raw_url.startswith("https://") and raw_url not in seen_urls:
                            seen_urls.add(raw_url)
                            out.append((lbl or "Link", "🔗", raw_url))
        if profile and getattr(profile, "website", "") and str(profile.website).strip().startswith("https://"):
            wurl = str(profile.website).strip()
            if wurl not in seen_urls:
                out.append(("Website", "🌐", wurl))
        return out

    def cloud_image(db, user, item_id):
        if not item_id:
            return None
        table = base.metadata.tables["cloud_items"]
        item = db.execute(table.select().where(table.c.id == item_id)).first()
        if not item or item.is_folder or not user_has_cloud_access(item, user):
            raise HTTPException(403, "Kein Zugriff auf das Mediathek-Bild.")
        if os.path.splitext(item.name)[1].lower() not in {".jpg", ".jpeg", ".png", ".webp"}:
            raise HTTPException(422, "Bitte ein JPG-, PNG- oder WebP-Bild auswählen.")
        path = os.path.join(CLOUD_DIR, f"{item.id}_{item.name}")
        try:
            with open(path, "rb") as source:
                prepare_image(UploadFile(file=source, filename=item.name))
        except OSError as exc:
            raise HTTPException(404, "Mediathek-Bild nicht gefunden.") from exc
        return item

    def artist_record(db, artist_id):
        artist = db.get(Artist, artist_id)
        if not artist:
            raise HTTPException(404)
        return artist

    def manage_path(artist_id):
        return f"/agency/artists/{artist_id}/link-lists"

    def get_list(db, artist_id, list_id):
        listing = db.query(LinkList).filter_by(artist_id=artist_id, id=list_id).first()
        if not listing:
            raise HTTPException(404)
        return listing

    def ordered_links(db, list_id):
        return db.query(ListLink).filter_by(list_id=list_id).order_by(ListLink.position, ListLink.id)

    def back_to_artist(artist_id, notice, **extra):
        params = {"notice": notice}
        params.update({k: v for k, v in extra.items() if v is not None and v != ""})
        return RedirectResponse(f"{manage_path(artist_id)}?{urlencode(params)}", status_code=303)

    def list_fields(db, artist_id, origin_preview, record=None):
        current_theme = record.theme if record else "midnight"
        options = "".join(
            f'<option value="{key}"{" selected" if key == current_theme else ""}>{theme[0]}</option>'
            for key, theme in THEMES.items()
        )
        title = escape(record.title, quote=True) if record else ""
        slug = escape(record.slug, quote=True) if record else ""
        description = escape(record.description) if record else ""
        about_title = escape(getattr(record, "about_title", "Über mich") or "Über mich", quote=True) if record else "Über mich"
        about_text = escape(getattr(record, "about_text", "") or "") if record else ""
        show_socials_chk = " checked" if (record is None or getattr(record, "show_socials", True)) else ""
        pub_chk = " checked" if (record is None or record.published) else ""
        logo_preview = ""
        if record:
            has_own = bool(db.get(LinkListImage, record.id) or db.get(LinkListCloudImage, record.id))
            if has_own:
                logo_preview = (
                    f'<div style="display:flex;align-items:center;gap:12px">'
                    f'<img src="/agency/artists/{artist_id}/link-lists/{record.id}/logo" alt="" '
                    f'style="width:72px;height:72px;border-radius:50%;object-fit:cover;border:2px solid #cbd5e1">'
                    '<small style="color:#475569">Aktuelles rundes Logo</small></div>'
                )
        return (
            f'<label>Titel der Linkliste<input name="title" maxlength="120" value="{title}" placeholder="z. B. Empathic Leon · Alle Links" required></label>'
            f'<label>LINK_NAME (Adresse: <code>{escape(origin_preview)}/@LINK_NAME</code>)<input name="slug" maxlength="64" value="{slug}" placeholder="links" required></label>'
            f'{logo_preview}'
            '<label>Rundes Logo hochladen (JPG, PNG oder WebP — optional, sonst Künstlerbild)<input type="file" name="image" accept="image/jpeg,image/png,image/webp" data-cloud-reference="cloud_image_id"></label>'
            + ('<label class="check"><input type="checkbox" name="remove_image" value="true"> Eigenes Logo entfernen und Künstlerbild verwenden</label>' if record else '')
            + f'<label>Kurzbeschreibung (direkt unter dem runden Logo)<textarea name="description" rows="2" maxlength="500" placeholder="Kurzer Satz über dich oder dieses Release …">{description}</textarea></label>'
            f'<label>„Über mich“-Button Beschriftung (ganz oben)<input name="about_title" maxlength="120" value="{about_title}" placeholder="Über mich"></label>'
            f'<label>„Über mich“-Text (längerer Text, öffnet beim Klick auf den Button oben)<textarea name="about_text" rows="5" maxlength="8000" placeholder="Ausführliche Biografie oder Infos …">{about_text}</textarea></label>'
            f'<label class="check"><input type="checkbox" name="show_socials" value="true"{show_socials_chk}> Social-Media-Profile des Künstlers unter der Kurzbeschreibung anzeigen</label>'
            f'<label>Design-Theme<select name="theme">{options}</select></label>'
            f'<label class="check"><input type="checkbox" name="published" value="true"{pub_chk}> Öffentlich anzeigen</label>'
        )

    def link_fields(record=None):
        label = escape(record.label, quote=True) if record else ""
        url = escape(record.url, quote=True) if record else ""
        position = record.position if record else 10
        checked = "" if record and not record.active else " checked"
        return (
            f'<label>Bezeichnung<input name="label" maxlength="100" value="{label}" placeholder="z. B. Neues Album auf Spotify" required></label>'
            f'<label>Zieladresse (HTTPS)<input type="url" name="url" maxlength="2048" value="{url}" placeholder="https://" required></label>'
            f'<label>Reihenfolge<input type="number" name="position" min="0" max="999" value="{position}" required></label>'
            f'<label class="check"><input type="checkbox" name="active" value="true"{checked}> Aktiv anzeigen</label>'
        )

    def assign_list(record, title, slug, description, about_title, about_text, show_socials, theme, published):
        if not title.strip() or theme not in THEMES:
            raise HTTPException(422, "Bitte einen Titel und ein verfügbares Design auswählen.")
        record.title = title.strip()
        record.slug = clean_slug(slug)
        record.description = description.strip()
        record.about_title = (about_title.strip() or "Über mich")[:120]
        record.about_text = about_text.strip()[:8000]
        record.show_socials = bool(show_socials)
        record.theme = theme
        record.published = bool(published)

    def save_list(db, listing):
        db.add(listing)
        try:
            db.commit()
        except IntegrityError:
            db.rollback()
            return False
        return True

    def assign_link(record, label, url, position, active):
        if not label.strip():
            raise HTTPException(422, "Bitte einen Linknamen angeben.")
        record.label = label.strip()
        record.url = destination(url)
        record.position = position
        record.active = active

    def _render_public_listing(db, listing, artist, request: Request, *, use_at_routes: bool = True):
        links = ordered_links(db, listing.id).filter(ListLink.active.is_(True)).all()
        saved_image = db.get(LinkListImage, listing.id)
        artist_content = db.get(ArtistContent, artist.id) if ArtistContent is not None else None
        profile = db.get(ArtistProfile, artist.id) if ArtistProfile is not None else None
        img_path = f"/@{listing.slug}/bild" if use_at_routes else f"/artist-links/{listing.slug}/bild"
        image = img_path if saved_image or db.get(LinkListCloudImage, listing.id) or (artist_content and artist_content.image_kind) else ""
        if not image and profile and profile.photo_url:
            try:
                image = destination(profile.photo_url)
            except HTTPException:
                pass
        socials = artist_social_profiles(db, artist.id) if getattr(listing, "show_socials", True) else ()
        src = traffic_source(request)
        raw_ref = clean_referrer(request.headers.get("referer", ""))
        go_prefix = f"/@{listing.slug}/go" if use_at_routes else f"/artist-links/{listing.slug}/go"
        return HTMLResponse(
            page_markup(artist, listing, links, src, image, raw_ref=raw_ref, socials=socials, go_prefix=go_prefix),
            headers={
                **PUBLIC_HEADERS,
                "Content-Security-Policy": "default-src 'none'; img-src 'self' https:; style-src 'unsafe-inline'; base-uri 'none'; frame-ancestors 'none'",
            },
        )

    def _serve_listing_image(db, listing):
        image = db.get(LinkListImage, listing.id)
        linked = db.get(LinkListCloudImage, listing.id)
        if linked:
            table = base.metadata.tables["cloud_items"]
            item = db.execute(table.select().where(table.c.id == linked.item_id)).first()
            path = os.path.join(CLOUD_DIR, f"{item.id}_{item.name}") if item and not item.is_folder else ""
            media_type = {".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png", ".webp": "image/webp"}.get(os.path.splitext(item.name)[1].lower()) if item else None
            if not media_type or not os.path.isfile(path):
                raise HTTPException(404)
            return FileResponse(path, media_type=media_type, headers=PUBLIC_HEADERS)
        content = db.get(ArtistContent, listing.artist_id) if ArtistContent is not None else None
        refs = base.metadata.tables.get("agency_artist_cloud_images")
        profile_ref = db.execute(refs.select().where(refs.c.artist_id == listing.artist_id)).first() if refs is not None and not image else None
        if profile_ref:
            table = base.metadata.tables["cloud_items"]
            item = db.execute(table.select().where(table.c.id == profile_ref.item_id)).first()
            path = os.path.join(CLOUD_DIR, f"{item.id}_{item.name}") if item and not item.is_folder else ""
            media_type = {".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png", ".webp": "image/webp"}.get(os.path.splitext(item.name)[1].lower()) if item else None
            if not media_type or not os.path.isfile(path):
                raise HTTPException(404)
            return FileResponse(path, media_type=media_type, headers=PUBLIC_HEADERS)
        data = image.image if image else (content.image if content else None)
        if not data:
            raise HTTPException(404)
        return Response(data, media_type="image/webp", headers=PUBLIC_HEADERS)

    def _record_and_redirect(db, slug: str, link_id: int, request: Request):
        ensure_links_schema(db)
        row = (
            db.query(ListLink, LinkList)
            .join(LinkList, LinkList.id == ListLink.list_id)
            .join(Artist, Artist.id == LinkList.artist_id)
            .filter(
                LinkList.slug == slug.lower(),
                LinkList.published.is_(True),
                ListLink.active.is_(True),
                ListLink.id == link_id,
            )
            .first()
        )
        if not row:
            raise HTTPException(404)
        link, listing = row
        url = link.url
        source = traffic_source(request, follow=True)
        traffic = db.query(LinkTraffic).filter_by(link_id=link.id)
        if source != "direct" and not traffic.filter_by(source=source).first() and traffic.count() >= MAX_SOURCES:
            source = "other"
        bucket = traffic.filter_by(source=source)
        if not bucket.update({LinkTraffic.clicks: LinkTraffic.clicks + 1}, synchronize_session=False):
            db.add(LinkTraffic(link_id=link.id, source=source, clicks=1))

        ip_addr = extract_client_ip(request)
        country, region, city = extract_header_geo(request)
        need_geo_async = False
        if not country and ip_addr:
            cached = lookup_ip_geo_cached(ip_addr)
            if cached is not None:
                country, region, city = cached
            elif _is_public_ip(ip_addr):
                need_geo_async = True
        raw_origin = request.query_params.get("origin", "") or request.headers.get("referer", "")
        ref_clean = clean_referrer(raw_origin)
        if not ref_clean and source.startswith("utm:"):
            ref_clean = f"UTM: {source[4:]}"
        elif not ref_clean and source.startswith("host:"):
            ref_clean = f"https://{source[5:]}"
        ua = (request.headers.get("user-agent") or "")[:250]
        log_row = LinkClickLog(
            list_id=listing.id,
            link_id=link.id,
            ip_address=ip_addr[:64],
            country=country,
            region=region,
            city=city,
            referrer=ref_clean[:500],
            source=source[:128],
            user_agent=ua,
            clicked_at=datetime.utcnow().strftime("%Y-%m-%d %H:%M:%S"),
        )
        db.add(log_row)
        db.commit()
        if need_geo_async and log_row.id:
            threading.Thread(
                target=_fetch_ip_geo_async,
                args=(ip_addr, log_row.id, get_db, LinkClickLog),
                daemon=True,
            ).start()
        return RedirectResponse(url, status_code=302, headers=PUBLIC_HEADERS)

    class ArtistLinks:
        def public_links(self, db, artist_id):
            ensure_links_schema(db)
            return [
                (entry.title, public_link_url(db, artist_id, entry.slug))
                for entry in db.query(LinkList).filter_by(artist_id=artist_id, published=True).order_by(LinkList.id)
            ]

        def render_public_by_slug(self, db, slug: str, request: Request, artist_id: int | None = None):
            ensure_links_schema(db)
            q = (db.query(LinkList, Artist)
                 .join(Artist, Artist.id == LinkList.artist_id)
                 .filter(LinkList.slug == slug.lower(), LinkList.published.is_(True)))
            if artist_id is not None:
                entry = q.filter(LinkList.artist_id == artist_id).first() or q.first()
            else:
                entry = q.first()
            if not entry:
                return None
            listing, artist = entry
            return _render_public_listing(db, listing, artist, request, use_at_routes=True)

        def serve_image_by_slug(self, db, slug: str):
            ensure_links_schema(db)
            listing = db.query(LinkList).filter_by(slug=slug.lower(), published=True).first()
            if not listing:
                return None
            return _serve_listing_image(db, listing)

        def follow_by_slug(self, db, slug: str, link_id: int, request: Request):
            return _record_and_redirect(db, slug, link_id, request)

        def controls(self, db, artist_id, *, editable):
            entries = "".join(
                f'<li><a href="{escape(url, quote=True)}" target="_blank" rel="noopener">{escape(title)}</a></li>'
                for title, url in self.public_links(db, artist_id)
            )
            if not entries and not editable:
                return ""
            summary = f"<ul>{entries}</ul>" if entries else "<p>Keine veröffentlichten Linklisten.</p>"
            return f'<section id="artist-link-lists"><h3>Öffentliche Linklisten</h3>{summary}</section>'

        def manager(self, db, artist_id, request_origin, *, edit_id: int | None = None, stats_id: int | None = None, create_new: bool = False):
            ensure_links_schema(db)
            path = manage_path(artist_id)
            origin_preview = artist_primary_origin(db, artist_id, request_origin)

            # 1. Erstellen-Ansicht
            if create_new:
                return (
                    f'<p><a class="btn" href="{path}">← Zurück zur Linklisten-Übersicht</a></p>'
                    '<h2>Neue Linkliste erstellen</h2>'
                    + manager_form(path, list_fields(db, artist_id, origin_preview), "Linkliste erstellen", upload=True)
                )

            # 2. Statistik-Ansicht
            if stats_id:
                listing = get_list(db, artist_id, stats_id)
                links = ordered_links(db, listing.id).all()
                link_names = {lk.id: lk.label for lk in links}
                logs = (db.query(LinkClickLog).filter_by(list_id=listing.id)
                        .order_by(LinkClickLog.id.desc()).limit(250).all())
                total_logs = db.query(func.count(LinkClickLog.id)).filter_by(list_id=listing.id).scalar() or 0
                traffic_rows = (
                    db.query(LinkTraffic).filter(LinkTraffic.link_id.in_([lk.id for lk in links])).all()
                    if links else []
                )
                total_clicks = max(total_logs, sum(r.clicks for r in traffic_rows))
                by_link: dict[int, int] = {}
                for r in traffic_rows:
                    by_link[r.link_id] = by_link.get(r.link_id, 0) + r.clicks
                by_geo: dict[str, int] = {}
                by_ref: dict[str, int] = {}
                for lg in logs:
                    geo_label = " · ".join(p for p in (lg.country or "Unbekannt", lg.region) if p)
                    by_geo[geo_label] = by_geo.get(geo_label, 0) + 1
                    ref_label = lg.referrer or ("Direktaufruf" if lg.source == "direct" else lg.source)
                    by_ref[ref_label] = by_ref.get(ref_label, 0) + 1
                link_rows = "".join(
                    f'<tr><td><strong>{escape(lk.label)}</strong><br><small style="color:#64748b">{escape(lk.url[:80])}</small></td>'
                    f'<td style="text-align:right;font-weight:700">{by_link.get(lk.id, 0)}</td></tr>'
                    for lk in links
                ) or '<tr><td colspan="2">Keine Links vorhanden.</td></tr>'
                geo_rows = "".join(
                    f'<tr><td>{escape(k)}</td><td style="text-align:right;font-weight:700">{v}</td></tr>'
                    for k, v in sorted(by_geo.items(), key=lambda x: -x[1])[:20]
                ) or '<tr><td colspan="2">Noch keine Geo-Daten erfasst.</td></tr>'
                ref_rows = "".join(
                    f'<tr><td>{escape(k)}</td><td style="text-align:right;font-weight:700">{v}</td></tr>'
                    for k, v in sorted(by_ref.items(), key=lambda x: -x[1])[:20]
                ) or '<tr><td colspan="2">Noch keine Herkunftsdaten erfasst.</td></tr>'
                log_rows = "".join(
                    f'<tr><td style="white-space:nowrap">{escape(lg.clicked_at)}</td>'
                    f'<td>{escape(link_names.get(lg.link_id, "#" + str(lg.link_id)))}</td>'
                    f'<td><code>{escape(lg.ip_address or "—")}</code></td>'
                    f'<td>{escape(lg.country or "—")}</td>'
                    f'<td>{escape(lg.region or lg.city or "—")}</td>'
                    f'<td style="max-width:260px;overflow-wrap:anywhere">{escape(lg.referrer or "Direktaufruf")}</td></tr>'
                    for lg in logs[:100]
                ) or '<tr><td colspan="6">Noch keine Klicks protokolliert.</td></tr>'
                pub_url = public_link_url(db, artist_id, listing.slug, request_origin)
                return (
                    f'<div style="display:flex;gap:8px;flex-wrap:wrap;align-items:center;margin-bottom:14px">'
                    f'<a class="btn" href="{path}">← Zurück zur Übersicht</a>'
                    f'<a class="btn" href="{path}?edit={listing.id}">✏️ Bearbeiten</a>'
                    f'<a class="btn" href="{escape(pub_url, quote=True)}" target="_blank" rel="noopener">↗ Öffnen</a></div>'
                    f'<h2>📊 Klick-Statistik · {escape(listing.title)}</h2>'
                    f'<p style="color:#475569">Öffentliche Adresse: <code>{escape(pub_url)}</code> · <strong>{total_clicks} Klicks gesamt</strong></p>'
                    '<div style="display:grid;grid-template-columns:repeat(auto-fit,minmax(260px,1fr));gap:16px;margin:16px 0">'
                    f'<div style="border:1px solid #dbe3ec;border-radius:10px;padding:12px;background:#fff"><h3 style="margin:0 0 8px">Klicks pro Link</h3><table><tbody>{link_rows}</tbody></table></div>'
                    f'<div style="border:1px solid #dbe3ec;border-radius:10px;padding:12px;background:#fff"><h3 style="margin:0 0 8px">Land &amp; Region</h3><table><tbody>{geo_rows}</tbody></table></div>'
                    f'<div style="border:1px solid #dbe3ec;border-radius:10px;padding:12px;background:#fff"><h3 style="margin:0 0 8px">Herkunftsseiten (Referrer)</h3><table><tbody>{ref_rows}</tbody></table></div>'
                    '</div>'
                    '<h3>Letzte Klicks (IP, Land, Region, Herkunft)</h3>'
                    '<div style="overflow-x:auto"><table><thead><tr><th>Zeitpunkt (UTC)</th><th>Link</th><th>IP</th><th>Land</th><th>Region</th><th>Herkunft / Referrer</th></tr></thead>'
                    f'<tbody>{log_rows}</tbody></table></div>'
                )

            # 3. Bearbeiten-Ansicht
            if edit_id:
                listing = get_list(db, artist_id, edit_id)
                list_path = f"{path}/{listing.id}"
                pub_url = public_link_url(db, artist_id, listing.slug, request_origin)
                links = ordered_links(db, listing.id).all()
                click_counts = {}
                if links:
                    for row in db.query(LinkTraffic).filter(LinkTraffic.link_id.in_([lk.id for lk in links])).all():
                        click_counts[row.link_id] = click_counts.get(row.link_id, 0) + row.clicks
                link_table_rows = []
                for lk in links:
                    cnt = click_counts.get(lk.id, 0)
                    badge = '<span style="background:#dcfce7;color:#166534;padding:2px 8px;border-radius:999px;font-size:12px;font-weight:700">Aktiv</span>' if lk.active else '<span style="background:#f1f5f9;color:#64748b;padding:2px 8px;border-radius:999px;font-size:12px;font-weight:700">Inaktiv</span>'
                    link_table_rows.append(
                        f'<tr><td><strong>{escape(lk.label)}</strong><br><small style="color:#64748b">{escape(lk.url[:90])}</small>'
                        f'<details style="margin-top:6px"><summary style="cursor:pointer;font-size:12.5px;font-weight:700">✏️ Link bearbeiten</summary>'
                        f'<div style="margin-top:8px">{manager_form(f"{list_path}/links/{lk.id}", link_fields(lk), "Link speichern")}</div></details></td>'
                        f'<td>{lk.position}</td><td>{badge}</td><td style="font-weight:700">{cnt}</td>'
                        f'<td><form method="post" action="{list_path}/links/{lk.id}/delete" style="margin:0" onsubmit="return confirm(\'Link wirklich löschen?\');">'
                        '<button type="submit" style="margin:0;padding:5px 10px;background:#dc2626">🗑️ Löschen</button></form></td></tr>'
                    )
                links_html = (
                    '<div style="overflow-x:auto"><table><thead><tr><th>Link</th><th>Pos.</th><th>Status</th><th>Klicks</th><th>Aktion</th></tr></thead>'
                    f'<tbody>{"".join(link_table_rows) or "<tr><td colspan=5>Noch keine Links in dieser Liste.</td></tr>"}</tbody></table></div>'
                )
                return (
                    f'<div style="display:flex;gap:8px;flex-wrap:wrap;align-items:center;margin-bottom:14px">'
                    f'<a class="btn" href="{path}">← Zurück zur Übersicht</a>'
                    f'<a class="btn" href="{path}?stats={listing.id}">📊 Klick-Statistik</a>'
                    + (f'<a class="btn" href="{escape(pub_url, quote=True)}" target="_blank" rel="noopener">↗ Öffentliche Seite öffnen</a>' if listing.published else '')
                    + f'<form method="post" action="{list_path}/delete" style="margin:0 0 0 auto" onsubmit="return confirm(\'Linkliste inklusive aller Links und Statistiken löschen?\');">'
                    '<button type="submit" style="margin:0;background:#dc2626">🗑️ Liste löschen</button></form></div>'
                    f'<div style="padding:12px 14px;border:1px solid #bfdbfe;background:#eff6ff;border-radius:10px;margin-bottom:16px">'
                    f'<strong>Öffentliche Adresse:</strong> <code>{escape(pub_url)}</code>'
                    '<br><small style="color:#475569">Tipp: Für Kampagnen kannst du <code>?utm_source=instagram</code> anhängen.</small></div>'
                    '<h2>Linkliste bearbeiten</h2>'
                    + manager_form(list_path, list_fields(db, artist_id, origin_preview, listing), "Änderungen speichern", upload=True)
                    + '<hr style="margin:24px 0"><h3>Links in dieser Liste</h3>'
                    + links_html
                    + '<div style="margin-top:18px;padding:16px;border:1px solid #dbe3ec;border-radius:12px;background:#f8fafc">'
                    '<h4 style="margin:0 0 10px">＋ Neuen Link hinzufügen</h4>'
                    + manager_form(f"{list_path}/links", link_fields(), "Link hinzufügen")
                    + '</div>'
                )

            # 4. Tabellarische Übersicht aller Linklisten
            listings = db.query(LinkList).filter_by(artist_id=artist_id).order_by(LinkList.id.desc()).all()
            rows = []
            for entry in listings:
                links = ordered_links(db, entry.id).all()
                lids = [lk.id for lk in links]
                clicks = sum(
                    r.clicks for r in (db.query(LinkTraffic).filter(LinkTraffic.link_id.in_(lids)).all() if lids else [])
                )
                pub_url = public_link_url(db, artist_id, entry.slug, request_origin)
                has_img = bool(db.get(LinkListImage, entry.id) or db.get(LinkListCloudImage, entry.id))
                thumb = (
                    f'<img src="/agency/artists/{artist_id}/link-lists/{entry.id}/logo" alt="" style="width:40px;height:40px;border-radius:50%;object-fit:cover;border:1px solid #cbd5e1;flex:none">'
                    if has_img else
                    '<span style="width:40px;height:40px;border-radius:50%;background:#e2e8f0;display:grid;place-items:center;font-weight:700;flex:none">🔗</span>'
                )
                status_badge = (
                    '<span style="background:#dcfce7;color:#166534;padding:2px 9px;border-radius:999px;font-size:12px;font-weight:700">Öffentlich</span>'
                    if entry.published else
                    '<span style="background:#f1f5f9;color:#64748b;padding:2px 9px;border-radius:999px;font-size:12px;font-weight:700">Entwurf</span>'
                )
                open_btn = f'<a class="btn" style="padding:5px 9px;font-size:12.5px" href="{escape(pub_url, quote=True)}" target="_blank" rel="noopener">↗</a>' if entry.published else ''
                rows.append(
                    f'<tr><td><div style="display:flex;align-items:center;gap:10px">{thumb}<div><strong>{escape(entry.title)}</strong>'
                    + (f'<br><small style="color:#64748b">{escape(entry.description[:60])}</small>' if entry.description else '')
                    + f'</div></div></td>'
                    f'<td><code>/@{escape(entry.slug)}</code><br><small style="color:#64748b">{escape(pub_url)}</small></td>'
                    f'<td>{status_badge}</td>'
                    f'<td style="text-align:center">{len(links)}</td>'
                    f'<td style="text-align:center;font-weight:700">{clicks}</td>'
                    f'<td><div style="display:flex;gap:6px;flex-wrap:wrap;align-items:center">'
                    f'<a class="btn" style="padding:5px 10px;font-size:12.5px" href="{path}?edit={entry.id}">✏️ Bearbeiten</a>'
                    f'<a class="btn" style="padding:5px 10px;font-size:12.5px" href="{path}?stats={entry.id}">📊 Statistik</a>'
                    f'{open_btn}'
                    f'<form method="post" action="{path}/{entry.id}/delete" style="margin:0" onsubmit="return confirm(\'Linkliste wirklich löschen?\');">'
                    '<button type="submit" style="margin:0;padding:5px 10px;font-size:12.5px;background:#dc2626">🗑️ Löschen</button></form>'
                    '</div></td></tr>'
                )
            empty_row = '<tr><td colspan="6" style="text-align:center;color:#64748b;padding:22px">Noch keine Linklisten angelegt. Klicke oben auf <strong>„＋ Neue Linkliste erstellen“</strong>.</td></tr>'
            return (
                '<div style="display:flex;justify-content:space-between;align-items:center;gap:12px;flex-wrap:wrap;margin-bottom:16px">'
                f'<div><p style="margin:0;color:#475569">Linklisten verwenden automatisch die Haupt-Domain des Künstlers mit <code>/@LINK_NAME</code> (aktuell: <code>{escape(origin_preview)}/@...</code>).</p></div>'
                f'<a class="btn" href="{path}?new=1" style="background:#1d4ed8;color:#fff;font-weight:700">＋ Neue Linkliste erstellen</a></div>'
                '<div style="overflow-x:auto"><table><thead><tr>'
                '<th>Linkliste</th><th>Adresse (/@LINK_NAME)</th><th>Status</th><th style="text-align:center">Links</th><th style="text-align:center">Klicks</th><th>Aktionen</th>'
                f'</tr></thead><tbody>{"".join(rows) or empty_row}</tbody></table></div>'
            )

    controls = ArtistLinks()

    @app.get("/agency/artists/{artist_id}/link-lists")
    def manage_artist_links(artist_id: int, request: Request, notice: str = "", edit: str = "", stats: str = "", new: str = "",
                            db=Depends(get_db), user=Depends(editor)):
        artist = artist_record(db, artist_id)
        edit_id = int(edit) if edit.strip().isdigit() else None
        stats_id = int(stats) if stats.strip().isdigit() else None
        create_new = new.strip() in {"1", "true", "yes"}
        body = controls.manager(db, artist_id, str(request.base_url), edit_id=edit_id, stats_id=stats_id, create_new=create_new)
        if workspace:
            return workspace(db, user, artist_id, "link-lists", f"Linklisten · {artist.name}", body, notice)
        return portal_page(db, user, "artists", f"Linklisten · {artist.name}", body, notice)

    @app.get("/agency/artists/{artist_id}/link-lists/{list_id}/logo")
    def admin_link_list_logo(artist_id: int, list_id: int, db=Depends(get_db), user=Depends(editor)):
        listing = get_list(db, artist_id, list_id)
        return _serve_listing_image(db, listing)

    @app.post("/agency/artists/{artist_id}/link-lists")
    def create_link_list(artist_id: int, title: str = Form(max_length=120), slug: str = Form(max_length=64),
                         description: str = Form("", max_length=500),
                         about_title: str = Form("Über mich", max_length=120),
                         about_text: str = Form("", max_length=8000),
                         show_socials: bool = Form(False),
                         theme: str = Form("midnight"),
                         published: bool = Form(False), image: UploadFile | None = File(None), cloud_image_id: int | None = Form(None),
                         db=Depends(get_db), user=Depends(editor)):
        ensure_links_schema(db)
        artist_record(db, artist_id)
        image_data = prepare_image(image) if image and image.filename and prepare_image else None
        cloud_item = cloud_image(db, user, cloud_image_id) if not image_data else None
        listing = LinkList(artist_id=artist_id)
        assign_list(listing, title, slug, description, about_title, about_text, show_socials, theme, published)
        db.add(listing)
        try:
            db.flush()
            if image_data is not None:
                db.add(LinkListImage(list_id=listing.id, image=image_data))
            elif cloud_item:
                db.add(LinkListCloudImage(list_id=listing.id, item_id=cloud_item.id))
            db.commit()
            return back_to_artist(artist_id, "Linkliste erstellt.", edit=listing.id)
        except IntegrityError:
            db.rollback()
            return back_to_artist(artist_id, "Dieser öffentliche Linkname ist bereits vergeben.", new="1")

    @app.post("/agency/artists/{artist_id}/link-lists/{list_id}")
    def update_link_list(artist_id: int, list_id: int, title: str = Form(max_length=120), slug: str = Form(max_length=64),
                         description: str = Form("", max_length=500),
                         about_title: str = Form("Über mich", max_length=120),
                         about_text: str = Form("", max_length=8000),
                         show_socials: bool = Form(False),
                         theme: str = Form("midnight"),
                         published: bool = Form(False), image: UploadFile | None = File(None), cloud_image_id: int | None = Form(None),
                         remove_image: bool = Form(False), db=Depends(get_db), user=Depends(editor)):
        ensure_links_schema(db)
        listing = get_list(db, artist_id, list_id)
        image_data = prepare_image(image) if image and image.filename and not remove_image and prepare_image else None
        cloud_item = cloud_image(db, user, cloud_image_id) if not remove_image and not image_data else None
        assign_list(listing, title, slug, description, about_title, about_text, show_socials, theme, published)
        saved_image = db.get(LinkListImage, list_id)
        linked_image = db.get(LinkListCloudImage, list_id)
        if linked_image and (remove_image or image_data is not None or cloud_item):
            db.delete(linked_image)
            db.flush()
        if cloud_item:
            if saved_image:
                db.delete(saved_image)
                saved_image = None
            db.add(LinkListCloudImage(list_id=list_id, item_id=cloud_item.id))
        if remove_image and saved_image:
            db.delete(saved_image)
        elif image_data is not None:
            saved_image = saved_image or LinkListImage(list_id=list_id)
            saved_image.image = image_data
            db.add(saved_image)
        notice = "Linkliste gespeichert." if save_list(db, listing) else "Dieser öffentliche Linkname ist bereits vergeben."
        return back_to_artist(artist_id, notice, edit=list_id)

    @app.post("/agency/artists/{artist_id}/link-lists/{list_id}/delete")
    def delete_link_list(artist_id: int, list_id: int, db=Depends(get_db), user=Depends(editor)):
        ensure_links_schema(db)
        listing = get_list(db, artist_id, list_id)
        db.delete(listing)
        db.commit()
        return back_to_artist(artist_id, "Linkliste gelöscht.")

    @app.post("/agency/artists/{artist_id}/link-lists/{list_id}/links")
    def create_list_link(artist_id: int, list_id: int, label: str = Form(max_length=100), url: str = Form(max_length=2048),
                         position: int = Form(10, ge=0, le=999), active: bool = Form(False),
                         db=Depends(get_db), user=Depends(editor)):
        ensure_links_schema(db)
        get_list(db, artist_id, list_id)
        link = ListLink(list_id=list_id)
        assign_link(link, label, url, position, active)
        db.add(link)
        db.commit()
        return back_to_artist(artist_id, "Link hinzugefügt.", edit=list_id)

    @app.post("/agency/artists/{artist_id}/link-lists/{list_id}/links/{link_id}")
    def update_list_link(artist_id: int, list_id: int, link_id: int, label: str = Form(max_length=100),
                         url: str = Form(max_length=2048), position: int = Form(10, ge=0, le=999),
                         active: bool = Form(False), db=Depends(get_db), user=Depends(editor)):
        ensure_links_schema(db)
        get_list(db, artist_id, list_id)
        link = db.query(ListLink).filter_by(list_id=list_id, id=link_id).first()
        if not link:
            raise HTTPException(404)
        assign_link(link, label, url, position, active)
        db.commit()
        return back_to_artist(artist_id, "Link gespeichert.", edit=list_id)

    @app.post("/agency/artists/{artist_id}/link-lists/{list_id}/links/{link_id}/delete")
    def delete_list_link(artist_id: int, list_id: int, link_id: int, db=Depends(get_db), user=Depends(editor)):
        ensure_links_schema(db)
        get_list(db, artist_id, list_id)
        link = db.query(ListLink).filter_by(list_id=list_id, id=link_id).first()
        if not link:
            raise HTTPException(404)
        db.delete(link)
        db.commit()
        return back_to_artist(artist_id, "Link gelöscht.", edit=list_id)

    @app.get("/artist-links/{slug}", response_class=HTMLResponse)
    def public_artist_links(slug: str, request: Request, db=Depends(get_db)):
        ensure_links_schema(db)
        entry = (db.query(LinkList, Artist).join(Artist, Artist.id == LinkList.artist_id)
                 .filter(LinkList.slug == slug.lower(), LinkList.published.is_(True)).first())
        if not entry:
            raise HTTPException(404)
        listing, artist = entry
        return _render_public_listing(db, listing, artist, request, use_at_routes=False)

    @app.get("/artist-links/{slug}/bild")
    def public_list_image(slug: str, db=Depends(get_db)):
        ensure_links_schema(db)
        listing = db.query(LinkList).filter_by(slug=slug.lower(), published=True).first()
        if not listing:
            raise HTTPException(404)
        return _serve_listing_image(db, listing)

    @app.get("/artist-links/{slug}/go/{link_id}")
    def follow_artist_link(slug: str, link_id: int, request: Request, db=Depends(get_db)):
        return _record_and_redirect(db, slug, link_id, request)

    return controls
