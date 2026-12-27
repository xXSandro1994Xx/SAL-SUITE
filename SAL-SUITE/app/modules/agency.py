import base64
import bcrypt
import imaplib
import hashlib
import hmac
import json
import logging
import os
import re
import secrets
import socket
import smtplib
import ssl
import shutil
import subprocess
import time
import tempfile
import zipfile
import jwt
from xml.etree import ElementTree as ET
from datetime import datetime, timedelta, timezone
from email import policy
from email.header import decode_header, make_header
from email.message import EmailMessage
from email.parser import BytesParser
from email.utils import getaddresses
from html import escape
from io import BytesIO
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, urlencode, urlsplit, unquote, urlunsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request as OutboundRequest, build_opener

from fastapi import Depends, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse, Response, StreamingResponse
from pydantic import BaseModel
from PIL import Image, ImageOps, UnidentifiedImageError
from cryptography.fernet import Fernet, InvalidToken
from sqlalchemy import JSON, Boolean, Column, DateTime, ForeignKey, Integer, LargeBinary, String, Text, and_, or_, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import deferred

from modules.agency_cameras import install_cameras
try:
    from modules.agency_artist_links import install_artist_links
except ImportError:
    install_artist_links = None
try:
    from modules.agency_artist_website import install_artist_website, formatted_html
except ImportError:
    install_artist_website = None

    def formatted_html(value: str) -> str:
        return escape(str(value or "")).replace("\n", "<br>")
try:
    from modules.agency_platform_content import platform_content
except ImportError:
    def platform_content(artist_id: int, kind: str) -> str:
        target = (os.getenv("SAL_ARTIST_PUBLIC_URL") or "/SALArtist").rstrip("/")
        return f'<p>Verwaltung ausgelagert nach <a href="{escape(target)}">SAL Artist</a>.</p>'
from modules.agency_social import install_social


CHANNELS = {
    "instagram": "Instagram", "facebook": "Facebook", "tiktok": "TikTok",
    "youtube": "YouTube", "linkedin": "LinkedIn", "x": "X", "threads": "Threads",
    "bluesky": "Bluesky", "mastodon": "Mastodon", "pinterest": "Pinterest",
}
AUDIO_TYPES = {".mp3": "audio/mpeg", ".m4a": "audio/mp4", ".ogg": "audio/ogg",
               ".wav": "audio/wav", ".flac": "audio/flac"}
IMAGE_TYPES = {".avif": "image/avif", ".gif": "image/gif", ".jpeg": "image/jpeg",
               ".jpg": "image/jpeg", ".png": "image/png", ".webp": "image/webp"}
LEGACY_PREFIXES = (
    "/api/return", "/api/invoice", "/share/", "/add_log", "/add_invoice_build",
    "/admin/edit_log", "/admin/edit_invoice_build", "/admin/edit_order",
    "/admin/delete_order", "/admin/network", "/toggle_prio",
    "/cams/", "/admin/cams/", "/repmix/", "/admin/edit_repmix", "/admin/delete_repmix",
    "/admin/archive_repmix",
)
LABELS = {"news": "News", "artists": "Künstler", "radio": "SAL Radio", "live": "Live-Studio", "admin": "Admin"}
STATUS = {"draft": "Entwurf", "sending": "Wird gesendet / Prüfung offen",
          "sent": "Vom Anschluss angenommen", "rejected": "Vom Anschluss abgelehnt",
          "unknown": "Ausgang unklar · beim Anschluss prüfen"}
POST_METADATA = {
    "seo": (
        ("title", "SEO-Titel", 160), ("description", "Meta-Beschreibung", 500),
        ("canonical_url", "Kanonische URL", 2048),
    ),
    "social": (
        ("title", "Social-Media-Titel", 160), ("description", "Social-Media-Beschreibung", 500),
        ("image_url", "Vorschaubild-URL", 2048), ("image_alt", "Alternativtext zum Vorschaubild", 500),
    ),
}
NEWS_SECTIONS = {"list": "Beiträge anzeigen", "create": "Beitrag erstellen", "publish": "Beiträge verbreiten"}
ARTIST_SECTIONS = {"list": "Unsere Künstler", "create": "Künstler erstellen", "promote": "Künstler bewerben"}
ARTIST_MANAGEMENT_SECTIONS = {
    "link-lists": "Linklisten verwalten", "website": "Künstlerwebsite verwalten",
    "releases": "Musik verwalten", "website-news": "Website-News verwalten",
}
ARTIST_LINKS = {
    "youtube": ("YouTube", "▶", "#b91c1c"), "tiktok": ("TikTok", "♪", "#171717"),
    "instagram": ("Instagram", "◎", "#a21caf"), "facebook": ("Facebook", "f", "#1d4ed8"),
    "spotify": ("Spotify", "≋", "#047857"), "apple_music": ("Apple Music", "♫", "#be123c"),
    "soundcloud": ("SoundCloud", "☁", "#c2410c"), "bandcamp": ("Bandcamp", "◩", "#0e7490"),
    "deezer": ("Deezer", "♥", "#6d28d9"), "tidal": ("TIDAL", "◇", "#0f172a"),
    "amazon_music": ("Amazon Music", "♫", "#0369a1"), "beatport": ("Beatport", "▸", "#166534"),
    "mixcloud": ("Mixcloud", "☁", "#4338ca"), "twitch": ("Twitch", "▣", "#6d28d9"),
    "x": ("X", "𝕏", "#171717"), "threads": ("Threads", "@", "#171717"),
    "bluesky": ("Bluesky", "✦", "#1d4ed8"), "mastodon": ("Mastodon", "m", "#4338ca"),
    "pinterest": ("Pinterest", "P", "#b91c1c"), "snapchat": ("Snapchat", "✧", "#854d0e"),
    "linkedin": ("LinkedIn", "in", "#075985"),
}
ARTIST_IMAGE_LIMIT = 8 * 1024 * 1024
EMBEDDED_STYLE = """
<style>
.agency-content form,.agency-content label{display:grid;gap:8px}
.agency-content form{margin:10px 0}
.agency-content textarea{min-height:80px;resize:vertical}
.agency-content button{justify-self:start}
.agency-content .check{display:flex;align-items:center}
.agency-content input[type=checkbox]{width:auto}
.agency-content details{margin:8px 0;padding:8px;border:1px solid #cbd5e1;border-radius:6px}
.agency-content summary{cursor:pointer}
.agency-content p{white-space:pre-wrap;overflow-wrap:anywhere}
.agency-content iframe,.agency-content audio{width:100%;border:0}
.agency-content iframe{aspect-ratio:16/9}
.agency-artist-workspace{container-type:inline-size}
.agency-artist-workspace .admin-workspace{grid-template-columns:235px minmax(0,1fr)}
.agency-artist-workspace .admin-workspace:has(.artist-workspace-navs){grid-template-columns:245px minmax(0,1fr)}
.artist-workspace-navs{display:contents}
.artist-workspace-picker{grid-column:1 / -1;display:flex;align-items:center;gap:10px;padding:10px 12px;border-radius:10px;background:#172238;color:#f8fafc;margin-bottom:2px}
.artist-workspace-picker .agency-artist-photo{width:38px;height:38px;aspect-ratio:1;font-size:13px;flex:none}
.artist-workspace-picker details{margin:0!important;padding:0!important;border:0!important;background:transparent!important;min-width:0}
.artist-workspace-picker summary{cursor:pointer;font-weight:700;list-style:none;overflow-wrap:anywhere}
.artist-workspace-picker summary::-webkit-details-marker{display:none}
.artist-workspace-picker details[open]{position:relative}
.artist-workspace-picker details[open] > div{position:absolute;z-index:5;top:calc(100% + 8px);left:0;display:grid;gap:5px;min-width:230px;max-height:330px;overflow:auto;padding:8px;border:1px solid #64748b;border-radius:8px;background:#172238;box-shadow:0 12px 30px #0f172a66}
.artist-workspace-picker a{display:flex;align-items:center;gap:8px;padding:7px;border-radius:6px;color:#f8fafc;text-decoration:none}
.artist-workspace-picker a:hover{background:#2d64df}
.artist-workspace-picker a .agency-artist-photo{width:30px;height:30px}
.artist-picker-summary{display:block;padding:9px 10px;color:#fff;font-weight:700;cursor:pointer}
.artist-picker-options{display:grid;gap:5px;padding:8px 0}
.artist-picker-options a{display:grid!important;grid-template-columns:32px minmax(0,1fr);align-items:center;gap:8px}
.artist-picker-options .agency-artist-photo{width:32px;height:32px;aspect-ratio:1;font-size:11px}
.artist-nav-separator{border:0;border-top:1px solid #46556d;margin:9px 0}
.artist-nav-caption{display:block;padding:8px 10px 3px;color:#a9bbd4;font-size:.72rem;font-weight:800;letter-spacing:.08em;text-transform:uppercase}
.agency-artist-workspace .admin-subnav a:focus-visible{outline:2px solid #93c5fd;outline-offset:2px}
.agency-artist-workspace .admin-subnav .artist-menu-name{color:#fff;overflow-wrap:anywhere}
.agency-artist-workspace .admin-subnav details{color:#e2e8f0;border-color:#64748b;background:#18243b}
.agency-artist-workspace .admin-subnav details summary{color:#f8fafc;font-weight:600;cursor:pointer}
.agency-artist-workspace .admin-subnav details summary:hover,.agency-artist-workspace .admin-subnav details summary:focus-visible{color:#fff;outline-color:#93c5fd}
.agency-artist-workspace .card{min-width:0;overflow-wrap:anywhere}
[data-menu-list]{display:grid;gap:8px;max-width:38rem;list-style:none;padding:0;margin:0}
[data-menu-list] li{display:grid;grid-template-columns:auto minmax(0,1fr) auto auto;align-items:center;gap:8px;
    padding:8px 10px;border:1px solid #cbd5e1;border-radius:8px;background:#f8fafc;cursor:grab}
[data-menu-list] li.is-dragging{opacity:.55;border-color:#2563eb;background:#eff6ff}
[data-menu-list] .menu-drop-before{box-shadow:0 -3px #2563eb}
[data-menu-list] .menu-drop-after{box-shadow:0 3px #2563eb}
[data-menu-list] .menu-grip{color:#64748b;font-size:20px}
[data-menu-list] .menu-label{font-weight:600}
[data-menu-list] button{margin:0;padding:5px 10px;border:1px solid #cbd5e1;border-radius:5px;background:#fff;color:#1e3a5f}
[data-menu-list] button[aria-disabled=true]{opacity:.42;cursor:default}
.menu-status:empty{display:none}
@container (max-width:650px){
    .agency-artist-workspace .admin-workspace,.agency-artist-workspace .admin-workspace:has(.artist-workspace-navs){grid-template-columns:minmax(0,1fr)}
    .agency-artist-workspace .admin-subnav{position:static}
}
.agency-section-menu{display:flex;flex-wrap:wrap;gap:6px;padding-bottom:12px;margin-bottom:16px;border-bottom:1px solid #dbe3ec}
.agency-section-menu a{padding:8px 12px;border:1px solid #cbd5e1;border-radius:6px;background:#f8fafc;color:#1e3a5f;font-weight:650;text-decoration:none}
.agency-section-menu a:hover,.agency-section-menu a[aria-current]{border-color:#93c5fd;background:#dbeafe;color:#1e40af}
.agency-channel-list{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,175px),1fr));gap:8px 14px}
.agency-artist-grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(min(100%,180px),1fr));gap:12px}
.agency-artist-sidebar{display:grid;gap:8px;padding:12px}
.agency-artist-tile{display:grid;gap:8px;padding:10px;color:#1e3a5f;text-decoration:none;border:1px solid #dbe3ec;border-radius:8px;background:#f8fafc;overflow-wrap:anywhere}
.agency-artist-tile:hover{border-color:#60a5fa;background:#eff6ff}
.agency-artist-photo{display:grid;place-items:center;width:100%;aspect-ratio:3/2;border-radius:5px;background:#dbeafe;color:#1e40af;font-size:24px;font-weight:700;object-fit:cover}
.agency-artist-photo.is-logo{object-fit:contain;padding:6px;background:#fff}
.agency-artist-portrait{max-width:320px}
.agency-artist-sidebar .agency-artist-tile{grid-template-columns:42px minmax(0,1fr);align-items:center}
.agency-artist-sidebar .agency-artist-photo{aspect-ratio:1;font-size:14px}
.agency-artist-tile small{display:block;color:#475569}
.agency-artist-tile .agency-artist-preview{margin:4px 0 0;color:#334155;font-size:.875rem}
.agency-artist-links{display:flex;flex-wrap:wrap;gap:8px;padding:0;list-style:none}
.agency-artist-links a{display:inline-flex;align-items:center;gap:6px;padding:5px 8px;border:1px solid #dbe3ec;border-radius:6px;text-decoration:none;color:#1e3a5f}
.agency-artist-link-icon{display:inline-grid;place-items:center;min-width:20px;height:20px;padding:1px 2px;border-radius:4px;background:var(--artist-link-color,#475569);color:#fff;font-size:12px;font-weight:700}
.agency-artist-link-fields{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,220px),1fr));gap:12px}
#agency-artist-dialog{width:min(780px,calc(100vw - 32px));max-height:calc(100vh - 48px);padding:0;border:1px solid #cbd5e1;border-radius:12px;background:#fff;color:#15233a;box-shadow:0 18px 60px #0f172a40}
#agency-artist-dialog::backdrop{background:#0f172a99}
.agency-artist-dialog-head{position:sticky;top:0;display:flex;align-items:center;justify-content:space-between;flex-wrap:wrap;gap:10px;padding:14px 18px;background:#f8fafc;border-bottom:1px solid #dbe3ec;z-index:1}
.agency-artist-dialog-head h2{margin:0}
.agency-artist-dialog-actions{display:flex;align-items:center;gap:12px}
.agency-artist-dialog-actions form{display:block;margin:0}
.agency-artist-dialog-content{padding:18px}
</style>
"""
ARTIST_DIALOG = """
<dialog id="agency-artist-dialog" class="agency-content" aria-labelledby="agency-artist-dialog-title">
  <header class="agency-artist-dialog-head">
    <h2 id="agency-artist-dialog-title">Künstlerprofil</h2>
    <div class="agency-artist-dialog-actions">
      <a data-artist-full-page>Als Seite öffnen</a>
      <form method="dialog"><button autofocus>Schließen</button></form>
    </div>
  </header>
  <div class="agency-artist-dialog-content">
    <p role="status" data-artist-status></p>
    <div data-artist-body></div>
  </div>
</dialog>
<script>
(() => {
  const dialog = document.getElementById("agency-artist-dialog");
  if (!dialog || typeof dialog.showModal !== "function") return;
  const title = dialog.querySelector("h2");
  const status = dialog.querySelector("[data-artist-status]");
  const content = dialog.querySelector("[data-artist-body]");
  const fullPage = dialog.querySelector("[data-artist-full-page]");
  let pending;
  let opener;

  dialog.addEventListener("close", () => {
    pending?.abort();
    pending = null;
    if (opener?.isConnected) opener.focus();
  });
  document.addEventListener("click", async (event) => {
    if (event.defaultPrevented || event.button !== 0 || event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
    const link = event.target.closest?.("a[data-artist-profile]");
    if (!link) return;
    event.preventDefault();
    pending?.abort();
    const request = new AbortController();
    pending = request;
    opener = link;
    title.textContent = "Künstlerprofil";
    content.replaceChildren();
    status.textContent = "Profil wird geladen …";
    fullPage.href = link.href;
    if (!dialog.open) dialog.showModal();
    dialog.scrollTop = 0;
    try {
      const response = await fetch(link.dataset.artistProfile, {
        headers: {"Accept": "application/json"}, signal: request.signal, cache: "no-store"
      });
      if (!response.ok || response.redirected) throw new Error();
      const profile = await response.json();
      if (pending !== request || !dialog.open) return;
      title.textContent = profile.title;
      content.innerHTML = profile.html;
      status.textContent = "";
    } catch {
      if (pending !== request || request.signal.aborted) return;
      status.textContent = "Profil konnte nicht geladen werden. Öffne es als Seite.";
    }
  });
})();
</script>
"""


def e(value):
    return escape(str(value), quote=True)


def web_url(value, schemes=("https",)):
    value = value.strip()
    try:
        parts = urlsplit(value)
        valid = parts.scheme in schemes and parts.hostname and not parts.username and not parts.password
        if parts.port is not None and not 0 < parts.port < 65536:
            valid = False
    except ValueError:
        valid = False
    if not valid or any(char.isspace() or char == "\\" for char in value):
        raise HTTPException(422, "Eine gültige URL mit passendem Protokoll ist erforderlich.")
    return value


def prepare_artist_image(upload):
    raw = upload.file.read(ARTIST_IMAGE_LIMIT + 1)
    if len(raw) > ARTIST_IMAGE_LIMIT:
        raise HTTPException(413, "Profilbilder und Logos dürfen höchstens 8 MiB groß sein.")
    try:
        with Image.open(BytesIO(raw), formats=["JPEG", "PNG", "WEBP"]) as original:
            if original.width * original.height > 16_000_000:
                raise HTTPException(413, "Profilbilder und Logos dürfen höchstens 16 Megapixel groß sein.")
            image = ImageOps.exif_transpose(original).convert("RGBA")
            image.thumbnail((1200, 1200), Image.Resampling.LANCZOS)
            encoded = BytesIO()
            image.save(encoded, format="WEBP", quality=88, method=4)
            return encoded.getvalue()
    except (Image.DecompressionBombError, UnidentifiedImageError, OSError, ValueError) as exc:
        raise HTTPException(422, "Bitte ein gültiges JPG-, PNG- oder WebP-Bild hochladen.") from exc


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def call_channel(url, token, payload=None, key=None):
    headers = {"Accept": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    data = None
    if payload is not None:
        headers.update({"Content-Type": "application/json", "Idempotency-Key": key})
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    outbound = OutboundRequest(url, data=data, headers=headers)
    try:
        with build_opener(NoRedirect()).open(outbound, timeout=8) as response:
            return response.status
    except HTTPError as error:
        return error.code
    except (URLError, OSError, ValueError):
        return 0


def field(name, label, value="", kind="text", required=False, placeholder=""):
    return (f'<label>{e(label)}<input type="{e(kind)}" name="{e(name)}" value="{e(value)}" '
            f'placeholder="{e(placeholder)}" {"required" if required else ""}></label>')


def area(name, label, value="", required=False):
    return f'<label>{e(label)}<textarea name="{e(name)}" {"required" if required else ""}>{e(value)}</textarea></label>'


def form(action, body, button, attrs=""):
    return f'<form method="post" action="/agency/{action}" {attrs}>{body}<button>{e(button)}</button></form>'


STYLE = """
:root{color-scheme:dark;font:16px system-ui,sans-serif;background:#10121a;color:#f4f3fa}
*{box-sizing:border-box}body{margin:0}header{border-bottom:1px solid #303245;background:#181a25}
nav,main{max-width:1150px;margin:auto;padding:1rem 1.4rem}nav{display:flex;align-items:center;flex-wrap:wrap;gap:.65rem 1.2rem}
nav strong{margin-right:auto}a{color:#c9baff}nav a{text-decoration:none}nav [aria-current]{text-decoration:underline;text-underline-offset:.35rem}
h1{font-size:clamp(2rem,5vw,3rem);margin:1.2rem 0}h2{margin-top:0}
section,article,details{background:#1a1d2b;border:1px solid #33374a;border-radius:12px;padding:1rem 1.2rem;margin:.8rem 0}
.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,320px),1fr));gap:1rem}
form,label{display:grid;gap:.45rem}form{gap:.8rem;margin:.65rem 0}
input,textarea,select,button{font:inherit;padding:.65rem;border:1px solid #50536c;border-radius:7px;background:#121420;color:inherit}
textarea{min-height:5rem;resize:vertical}button{width:fit-content;background:#bda9ff;color:#19132c;font-weight:700;cursor:pointer}
fieldset{border:1px solid #50536c;border-radius:7px}.check{display:flex;align-items:center;gap:.5rem}
small,.muted{color:#c2c2d3}iframe{width:100%;aspect-ratio:16/9;border:0;background:#10121a}
summary{cursor:pointer}code{overflow-wrap:anywhere}audio{width:100%}li{margin:.35rem 0}
.status{border-left:3px solid #bda9ff;padding:.55rem .85rem}p{white-space:pre-wrap}
"""


def page(title, body, user=None, tab="", message="", *, referrer_policy="same-origin"):
    nav = ""
    if user:
        links = []
        for key, label in LABELS.items():
            if key == "admin" and user.role != "admin":
                continue
            current = ' aria-current="page"' if key == tab else ""
            links.append(f'<a href="/agency/{key}"{current}>{e(label)}</a>')
        nav = "".join(links) + '<a href="/logout">Abmelden</a>'
    notice = f'<p class="status" role="status">{e(message)}</p>' if message else ""
    return HTMLResponse(f"""<!doctype html><html lang="de"><meta charset="utf-8">
    <meta name="viewport" content="width=device-width,initial-scale=1"><title>{e(title)} · SAL Agency</title>
    <style>{STYLE}</style><header><nav><strong>SAL Agency / SAL Record</strong>{nav}</nav></header>
    <main><h1>{e(title)}</h1>{notice}{body}</main></html>""", headers={
        "Cache-Control": "no-store", "Referrer-Policy": referrer_policy,
    })


class MediaAuth(BaseModel):
    user: str = ""
    password: str = ""
    token: str = ""
    action: str
    path: str
    protocol: str
    query: str = ""


def install_agency(app, base, get_db, current_user, set_session_cookie, uploads_dir, enabled, render_layout, User, Camera):
    if not enabled:
        return

    class MailDomain(base):
        __tablename__ = 'agency_mail_domains'
        id = Column(Integer, primary_key=True)
        name = Column(String(253), nullable=False, unique=True)

    class MailboxPortalLink(base):
        """Assign a mail account to the portal user allowed to open it."""
        __tablename__ = 'agency_mailbox_portal_links'
        address = Column(String(320), primary_key=True)
        user_id = Column(Integer, ForeignKey('users.id', ondelete='CASCADE'), nullable=False, index=True)

    class FrontPage(base):
        __tablename__ = 'agency_front_pages'
        id = Column(Integer, primary_key=True)
        name = Column(String(120), nullable=False, unique=True)
        slug = Column(String(64), nullable=False, unique=True)
        alias_domain = Column(String(253), nullable=True, unique=True)
        title = Column(String(160), nullable=False, default='')
        description = Column(String(500), nullable=False, default='')
        body = Column(Text, nullable=False, default='')
        logo_filename = Column(String(255), nullable=False, default='')
        header_filename = Column(String(255), nullable=False, default='')
        contact_email = Column(String(254), nullable=False, default='')
        style_variant = Column(String(20), nullable=False, default='corporate')
        published = Column(Boolean, nullable=False, default=True)

    class FrontPageSection(base):
        __tablename__ = 'agency_front_page_sections'
        id = Column(Integer, primary_key=True)
        front_page_id = Column(Integer, ForeignKey('agency_front_pages.id', ondelete='CASCADE'), nullable=False, index=True)
        slug = Column(String(64), nullable=False)
        title = Column(String(160), nullable=False)
        body = Column(Text, nullable=False, default='')
        sort_order = Column(Integer, nullable=False, default=0)
        visible = Column(Boolean, nullable=False, default=True)
        private = Column(Boolean, nullable=False, default=False)

    class FrontPageShop(base):
        __tablename__ = 'agency_front_page_shops'
        front_page_id = Column(Integer, ForeignKey('agency_front_pages.id', ondelete='CASCADE'), primary_key=True)
        enabled = Column(Boolean, nullable=False, default=False)

    class PersonalCloudItem(base):
        __tablename__ = 'agency_personal_cloud_items'
        id = Column(Integer, primary_key=True)
        owner_id = Column(Integer, ForeignKey('users.id'), nullable=False, index=True)
        parent_id = Column(Integer, ForeignKey('agency_personal_cloud_items.id'), nullable=True, index=True)
        name = Column(String(255), nullable=False)
        is_folder = Column(Integer, nullable=False, default=0)
        storage_key = Column(String(64), nullable=True, unique=True)
        size = Column(Integer, nullable=False, default=0)

    class PersonalCloudShare(base):
        __tablename__ = 'agency_personal_cloud_shares'
        id = Column(Integer, primary_key=True)
        item_id = Column(Integer, ForeignKey('agency_personal_cloud_items.id'), nullable=False, index=True)
        recipient_id = Column(Integer, ForeignKey('users.id'), nullable=True, index=True)
        group_name = Column(String(100), nullable=True)
        token = Column(String(64), nullable=True, unique=True, index=True)
        permission = Column(String(16), nullable=False, default='read')
        hide_download = Column(Integer, nullable=False, default=0)

    class PasswordFolder(base):
        __tablename__ = 'agency_password_folders'
        id = Column(Integer, primary_key=True)
        owner_id = Column(Integer, ForeignKey('users.id'), nullable=False, index=True)
        name = Column(String(100), nullable=False)

    class PasswordEntry(base):
        __tablename__ = 'agency_password_entries'
        id = Column(Integer, primary_key=True)
        owner_id = Column(Integer, ForeignKey('users.id'), nullable=False, index=True)
        folder_id = Column(Integer, ForeignKey('agency_password_folders.id'), nullable=True, index=True)
        name = Column(String(200), nullable=False)
        username = Column(String(320), nullable=False, default='')
        password_encrypted = Column(Text, nullable=False, default='')
        totp_encrypted = Column(Text, nullable=False, default='')
        uri = Column(String(2048), nullable=False, default='')
        notes = Column(Text, nullable=False, default='')
        custom_fields = Column(JSON, nullable=False, default=list)
        favorite = Column(Integer, nullable=False, default=0)
        created_at = Column(DateTime, nullable=False, default=datetime.utcnow)
        updated_at = Column(DateTime, nullable=False, default=datetime.utcnow, onupdate=datetime.utcnow)

    class ContactCache(base):
        """Searchable CardDAV mirror.  Radicale remains the source of truth."""
        __tablename__ = 'agency_contact_cache'
        id = Column(Integer, primary_key=True)
        owner_id = Column(Integer, ForeignKey('users.id'), nullable=False, index=True)
        book_path = Column(String(1024), nullable=False, index=True)
        href = Column(String(1200), nullable=False, index=True)
        display_name = Column(String(300), nullable=False, default='', index=True)
        email_text = Column(Text, nullable=False, default='')
        phone_text = Column(Text, nullable=False, default='')
        category_text = Column(Text, nullable=False, default='')
        vcard = Column(Text, nullable=False)
        updated_at = Column(DateTime, nullable=False, default=datetime.utcnow, onupdate=datetime.utcnow)

    class PublicSiteSettings(base):
        __tablename__ = "agency_public_site_settings"
        id = Column(Integer, primary_key=True)
        headline = Column(String(160), nullable=False)
        intro = Column(Text, nullable=False)
        agency_text = Column(Text, nullable=False)
        record_text = Column(Text, nullable=False)
        footer_tool = Column(String(160), nullable=False)

    class Artist(base):
        __tablename__ = "agency_artists"
        id = Column(Integer, primary_key=True)
        name = Column(String(160), nullable=False)
        contact = Column(String(320), nullable=False)
        notes = Column(Text, nullable=False)

    class ArtistProfile(base):
        __tablename__ = "agency_artist_profiles"
        artist_id = Column(Integer, ForeignKey(Artist.id), primary_key=True)
        genre = Column(String(120), nullable=False)
        photo_url = Column(String(2048), nullable=False)
        website = Column(String(2048), nullable=False)

    class ArtistContent(base):
        __tablename__ = "agency_artist_content"
        artist_id = Column(Integer, ForeignKey(Artist.id), primary_key=True)
        preview = Column(String(280), nullable=False)
        about = Column(Text, nullable=False)
        links = Column(JSON, nullable=False)
        image_kind = Column(String(8), nullable=False, default="")
        image = deferred(Column(LargeBinary, nullable=True))

    class ArtistCloudImage(base):
        __tablename__ = "agency_artist_cloud_images"
        artist_id = Column(Integer, ForeignKey(Artist.id, ondelete="CASCADE"), primary_key=True)
        item_id = Column(Integer, ForeignKey("cloud_items.id"), nullable=False, index=True)

    class ArtistMusicSync(base):
        __tablename__ = "agency_music_artist_sync"
        artist_id = Column(Integer, ForeignKey(Artist.id, ondelete="CASCADE"), primary_key=True)
        music_artist_id = Column(Integer, nullable=True)
        status = Column(String(30), nullable=False, default="pending")
        last_error = Column(String(500), nullable=False, default="")

    def sync_music_artist(db, artist):
        sync = db.get(ArtistMusicSync, artist.id)
        if not sync:
            sync = ArtistMusicSync(artist_id=artist.id, status="pending", last_error="")
            db.add(sync)
        sync.status = "pending"
        db.commit()
        base_url = os.getenv("SAL_MUSIC_API_URL", "").strip().rstrip("/")
        api_key = os.getenv("SAL_MUSIC_API_KEY", "").strip()
        source = os.getenv("SAL_MUSIC_SOURCE_ID", "").strip()
        try:
            parts = urlsplit(base_url)
            if parts.scheme not in {"http", "https"} or not parts.hostname or parts.username or parts.password or parts.query or parts.fragment:
                raise ValueError("SAL_MUSIC_API_URL fehlt oder ist ungültig.")
            if not api_key or not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", source):
                raise ValueError("SAL_MUSIC_API_KEY oder SAL_MUSIC_SOURCE_ID fehlt.")
            profile = db.get(ArtistProfile, artist.id)
            content = db.get(ArtistContent, artist.id)
            platforms = (content.links or {}).get("platforms", {}) if content else {}
            payload = {"name": artist.name, "bio": content.preview if content else "",
                       "about_text": content.about if content else "", "website_url": profile.website if profile else ""}
            try:
                overview = video_channel_request('/internal/agency/overview')
                linked_channel = next((entry for entry in overview.get('channels', []) if entry.get('artist_id') == artist.id), None)
                if linked_channel and isinstance(linked_channel.get('id'), int):
                    payload['video_channel_id'] = linked_channel['id']
            except (HTTPError, URLError, OSError, ValueError, TypeError, KeyError):
                # Music synchronization remains available even if SAL Videos is temporarily offline.
                pass
            payload.update({key + "_url": platforms.get(key, "") for key in ("instagram", "youtube", "tiktok", "spotify", "soundcloud")})
            request = OutboundRequest(base_url + f"/api/agency/v1/{source}/artists/{artist.id}",
                                      data=json.dumps(payload, ensure_ascii=False).encode("utf-8"), method="PUT",
                                      headers={"Authorization": "Bearer " + api_key, "Content-Type": "application/json"})
            with build_opener(NoRedirect()).open(request, timeout=8) as response:
                result = json.loads(response.read(4096))
            if not isinstance(result.get("artist_id"), int) or result["artist_id"] < 1:
                raise ValueError("Ungültige Antwort von SAL Music.")
            sync.music_artist_id, sync.status, sync.last_error = result["artist_id"], "synced", ""
        except (HTTPError, URLError, OSError, ValueError, TypeError) as exc:
            sync.status = "error"
            sync.last_error = ("SAL Music hat die Anfrage abgelehnt (HTTP " + str(exc.code) + ")." if isinstance(exc, HTTPError)
                               else "Synchronisierung fehlgeschlagen. Konfiguration und Verbindung prüfen.")
        db.commit()
        return sync

    def sync_music_releases(db, artist):
        """Send release metadata to SAL Music without copying the audio files.

        SAL Music receives only source filenames and reads them from the shared
        Agency upload volume mounted read-only in its own container.
        """
        sync = db.get(ArtistMusicSync, artist.id)
        if not sync or not sync.music_artist_id:
            sync = sync_music_artist(db, artist)
        if sync.status != 'synced':
            return sync, 0
        base_url = os.getenv('SAL_MUSIC_API_URL', '').strip().rstrip('/')
        api_key = os.getenv('SAL_MUSIC_API_KEY', '').strip()
        source = os.getenv('SAL_MUSIC_SOURCE_ID', '').strip()
        try:
            if not base_url or not api_key or not re.fullmatch(r'[A-Za-z0-9_-]{1,64}', source):
                raise ValueError('SAL Music ist nicht konfiguriert.')
            releases = db.execute(text('''SELECT id,title,kind,release_date,cover_url,publish_video
                                          FROM agency_artist_releases
                                          WHERE artist_id=:artist_id AND publish_music=TRUE
                                          ORDER BY release_date NULLS LAST,id'''), {'artist_id': artist.id}).mappings().all()
            payload_releases = []
            for release in releases:
                tracks = db.execute(text('''SELECT id,title,position,audio_file
                                            FROM agency_artist_release_tracks
                                            WHERE release_id=:release_id AND audio_file<>''
                                            ORDER BY position,id'''), {'release_id': release['id']}).mappings().all()
                manifest_tracks = [{'external_id': row['id'], 'title': row['title'], 'position': row['position'],
                                    'source_filename': row['audio_file'], 'source_cover_url': release['cover_url'] or '',
                                    'show_in_video': bool(release['publish_video'])} for row in tracks]
                if manifest_tracks:
                    payload_releases.append({'external_id': release['id'], 'title': release['title'],
                                             'release_type': release['kind'],
                                             'release_date': release['release_date'].isoformat() if release['release_date'] else '',
                                             'tracks': manifest_tracks})
            request = OutboundRequest(base_url + f'/api/agency/v1/{source}/artists/{artist.id}/releases',
                                      data=json.dumps({'releases': payload_releases}, ensure_ascii=False).encode('utf-8'), method='PUT',
                                      headers={'Authorization': 'Bearer ' + api_key, 'Content-Type': 'application/json'})
            with build_opener(NoRedirect()).open(request, timeout=15) as response:
                result = json.loads(response.read(4096))
            if not result.get('ok'):
                raise ValueError('Ungültige Antwort von SAL Music.')
            sync.status, sync.last_error = 'synced', ''
            db.commit()
            return sync, len(payload_releases)
        except (HTTPError, URLError, OSError, ValueError, TypeError) as exc:
            sync.status = 'error'
            sync.last_error = ('SAL Music hat die Veröffentlichung abgelehnt (HTTP ' + str(exc.code) + ').'
                               if isinstance(exc, HTTPError) else 'Veröffentlichungen konnten nicht mit SAL Music synchronisiert werden.')
            db.commit()
            return sync, 0

    class Post(base):
        __tablename__ = "agency_posts"
        id = Column(Integer, primary_key=True)
        author = Column(String, nullable=False)
        title = Column(String(160), nullable=False)
        body = Column(Text, nullable=False)
        keywords = Column(String(400), nullable=False)
        link = Column(String(2048), nullable=False)
        media = Column(String(2048), nullable=False)

    class Delivery(base):
        __tablename__ = "agency_deliveries"
        post_id = Column(Integer, ForeignKey(Post.id), primary_key=True)
        channel = Column(String(30), primary_key=True)
        caption = Column(Text, nullable=False)
        state = Column(String(16), nullable=False)
        revision = Column(String(64), nullable=False)

    class PostMetadata(base):
        __tablename__ = "agency_post_metadata"
        post_id = Column(Integer, ForeignKey(Post.id), primary_key=True)
        values = Column(JSON, nullable=False)

    class PostPublishProfile(base):
        __tablename__ = "agency_post_publish_profiles"
        post_id = Column(Integer, ForeignKey(Post.id), primary_key=True)
        profile_id = Column(Integer, nullable=False)

    class Connection(base):
        __tablename__ = "agency_connections"
        channel = Column(String(30), primary_key=True)
        publish_url = Column(String(2048), nullable=False)
        test_url = Column(String(2048), nullable=False)
        token = Column(Text, nullable=False)

    class Media(base):
        __tablename__ = "agency_media_settings"
        id = Column(Integer, primary_key=True)
        radio_url = Column(String(2048), nullable=False, default="")
        webrtc_url = Column(String(2048), nullable=False, default="")
        hls_url = Column(String(2048), nullable=False, default="")
        rtmp_url = Column(String(2048), nullable=False, default="")

    class Track(base):
        __tablename__ = "agency_tracks"
        id = Column(Integer, primary_key=True)
        title = Column(String(160), nullable=False)
        artist = Column(String(160), nullable=False)
        filename = Column(String(100), nullable=False)

    class Guest(base):
        __tablename__ = "agency_guests"
        id = Column(String(32), primary_key=True)
        name = Column(String(160), nullable=False)
        token_hash = Column(String(64), nullable=False)
        expires = Column(DateTime, nullable=False)
        revoked = Column(Integer, nullable=False, default=0)

    FRONT_PAGE_DEFAULTS = (
        ('SAL Record', 'salrecord', 'Musik, Releases und Künstler von SAL Record.'),
        ('SAL Agency', 'salagency', 'Die offizielle Website der SAL Agency.'),
        ('SAL Studios', 'salstudios', 'Produktionen, Studio und kreative Projekte von SAL Studios.'),
        ('SAL Shop', 'salshop', 'Angebote und Produkte der SAL Unternehmensgruppe.'),
    )

    def ensure_front_pages(db):
        existing = {row.slug for row in db.query(FrontPage.slug).all()}
        created = [FrontPage(name=name, slug=slug, title=name, description=description,
                             body=description, published=True)
                   for name, slug, description in FRONT_PAGE_DEFAULTS if slug not in existing]
        if created:
            db.add_all(created)
            db.commit()
        for page in db.query(FrontPage).all():
            if not db.query(FrontPageSection).filter_by(front_page_id=page.id).first():
                db.add(FrontPageSection(front_page_id=page.id, slug='startseite', title='Startseite', body=page.body, sort_order=10, visible=True))
            if db.get(FrontPageShop, page.id) is None:
                db.add(FrontPageShop(front_page_id=page.id, enabled=False))
        db.commit()

    @app.middleware("http")
    async def agency_boundary(request, call_next):
        path = request.url.path
        if path.startswith(LEGACY_PREFIXES):
            return Response(status_code=404)
        if (path == "/login" or path.startswith("/agency/")) and request.method == "POST" and not path.startswith("/agency/media-auth/"):
            origin = request.headers.get("origin")
            fetch_site = request.headers.get("sec-fetch-site")
            opaque_same_origin = origin == "null" and fetch_site == "same-origin"
            if fetch_site in {"cross-site", "same-site"} or (
                origin and not opaque_same_origin
                and urlsplit(origin).netloc.lower() != request.headers.get("host", "").lower()
            ):
                return Response(status_code=403)
        # Alias domains stay on their own host and resolve to the matching
        # front page. The public page route then renders /@<slug>.
        host = request.headers.get('host', '').split(':', 1)[0].strip().lower().rstrip('.')
        if request.method == 'GET' and path == '/' and host:
            db_source = get_db()
            try:
                db = next(db_source)
                ensure_front_pages(db)
                page = db.query(FrontPage).filter(FrontPage.alias_domain == host, FrontPage.published.is_(True)).first()
                if page:
                    return RedirectResponse('/@' + page.slug, status_code=307)
            finally:
                db_source.close()
        return await call_next(request)

    def account(request: Request, db=Depends(get_db)):
        user = current_user(request, db)
        if not user:
            raise HTTPException(303, headers={"Location": "/agency/login"})
        return user

    def editor(user=Depends(account)):
        if user.role not in {"admin", "edit"}:
            raise HTTPException(403)
        return user

    def admin(user=Depends(account)):
        if user.role != "admin":
            raise HTTPException(403)
        return user

    def saved(tab, note="", **params):
        return RedirectResponse(f"/agency/{tab}?" + urlencode({"notice": note, **params}), status_code=303)

    def password_cipher():
        """Derive a stable Fernet key from the deployment secret without storing it in the DB."""
        secret = os.environ.get('SECRET_SALT', '')
        if len(secret) < 16:
            raise HTTPException(503, 'Passwortspeicher ist nicht konfiguriert.')
        key = base64.urlsafe_b64encode(hashlib.sha256(('sal-password-vault:' + secret).encode()).digest())
        return Fernet(key)

    def vault_password(value):
        try:
            return password_cipher().decrypt(value.encode()).decode()
        except (InvalidToken, UnicodeError, AttributeError):
            return ''

    def valid_vault_text(value, maximum):
        value = (value or '').strip()
        if len(value) > maximum or '\x00' in value:
            raise HTTPException(422, 'Ungültige Eingabe.')
        return value

    def user_password_folder(db, user, folder_id):
        if not folder_id:
            return None
        folder = db.get(PasswordFolder, folder_id)
        if not folder or folder.owner_id != user.id:
            raise HTTPException(404, 'Ordner nicht gefunden.')
        return folder

    def vault_custom_fields(raw):
        fields = []
        for line in (raw or '').splitlines():
            key, sep, value = line.partition(':')
            key, value = key.strip(), value.strip()
            if not sep or not key or len(key) > 100 or len(value) > 1000:
                raise HTTPException(422, 'Benutzerdefinierte Felder müssen als „Name: Wert“ angegeben werden.')
            fields.append({'name': key, 'value': value})
        if len(fields) > 20:
            raise HTTPException(422, 'Zu viele benutzerdefinierte Felder.')
        return fields

    @app.get("/agency/admin/shirtee")
    def shirtee_admin(db=Depends(get_db), user=Depends(admin)):
        configured = bool(os.getenv("SAL_SHIRTEE_API_KEY", "").strip())
        state = "API-Schlüssel ist konfiguriert." if configured else "Noch kein API-Schlüssel konfiguriert."
        body = (f'<p>{e(state)}</p><p>Der Schlüssel wird auf dem Server über SAL_SHIRTEE_API_KEY gesetzt.</p>'
                '<p>Der Verbindungstest liest ausschließlich den Produktkatalog. Er legt keine Bestellungen an.</p>'
                '<form method="post" action="/agency/admin/shirtee/test"><button>Verbindung testen</button></form>')
        return portal_page(db, user, "admin", "Shirtee-Anbindung", body, "")

    @app.get("/agency/admin/sal-ai")
    def sal_ai_studio_admin(db=Depends(get_db), user=Depends(admin)):
        sso_sec = (os.getenv("SAL_AI_SSO_SECRET") or os.getenv("SAL_MUSIC_SSO_SECRET") or os.getenv("SAL_MUSIC_API_KEY") or os.getenv("SECRET_SALT") or "").strip()
        api_key = (os.getenv("SAL_MUSIC_API_KEY") or os.getenv("SAL_AGENCY_API_KEY") or os.getenv("SECRET_SALT") or "").strip()
        body = (
            '<p>Hier findest du die beiden Schlüssel, die du in <strong>SAL AI Studio → Admin CP → SAL SSO &amp; API</strong> einträgst, '
            'damit SSO-Login, Profil-Wechsler und Mediathek-Upload automatisch funktionieren:</p>'
            '<div style="display:grid;gap:12px;max-width:680px;margin:14px 0">'
            '<div style="padding:12px;border:1px solid #cbd5e1;border-radius:10px;background:#f8fafc">'
            '<label style="display:block;font-weight:700;margin-bottom:6px">1. SAL SSO Secret (<code>SAL_MUSIC_SSO_SECRET</code>)</label>'
            f'<div style="display:flex;gap:8px"><input id="salAiSsoSec" type="text" readonly value="{e(sso_sec)}" style="flex:1;font-family:monospace;padding:8px;border:1px solid #cbd5e1;border-radius:6px">'
            '<button type="button" onclick="navigator.clipboard.writeText(document.getElementById(\'salAiSsoSec\').value);this.textContent=\'✓ Kopiert!\'">📋 Kopieren</button></div>'
            '</div>'
            '<div style="padding:12px;border:1px solid #cbd5e1;border-radius:10px;background:#f8fafc">'
            '<label style="display:block;font-weight:700;margin-bottom:6px">2. SAL Agency / SAL Music API-Key (<code>SAL_AGENCY_API_KEY</code>)</label>'
            f'<div style="display:flex;gap:8px"><input id="salAiApiKey" type="text" readonly value="{e(api_key)}" style="flex:1;font-family:monospace;padding:8px;border:1px solid #cbd5e1;border-radius:6px">'
            '<button type="button" onclick="navigator.clipboard.writeText(document.getElementById(\'salAiApiKey\').value);this.textContent=\'✓ Kopiert!\'">📋 Kopieren</button></div>'
            '</div>'
            '</div>'
            '<p style="font-size:13px;color:#475569">URLs (in SAL AI Studio bereits automatisch hinterlegt): '
            'Backend <code>https://example.local</code> · Musik <code>https://example.local</code> · SSO <code>https://example.local</code> · Videos <code>https://example.local</code></p>'
        )
        return portal_page(db, user, "admin", "🤖 SAL AI Studio (SSO & API-Schlüssel)", body, "")

    @app.post("/agency/admin/shirtee/test")
    def shirtee_test(db=Depends(get_db), user=Depends(admin)):
        key = os.getenv("SAL_SHIRTEE_API_KEY", "").strip()
        if not key or any(ord(c) < 33 or ord(c) > 126 for c in key):
            return portal_page(db, user, "admin", "Shirtee-Anbindung", "<p>Bitte zuerst einen gültigen API-Schlüssel konfigurieren.</p>", "")
        request = OutboundRequest("https://api.shirtee.cloud/apiOrder/products?Limit=10&Offset=0",
                                  headers={"X-API-Key": key, "Accept": "application/json"})
        try:
            with build_opener(NoRedirect()).open(request, timeout=10) as response:
                payload = response.read(1048577)
                if len(payload) > 1048576:
                    raise ValueError("response too large")
                products = json.loads(payload)
                if not isinstance(products, list):
                    raise ValueError("unexpected response")
        except (HTTPError, URLError, OSError, ValueError):
            return portal_page(db, user, "admin", "Shirtee-Anbindung", "<p>Verbindung fehlgeschlagen. Bitte API-Schlüssel und Serververbindung prüfen.</p>", "")
        rows = ''.join(f'<li>{e(str(p.get("product_name", "")))} · {e(str(p.get("main_sku", "")))}</li>' for p in products if isinstance(p, dict))
        return portal_page(db, user, "admin", "Shirtee-Anbindung", '<p>Verbindung erfolgreich. Katalogvorschau:</p><ul>' + (rows or '<li>Keine Produkte gefunden.</li>') + '</ul>', "")

    def media_settings(db):
        return db.get(Media, 1) or Media(
            radio_url="", webrtc_url=os.getenv("SAL_WEBRTC_URL", ""),
            hls_url=os.getenv("SAL_HLS_URL", ""), rtmp_url=os.getenv("SAL_RTMP_URL", ""),
        )

    def item(db, model, key):
        row = db.get(model, key)
        if row is None:
            raise HTTPException(404)
        return row

    def portal_page(db, user, tab, title, body, notice, *, sidebar="", section=None, custom_header=False):
        if section is not None:
            sidebar = section_sidebar(db, user, tab, section)
        alert = f'<div class="alert" role="status">{e(notice)}</div>' if notice else ""
        card = body if custom_header else f'<div class="card"><h1>{e(title)}</h1>{body}</div>'
        if sidebar:
            card = f'<div class="agency-artist-workspace"><div class="admin-workspace">{sidebar}{card}</div></div>'
        content = f'<div class="agency-content">{alert}{card}</div>'
        return HTMLResponse(render_layout(user, db, tab, content), headers={
            "Cache-Control": "no-store", "Referrer-Policy": "same-origin",
        })

    def video_channel_request(path, fields=None, *, actor_id=None, channel_admin=False, content_artist_id=None):
        audience = 'sal-videos-artist-content' if content_artist_id is not None else 'sal-videos-admin'
        claims = {'iss':'sal-agency', 'aud':audience, 'exp':int(time.time())+60}
        if actor_id is not None:
            claims['sub'] = str(actor_id)
        if content_artist_id is not None:
            claims['artist_id'] = content_artist_id
        if channel_admin:
            claims['channel_admin'] = True
        secret = os.environ.get('SAL_VIDEO_SSO_SECRET') or os.environ.get('SECRET_SALT')
        if not secret:
            raise ValueError('SAL-Videos-Schlüssel fehlt.')
        token = jwt.encode(claims, secret, algorithm='HS256')
        data = urlencode(fields).encode() if fields is not None else None
        req = OutboundRequest('http://sal-videos:8000' + path, data=data, headers={'Authorization':'Bearer ' + token, 'Accept':'application/json'})
        with build_opener(ProxyHandler({}), NoRedirect()).open(req, timeout=8) as response:
            return json.loads(response.read(1024 * 1024))

    def social_fanpage_request(path, fields=None, *, actor_id):
        secret = os.environ.get('SECRET_SALT', '')
        if not secret:
            raise ValueError('SAL-Social-Schlüssel fehlt.')
        claims = {'iss': 'sal-agency', 'aud': 'sal-social-admin', 'exp': int(time.time()) + 60,
                  'sub': str(actor_id), 'fanpage_admin': True}
        token = jwt.encode(claims, secret, algorithm='HS256')
        base = os.environ.get('SAL_SOCIAL_API_URL', 'http://sal-social:5000').rstrip('/')
        data = urlencode(fields).encode() if fields is not None else None
        req = OutboundRequest(base + path, data=data,
                              headers={'Authorization': 'Bearer ' + token, 'Accept': 'application/json'})
        with build_opener(ProxyHandler({}), NoRedirect()).open(req, timeout=8) as response:
            return json.loads(response.read(1024 * 1024))

    def artist_channel_slug(db, artist):
        row = db.execute(text('SELECT slug FROM agency_artist_websites WHERE artist_id=:artist_id'), {'artist_id': artist.id}).first()
        if row and isinstance(row[0], str) and re.fullmatch(r'[a-z0-9]+(?:[-_][a-z0-9]+)*', row[0]):
            return row[0]
        return re.sub(r'[^a-z0-9_-]+', '-', artist.name.casefold()).strip('-_')[:64] or f'artist-{artist.id}'

    @app.get('/agency/artists/{artist_id}/channels')
    def artist_channels(artist_id: int, notice: str = '', db=Depends(get_db), user=Depends(admin)):
        artist = item(db, Artist, artist_id)
        slug = artist_channel_slug(db, artist)
        body = f'''<p>Verknüpfe dieses Künstlerprofil mit den eigenen SAL-Plattformen.</p>
        <p>Für den Video-Button auf einer verknüpften Social-Fanpage muss der Video-Channel zusätzlich beim Künstlerprofil in <a href="/SALMUSIC/admin#artist-list">SAL Music</a> zugeordnet sein. Die Auswahl von SAL Videos hier ändert diese Zuordnung nicht.</p>
        <div style="overflow-x:auto"><table class="platform-link-table"><thead><tr><th>Plattform</th><th>Verknüpftes Profil</th><th>Aktion</th></tr></thead><tbody>
        <tr data-platform-row="video"><th scope="row">SAL Videos</th><td><label><span class="sr-only">SAL-Videos-Channel</span><select disabled><option>Wird geladen …</option></select></label></td><td><button type="button" disabled>Speichern</button></td></tr>
        <tr data-platform-row="music"><th scope="row">SAL Music</th><td><label><span class="sr-only">SAL-Music-Künstlerprofil</span><select disabled><option>Wird geladen …</option></select></label></td><td><button type="button" disabled>Speichern</button></td></tr>
        <tr data-platform-row="social"><th scope="row">SAL Social</th><td><label><span class="sr-only">SAL-Social-Fanpage</span><select disabled><option>Wird geladen …</option></select></label></td><td><button type="button" disabled>Speichern</button></td></tr>
        </tbody></table></div>
        <p><button class="btn" type="button" data-open-link="video">Mit SAL Videos verknüpfen</button> <button class="btn btn-secondary" type="button" data-open-link="music">Mit SAL Music verknüpfen</button></p>
        <p id="platform-link-status" role="status"></p>
        <dialog id="platform-video"><h2>SAL Videos</h2><div data-link-content>Lädt …</div><button type="button" data-close-link>Schließen</button></dialog>
        <dialog id="platform-music"><h2>SAL Music</h2><div data-link-content>Lädt …</div><button type="button" data-close-link>Schließen</button></dialog>
        <style>.agency-content dialog{{width:min(560px,94vw);border:0;border-radius:12px;padding:22px;box-shadow:0 18px 42px #0f172a66}}.agency-content dialog::backdrop{{background:#0f172a99}}.platform-choice{{display:block;padding:9px;border:1px solid #cbd5e1;border-radius:7px;margin:8px 0}}.platform-danger{{margin-top:22px;padding:15px;border:1px solid #fecaca;border-radius:9px}}.platform-danger summary{{font-weight:700;color:#991b1b;cursor:pointer}}.platform-danger button{{background:#b91c1c;color:#fff}}</style>
        <script>(function(){{const root='/agency/artists/{artist.id}/platform-links/';const out=document.getElementById('platform-link-status');const esc=v=>String(v).replace(/[&<>]/g,c=>({{'&':'&amp;','<':'&lt;','>':'&gt;'}}[c]));async function api(path,opt){{const r=await fetch(root+path,opt);const d=await r.json();if(!r.ok)throw Error(d.detail||'Verknüpfung fehlgeschlagen.');return d}}async function video(){{const box=document.querySelector('#platform-video [data-link-content]');const d=await api('video');if(!d.connected){{box.innerHTML='<p>Bitte einmal mit deinem SAL-Suite-Konto bei SAL Videos anmelden.</p><a class="btn" target="_blank" rel="noopener" href="/SALVideos/sso/start">Bei SAL Videos anmelden</a> <button type="button" data-refresh-video>Danach aktualisieren</button>';return}}const choice=(d.channels||[]).filter(c=>!c.artist_id||c.artist_id=={artist.id}).map(c=>'<label class="platform-choice"><input type="radio" name="channel" value="'+c.id+'"> '+esc(c.title)+' (@'+esc(c.name)+')</label>').join('');box.innerHTML='<p>Angemeldet als <strong>'+esc(d.username)+'</strong>.</p>'+(d.current?'<p>Aktuell verknüpft: <strong>'+esc(d.current.title)+'</strong> (@'+esc(d.current.name)+')</p>':'')+'<form id="video-link-form">'+choice+'<label class="platform-choice"><input type="radio" name="channel" value="0" checked> Neuen Channel <strong>@{e(slug)}</strong> erstellen</label><button class="btn">Verknüpfen</button></form>'+(d.current?'<button type="button" data-disconnect-video>Verknüpfung beenden</button>':'')}}async function music(){{const box=document.querySelector('#platform-music [data-link-content]');const d=await api('music');box.innerHTML=d.connected?'<p>Verknüpftes Künstlerprofil: <strong>'+esc(d.name)+'</strong>.</p><button data-disconnect-music>Verknüpfung beenden</button>':'<p>SAL Music arbeitet mit Künstlerprofilen statt Channels.</p><button class="btn" data-connect-music>Mit SAL Music verknüpfen</button>'}}document.addEventListener('click',async ev=>{{const which=ev.target.dataset.openLink;if(which){{const dialog=document.getElementById('platform-'+which);dialog.showModal();try{{await (which==='video'?video():music())}}catch(err){{out.textContent=err.message}}}}if(ev.target.matches('[data-close-link]'))ev.target.closest('dialog').close();if(ev.target.matches('[data-refresh-video]'))video();if(ev.target.matches('[data-disconnect-video]')){{try{{out.textContent=(await api('video/disconnect',{{method:'POST'}})).message;video()}}catch(err){{out.textContent=err.message}}}}if(ev.target.matches('[data-connect-music]')){{try{{out.textContent=(await api('music',{{method:'POST'}})).message;music()}}catch(err){{out.textContent=err.message}}}}if(ev.target.matches('[data-disconnect-music]')){{try{{out.textContent=(await api('music/disconnect',{{method:'POST'}})).message;music()}}catch(err){{out.textContent=err.message}}}}}});document.addEventListener('submit',async ev=>{{if(ev.target.id!=='video-link-form')return;ev.preventDefault();try{{out.textContent=(await api('video',{{method:'POST',headers:{{'Content-Type':'application/x-www-form-urlencoded'}},body:new URLSearchParams({{channel_id:new FormData(ev.target).get('channel')}})}})).message;video()}}catch(err){{out.textContent=err.message}}}})}})();</script>'''
        body += '''<script>document.addEventListener('submit',async function(event){const form=event.target;if(form.id!=='video-link-form')return;event.preventDefault();event.stopImmediatePropagation();const status=document.getElementById('platform-link-status');try{const endpoint=location.pathname.slice(0,-9)+'/platform-links/video';const response=await fetch(endpoint,{method:'POST',credentials:'same-origin',headers:{'Content-Type':'application/x-www-form-urlencoded'},body:new URLSearchParams({channel_id:new FormData(form).get('channel')||'0'})});const result=await response.json();if(!response.ok)throw Error(result.detail||'Verknüpfung fehlgeschlagen.');status.textContent=result.message||'Verknüpft.';form.closest('dialog').close()}catch(error){status.textContent=error.message}},true);</script>'''
        body += f'''<script>(function(){{const base='/agency/artists/{artist.id}/platform-links/music';const esc=v=>String(v||'').replace(/[&<>"']/g,c=>({{'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}}[c]));async function addExistingChoice(){{try{{const r=await fetch(base+'/options',{{credentials:'same-origin'}});const d=await r.json();if(!r.ok)throw Error(d.detail||'SAL Music nicht erreichbar.');const available=(d.artists||[]).filter(a=>!a.external_id||a.external_id=={artist.id});if(!available.length)return;const box=document.querySelector('#platform-music [data-link-content]');if(!box||box.querySelector('[data-existing-music]'))return;const choices=available.map(a=>'<option value="'+esc(a.id)+'">'+esc(a.name)+(a.external_id?' (bereits verknüpft)':'')+'</option>').join('');box.insertAdjacentHTML('beforeend','<details data-existing-music><summary>Bestehendes SAL-Music-Künstlerprofil verknüpfen</summary><form id="music-existing-form"><select name="music_artist_id" required>'+choices+'</select><button class="btn">Profil verknüpfen</button></form></details>')}}catch(error){{document.getElementById('platform-link-status').textContent=error.message}}}}document.addEventListener('click',event=>{{if(event.target.dataset.openLink==='music'){{setTimeout(addExistingChoice,300);setTimeout(addExistingChoice,900)}}}});document.addEventListener('submit',async event=>{{if(event.target.id!=='music-existing-form')return;event.preventDefault();event.stopImmediatePropagation();try{{const r=await fetch(base,{{method:'POST',credentials:'same-origin',headers:{{'Content-Type':'application/x-www-form-urlencoded'}},body:new URLSearchParams(new FormData(event.target))}});const d=await r.json();if(!r.ok)throw Error(d.detail||'Verknüpfung fehlgeschlagen.');document.getElementById('platform-link-status').textContent=d.message||'Verknüpft.';event.target.closest('dialog').close()}}catch(error){{document.getElementById('platform-link-status').textContent=error.message}}}},true)}})()</script>'''
        body += '''<style>.platform-link-table{width:100%;border-collapse:collapse}.platform-link-table th,.platform-link-table td{text-align:left;padding:10px;border-bottom:1px solid #cbd5e1}.platform-link-table select{width:100%;min-width:220px}.platform-link-table .sr-only{position:absolute;width:1px;height:1px;overflow:hidden;clip-path:inset(50%)}</style>
        <script>(function(){
          const root='/agency/artists/__ARTIST_ID__/platform-links/', artistId=__ARTIST_ID__;
          const status=document.getElementById('platform-link-status');
          async function api(path,options){
            const response=await fetch(root+path,{credentials:'same-origin',...options});
            const data=await response.json();
            if(!response.ok)throw new Error(data.detail||'Verknüpfung fehlgeschlagen.');
            return data;
          }
          async function load(kind){
            const row=document.querySelector('[data-platform-row="'+kind+'"]'), select=row.querySelector('select'), button=row.querySelector('button');
            select.disabled=button.disabled=true;
            try{
              const data=await api(kind==='video'?'video/admin-options':kind==='social'?'social/options':'music/options');
              const items=kind==='video'?data.channels:kind==='social'?data.pages:data.artists;
              if(!Array.isArray(items))throw new Error('Ungültige Plattformdaten.');
              const linkedId=kind==='social'?Number(data.music_artist_id):artistId;
              const linkedValue=item=>kind==='video'?item.artist_id:kind==='social'?item.music_artist_id:item.external_id;
              const currentItems=items.filter(item=>Number(linkedValue(item))===linkedId);
              if(kind==='social'&&currentItems.length>1)throw new Error('Mehrere Fanpages sind verknüpft. Bitte diese zuerst in SAL Social verwalten.');
              const current=currentItems[0];
              select.replaceChildren(new Option('Keine Verknüpfung',''));
              for(const item of items){
                const linked=linkedValue(item);
                if(linked && Number(linked)!==linkedId)continue;
                const name=kind==='video'?item.title+' (@'+item.name+')'+(item.username?' · Konto: '+item.username:''):kind==='social'?item.name+' (@'+item.nickname+')':item.name;
                select.add(new Option(name,String(item.id)));
              }
              select.value=current?String(current.id):'';
              select.dataset.originalValue=select.value;
              select.disabled=button.disabled=false;
            }catch(error){select.replaceChildren(new Option('Nicht verfügbar',''));status.textContent=error.message}
          }
          for(const row of document.querySelectorAll('[data-platform-row]')){
            const kind=row.dataset.platformRow;
            row.querySelector('button').addEventListener('click',async()=>{
              const select=row.querySelector('select'), button=row.querySelector('button'), value=select.value;
              if(value===select.dataset.originalValue){status.textContent='Keine Änderung.';return}
              select.disabled=button.disabled=true;
              try{
                const path=kind==='social'?'social':kind+(value?'':'/disconnect');
                const field=kind==='video'?'channel_id':'music_artist_id';
                const values=kind==='social'?{page_id:value||'0',previous_page_id:select.dataset.originalValue||'0'}:(value?{[field]:value}:{});
                const result=await api(path,{method:'POST',headers:{'Content-Type':'application/x-www-form-urlencoded'},body:new URLSearchParams(values)});
                status.textContent=result.message;
                await load(kind);
                if(kind==='music')await load('social');
              }catch(error){await load(kind);status.textContent=error.message}
            });
            load(kind);
          }
          for(const dialog of document.querySelectorAll('#platform-video,#platform-music'))
            dialog.addEventListener('close',()=>load(dialog.id==='platform-video'?'video':'music'));
        })();</script>'''.replace('__ARTIST_ID__', str(artist.id))
        body += '''<details class="platform-danger"><summary>Gefahrenbereich: Plattformprofil löschen</summary><p>Das Löschen eines Plattformprofils kann nicht rückgängig gemacht werden. Die Künstlerseite im SAL Agency Portal bleibt bestehen.</p><p><button type="button" id="delete-video-channel">SAL-Videos-Channel löschen</button> <button type="button" id="delete-music-profile">SAL-Music-Künstlerprofil löschen</button></p></details><script>(function(){const status=document.getElementById('platform-link-status');const root=location.pathname.replace(/\/channels$/, '/platform-links/');async function remove(button,endpoint,label){if(!confirm(label+' wirklich endgültig löschen?'))return;button.disabled=true;try{const response=await fetch(root+endpoint,{method:'POST',credentials:'same-origin'});const result=await response.json();if(!response.ok)throw Error(result.detail||'Löschen fehlgeschlagen.');status.textContent=result.message||'Gelöscht.';location.reload()}catch(error){status.textContent=error.message;button.disabled=false}}document.getElementById('delete-video-channel').addEventListener('click',function(){remove(this,'video/delete','Den SAL-Videos-Channel samt seinen Videos')});document.getElementById('delete-music-profile').addEventListener('click',function(){remove(this,'music/delete','Das SAL-Music-Künstlerprofil samt Veröffentlichungen')})})();</script>'''
        return artist_websites.workspace(db, user, artist.id, 'channels', 'Künstler-Kanäle', body, notice)

    @app.post('/agency/artists/{artist_id}/channels')
    def assign_artist_channel(artist_id: int, channel_id: int = Form(0), db=Depends(get_db), user=Depends(admin)):
        artist = item(db, Artist, artist_id)
        try:
            video_channel_request('/internal/agency/artist-channel', {'artist_id':artist.id, 'artist_name':artist.name[:100], 'artist_slug':artist_channel_slug(db, artist), 'owner_agency_id':user.id, 'channel_id':channel_id}, actor_id=user.id)
            notice = 'Channel wurde zugeordnet.'
        except (OSError, ValueError, KeyError, TypeError, HTTPError, URLError):
            notice = 'Zuordnung fehlgeschlagen. Bitte SAL Videos prüfen und dich dort zuerst mit deinem Suite-Konto anmelden.'
        return RedirectResponse(f'/agency/artists/{artist.id}/channels?' + urlencode({'notice':notice}), status_code=303)

    @app.get('/agency/artists/{artist_id}/platform-links/video')
    def artist_video_link_info(artist_id: int, db=Depends(get_db), user=Depends(admin)):
        artist = item(db, Artist, artist_id)
        try:
            own = video_channel_request('/internal/agency/artist-channel-options', actor_id=user.id)
            if not own.get('connected'):
                return JSONResponse({'connected': False})
            overview = video_channel_request('/internal/agency/overview')
            current = next((channel for channel in overview.get('channels', []) if channel.get('artist_id') == artist.id), None)
            own['current'] = current
            return JSONResponse(own)
        except (OSError, ValueError, KeyError, TypeError, HTTPError, URLError):
            raise HTTPException(503, 'SAL Videos ist derzeit nicht erreichbar.')

    @app.get('/agency/artists/{artist_id}/platform-links/video/admin-options')
    def artist_video_admin_options(artist_id: int, db=Depends(get_db), user=Depends(admin)):
        item(db, Artist, artist_id)
        try:
            overview = video_channel_request('/internal/agency/overview')
            channels = overview.get('channels')
            if not isinstance(channels, list):
                raise ValueError('Ungültige Channel-Daten.')
            return JSONResponse({'channels': channels})
        except (OSError, ValueError, KeyError, TypeError, HTTPError, URLError):
            raise HTTPException(503, 'SAL Videos ist derzeit nicht erreichbar.')

    @app.post('/agency/artists/{artist_id}/platform-links/video')
    def artist_video_link(artist_id: int, channel_id: int = Form(0), db=Depends(get_db), user=Depends(admin)):
        artist = item(db, Artist, artist_id)
        try:
            video_channel_request('/internal/agency/artist-channel', {
                'artist_id': artist.id, 'artist_name': artist.name[:100], 'artist_slug': artist_channel_slug(db, artist),
                'owner_agency_id': user.id, 'channel_id': channel_id,
            }, actor_id=user.id, channel_admin=True)
        except HTTPError as exc:
            try:
                detail = json.loads(exc.read(4096)).get('detail', '')
            except (ValueError, OSError, TypeError):
                detail = ''
            if exc.code == 409:
                raise HTTPException(409, detail or 'SAL Videos meldet einen Konflikt bei der Verknüpfung.')
            raise HTTPException(502, f'SAL Videos hat die Verknüpfung abgelehnt (HTTP {exc.code})' + (f': {detail}' if detail else '.'))
        except (OSError, ValueError, KeyError, TypeError, URLError):
            raise HTTPException(503, 'SAL Videos ist derzeit nicht erreichbar.')
        return JSONResponse({'message': 'SAL-Videos-Channel wurde verknüpft.'})

    @app.post('/agency/artists/{artist_id}/platform-links/video/disconnect')
    def artist_video_unlink(artist_id: int, db=Depends(get_db), user=Depends(admin)):
        item(db, Artist, artist_id)
        try:
            video_channel_request('/internal/agency/artist-channel/disconnect', {
                'artist_id': artist_id, 'owner_agency_id': user.id,
            }, actor_id=user.id, channel_admin=True)
        except (OSError, ValueError, KeyError, TypeError, HTTPError, URLError):
            raise HTTPException(503, 'Die SAL-Videos-Verknüpfung konnte nicht beendet werden.')
        return JSONResponse({'message': 'SAL-Videos-Verknüpfung wurde beendet.'})

    @app.post('/agency/artists/{artist_id}/platform-links/video/delete')
    def artist_video_delete(artist_id: int, db=Depends(get_db), user=Depends(admin)):
        item(db, Artist, artist_id)
        try:
            video_channel_request('/internal/agency/artist-channel/delete', {
                'artist_id': artist_id, 'owner_agency_id': user.id,
            }, actor_id=user.id)
        except HTTPError as exc:
            raise HTTPException(502, f'SAL-Videos-Channel konnte nicht gelöscht werden (HTTP {exc.code}).')
        except (OSError, ValueError, KeyError, TypeError, URLError):
            raise HTTPException(503, 'SAL Videos ist derzeit nicht erreichbar.')
        return JSONResponse({'message': 'SAL-Videos-Channel und seine Videos wurden gelöscht.'})

    @app.get('/agency/artists/{artist_id}/platform-links/music')
    def artist_music_link_info(artist_id: int, db=Depends(get_db), user=Depends(admin)):
        artist = item(db, Artist, artist_id)
        sync = db.get(ArtistMusicSync, artist.id)
        return JSONResponse({'connected': bool(sync and sync.music_artist_id and sync.status == 'synced'),
                             'name': artist.name, 'status': sync.status if sync else 'unlinked'})

    def linked_music_artist(db, artist_id):
        item(db, Artist, artist_id)
        sync = db.get(ArtistMusicSync, artist_id)
        if not sync or not sync.music_artist_id or sync.status != 'synced':
            raise HTTPException(409, 'Bitte zuerst ein SAL-Music-Künstlerprofil verknüpfen.')
        return sync.music_artist_id

    @app.get('/agency/artists/{artist_id}/platform-links/social/options')
    def artist_social_options(artist_id: int, db=Depends(get_db), user=Depends(admin)):
        music_artist_id = linked_music_artist(db, artist_id)
        try:
            result = social_fanpage_request('/internal/agency/fanpages', actor_id=user.id)
            if not isinstance(result.get('pages'), list):
                raise ValueError('Ungültige Fanpage-Daten.')
        except (OSError, ValueError, KeyError, TypeError, HTTPError, URLError):
            raise HTTPException(503, 'SAL Social ist derzeit nicht erreichbar.')
        return JSONResponse({'pages': result['pages'], 'music_artist_id': music_artist_id})

    @app.post('/agency/artists/{artist_id}/platform-links/social')
    def artist_social_link(artist_id: int, page_id: int = Form(...), previous_page_id: int = Form(...),
                           db=Depends(get_db), user=Depends(admin)):
        music_artist_id = linked_music_artist(db, artist_id)
        try:
            result = social_fanpage_request('/internal/agency/fanpage-link', {
                'music_artist_id': music_artist_id, 'page_id': page_id, 'previous_page_id': previous_page_id,
            }, actor_id=user.id)
            if result.get('ok') is not True:
                raise ValueError('Ungültige Antwort von SAL Social.')
        except HTTPError as exc:
            try:
                detail = json.loads(exc.read(4096)).get('error', '')
            except (ValueError, OSError, TypeError):
                detail = ''
            status = exc.code if exc.code in (400, 404, 409, 503) else 502
            raise HTTPException(status, detail or f'SAL Social hat die Verknüpfung abgelehnt (HTTP {exc.code}).')
        except (OSError, ValueError, KeyError, TypeError, URLError):
            raise HTTPException(503, 'Die SAL-Social-Verknüpfung konnte nicht geändert werden.')
        return JSONResponse({'message': 'SAL-Social-Fanpage wurde aktualisiert.'})

    @app.get('/agency/artists/{artist_id}/platform-links/music/options')
    def artist_music_link_options(artist_id: int, db=Depends(get_db), user=Depends(admin)):
        item(db, Artist, artist_id)
        base_url = os.getenv('SAL_MUSIC_API_URL', '').strip().rstrip('/')
        api_key, source = os.getenv('SAL_MUSIC_API_KEY', '').strip(), os.getenv('SAL_MUSIC_SOURCE_ID', '').strip()
        try:
            request = OutboundRequest(base_url + f'/api/agency/v1/{source}/artists',
                                      headers={'Authorization': 'Bearer ' + api_key, 'Accept': 'application/json'})
            with build_opener(NoRedirect()).open(request, timeout=8) as response:
                result = json.loads(response.read(65536))
            artists = result.get('artists', [])
            if not isinstance(artists, list):
                raise ValueError()
            return JSONResponse({'artists': artists})
        except (HTTPError, URLError, OSError, ValueError, TypeError):
            raise HTTPException(503, 'SAL Music ist derzeit nicht erreichbar.')

    @app.post('/agency/artists/{artist_id}/platform-links/music')
    def artist_music_link(artist_id: int, music_artist_id: int = Form(0), db=Depends(get_db), user=Depends(admin)):
        artist = item(db, Artist, artist_id)
        if music_artist_id:
            base_url = os.getenv('SAL_MUSIC_API_URL', '').strip().rstrip('/')
            api_key, source = os.getenv('SAL_MUSIC_API_KEY', '').strip(), os.getenv('SAL_MUSIC_SOURCE_ID', '').strip()
            if music_artist_id < 1 or not api_key or not re.fullmatch(r'[A-Za-z0-9_-]{1,64}', source):
                raise HTTPException(422, 'Ungültige SAL-Music-Künstlerauswahl.')
            try:
                request = OutboundRequest(base_url + f'/api/agency/v1/{source}/artists/{artist.id}/link/{music_artist_id}',
                                          data=b'', method='PUT', headers={'Authorization': 'Bearer ' + api_key})
                with build_opener(NoRedirect()).open(request, timeout=8) as response:
                    linked = json.loads(response.read(4096))
                if not isinstance(linked.get('artist_id'), int):
                    raise ValueError()
            except HTTPError as exc:
                raise HTTPException(409 if exc.code == 409 else 502, 'SAL-Music-Künstlerprofil konnte nicht verknüpft werden.')
            except (URLError, OSError, ValueError, TypeError):
                raise HTTPException(503, 'SAL Music ist derzeit nicht erreichbar.')
        sync = sync_music_artist(db, artist)
        if sync.status != 'synced':
            raise HTTPException(502, sync.last_error or 'SAL Music konnte nicht verbunden werden.')
        return JSONResponse({'message': 'SAL-Music-Künstlerprofil wurde verknüpft.'})

    @app.post('/agency/artists/{artist_id}/platform-links/music/disconnect')
    def artist_music_unlink(artist_id: int, db=Depends(get_db), user=Depends(admin)):
        item(db, Artist, artist_id)
        base_url = os.getenv('SAL_MUSIC_API_URL', '').strip().rstrip('/')
        api_key, source = os.getenv('SAL_MUSIC_API_KEY', '').strip(), os.getenv('SAL_MUSIC_SOURCE_ID', '').strip()
        if not base_url or not api_key or not re.fullmatch(r'[A-Za-z0-9_-]{1,64}', source):
            raise HTTPException(503, 'SAL Music ist nicht konfiguriert.')
        try:
            request = OutboundRequest(base_url + f'/api/agency/v1/{source}/artists/{artist_id}/link',
                                      method='DELETE', headers={'Authorization': 'Bearer ' + api_key})
            with build_opener(NoRedirect()).open(request, timeout=8) as response:
                result = json.loads(response.read(4096))
            if not result.get('ok'):
                raise ValueError('Ungültige Antwort von SAL Music.')
        except (HTTPError, URLError, OSError, ValueError, TypeError):
            raise HTTPException(503, 'Die SAL-Music-Verknüpfung konnte nicht beendet werden.')
        sync = db.get(ArtistMusicSync, artist_id)
        if sync:
            db.delete(sync)
            db.commit()
        return JSONResponse({'message': 'SAL-Music-Verknüpfung wurde beendet. Das bereits angelegte Plattformprofil bleibt erhalten.'})

    @app.post('/agency/artists/{artist_id}/platform-links/music/delete')
    def artist_music_delete(artist_id: int, db=Depends(get_db), user=Depends(admin)):
        item(db, Artist, artist_id)
        base_url = os.getenv('SAL_MUSIC_API_URL', '').strip().rstrip('/')
        api_key, source = os.getenv('SAL_MUSIC_API_KEY', '').strip(), os.getenv('SAL_MUSIC_SOURCE_ID', '').strip()
        if not base_url or not api_key or not re.fullmatch(r'[A-Za-z0-9_-]{1,64}', source):
            raise HTTPException(503, 'SAL Music ist nicht konfiguriert.')
        try:
            request = OutboundRequest(base_url + f'/api/agency/v1/{source}/artists/{artist_id}',
                                      data=b'', method='DELETE', headers={'Authorization': 'Bearer ' + api_key})
            with build_opener(NoRedirect()).open(request, timeout=8) as response:
                result = json.loads(response.read(4096))
            if not result.get('ok'):
                raise ValueError()
        except HTTPError as exc:
            raise HTTPException(502, f'SAL-Music-Künstlerprofil konnte nicht gelöscht werden (HTTP {exc.code}).')
        except (URLError, OSError, ValueError, TypeError):
            raise HTTPException(503, 'SAL Music ist derzeit nicht erreichbar.')
        sync = db.get(ArtistMusicSync, artist_id)
        if sync:
            db.delete(sync)
            db.commit()
        return JSONResponse({'message': 'SAL-Music-Künstlerprofil und seine Plattformdaten wurden gelöscht.'})

    from modules.agency_personal_services import install_agency_personal_services
    from modules.agency_mail import install_agency_mail

    install_agency_personal_services(
        app,
        get_db,
        account,
        portal_page,
        uploads_dir,
        User,
        PasswordFolder,
        PasswordEntry,
        ContactCache,
        PersonalCloudItem,
        PersonalCloudShare,
        AUDIO_TYPES,
        IMAGE_TYPES,
        NoRedirect,
        password_cipher,
        user_password_folder,
        valid_vault_text,
        vault_custom_fields,
        vault_password,
        web_url,
    )
    mail_domain, mail_origin = install_agency_mail(
        app,
        get_db,
        account,
        admin,
        portal_page,
        User,
        MailDomain,
        MailboxPortalLink,
    )


    def front_page_slug(value):
        slug = value.strip().lstrip('@').lower()
        if not re.fullmatch(r'[a-z0-9][a-z0-9-]{0,63}', slug):
            raise HTTPException(422, 'Ungültiger Slug. Erlaubt sind Kleinbuchstaben, Zahlen und Bindestriche.')
        return slug

    def front_page_nav(pages, active_id):
        active = next((page for page in pages if page.id == active_id), None)
        logo = (f'<img src="/uploads/{e(active.logo_filename)}" alt="" class="front-page-picker-logo">'
                if active and active.logo_filename else '<span class="front-page-picker-logo front-page-picker-fallback">🌐</span>')
        options = ''.join(f'<option value="/agency/front-pages/{page.id}"{" selected" if page.id == active_id else ""}>{e(page.name)}</option>' for page in pages)
        return ('<style>.front-page-picker{display:flex;gap:9px;align-items:center;margin:10px 0 15px}.front-page-picker-logo{width:42px;height:42px;object-fit:contain;border-radius:7px;background:#fff}.front-page-picker-fallback{display:grid;place-items:center}.front-page-picker select{min-width:0;flex:1;font:inherit;padding:8px}</style>'
                '<nav class="admin-subnav"><div class="admin-menu-title">FRONT PAGE VERWALTUNG</div>'
                f'<div class="front-page-picker">{logo}<select aria-label="Front Page auswählen" onchange="if(this.value)location.href=this.value">{options}</select></div>'
                '<hr><a href="/agency/front-pages?new=1">＋ Neue Front Page</a></nav>')

    def save_front_page_image(file, prefix):
        if not file or not getattr(file, 'filename', ''):
            return ''
        suffix = Path(file.filename).suffix.lower()
        if suffix not in IMAGE_TYPES:
            raise HTTPException(422, 'Bitte ein Bild als JPG, PNG, WEBP, GIF oder AVIF hochladen.')
        data = file.file.read(8 * 1024 * 1024 + 1)
        if not data or len(data) > 8 * 1024 * 1024:
            raise HTTPException(422, 'Das Bild darf maximal 8 MB groß sein.')
        try:
            Image.open(BytesIO(data)).verify()
        except (UnidentifiedImageError, OSError):
            raise HTTPException(422, 'Die Bilddatei ist ungültig.')
        filename = f'{prefix}-{secrets.token_hex(16)}{suffix}'
        Path(uploads_dir).mkdir(parents=True, exist_ok=True)
        (Path(uploads_dir) / filename).write_bytes(data)
        return filename

    def remove_front_page_image(filename):
        if filename and re.fullmatch(r'front-(?:logo|header)-[a-f0-9]{32}\.(?:avif|gif|jpe?g|png|webp)', filename):
            try:
                (Path(uploads_dir) / filename).unlink(missing_ok=True)
            except OSError:
                pass

    def front_page_editor(body):
        return ('''<style>.front-editor{border:1px solid #cbd5e1;border-radius:8px;overflow:hidden;background:#fff}.front-editor-tools{display:flex;flex-wrap:wrap;gap:5px;padding:9px;border-bottom:1px solid #cbd5e1}.front-editor-tools button{padding:6px 9px}.front-editor-surface{min-height:330px;padding:22px;line-height:1.65;outline:0}.front-editor textarea{width:100%;min-height:330px;border:0;padding:18px;font:14px/1.55 ui-monospace,monospace}.front-editor [hidden]{display:none}</style>'''
                '<div class="front-editor" data-front-editor><div class="front-editor-tools">'
                '<button type="button" data-command="bold"><b>B</b></button><button type="button" data-command="italic"><i>I</i></button><button type="button" data-command="underline"><u>U</u></button>'
                '<button type="button" data-command="insertUnorderedList">• Liste</button><button type="button" data-command="insertOrderedList">1. Liste</button><button type="button" data-command="createLink">Link</button><button type="button" data-image>Bild</button><button type="button" data-video>Video</button><button type="button" data-source>Quelltext</button>'
                f'</div><div class="front-editor-surface" contenteditable="true"></div><textarea name="body" maxlength="120000" hidden>{e(body)}</textarea></div>'
                '''<script>(function(){const box=document.querySelector('[data-front-editor]');if(!box)return;const area=box.querySelector('.front-editor-surface'),source=box.querySelector('textarea'),sourceButton=box.querySelector('[data-source]');let visual=true;area.innerHTML=source.value;function sync(){if(visual)source.value=area.innerHTML}box.querySelectorAll('[data-command]').forEach(button=>button.addEventListener('click',()=>{const command=button.dataset.command;if(command==='createLink'){const url=prompt('Link-Adresse (https://)');if(!url)return;document.execCommand(command,false,url)}else document.execCommand(command,false,null);area.focus();sync()}));box.querySelector('[data-image]').addEventListener('click',()=>{const url=prompt('Bild-Adresse (https:// oder /uploads/...)');if(url){document.execCommand('insertHTML',false,'<img src="'+url.replace(/"/g,'')+'" alt="">');sync()}});box.querySelector('[data-video]').addEventListener('click',()=>{const url=prompt('Direkte Video-Adresse (MP4/WebM)');if(url){document.execCommand('insertHTML',false,'<video src="'+url.replace(/"/g,'')+'" controls></video>');sync()}});sourceButton.addEventListener('click',()=>{sync();visual=!visual;area.hidden=!visual;source.hidden=visual;sourceButton.textContent=visual?'Quelltext':'Visueller Editor';if(visual)area.innerHTML=source.value});box.closest('form').addEventListener('submit',sync)})()</script>''')

    @app.get('/agency/front-pages')
    def manage_front_pages(page_id: int = 0, new: int = 0, notice: str = '', db=Depends(get_db), user=Depends(admin)):
        ensure_front_pages(db)
        pages = db.query(FrontPage).order_by(FrontPage.name).all()
        selected = db.get(FrontPage, page_id) if page_id else (pages[0] if pages else None)
        if page_id and not selected:
            raise HTTPException(404)
        # Die eigentliche Bearbeitung einer ausgewählten Front Page findet im
        # zweispaltigen Arbeitsbereich statt.  So öffnet auch der Hauptpunkt
        # "Front Pages" direkt die gleiche Navigation wie eine Auswahl links.
        if selected and not new:
            target = f'/agency/front-pages/{selected.id}'
            if notice:
                target += '?' + urlencode({'notice': notice})
            return RedirectResponse(target, status_code=303)
        sidebar = front_page_nav(pages, selected.id if selected else 0)
        if new:
            body = '''<h1>Neue Front Page</h1><form method="post" action="/agency/front-pages"><input type="hidden" name="action" value="create"><label>Name<input name="name" maxlength="120" required placeholder="z. B. SAL Events"></label><label>URL-Slug<input name="slug" maxlength="64" required placeholder="salevents"></label><label>Seitentitel<input name="title" maxlength="160"></label><label>Kurzbeschreibung<textarea name="description" maxlength="500"></textarea></label><label>Inhalt<textarea name="body" maxlength="20000"></textarea></label><label>Alias-Domain (optional)<input name="alias_domain" maxlength="253" placeholder="www.beispiel.de"></label><label><input type="checkbox" name="published" value="true" checked> Website veröffentlichen</label><button>Front Page erstellen</button></form>'''
        elif selected:
            origin = os.getenv('SAL_PUBLIC_URL', '').rstrip('/')
            public_url = (origin + '/@' + selected.slug) if origin else '/@' + selected.slug
            alias_url = ('https://' + selected.alias_domain) if selected.alias_domain else ''
            body = f'''<h1>{e(selected.name)}</h1><p>Öffentliche Adresse: <a href="{e(public_url)}" target="_blank" rel="noopener">{e(public_url)}</a>{(' · Alias: <a href="' + e(alias_url) + '" target="_blank" rel="noopener">' + e(alias_url) + '</a>') if alias_url else ''}</p><form method="post" action="/agency/front-pages"><input type="hidden" name="action" value="save"><input type="hidden" name="page_id" value="{selected.id}"><label>Name<input name="name" maxlength="120" required value="{e(selected.name)}"></label><label>URL-Slug<input name="slug" maxlength="64" required value="{e(selected.slug)}"></label><label>Seitentitel<input name="title" maxlength="160" value="{e(selected.title)}"></label><label>Kurzbeschreibung<textarea name="description" maxlength="500">{e(selected.description)}</textarea></label><label>Inhalt<textarea name="body" maxlength="20000">{e(selected.body)}</textarea></label><label>Alias-Domain (optional)<input name="alias_domain" maxlength="253" value="{e(selected.alias_domain or '')}" placeholder="www.beispiel.de"></label><label><input type="checkbox" name="published" value="true"{' checked' if selected.published else ''}> Website veröffentlichen</label><button>Speichern</button></form><form method="post" action="/agency/front-pages" onsubmit="return confirm('Diese Front Page wirklich löschen?')"><input type="hidden" name="action" value="delete"><input type="hidden" name="page_id" value="{selected.id}"><button>Front Page löschen</button></form>'''
        else:
            body = '<p>Keine Front Pages vorhanden.</p>'
        return portal_page(db, user, 'front-pages', 'Front Page Verwaltung', body, notice, sidebar=sidebar)

    def front_page_workspace_menu(page, active, sections, shop_enabled, active_section_id=0):
        section_links = ''.join(f'<a href="/agency/front-pages/{page.id}?section=page&amp;section_id={item.id}"' + (' class="active"' if active == 'page' and item.id == active_section_id else '') + f'>{e(item.title)}{" <small>(ausgeblendet)</small>" if not item.visible else ""}</a>' for item in sections)
        style = '<style>.front-page-workspace{display:grid;grid-template-columns:230px minmax(0,1fr);gap:18px;align-items:start}.front-page-workspace>.admin-subnav{position:sticky;top:12px}.front-menu-sort{list-style:none;padding:0;margin:14px 0}.front-menu-sort li{padding:10px;margin:6px 0;border:1px solid #cbd5e1;border-radius:7px;background:#fff;cursor:grab}.front-menu-sort li.dragging{opacity:.45}@media(max-width:760px){.front-page-workspace{grid-template-columns:1fr}.front-page-workspace>.admin-subnav{position:static}}</style>'
        public_url = '/@' + page.slug
        return (style + f'<nav class="admin-subnav"><div class="admin-menu-title">WEBSITE VERWALTEN</div>'
                f'<a class="{"active" if active == "settings" else ""}" href="/agency/front-pages/{page.id}">Website &amp; Kontakt</a>'
                f'<a class="{"active" if active == "design" else ""}" href="/agency/front-pages/{page.id}?section=design">Logo &amp; Header</a>'
                f'<a class="{"active" if active == "contact" else ""}" href="/agency/front-pages/{page.id}?section=contact">Kontakt &amp; Style</a>'
                f'<a class="{"active" if active == "menu" else ""}" href="/agency/front-pages/{page.id}?section=menu">Menü verwalten</a>{section_links}'
                f'<a class="{"active" if active == "pages" else ""}" href="/agency/front-pages/{page.id}?section=pages">Seitenverwaltung</a>'
                f'<hr><div class="admin-menu-title">FRONT-PAGE-SHOP</div>'
                f'<a class="{"active" if active == "shop" else ""}" href="/agency/front-pages/{page.id}?section=shop">Shop-Einstellungen {"✓" if shop_enabled else "(inaktiv)"}</a>'
                f'<a href="/agency/front-pages/{page.id}?section=products">Artikel</a><a href="/agency/front-pages/{page.id}?section=categories">Kategorien</a><a href="/agency/front-pages/{page.id}?section=orders">Bestellungen</a>'
                f'<hr><a href="{e(public_url)}" target="_blank" rel="noopener">↗ Front Page öffnen</a></nav>')

    @app.get('/agency/front-pages/{front_page_id}')
    def manage_selected_front_page(front_page_id: int, section: str = 'settings', section_id: int = 0, notice: str = '', db=Depends(get_db), user=Depends(admin)):
        ensure_front_pages(db)
        page = db.get(FrontPage, front_page_id)
        if not page:
            raise HTTPException(404)
        pages = db.query(FrontPage).order_by(FrontPage.name).all()
        sections = db.query(FrontPageSection).filter_by(front_page_id=page.id).order_by(FrontPageSection.sort_order, FrontPageSection.id).all()
        shop = db.get(FrontPageShop, page.id)
        sidebar = front_page_nav(pages, page.id)
        website_menu = front_page_workspace_menu(page, section, sections, bool(shop and shop.enabled), section_id)
        if section == 'page':
            item = next((entry for entry in sections if entry.id == section_id), None)
            if not item:
                raise HTTPException(404)
            body = (f'<div class="front-page-workspace">{website_menu}<section><h1>{e(item.title)}</h1>'
                    f'<form method="post" action="/agency/front-pages/{page.id}/sections/{item.id}">'
                    f'<label>Titel<input name="title" maxlength="160" required value="{e(item.title)}"></label>'
                    f'<label>URL-Slug<input name="slug" maxlength="64" required value="{e(item.slug)}"></label>'
                    + front_page_editor(item.body)
                    + f'<label><input type="checkbox" name="visible" value="true"{" checked" if item.visible else ""}> Im Menü anzeigen</label>'
                    f'<label><input type="checkbox" name="private" value="true"{" checked" if item.private else ""}> Privat (nur Administratoren)</label>'
                    f'<button>Seite speichern</button></form><form method="post" action="/agency/front-pages/{page.id}/sections/{item.id}/delete" onsubmit="return confirm(\'Seite löschen?\')"><button>Seite löschen</button></form></section></div>')
            return portal_page(db, user, 'front-pages', page.name + ' · Front Page Verwaltung', body, notice, sidebar=sidebar)
        if section == 'settings':
            body = f'''<div class="front-page-workspace">{website_menu}<section><h1>{e(page.name)} · Website &amp; Kontakt</h1><form method="post" action="/agency/front-pages"><input type="hidden" name="action" value="save"><input type="hidden" name="page_id" value="{page.id}"><label>Name<input name="name" maxlength="120" required value="{e(page.name)}"></label><label>URL-Slug<input name="slug" maxlength="64" required value="{e(page.slug)}"></label><label>Seitentitel<input name="title" maxlength="160" value="{e(page.title)}"></label><label>Kurzbeschreibung<textarea name="description" maxlength="500">{e(page.description)}</textarea></label><label>Alias-Domain (optional)<input name="alias_domain" maxlength="253" value="{e(page.alias_domain or '')}" placeholder="www.beispiel.de"></label><label><input type="checkbox" name="published" value="true"{' checked' if page.published else ''}> Website veröffentlichen</label><button>Speichern</button></form></section></div>'''
        elif section == 'design':
            logo_preview = f'<img src="/uploads/{e(page.logo_filename)}" alt="Aktuelles Logo" style="max-width:180px;max-height:100px;object-fit:contain">' if page.logo_filename else '<p>Kein Logo hinterlegt.</p>'
            header_preview = f'<img src="/uploads/{e(page.header_filename)}" alt="Aktuelles Headerbild" style="max-width:100%;max-height:180px;object-fit:cover">' if page.header_filename else '<p>Kein Headerbild hinterlegt.</p>'
            body = f'''<div class="front-page-workspace">{website_menu}<section><h1>Logo &amp; Header</h1><form method="post" enctype="multipart/form-data" action="/agency/front-pages/{page.id}/design"><h2>Website-Logo</h2>{logo_preview}<label>Logo hochladen<input type="file" name="logo" accept="image/avif,image/gif,image/jpeg,image/png,image/webp"></label><label><input type="checkbox" name="remove_logo" value="true"> Logo entfernen / ausblenden</label><h2>Headerbild</h2>{header_preview}<label>Headerbild hochladen<input type="file" name="header" accept="image/avif,image/gif,image/jpeg,image/png,image/webp"></label><label><input type="checkbox" name="remove_header" value="true"> Headerbild entfernen / ausblenden</label><button>Design speichern</button></form></section></div>'''
        elif section == 'contact':
            body = f'''<div class="front-page-workspace">{website_menu}<section><h1>Kontakt &amp; Style</h1><p>Das Kontaktformular erscheint im Footer als Popup. Leere Empfängerfelder verwenden die zentrale Adresse der SAL Unternehmensgruppe.</p><form method="post" action="/agency/front-pages/{page.id}/presentation"><label>Empfänger für das Kontaktformular<input type="email" name="contact_email" maxlength="254" value="{e(page.contact_email)}" placeholder="admin@example.local"></label><label>Website-Style<select name="style_variant"><option value="corporate"{' selected' if page.style_variant != 'classic' else ''}>SAL Unternehmensgruppe · Professionell</option><option value="classic"{' selected' if page.style_variant == 'classic' else ''}>Klassisch (bisheriger Style)</option></select></label><button>Kontakt &amp; Style speichern</button></form></section></div>'''
        elif section == 'pages':
            rows = ''.join(f'<tr><td>{e(item.title)}</td><td>{"Privat" if item.private else "Öffentlich"}</td><td>{"Sichtbar" if item.visible else "Ausgeblendet"}</td><td><a class="btn" href="/agency/front-pages/{page.id}?section=page&amp;section_id={item.id}">Bearbeiten</a></td></tr>' for item in sections)
            body = f'''<div class="front-page-workspace">{website_menu}<section><h1>Seitenverwaltung</h1><p>Private Seiten sind nur für angemeldete Administratoren erreichbar. Alle anderen sehen eine Anmeldeaufforderung.</p><table><thead><tr><th>Seite</th><th>Zugriff</th><th>Menü</th><th>Aktion</th></tr></thead><tbody>{rows or '<tr><td colspan="4">Keine Seiten angelegt.</td></tr>'}</tbody></table><p><a class="btn" href="/agency/front-pages/{page.id}?section=menu">＋ Neue Seite anlegen</a></p></section></div>'''
        elif section == 'menu':
            items = ''.join(f'<li draggable="true" data-section-id="{item.id}"><span>☰</span> {e(item.title)} <small>{"sichtbar" if item.visible else "ausgeblendet"}{" · privat" if item.private else ""}</small> <a href="/agency/front-pages/{page.id}?section=page&amp;section_id={item.id}">Bearbeiten</a></li>' for item in sections)
            body = f'''<style>.front-page-workspace{{display:grid;grid-template-columns:230px minmax(0,1fr);gap:18px;align-items:start}}.front-page-workspace>.admin-subnav{{position:sticky;top:12px}}.front-menu-sort{{list-style:none;padding:0;margin:14px 0}}.front-menu-sort li{{padding:10px;margin:6px 0;border:1px solid #cbd5e1;border-radius:7px;background:#fff;cursor:grab}}.front-menu-sort li.dragging{{opacity:.45}}@media(max-width:760px){{.front-page-workspace{{grid-template-columns:1fr}}.front-page-workspace>.admin-subnav{{position:static}}}}</style><div class="front-page-workspace">{website_menu}<section><h1>Menü verwalten</h1><p>Reihenfolge per Drag-and-drop ändern. Sichtbare Seiten erscheinen im öffentlichen Menü.</p><ul class="front-menu-sort" data-front-menu-sort>{items or '<li>Keine Seiten angelegt.</li>'}</ul><details><summary>Neue Seite anlegen</summary><form method="post" action="/agency/front-pages/{page.id}/sections"><label>Titel<input name="title" maxlength="160" required></label><label>URL-Slug<input name="slug" maxlength="64" required placeholder="ueber-uns"></label><label>Inhalt<textarea name="body" maxlength="20000"></textarea></label><label><input type="checkbox" name="visible" value="true" checked> Im Menü anzeigen</label><button>Seite erstellen</button></form></details></section></div><script>(function(){{const list=document.querySelector('[data-front-menu-sort]');if(!list)return;let drag=null;list.addEventListener('dragstart',e=>{{drag=e.target.closest('li[data-section-id]');if(drag)drag.classList.add('dragging')}});list.addEventListener('dragend',async()=>{{if(!drag)return;drag.classList.remove('dragging');drag=null;const order=[...list.querySelectorAll('[data-section-id]')].map(x=>x.dataset.sectionId);await fetch('/agency/front-pages/{page.id}/sections/order',{{method:'POST',headers:{{'Content-Type':'application/json'}},credentials:'same-origin',body:JSON.stringify({{order}})}})}});list.addEventListener('dragover',e=>{{e.preventDefault();const target=e.target.closest('li[data-section-id]');if(drag&&target&&target!==drag){{const before=e.clientY<target.getBoundingClientRect().top+target.offsetHeight/2;list.insertBefore(drag,before?target:target.nextSibling)}}}})}})()</script>'''
        elif section == 'page':
            item = next((entry for entry in sections if entry.id == section_id), None)
            if not item:
                raise HTTPException(404)
            body = f'''<div class="front-page-workspace">{website_menu}<section><h1>{e(item.title)}</h1><form method="post" action="/agency/front-pages/{page.id}/sections/{item.id}"><label>Titel<input name="title" maxlength="160" required value="{e(item.title)}"></label><label>URL-Slug<input name="slug" maxlength="64" required value="{e(item.slug)}"></label><label>Inhalt<textarea name="body" maxlength="20000">{e(item.body)}</textarea></label><label><input type="checkbox" name="visible" value="true"{' checked' if item.visible else ''}> Im Menü anzeigen</label><button>Seite speichern</button></form><form method="post" action="/agency/front-pages/{page.id}/sections/{item.id}/delete" onsubmit="return confirm('Seite löschen?')"><button>Seite löschen</button></form></section></div>'''
        elif section == 'shop':
            body = f'''<div class="front-page-workspace">{website_menu}<section><h1>Shop-Einstellungen</h1><p>Der Shop kann unabhängig von der Website aktiviert werden. Deaktivierte Shops erscheinen öffentlich nicht.</p><form method="post" action="/agency/front-pages/{page.id}/shop"><label><input type="checkbox" name="enabled" value="true"{' checked' if shop and shop.enabled else ''}> Shop aktivieren</label><button>Shop-Status speichern</button></form></section></div>'''
        else:
            body = f'<div class="front-page-workspace">{website_menu}<section><h1>{"Artikel" if section == "products" else "Kategorien" if section == "categories" else "Bestellungen"}</h1><p>Dieser Bereich wird nach Aktivierung des Shops für diese Front Page verwaltet.</p></section></div>'
        return portal_page(db, user, 'front-pages', page.name + ' · Front Page Verwaltung', body, notice, sidebar=sidebar)

    @app.post('/agency/front-pages/{front_page_id}/sections')
    def create_front_page_section(front_page_id: int, request: Request, title: str = Form(...), slug: str = Form(...), body: str = Form(''), visible: str = Form(''), private: str = Form(''), db=Depends(get_db), user=Depends(admin)):
        mail_origin(request)
        if not db.get(FrontPage, front_page_id): raise HTTPException(404)
        normalized = front_page_slug(slug)
        if db.query(FrontPageSection).filter_by(front_page_id=front_page_id, slug=normalized).first(): raise HTTPException(409, 'Dieser Seiten-Slug existiert bereits.')
        last = db.query(FrontPageSection.sort_order).filter_by(front_page_id=front_page_id).order_by(FrontPageSection.sort_order.desc()).first()
        db.add(FrontPageSection(front_page_id=front_page_id, title=title.strip()[:160], slug=normalized, body=body.strip()[:120000], visible=visible == 'true', private=private == 'true', sort_order=(last[0] if last else 0) + 10))
        db.commit()
        return RedirectResponse(f'/agency/front-pages/{front_page_id}?section=menu&notice=Seite+erstellt', status_code=303)

    @app.post('/agency/front-pages/{front_page_id}/sections/order')
    async def reorder_front_page_sections(front_page_id: int, request: Request, db=Depends(get_db), user=Depends(admin)):
        mail_origin(request)
        data = await request.json()
        order = [int(value) for value in data.get('order', [])]
        rows = db.query(FrontPageSection).filter_by(front_page_id=front_page_id).all()
        if set(order) != {row.id for row in rows}: raise HTTPException(422, 'Ungültige Seitenreihenfolge.')
        for index, row_id in enumerate(order): db.get(FrontPageSection, row_id).sort_order = (index + 1) * 10
        db.commit()
        return {'ok': True}

    @app.post('/agency/front-pages/{front_page_id}/sections/{section_id}')
    @app.post('/agency/front-pages/{front_page_id}/sections/{section_id}/delete')
    def edit_front_page_section(front_page_id: int, section_id: int, request: Request, title: str = Form(''), slug: str = Form(''), body: str = Form(''), visible: str = Form(''), private: str = Form(''), db=Depends(get_db), user=Depends(admin)):
        mail_origin(request)
        item = db.query(FrontPageSection).filter_by(id=section_id, front_page_id=front_page_id).first()
        if not item: raise HTTPException(404)
        if request.url.path.endswith('/delete'):
            db.delete(item); db.commit()
            return RedirectResponse(f'/agency/front-pages/{front_page_id}?section=menu&notice=Seite+gelöscht', status_code=303)
        normalized = front_page_slug(slug)
        duplicate = db.query(FrontPageSection).filter(FrontPageSection.front_page_id == front_page_id, FrontPageSection.slug == normalized, FrontPageSection.id != item.id).first()
        if duplicate: raise HTTPException(409, 'Dieser Seiten-Slug existiert bereits.')
        item.title, item.slug, item.body, item.visible, item.private = title.strip()[:160], normalized, body.strip()[:120000], visible == 'true', private == 'true'
        db.commit()
        return RedirectResponse(f'/agency/front-pages/{front_page_id}?section=page&section_id={item.id}&notice=Seite+gespeichert', status_code=303)

    @app.post('/agency/front-pages/{front_page_id}/shop')
    def save_front_page_shop(front_page_id: int, request: Request, enabled: str = Form(''), db=Depends(get_db), user=Depends(admin)):
        mail_origin(request)
        shop = db.get(FrontPageShop, front_page_id)
        if not shop: raise HTTPException(404)
        shop.enabled = enabled == 'true'; db.commit()
        return RedirectResponse(f'/agency/front-pages/{front_page_id}?section=shop&notice=Shop-Status+gespeichert', status_code=303)

    @app.post('/agency/front-pages/{front_page_id}/design')
    def save_front_page_design(front_page_id: int, request: Request, logo: UploadFile | None = File(None), header: UploadFile | None = File(None), remove_logo: str = Form(''), remove_header: str = Form(''), db=Depends(get_db), user=Depends(admin)):
        mail_origin(request)
        page = db.get(FrontPage, front_page_id)
        if not page:
            raise HTTPException(404)
        old_logo, old_header = page.logo_filename, page.header_filename
        if remove_logo == 'true':
            page.logo_filename = ''
            remove_front_page_image(old_logo)
        if remove_header == 'true':
            page.header_filename = ''
            remove_front_page_image(old_header)
        if logo and logo.filename:
            page.logo_filename = save_front_page_image(logo, 'front-logo')
            if old_logo and old_logo != page.logo_filename:
                remove_front_page_image(old_logo)
        if header and header.filename:
            page.header_filename = save_front_page_image(header, 'front-header')
            if old_header and old_header != page.header_filename:
                remove_front_page_image(old_header)
        db.commit()
        return RedirectResponse(f'/agency/front-pages/{front_page_id}?section=design&notice=Design+gespeichert', status_code=303)

    @app.post('/agency/front-pages/{front_page_id}/presentation')
    def save_front_page_presentation(front_page_id: int, request: Request, contact_email: str = Form(''), style_variant: str = Form('corporate'), db=Depends(get_db), user=Depends(admin)):
        mail_origin(request)
        page = db.get(FrontPage, front_page_id)
        if not page:
            raise HTTPException(404)
        value = contact_email.strip().lower()
        if value and (len(value) > 254 or not re.fullmatch(r'[^@\s]+@[^@\s]+\.[^@\s]+', value)):
            raise HTTPException(422, 'Bitte eine gültige Empfängeradresse eingeben.')
        if style_variant not in {'corporate', 'classic'}:
            raise HTTPException(422)
        page.contact_email, page.style_variant = value, style_variant
        db.commit()
        return RedirectResponse(f'/agency/front-pages/{front_page_id}?section=contact&notice=Kontakt+und+Style+gespeichert', status_code=303)

    @app.post('/agency/front-pages')
    def save_front_page(request: Request, action: str = Form(...), page_id: int = Form(0), name: str = Form(''), slug: str = Form(''), title: str = Form(''), description: str = Form(''), body: str = Form(''), alias_domain: str = Form(''), published: str = Form(''), db=Depends(get_db), user=Depends(admin)):
        mail_origin(request)
        ensure_front_pages(db)
        if action == 'delete':
            page = db.get(FrontPage, page_id)
            if not page:
                raise HTTPException(404)
            db.delete(page)
            db.commit()
            return RedirectResponse('/agency/front-pages?notice=Front+Page+gelöscht', status_code=303)
        if action not in {'create', 'save'}:
            raise HTTPException(422)
        normalized_slug = front_page_slug(slug)
        normalized_alias = mail_domain(alias_domain) if alias_domain.strip() else None
        if normalized_alias:
            row = db.execute(text("SELECT value FROM settings WHERE key='platform_domain_aliases'")).first()
            if row:
                try:
                    aliases = json.loads(row[0])
                    if not isinstance(aliases, dict):
                        raise ValueError()
                except (TypeError, ValueError):
                    raise HTTPException(503, 'Domain-Aliase sind fehlerhaft konfiguriert.')
                if normalized_alias in aliases:
                    raise HTTPException(409, 'Diese Domain ist bereits einem SAL-Dienst zugeordnet.')
        if not name.strip():
            raise HTTPException(422, 'Name fehlt.')
        page = FrontPage() if action == 'create' else db.get(FrontPage, page_id)
        if not page:
            raise HTTPException(404)
        page.name = name.strip()[:120]
        page.slug = normalized_slug
        page.title = title.strip()[:160] or page.name
        page.description = description.strip()[:500]
        page.body = body.strip()[:20000]
        page.alias_domain = normalized_alias
        page.published = published == 'true'
        db.add(page)
        try:
            db.commit()
        except IntegrityError:
            db.rollback()
            raise HTTPException(409, 'Slug oder Alias-Domain wird bereits von einer Front Page verwendet.')
        return RedirectResponse('/agency/front-pages?' + urlencode({'page_id': page.id, 'notice': 'Front Page gespeichert.'}), status_code=303)

    @app.get('/agency/sal-videos')
    @app.get('/agency/sal-music')
    @app.get('/agency/sal-social')
    def platform_management(request: Request, section: str = 'general', q: str = '', status_filter: str = 'all', notice: str = '', db=Depends(get_db), user=Depends(admin)):
        platform = request.url.path.rsplit('/', 1)[-1]
        if platform not in {'sal-videos', 'sal-music', 'sal-social'}:
            raise HTTPException(404)
        def platform_sections_for(group: str) -> dict:
            secs = {'general': 'Allgemeine Einstellungen', 'users': 'Benutzerverwaltung'}
            if group == 'sal-videos':
                secs.update({'channels': 'Channel Verwaltung', 'videos': 'Videos verwalten', 'groups': 'Benutzergruppen', 'mail': 'Mail Server'})
            elif group == 'sal-music':
                secs.update({'artists': 'Artist-Profile verwalten'})
            elif group == 'sal-social':
                secs.update({'fanpages': 'Fanpage Verwaltung'})
            secs['domains'] = 'Domain & Adresse'
            return secs
        sections = platform_sections_for(platform)
        if section not in sections:
            raise HTTPException(404)
        video = platform == 'sal-videos'
        social_plat = platform == 'sal-social'
        music = platform == 'sal-music'
        label = {'sal-videos':'SAL Videos', 'sal-music':'SAL Music', 'sal-social':'SAL Social'}[platform]
        # SAL_PLATFORMS_NAV: shared sidebar for all three existing routes.
        groups = []
        for group, heading in (('sal-videos', 'SAL Videos'), ('sal-social', 'SAL Social'), ('sal-music', 'SAL Music')):
            group_sections = platform_sections_for(group)
            links = ''.join(f'<a href="/agency/{group}?section={key}"' + (' class="active" aria-current="page"' if group == platform and key == section else '') + f'>{e(value)}</a>' for key, value in group_sections.items())
            groups.append(f'<div class="platform-menu-group"><div class="admin-menu-title">{heading}</div>{links}</div>')
        platform_css = (
            '<style>'
            '.platform-menu-group + .platform-menu-group{border-top:1px solid #46556d;margin-top:8px;padding-top:10px}'
            '.platform-menu-group .admin-menu-title{border-bottom:0;margin-bottom:0;color:#a9bbd4}'
            '.platforms-subnav{max-height:calc(100vh - 100px);overflow-y:auto}'
            '.pm-toolbar{display:flex;gap:10px;flex-wrap:wrap;align-items:flex-end;margin-bottom:14px;padding:12px;background:#f8fafc;border:1px solid #e2e8f0;border-radius:10px}'
            '.pm-toolbar label{display:grid;gap:4px;font-size:12px;font-weight:700;color:#475569;flex:1 1 180px}'
            '.pm-stats{display:flex;gap:8px;flex-wrap:wrap;margin-bottom:12px}'
            '.pm-pill{display:inline-flex;align-items:center;gap:5px;padding:4px 10px;border-radius:999px;font-size:12px;font-weight:700;background:#e2e8f0;color:#1e293b}'
            '.pm-pill.is-active{background:#dcfce7;color:#166534}.pm-pill.is-inactive{background:#f1f5f9;color:#475569}.pm-pill.is-blocked{background:#fee2e2;color:#991b1b}'
            '.pm-actions{display:flex;gap:6px;flex-wrap:wrap;align-items:center}'
            '.pm-inline-form{display:inline-flex;margin:0}'
            '.pm-btn-sm{padding:5px 9px;font-size:12px;border-radius:6px}'
            '.pm-edit-box{margin-top:8px}'
            '.pm-edit-box summary{cursor:pointer;font-weight:700;color:#1d4ed8;display:inline-flex;align-items:center;gap:4px;padding:4px 8px;border-radius:6px;background:#eff6ff;border:1px solid #bfdbfe;font-size:12px}'
            '.pm-edit-form{display:grid;gap:8px;margin-top:8px;padding:12px;background:#f8fafc;border:1px solid #cbd5e1;border-radius:8px;min-width:260px}'
            '.pm-edit-grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(170px,1fr));gap:8px}'
            '.pm-edit-form label{display:grid;gap:4px;font-size:12px;font-weight:600;color:#334155}'
            '.pm-checks{display:flex;gap:12px;flex-wrap:wrap;align-items:center;padding:4px 0}'
            '.pm-checks label{display:inline-flex;align-items:center;gap:6px;font-size:12.5px;cursor:pointer}'
            '.pm-checks input{width:auto;margin:0}'
            '.pm-table-wrap{overflow-x:auto;-webkit-overflow-scrolling:touch;border:1px solid #e2e8f0;border-radius:10px}'
            '.pm-table-wrap table{margin-top:0}'
            '@media(max-width:768px){.pm-edit-form{min-width:0;width:100%}.pm-toolbar button,.pm-toolbar .btn{width:100%;justify-content:center}}'
            '</style>'
        )
        sidebar = platform_css + '<nav class="admin-subnav platforms-subnav" aria-label="Plattformen">' + ''.join(groups) + '</nav>'
        if section == 'domains':
            path = {'sal-videos':'/SALVideos/', 'sal-music':'/SALMUSIC/', 'sal-social':'/SALSocial/'}[platform]
            body = f'<p>Aktuelle Adresse: <a href="{path}">{path}</a></p><p>Domain-Aliase und eine Änderung des Pfads sind noch nicht eingerichtet.</p>'
            return portal_page(db, user, platform, label + ' · ' + sections[section], body, notice, sidebar=sidebar)
        try:
            if video:
                token = jwt.encode({'iss':'sal-agency', 'aud':'sal-videos-admin', 'exp':int(time.time())+60}, os.environ.get('SAL_VIDEO_SSO_SECRET') or os.environ['SECRET_SALT'], algorithm='HS256')
                url = 'http://sal-videos:8000/internal/agency/overview'
                authorization = 'Bearer ' + token
            elif social_plat:
                social_secret = os.environ.get('SAL_SUITE_SSO_SECRET') or os.environ.get('SECRET_SALT', '')
                if not social_secret:
                    raise ValueError('SAL-Social-Schlüssel fehlt.')
                token = jwt.encode({'iss':'sal-agency', 'aud':'sal-social-admin', 'sub':str(user.id), 'fanpage_admin':True, 'exp':int(time.time())+60}, social_secret, algorithm='HS256')
                base_social = os.environ.get('SAL_SOCIAL_API_URL', 'http://sal-social:5000').rstrip('/')
                url = base_social + '/internal/agency/overview'
                authorization = 'Bearer ' + token
            else:
                base_url = os.getenv('SAL_MUSIC_API_URL', '').strip().rstrip('/')
                key = os.getenv('SAL_MUSIC_API_KEY', '').strip()
                parts = urlsplit(base_url)
                if not key or parts.scheme not in {'http','https'} or not parts.hostname or parts.username or parts.password or parts.query or parts.fragment:
                    raise ValueError('SAL Music ist noch nicht verbunden.')
                url = base_url + '/api/agency/v1/admin/overview'
                authorization = 'Bearer ' + key
            outbound = OutboundRequest(url, headers={'Authorization':authorization, 'Accept':'application/json'})
            with build_opener(ProxyHandler({}), NoRedirect()).open(outbound, timeout=8) as response:
                data = json.loads(response.read(4 * 1024 * 1024))
            if not isinstance(data, dict):
                raise ValueError('Ungültige Antwort.')
        except (KeyError, OSError, HTTPError, URLError, ValueError, TypeError):
            body = f'<p>Die Verbindung zu {label} ist zurzeit nicht verfügbar. Bitte Anwendung, API-Schlüssel und Netzwerkverbindung prüfen.</p>'
            return portal_page(db, user, platform, label + ' · ' + sections[section], body, notice, sidebar=sidebar)

        target = {'sal-videos': '/SALVideos/admin', 'sal-music': '/SALMUSIC/admin', 'sal-social': '/SALSocial/admin'}[platform]

        def status_badge(st: str) -> str:
            st = (st or 'active').strip()
            if st == 'active':
                return '<span class="pm-pill is-active">🟢 Aktiv</span>'
            if st == 'blocked':
                return '<span class="pm-pill is-blocked">🔴 Gesperrt</span>'
            return '<span class="pm-pill is-inactive">⚪ Inaktiv</span>'

        def status_options(current_st: str) -> str:
            cur = (current_st or 'active').strip()
            return ''.join(
                f'<option value="{val}" {"selected" if cur == val else ""}>{cap}</option>'
                for val, cap in (('active', 'Aktiv'), ('inactive', 'Inaktiv'), ('blocked', 'Gesperrt'))
            )

        if section == 'general':
            names = {'site_title':'Seitentitel', 'site_description':'Seitenbeschreibung', 'seo_title':'SEO-Titel', 'seo_description':'SEO-Beschreibung', 'social_title':'Social-Media-Titel', 'social_description':'Social-Media-Beschreibung', 'site_footer':'Footer', 'github_url':'GitHub', 'donation_url':'Spendenadresse'}
            settings = data.get('settings', {})
            rows = ''.join(f'<tr><th>{e(name)}</th><td>{e(str(settings.get(key) or "–"))}</td></tr>' for key, name in names.items() if video or key in settings)
            body = f'<p>Aktuelle Einstellungen aus {label}:</p><div class="pm-table-wrap"><table><tbody>{rows}</tbody></table></div><p style="margin-top:14px"><a class="btn" href="{target}">Einstellungen in {label} bearbeiten</a></p>'
        elif section == 'users':
            all_users = data.get('users', [])
            active_cnt = sum(1 for u in all_users if (u.get('status') or 'active') == 'active')
            inactive_cnt = sum(1 for u in all_users if (u.get('status') or 'active') == 'inactive')
            blocked_cnt = sum(1 for u in all_users if (u.get('status') or 'active') == 'blocked')
            term = q.strip().casefold()
            users = []
            for u in all_users:
                st = (u.get('status') or 'active').strip()
                if status_filter in {'active', 'inactive', 'blocked'} and st != status_filter:
                    continue
                hay = ' '.join(str(u.get(k) or '') for k in ('username', 'email', 'nickname', 'display_name', 'role', 'membership')).casefold()
                if term and term not in hay:
                    continue
                users.append(u)
            rows = ''
            for u in users:
                uid = int(u['id'])
                st = (u.get('status') or 'active').strip()
                uname = str(u.get('username', ''))
                quick_btns = ''
                if st != 'active':
                    quick_btns += (
                        f'<form class="pm-inline-form" method="post" action="/agency/{platform}/users/{uid}">'
                        f'<input type="hidden" name="action" value="status"><input type="hidden" name="status" value="active">'
                        f'<button type="submit" class="btn-success pm-btn-sm">✅ Aktivieren</button></form>'
                    )
                else:
                    quick_btns += (
                        f'<form class="pm-inline-form" method="post" action="/agency/{platform}/users/{uid}">'
                        f'<input type="hidden" name="action" value="status"><input type="hidden" name="status" value="inactive">'
                        f'<button type="submit" class="btn-secondary pm-btn-sm">⏸️ Deaktivieren</button></form>'
                    )
                if st != 'blocked':
                    quick_btns += (
                        f'<form class="pm-inline-form" method="post" action="/agency/{platform}/users/{uid}">'
                        f'<input type="hidden" name="action" value="status"><input type="hidden" name="status" value="blocked">'
                        f'<button type="submit" class="btn-amber pm-btn-sm">🚫 Sperren</button></form>'
                    )
                quick_btns += (
                    f'<form class="pm-inline-form" method="post" action="/agency/{platform}/users/{uid}" onsubmit="return confirm(\'Benutzer {e(uname)} wirklich endgültig löschen?\')">'
                    f'<input type="hidden" name="action" value="delete">'
                    f'<button type="submit" class="btn-danger pm-btn-sm">🗑️ Löschen</button></form>'
                )

                if video:
                    badges = []
                    if u.get('is_admin'):
                        badges.append('<span class="badge bg-purple">Admin</span>')
                    if u.get('is_vip'):
                        badges.append('<span class="badge bg-amber">VIP</span>')
                    elif u.get('is_premium'):
                        badges.append('<span class="badge bg-blue">Premium</span>')
                    ch_cnt = int(u.get('channel_count') or 0)
                    details = f'{e(str(u.get("email") or "–"))} · {ch_cnt} Kanal/Kanäle ' + ' '.join(badges)
                    fields = (
                        f'<div class="pm-edit-grid">'
                        f'<label>Benutzername<input name="username" maxlength="60" required value="{e(uname)}"></label>'
                        f'<label>E-Mail<input type="email" name="email" maxlength="254" value="{e(str(u.get("email") or ""))}"></label>'
                        f'<label>Status<select name="status">{status_options(st)}</select></label>'
                        f'</div>'
                        f'<input type="hidden" name="is_admin_present" value="1">'
                        f'<input type="hidden" name="is_premium_present" value="1">'
                        f'<input type="hidden" name="is_vip_present" value="1">'
                        f'<div class="pm-checks">'
                        f'<label><input type="checkbox" name="is_admin" value="1" {"checked" if u.get("is_admin") else ""}> Administrator</label>'
                        f'<label><input type="checkbox" name="is_premium" value="1" {"checked" if u.get("is_premium") else ""}> Premium</label>'
                        f'<label><input type="checkbox" name="is_vip" value="1" {"checked" if u.get("is_vip") else ""}> VIP</label>'
                        f'</div>'
                    )
                elif social_plat:
                    badges = []
                    if u.get('is_admin'):
                        badges.append('<span class="badge bg-purple">Admin</span>')
                    if u.get('is_moderator'):
                        badges.append('<span class="badge bg-blue">Mod</span>')
                    if u.get('is_verified'):
                        badges.append('<span class="badge bg-cyan">☑️ Verifiziert</span>')
                    nick = str(u.get('nickname') or '')
                    dname = str(u.get('display_name') or uname)
                    details = f'<strong>{e(dname)}</strong> <small>@{e(nick)}</small> ' + ' '.join(badges)
                    fields = (
                        f'<div class="pm-edit-grid">'
                        f'<label>Benutzername<input name="username" maxlength="80" required value="{e(uname)}"></label>'
                        f'<label>Nickname (@)<input name="nickname" maxlength="80" required value="{e(nick)}"></label>'
                        f'<label>Anzeigename<input name="display_name" maxlength="100" required value="{e(dname)}"></label>'
                        f'<label>Status<select name="status">{status_options(st)}</select></label>'
                        f'</div>'
                        f'<label>Profil-Badges (kommagetrennt)<input name="profile_badges" maxlength="200" value="{e(str(u.get("profile_badges") or ""))}"></label>'
                        f'<input type="hidden" name="flags_present" value="1">'
                        f'<div class="pm-checks">'
                        f'<label><input type="checkbox" name="is_verified" value="1" {"checked" if u.get("is_verified") else ""}> Verifiziert</label>'
                        f'<label><input type="checkbox" name="is_moderator" value="1" {"checked" if u.get("is_moderator") else ""}> Moderator</label>'
                        f'<label><input type="checkbox" name="is_admin" value="1" {"checked" if u.get("is_admin") else ""}> Administrator</label>'
                        f'</div>'
                    )
                else:
                    roles = ''.join(f'<option value="{v}" {"selected" if u.get("role") == v else ""}>{v}</option>' for v in ('user','admin'))
                    memberships = ''.join(f'<option value="{v}" {"selected" if u.get("membership") == v else ""}>{v}</option>' for v in ('standard','premium','vip'))
                    details = f'{e(str(u.get("email") or "–"))} · <span class="badge bg-slate">{e(str(u.get("role") or "user"))}</span> <span class="badge bg-blue">{e(str(u.get("membership") or "standard"))}</span>'
                    fields = (
                        f'<div class="pm-edit-grid">'
                        f'<label>Benutzername<input name="username" maxlength="50" required value="{e(uname)}"></label>'
                        f'<label>E-Mail<input type="email" name="email" maxlength="254" value="{e(str(u.get("email") or ""))}"></label>'
                        f'<label>Rolle<select name="role">{roles}</select></label>'
                        f'<label>Mitgliedschaft<select name="membership">{memberships}</select></label>'
                        f'<label>Status<select name="status">{status_options(st)}</select></label>'
                        f'</div>'
                    )
                rows += (
                    f'<tr><td>{uid}</td><td><strong>{e(uname)}</strong></td>'
                    f'<td>{status_badge(st)}</td>'
                    f'<td>{details}</td>'
                    f'<td><div class="pm-actions">{quick_btns}</div>'
                    f'<details class="pm-edit-box"><summary>✏️ Bearbeiten</summary>'
                    f'<form class="pm-edit-form" method="post" action="/agency/{platform}/users/{uid}">'
                    f'<input type="hidden" name="action" value="save">{fields}'
                    f'<label>Neues Passwort (optional, mind. 12 Zeichen)<input type="password" name="password" minlength="12" maxlength="200" autocomplete="new-password"></label>'
                    f'<div class="pm-actions"><button type="submit">💾 Speichern</button></div>'
                    f'</form></details></td></tr>'
                )
            filter_opts = ''.join(
                f'<option value="{val}" {"selected" if status_filter == val else ""}>{cap}</option>'
                for val, cap in (('all', 'Alle Status'), ('active', 'Nur Aktiv'), ('inactive', 'Nur Inaktiv'), ('blocked', 'Nur Gesperrt'))
            )
            body = (
                f'<div class="pm-stats">'
                f'<span class="pm-pill">👥 Gesamt: {len(all_users)}</span>'
                f'<span class="pm-pill is-active">🟢 Aktiv: {active_cnt}</span>'
                f'<span class="pm-pill is-inactive">⚪ Inaktiv: {inactive_cnt}</span>'
                f'<span class="pm-pill is-blocked">🔴 Gesperrt: {blocked_cnt}</span>'
                f'</div>'
                f'<form class="pm-toolbar" method="get" action="/agency/{platform}"><input type="hidden" name="section" value="users">'
                f'<label>Benutzer suchen<input name="q" value="{e(q)}" placeholder="Name, Nickname, E-Mail …"></label>'
                f'<label style="flex:0 1 180px">Status filtern<select name="status_filter">{filter_opts}</select></label>'
                f'<button type="submit">🔍 Filtern</button></form>'
                f'<p style="color:#64748b;font-size:13px">{len(users)} von {len(all_users)} Benutzern angezeigt</p>'
                f'<div class="pm-table-wrap"><table><thead><tr><th>ID</th><th>Benutzername</th><th>Status</th><th>Details</th><th>Aktionen</th></tr></thead>'
                f'<tbody>{rows or "<tr><td colspan=5>Keine Benutzer gefunden.</td></tr>"}</tbody></table></div>'
            )
        elif section == 'groups':
            entries = data.get('groups', [])
            rows = ''.join(f'<tr><td>{e(str(item.get("id", "")))}</td><td>{e(str(item.get("name", "")))}</td><td>{e(str(item.get("description") or "–"))}</td></tr>' for item in entries)
            body = f'<div class="pm-table-wrap"><table><thead><tr><th>ID</th><th>Gruppe</th><th>Beschreibung</th></tr></thead><tbody>{rows or "<tr><td colspan=3>Keine Einträge vorhanden.</td></tr>"}</tbody></table></div><p style="margin-top:14px"><a class="btn" href="{target}?section=groups">In SAL Videos verwalten</a></p>'
        elif section == 'channels':
            entries = data.get('channels', [])
            term = q.strip().casefold()
            if term:
                entries = [it for it in entries if term in str(it.get('title', '')).casefold() or term in str(it.get('name', '')).casefold() or term in str(it.get('username', '')).casefold()]
            rows = ''
            for it in entries:
                cid = int(it['id'])
                vis = str(it.get('channel_visibility') or 'public')
                ctitle = str(it.get('title') or '')
                cname = str(it.get('name') or '')
                next_vis = 'private' if vis == 'public' else 'public'
                toggle_lbl = '🔒 Auf Privat setzen' if vis == 'public' else '🌐 Veröffentlichen'
                rows += (
                    f'<tr><td><strong>{e(ctitle)}</strong><br><small><a href="/SALVideos/c/@{e(cname)}" target="_blank" rel="noopener">@{e(cname)} ↗</a></small></td>'
                    f'<td>{e(str(it.get("username", "")))}</td>'
                    f'<td><span class="pm-pill {"is-active" if vis == "public" else "is-inactive"}">{"🌐 Öffentlich" if vis == "public" else "🔒 Privat"}</span><br><small>{int(it.get("video_count") or 0)} Videos</small></td>'
                    f'<td><div class="pm-actions">'
                    f'<form class="pm-inline-form" method="post" action="/agency/sal-videos/channels/{cid}">'
                    f'<input type="hidden" name="action" value="visibility"><input type="hidden" name="channel_visibility" value="{next_vis}">'
                    f'<button type="submit" class="btn-secondary pm-btn-sm">{toggle_lbl}</button></form>'
                    f'<form class="pm-inline-form" method="post" action="/agency/sal-videos/channels/{cid}" onsubmit="return confirm(\'Channel {e(ctitle)} inkl. aller Videos wirklich endgültig löschen?\')">'
                    f'<input type="hidden" name="action" value="delete"><button type="submit" class="btn-danger pm-btn-sm">🗑️ Löschen</button></form>'
                    f'</div>'
                    f'<details class="pm-edit-box"><summary>✏️ Bearbeiten</summary>'
                    f'<form class="pm-edit-form" method="post" action="/agency/sal-videos/channels/{cid}">'
                    f'<input type="hidden" name="action" value="save">'
                    f'<div class="pm-edit-grid">'
                    f'<label>Kanaltitel<input name="title" maxlength="100" required value="{e(ctitle)}"></label>'
                    f'<label>Kanal-Slug (@)<input name="name" maxlength="50" required value="{e(cname)}"></label>'
                    f'<label>Sichtbarkeit<select name="channel_visibility"><option value="public" {"selected" if vis == "public" else ""}>Öffentlich</option><option value="private" {"selected" if vis != "public" else ""}>Privat</option></select></label>'
                    f'</div>'
                    f'<label>Kurzbeschreibung<textarea name="description" rows="2" maxlength="4000">{e(str(it.get("description") or ""))}</textarea></label>'
                    f'<label>Über mich<textarea name="about" rows="2" maxlength="10000">{e(str(it.get("about") or ""))}</textarea></label>'
                    f'<div class="pm-actions"><button type="submit">💾 Speichern</button></div></form></details></td></tr>'
                )
            body = (
                f'<form class="pm-toolbar" method="get" action="/agency/{platform}"><input type="hidden" name="section" value="channels">'
                f'<label>Channel suchen<input name="q" value="{e(q)}" placeholder="Titel, @Slug oder Inhaber"></label><button type="submit">🔍 Suchen</button></form>'
                f'<p style="color:#64748b;font-size:13px">{len(entries)} Channels</p>'
                f'<div class="pm-table-wrap"><table><thead><tr><th>Channel</th><th>Inhaber</th><th>Status</th><th>Aktionen</th></tr></thead>'
                f'<tbody>{rows or "<tr><td colspan=4>Keine Channels gefunden.</td></tr>"}</tbody></table></div>'
                f'<p style="margin-top:14px"><a class="btn" href="{target}?section=channels">In SAL Videos verwalten</a></p>'
            )
        elif section == 'artists' and music:
            entries = data.get('artists', [])
            term = q.strip().casefold()
            if term:
                entries = [it for it in entries if term in ' '.join(str(it.get(k) or '') for k in ('name', 'real_name', 'handle', 'country', 'linked_username')).casefold()]
            rows = ''
            for it in entries:
                aid = int(it['id'])
                aname = str(it.get('name') or '')
                handle = str(it.get('handle') or '')
                handle_html = f'<br><small><a href="/SALMUSIC/@{e(handle)}" target="_blank" rel="noopener">@{e(handle)} ↗</a></small>' if handle else f'<br><small><a href="/SALMUSIC/artists/{aid}" target="_blank" rel="noopener">Profil öffnen ↗</a></small>'
                rows += (
                    f'<tr><td><strong>{e(aname)}</strong>{handle_html}</td>'
                    f'<td>{e(str(it.get("linked_username") or "–"))}<br><small>Land: {e(str(it.get("country") or "DE"))}</small></td>'
                    f'<td>💿 {int(it.get("album_count") or 0)} Alben · 🎵 {int(it.get("track_count") or 0)} Tracks</td>'
                    f'<td><div class="pm-actions">'
                    f'<form class="pm-inline-form" method="post" action="/agency/sal-music/artists/{aid}" onsubmit="return confirm(\'Artist-Profil {e(aname)} inkl. aller Alben und Tracks wirklich endgültig löschen?\')">'
                    f'<input type="hidden" name="action" value="delete"><button type="submit" class="btn-danger pm-btn-sm">🗑️ Löschen</button></form>'
                    f'</div>'
                    f'<details class="pm-edit-box"><summary>✏️ Bearbeiten</summary>'
                    f'<form class="pm-edit-form" method="post" action="/agency/sal-music/artists/{aid}">'
                    f'<input type="hidden" name="action" value="save">'
                    f'<div class="pm-edit-grid">'
                    f'<label>Künstlername<input name="name" maxlength="150" required value="{e(aname)}"></label>'
                    f'<label>Bürgerlicher Name<input name="real_name" maxlength="150" value="{e(str(it.get("real_name") or ""))}"></label>'
                    f'<label>Handle (@)<input name="handle" maxlength="40" value="{e(handle)}"></label>'
                    f'<label>Land (z. B. DE)<input name="country" maxlength="8" value="{e(str(it.get("country") or "DE"))}"></label>'
                    f'</div>'
                    f'<label>Kurzbio<textarea name="bio" rows="2" maxlength="5000">{e(str(it.get("bio") or ""))}</textarea></label>'
                    f'<label>Über den Künstler<textarea name="about_text" rows="2" maxlength="10000">{e(str(it.get("about_text") or ""))}</textarea></label>'
                    f'<div class="pm-edit-grid">'
                    f'<label>Website<input type="url" name="website_url" maxlength="500" value="{e(str(it.get("website_url") or ""))}"></label>'
                    f'<label>SAL Social Fanpage URL<input type="url" name="social_fanpage_url" maxlength="500" value="{e(str(it.get("social_fanpage_url") or ""))}"></label>'
                    f'<label>Instagram<input type="url" name="instagram_url" maxlength="500" value="{e(str(it.get("instagram_url") or ""))}"></label>'
                    f'<label>YouTube<input type="url" name="youtube_url" maxlength="500" value="{e(str(it.get("youtube_url") or ""))}"></label>'
                    f'<label>TikTok<input type="url" name="tiktok_url" maxlength="500" value="{e(str(it.get("tiktok_url") or ""))}"></label>'
                    f'<label>Spotify<input type="url" name="spotify_url" maxlength="500" value="{e(str(it.get("spotify_url") or ""))}"></label>'
                    f'<label>SoundCloud<input type="url" name="soundcloud_url" maxlength="500" value="{e(str(it.get("soundcloud_url") or ""))}"></label>'
                    f'</div>'
                    f'<div class="pm-actions"><button type="submit">💾 Speichern</button></div>'
                    f'</form></details></td></tr>'
                )
            body = (
                f'<form class="pm-toolbar" method="get" action="/agency/{platform}"><input type="hidden" name="section" value="artists">'
                f'<label>Artist-Profil suchen<input name="q" value="{e(q)}" placeholder="Name, @Handle, Land oder Benutzer"></label><button type="submit">🔍 Suchen</button></form>'
                f'<p style="color:#64748b;font-size:13px">{len(entries)} Artist-Profile</p>'
                f'<div class="pm-table-wrap"><table><thead><tr><th>Artist-Profil</th><th>Benutzer / Land</th><th>Inhalte</th><th>Aktionen</th></tr></thead>'
                f'<tbody>{rows or "<tr><td colspan=4>Keine Artist-Profile gefunden.</td></tr>"}</tbody></table></div>'
                f'<p style="margin-top:14px"><a class="btn" href="{target}">In SAL Music verwalten</a></p>'
            )
        elif section == 'fanpages' and social_plat:
            entries = data.get('fanpages', [])
            term = q.strip().casefold()
            if term:
                entries = [it for it in entries if term in ' '.join(str(it.get(k) or '') for k in ('display_name', 'nickname', 'page_category', 'owner_name')).casefold()]
            rows = ''
            for it in entries:
                pid = int(it['id'])
                pname = str(it.get('display_name') or '')
                pnick = str(it.get('nickname') or '')
                st = (it.get('status') or 'active').strip()
                quick_btns = ''
                if st != 'active':
                    quick_btns += (
                        f'<form class="pm-inline-form" method="post" action="/agency/sal-social/fanpages/{pid}">'
                        f'<input type="hidden" name="action" value="status"><input type="hidden" name="status" value="active">'
                        f'<button type="submit" class="btn-success pm-btn-sm">✅ Aktivieren</button></form>'
                    )
                else:
                    quick_btns += (
                        f'<form class="pm-inline-form" method="post" action="/agency/sal-social/fanpages/{pid}">'
                        f'<input type="hidden" name="action" value="status"><input type="hidden" name="status" value="inactive">'
                        f'<button type="submit" class="btn-secondary pm-btn-sm">⏸️ Deaktivieren</button></form>'
                    )
                quick_btns += (
                    f'<form class="pm-inline-form" method="post" action="/agency/sal-social/fanpages/{pid}" onsubmit="return confirm(\'Fanpage {e(pname)} wirklich endgültig löschen?\')">'
                    f'<input type="hidden" name="action" value="delete"><button type="submit" class="btn-danger pm-btn-sm">🗑️ Löschen</button></form>'
                )
                ver_badge = ' <span class="badge bg-cyan">☑️ Verifiziert</span>' if it.get('is_verified') else ''
                rows += (
                    f'<tr><td><strong>{e(pname)}</strong>{ver_badge}<br><small><a href="/SALSocial/u/{e(pnick)}" target="_blank" rel="noopener">@{e(pnick)} ↗</a></small></td>'
                    f'<td>{e(str(it.get("page_category") or "–"))}<br><small>Inhaber: {e(str(it.get("owner_name") or "–"))}</small></td>'
                    f'<td>{status_badge(st)}</td>'
                    f'<td><div class="pm-actions">{quick_btns}</div>'
                    f'<details class="pm-edit-box"><summary>✏️ Bearbeiten</summary>'
                    f'<form class="pm-edit-form" method="post" action="/agency/sal-social/fanpages/{pid}">'
                    f'<input type="hidden" name="action" value="save">'
                    f'<div class="pm-edit-grid">'
                    f'<label>Fanpage-Name<input name="display_name" maxlength="100" required value="{e(pname)}"></label>'
                    f'<label>Nickname (@)<input name="nickname" maxlength="80" required value="{e(pnick)}"></label>'
                    f'<label>Kategorie<input name="page_category" maxlength="100" value="{e(str(it.get("page_category") or ""))}"></label>'
                    f'<label>Status<select name="status">{status_options(st)}</select></label>'
                    f'</div>'
                    f'<label>Profil-Badges<input name="profile_badges" maxlength="200" value="{e(str(it.get("profile_badges") or ""))}"></label>'
                    f'<label>Beschreibung / Bio<textarea name="bio" rows="2" maxlength="4000">{e(str(it.get("bio") or ""))}</textarea></label>'
                    f'<input type="hidden" name="flags_present" value="1">'
                    f'<div class="pm-checks"><label><input type="checkbox" name="is_verified" value="1" {"checked" if it.get("is_verified") else ""}> Verifiziert (Blauer Haken)</label></div>'
                    f'<div class="pm-actions"><button type="submit">💾 Speichern</button></div>'
                    f'</form></details></td></tr>'
                )
            body = (
                f'<form class="pm-toolbar" method="get" action="/agency/{platform}"><input type="hidden" name="section" value="fanpages">'
                f'<label>Fanpage suchen<input name="q" value="{e(q)}" placeholder="Name, @Nickname, Kategorie oder Inhaber"></label><button type="submit">🔍 Suchen</button></form>'
                f'<p style="color:#64748b;font-size:13px">{len(entries)} Fanpages</p>'
                f'<div class="pm-table-wrap"><table><thead><tr><th>Fanpage</th><th>Kategorie / Inhaber</th><th>Status</th><th>Aktionen</th></tr></thead>'
                f'<tbody>{rows or "<tr><td colspan=4>Keine Fanpages gefunden.</td></tr>"}</tbody></table></div>'
                f'<p style="margin-top:14px"><a class="btn" href="{target}?cat=pages">In SAL Social verwalten</a></p>'
            )
        elif section == 'videos':
            entries = data.get('videos', [])
            term = q.strip().casefold()
            if term:
                entries = [it for it in entries if term in str(it.get('title', '')).casefold() or term in str(it.get('channel_title', '')).casefold() or term in str(it.get('username', '')).casefold()]
            rows = ''
            for it in entries:
                vid = str(it['id'])
                vis = str(it.get('visibility') or 'private')
                rows += (
                    f'<tr><td><strong>{e(str(it.get("title", "")))}</strong><br><small><a href="/SALVideos/watch/{e(vid)}" target="_blank" rel="noopener">Ansehen ↗</a></small></td>'
                    f'<td>{e(str(it.get("channel_title", "")))} <small>({e(str(it.get("username", "")))})</small></td>'
                    f'<td><span class="pm-pill {"is-active" if vis == "public" else "is-inactive"}">{"🌐 Öffentlich" if vis == "public" else "🔒 Privat"}</span></td>'
                    f'<td><details class="pm-edit-box"><summary>✏️ Bearbeiten</summary>'
                    f'<form class="pm-edit-form" method="post" action="/agency/sal-videos/videos/{e(vid)}">'
                    f'<label>Videotitel<input name="title" maxlength="200" required value="{e(str(it.get("title") or ""))}"></label>'
                    f'<label>Sichtbarkeit<select name="visibility"><option value="public" {"selected" if vis == "public" else ""}>Öffentlich</option><option value="private" {"selected" if vis != "public" else ""}>Privat</option></select></label>'
                    f'<label>Beschreibung<textarea name="description" rows="2" maxlength="5000">{e(str(it.get("description") or ""))}</textarea></label>'
                    f'<div class="pm-actions"><button type="submit" name="action" value="save">💾 Speichern</button>'
                    f'<button type="submit" name="action" value="delete" class="btn-danger" onclick="return confirm(\'Video wirklich löschen?\')">🗑️ Löschen</button></div>'
                    f'</form></details></td></tr>'
                )
            body = (
                f'<form class="pm-toolbar" method="get" action="/agency/{platform}"><input type="hidden" name="section" value="videos">'
                f'<label>Videos suchen<input name="q" value="{e(q)}" placeholder="Videotitel, Kanal oder Benutzer"></label><button type="submit">🔍 Suchen</button></form>'
                f'<p style="color:#64748b;font-size:13px">{len(entries)} Videos</p>'
                f'<div class="pm-table-wrap"><table><thead><tr><th>Video</th><th>Kanal</th><th>Sichtbarkeit</th><th>Aktionen</th></tr></thead>'
                f'<tbody>{rows or "<tr><td colspan=4>Keine Videos gefunden.</td></tr>"}</tbody></table></div>'
            )
        else:
            body = '<p>Der Mailserver ist in SAL Videos noch nicht angebunden.</p>'
        return portal_page(db, user, platform, label + ' · ' + sections[section], body, notice, sidebar=sidebar)

    @app.post('/agency/{platform}/users/{platform_user_id}')
    async def update_platform_user(platform: str, platform_user_id: int, request: Request, user=Depends(admin)):
        if platform not in {'sal-videos', 'sal-music', 'sal-social'} or platform_user_id < 1:
            raise HTTPException(404)
        form = await request.form()
        action = str(form.get('action', 'save')).strip()
        password = str(form.get('password', ''))
        if action == 'save' and password and not 12 <= len(password) <= 200:
            raise HTTPException(422, 'Das Passwort muss zwischen 12 und 200 Zeichen lang sein.')
        try:
            if platform == 'sal-videos':
                token = jwt.encode({'iss':'sal-agency', 'aud':'sal-videos-admin', 'sub':str(user.id), 'exp':int(time.time())+60}, os.environ.get('SAL_VIDEO_SSO_SECRET') or os.environ['SECRET_SALT'], algorithm='HS256')
                url = 'http://sal-videos:8000/internal/agency/users/' + str(platform_user_id)
                payload_fields = {'action': action}
                if action == 'status':
                    payload_fields['status'] = str(form.get('status', 'active'))
                elif action == 'save':
                    for key in ('username', 'email', 'status', 'password', 'is_admin_present', 'is_admin', 'is_premium_present', 'is_premium', 'is_vip_present', 'is_vip'):
                        if key in form:
                            payload_fields[key] = str(form.get(key, ''))
                data = urlencode(payload_fields).encode()
                outbound = OutboundRequest(url, data=data, headers={'Authorization':'Bearer ' + token, 'Origin':'http://sal-videos:8000'}, method='POST')
            elif platform == 'sal-social':
                social_secret = os.environ.get('SAL_SUITE_SSO_SECRET') or os.environ.get('SECRET_SALT', '')
                if not social_secret:
                    raise ValueError('SAL-Social-Schlüssel fehlt.')
                token = jwt.encode({'iss':'sal-agency', 'aud':'sal-social-admin', 'sub':str(user.id), 'exp':int(time.time())+60}, social_secret, algorithm='HS256')
                base_social = os.environ.get('SAL_SOCIAL_API_URL', 'http://sal-social:5000').rstrip('/')
                url = base_social + '/internal/agency/users/' + str(platform_user_id)
                payload_fields = {'action': action}
                if action == 'status':
                    payload_fields['status'] = str(form.get('status', 'active'))
                elif action == 'save':
                    for key in ('username', 'nickname', 'display_name', 'status', 'profile_badges', 'password', 'flags_present', 'is_verified', 'is_moderator', 'is_admin'):
                        if key in form:
                            payload_fields[key] = str(form.get(key, ''))
                data = urlencode(payload_fields).encode()
                outbound = OutboundRequest(url, data=data, headers={'Authorization':'Bearer ' + token}, method='POST')
            else:
                base_url = os.getenv('SAL_MUSIC_API_URL', '').strip().rstrip('/')
                key = os.getenv('SAL_MUSIC_API_KEY', '').strip()
                parts = urlsplit(base_url)
                if not key or parts.scheme not in {'http','https'} or not parts.hostname or parts.username or parts.password or parts.query or parts.fragment:
                    raise ValueError('SAL Music ist nicht verbunden.')
                url = base_url + '/api/agency/v1/admin/users/' + str(platform_user_id)
                if action == 'delete':
                    outbound = OutboundRequest(url, headers={'Authorization':'Bearer ' + key}, method='DELETE')
                elif action == 'status':
                    data = json.dumps({'status': str(form.get('status', 'active'))}).encode()
                    outbound = OutboundRequest(url, data=data, headers={'Authorization':'Bearer ' + key, 'Content-Type':'application/json'}, method='PUT')
                else:
                    body_json = {
                        'username': str(form.get('username', '')),
                        'email': str(form.get('email', '')),
                        'role': str(form.get('role', 'user')),
                        'membership': str(form.get('membership', 'standard')),
                        'status': str(form.get('status', 'active')),
                        'password': password,
                    }
                    data = json.dumps(body_json).encode()
                    outbound = OutboundRequest(url, data=data, headers={'Authorization':'Bearer ' + key, 'Content-Type':'application/json'}, method='PUT')
            with build_opener(ProxyHandler({}), NoRedirect()).open(outbound, timeout=8) as response:
                response.read(1024)
            if action == 'delete':
                notice = 'Benutzer wurde gelöscht.'
            elif action == 'status':
                notice = 'Benutzerstatus wurde aktualisiert.'
            else:
                notice = 'Benutzer wurde gespeichert.'
        except HTTPError as exc:
            try:
                err_body = json.loads(exc.read(4096))
                notice = str(err_body.get('detail') or err_body.get('error') or 'Aktion fehlgeschlagen.')
            except Exception:
                notice = 'Aktion fehlgeschlagen. Bitte Angaben und Verbindung zum Portal prüfen.'
        except (KeyError, OSError, URLError, ValueError, TypeError):
            notice = 'Speichern fehlgeschlagen. Bitte Angaben und Verbindung zum Portal prüfen.'
        return RedirectResponse(f'/agency/{platform}?' + urlencode({'section':'users', 'notice':notice}), status_code=303)

    @app.post('/agency/sal-videos/channels/{channel_id}')
    async def update_platform_video_channel(channel_id: int, request: Request, user=Depends(admin)):
        if channel_id < 1:
            raise HTTPException(404)
        form = await request.form()
        action = str(form.get('action', 'save')).strip()
        try:
            token = jwt.encode({'iss':'sal-agency', 'aud':'sal-videos-admin', 'sub':str(user.id), 'exp':int(time.time())+60}, os.environ.get('SAL_VIDEO_SSO_SECRET') or os.environ['SECRET_SALT'], algorithm='HS256')
            url = 'http://sal-videos:8000/internal/agency/channels/' + str(channel_id)
            payload_fields = {'action': action}
            if action == 'visibility':
                payload_fields['channel_visibility'] = str(form.get('channel_visibility', 'public'))
            elif action == 'save':
                payload_fields.update({
                    'title': str(form.get('title', '')),
                    'name': str(form.get('name', '')),
                    'description': str(form.get('description', '')),
                    'about': str(form.get('about', '')),
                    'channel_visibility': str(form.get('channel_visibility', 'public')),
                })
            data = urlencode(payload_fields).encode()
            outbound = OutboundRequest(url, data=data, headers={'Authorization':'Bearer ' + token, 'Origin':'http://sal-videos:8000'}, method='POST')
            with build_opener(ProxyHandler({}), NoRedirect()).open(outbound, timeout=8) as response:
                response.read(1024)
            if action == 'delete':
                notice = 'Channel wurde gelöscht.'
            elif action == 'visibility':
                notice = 'Channel-Sichtbarkeit wurde geändert.'
            else:
                notice = 'Channel wurde gespeichert.'
        except (KeyError, OSError, HTTPError, URLError, ValueError, TypeError):
            notice = 'Channel-Aktion fehlgeschlagen.'
        return RedirectResponse('/agency/sal-videos?' + urlencode({'section':'channels', 'notice':notice}), status_code=303)

    @app.post('/agency/sal-music/artists/{artist_id}')
    async def update_platform_music_artist(artist_id: int, request: Request, user=Depends(admin)):
        if artist_id < 1:
            raise HTTPException(404)
        form = await request.form()
        action = str(form.get('action', 'save')).strip()
        try:
            base_url = os.getenv('SAL_MUSIC_API_URL', '').strip().rstrip('/')
            key = os.getenv('SAL_MUSIC_API_KEY', '').strip()
            parts = urlsplit(base_url)
            if not key or parts.scheme not in {'http','https'} or not parts.hostname or parts.username or parts.password or parts.query or parts.fragment:
                raise ValueError('SAL Music ist nicht verbunden.')
            url = base_url + '/api/agency/v1/admin/artists/' + str(artist_id)
            if action == 'delete':
                outbound = OutboundRequest(url, headers={'Authorization':'Bearer ' + key}, method='DELETE')
            else:
                body_json = {
                    field_name: str(form.get(field_name, ''))
                    for field_name in ('name', 'real_name', 'handle', 'country', 'bio', 'about_text', 'website_url', 'social_fanpage_url', 'instagram_url', 'youtube_url', 'tiktok_url', 'spotify_url', 'soundcloud_url')
                }
                data = json.dumps(body_json).encode()
                outbound = OutboundRequest(url, data=data, headers={'Authorization':'Bearer ' + key, 'Content-Type':'application/json'}, method='PUT')
            with build_opener(ProxyHandler({}), NoRedirect()).open(outbound, timeout=8) as response:
                response.read(1024)
            notice = 'Artist-Profil wurde gelöscht.' if action == 'delete' else 'Artist-Profil wurde gespeichert.'
        except HTTPError as exc:
            try:
                err_body = json.loads(exc.read(4096))
                notice = str(err_body.get('detail') or 'Artist-Aktion fehlgeschlagen.')
            except Exception:
                notice = 'Artist-Aktion fehlgeschlagen.'
        except (KeyError, OSError, URLError, ValueError, TypeError):
            notice = 'Artist-Aktion fehlgeschlagen.'
        return RedirectResponse('/agency/sal-music?' + urlencode({'section':'artists', 'notice':notice}), status_code=303)

    @app.post('/agency/sal-social/fanpages/{page_id}')
    async def update_platform_social_fanpage(page_id: int, request: Request, user=Depends(admin)):
        if page_id < 1:
            raise HTTPException(404)
        form = await request.form()
        action = str(form.get('action', 'save')).strip()
        try:
            social_secret = os.environ.get('SAL_SUITE_SSO_SECRET') or os.environ.get('SECRET_SALT', '')
            if not social_secret:
                raise ValueError('SAL-Social-Schlüssel fehlt.')
            token = jwt.encode({'iss':'sal-agency', 'aud':'sal-social-admin', 'sub':str(user.id), 'exp':int(time.time())+60}, social_secret, algorithm='HS256')
            base_social = os.environ.get('SAL_SOCIAL_API_URL', 'http://sal-social:5000').rstrip('/')
            url = base_social + '/internal/agency/fanpages/' + str(page_id)
            payload_fields = {'action': action}
            if action == 'status':
                payload_fields['status'] = str(form.get('status', 'active'))
            elif action == 'save':
                for key in ('display_name', 'nickname', 'page_category', 'bio', 'profile_badges', 'status', 'flags_present', 'is_verified'):
                    if key in form:
                        payload_fields[key] = str(form.get(key, ''))
            data = urlencode(payload_fields).encode()
            outbound = OutboundRequest(url, data=data, headers={'Authorization':'Bearer ' + token}, method='POST')
            with build_opener(ProxyHandler({}), NoRedirect()).open(outbound, timeout=8) as response:
                response.read(1024)
            if action == 'delete':
                notice = 'Fanpage wurde gelöscht.'
            elif action == 'status':
                notice = 'Fanpage-Status wurde aktualisiert.'
            else:
                notice = 'Fanpage wurde gespeichert.'
        except HTTPError as exc:
            try:
                err_body = json.loads(exc.read(4096))
                notice = str(err_body.get('error') or 'Fanpage-Aktion fehlgeschlagen.')
            except Exception:
                notice = 'Fanpage-Aktion fehlgeschlagen.'
        except (KeyError, OSError, URLError, ValueError, TypeError):
            notice = 'Fanpage-Aktion fehlgeschlagen.'
        return RedirectResponse('/agency/sal-social?' + urlencode({'section':'fanpages', 'notice':notice}), status_code=303)

    @app.post('/agency/sal-videos/videos/{video_id}')
    async def update_platform_video_item(video_id: str, request: Request, user=Depends(admin)):
        if not re.fullmatch(r'[A-Za-z0-9_-]{1,64}', video_id):
            raise HTTPException(404)
        form = await request.form()
        action = str(form.get('action', 'save'))
        try:
            token = jwt.encode({'iss':'sal-agency', 'aud':'sal-videos-admin', 'sub':str(user.id), 'exp':int(time.time())+60}, os.environ['SECRET_SALT'], algorithm='HS256')
            url = 'http://sal-videos:8000/internal/agency/videos/' + video_id
            data = urlencode({
                'action': action,
                'title': str(form.get('title', '')),
                'description': str(form.get('description', '')),
                'visibility': str(form.get('visibility', 'private')),
            }).encode()
            outbound = OutboundRequest(url, data=data, headers={'Authorization':'Bearer ' + token, 'Origin':'http://sal-videos:8000'}, method='POST')
            with build_opener(ProxyHandler({}), NoRedirect()).open(outbound, timeout=8) as response:
                response.read(1024)
            notice = 'Video wurde gelöscht.' if action == 'delete' else 'Video wurde gespeichert.'
        except (KeyError, OSError, HTTPError, URLError, ValueError, TypeError):
            notice = 'Video-Aktion fehlgeschlagen.'
        return RedirectResponse('/agency/sal-videos?' + urlencode({'section':'videos', 'notice':notice}), status_code=303)

    install_cameras(app, get_db, admin, portal_page, Camera, uploads_dir)
    social = install_social(app, base, get_db, admin, portal_page, Artist)

    def artist_manager(artist_id: int, db=Depends(get_db), user=Depends(account)):
        item(db, Artist, artist_id)
        if not artist_websites.can_manage(db, user, artist_id):
            raise HTTPException(403, "Keine Berechtigung für diesen Künstler.")
        return user

    class _StandaloneArtistStub:
        def can_manage(self, db, user, artist_id):
            return bool(user and getattr(user, "role", "") in {"admin", "edit"})

        def workspace(self, db, user, artist_id, active, title, body, notice):
            target = (os.getenv("SAL_ARTIST_PUBLIC_URL") or "/SALArtist").rstrip("/")
            return RedirectResponse(target, status_code=303)

        def controls(self, db, artist_id, user):
            target = (os.getenv("SAL_ARTIST_PUBLIC_URL") or "/SALArtist").rstrip("/")
            return f'<p><a href="{escape(target)}">🎤 In SAL Artist verwalten →</a></p>'

        def news_controls(self, db, user, artist_id=None):
            return ""

    if install_artist_links and install_artist_website:
        artist_link_lists = install_artist_links(app, base, get_db, artist_manager, portal_page, Artist,
                                                  lambda *args: artist_websites.workspace(*args),
                                                  ArtistContent, ArtistProfile, prepare_artist_image)
        artist_websites = install_artist_website(
            app, base, get_db, portal_page, Artist, ArtistProfile, ArtistContent,
            artist_link_lists, {key: label for key, (label, _, _) in ARTIST_LINKS.items()}, uploads_dir,
            account, admin, prepare_artist_image, User, current_user, set_session_cookie,
        )
    else:
        artist_link_lists = None
        artist_websites = _StandaloneArtistStub()

    platform_manager = artist_manager

    def platform_error(error, service):
        if isinstance(error, HTTPError) and error.code in {400, 404, 409, 422}:
            try:
                detail = json.loads(error.read(65536)).get("detail")
            except (ValueError, AttributeError):
                detail = None
            raise HTTPException(error.code, detail if isinstance(detail, str) else "Ungültige Anfrage an " + service + ".")
        logging.getLogger(__name__).warning("%s platform request failed: %s", service, error)
        raise HTTPException(503, service + " ist derzeit nicht erreichbar oder nicht richtig konfiguriert.")

    def music_catalog_request(artist_id, suffix="", payload=None, *, method=None):
        base_url = os.getenv("SAL_MUSIC_API_URL", "").strip().rstrip("/")
        key = os.getenv("SAL_MUSIC_API_KEY", "").strip()
        source = os.getenv("SAL_MUSIC_SOURCE_ID", "").strip()
        parts = urlsplit(base_url)
        if (parts.scheme not in {"http", "https"} or not parts.hostname or parts.username or parts.password
                or parts.query or parts.fragment or not key or not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", source)):
            raise HTTPException(503, "SAL Music ist nicht konfiguriert.")
        data = json.dumps(payload).encode() if payload is not None else None
        req_method = method or ("PUT" if data is not None else "GET")
        outbound = OutboundRequest(base_url + f"/api/agency/v1/{source}/artists/{artist_id}/catalog" + suffix,
                                   data=data, method=req_method,
                                   headers={"Authorization": "Bearer " + key, "Content-Type": "application/json",
                                            "Accept": "application/json"})
        try:
            with build_opener(ProxyHandler({}), NoRedirect()).open(outbound, timeout=15) as response:
                raw = response.read(8 * 1024 * 1024 + 1)
            if len(raw) > 8 * 1024 * 1024:
                raise ValueError("Antwort ist zu groß")
            result = json.loads(raw)
            if not isinstance(result, dict):
                raise ValueError("Ungültige Antwort")
            return result
        except (HTTPError, URLError, OSError, ValueError, TypeError) as error:
            platform_error(error, "SAL Music")

    def check_platform_origin(request):
        origin = request.headers.get("origin", "")
        site = request.headers.get("sec-fetch-site", "")
        try:
            parts = urlsplit(origin)
            valid = (parts.scheme in {"http", "https"} and parts.netloc.lower() == request.headers.get("host", "").lower()
                     and not parts.username and not parts.password and not parts.path and not parts.query and not parts.fragment)
        except ValueError:
            valid = False
        if not valid or site in {"cross-site", "same-site"} or request.headers.get("content-type", "").split(";")[0].strip().lower() != "application/json":
            raise HTTPException(403, "Anfrage von fremder Seite abgelehnt.")

    @app.get("/agency/platform-content.js", include_in_schema=False)
    def platform_content_script(user=Depends(account)):
        return FileResponse(Path(__file__).with_name("agency_platform_content.js"), media_type="application/javascript",
                            headers={"Cache-Control": "no-cache", "X-Content-Type-Options": "nosniff"})

    @app.get("/agency/artists/{artist_id}/videos")
    def manage_platform_videos(artist_id: int, db=Depends(get_db), user=Depends(platform_manager)):
        artist = item(db, Artist, artist_id)
        body = platform_content(artist_id, "video")
        body += (f'<p><a href="/agency/artists/{artist_id}/website/seiten/videos">'
                 'Videos auf der Künstlerwebsite bearbeiten</a></p>')
        return artist_websites.workspace(db, user, artist_id, "videos", f"Videos · {artist.name}", body, "")

    @app.get("/agency/artists/{artist_id}/platform-content/music")
    def get_platform_music(artist_id: int, db=Depends(get_db), user=Depends(platform_manager)):
        expected = linked_music_artist(db, artist_id)
        result = music_catalog_request(artist_id)
        if result.get("artist_id") != expected:
            raise HTTPException(409, "Die SAL-Music-Verknüpfungen stimmen nicht überein.")
        result["is_admin"] = user.role == "admin"
        return JSONResponse(result, headers={"Cache-Control": "no-store"})

    @app.get("/agency/artists/{artist_id}/platform-content/music/tracks/{track_id}")
    def get_platform_track(artist_id: int, track_id: int, db=Depends(get_db), user=Depends(platform_manager)):
        expected = linked_music_artist(db, artist_id)
        result = music_catalog_request(artist_id, f"/tracks/{track_id}")
        if result.get("artist_id") != expected:
            raise HTTPException(409, "Die SAL-Music-Verknüpfungen stimmen nicht überein.")
        return JSONResponse(result, headers={"Cache-Control": "no-store"})

    @app.post("/agency/artists/{artist_id}/platform-content/music/track-batch")
    async def batch_platform_tracks(artist_id: int, request: Request, db=Depends(get_db), user=Depends(platform_manager)):
        check_platform_origin(request)
        payload = await request.json()
        expected = linked_music_artist(db, artist_id)
        if not isinstance(payload, dict) or payload.get("artist_id") != expected:
            raise HTTPException(409, "Künstlerverknüpfung geändert.")
        if payload.get("action") in {"approved", "planned", "date"} and user.role != "admin":
            raise HTTPException(403, "Nur Administratoren dürfen Releases freigeben oder terminieren.")
        db.rollback()
        from starlette.concurrency import run_in_threadpool
        return await run_in_threadpool(music_catalog_request, artist_id, "/track-batch", payload, method="POST")

    def music_catalog_raw_request(artist_id, suffix=""):
        base_url = os.getenv("SAL_MUSIC_API_URL", "").strip().rstrip("/")
        key = os.getenv("SAL_MUSIC_API_KEY", "").strip()
        source = os.getenv("SAL_MUSIC_SOURCE_ID", "").strip()
        parts = urlsplit(base_url)
        if (parts.scheme not in {"http", "https"} or not parts.hostname or parts.username or parts.password
                or parts.query or parts.fragment or not key or not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", source)):
            raise HTTPException(503, "SAL Music ist nicht konfiguriert.")
        outbound = OutboundRequest(base_url + f"/api/agency/v1/{source}/artists/{artist_id}/catalog" + suffix,
                                   method="GET", headers={"Authorization": "Bearer " + key})
        try:
            resp = build_opener(ProxyHandler({})).open(outbound, timeout=20)
            return resp
        except (HTTPError, URLError, OSError, ValueError, TypeError) as error:
            platform_error(error, "SAL Music")

    @app.get("/agency/artists/{artist_id}/platform-content/music/tracks/{track_id}/download")
    def download_platform_track(artist_id: int, track_id: int, db=Depends(get_db), user=Depends(platform_manager)):
        linked_music_artist(db, artist_id)
        resp = music_catalog_raw_request(artist_id, f"/tracks/{track_id}/download")
        ct = resp.headers.get("Content-Type", "application/octet-stream")
        cd = resp.headers.get("Content-Disposition", f'attachment; filename="track-{track_id}.audio"')

        def _iter():
            try:
                while True:
                    chunk = resp.read(65536)
                    if not chunk:
                        break
                    yield chunk
            finally:
                resp.close()

        return StreamingResponse(_iter(), media_type=ct, headers={
            "Content-Disposition": cd,
            "Cache-Control": "no-store",
            "X-Content-Type-Options": "nosniff",
        })

    @app.get("/agency/artists/{artist_id}/platform-content/music/tracks/{track_id}/cover")
    def cover_platform_track(artist_id: int, track_id: int, db=Depends(get_db), user=Depends(platform_manager)):
        linked_music_artist(db, artist_id)
        resp = music_catalog_raw_request(artist_id, f"/tracks/{track_id}/cover")
        try:
            ct = resp.headers.get("Content-Type", "image/webp")
            data = resp.read(5 * 1024 * 1024)
        finally:
            resp.close()
        return Response(data, media_type=ct, headers={"Cache-Control": "private, max-age=300", "X-Content-Type-Options": "nosniff"})

    @app.post("/agency/artists/{artist_id}/platform-content/music/albums")
    async def create_platform_album(artist_id: int, request: Request, db=Depends(get_db), user=Depends(platform_manager)):
        check_platform_origin(request)
        try:
            payload = await request.json()
        except ValueError:
            raise HTTPException(400, "Ungültige Daten.")
        expected = linked_music_artist(db, artist_id)
        if not isinstance(payload, dict) or payload.get("artist_id") != expected:
            raise HTTPException(409, "Die Verknüpfung wurde geändert. Bitte die Liste neu laden.")
        return JSONResponse(
            music_catalog_request(artist_id, "/albums", payload, method="POST"),
            status_code=201,
            headers={"Cache-Control": "no-store"},
        )

    def _music_upload_tmp_dir() -> Path:
        root = Path(uploads_dir) / "tmp_music_uploads"
        root.mkdir(parents=True, exist_ok=True)
        return root

    def _cleanup_stale_music_uploads(root: Path) -> None:
        cutoff = time.time() - 6 * 3600
        try:
            for item in root.iterdir():
                try:
                    if item.is_file() and item.stat().st_mtime < cutoff:
                        item.unlink(missing_ok=True)
                except OSError:
                    pass
        except OSError:
            pass

    async def _forward_audio_file_to_sal_music(
        artist_id: int,
        audio_path: Path,
        filename: str,
        content_type: str,
        data: dict,
        cover_tuple: tuple[str, bytes, str] | None = None,
    ) -> JSONResponse:
        base_url = os.getenv("SAL_MUSIC_API_URL", "").strip().rstrip("/")
        key = os.getenv("SAL_MUSIC_API_KEY", "").strip()
        source = os.getenv("SAL_MUSIC_SOURCE_ID", "").strip()
        parts = urlsplit(base_url)
        if (parts.scheme not in {"http", "https"} or not parts.hostname or parts.username or parts.password
                or parts.query or parts.fragment or not key or not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", source)):
            raise HTTPException(503, "SAL Music ist nicht konfiguriert.")
        if not audio_path.is_file() or audio_path.stat().st_size == 0:
            raise HTTPException(400, "Die Audiodatei ist leer.")
        import httpx
        url = base_url + f"/api/agency/v1/{source}/artists/{artist_id}/catalog/tracks/upload"
        try:
            with audio_path.open("rb") as afh:
                files = {
                    "audio": (filename or "track.mp3", afh, content_type or "application/octet-stream"),
                }
                if cover_tuple is not None:
                    files["cover"] = cover_tuple
                timeout = httpx.Timeout(1800.0, connect=15.0, read=1800.0, write=1800.0)
                async with httpx.AsyncClient(timeout=timeout, trust_env=False) as client:
                    resp = await client.post(
                        url,
                        headers={"Authorization": "Bearer " + key, "Accept": "application/json"},
                        data=data,
                        files=files,
                    )
        except httpx.HTTPError as err:
            logging.getLogger(__name__).warning("SAL Music track upload failed: %s", err)
            raise HTTPException(503, f"SAL Music ist beim Upload nicht erreichbar ({type(err).__name__}).")
        except Exception as err:
            logging.getLogger(__name__).exception("Unexpected error forwarding track upload to SAL Music")
            raise HTTPException(500, f"Upload-Fehler bei der Weiterleitung: {type(err).__name__}: {err}")
        try:
            res_json = resp.json()
        except ValueError:
            res_json = {"detail": f"SAL Music antwortete mit HTTP {resp.status_code}."}
        if resp.status_code >= 400:
            raise HTTPException(
                resp.status_code if resp.status_code in {400, 404, 409, 413, 422} else 502,
                res_json.get("detail") if isinstance(res_json, dict) else "Upload fehlgeschlagen.",
            )
        return JSONResponse(res_json, status_code=201, headers={"Cache-Control": "no-store"})

    @app.post("/agency/artists/{artist_id}/platform-content/music/tracks/upload/init")
    async def init_chunked_platform_track(
        artist_id: int,
        request: Request,
        db=Depends(get_db),
        user=Depends(platform_manager),
    ):
        check_platform_origin(request)
        linked_music_artist(db, artist_id)
        try:
            payload = await request.json()
        except ValueError:
            raise HTTPException(400, "Ungültige Upload-Metadaten.")
        if not isinstance(payload, dict):
            raise HTTPException(400, "Ungültige Upload-Metadaten.")
        raw_name = str(payload.get("filename") or "track.wav").replace("\\", "/").rsplit("/", 1)[-1].strip()[:240]
        if not raw_name:
            raw_name = "track.wav"
        try:
            total_size = int(payload.get("size") or 0)
        except (TypeError, ValueError):
            total_size = 0
        if total_size <= 0 or total_size > 10 * 1024 * 1024 * 1024:
            raise HTTPException(400, "Ungültige Dateigröße (erlaubt: 1 Byte bis 10 GB).")
        content_type = str(payload.get("content_type") or "application/octet-stream").strip()[:120]
        root = _music_upload_tmp_dir()
        _cleanup_stale_music_uploads(root)
        upload_id = secrets.token_hex(16)
        meta_path = root / f"{upload_id}.json"
        part_path = root / f"{upload_id}.part"
        part_path.write_bytes(b"")
        meta_path.write_text(json.dumps({
            "artist_id": artist_id,
            "user_id": user.id,
            "filename": raw_name,
            "content_type": content_type,
            "size": total_size,
            "next_index": 0,
        }), encoding="utf-8")
        return JSONResponse({"upload_id": upload_id, "chunk_size": 16 * 1024 * 1024}, headers={"Cache-Control": "no-store"})

    @app.post("/agency/artists/{artist_id}/platform-content/music/tracks/upload/chunk")
    async def append_chunked_platform_track(
        artist_id: int,
        upload_id: str = Form(...),
        chunk_index: int = Form(...),
        chunk: UploadFile = File(...),
        db=Depends(get_db),
        user=Depends(platform_manager),
    ):
        if not re.fullmatch(r"[0-9a-f]{32}", upload_id):
            raise HTTPException(400, "Ungültige Upload-ID.")
        root = _music_upload_tmp_dir()
        meta_path = root / f"{upload_id}.json"
        part_path = root / f"{upload_id}.part"
        if not meta_path.is_file() or not part_path.is_file():
            raise HTTPException(404, "Upload-Sitzung nicht gefunden oder abgelaufen.")
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
        if meta.get("artist_id") != artist_id or meta.get("user_id") != user.id:
            raise HTTPException(403, "Upload-Sitzung gehört zu einem anderen Benutzer oder Künstler.")
        expected_idx = int(meta.get("next_index", 0))
        if chunk_index < expected_idx:
            return JSONResponse({"ok": True, "already_received": True, "received_bytes": part_path.stat().st_size})
        if chunk_index != expected_idx:
            raise HTTPException(409, f"Unerwarteter Chunk-Index {chunk_index} (erwartet {expected_idx}).")
        written = 0
        with part_path.open("ab") as out:
            while buf := await chunk.read(1024 * 1024):
                out.write(buf)
                written += len(buf)
        if written == 0:
            raise HTTPException(400, "Leerer Upload-Chunk empfangen.")
        meta["next_index"] = expected_idx + 1
        meta_path.write_text(json.dumps(meta), encoding="utf-8")
        return JSONResponse({"ok": True, "received_bytes": part_path.stat().st_size}, headers={"Cache-Control": "no-store"})

    @app.post("/agency/artists/{artist_id}/platform-content/music/tracks/upload/complete")
    async def complete_chunked_platform_track(
        artist_id: int,
        upload_id: str = Form(...),
        title: str = Form(""),
        album_id: str = Form(""),
        genre: str = Form(""),
        release_date: str = Form(""),
        lyrics: str = Form(""),
        download_allowed: str = Form(""),
        is_technical: str = Form(""),
        technical_vip_only: str = Form(""),
        sort_order: str = Form("0"),
        cover: UploadFile | None = File(None),
        replace_track_id: int = Form(0),
        db=Depends(get_db),
        user=Depends(platform_manager),
    ):
        expected = linked_music_artist(db, artist_id)
        if replace_track_id:
            if user.role != "admin":
                raise HTTPException(403, "Nur Administratoren dürfen Audiodateien ersetzen.")
            from starlette.concurrency import run_in_threadpool
            target = await run_in_threadpool(music_catalog_request, artist_id, f"/tracks/{replace_track_id}")
            if target.get("artist_id") != expected:
                raise HTTPException(409, "Künstlerverknüpfung geändert.")
        db.rollback()
        if not re.fullmatch(r"[0-9a-f]{32}", upload_id):
            raise HTTPException(400, "Ungültige Upload-ID.")
        root = _music_upload_tmp_dir()
        meta_path = root / f"{upload_id}.json"
        part_path = root / f"{upload_id}.part"
        if not meta_path.is_file() or not part_path.is_file():
            raise HTTPException(404, "Upload-Sitzung nicht gefunden oder abgelaufen.")
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
        if meta.get("artist_id") != artist_id or meta.get("user_id") != user.id:
            raise HTTPException(403, "Upload-Sitzung gehört zu einem anderen Benutzer oder Künstler.")
        cover_tuple = None
        if cover is not None and cover.filename:
            cover_bytes = await cover.read()
            if cover_bytes:
                cover_tuple = (cover.filename, cover_bytes, cover.content_type or "image/jpeg")
        data = {
            "title": title,
            "album_id": album_id,
            "genre": genre,
            "release_date": release_date,
            "lyrics": lyrics,
            "download_allowed": download_allowed,
                "is_technical": is_technical,
                "technical_vip_only": technical_vip_only,
            "sort_order": sort_order,
            "replace_track_id": str(replace_track_id),
            "replace_as_admin": "true" if replace_track_id else "false",
        }
        try:
            return await _forward_audio_file_to_sal_music(
                artist_id,
                part_path,
                str(meta.get("filename") or "track.wav"),
                str(meta.get("content_type") or "application/octet-stream"),
                data,
                cover_tuple=cover_tuple,
            )
        finally:
            part_path.unlink(missing_ok=True)
            meta_path.unlink(missing_ok=True)

    @app.post("/agency/artists/{artist_id}/platform-content/music/tracks/upload")
    async def upload_platform_track(
        artist_id: int,
        request: Request,
        audio: UploadFile = File(...),
        title: str = Form(""),
        album_id: str = Form(""),
        genre: str = Form(""),
        release_date: str = Form(""),
        lyrics: str = Form(""),
        download_allowed: str = Form(""),
        is_technical: str = Form(""),
        technical_vip_only: str = Form(""),
        sort_order: str = Form("0"),
        cover: UploadFile | None = File(None),
        replace_track_id: int = Form(0),
        db=Depends(get_db),
        user=Depends(platform_manager),
    ):
        expected = linked_music_artist(db, artist_id)
        if replace_track_id:
            if user.role != "admin":
                raise HTTPException(403, "Nur Administratoren dürfen Audiodateien ersetzen.")
            from starlette.concurrency import run_in_threadpool
            target = await run_in_threadpool(music_catalog_request, artist_id, f"/tracks/{replace_track_id}")
            if target.get("artist_id") != expected:
                raise HTTPException(409, "Künstlerverknüpfung geändert.")
        db.rollback()
        root = _music_upload_tmp_dir()
        tmp_path = root / f"single_{secrets.token_hex(12)}.part"
        cover_tuple = None
        try:
            written = 0
            with tmp_path.open("wb") as out:
                while buf := await audio.read(1024 * 1024):
                    out.write(buf)
                    written += len(buf)
            if written == 0:
                raise HTTPException(400, "Die Audiodatei ist leer.")
            if cover is not None and cover.filename:
                cover_bytes = await cover.read()
                if cover_bytes:
                    cover_tuple = (cover.filename, cover_bytes, cover.content_type or "image/jpeg")
            data = {
                "title": title,
                "album_id": album_id,
                "genre": genre,
                "release_date": release_date,
                "lyrics": lyrics,
                "download_allowed": download_allowed,
                "is_technical": is_technical,
                "technical_vip_only": technical_vip_only,
                "sort_order": sort_order,
                "replace_track_id": str(replace_track_id),
                "replace_as_admin": "true" if replace_track_id else "false",
            }
            return await _forward_audio_file_to_sal_music(
                artist_id,
                tmp_path,
                audio.filename or "track.mp3",
                audio.content_type or "application/octet-stream",
                data,
                cover_tuple=cover_tuple,
            )
        finally:
            tmp_path.unlink(missing_ok=True)

    @app.post("/agency/artists/{artist_id}/platform-content/music/review")
    async def review_platform_music(artist_id: int, request: Request, db=Depends(get_db), user=Depends(platform_manager)):
        check_platform_origin(request)
        try:
            payload = await request.json()
        except ValueError:
            raise HTTPException(400, "Ungültige Daten.")
        expected = linked_music_artist(db, artist_id)
        if not isinstance(payload, dict) or payload.get("artist_id") != expected:
            raise HTTPException(409, "Die Verknüpfung wurde geändert. Bitte die Liste neu laden.")
        action = str(payload.get("action") or "").strip().lower()
        if action in {"approve", "request_changes"} and user.role != "admin":
            raise HTTPException(403, "Nur Administratoren können Veröffentlichungen freigeben oder Nachbesserung fordern.")
        if action not in {"approve", "request_changes", "resubmit"}:
            raise HTTPException(400, "Ungültige Prüfungsaktion.")
        return JSONResponse(
            music_catalog_request(artist_id, "/review", payload, method="POST"),
            headers={"Cache-Control": "no-store"},
        )

    @app.get("/agency/artists/{artist_id}/platform-content/music/albums/{album_id}/export-recordjet")
    def export_platform_album_recordjet(artist_id: int, album_id: int, db=Depends(get_db), user=Depends(platform_manager)):
        if user.role != "admin":
            raise HTTPException(403, "Nur Administratoren dürfen recordJet-Pakete exportieren.")
        linked_music_artist(db, artist_id)
        resp = music_catalog_raw_request(artist_id, f"/albums/{album_id}/export-recordjet")
        ct = resp.headers.get("Content-Type", "application/zip")
        cd = resp.headers.get("Content-Disposition", f'attachment; filename="recordjet-release-{album_id}.zip"')

        def _iter():
            try:
                while True:
                    chunk = resp.read(256 * 1024)
                    if not chunk:
                        break
                    yield chunk
            finally:
                resp.close()

        return StreamingResponse(_iter(), media_type=ct, headers={"Content-Disposition": cd, "Cache-Control": "private, no-store"})

    @app.get("/agency/artists/{artist_id}/platform-content/music/albums/{album_id}/cover")
    def get_platform_album_cover(artist_id: int, album_id: int, db=Depends(get_db), user=Depends(platform_manager)):
        linked_music_artist(db, artist_id)
        base_url = os.getenv("SAL_MUSIC_API_URL", "").strip().rstrip("/")
        key = os.getenv("SAL_MUSIC_API_KEY", "").strip()
        source = os.getenv("SAL_MUSIC_SOURCE_ID", "").strip()
        if not base_url or not key or not source:
            raise HTTPException(503, "SAL Music ist nicht konfiguriert.")
        url = f"{base_url}/api/agency/v1/{source}/artists/{artist_id}/catalog/albums/{album_id}/cover"
        req = OutboundRequest(url, headers={"Authorization": "Bearer " + key})
        try:
            with build_opener(ProxyHandler({}), NoRedirect()).open(req, timeout=10) as resp:
                ct = resp.headers.get("Content-Type", "image/webp")
                data = resp.read(10 * 1024 * 1024)
            return Response(data, media_type=ct, headers={"Cache-Control": "no-store"})
        except Exception as err:
            platform_error(err, "SAL Music")

    @app.post("/agency/artists/{artist_id}/platform-content/music/albums/{album_id}/cover")
    async def upload_platform_album_cover(
        artist_id: int,
        album_id: int,
        request: Request,
        cover: UploadFile = File(...),
        db=Depends(get_db),
        user=Depends(platform_manager),
    ):
        linked_music_artist(db, artist_id)
        base_url = os.getenv("SAL_MUSIC_API_URL", "").strip().rstrip("/")
        key = os.getenv("SAL_MUSIC_API_KEY", "").strip()
        source = os.getenv("SAL_MUSIC_SOURCE_ID", "").strip()
        if not base_url or not key or not source:
            raise HTTPException(503, "SAL Music ist nicht konfiguriert.")
        raw = await cover.read(10 * 1024 * 1024 + 1)
        if not raw or len(raw) > 10 * 1024 * 1024:
            raise HTTPException(400, "Cover-Bild ist leer oder größer als 10 MB.")
        import httpx
        url = f"{base_url}/api/agency/v1/{source}/artists/{artist_id}/catalog/albums/{album_id}/cover"
        try:
            with httpx.Client(timeout=20.0, trust_env=False) as client:
                resp = client.post(
                    url,
                    headers={"Authorization": "Bearer " + key},
                    files={"cover": (cover.filename or "cover.webp", raw, cover.content_type or "image/webp")},
                )
            if resp.status_code >= 400:
                detail = resp.text[:300]
                try:
                    detail = resp.json().get("detail") or detail
                except Exception:
                    pass
                raise HTTPException(resp.status_code, detail)
            return JSONResponse(resp.json(), headers={"Cache-Control": "no-store"})
        except HTTPException:
            raise
        except Exception as err:
            platform_error(err, "SAL Music")

    @app.post("/agency/artists/{artist_id}/platform-content/music/{kind}/{item_id}")
    async def save_platform_music(artist_id: int, kind: str, item_id: int, request: Request,
                                  db=Depends(get_db), user=Depends(platform_manager)):
        check_platform_origin(request)
        if kind not in {"tracks", "albums"} or item_id < 1:
            raise HTTPException(404)
        try:
            payload = await request.json()
        except ValueError:
            raise HTTPException(400, "Ungültige Daten.")
        if not isinstance(payload, dict) or payload.get("artist_id") != linked_music_artist(db, artist_id):
            raise HTTPException(409, "Die Verknüpfung wurde geändert. Bitte die Liste neu laden.")
        return JSONResponse(music_catalog_request(artist_id, f"/{kind}/{item_id}", payload),
                            headers={"Cache-Control": "no-store"})

    @app.get("/agency/artists/{artist_id}/platform-content/video")
    def get_platform_videos(artist_id: int, user=Depends(platform_manager)):
        try:
            result = video_channel_request(f"/internal/agency/artists/{artist_id}/videos",
                                           actor_id=user.id, content_artist_id=artist_id)
        except (HTTPError, URLError, OSError, ValueError, KeyError, TypeError) as error:
            platform_error(error, "SAL Videos")
        return JSONResponse(result, headers={"Cache-Control": "no-store"})

    @app.get("/agency/artists/{artist_id}/platform-content/video/search")
    def search_platform_videos(artist_id: int, q: str = "", scope: str = "all", video_id: str = "",
                               user=Depends(platform_manager)):
        qs = urlencode({"q": q, "artist_id": artist_id, "scope": scope, "video_id": video_id})
        try:
            result = video_channel_request(f"/internal/agency/videos/search?{qs}",
                                           actor_id=user.id, content_artist_id=artist_id)
        except (HTTPError, URLError, OSError, ValueError, KeyError, TypeError) as error:
            platform_error(error, "SAL Videos")
        return JSONResponse(result, headers={"Cache-Control": "no-store"})

    @app.get("/agency/artists/{artist_id}/platform-content/video/thumb/{video_id}")
    def thumb_platform_video(artist_id: int, video_id: str, user=Depends(platform_manager)):
        if not re.fullmatch(r"[a-f0-9]{32}", video_id):
            raise HTTPException(404)
        req = OutboundRequest(f"http://sal-videos:8000/api/videos/{video_id}/thumbnail")
        try:
            with build_opener(ProxyHandler({}), NoRedirect()).open(req, timeout=6) as resp:
                ct = resp.headers.get("Content-Type", "image/jpeg")
                data = resp.read(2 * 1024 * 1024)
            return Response(data, media_type=ct, headers={"Cache-Control": "private, max-age=300"})
        except (HTTPError, URLError, OSError):
            raise HTTPException(404)

    @app.post("/agency/artists/{artist_id}/platform-content/video/podcasts")
    async def create_platform_podcast(artist_id: int, request: Request, user=Depends(platform_manager)):
        check_platform_origin(request)
        try:
            payload = await request.json()
        except ValueError:
            raise HTTPException(400, "Ungültige Daten.")
        if not isinstance(payload, dict) or not isinstance(payload.get("channel_id"), int) or not isinstance(payload.get("title"), str):
            raise HTTPException(422, "Ungültige Podcast-Daten.")
        fields = {
            "channel_id": payload["channel_id"],
            "title": payload.get("title", ""),
            "description": payload.get("description", ""),
            "visibility": payload.get("visibility", "private"),
        }
        try:
            result = video_channel_request(f"/internal/agency/artists/{artist_id}/podcasts", fields,
                                           actor_id=user.id, content_artist_id=artist_id)
        except (HTTPError, URLError, OSError, ValueError, KeyError, TypeError) as error:
            platform_error(error, "SAL Videos")
        return JSONResponse(result, headers={"Cache-Control": "no-store"})

    @app.post("/agency/artists/{artist_id}/platform-content/video/podcasts/{podcast_id}")
    async def save_platform_podcast(artist_id: int, podcast_id: int, request: Request, user=Depends(platform_manager)):
        check_platform_origin(request)
        try:
            payload = await request.json()
        except ValueError:
            raise HTTPException(400, "Ungültige Daten.")
        if not isinstance(payload, dict) or not isinstance(payload.get("channel_id"), int) or not isinstance(payload.get("title"), str):
            raise HTTPException(422, "Ungültige Podcast-Daten.")
        fields = {
            "channel_id": payload["channel_id"],
            "title": payload.get("title", ""),
            "description": payload.get("description", ""),
            "visibility": payload.get("visibility", "private"),
        }
        try:
            result = video_channel_request(f"/internal/agency/artists/{artist_id}/podcasts/{podcast_id}", fields,
                                           actor_id=user.id, content_artist_id=artist_id)
        except (HTTPError, URLError, OSError, ValueError, KeyError, TypeError) as error:
            platform_error(error, "SAL Videos")
        return JSONResponse(result, headers={"Cache-Control": "no-store"})

    @app.post("/agency/artists/{artist_id}/platform-content/video/playlists")
    async def create_platform_playlist(artist_id: int, request: Request, user=Depends(platform_manager)):
        check_platform_origin(request)
        try:
            payload = await request.json()
        except ValueError:
            raise HTTPException(400, "Ungültige Daten.")
        if not isinstance(payload, dict) or not isinstance(payload.get("channel_id"), int) or not isinstance(payload.get("title"), str):
            raise HTTPException(422, "Ungültige Playlist-Daten.")
        fields = {
            "channel_id": payload["channel_id"],
            "title": payload.get("title", ""),
            "description": payload.get("description", ""),
            "show_on_home": "1" if payload.get("show_on_home") else "0",
        }
        try:
            result = video_channel_request(f"/internal/agency/artists/{artist_id}/playlists", fields,
                                           actor_id=user.id, content_artist_id=artist_id)
        except (HTTPError, URLError, OSError, ValueError, KeyError, TypeError) as error:
            platform_error(error, "SAL Videos")
        return JSONResponse(result, headers={"Cache-Control": "no-store"})

    @app.post("/agency/artists/{artist_id}/platform-content/video/playlists/{playlist_id}")
    async def save_platform_playlist(artist_id: int, playlist_id: int, request: Request, user=Depends(platform_manager)):
        check_platform_origin(request)
        try:
            payload = await request.json()
        except ValueError:
            raise HTTPException(400, "Ungültige Daten.")
        if not isinstance(payload, dict) or not isinstance(payload.get("channel_id"), int) or not isinstance(payload.get("title"), str):
            raise HTTPException(422, "Ungültige Playlist-Daten.")
        fields = {
            "channel_id": payload["channel_id"],
            "title": payload.get("title", ""),
            "description": payload.get("description", ""),
            "show_on_home": "1" if payload.get("show_on_home") else "0",
        }
        try:
            result = video_channel_request(f"/internal/agency/artists/{artist_id}/playlists/{playlist_id}", fields,
                                           actor_id=user.id, content_artist_id=artist_id)
        except (HTTPError, URLError, OSError, ValueError, KeyError, TypeError) as error:
            platform_error(error, "SAL Videos")
        return JSONResponse(result, headers={"Cache-Control": "no-store"})

    @app.get("/agency/artists/{artist_id}/platform-content/video/{video_id}")
    def get_platform_video(artist_id: int, video_id: str, user=Depends(platform_manager)):
        if not re.fullmatch(r"[a-f0-9]{32}", video_id):
            raise HTTPException(404)
        try:
            result = video_channel_request(f"/internal/agency/artists/{artist_id}/videos/{video_id}",
                                           actor_id=user.id, content_artist_id=artist_id)
        except (HTTPError, URLError, OSError, ValueError, KeyError, TypeError) as error:
            platform_error(error, "SAL Videos")
        return JSONResponse(result, headers={"Cache-Control": "no-store"})

    @app.post("/agency/artists/{artist_id}/platform-content/video/{video_id}")
    async def save_platform_video(artist_id: int, video_id: str, request: Request, user=Depends(platform_manager)):
        check_platform_origin(request)
        if not re.fullmatch(r"[a-f0-9]{32}", video_id):
            raise HTTPException(404)
        try:
            payload = await request.json()
        except ValueError:
            raise HTTPException(400, "Ungültige Daten.")
        if not isinstance(payload, dict) or not isinstance(payload.get("channel_id"), int) or any(
                not isinstance(payload.get(field), str) for field in ("title", "description", "visibility")):
            raise HTTPException(422, "Ungültige Videoeinstellungen.")
        try:
            result = video_channel_request(f"/internal/agency/artists/{artist_id}/videos/{video_id}", payload,
                                           actor_id=user.id, content_artist_id=artist_id)
        except (HTTPError, URLError, OSError, ValueError, KeyError, TypeError) as error:
            platform_error(error, "SAL Videos")
        return JSONResponse(result, headers={"Cache-Control": "no-store"})

    def section_sidebar(db, user, tab, selected):
        sections, label = (ARTIST_SECTIONS, "Künstlerverwaltung") if tab == "artists" else (NEWS_SECTIONS, "Beitragsverwaltung")
        editable = user.role in {"admin", "edit"}
        entries = [(section, name, f"/agency/{tab}?section={section}")
                   for section, name in sections.items() if section == "list" or editable]
        if tab == "artists":
            for key, name in ARTIST_MANAGEMENT_SECTIONS.items():
                if key in {"link-lists", "releases", "website-news"} and not artist_websites.news_controls(db, user):
                    continue
                entries.append((key, name, f"/agency/artists?section={key}"))
        if tab == "news" and artist_websites.news_controls(db, user):
            entries.append(("website-news", "Website-News verwalten", "/agency/website-news"))
        links = []
        picker = ""
        if tab == "artists":
            candidates = (db.query(Artist, ArtistProfile, ArtistContent)
                          .outerjoin(ArtistProfile, Artist.id == ArtistProfile.artist_id)
                          .outerjoin(ArtistContent, Artist.id == ArtistContent.artist_id)
                          .order_by(Artist.name, Artist.id))
            options = []
            for artist, profile, content in candidates:
                if not artist_websites.can_manage(db, user, artist.id):
                    continue
                image_url = (f"/agency/artists/{artist.id}/image" if content and content.image_kind else
                             (profile.photo_url if profile else ""))
                if image_url:
                    logo = " is-logo" if content and content.image_kind == "logo" else ""
                    photo = f'<img class="agency-artist-photo{logo}" alt="" src="{e(image_url)}">'
                else:
                    initials = "".join(part[0] for part in artist.name.split()[:2]).upper()
                    photo = f'<span class="agency-artist-photo" aria-hidden="true">{e(initials)}</span>'
                options.append(f'<a href="/agency/artists/{artist.id}/website">{photo}<span>{e(artist.name)}</span></a>')
            if options:
                picker = ('<details><summary class="artist-picker-summary">Künstler auswählen</summary>'
                          f'<div class="artist-picker-options">{"".join(options)}</div></details>')
        for section, name, url in entries:
            current = ' class="active" aria-current="page"' if selected == section else ""
            if tab == "artists" and section == "link-lists":
                links.append('<hr class="artist-nav-separator">')
            links.append(f'<a href="{e(url)}"{current}>{e(name)}</a>')
        return (f'<nav class="admin-subnav" aria-label="{label}">'
                f'<div class="admin-menu-title">{label}</div>{picker}{"".join(links)}</nav>')

    def artist_photo(artist, profile, content, portrait=False):
        image_url = f"/agency/artists/{artist.id}/image" if content and content.image_kind else (
            profile.photo_url if profile else ""
        )
        if image_url:
            classes = "agency-artist-photo"
            if content and content.image_kind == "logo":
                classes += " is-logo"
            if portrait:
                classes += " agency-artist-portrait"
            return f'<img class="{classes}" alt="" loading="lazy" src="{e(image_url)}">'
        initials = "".join(part[0] for part in artist.name.split()[:2]).upper()
        return f'<span class="agency-artist-photo" aria-hidden="true">{e(initials)}</span>'

    def artist_tiles(db, sidebar=False):
        artists = (db.query(Artist, ArtistProfile, ArtistContent)
                   .outerjoin(ArtistProfile, Artist.id == ArtistProfile.artist_id)
                   .outerjoin(ArtistContent, Artist.id == ArtistContent.artist_id)
                   .order_by(Artist.id.desc()))
        if sidebar:
            artists = artists.limit(12)
        tiles = []
        for artist, profile, content in artists:
            photo = artist_photo(artist, profile, content)
            genre = f"<small>{e(profile.genre)}</small>" if profile and profile.genre else ""
            preview = (f'<p class="agency-artist-preview">{e(content.preview)}</p>'
                       if not sidebar and content and content.preview else "")
            tiles.append(f'<a class="agency-artist-tile" href="/agency/artists?section=profile&amp;artist_id={artist.id}" '
                         f'aria-haspopup="dialog" data-artist-profile="/agency/artists/{artist.id}/popup">'
                         f'{photo}<div><strong>{e(artist.name)}</strong>{genre}{preview}</div></a>')
        return "".join(tiles)

    def artist_sidebar(db):
        tiles = artist_tiles(db, sidebar=True)
        content = tiles or '<small style="color:#64748b">Hier erscheinen die Künstlerprofile der SAL Agency.</small>'
        return (f'{EMBEDDED_STYLE}<div class="left-header"><span>Unsere Künstler</span></div>'
                f'<div class="agency-artist-sidebar">{content}'
                '<a href="/agency/artists">Alle Künstler ansehen</a></div>' + ARTIST_DIALOG)

    def metadata_fields(defaults=None):
        defaults = defaults or {}
        groups = []
        for group, label in (("seo", "Suchmaschinen (SEO)"), ("social", "Social-Media-Vorschau")):
            fields = "".join(
                field(f"{group}_{key}", field_label, defaults.get(f"{group}_{key}", ""),
                      kind="url" if key.endswith("_url") else "text")
                for key, field_label, _ in POST_METADATA[group]
            )
            groups.append(f"<details><summary>{label}</summary>{fields}</details>")
        return "".join(groups)

    def read_metadata(data):
        metadata = {}
        for group, fields in POST_METADATA.items():
            values = {}
            for key, label, limit in fields:
                value = str(data.get(f"{group}_{key}", "")).strip()
                if len(value) > limit:
                    raise HTTPException(422, f"{label} darf höchstens {limit} Zeichen enthalten.")
                if value:
                    values[key] = web_url(value) if key.endswith("_url") else value
            if values:
                metadata[group] = values
        return metadata

    @app.get("/agency/login")
    def agency_login():
        return RedirectResponse("/", status_code=303)

    @app.get("/agency")
    def agency_home(request: Request, db=Depends(get_db)):
        user = current_user(request, db)
        rights = getattr(user, "agency_rights", None)
        if rights is not None and "news" not in rights["apps"]:
            target = next((path for path in ("home", "internal-news", "artists", "cameras", "sal-videos", "sal-music", "sal-social", "sal-mail", "front-pages")
                           if path in rights["apps"]), None)
            return RedirectResponse(f"/agency/{target}" if target else "/?tab=settings", status_code=303)
        return saved("news")

    def public_site_values(db):
        return db.get(PublicSiteSettings, 1) or PublicSiteSettings(
            headline="Musik. Menschen. Neue M\u00f6glichkeiten.",
            intro="SAL Agency und SAL Record verbinden K\u00fcnstler, Ideen und Musik unter einem Dach.",
            agency_text="Die Agentur f\u00fcr K\u00fcnstler und ihre Projekte. Entdecke Neuigkeiten und Einblicke aus unserem Umfeld.",
            record_text="Ein Zuhause f\u00fcr Musik und kreative Ver\u00f6ffentlichungen – gemeinsam mit SAL Agency.",
            footer_tool="SAL Agency Portal")

    @app.get("/sal-agency/logo/{brand}", include_in_schema=False)
    def public_site_logo(brand: str):
        if brand not in {"agency", "record"}:
            raise HTTPException(404)
        return FileResponse(Path(__file__).parent.parent / "static" / f"sal-{brand}.png", media_type="image/png")

    @app.get("/agency/admin/website")
    def manage_public_site(notice: str = "", db=Depends(get_db), user=Depends(admin)):
        site = public_site_values(db)
        body = ('<p><a href="/sal-agency" target="_blank" rel="noopener">Website ansehen</a></p>'
                + form("admin/website", field("headline", "Haupttitel", site.headline, required=True)
                       + area("intro", "Einleitung", site.intro, required=True)
                       + area("agency_text", "SAL Agency", site.agency_text, required=True)
                       + area("record_text", "SAL Record", site.record_text, required=True)
                       + field("footer_tool", "Name des Tools im Footer", site.footer_tool, required=True),
                       "Website speichern"))
        return portal_page(db, user, "admin", "Website verwalten", body, notice)

    @app.post("/agency/admin/website")
    def save_public_site(headline: str = Form(..., max_length=160), intro: str = Form(..., max_length=4000),
                         agency_text: str = Form(..., max_length=4000), record_text: str = Form(..., max_length=4000),
                         footer_tool: str = Form(..., max_length=160), db=Depends(get_db), user=Depends(admin)):
        values = [headline.strip(), intro.strip(), agency_text.strip(), record_text.strip(), footer_tool.strip()]
        if not all(values):
            raise HTTPException(422, "Bitte alle Felder ausf\u00fcllen.")
        site = db.get(PublicSiteSettings, 1) or PublicSiteSettings(id=1)
        site.headline, site.intro, site.agency_text, site.record_text, site.footer_tool = values
        db.add(site)
        db.commit()
        return RedirectResponse("/agency/admin/website?notice=Gespeichert", status_code=303)

    @app.get("/sal-agency", response_class=HTMLResponse)
    def public_home(db=Depends(get_db)):
        site = public_site_values(db)
        featured = []
        try:
            featured = db.execute(text("""
                SELECT p.title, p.excerpt, p.slug, f.page
                FROM agency_website_news_posts p
                JOIN agency_website_news_front_pages f ON f.post_id = p.id
                WHERE p.published = TRUE AND p.show_on_home = TRUE
                ORDER BY p.priority DESC, p.published_at DESC, p.id DESC
                LIMIT 6
            """)).all()
        except Exception:
            featured = []
        featured_cards = "".join(
            f'<article class="card"><div class="eyebrow">{"SAL Record" if row.page == "record" else "SAL Agency"}</div>'
            f'<h2>{e(row.title)}</h2><p>{e(row.excerpt or "Aktuelle Neuigkeit aus dem Netzwerk.")}</p>'
            f'<a class="button secondary" href="/{"sal-record" if row.page == "record" else "sal-agency"}/news/{e(row.slug)}">Beitrag lesen</a></article>'
            for row in featured
        )
        featured_section = (f'<section class="lower"><div class="eyebrow">Aktuell</div><h2>Hinweise aus dem Netzwerk</h2><div class="grid">{featured_cards}</div></section>' if featured_cards else "")
        page_html = """<!doctype html><html lang="de"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>SAL Agency & SAL Record</title>
<meta name="description" content="SAL Agency und SAL Record · Teil der SAL Unternehmensgruppe.">
<style>*{box-sizing:border-box}body{margin:0;background:#090e1d;color:#f5f7ff;font:16px/1.6 system-ui,sans-serif}a{color:inherit}header,main,footer{max-width:1160px;margin:auto;padding:24px}header{display:flex;justify-content:space-between;align-items:center;gap:20px}nav{display:flex;gap:22px;flex-wrap:wrap}nav a{text-decoration:none}.brand{font-weight:800;letter-spacing:.08em}.hero{padding:100px 0 75px;max-width:850px}.eyebrow{color:#8caaff;letter-spacing:.14em;text-transform:uppercase;font-size:.8rem;font-weight:700}h1{font-size:clamp(2.8rem,7vw,6rem);line-height:1.03;letter-spacing:-.05em;margin:20px 0}h2{font-size:2rem;margin:0 0 12px}.lead{color:#bec9e1;font-size:1.2rem;max-width:680px}.button{display:inline-block;background:#6f8dff;color:#08112d;padding:13px 21px;border-radius:8px;text-decoration:none;font-weight:750;margin:14px 12px 0 0}.secondary{background:#1d2943;color:#fff}.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,300px),1fr));gap:20px}.card{padding:30px;border:1px solid #293753;border-radius:16px;background:#111a2e}.card p{color:#c3cde0}.lower{padding:75px 0}footer{border-top:1px solid #293753;color:#aebbd4}footer a{margin-left:16px}.card-logo{width:88px;height:88px;object-fit:contain;float:right;margin:0 0 12px 15px}@media(max-width:600px){header{align-items:flex-start;flex-direction:column}.hero{padding:65px 0 50px}}</style></head>
<body><header><a class="brand" href="/sal-agency">SAL AGENCY / SAL RECORD</a><nav aria-label="Hauptnavigation"><a href="#bereiche">Bereiche</a><a href="/news">News</a><a href="/agency/login">Künstler-Login</a></nav></header>
<main><section class="hero"><div class="eyebrow">Teil der SAL Unternehmensgruppe</div><h1>Musik. Menschen.<br>Neue Möglichkeiten.</h1><p class="lead">SAL Agency und SAL Record verbinden Künstler, Ideen und Musik unter einem Dach.</p><a class="button" href="/news">Aktuelle News</a><a class="button secondary" href="/agency/login">Zum Künstler-Login</a></section>
<section id="bereiche" class="grid"><article class="card"><img class="card-logo" src="/sal-agency/logo/agency" alt="SAL Agency Logo"><div class="eyebrow">SAL Agency</div><h2>Raum für Künstler</h2><p>Die Agentur für Künstler und ihre Projekte. Entdecke Neuigkeiten und Einblicke aus unserem Umfeld.</p></article><article class="card"><img class="card-logo" src="/sal-agency/logo/record" alt="SAL Record Logo"><div class="eyebrow">SAL Record</div><h2>Musik im Mittelpunkt</h2><p>Ein Zuhause für Musik und kreative Veröffentlichungen · gemeinsam mit SAL Agency.</p></article></section>
<section class="lower"><div class="eyebrow">Aus unserem Netzwerk</div><h2>Neuigkeiten entdecken</h2><p>Aktuelle Beiträge von SAL Agency und SAL Record.</p><a class="button secondary" href="/sal-agency/news">SAL Agency News</a><a class="button secondary" href="/sal-record/news">SAL Record News</a></section>__FEATURED_NEWS__</main>
<footer>SAL Agency & SAL Record · SAL Unternehmensgruppe <a href="https://example.local/impressum/">Impressum</a></footer></body></html>"""
        replacements = {
            "Musik. Menschen.<br>Neue M\u00f6glichkeiten.": site.headline,
            "SAL Agency und SAL Record verbinden K\u00fcnstler, Ideen und Musik unter einem Dach.": site.intro,
            "Die Agentur f\u00fcr K\u00fcnstler und ihre Projekte. Entdecke Neuigkeiten und Einblicke aus unserem Umfeld.": site.agency_text,
            "Ein Zuhause f\u00fcr Musik und kreative Ver\u00f6ffentlichungen · gemeinsam mit SAL Agency.": site.record_text,
            "SAL Agency & SAL Record · SAL Unternehmensgruppe": "SAL Agency & SAL Record · SAL Unternehmensgruppe | " + site.footer_tool,
        }
        for original, value in replacements.items():
            page_html = page_html.replace(original, e(value))
        page_html = page_html.replace("__FEATURED_NEWS__", featured_section)
        return HTMLResponse(page_html, headers={"X-Content-Type-Options": "nosniff", "Referrer-Policy": "same-origin"})

    @app.get("/agency/home")
    def dashboard(db=Depends(get_db), user=Depends(account)):
        body = ('<p>Willkommen bei SAL Agency und SAL Record.</p>'
                '<p><a href="/agency/internal-news">Interne News</a> · '
                '<a href="/agency/artists">Künstler</a> · '
                '<a href="/sal-agency" target="_blank" rel="noopener">Öffentliche Website</a></p>')
        return portal_page(db, user, "home", "Startseite", body, "")

    def post_editor(db, artist_id, configured, managed, publish_profile):
        artist = item(db, Artist, artist_id) if artist_id is not None else None
        profile = db.get(ArtistProfile, artist.id) if artist else None
        account_selector = ""
        if managed:
            options = ['<option value="">SAL Agency · Webhook-Anschlüsse</option>']
            for profile_id, (label, _) in managed.items():
                selected = " selected" if profile_id == publish_profile else ""
                options.append(f'<option value="{profile_id}"{selected}>{e(label)}</option>')
            artist_field = f'<input type="hidden" name="artist_id" value="{artist_id}">' if artist_id is not None else ""
            account_selector = (
                '<form method="get" action="/agency/news"><input type="hidden" name="section" value="create">'
                f'{artist_field}<label>Veröffentlichungskonto<select name="publish_profile">'
                f'{"".join(options)}</select></label><button>Kanäle für dieses Konto anzeigen</button></form>'
            )
        post_fields = field("title", "Titel", artist.name if artist else "", required=True)
        post_fields += area("body", "Beitragstext", required=True)
        post_fields += field("keywords", "Suchbegriffe und Hashtags")
        post_fields += field("link", "Ziel-Link", profile.website if profile else "", kind="url")
        post_fields += field("media", "Öffentliche Bild- oder Video-URL", profile.photo_url if profile else "", kind="url")
        post_fields += metadata_fields({
            "social_title": artist.name if artist else "",
            "social_image_url": profile.photo_url if profile else "",
        })
        if publish_profile is not None:
            account_name, configured = managed[publish_profile]
            post_fields = (f'<p><strong>Veröffentlichung über {e(account_name)}</strong></p>'
                           f'<input type="hidden" name="publish_profile" value="{publish_profile}">{post_fields}')
        options = []
        for key, label in CHANNELS.items():
            if publish_profile is not None and key not in configured:
                continue
            hint = "" if key in configured else " · Anschluss fehlt"
            options.append(
                f'<div><label class="check"><input type="checkbox" name="channels" value="{key}">'
                f'{e(label + hint)}</label><details><summary>Textvariante bearbeiten</summary>'
                + area(f"caption_{key}", f"Text für {label}") + '</details></div>'
            )
        return account_selector + form("news", post_fields + '<fieldset><legend>Veröffentlichungskanäle</legend>'
                    + '<div class="agency-channel-list">' + "".join(options) + '</div></fieldset>', "Entwurf speichern")

    @app.get("/agency/news")
    def agency_news(notice: str = "", section: str = "list", artist_id: int | None = None, publish_profile: str = "",
                    db=Depends(get_db), user=Depends(account)):
        editable = user.role in {"admin", "edit"}
        if section not in NEWS_SECTIONS:
            raise HTTPException(404)
        if section != "list" and not editable:
            raise HTTPException(403)
        configured = {connection.channel for connection in db.query(Connection)}
        managed = social.publish_profiles(db)
        if section == "create":
            selected_profile = next((key for key in managed if str(key) == publish_profile), None)
            if publish_profile and selected_profile is None:
                raise HTTPException(422, "Das gewählte Veröffentlichungskonto ist nicht verfügbar.")
            return portal_page(db, user, "news", NEWS_SECTIONS[section],
                               post_editor(db, artist_id, configured, managed, selected_profile), notice, section=section)
        posts = db.query(Post).order_by(Post.id.desc()).limit(100).all()
        deliveries = {}
        metadata_by_post = {}
        profiles_by_post = {}
        if posts:
            post_ids = [post.id for post in posts]
            for delivery in db.query(Delivery).filter(Delivery.post_id.in_(post_ids)):
                deliveries.setdefault(delivery.post_id, []).append(delivery)
            metadata_by_post = {row.post_id: row.values for row in db.query(PostMetadata)
                                .filter(PostMetadata.post_id.in_(post_ids))}
            profiles_by_post = {row.post_id: row.profile_id for row in db.query(PostPublishProfile)
                                .filter(PostPublishProfile.post_id.in_(post_ids))}
        cards = []
        for post in posts:
            rows = []
            sendable = 0
            profile_id = profiles_by_post.get(post.id)
            target_label, target_channels = (
                managed.get(profile_id, ("Verknüpftes Konto nicht verfügbar", set()))
                if profile_id is not None else ("SAL Agency · Webhook-Anschlüsse", configured)
            )
            for delivery in deliveries.get(post.id, []):
                control = ""
                if section == "publish" and delivery.state in {"draft", "rejected"}:
                    control = form(f"news/{post.id}/{delivery.channel}/caption",
                                   area("caption", "Kanaltext", delivery.caption, True), "Kanaltext speichern")
                    if delivery.channel in target_channels:
                        sendable += 1
                        control += form(f"news/{post.id}/{delivery.channel}/publish", "", "Jetzt senden")
                rows.append(
                    f'<details><summary>{e(CHANNELS[delivery.channel])} · {e(STATUS[delivery.state])}</summary>'
                    f'<p>{e(delivery.caption)}</p>{control}</details>'
                )
            send_all = form(f"news/{post.id}/publish", "", "Ausgewählte Kanäle senden") if sendable > 1 else ""
            metadata = metadata_by_post.get(post.id, {})
            metadata_rows = "".join(
                f"<dt>{e(label)}</dt><dd>{e(metadata[group][key])}</dd>"
                for group, fields in POST_METADATA.items() for key, label, _ in fields
                if key in metadata.get(group, {})
            )
            preview = f"<details><summary>SEO- und Social-Media-Metadaten</summary><dl>{metadata_rows}</dl></details>" if metadata_rows else ""
            cards.append(f'<article class="card"><h2>{e(post.title)}</h2><small>{e(post.author)}</small>'
                         f'<p>Veröffentlichung über {e(target_label)}</p>'
                         f'<p>{e(post.body)}</p>{preview}{send_all}{"".join(rows)}</article>')
        listing = "".join(cards) or "<p>Es sind noch keine Beiträge vorhanden.</p>"
        return portal_page(db, user, "news", NEWS_SECTIONS[section], listing, notice, section=section)

    @app.post("/agency/news")
    async def create_post(request: Request, db=Depends(get_db), user=Depends(editor)):
        data = await request.form()
        title = str(data.get("title", "")).strip()
        body = str(data.get("body", "")).strip()
        keywords = str(data.get("keywords", "")).strip()
        link = str(data.get("link", ""))
        media = str(data.get("media", ""))
        if not title or not body or len(title) > 160 or len(body) > 15000 or len(keywords) > 400:
            raise HTTPException(422, "Titel, Text oder Suchbegriffe sind ungültig.")
        if len(link) > 2048 or len(media) > 2048:
            raise HTTPException(422, "Die URL ist zu lang.")
        link = web_url(link) if link.strip() else ""
        media = web_url(media) if media.strip() else ""
        selected = list(dict.fromkeys(data.getlist("channels")))
        if not selected or any(channel not in CHANNELS for channel in selected):
            raise HTTPException(422, "Mindestens einen gültigen Kanal auswählen.")
        selected_profile = None
        raw_profile = data.get("publish_profile", "")
        if raw_profile:
            managed = social.publish_profiles(db)
            selected_profile = next((key for key in managed if str(key) == raw_profile), None)
            if selected_profile is None or not set(selected).issubset(managed[selected_profile][1]):
                raise HTTPException(422, "Auf diesem Konto sind die gewählten Kanäle nicht verbunden.")
        metadata = read_metadata(data)
        post = Post(author=user.username, title=title, body=body, keywords=keywords, link=link, media=media)
        db.add(post)
        db.flush()
        if selected_profile is not None:
            db.add(PostPublishProfile(post_id=post.id, profile_id=selected_profile))
        if metadata:
            db.add(PostMetadata(post_id=post.id, values=metadata))
        for channel in selected:
            caption = str(data.get(f"caption_{channel}", "")).strip()
            if len(caption) > 15000:
                raise HTTPException(422, "Der Kanaltext ist zu lang.")
            if not caption:
                caption = "\n\n".join(part for part in (body, keywords, link) if part)
            db.add(Delivery(post_id=post.id, channel=channel, caption=caption,
                            state="draft", revision=secrets.token_hex(24)))
        db.commit()
        return saved("news", "Entwurf gespeichert.", section="publish")

    @app.post("/agency/news/{post_id}/{channel}/caption")
    def save_caption(post_id: int, channel: str, caption: str = Form(min_length=1, max_length=15000),
                     db=Depends(get_db), user=Depends(editor)):
        if not caption.strip():
            raise HTTPException(422, "Der Kanaltext fehlt.")
        updated = db.query(Delivery).filter_by(post_id=post_id, channel=channel).filter(
            Delivery.state.in_(("draft", "rejected"))
        ).update({Delivery.caption: caption.strip(), Delivery.state: "draft", Delivery.revision: secrets.token_hex(24)})
        if not updated:
            raise HTTPException(409, "Dieser Versand kann gerade nicht geändert werden.")
        db.commit()
        return saved("news", "Kanaltext gespeichert.", section="publish")

    def send_delivery(db, post_id, channel):
        post = item(db, Post, post_id)
        delivery = item(db, Delivery, (post_id, channel))
        target = db.get(PostPublishProfile, post_id)
        profile_id = target.profile_id if target else None
        connection = db.get(Connection, channel) if profile_id is None else None
        if profile_id is not None:
            profile = social.publish_profiles(db).get(profile_id)
            if profile is None or channel not in profile[1]:
                return f"{CHANNELS[channel]} · Veröffentlichungskonto oder Kanal nicht verbunden"
        elif connection is None:
            return f"{CHANNELS[channel]} · Anschluss fehlt"
        claimed = db.query(Delivery).filter_by(post_id=post_id, channel=channel).filter(
            Delivery.state.in_(("draft", "rejected"))
        ).update({Delivery.state: "sending"})
        if not claimed:
            db.rollback()
            return f"{CHANNELS[channel]} · bereits bearbeitet"
        db.refresh(delivery)
        payload = {"channel": channel, "title": post.title, "caption": delivery.caption,
                   "keywords": post.keywords, "link": post.link, "media_url": post.media}
        metadata = db.get(PostMetadata, post_id)
        if metadata:
            payload.update(metadata.values)
        key = delivery.revision
        if connection is not None:
            url, token = connection.publish_url, connection.token
        db.commit()
        if profile_id is not None:
            delivery.state, detail = social.publish(db, profile_id, payload, key)
        else:
            code = call_channel(url, token, payload, key)
            delivery.state = "sent" if 200 <= code < 300 else (
                "rejected" if code in {400, 401, 403, 404, 405, 415, 422, 429} else "unknown"
            )
            detail = f"HTTP {code}" if code else ""
        db.commit()
        return f"{CHANNELS[channel]} · {STATUS[delivery.state]}" + (f" ({detail})" if detail else "")

    @app.post("/agency/news/{post_id}/{channel}/publish")
    def publish(post_id: int, channel: str, db=Depends(get_db), user=Depends(editor)):
        return saved("news", send_delivery(db, post_id, channel), section="publish")

    @app.post("/agency/news/{post_id}/publish")
    def publish_selected(post_id: int, db=Depends(get_db), user=Depends(editor)):
        item(db, Post, post_id)
        channels = [row.channel for row in db.query(Delivery).filter_by(post_id=post_id)
                    .filter(Delivery.state.in_(("draft", "rejected")))]
        return saved("news", "\n".join(send_delivery(db, post_id, channel) for channel in channels), section="publish")

    def artist_fields(artist=None, profile=None, content=None):
        links = content.links if content else {}
        platforms = links.get("platforms", {})
        platform_fields = "".join(
            field(f"artist_link_{key}", label, platforms.get(key, ""), kind="url")
            for key, (label, _, _) in ARTIST_LINKS.items()
        )
        additional = "\n".join(f"{name} | {url}" for name, url in links.get("additional", []))
        logo = bool(content and content.image_kind == "logo")
        fields = (
            field("name", "Künstlername", artist.name if artist else "", required=True)
            + field("genre", "Genre", profile.genre if profile else "")
            + area("preview", "Kurzer Vorschautext (bis 280 Zeichen)", content.preview if content else "")
            + area("about", "Über mich", content.about if content else "")
            + '<label>Profilbild oder Logo hochladen (JPG, PNG, WebP · max. 8 MiB)'
              '<input type="file" name="image" accept=".jpg,.jpeg,.png,.webp" data-cloud-reference="cloud_image_id"></label>'
            + '<p>Das ausgewählte Bild ist auf veröffentlichten Künstlerseiten öffentlich sichtbar.</p>'
            + '<label>Darstellung<select name="image_kind">'
              f'<option value="photo" {"selected" if not logo else ""}>Profilbild</option>'
              f'<option value="logo" {"selected" if logo else ""}>Logo</option></select></label>'
        )
        if content and content.image_kind:
            fields += '<label class="check"><input type="checkbox" name="remove_image" value="true"> Hochgeladenes Bild entfernen</label>'
        return fields + (
            field("photo_url", "Profilbild-URL (optional)", profile.photo_url if profile else "", kind="url")
            + field("website", "Website", profile.website if profile else "", kind="url")
            + '<details><summary>Social Media und Musikprofile</summary><div class="agency-artist-link-fields">'
            + platform_fields + '</div>'
            + area("additional_links", "Weitere Links (je Zeile Name | https://…)", additional)
            + '</details>'
            + field("contact", "Kontakt", artist.contact if artist else "")
            + area("notes", "Notizen", artist.notes if artist else "")
        )

    def artist_link_markup(profile, content):
        links = content.links if content else {}
        entries = []
        if profile and profile.website:
            entries.append(("Website", "↗", "#1d4ed8", profile.website))
        for key, url in links.get("platforms", {}).items():
            if key in ARTIST_LINKS:
                label, icon, color = ARTIST_LINKS[key]
                entries.append((label, icon, color, url))
        entries.extend((name, "↗", "#475569", url) for name, url in links.get("additional", []))
        if not entries:
            return ""
        items = "".join(
            f'<li><a href="{e(url)}" target="_blank" rel="noopener noreferrer">'
            f'<span class="agency-artist-link-icon" aria-hidden="true" style="--artist-link-color:{color}">{e(icon)}</span>'
            f'{e(label)}</a></li>' for label, icon, color, url in entries
        )
        return f'<h2>Profile und Website</h2><ul class="agency-artist-links">{items}</ul>'

    async def read_artist_links(request: Request):
        form_data = await request.form()
        platforms = {}
        for key in ARTIST_LINKS:
            value = str(form_data.get(f"artist_link_{key}", "")).strip()
            if len(value) > 2048:
                raise HTTPException(422, "Eine Profil-URL ist zu lang.")
            if value:
                platforms[key] = web_url(value)
        additional = []
        raw = str(form_data.get("additional_links", ""))
        if len(raw) > 26_000:
            raise HTTPException(422, "Die zusätzlichen Links sind zu lang.")
        for line in raw.splitlines():
            if not line.strip():
                continue
            label, separator, url = line.partition("|")
            label, url = label.strip(), url.strip()
            if not separator or not 0 < len(label) <= 60 or len(url) > 2048 or len(additional) >= 12:
                raise HTTPException(422, "Bis zu zwölf zusätzliche Links im Format Name | https://… eingeben.")
            additional.append([label, web_url(url)])
        return {"platforms": platforms, "additional": additional}

    def render_artist_profile(db, artist, user, *, quick_links=True):
        profile = db.get(ArtistProfile, artist.id)
        content = db.get(ArtistContent, artist.id)
        body = artist_photo(artist, profile, content, portrait=True)
        if profile and profile.genre:
            body += f"<p>{e(profile.genre)}</p>"
        if content and content.preview:
            body += f"<p>{e(content.preview)}</p>"
        if content and content.about:
            body += f"<h2>Über mich</h2><p>{e(content.about)}</p>"
        body += artist_link_markup(profile, content)
        if artist.contact:
            body += f"<p>{e(artist.contact)}</p>"
        if artist.notes:
            body += f"<p>{e(artist.notes)}</p>"
        editable = artist_websites.can_manage(db, user, artist.id)
        body += artist_link_lists.controls(db, artist.id, editable=editable)
        if user.role == "admin":
            sync = db.get(ArtistMusicSync, artist.id)
            label = "Mit SAL Music synchronisieren" if sync and sync.music_artist_id else "Zu SAL Music exportieren"
            status = f'<p>SAL Music: {e(sync.last_error if sync.status == "error" else sync.status)}</p>' if sync else ''
            body += status + f'<form method="post" action="/agency/artists/{artist.id}/music-export"><button type="submit">{label}</button></form>'
        if quick_links and artist_websites.can_manage(db, user, artist.id):
            body += f'<p><a class="btn" href="/agency/artists/{artist.id}/website">Künstlerverwaltung öffnen</a></p>'
        return body

    @app.get("/agency/artists/{artist_id}/popup")
    def artist_popup(artist_id: int, db=Depends(get_db), user=Depends(account)):
        artist = item(db, Artist, artist_id)
        return JSONResponse({"title": artist.name, "html": render_artist_profile(db, artist, user)},
                            headers={"Cache-Control": "private, no-store"})

    @app.get("/agency/artists")
    def artists(notice: str = "", section: str = "list", artist_id: int | None = None,
                db=Depends(get_db), user=Depends(account)):
        if install_artist_website is None:
            target = (os.getenv("SAL_ARTIST_PUBLIC_URL") or "/SALArtist").rstrip("/")
            return RedirectResponse(target, status_code=303)
        editable = user.role in {"admin", "edit"}
        if section not in {*ARTIST_SECTIONS, *ARTIST_MANAGEMENT_SECTIONS, "profile", "edit-profile", "social"}:
            raise HTTPException(404)
        if section in {"create", "promote"} and not editable:
            raise HTTPException(403)
        title = ARTIST_SECTIONS.get(section, ARTIST_MANAGEMENT_SECTIONS.get(section, ""))
        if section in ARTIST_MANAGEMENT_SECTIONS:
            choices = []
            for artist in db.query(Artist).order_by(Artist.name, Artist.id):
                if section in {"website", "link-lists"} and not artist_websites.can_manage(db, user, artist.id):
                    continue
                if section in {"releases", "website-news"} and not artist_websites.news_controls(db, user, artist.id):
                    continue
                urls = {
                    "link-lists": f"/agency/artists/{artist.id}/link-lists",
                    "website": f"/agency/artists/{artist.id}/website",
                    "releases": f"/agency/artists/{artist.id}/releases",
                    "website-news": f"/agency/website-news?artist_id={artist.id}",
                }
                choices.append(f'<a class="btn btn-secondary" href="{e(urls[section])}">{e(artist.name)}</a>')
            body = ('<p>Bitte einen Künstler auswählen:</p><div class="agency-section-menu">' + ''.join(choices) + '</div>'
                    if choices else '<p>Keine verfügbaren Künstler vorhanden.</p>')
        elif section in {"edit-profile", "social"}:
            if artist_id is None or (section == "social" and user.role != "admin"):
                raise HTTPException(403)
            artist = item(db, Artist, artist_id)
            if not artist_websites.can_manage(db, user, artist.id):
                raise HTTPException(403)
            if section == "social":
                body = social.artist_controls(db, artist.id)
                title = "Social-Media-Konten"
            else:
                body = form(f"artists?artist_id={artist.id}", artist_fields(artist, db.get(ArtistProfile, artist.id), db.get(ArtistContent, artist.id)), "Speichern", 'enctype="multipart/form-data"')
                title = "Profil bearbeiten"
            return artist_websites.workspace(db, user, artist.id, section, title, body, notice)
        elif section == "create":
            fields = artist_fields()
            if user.role == 'admin':
                fields += '<label class="check"><input type="checkbox" name="create_video_channel" value="1"> SAL-Videos-Channel automatisch erstellen</label>'
            body = form("artists", fields, "Künstler speichern", 'enctype="multipart/form-data"')
        elif section == "promote":
            options = "".join(f'<option value="{artist.id}">{e(artist.name)}</option>'
                              for artist in db.query(Artist).order_by(Artist.name, Artist.id))
            body = ('<form method="get" action="/agency/news"><input type="hidden" name="section" value="create">'
                    '<label>Künstler auswählen<select name="artist_id" required>'
                    f'{options}</select></label><button>Werbebeitrag vorbereiten</button></form>') if options else (
                    '<p>Lege zuerst ein <a href="/agency/artists?section=create">Künstlerprofil</a> an.</p>'
                )
        elif section == "profile":
            if artist_id is None:
                raise HTTPException(404)
            artist = item(db, Artist, artist_id)
            title = artist.name
            manages_website = artist_websites.can_manage(db, user, artist.id)
            body = render_artist_profile(db, artist, user, quick_links=not manages_website)
            if manages_website:
                return artist_websites.workspace(db, user, artist.id, "profile", title, body, notice)
        else:
            tiles = artist_tiles(db)
            body = f'<div class="agency-artist-grid">{tiles}</div>' if tiles else "<p>Es sind noch keine Künstlerprofile vorhanden.</p>"
        return portal_page(db, user, "artists", title, body, notice, section="list" if section == "profile" else section)

    @app.post("/agency/artists")
    def save_artist(name: str = Form(min_length=1, max_length=160),
                    contact: str = Form("", max_length=320), notes: str = Form("", max_length=12000),
                    genre: str = Form("", max_length=120), photo_url: str = Form("", max_length=2048),
                    website: str = Form("", max_length=2048),
                    preview: str = Form("", max_length=280), about: str = Form("", max_length=12000),
                    image: UploadFile | None = File(None), image_kind: str = Form("photo"),
                    remove_image: bool = Form(False), cloud_image_id: int | None = Form(None), create_video_channel: bool = Form(False), artist_id: int = 0, db=Depends(get_db),
                    user=Depends(account), links=Depends(read_artist_links)):
        if artist_id:
            if not artist_websites.can_manage(db, user, artist_id):
                raise HTTPException(403)
        elif user.role not in {"admin", "edit"}:
            raise HTTPException(403)
        artist = item(db, Artist, artist_id) if artist_id else Artist()
        if create_video_channel and user.role != 'admin':
            raise HTTPException(403)
        if not name.strip():
            raise HTTPException(422, "Der Künstlername fehlt.")
        if image_kind not in {"photo", "logo"}:
            raise HTTPException(422, "Unbekannte Bilddarstellung.")
        photo_url = web_url(photo_url) if photo_url.strip() else ""
        website = web_url(website) if website.strip() else ""
        image_data = prepare_artist_image(image) if image and image.filename and not remove_image else None
        cloud_item = None
        if cloud_image_id and image_data is None and not remove_image:
            from modules.cloud import CLOUD_DIR, user_has_cloud_access
            table = base.metadata.tables["cloud_items"]
            cloud_item = db.execute(table.select().where(table.c.id == cloud_image_id)).first()
            if not cloud_item or cloud_item.is_folder or not user_has_cloud_access(cloud_item, user):
                raise HTTPException(403, "Kein Zugriff auf das Mediathek-Bild.")
            if os.path.splitext(cloud_item.name)[1].lower() not in {".jpg", ".jpeg", ".png", ".webp"}:
                raise HTTPException(422, "Bitte ein JPG-, PNG- oder WebP-Bild auswählen.")
            try:
                with open(os.path.join(CLOUD_DIR, f"{cloud_item.id}_{cloud_item.name}"), "rb") as source:
                    prepare_artist_image(UploadFile(file=source, filename=cloud_item.name))
            except OSError as exc:
                raise HTTPException(404, "Mediathek-Bild nicht gefunden.") from exc
        artist.name, artist.contact, artist.notes = name.strip(), contact.strip(), notes.strip()
        db.add(artist)
        db.flush()
        profile = db.get(ArtistProfile, artist.id) or ArtistProfile(artist_id=artist.id)
        profile.genre, profile.photo_url, profile.website = genre.strip(), photo_url, website
        db.add(profile)
        content = db.get(ArtistContent, artist.id) or ArtistContent(artist_id=artist.id)
        linked_image = db.get(ArtistCloudImage, artist.id)
        if linked_image and (remove_image or image_data is not None or cloud_item):
            db.delete(linked_image)
            db.flush()
        content.preview, content.about, content.links = preview.strip(), about.strip(), links
        if remove_image:
            content.image, content.image_kind = None, ""
        elif image_data is not None:
            content.image, content.image_kind = image_data, image_kind
        elif cloud_item:
            content.image, content.image_kind = None, image_kind
            db.add(ArtistCloudImage(artist_id=artist.id, item_id=cloud_item.id))
        elif content.image_kind:
            content.image_kind = image_kind
        db.add(content)
        db.commit()
        channel_notice = ''
        if create_video_channel and not artist_id:
            try:
                video_channel_request('/internal/agency/artist-channel', {
                    'artist_id':artist.id, 'artist_name':artist.name[:100],
                    'artist_slug':artist_channel_slug(db, artist), 'owner_agency_id':user.id, 'channel_id':0,
                }, actor_id=user.id)
                channel_notice = ' SAL-Videos-Channel erstellt.'
            except (OSError, ValueError, KeyError, TypeError, HTTPError, URLError):
                channel_notice = ' Channel konnte nicht erstellt werden. Bitte unter Künstler-Kanäle erneut versuchen und dich zuerst bei SAL Videos anmelden.'
        sync = db.get(ArtistMusicSync, artist.id)
        if sync and sync.music_artist_id:
            sync_music_artist(db, artist)
        return saved("artists", "Künstlerprofil gespeichert." + channel_notice, section="profile", artist_id=artist.id)

    @app.post("/agency/artists/{artist_id}/music-export")
    def export_music_artist(artist_id: int, db=Depends(get_db), user=Depends(admin)):
        artist = item(db, Artist, artist_id)
        sync = sync_music_artist(db, artist)
        notice = "Künstler mit SAL Music synchronisiert." if sync.status == "synced" else sync.last_error
        return RedirectResponse("/agency/artists?" + urlencode({"section": "profile", "artist_id": artist.id, "notice": notice}), status_code=303)

    @app.post("/agency/artists/{artist_id}/music-sync")
    def sync_artist_music_releases(artist_id: int, db=Depends(get_db), user=Depends(account)):
        artist = item(db, Artist, artist_id)
        if not artist_websites.can_manage(db, user, artist.id):
            raise HTTPException(403)
        sync, release_count = sync_music_releases(db, artist)
        notice = (f'{release_count} Veröffentlichungen wurden mit SAL Music synchronisiert. '
                  'Im SAL-Videos-Topic-Kanal erscheinen nur die entsprechend aktivierten Titel.'
                  if sync.status == 'synced' else (sync.last_error or 'SAL Music konnte nicht synchronisiert werden.'))
        return RedirectResponse(f'/agency/artists/{artist.id}/releases?' + urlencode({'notice': notice}), status_code=303)

    @app.get("/agency/artists/{artist_id}/image")
    def artist_image(artist_id: int, db=Depends(get_db), user=Depends(account)):
        content = item(db, ArtistContent, artist_id)
        image = content.image
        linked = db.get(ArtistCloudImage, artist_id)
        if linked:
            from modules.cloud import CLOUD_DIR
            table = base.metadata.tables["cloud_items"]
            cloud_item = db.execute(table.select().where(table.c.id == linked.item_id)).first()
            path = os.path.join(CLOUD_DIR, f"{cloud_item.id}_{cloud_item.name}") if cloud_item and not cloud_item.is_folder else ""
            media_type = {".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png", ".webp": "image/webp"}.get(os.path.splitext(cloud_item.name)[1].lower()) if cloud_item else None
            if not media_type or not os.path.isfile(path):
                raise HTTPException(404)
            return FileResponse(path, media_type=media_type, headers={"Cache-Control": "private, no-cache", "X-Content-Type-Options": "nosniff"})
        if not image:
            raise HTTPException(404)
        return Response(image, media_type="image/webp", headers={
            "Cache-Control": "private, no-cache", "X-Content-Type-Options": "nosniff",
        })

    @app.get("/agency/admin")
    def settings(notice: str = "", db=Depends(get_db), user=Depends(admin)):
        media = media_settings(db)
        fields = field("radio_url", "Live-Audio-URL (MP3/AAC)", media.radio_url, "url")
        fields += field("webrtc_url", "MediaMTX WebRTC-Basis-URL", media.webrtc_url, "url")
        fields += field("hls_url", "MediaMTX HLS-Basis-URL", media.hls_url, "url")
        fields += field("rtmp_url", "RTMP-Server für OBS", media.rtmp_url, "url")
        body = social.settings_controls(db)
        body += '<section><h2>Radio und Streaming</h2>' + form("admin/media", fields, "Speichern") + '</section>'
        connections = {connection.channel: connection for connection in db.query(Connection)}
        body += '<section><h2>Webhook-Anschlüsse</h2><p>Pro Kanal einen HTTPS-Endpunkt für das Senden und einen für den Verbindungstest hinterlegen.</p>'
        for key, label in CHANNELS.items():
            connection = connections.get(key)
            fields = field("publish_url", "Veröffentlichungs-Endpunkt", connection.publish_url if connection else "", "url", True)
            fields += field("test_url", "Test-Endpunkt (GET)", connection.test_url if connection else "", "url", True)
            fields += field("token", "Bearer-Token", kind="password", placeholder="Gespeichert · leer lassen zum Behalten" if connection and connection.token else "")
            fields += '<label class="check"><input type="checkbox" name="clear_token" value="true"> Token entfernen</label>'
            body += f'<details><summary>{e(label)} · {"eingerichtet" if connection else "offen"}</summary>'
            body += form(f"admin/channels/{key}", fields, "Speichern")
            if connection:
                body += form(f"admin/channels/{key}/test", "", "Verbindung testen")
                body += form(f"admin/channels/{key}/remove", "", "Anschluss entfernen")
            body += '</details>'
        return portal_page(db, user, "admin", "Social Media & Streaming", '<p><a href="/agency/admin/website">Website verwalten</a></p>' + body + '</section>', notice)

    @app.post("/agency/admin/channels/{channel}")
    def save_connection(channel: str, publish_url: str = Form(max_length=2048),
                        test_url: str = Form(max_length=2048), token: str = Form("", max_length=4096),
                        clear_token: bool = Form(False), db=Depends(get_db), user=Depends(admin)):
        if channel not in CHANNELS:
            raise HTTPException(404)
        if any(ord(char) < 33 or ord(char) > 126 for char in token):
            raise HTTPException(422, "Der Bearer-Token enthält ungültige Zeichen.")
        connection = db.get(Connection, channel) or Connection(channel=channel, token="")
        connection.publish_url, connection.test_url = web_url(publish_url), web_url(test_url)
        if clear_token or token:
            connection.token = "" if clear_token else token
        db.add(connection)
        try:
            db.commit()
        except IntegrityError:
            db.rollback()
            return saved("admin", "Der Anschluss wurde gerade geändert. Bitte erneut speichern.")
        return saved("admin", f"{CHANNELS[channel]} gespeichert.")

    @app.post("/agency/admin/channels/{channel}/test")
    def test_connection(channel: str, db=Depends(get_db), user=Depends(admin)):
        connection = item(db, Connection, channel)
        code = call_channel(connection.test_url, connection.token)
        result = "Test erfolgreich" if 200 <= code < 300 else "Test fehlgeschlagen"
        return saved("admin", f"{CHANNELS[channel]} · {result}" + (f" (HTTP {code})" if code else " · keine Antwort"))

    @app.post("/agency/admin/channels/{channel}/remove")
    def remove_connection(channel: str, db=Depends(get_db), user=Depends(admin)):
        db.delete(item(db, Connection, channel))
        db.commit()
        return saved("admin", "Anschluss entfernt.")

    @app.post("/agency/admin/media")
    def save_media(radio_url: str = Form("", max_length=2048), webrtc_url: str = Form("", max_length=2048),
                   hls_url: str = Form("", max_length=2048), rtmp_url: str = Form("", max_length=2048),
                   db=Depends(get_db), user=Depends(admin)):
        media = db.get(Media, 1) or Media(id=1)
        media.radio_url = web_url(radio_url) if radio_url.strip() else ""
        for key, value, schemes in (
            ("webrtc_url", webrtc_url, ("https",)), ("hls_url", hls_url, ("https",)),
            ("rtmp_url", rtmp_url, ("rtmp", "rtmps")),
        ):
            validated = web_url(value, schemes) if value.strip() else ""
            if validated and (urlsplit(validated).query or urlsplit(validated).fragment):
                raise HTTPException(422, "Basis-URLs benötigen keine Query-Parameter oder Fragmente.")
            setattr(media, key, validated.rstrip("/"))
        db.add(media)
        db.commit()
        return saved("admin", "Streaming-Einstellungen gespeichert.")

    def portal_media_base(url, local_path):
        # The bundled proxy is reachable on the same origin as the portal. Avoid
        # embedding its configured public host, which may have a different TLS certificate.
        parsed = urlsplit(url or "")
        if parsed.scheme in {"http", "https"} and parsed.path.rstrip("/") == local_path and not parsed.query and not parsed.fragment:
            return local_path
        return (url or "").rstrip("/")

    def player(url, title, publish=False):
        allow = ' allow="camera; microphone; autoplay"' if publish else ' allow="autoplay; fullscreen"'
        return f'<iframe src="{e(url)}" title="{e(title)}"{allow} referrerpolicy="no-referrer"></iframe>'

    def monitor_token(guest_id):
        key = os.getenv("SAL_MEDIA_AUTH_KEY", "")
        return hmac.new(key.encode(), f"monitor:{guest_id}".encode(), "sha256").hexdigest() if key else ""

    def studio_publish_token(user_id, expires):
        secret = os.getenv("SAL_MEDIA_AUTH_KEY", "")
        if not secret:
            return ""
        payload = f"{user_id}:{expires}"
        signature = hmac.new(secret.encode(), f"studio:{payload}".encode(), "sha256").hexdigest()
        return f"{payload}:{signature}"

    def valid_guest(db, guest_id, token):
        guest = db.get(Guest, guest_id)
        if guest and not guest.revoked and guest.expires > datetime.utcnow() and hmac.compare_digest(
            guest.token_hash, hashlib.sha256(token.encode()).hexdigest()
        ):
            return guest
        return None

    @app.get("/agency/media-view")
    def media_view(request: Request, db=Depends(get_db)):
        return Response(status_code=204 if current_user(request, db) else 401)

    @app.post("/agency/media-auth/{callback_key}")
    def media_auth(callback_key: str, auth: MediaAuth, db=Depends(get_db)):
        expected = os.getenv("SAL_MEDIA_AUTH_KEY", "")
        if not expected or not hmac.compare_digest(callback_key.encode(), expected.encode()):
            raise HTTPException(403)
        if auth.action == "api" and auth.user == "sal-video-status" and hmac.compare_digest(auth.password.encode(), expected.encode()):
            return Response(status_code=204)
        if auth.action == "read" and auth.protocol == "hls" and auth.user == "sal-restream" and re.fullmatch(r"video-[1-9][0-9]{0,17}", auth.path) and hmac.compare_digest(auth.password.encode(), expected.encode()):
            return Response(status_code=204)
        if auth.action == "read" and auth.protocol == "webrtc" and re.fullmatch(r"video-[1-9][0-9]{0,17}", auth.path):
            internal_request = OutboundRequest("http://sal-videos:8000/internal/live/authorize",
                data=json.dumps({"path": auth.path, "action": "read"}).encode(),
                headers={"Content-Type": "application/json", "Authorization": "Bearer " + expected}, method="POST")
            try:
                with build_opener(ProxyHandler({})).open(internal_request, timeout=3) as response:
                    if response.status == 200:
                        return Response(status_code=204)
            except (HTTPError, URLError, OSError):
                pass
            raise HTTPException(401)
        if auth.action == "publish" and auth.protocol in {"webrtc", "rtmp"} and re.fullmatch(r"video-[1-9][0-9]{0,17}", auth.path):
            publish_token = auth.token if auth.protocol == "webrtc" else auth.password
            if not publish_token or len(publish_token) > 2048:
                logging.getLogger(__name__).warning("Video-Live-Authentifizierung abgelehnt: Token fehlt oder ist ungültig (Pfad %s)", auth.path)
                raise HTTPException(401)
            payload = json.dumps({"path": auth.path, "token": publish_token}).encode()
            internal_request = OutboundRequest("http://sal-videos:8000/internal/live/authorize", data=payload,
                headers={"Content-Type": "application/json", "Authorization": "Bearer " + expected}, method="POST")
            try:
                with build_opener(ProxyHandler({})).open(internal_request, timeout=3) as response:
                    if response.status == 200:
                        return Response(status_code=204)
            except HTTPError as exc:
                logging.getLogger(__name__).warning("Video-Live-Schlüsselprüfung für %s abgelehnt (HTTP %s)", auth.path, exc.code)
            except (URLError, OSError):
                logging.getLogger(__name__).warning("Video-Live-Schlüsselprüfung für %s nicht erreichbar", auth.path)
            raise HTTPException(401)
        if auth.action == "publish" and auth.path == "live" and auth.protocol == "webrtc":
            try:
                token = parse_qs(auth.query, max_num_fields=50).get("sal_studio", [""])[0]
                user_id, expires, signature = token.split(":")
                uid, deadline = int(user_id), int(expires)
                publisher = db.get(User, uid)
                if (deadline >= int(datetime.now(timezone.utc).timestamp()) and publisher
                        and publisher.role in {"admin", "edit"}
                        and hmac.compare_digest(token, studio_publish_token(uid, deadline))):
                    return Response(status_code=204)
            except (ValueError, TypeError):
                pass
            raise HTTPException(401)
        if auth.action == "publish" and auth.path in {"live", "radio"} and auth.protocol == "rtmp":
            password = os.getenv("SAL_RTMP_PASSWORD", "")
            if password and auth.user == "obs" and hmac.compare_digest(auth.password.encode(), password.encode()):
                return Response(status_code=204)
        if re.fullmatch(r"guest-[a-f0-9]{24}", auth.path) and auth.protocol == "webrtc":
            guest = db.get(Guest, auth.path[6:])
            if guest and not guest.revoked and guest.expires > datetime.utcnow():
                try:
                    query = parse_qs(auth.query, max_num_fields=50)
                except ValueError:
                    raise HTTPException(401)
                expires = {"expireAt": guest.expires.replace(tzinfo=timezone.utc).isoformat()}
                if auth.action == "publish" and valid_guest(db, guest.id, query.get("sal_invite", [""])[0]):
                    return expires
                monitor = monitor_token(guest.id)
                if auth.action == "read" and hmac.compare_digest(query.get("sal_monitor", [""])[0].encode(), monitor.encode()):
                    return expires
        if auth.action == "read" and auth.path in {"live", "radio"} and auth.protocol == "hls":
            return Response(status_code=204)
        raise HTTPException(401)

    return artist_sidebar
