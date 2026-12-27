import os
import random
import re
import unicodedata
import base64
import hashlib
import hmac
import json
import logging
import secrets
import textwrap
import time
from types import SimpleNamespace
from datetime import date, datetime, time as datetime_time
from zoneinfo import ZoneInfo
from decimal import Decimal, InvalidOperation
from html import escape
from html.parser import HTMLParser
from io import BytesIO
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urlsplit
from urllib.request import Request as OutboundRequest, build_opener, HTTPRedirectHandler
from urllib.error import HTTPError, URLError
from cryptography.fernet import Fernet, InvalidToken
import bcrypt
import httpx
import jwt

from fastapi import Depends, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse, Response, StreamingResponse
from PIL import Image
from reportlab.lib.pagesizes import A4
from reportlab.lib.utils import ImageReader
from reportlab.pdfgen import canvas
from sqlalchemy import Boolean, Column, ForeignKey, Integer, LargeBinary, Numeric, String, Text, UniqueConstraint, func, text
from sqlalchemy.exc import IntegrityError
from modules.artist_shop_invoice import InvoiceLine, invoice_pdf, money
from modules.artist_website_ext.common import (
    EXTENSIONS_PUBLIC_CSS,
    get_extension_module_cards_html,
    get_extension_sidebar_items,
    get_header_account_chrome,
    get_public_chrome,
    public_root_for_request,
)
from modules.artist_website_ext.custom_menu import (
    get_menu_editor_modal_html,
    get_menu_editor_toolbar_html,
)
from modules.artist_website_ext.installer import install_artist_website_extensions
from modules.website_themes import THEMES, previews

from email.headerregistry import Address as EmailHeaderAddress
from modules.agency_artist_contact import (
    DEFAULT_ARTIST_CONTACT_EMAIL as AGENCY_EMAIL,
    SMTPSettings,
    artist_contact_fields,
    send_artist_contact,
    send_test_artist_email,
)
from modules.agency_artist_releases import install_artist_releases
from modules.agency_artist_extras import (
    ALL_MODULE_KEYS,
    ALLOWED_SPREADCONNECT_BASES,
    DEFAULT_ENABLED_MODULES,
    SAL_VIDEO_ID_RE,
    SHOP_PROVIDER_MODULES,
    SPREADCONNECT_ENDPOINTS,
    WEBSITE_MODULES,
    create_spreadconnect_order,
    extract_video_source,
    fetch_shirtee_products,
    fetch_spreadconnect_articles,
    parse_enabled_modules,
    prepare_gallery_photo,
)


SLUG = re.compile(r"[a-z0-9]+(?:[-_][a-z0-9]+)*")
DOMAIN_HOST_RE = re.compile(r"(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}")
EMAIL = re.compile(r"[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+")


def normalize_domain_host(raw: str) -> str:
    val = (raw or "").strip().lower()
    if not val:
        return ""
    if "://" in val:
        val = urlsplit(val).hostname or ""
    else:
        val = val.split("/", 1)[0].split(":", 1)[0]
    val = val.strip().rstrip(".")
    if len(val) > 253 or not DOMAIN_HOST_RE.fullmatch(val):
        return ""
    return val


def parse_alias_domains(raw: str) -> list[str]:
    seen = []
    for part in re.split(r"[\s,;]+", raw or ""):
        part = part.strip()
        if not part:
            continue
        host = normalize_domain_host(part)
        if not host:
            raise ValueError(f"Ungültige Alias-Domain: {part}")
        if host not in seen:
            seen.append(host)
    return seen
CENTRAL_IMPRINT = "https://s-sal.de/impressum/"
WEBSITE_SCRIPT = Path(__file__).with_name("agency_artist_website.js")
PAGES = {"startseite": "Startseite", "geschichte": "Meine Geschichte", "musik": "Musik", "videos": "Videos"}
NAV_PAGES = {**PAGES, "fotos": "Fotos", "news": "News", "kontakt": "Kontakt", "shop": "Shop"}
MENU_PAGES = {**NAV_PAGES, "impressum": "Impressum"}
CONTENT_LIMIT = 120_000
FORMAT_TAGS = {"p", "div", "br", "h2", "h3", "h4", "strong", "b", "em", "i", "u", "s", "strike",
               "ul", "ol", "li", "blockquote", "a", "img", "video", "iframe"}
STYLE = """
.site-player[hidden]{display:none!important}.site-player{position:fixed;z-index:100;left:0;right:0;bottom:0;display:flex;align-items:center;gap:16px;padding:12px max(18px,calc((100vw - 1100px)/2));background:#171d31;border-top:1px solid #ffffff35;box-shadow:0 -5px 24px #0007}.site-player strong{max-width:25%;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}.site-player audio{flex:1;min-width:130px}.site-player button,.track-play{cursor:pointer;background:#242b45;color:inherit;border:1px solid #ffffff35;border-radius:6px;padding:8px}.release-layout{display:grid;grid-template-columns:minmax(0,1fr) minmax(220px,40%);gap:22px}.release-playlist{max-height:320px;overflow:auto;border-left:1px solid #ffffff26;padding-left:18px}.release-playlist h4{margin:0}.track-play{width:100%;text-align:left}.track-play[aria-current=true]{border-color:#f9b38e}body:has(.site-player:not([hidden])){padding-bottom:95px}@media(max-width:700px){.release-layout{grid-template-columns:1fr}.release-playlist{border-left:0;padding-left:0}.site-player{flex-wrap:wrap}.site-player strong{max-width:80%}.site-player audio{order:3;flex-basis:100%}body:has(.site-player:not([hidden])){padding-bottom:155px}}
.site-player{background:linear-gradient(110deg,#151a2f,#251b38);border-color:#f9b38e55;gap:10px}.site-player .player-controls{display:flex;gap:5px;align-items:center}.site-player button{min-width:40px;min-height:40px;border-color:transparent;background:transparent;color:#f7e9e4;font-size:18px}.site-player button:hover,.site-player button:focus-visible{background:#ffffff1a;border-color:#f9b38e}.site-player button[aria-pressed=true]{color:#f9b38e;background:#f9b38e1a}.site-player button:disabled{opacity:.4;cursor:default}.site-player audio{height:42px;min-width:180px}.site-player [data-player-status]:empty{display:none}
:root{color-scheme:dark;--bg:#0e1020;--surface:#181c31;--text:#fff8f2;--muted:#c7bfd4;--accent:#f9b38e;--line:#ffffff24;font:16px/1.6 system-ui,sans-serif}
*{box-sizing:border-box}html{scroll-behavior:smooth}body{margin:0;background:radial-gradient(ellipse at 94% 8%,#342447 0,transparent 52%),var(--bg);color:var(--text)}
a{color:inherit}a:focus-visible,button:focus-visible,input:focus-visible,textarea:focus-visible{outline:2px solid var(--accent);outline-offset:4px}
.wrap{width:min(1100px,calc(100% - 36px));margin-inline:auto}body.has-live-stream .wrap{width:min(1320px,calc(100% - 28px))}.site-nav{display:flex;align-items:center;justify-content:space-between;gap:16px;padding:20px 0;border-bottom:1px solid var(--line)}
.site-nav a{text-decoration:none}.brand{font-weight:750;display:inline-flex;align-items:center;gap:10px}.brand img{width:48px;height:48px;border-radius:50%;object-fit:cover}.site-nav nav{display:flex;gap:8px;flex-wrap:wrap;color:var(--muted);font-size:.9rem}
.site-nav nav a{padding:8px 13px;border:1px solid var(--line);border-radius:7px;background:var(--surface);font-weight:650}
.site-nav nav a:hover{border-color:var(--accent);color:var(--text)}
.site-nav nav [aria-current=page],.site-nav nav [aria-current=page]:hover{color:#211324;background:var(--accent);border-color:var(--accent)}
.hero{display:grid;grid-template-columns:minmax(0,1.1fr) minmax(0,.85fr);gap:clamp(24px,7vw,90px);align-items:center;padding:clamp(38px,8vw,105px) 0 48px}
.eyebrow{color:var(--accent);font-size:.8rem;letter-spacing:.17em;text-transform:uppercase;font-weight:750;margin:0 0 14px}
h1,h2{font-family:Georgia,serif;font-weight:500;line-height:1.05;text-wrap:balance;margin:0;overflow-wrap:anywhere}
h1{font-size:clamp(3rem,8vw,6.65rem);letter-spacing:-.048em}h2{font-size:clamp(2rem,4vw,3rem);letter-spacing:-.025em}
.hero [data-artist-name]{width:100%;min-width:0;white-space:nowrap;overflow:hidden;font-size:var(--artist-name-size,clamp(2rem,8vw,6.65rem))}
.hero p:not(.eyebrow),.contact-intro{color:var(--muted);max-width:60ch;white-space:pre-wrap;overflow-wrap:anywhere}
.hero p:not(.eyebrow){font-size:1.12rem;margin:20px 0 24px}.button{display:inline-flex;align-items:center;gap:8px;text-decoration:none;background:var(--accent);color:#211324;border:0;border-radius:6px;padding:10px 16px;font:inherit;font-weight:750;cursor:pointer}
.cover{margin:0;display:grid;place-items:center;aspect-ratio:4/5;overflow:hidden;border:1px solid var(--line);border-radius:18px;background:linear-gradient(145deg,#463257,#15192f 70%);box-shadow:0 25px 75px #0005}
.cover img{width:100%;height:100%;min-height:0;object-fit:cover}.cover img.logo{object-fit:contain;padding:9%}.cover span{font:clamp(4rem,17vw,10rem)/1 Georgia,serif;color:var(--accent)}
.section{border-top:1px solid var(--line);padding:36px 0 42px}.links{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,220px),1fr));gap:10px;padding:0;margin:20px 0 0;list-style:none}
.subpage{padding:clamp(36px,8vw,90px) 0 42px}.subpage h1{font-size:clamp(2.75rem,7vw,5.5rem)}
.rich-text{max-width:70ch;color:var(--muted);overflow-wrap:anywhere;margin:24px 0}
.rich-text :is(h2,h3,h4){margin:1em 0 .5em;color:var(--text)}.rich-text blockquote{margin-inline:0;padding-inline-start:1em;border-inline-start:3px solid var(--accent)}
.rich-text a{color:var(--accent)}.artist-videos{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,380px),1fr));gap:20px;margin-top:24px}
.artist-videos :is(iframe,video){display:block;width:100%;aspect-ratio:16/9;border:0;border-radius:10px;background:#000}
.artist-videos iframe.sal-video-embed-frame{aspect-ratio:auto;height:420px;background:#0f1324}
.video-cat-bar{display:flex;gap:8px;flex-wrap:wrap;margin:20px 0 8px}
.video-cat-btn{appearance:none;border:1px solid var(--line);background:var(--surface);color:var(--muted);border-radius:999px;padding:7px 14px;font:inherit;font-size:.9rem;font-weight:700;cursor:pointer}
.video-cat-btn:hover{border-color:var(--accent);color:var(--text)}
.video-cat-btn.is-active{background:var(--accent);border-color:var(--accent);color:#211324}
.video-card{display:flex;flex-direction:column;gap:8px;padding:12px;border:1px solid var(--line);border-radius:12px;background:var(--surface)}
.video-card[hidden]{display:none}
.video-card-title{font-weight:750;font-size:1.05rem;line-height:1.3}
.video-card-cat{font-size:.78rem;color:var(--accent);font-weight:700;text-transform:uppercase;letter-spacing:.08em}
.photo-album-section{margin:30px 0 42px;padding-top:24px;border-top:1px solid var(--line)}
.photo-album-section:first-of-type{border-top:0;padding-top:0}
.photo-album-desc{color:var(--muted);margin:8px 0 18px;max-width:65ch}
.photo-gallery-grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(min(100%,210px),1fr));gap:14px}
.photo-tile{appearance:none;border:1px solid var(--line);background:var(--surface);border-radius:12px;overflow:hidden;padding:0;cursor:pointer;display:flex;flex-direction:column;text-align:left;color:inherit;transition:transform .15s ease,border-color .15s ease}
.photo-tile:hover{transform:translateY(-2px);border-color:var(--accent)}
.photo-tile img{width:100%;aspect-ratio:4/3;object-fit:cover;display:block}
.photo-tile span{padding:8px 10px;font-size:.86rem;color:var(--muted);overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.photo-lightbox[hidden]{display:none!important}
.photo-lightbox{position:fixed;inset:0;z-index:1000;background:rgba(8,10,20,.92);display:grid;place-items:center;padding:24px}
.photo-lightbox-inner{position:relative;max-width:min(1080px,94vw);max-height:90vh;display:flex;flex-direction:column;align-items:center;gap:12px}
.photo-lightbox-inner img{max-width:100%;max-height:76vh;border-radius:12px;box-shadow:0 20px 60px #000a;object-fit:contain}
.photo-lightbox-bar{display:flex;align-items:center;justify-content:space-between;gap:14px;width:100%;color:#fff;font-size:.95rem}
.photo-lightbox-controls{display:flex;gap:8px}
.photo-lightbox-controls button{border:1px solid #ffffff38;background:#181c31;color:#fff;border-radius:8px;padding:7px 13px;font:inherit;font-weight:700;cursor:pointer}
.photo-lightbox-controls button:hover{border-color:var(--accent);color:var(--accent)}
.media-folder-grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(min(100%,255px),1fr));gap:18px;margin-top:24px}
.artist-video-tile{padding:0;text-align:left;font:inherit;color:inherit;cursor:pointer}
.artist-video-tile .media-folder-thumb{position:relative;display:grid;place-items:center;aspect-ratio:16/9}
.artist-video-tile img{width:100%;height:100%;object-fit:cover}
.artist-video-play{position:absolute;inset:auto;display:grid;place-items:center;width:44px;height:44px;border-radius:50%;background:#000b;color:#fff}
.artist-video-dialog{width:min(920px,calc(100% - 24px));max-height:90dvh;padding:0;overflow:auto;border:1px solid #ffffff30;border-radius:14px;background:#0f1324;color:#f8fafc}
.artist-video-dialog::backdrop{background:#000b}
.artist-video-dialog-header{display:flex;align-items:center;justify-content:space-between;gap:12px;padding:12px 16px}
.artist-video-dialog-header h2{margin:0;font-size:1.15rem;overflow-wrap:anywhere}
.artist-video-dialog-header button{border:1px solid #ffffff35;border-radius:8px;background:transparent;color:inherit;cursor:pointer;padding:6px 10px}
.artist-video-dialog iframe,.artist-video-dialog video{display:block;width:100%;aspect-ratio:16/9;border:0;background:#000}
.artist-video-dialog [role=status]{padding:0 16px}
.media-folder-card{display:flex;flex-direction:column;text-decoration:none;border:1px solid var(--line);border-radius:14px;background:var(--surface);overflow:hidden;transition:transform .16s ease,border-color .16s ease,box-shadow .16s ease}
.media-folder-card:hover{transform:translateY(-3px);border-color:var(--accent);box-shadow:0 16px 36px #0006}
.media-folder-thumb{width:100%;aspect-ratio:16/10;background:linear-gradient(135deg,#2a1f42,#161b33);display:grid;place-items:center;overflow:hidden;position:relative;color:var(--accent);font-size:2.6rem}
.media-folder-thumb img{width:100%;height:100%;object-fit:cover;display:block}
.media-folder-count{position:absolute;bottom:10px;right:10px;background:rgba(14,16,32,.84);color:#fff;padding:3px 10px;border-radius:999px;font-size:.78rem;font-weight:700;border:1px solid #ffffff24}
.media-folder-body{padding:14px 16px;display:grid;gap:4px}
.media-folder-body h2{font-size:1.35rem;margin:0}
.media-folder-body p{margin:0;color:var(--muted);font-size:.9rem}
.media-back-row{display:flex;align-items:center;gap:14px;flex-wrap:wrap;margin:0 0 18px}
.media-back-btn{display:inline-flex;align-items:center;gap:6px;padding:8px 14px;border:1px solid var(--line);border-radius:8px;background:var(--surface);color:var(--text);text-decoration:none;font-weight:700;font-size:.92rem}
.media-back-btn:hover{border-color:var(--accent);color:var(--accent)}
.shop-product-img{width:100%;aspect-ratio:4/3;object-fit:cover;border-radius:8px;background:#0e1020;display:block}
.shop-filter-bar{display:flex;gap:8px;flex-wrap:wrap;align-items:center;margin:18px 0 8px}
.shop-filter-pill{display:inline-flex;align-items:center;padding:7px 13px;border:1px solid var(--line);border-radius:999px;background:var(--surface);color:var(--muted);text-decoration:none;font-size:.88rem;font-weight:700}
.shop-filter-pill:hover,.shop-filter-pill.is-active{border-color:var(--accent);background:var(--accent);color:#211324}
.shop-search-form{display:flex;gap:6px;margin-left:auto}
.shop-search-form input{padding:7px 11px;border:1px solid var(--line);border-radius:8px;background:var(--surface);color:var(--text);font:inherit}
.shop-stock-badge{display:inline-block;font-size:.78rem;padding:2px 8px;border-radius:999px;background:#ffffff14;color:var(--muted);width:fit-content}
.shop-stock-badge.out{background:#ef44442a;color:#fca5a5}
.shop-product-desc{color:var(--muted);font-size:.93rem;line-height:1.5;overflow-wrap:anywhere}
.shop-product-desc p{margin:0 0 8px}.shop-product-desc p:last-child{margin-bottom:0}
.shop-product-desc ul,.shop-product-desc ol{margin:6px 0 8px;padding-left:20px}
.shop-product-desc li{margin:2px 0}
.news-grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,280px),1fr));gap:20px;margin-top:28px}
.news-card{min-width:0;overflow:hidden;border:1px solid var(--line);border-radius:12px;background:var(--surface)}
.news-card img{display:block;width:100%;aspect-ratio:16/9;object-fit:cover}.news-card div{padding:18px}
.news-card h2{font-size:1.75rem}.news-card p{margin-bottom:0;color:var(--muted);overflow-wrap:anywhere}
.links a{display:flex;align-items:center;justify-content:space-between;gap:10px;background:var(--surface);border:1px solid var(--line);border-radius:8px;text-decoration:none;padding:12px 14px;overflow-wrap:anywhere}.links a:hover{border-color:var(--accent)}.links a span{color:var(--accent)}
.shop-grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,230px),1fr));gap:16px;margin-top:24px}.shop-product{display:flex;flex-direction:column;gap:10px;padding:18px;border:1px solid var(--line);border-radius:12px;background:var(--surface)}.shop-product h2{font-size:1.55rem}.shop-product p{margin:0;color:var(--muted);white-space:pre-wrap}.shop-product small{color:var(--muted)}.shop-product strong{margin-top:auto;color:var(--accent);font-size:1.2rem}
.shop-head{display:flex;align-items:center;justify-content:space-between;gap:12px;flex-wrap:wrap}.shop-actions{display:flex;gap:8px;flex-wrap:wrap}.shop-actions a{display:inline-flex;align-items:center;gap:6px;padding:8px 11px;border:1px solid var(--line);border-radius:7px;background:var(--surface);text-decoration:none;font-weight:700}.shop-actions a:hover{border-color:var(--accent)}.shop-product form{margin-top:auto}.shop-product button{width:100%}.shop-product input[type=number]{width:70px}.shop-checkout{max-width:760px;display:grid;gap:20px}.shop-card{padding:20px;border:1px solid var(--line);border-radius:12px;background:var(--surface)}.shop-card h2{font-size:1.7rem;margin-bottom:16px}.shop-form{display:grid;gap:12px}.shop-form label{display:grid;gap:5px;color:var(--muted)}.shop-form input,.shop-form textarea,.shop-form select{font:inherit;padding:9px;border:1px solid var(--line);border-radius:6px;background:var(--bg);color:var(--text)}.shop-form .inline{display:flex;align-items:center;gap:8px}.shop-form .inline input{width:auto}.shop-line{display:grid;grid-template-columns:1fr auto auto;gap:12px;align-items:center;padding:10px 0;border-top:1px solid var(--line)}.shop-total{display:flex;justify-content:space-between;font-size:1.2rem;font-weight:750;padding-top:12px;border-top:1px solid var(--line)}.shop-note{color:var(--muted)}.shop-error{border-color:#ef8c8c;color:#ffd2d2}.shop-order{border-top:1px solid var(--line);padding:14px 0}.shop-order:first-child{border-top:0}@media(max-width:520px){.shop-line{grid-template-columns:1fr auto}.shop-line form{grid-column:1/-1}}
.release-grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(min(100%,210px),1fr));gap:20px;margin-top:22px}
.release-card{appearance:none;text-align:left;color:inherit;font:inherit;min-width:0;border:1px solid var(--line);border-radius:14px;background:var(--surface);padding:12px;display:flex;flex-direction:column;gap:10px;cursor:pointer;transition:transform .16s ease,border-color .16s ease,box-shadow .16s ease}
.release-card:hover,.release-card:focus-visible{transform:translateY(-3px);border-color:var(--accent);box-shadow:0 16px 36px #0006}
.release-card-thumb{position:relative;width:100%;aspect-ratio:1;border-radius:10px;overflow:hidden;background:linear-gradient(145deg,#463257,#292039);display:grid;place-items:center}
.release-cover{width:100%;height:100%;object-fit:cover;display:block}
.release-cover-fallback{color:var(--accent);font-size:3rem;line-height:1}
.release-play-badge{position:absolute;right:10px;bottom:10px;width:44px;height:44px;border-radius:50%;background:var(--accent);color:#211324;display:grid;place-items:center;font-size:1.1rem;font-weight:900;box-shadow:0 8px 20px #0007;opacity:.92;transition:transform .16s ease}
.release-card:hover .release-play-badge{transform:scale(1.08);opacity:1}
.release-card-body{display:grid;gap:4px;min-width:0}
.release-card h3{font:600 1.08rem/1.28 system-ui,sans-serif;margin:0;overflow-wrap:break-word;display:-webkit-box;-webkit-line-clamp:2;-webkit-box-orient:vertical;overflow:hidden}
.release-meta{display:flex;flex-wrap:wrap;gap:6px 10px;color:var(--muted);font-size:.8rem;margin:0;align-items:center}
.release-meta strong,.release-out{color:var(--accent)}
.release-featured-pill{background:var(--accent);color:#211324;padding:1px 7px;border-radius:999px;font-size:.72rem;font-weight:800}
.release-scheduled{color:var(--accent);font-weight:700;margin:8px 0}
.release-modal-box{position:relative}
.release-modal-box .release-modal-close{position:absolute;right:16px;top:16px}
.release-description{white-space:pre-wrap;overflow-wrap:anywhere;line-height:1.6;margin-top:18px}
.release-modal[hidden]{display:none!important}
.release-modal{position:fixed;inset:0;z-index:950;background:rgba(8,10,20,.88);backdrop-filter:blur(6px);display:grid;place-items:center;padding:20px}
.release-modal-box{width:min(1120px,96vw);max-height:88vh;overflow:auto;background:var(--surface);border:1px solid var(--line);border-radius:18px;padding:24px;box-shadow:0 24px 70px #000a;display:grid;gap:18px}
.release-modal-box{grid-template-columns:minmax(0,1fr) minmax(0,1fr);padding-top:60px!important}.release-modal-left,.release-modal-right{min-width:0;max-height:calc(88vh - 90px);overflow:auto}.release-modal-head{display:grid;grid-template-columns:clamp(96px,30%,160px) minmax(0,1fr);gap:18px;align-items:start}
.release-modal-cover{width:100%;aspect-ratio:1;border-radius:12px;overflow:hidden;background:linear-gradient(145deg,#463257,#292039);display:grid;place-items:center;color:var(--accent);font-size:3rem}
.release-modal-cover img{width:100%;height:100%;object-fit:cover;display:block}
.release-modal-info h3{font:500 clamp(1.5rem,3.4vw,2.2rem)/1.12 Georgia,serif;margin:4px 0 8px;overflow-wrap:break-word}
.release-modal-actions{display:flex;gap:10px;flex-wrap:wrap;align-items:center;margin-top:12px}
.release-modal-close{appearance:none;border:1px solid var(--line);background:#ffffff12;color:var(--text);width:38px;height:38px;border-radius:10px;font-size:1.1rem;cursor:pointer;display:grid;place-items:center}
.release-modal-close:hover{border-color:var(--accent);color:var(--accent)}
.release-tracks{margin:0;padding:0;list-style:none;display:grid;gap:6px}
.release-track{padding:0;overflow-wrap:anywhere}
.release-track .track-play{display:flex;align-items:center;gap:10px;padding:11px 14px;border-radius:10px;background:#ffffff0a;border:1px solid var(--line);width:100%;text-align:left;font-weight:600;transition:border-color .14s ease,background .14s ease}
.release-track .track-play:hover{border-color:var(--accent);background:#ffffff14}
.release-track .track-play[aria-current=true]{border-color:var(--accent);background:#f9b38e24;color:var(--accent)}
@media(max-width:700px){.release-modal-box{grid-template-columns:1fr}.release-modal-left,.release-modal-right{max-height:none;overflow:visible}.release-modal-head{grid-template-columns:96px minmax(0,1fr);gap:12px}}
.contact{display:grid;grid-template-columns:1fr 1.45fr;gap:24px}.contact form{display:grid;gap:12px;background:var(--surface);border:1px solid var(--line);border-radius:12px;padding:18px}.contact label{display:grid;gap:5px;color:var(--muted)}
.contact input:not([type=hidden]),.contact textarea{width:100%;font:inherit;color:var(--text);background:var(--bg);border:1px solid #a8a2bb80;border-radius:6px;padding:8px 10px}.contact textarea{resize:vertical;min-height:120px}.contact form .button{justify-self:start}
.feedback{padding:10px 12px;border:1px solid var(--accent);border-radius:6px;margin:0}.legal{padding:55px 0 70px}.legal h1{margin-bottom:22px}.legal address{font-style:normal;overflow-wrap:anywhere}
footer{display:flex;justify-content:space-between;gap:14px;flex-wrap:wrap;padding:22px 0 32px;color:var(--muted);border-top:1px solid var(--line);font-size:.9rem}footer div{display:flex;gap:18px;flex-wrap:wrap}
@media(max-width:720px){.hero,.contact{grid-template-columns:1fr}.cover{aspect-ratio:4/3}.site-nav{align-items:flex-start;flex-direction:column}.hero{padding-top:36px}}
@media(prefers-reduced-motion:reduce){html{scroll-behavior:auto}}
"""

FRONT_CORPORATE_STYLE = """
:root{color-scheme:light;--bg:#f4f7fb;--surface:#fff;--text:#10213b;--muted:#52657d;--accent:#0c5ca8;--line:#d7e1ee}body{background:linear-gradient(145deg,#eef5fb,#f8fafc 55%,#e7eff8);color:var(--text)}.site-nav{background:#fff;border-radius:0 0 14px 14px;box-shadow:0 4px 22px #10213b12;padding:15px 22px}.brand{color:#10213b}.site-nav nav a{color:#304963}.site-nav nav a:hover,.site-nav nav a[aria-current=page]{color:#0c5ca8}.hero,.section,.subpage{background:#fff;border:1px solid #d7e1ee;box-shadow:0 10px 28px #10213b0d;border-radius:14px}.hero{padding:clamp(34px,6vw,78px)}.hero h1,.subpage h1{color:#10213b}.rich-text img,.rich-text video,.rich-text iframe{max-width:100%;height:auto;border-radius:10px;margin:12px 0}.rich-text iframe{aspect-ratio:16/9;width:100%;border:0}.footer-contact{border:0;background:transparent;color:var(--muted);font:inherit;cursor:pointer;padding:0}.footer-contact:hover{color:#0c5ca8}.front-contact-modal[hidden]{display:none}.front-contact-modal{position:fixed;inset:0;z-index:999;display:grid;place-items:center;background:#10213b99;padding:18px}.front-contact-modal article{width:min(560px,100%);max-height:90vh;overflow:auto;background:#fff;color:#10213b;border-radius:14px;padding:24px;box-shadow:0 18px 60px #0005}.front-contact-modal form{display:grid;gap:11px}.front-contact-modal input,.front-contact-modal textarea{width:100%;padding:10px;border:1px solid #b9c8d9;border-radius:6px;font:inherit}.front-contact-modal button[type=submit]{background:#0c5ca8;color:#fff;border:0;border-radius:6px;padding:11px;font:inherit;font-weight:700;cursor:pointer}.front-contact-close{float:right;border:0;background:transparent;font-size:24px;cursor:pointer}
"""


def e(value):
    return escape(str(value), quote=True)


def https_link(value):
    if not isinstance(value, str) or not value or any(char.isspace() or char == "\\" for char in value):
        return ""
    try:
        parts = urlsplit(value)
        if parts.scheme == "https" and parts.hostname and parts.username is None and parts.password is None:
            return value
    except ValueError:
        pass
    return ""


class PageFormatting(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.output = []
        self.open_tags = []
        self.has_text = False

    def handle_starttag(self, tag, attrs):
        if tag not in FORMAT_TAGS or len(self.open_tags) >= 40:
            return
        attributes_map = dict(attrs)
        attributes = ""
        if tag == "a":
            url = https_link(attributes_map.get("href"))
            if not url:
                return
            attributes = f' href="{e(url)}" rel="noreferrer"'
        elif tag in {"img", "video"}:
            url = attributes_map.get("src", "")
            if not (https_link(url) or (isinstance(url, str) and url.startswith("/uploads/"))):
                return
            if tag == "img":
                attributes = f' src="{e(url)}" alt="{e(attributes_map.get("alt", "")[:500])}" loading="lazy"'
            else:
                attributes = f' src="{e(url)}" controls preload="metadata"'
        elif tag == "iframe":
            url = https_link(attributes_map.get("src"))
            host = urlsplit(url).hostname if url else ""
            if host not in {"www.youtube-nocookie.com", "player.vimeo.com"}:
                return
            attributes = f' src="{e(url)}" loading="lazy" allowfullscreen title="Eingebettetes Video"'
        self.output.append(f"<{tag}{attributes}>")
        if tag not in {"br", "img", "video", "iframe"}:
            self.open_tags.append(tag)

    def handle_startendtag(self, tag, attrs):
        if tag == "br":
            self.handle_starttag(tag, attrs)

    def handle_endtag(self, tag):
        if tag in self.open_tags:
            closing = ""
            while closing != tag:
                closing = self.open_tags.pop()
                self.output.append(f"</{closing}>")

    def handle_data(self, data):
        self.has_text |= bool(data.replace("\u200b", "").strip())
        self.output.append(e(data))


def formatted_html(value):
    parser = PageFormatting()
    parser.feed(value.replace("<![", "&lt;!["))
    parser.close()
    return "".join(parser.output) + "".join(f"</{tag}>" for tag in reversed(parser.open_tags)) if parser.has_text else ""


def format_product_description(raw: str) -> str:
    text_val = (raw or "").strip()
    if not text_val:
        return ""
    if re.search(r"<(?:/?(?:p|br|ul|ol|li|strong|b|em|i|u|div|h[2-4]|blockquote)\b)", text_val, re.IGNORECASE):
        # Doppelte Zeilenumbrüche außerhalb von Listen sauber als Absatzumbruch darstellen
        normalized = re.sub(r"\r\n?", "\n", text_val)
        normalized = re.sub(r"(?<!>)\n{2,}(?!<)", "<br><br>", normalized)
        cleaned = formatted_html(normalized)
        if cleaned:
            return f'<div class="shop-product-desc">{cleaned}</div>'
    escaped_lines = e(text_val).replace("\r\n", "\n").replace("\r", "\n").replace("\n", "<br>")
    return f'<div class="shop-product-desc"><p>{escaped_lines}</p></div>'


def video_section(urls):
    players = []
    for number, url in enumerate(urls.splitlines(), start=1):
        if not https_link(url):
            continue
        parts = urlsplit(url)
        path = parts.path.strip("/").split("/")
        youtube_id = ""
        embed = ""
        if parts.hostname in {"www.youtube.com", "youtube.com", "m.youtube.com"}:
            if path == ["watch"]:
                youtube_id = parse_qs(parts.query).get("v", [""])[0]
            elif len(path) == 2 and path[0] in {"shorts", "embed", "live"}:
                youtube_id = path[1]
        elif parts.hostname == "youtu.be" and len(path) == 1:
            youtube_id = path[0]
        elif parts.hostname in {"vimeo.com", "www.vimeo.com", "player.vimeo.com"}:
            if re.fullmatch(r"[0-9]{1,16}", path[-1]):
                embed = f"https://player.vimeo.com/video/{path[-1]}"
        if re.fullmatch(r"[A-Za-z0-9_-]{11}", youtube_id):
            embed = f"https://www.youtube-nocookie.com/embed/{youtube_id}"
        label = f"Video {number}"
        if embed:
            players.append(f'<iframe src="{e(embed)}" title="{label}" loading="lazy" allowfullscreen></iframe>')
        elif parts.path.lower().endswith((".mp4", ".webm")):
            players.append(f'<video src="{e(url)}" controls preload="none" aria-label="{label}"></video>')
        else:
            players.append(f'<p><a href="{e(url)}" rel="noreferrer">{label} öffnen</a></p>')
    return f'<div class="artist-videos">{"".join(players)}</div>' if players else ""


def slug_base(name):
    normalized = unicodedata.normalize("NFKD", name.casefold().translate(str.maketrans({"ä": "ae", "ö": "oe", "ü": "ue"})))
    ascii_name = normalized.encode("ascii", "ignore").decode()
    return re.sub(r"[^a-z0-9]+", "-", ascii_name).strip("-")[:56].rstrip("-")


def public_page(artist, root, content, *, page="startseite", description="", status=200, image="", logo="",
                title="", path="", canonical_url="", menu_order=tuple(MENU_PAGES), extra_style="", contact_popup="",
                nav_html="", banner_html="", live_stage_html="", live_info=None, extra_head_meta="", allow_frames=False,
                account_css="", account_html="", account_modal_html="", _db_session=None):
    legal = page == "impressum"
    brand = artist.name if artist else "SAL Agency"
    ext_labels = {"kummerkasten": "Kummerkasten", "forum": "Forum", "news_post": "News"}
    page_label = "Impressum" if legal else (NAV_PAGES.get(page) or ext_labels.get(page, "Startseite"))
    title = title or (brand if page == "startseite" else f"{page_label} · {brand}")
    privacy = https_link(os.getenv("SAL_ARTIST_PRIVACY_URL", ""))
    privacy_link = f'<a href="{e(privacy)}" rel="noreferrer">Datenschutz</a>' if privacy else ""
    site_origin = https_link(os.getenv("SAL_PUBLIC_URL", "")).rstrip("/")
    suffix = "" if page == "startseite" else f"/{page}"
    canonical = canonical_url or (site_origin + (path or root + suffix) if site_origin else "")
    tags = f'<link rel="canonical" href="{e(canonical)}">' if canonical else ""
    if not legal:
        tags += f'<meta property="og:title" content="{e(title)}">'
        if canonical:
            tags += f'<meta property="og:url" content="{e(canonical)}">'
        if description:
            tags += f'<meta name="description" content="{e(description)}"><meta property="og:description" content="{e(description)}">'
        if image and (image.startswith("https://") or site_origin):
            tags += f'<meta property="og:image" content="{e(image if image.startswith("https://") else site_origin + image)}">'
    if extra_head_meta:
        tags += extra_head_meta
    script = '<script src="/artist-website/ui.js" defer></script><script src="/artist-website/player.js" defer></script>' if artist else ''
    if nav_html:
        nav = f'<nav aria-label="Website">{nav_html}</nav>'
    else:
        menu = []
        for key in (menu_order if artist else ("news",)):
            href = (root or "/") if key == "startseite" else f"{root}/{key}"
            active = ' aria-current="page"' if page == key else ""
            menu.append(f'<a href="{href}"{active}>{MENU_PAGES[key]}</a>')
        nav = f'<nav aria-label="Website">{"".join(menu)}</nav>'
    imprint = f"{root}/impressum" if artist else CENTRAL_IMPRINT
    _custom_footer_links = None
    if artist and getattr(artist, "id", None) and _db_session is not None:
        try:
            from modules.artist_website_ext.common import build_footer_links_html
            _custom_footer_links = build_footer_links_html(_db_session, int(artist.id), root or "", imprint, privacy)
        except Exception:
            try:
                _db_session.rollback()
            except Exception:
                pass
            _custom_footer_links = None
    frame_policy = (
        "'self' https://www.youtube-nocookie.com https://www.youtube.com https://player.vimeo.com https:"
        if (allow_frames or page in ("videos", "news", "news_post"))
        else "'none'"
    )
    contact_link = '<button type="button" class="footer-contact" data-front-contact>Kontakt</button>' if contact_popup else ''
    popup = contact_popup or ''
    if live_info and artist:
        brand_href = live_info.get("live_url") or (root or "/")
        brand_cls = "brand is-live-brand"
        brand_live_pill = '<span class="sal-nav-live-pill">● LIVE</span>'
        brand_extra = ' target="_blank" rel="noopener noreferrer"'
    else:
        brand_href = (root or "/") if artist else "/news"
        brand_cls = "brand"
        brand_live_pill = ""
        brand_extra = ""
    header_cls = "site-nav has-header-banner" if banner_html else "site-nav"
    html = f"""<!doctype html><html lang="de"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>{e(title)}</title>
{tags}<style>{STYLE}{EXTENSIONS_PUBLIC_CSS}{account_css}{extra_style}</style>{script}</head><body class="{'has-live-stream' if (live_info and artist) else ''}"><div class="wrap">
{banner_html}
<header class="{header_cls}"><a class="{brand_cls}" href="{brand_href}"{brand_extra}>{f'<img src="{e(logo)}" alt="">' if logo else ''}{e(brand)}{brand_live_pill}</a>{nav}{account_html}</header>
<main>{live_stage_html}{content}</main>
<footer><span>{"Vertreten durch SAL Agency" if artist else brand}</span><div>{_custom_footer_links if _custom_footer_links is not None else f'<a href="{imprint}">Impressum</a>{contact_link}{privacy_link}'}</div></footer>
{popup}{account_modal_html}
{('<section class="site-player" data-site-player hidden aria-label="Musikplayer"><strong data-player-title></strong><div class="player-controls"><button type="button" data-player-prev aria-label="Vorheriger Titel" title="Vorheriger Titel">⏮</button><button type="button" data-player-back aria-label="10 Sekunden zurück" title="10 Sekunden zurück">−10</button><button type="button" data-player-forward aria-label="10 Sekunden vorspulen" title="10 Sekunden vorspulen">+10</button><button type="button" data-player-next aria-label="Nächster Titel" title="Nächster Titel">⏭</button><button type="button" data-player-repeat aria-label="Wiederholung aus" aria-pressed="false" title="Wiederholung aus">↻</button></div><audio controls preload="none"></audio><button type="button" data-player-close aria-label="Player schließen" title="Player schließen">✕</button><span role="status" data-player-status></span></section>' if artist else '')}
</div></body></html>"""
    return HTMLResponse(html, status_code=status, headers={
        "Cache-Control": "no-store", "Referrer-Policy": "same-origin", "X-Content-Type-Options": "nosniff",
        "Content-Security-Policy": "default-src 'none'; connect-src 'self'; img-src 'self' https:; media-src 'self' https:; "
        f"script-src 'self'; style-src 'unsafe-inline'; frame-src {frame_policy}; "
        "form-action 'self'; base-uri 'none'; frame-ancestors 'none'",
    })


def website_release_day(*values):
    days = []
    for value in values:
        try:
            days.append(date.fromisoformat(str(value)))
        except (ValueError, TypeError):
            pass
    return max(days, default=None)


def website_release_iso(day):
    return datetime.combine(day, datetime_time.min, tzinfo=ZoneInfo("Europe/Berlin")).isoformat() if day else ""


def release_section(releases):
    if not releases:
        return ""
    cards = []
    payload_list = []
    for idx, release in enumerate(releases):
        raw_cover = release.get("cover", "")
        cover = raw_cover if (isinstance(raw_cover, str) and raw_cover.startswith("/")) else https_link(raw_cover)
        cover_tag = (
            f'<img class="release-cover" src="{e(cover)}" alt="{e(release["title"])}" loading="lazy">'
            if cover else '<span class="release-cover-fallback" aria-hidden="true">♫</span>'
        )
        released = release.get("date") or ""
        try:
            date_fmt = f"{date.fromisoformat(released):%d.%m.%Y}" if released else ""
        except ValueError:
            date_fmt = released
        day = website_release_day(released)
        pending = bool(day and day > datetime.now(ZoneInfo("Europe/Berlin")).date())
        link = https_link(release.get("link") or "")
        tracks_data = []
        for track in (release.get("tracks") or []):
            source = str(track.get("src") or "")
            track_day = website_release_day(released, track.get("date"))
            locked = bool(track_day and track_day > datetime.now(ZoneInfo("Europe/Berlin")).date())
            if locked or not source or source.startswith("/") or https_link(source):
                tracks_data.append({"title": str(track.get("title") or "Track"), "src": "" if locked else source, "release_at": website_release_iso(track_day)})
        t_cnt = len(tracks_data)
        cnt_lbl = f'{t_cnt} Titel' if t_cnt else ''
        feat_pill = '<span class="release-featured-pill">★ Ausgewählt</span>' if release.get("featured") else ''
        play_badge = "🔒" if pending or release.get("technical") else "▶"
        cards.append(
            f'<button type="button" class="release-card" data-release-open="{idx}" aria-haspopup="dialog">'
            f'<div class="release-card-thumb">{cover_tag}<span class="release-play-badge" aria-hidden="true">{play_badge}</span></div>'
            f'<div class="release-card-body">'
            f'<p class="release-meta"><strong>{e(release["label"])}</strong>{feat_pill}{(" · " + e(cnt_lbl)) if cnt_lbl else ""}</p>'
            f'<h3>{e(release["title"])}</h3>'
            + (f'<p class="release-scheduled">Release am {e(date_fmt)}</p>' if pending else (f'<p class="release-meta">{e(date_fmt)}</p>' if date_fmt else ''))
            + '</div></button>'
        )
        payload_list.append({
            "label": str(release.get("label") or "Release"),
            "title": str(release.get("title") or "Release"),
            "date": date_fmt,
            "cover": cover,
            "link": link if release.get("technical") or not pending else "",
            "release_at": website_release_iso(day),
            "description": str(release.get("description") or ""),
            "featured": bool(release.get("featured")),
            "tracks": tracks_data,
        })
    data_json = json.dumps(payload_list, ensure_ascii=False).replace("<", "\\u003c")
    modal = (
        '<div class="release-modal" data-release-modal hidden role="dialog" aria-modal="true" aria-label="Album-Player">'
        '<div class="release-modal-box">'
        '<div class="release-modal-left"><div class="release-modal-head">'
        '<div class="release-modal-cover" data-rm-cover><span aria-hidden="true">♫</span></div>'
        '<div class="release-modal-info">'
        '<p class="release-meta" data-rm-meta></p>'
        '<h3 data-rm-title></h3>'
        '<div class="release-modal-actions">'
        '<button type="button" class="button" data-rm-play-all>▶ Album abspielen</button>'
        '<a class="release-out" data-rm-ext hidden rel="noreferrer" target="_blank">Zum Release ↗</a>'
        '</div></div></div>'
        '<div data-rm-countdown class="release-scheduled" hidden></div>'
        '<div data-rm-description class="release-description"></div></div>'
        '<button type="button" class="release-modal-close" data-rm-close aria-label="Schließen">✕</button>'
        '<div class="release-modal-right"><h4 style="margin:0 0 10px;color:var(--muted);font-size:.85rem;text-transform:uppercase;letter-spacing:.08em">Titelliste</h4>'
        '<ul class="release-tracks" data-rm-tracks></ul></div>'
        '</div></div>'
        f'<script type="application/json" data-releases-json>{data_json}</script>'
    )
    return f'<section class="section" id="releases"><h2>Releases</h2><div class="release-grid">{"".join(cards)}</div>{modal}</section>'


def formatting_editor(body):
    buttons = (
        ("bold", "Fett"), ("italic", "Kursiv"), ("underline", "Unterstrichen"), ("strikeThrough", "Durchgestrichen"),
        ("insertUnorderedList", "Aufzählung"), ("insertOrderedList", "Nummerierte Liste"),
        ("createLink", "Link"), ("unlink", "Link entfernen"), ("removeFormat", "Formatierung entfernen"),
        ("undo", "Rückgängig"), ("redo", "Wiederholen"),
    )
    icons = {"bold": "<strong>B</strong>", "italic": "<em>I</em>", "underline": "<u>U</u>",
             "strikeThrough": "<s>S</s>", "insertUnorderedList": "☷", "insertOrderedList": "1.",
             "createLink": "↗", "unlink": "⊘", "removeFormat": "T×", "undo": "↶", "redo": "↷"}
    tools = "".join(f'<button type="button" data-format="{key}" title="{e(label)}" aria-label="{e(label)}">{icons[key]}</button>' for key, label in buttons)
    return (
        '<style>.artist-editor [hidden]{display:none!important}'
        '.artist-editor{border:1px solid #c3c4c7;border-radius:4px;overflow:hidden;background:#fff;box-shadow:0 1px 2px #0000000d}'
        '.artist-editor-heading{padding:10px 14px;background:#fff;color:#1e1e1e;font-weight:600;border-bottom:1px solid #e2e4e7}'
        '.artist-editor-tools{display:flex;flex-wrap:wrap;align-items:center;gap:3px;margin:0;padding:8px 10px;background:#fff;border-bottom:1px solid #dcdcde}'
        '.artist-editor-tools button{min-width:36px;height:36px;padding:5px 8px;background:#fff;color:#1e1e1e;border:1px solid transparent;border-radius:3px;font-size:16px;line-height:1.3}'
        '.artist-editor-tools button:hover,.artist-editor-tools button:focus-visible{background:#f0f0f1;border-color:#2271b1;outline:0}.artist-editor-tools select{width:auto;min-width:140px;height:36px;background:#fff;color:#1e1e1e;border:1px solid #8c8f94}.artist-editor-surface{min-height:380px;'
        'padding:32px clamp(20px,5vw,64px);border:0;overflow-wrap:anywhere;color:#1e1e1e;line-height:1.75;font-size:16px}'
        '.artist-editor-surface:focus{outline:2px solid #2271b1;outline-offset:-2px}.artist-editor-surface:empty:before{content:"Hier schreiben …";color:#757575;pointer-events:none}'
        '.artist-editor-surface ul,.artist-editor-surface ol{padding-inline-start:2em}</style>'
        '<div class="artist-editor" data-page-editor><label for="page-body">Seiteninhalt</label>'
        f'<textarea id="page-body" name="body" rows="12" maxlength="{CONTENT_LIMIT}">{e(body)}</textarea>'
        '<div class="artist-editor-heading">Visueller Editor</div>'
        '<div class="artist-editor-tools" role="group" aria-label="Text formatieren" hidden>'
        '<select aria-label="Absatzformat" data-format-block>'
        '<option value="">Absatzformat</option><option value="p">Absatz</option>'
        '<option value="h2">Überschrift 2</option><option value="h3">Überschrift 3</option>'
        '<option value="h4">Überschrift 4</option><option value="blockquote">Zitat</option></select>'
        f'{tools}</div><div class="artist-editor-surface" contenteditable="true" '
        'role="textbox" aria-label="Seiteninhalt" aria-multiline="true" hidden></div></div>'
        '<script src="/artist-website/ui.js" defer></script>'
    )


def install_artist_website(app, base, get_db, portal_page, Artist, ArtistProfile, ArtistContent,
                           artist_link_lists, link_labels, uploads_dir, account, admin, prepare_image, User, current_user, set_session_cookie):
    from modules.agency_website_news import install_website_news

    class ArtistWebsite(base):
        __tablename__ = "agency_artist_websites"
        artist_id = Column(Integer, ForeignKey(Artist.id, ondelete="CASCADE"), primary_key=True)
        slug = Column(String(64), nullable=False, unique=True)
        contact_email = Column(String(254), nullable=False, default="")
        published = Column(Boolean, nullable=False, default=False)
        primary_domain = Column(String(253), nullable=False, default="")
        alias_domains = Column(Text, nullable=False, default="")
        website_theme = Column(String(40), nullable=False, default="standard", server_default="standard")

    class WebsitePage(base):
        __tablename__ = "agency_artist_website_pages"
        artist_id = Column(Integer, ForeignKey(Artist.id, ondelete="CASCADE"), primary_key=True)
        page = Column(String(16), primary_key=True)
        body = Column(Text, nullable=False, default="")
        video_urls = Column(Text, nullable=False, default="")

    class WebsiteMenu(base):
        __tablename__ = "agency_artist_website_menus"
        artist_id = Column(Integer, ForeignKey(Artist.id, ondelete="CASCADE"), primary_key=True)
        page_order = Column(String(128), nullable=False)

    class WebsiteModules(base):
        __tablename__ = "agency_artist_website_modules"
        artist_id = Column(Integer, ForeignKey(Artist.id, ondelete="CASCADE"), primary_key=True)
        enabled_modules = Column(String(256), nullable=False, default=",".join(DEFAULT_ENABLED_MODULES))

    class ArtistPhotoAlbum(base):
        __tablename__ = "agency_artist_photo_albums"
        id = Column(Integer, primary_key=True)
        artist_id = Column(Integer, ForeignKey(Artist.id, ondelete="CASCADE"), nullable=False, index=True)
        title = Column(String(160), nullable=False)
        description = Column(Text, nullable=False, default="")
        cover_filename = Column(String(120), nullable=False, default="")
        position = Column(Integer, nullable=False, default=0)
        published = Column(Boolean, nullable=False, default=True)
        created_at = Column(String(32), nullable=False, default="")

    class ArtistPhoto(base):
        __tablename__ = "agency_artist_photos"
        id = Column(Integer, primary_key=True)
        album_id = Column(Integer, ForeignKey("agency_artist_photo_albums.id", ondelete="CASCADE"), nullable=False, index=True)
        artist_id = Column(Integer, ForeignKey(Artist.id, ondelete="CASCADE"), nullable=False, index=True)
        filename = Column(String(120), nullable=False)
        caption = Column(String(250), nullable=False, default="")
        position = Column(Integer, nullable=False, default=0)
        created_at = Column(String(32), nullable=False, default="")

    class ArtistVideoCategory(base):
        __tablename__ = "agency_artist_video_categories"
        id = Column(Integer, primary_key=True)
        artist_id = Column(Integer, ForeignKey(Artist.id, ondelete="CASCADE"), nullable=False, index=True)
        name = Column(String(100), nullable=False)
        cover_filename = Column(String(120), nullable=False, default="")
        position = Column(Integer, nullable=False, default=0)
        __table_args__ = (UniqueConstraint("artist_id", "name", name="uq_artist_video_category_name"),)

    class ArtistWebsiteMusicSelection(base):
        __tablename__ = "agency_artist_website_music_selection"
        artist_id = Column(Integer, ForeignKey(Artist.id, ondelete="CASCADE"), primary_key=True)
        selected_album_ids = Column(Text, nullable=False, default="")
        selected_track_ids = Column(Text, nullable=False, default="")
        show_all = Column(Boolean, nullable=False, default=True)
        featured_album_id = Column(Integer, nullable=True)
        show_technical = Column(Boolean, nullable=False, default=False)

    class ArtistWebsiteMailSettings(base):
        __tablename__ = "agency_artist_website_mail_settings"
        artist_id = Column(Integer, ForeignKey(Artist.id, ondelete="CASCADE"), primary_key=True)
        mode = Column(String(16), nullable=False, default="default")  # default | sal_mail | external
        sal_mailbox = Column(String(254), nullable=False, default="")
        sal_password_encrypted = Column(LargeBinary, nullable=True)
        smtp_host = Column(String(255), nullable=False, default="")
        smtp_port = Column(Integer, nullable=False, default=587)
        smtp_security = Column(String(16), nullable=False, default="starttls")
        smtp_username = Column(String(255), nullable=False, default="")
        smtp_password_encrypted = Column(LargeBinary, nullable=True)
        from_email = Column(String(254), nullable=False, default="")
        from_name = Column(String(120), nullable=False, default="")

    class ArtistWebsiteVideo(base):
        __tablename__ = "agency_artist_website_videos"
        id = Column(Integer, primary_key=True)
        artist_id = Column(Integer, ForeignKey(Artist.id, ondelete="CASCADE"), nullable=False, index=True)
        category_id = Column(Integer, ForeignKey("agency_artist_video_categories.id", ondelete="SET NULL"), nullable=True, index=True)
        title = Column(String(180), nullable=False, default="")
        source_type = Column(String(24), nullable=False, default="sal_video")
        source_url = Column(String(2048), nullable=False, default="")
        sal_video_id = Column(String(64), nullable=False, default="")
        thumbnail_url = Column(String(1024), nullable=False, default="")
        position = Column(Integer, nullable=False, default=0)
        created_at = Column(String(32), nullable=False, default="")

    class ArtistShop(base):
        __tablename__ = "agency_artist_shirtee"
        artist_id = Column(Integer, ForeignKey(Artist.id, ondelete="CASCADE"), primary_key=True)
        encrypted_key = Column(LargeBinary, nullable=True)

    class ArtistSpreadconnect(base):
        __tablename__ = "agency_artist_spreadconnect"
        artist_id = Column(Integer, ForeignKey(Artist.id, ondelete="CASCADE"), primary_key=True)
        encrypted_key = Column(LargeBinary, nullable=True)
        api_base = Column(String(255), nullable=False, default="https://rest.spod.com")

    class ArtistShopCategory(base):
        __tablename__ = "agency_artist_shop_categories"
        id = Column(Integer, primary_key=True)
        artist_id = Column(Integer, ForeignKey(Artist.id, ondelete="CASCADE"), nullable=False, index=True)
        name = Column(String(100), nullable=False)
        position = Column(Integer, nullable=False, default=0)
        __table_args__ = (UniqueConstraint("artist_id", "name", name="uq_artist_shop_category_name"),)

    class ArtistShopProduct(base):
        __tablename__ = "agency_artist_shop_products"
        id = Column(Integer, primary_key=True)
        artist_id = Column(Integer, ForeignKey(Artist.id, ondelete="CASCADE"), nullable=False, index=True)
        category_id = Column(Integer, ForeignKey("agency_artist_shop_categories.id", ondelete="SET NULL"), nullable=True)
        article_number = Column(Integer, nullable=False)
        sku = Column(String(64), nullable=False, unique=True)
        name = Column(String(180), nullable=False)
        description = Column(Text, nullable=False, default="")
        image = Column(LargeBinary, nullable=True)
        external_image_url = Column(String(1024), nullable=False, default="")
        price = Column(Numeric(10, 2), nullable=False, default=0)
        stock = Column(Integer, nullable=True)
        fulfillment = Column(String(32), nullable=False, default="manual")
        shirtee_sku = Column(String(128), nullable=False, default="")
        spreadconnect_sku = Column(String(128), nullable=False, default="")
        spreadconnect_article_id = Column(String(64), nullable=False, default="")
        active = Column(Boolean, nullable=False, default=True)
        __table_args__ = (UniqueConstraint("artist_id", "article_number", name="uq_artist_shop_article_number"),)

    class ArtistShopCheckoutSettings(base):
        __tablename__ = "agency_artist_shop_checkout_settings"
        artist_id = Column(Integer, ForeignKey(Artist.id, ondelete="CASCADE"), primary_key=True)
        bank_details = Column(Text, nullable=False, default="")
        paypal_client_id = Column(String(255), nullable=False, default="")
        paypal_secret_encrypted = Column(LargeBinary, nullable=True)
        paypal_mode = Column(String(12), nullable=False, default="sandbox")
        paypal_enabled = Column(Boolean, nullable=False, default=True)
        bank_enabled = Column(Boolean, nullable=False, default=True)
        shipping_flat = Column(Numeric(10, 2), nullable=False, default=0)
        free_shipping_from = Column(Numeric(10, 2), nullable=True)

    class ArtistShopCustomer(base):
        __tablename__ = "agency_artist_shop_customers"
        id = Column(Integer, primary_key=True)
        artist_id = Column(Integer, ForeignKey(Artist.id, ondelete="CASCADE"), nullable=False, index=True)
        email = Column(String(254), nullable=False, index=True)
        password_hash = Column(String(255), nullable=False, default="")
        name = Column(String(180), nullable=False, default="")
        created_at = Column(String(32), nullable=False, default="")
        __table_args__ = (UniqueConstraint("artist_id", "email", name="uq_artist_shop_customer_email"),)

    class ArtistShopOrder(base):
        __tablename__ = "agency_artist_shop_orders"
        id = Column(Integer, primary_key=True)
        artist_id = Column(Integer, ForeignKey(Artist.id, ondelete="CASCADE"), nullable=False, index=True)
        customer_id = Column(Integer, ForeignKey("agency_artist_shop_customers.id", ondelete="SET NULL"), nullable=True)
        portal_user_id = Column(Integer, ForeignKey(User.id, ondelete="SET NULL"), nullable=True)
        order_number = Column(String(48), nullable=False, unique=True)
        customer_email = Column(String(254), nullable=False)
        customer_name = Column(String(180), nullable=False, default="")
        billing_address = Column(Text, nullable=False, default="")
        shipping_address = Column(Text, nullable=False, default="")
        payment_method = Column(String(16), nullable=False)
        payment_status = Column(String(32), nullable=False, default="open")
        payment_reference = Column(String(128), nullable=False, default="")
        spreadconnect_order_id = Column(String(128), nullable=False, default="")
        order_status = Column(String(32), nullable=False, default="new")
        total = Column(Numeric(10, 2), nullable=False, default=0)
        created_at = Column(String(32), nullable=False, default="")

    class ShopOrderNote(base):
        __tablename__ = "agency_artist_shop_order_notes"
        id = Column(Integer, primary_key=True)
        order_id = Column(Integer, ForeignKey("agency_artist_shop_orders.id", ondelete="CASCADE"), nullable=False, index=True)
        author = Column(String(180), nullable=False)
        body = Column(Text, nullable=False)
        created_at = Column(String(32), nullable=False)

    class ArtistShopOrderItem(base):
        __tablename__ = "agency_artist_shop_order_items"
        id = Column(Integer, primary_key=True)
        order_id = Column(Integer, ForeignKey("agency_artist_shop_orders.id", ondelete="CASCADE"), nullable=False, index=True)
        product_id = Column(Integer, ForeignKey("agency_artist_shop_products.id", ondelete="SET NULL"), nullable=True)
        sku = Column(String(64), nullable=False)
        name = Column(String(180), nullable=False)
        description = Column(Text, nullable=False, default="")
        image = Column(LargeBinary, nullable=True)
        quantity = Column(Integer, nullable=False, default=1)
        unit_price = Column(Numeric(10, 2), nullable=False, default=0)

    class ArtistInvoiceSettings(base):
        __tablename__ = "agency_artist_invoice_settings"
        artist_id = Column(Integer, ForeignKey(Artist.id, ondelete="CASCADE"), primary_key=True)
        logo = Column(LargeBinary, nullable=True)
        company = Column(String(180), nullable=False, default="")
        address = Column(Text, nullable=False, default="")
        contact = Column(Text, nullable=False, default="")
        bank = Column(Text, nullable=False, default="")
        note = Column(Text, nullable=False, default="")
        show_images = Column(Boolean, nullable=False, default=True)
        show_description = Column(Boolean, nullable=False, default=True)
        product_rate = Column(Numeric(5, 2), nullable=False, default=0)
        shipping_rate = Column(Numeric(5, 2), nullable=False, default=0)
        fee_rate = Column(Numeric(5, 2), nullable=False, default=0)
        fee_name = Column(String(100), nullable=False, default="")
        fee = Column(Numeric(10, 2), nullable=False, default=0)
        voucher = Column(String(64), nullable=False, default="")
        discount = Column(Numeric(10, 2), nullable=False, default=0)

    class ArtistOrderInvoice(base):
        __tablename__ = "agency_artist_order_invoices"
        order_id = Column(Integer, ForeignKey(ArtistShopOrder.id, ondelete="CASCADE"), primary_key=True)
        pdf = Column(LargeBinary, nullable=False)

    _schema_ensured = {"done": False}

    def ensure_artist_website_schema(db, force: bool = False):
        """Stellt sicher, dass alle Tabellen/Spalten auch auf bestehenden PostgreSQL/SQLite-DBs vorhanden sind."""
        if _schema_ensured["done"] and not force:
            return
        bind = db.get_bind()
        try:
            base.metadata.create_all(bind=bind)
        except Exception:
            pass
        ddl_stmts = (
            "ALTER TABLE agency_artist_shop_products ADD COLUMN IF NOT EXISTS category_id INTEGER",
            "ALTER TABLE agency_artist_shop_products ADD COLUMN IF NOT EXISTS description TEXT DEFAULT ''",
            "ALTER TABLE agency_artist_shop_products ADD COLUMN IF NOT EXISTS image BYTEA",
            "ALTER TABLE agency_artist_shop_products ADD COLUMN IF NOT EXISTS price NUMERIC(10,2) DEFAULT 0",
            "ALTER TABLE agency_artist_shop_products ADD COLUMN IF NOT EXISTS stock INTEGER",
            "ALTER TABLE agency_artist_shop_products ADD COLUMN IF NOT EXISTS fulfillment VARCHAR(32) DEFAULT 'manual'",
            "ALTER TABLE agency_artist_shop_products ALTER COLUMN fulfillment TYPE VARCHAR(32)",
            "ALTER TABLE agency_artist_shop_products ADD COLUMN IF NOT EXISTS shirtee_sku VARCHAR(128) DEFAULT ''",
            "ALTER TABLE agency_artist_shop_products ADD COLUMN IF NOT EXISTS external_image_url VARCHAR(1024) DEFAULT ''",
            "ALTER TABLE agency_artist_shop_products ADD COLUMN IF NOT EXISTS spreadconnect_sku VARCHAR(128) DEFAULT ''",
            "ALTER TABLE agency_artist_shop_products ADD COLUMN IF NOT EXISTS spreadconnect_article_id VARCHAR(64) DEFAULT ''",
            "ALTER TABLE agency_artist_shop_products ADD COLUMN IF NOT EXISTS active BOOLEAN DEFAULT TRUE",
            "UPDATE agency_artist_shop_products SET description = COALESCE(description, ''), external_image_url = COALESCE(external_image_url, ''), shirtee_sku = COALESCE(shirtee_sku, ''), spreadconnect_sku = COALESCE(spreadconnect_sku, ''), spreadconnect_article_id = COALESCE(spreadconnect_article_id, ''), fulfillment = COALESCE(NULLIF(fulfillment, ''), 'manual') WHERE description IS NULL OR external_image_url IS NULL OR shirtee_sku IS NULL OR spreadconnect_sku IS NULL OR spreadconnect_article_id IS NULL OR fulfillment IS NULL OR fulfillment = ''",
            "ALTER TABLE agency_artist_spreadconnect ADD COLUMN IF NOT EXISTS api_base VARCHAR(255) DEFAULT 'https://rest.spod.com'",
            "ALTER TABLE agency_artist_shop_checkout_settings ADD COLUMN IF NOT EXISTS paypal_enabled BOOLEAN DEFAULT TRUE",
            "ALTER TABLE agency_artist_shop_checkout_settings ADD COLUMN IF NOT EXISTS bank_enabled BOOLEAN DEFAULT TRUE",
            "ALTER TABLE agency_artist_shop_checkout_settings ADD COLUMN IF NOT EXISTS shipping_flat NUMERIC(10,2) DEFAULT 0",
            "ALTER TABLE agency_artist_shop_checkout_settings ADD COLUMN IF NOT EXISTS free_shipping_from NUMERIC(10,2)",
            "ALTER TABLE agency_artist_shop_orders ADD COLUMN IF NOT EXISTS payment_reference VARCHAR(128) DEFAULT ''",
            "ALTER TABLE agency_artist_shop_orders ADD COLUMN IF NOT EXISTS spreadconnect_order_id VARCHAR(128) DEFAULT ''",
            "ALTER TABLE agency_artist_shop_orders ADD COLUMN IF NOT EXISTS order_status VARCHAR(32) DEFAULT 'new'",
            "ALTER TABLE agency_artist_shop_orders ADD COLUMN IF NOT EXISTS customer_name VARCHAR(180) DEFAULT ''",
            "ALTER TABLE agency_artist_shop_orders ADD COLUMN IF NOT EXISTS billing_address TEXT DEFAULT ''",
            "ALTER TABLE agency_artist_shop_orders ADD COLUMN IF NOT EXISTS shipping_address TEXT DEFAULT ''",
            "ALTER TABLE agency_artist_shop_order_items ADD COLUMN IF NOT EXISTS description TEXT DEFAULT ''",
            "ALTER TABLE agency_artist_shop_order_items ADD COLUMN IF NOT EXISTS image BYTEA",
            "ALTER TABLE agency_artist_photo_albums ADD COLUMN IF NOT EXISTS cover_filename VARCHAR(120) DEFAULT ''",
            "ALTER TABLE agency_artist_video_categories ADD COLUMN IF NOT EXISTS cover_filename VARCHAR(120) DEFAULT ''",
            "ALTER TABLE agency_artist_websites ADD COLUMN IF NOT EXISTS primary_domain VARCHAR(253) DEFAULT ''",
            "ALTER TABLE agency_artist_websites ADD COLUMN IF NOT EXISTS alias_domains TEXT DEFAULT ''",
            "ALTER TABLE agency_artist_websites ADD COLUMN IF NOT EXISTS website_theme VARCHAR(40) DEFAULT 'standard'",
            "ALTER TABLE agency_artist_website_music_selection ADD COLUMN IF NOT EXISTS featured_album_id INTEGER",
            "ALTER TABLE agency_artist_website_music_selection ADD COLUMN IF NOT EXISTS show_technical BOOLEAN NOT NULL DEFAULT FALSE",
            "UPDATE agency_artist_websites SET primary_domain = COALESCE(primary_domain, ''), alias_domains = COALESCE(alias_domains, '') WHERE primary_domain IS NULL OR alias_domains IS NULL",
        )
        try:
            with bind.connect() as conn:
                for stmt in ddl_stmts:
                    try:
                        conn.execute(text(stmt))
                        conn.commit()
                    except Exception:
                        try:
                            conn.rollback()
                        except Exception:
                            pass
            _schema_ensured["done"] = True
        except Exception:
            logging.getLogger(__name__).exception("ensure_artist_website_schema failed")

    def shop_cipher():
        secret = os.getenv("SAL_SHIRTEE_STORAGE_SECRET", "").strip() or os.getenv("SECRET_SALT", "").strip()
        if len(secret) < 16:
            raise HTTPException(503, "SAL_SHIRTEE_STORAGE_SECRET oder SECRET_SALT muss auf dem Server konfiguriert sein.")
        key = hmac.new(secret.encode(), b"sal-artist-shirtee-v1", hashlib.sha256).digest()
        return Fernet(base64.urlsafe_b64encode(key))

    def artist_photos_dir() -> Path:
        root = Path(uploads_dir) / "artist_photos"
        root.mkdir(parents=True, exist_ok=True)
        return root

    def active_modules(db, artist_id) -> tuple[str, ...]:
        row = db.get(WebsiteModules, artist_id)
        return parse_enabled_modules(row.enabled_modules if row else None)

    def artist_shirtee_key(db, artist_id) -> tuple[str, str]:
        """Liefert (api_key, quelle 'artist'|'global'|'')."""
        shop = db.get(ArtistShop, artist_id)
        if shop and shop.encrypted_key:
            try:
                val = shop_cipher().decrypt(shop.encrypted_key).decode("ascii").strip()
                if val:
                    return val, "artist"
            except (InvalidToken, UnicodeError, HTTPException):
                pass
        global_key = os.getenv("SAL_SHIRTEE_API_KEY", "").strip()
        if global_key:
            return global_key, "global"
        return "", ""

    def artist_spreadconnect_config(db, artist_id) -> tuple[str, str, str]:
        """Liefert (api_key, api_base, quelle 'artist'|'global'|'')."""
        row = db.get(ArtistSpreadconnect, artist_id)
        base_url = (row.api_base if row and row.api_base in ALLOWED_SPREADCONNECT_BASES else "https://rest.spod.com")
        if row and row.encrypted_key:
            try:
                val = shop_cipher().decrypt(row.encrypted_key).decode("ascii").strip()
                if val:
                    return val, base_url, "artist"
            except (InvalidToken, UnicodeError, HTTPException):
                pass
        global_key = os.getenv("SAL_SPREADCONNECT_API_KEY", "").strip()
        if global_key:
            return global_key, base_url, "global"
        return "", base_url, ""

    def shop_signing_key():
        # Reuse the deployment secret, never a browser supplied value, for cart and customer sessions.
        secret = os.getenv("SAL_SHIRTEE_STORAGE_SECRET", "").strip() or os.getenv("SECRET_SALT", "").strip()
        if len(secret) < 32:
            raise HTTPException(503, "Der Shop benötigt SAL_SHIRTEE_STORAGE_SECRET mit mindestens 32 Zeichen.")
        return hmac.new(secret.encode(), b"sal-artist-shop-session-v1", hashlib.sha256).digest()

    def signed_payload(payload):
        encoded = base64.urlsafe_b64encode(json.dumps(payload, separators=(",", ":")).encode()).decode().rstrip("=")
        signature = hmac.new(shop_signing_key(), encoded.encode(), hashlib.sha256).hexdigest()
        return f"{encoded}.{signature}"

    def read_signed_payload(value):
        if not value or "." not in value:
            return None
        encoded, signature = value.rsplit(".", 1)
        expected = hmac.new(shop_signing_key(), encoded.encode(), hashlib.sha256).hexdigest()
        if not signature.isascii() or not hmac.compare_digest(signature, expected):
            return None
        try:
            return json.loads(base64.urlsafe_b64decode(encoded + "=" * (-len(encoded) % 4)))
        except (ValueError, UnicodeError, json.JSONDecodeError):
            return None

    def cart_cookie_name(artist_id):
        return f"sal_artist_cart_{artist_id}"

    def get_cart(request, artist_id):
        payload = read_signed_payload(request.cookies.get(cart_cookie_name(artist_id), "")) or {}
        items = payload.get("items", {}) if isinstance(payload, dict) else {}
        if not isinstance(items, dict):
            return {}
        cart = {}
        for product_id, quantity in items.items():
            try:
                product_id, quantity = int(product_id), int(quantity)
            except (TypeError, ValueError):
                continue
            if product_id > 0 and 0 < quantity <= 99:
                cart[product_id] = quantity
        return cart

    def set_cart_cookie(response, artist_id, cart):
        response.set_cookie(cart_cookie_name(artist_id), signed_payload({"items": cart}), max_age=30 * 86400,
                            httponly=True, samesite="lax", secure=bool(os.getenv("SAL_PUBLIC_URL", "").startswith("https://")))

    def customer_cookie_name(artist_id):
        return f"sal_artist_customer_{artist_id}"

    def shop_customer(request, db, artist_id):
        payload = read_signed_payload(request.cookies.get(customer_cookie_name(artist_id), ""))
        if not isinstance(payload, dict) or payload.get("artist") != artist_id:
            return None
        try:
            customer_id = int(payload.get("id"))
        except (TypeError, ValueError):
            return None
        customer = db.get(ArtistShopCustomer, customer_id)
        if not customer or customer.artist_id != artist_id or payload.get("stamp") != customer.password_hash[-24:]:
            return None
        return customer

    def set_customer_cookie(response, artist_id, customer):
        set_payload = {"artist": artist_id, "id": customer.id, "stamp": customer.password_hash[-24:]}
        response.set_cookie(customer_cookie_name(artist_id), signed_payload(set_payload), max_age=90 * 86400,
                            httponly=True, samesite="lax", secure=bool(os.getenv("SAL_PUBLIC_URL", "").startswith("https://")))

    def order_cookie_name(artist_id):
        return f"sal_artist_order_{artist_id}"

    def set_order_cookie(response, artist_id, order_number):
        response.set_cookie(order_cookie_name(artist_id), signed_payload({"order": order_number}), max_age=90 * 86400,
                            httponly=True, samesite="lax", secure=bool(os.getenv("SAL_PUBLIC_URL", "").startswith("https://")))

    def has_order_cookie(request, artist_id, order_number):
        payload = read_signed_payload(request.cookies.get(order_cookie_name(artist_id), ""))
        return isinstance(payload, dict) and payload.get("order") == order_number

    def shop_identity(request, db, artist_id):
        # Portal accounts work without being copied into a separate customer database.
        portal_user = current_user(request, db)
        customer = shop_customer(request, db, artist_id)
        if customer:
            return customer, None
        if not portal_user:
            session = read_signed_payload(request.cookies.get(f"sal_shop_portal_{artist_id}", "")) or {}
            if session.get("purpose") == "shop-session" and session.get("artist") == artist_id and session.get("exp", 0) > time.time():
                portal_user = db.get(User, session["uid"])
        return None, portal_user

    def euro(value):
        return f"{Decimal(value):.2f} €".replace(".", ",")

    def shop_cart_lines(request, db, artist_id):
        cart = get_cart(request, artist_id)
        if not cart:
            return [], Decimal("0.00")
        products = db.query(ArtistShopProduct).filter(ArtistShopProduct.artist_id == artist_id,
                                                       ArtistShopProduct.active.is_(True),
                                                       ArtistShopProduct.id.in_(tuple(cart))).all()
        found = {product.id: product for product in products}
        lines = [(found[product_id], quantity) for product_id, quantity in cart.items() if product_id in found]
        return lines, sum((Decimal(product.price or 0) * quantity for product, quantity in lines), Decimal("0.00"))

    def public_origin(request: Request) -> str:
        proto = (request.headers.get("x-forwarded-proto") or request.url.scheme or "https").split(",")[0].strip()
        host = (request.headers.get("x-forwarded-host") or request.headers.get("host") or request.url.netloc or "").split(",")[0].strip()
        if host:
            return f"{proto}://{host}".rstrip("/")
        env_url = https_link(os.getenv("SAL_ARTIST_PUBLIC_URL") or os.getenv("SAL_PUBLIC_URL", "")).rstrip("/")
        return env_url

    def shop_shipping_cost(settings, subtotal: Decimal) -> Decimal:
        if not settings:
            return Decimal("0.00")
        flat = Decimal(settings.shipping_flat or 0)
        if flat <= 0:
            return Decimal("0.00")
        free_from = settings.free_shipping_from
        if free_from is not None and Decimal(free_from) > 0 and subtotal >= Decimal(free_from):
            return Decimal("0.00")
        return flat.quantize(Decimal("0.01"))

    def is_paypal_ready(settings) -> bool:
        return bool(
            settings
            and (settings.paypal_enabled is None or settings.paypal_enabled)
            and settings.paypal_client_id
            and settings.paypal_secret_encrypted
        )

    def paypal_token(settings) -> tuple[str, str]:
        if not settings or not settings.paypal_client_id or not settings.paypal_secret_encrypted:
            raise ValueError("PayPal ist noch nicht eingerichtet (Client-ID oder Secret fehlt).")
        try:
            secret = shop_cipher().decrypt(settings.paypal_secret_encrypted).decode()
            api = "https://api-m.paypal.com" if settings.paypal_mode == "live" else "https://api-m.sandbox.paypal.com"
            basic = base64.b64encode(f"{settings.paypal_client_id}:{secret}".encode()).decode()
            token_request = OutboundRequest(
                api + "/v1/oauth2/token",
                data=b"grant_type=client_credentials",
                headers={
                    "Authorization": "Basic " + basic,
                    "Content-Type": "application/x-www-form-urlencoded",
                    "Accept": "application/json",
                },
                method="POST",
            )
            with build_opener().open(token_request, timeout=15) as response:
                data = json.loads(response.read(1_048_576))
                access_token = data.get("access_token", "")
            if not access_token:
                raise ValueError("PayPal hat kein Zugriffstoken geliefert.")
            return api, access_token
        except HTTPError as error:
            raise ValueError(f"PayPal-Anmeldung abgelehnt (HTTP {error.code}). Bitte Client-ID, Secret und Modus (Sandbox/Live) prüfen.") from error
        except ValueError:
            raise
        except Exception as error:
            raise ValueError(f"PayPal-Verbindung fehlgeschlagen ({type(error).__name__}: {error})") from error

    def paypal_call(settings, path, payload=None):
        api, access_token = paypal_token(settings)
        data = json.dumps(payload).encode() if payload is not None else b"{}"
        req = OutboundRequest(
            api + path,
            data=data,
            headers={
                "Authorization": "Bearer " + access_token,
                "Content-Type": "application/json",
                "Accept": "application/json",
            },
            method="POST",
        )
        try:
            with build_opener().open(req, timeout=15) as response:
                return json.loads(response.read(1_048_576))
        except HTTPError as error:
            raise ValueError(f"PayPal-Anfrage fehlgeschlagen (HTTP {error.code}).") from error
        except Exception as error:
            raise ValueError(f"PayPal-Verbindung fehlgeschlagen ({type(error).__name__}).") from error

    @app.get("/artist-website/ui.js", include_in_schema=False)
    def artist_website_script():
        return FileResponse(WEBSITE_SCRIPT, media_type="application/javascript", headers={
            "Cache-Control": "no-cache", "X-Content-Type-Options": "nosniff",
        })

    @app.get("/artist-website/player.js", include_in_schema=False)
    def artist_player_script():
        return FileResponse(Path(__file__).with_name("agency_artist_player.js"), media_type="application/javascript",
                            headers={"Cache-Control": "no-cache", "X-Content-Type-Options": "nosniff"})

    @app.get("/artist-website/account-menu.js", include_in_schema=False)
    def artist_account_menu_script():
        return FileResponse(
            Path(__file__).parent / "artist_website_ext" / "account-menu.js",
            media_type="application/javascript",
            headers={"Cache-Control": "no-cache", "X-Content-Type-Options": "nosniff"},
        )

    _domain_cache = {"at": 0.0, "map": {}}

    def _invalidate_domain_cache():
        _domain_cache["at"] = 0.0

    def _get_artist_domain_map() -> dict[str, dict]:
        now = time.monotonic()
        if now - _domain_cache["at"] < 5.0:
            return _domain_cache["map"]
        mapping: dict[str, dict] = {}
        gen = get_db()
        try:
            db = next(gen)
            ensure_artist_website_schema(db)
            rows = db.query(ArtistWebsite).filter(ArtistWebsite.published.is_(True)).all()
            for r in rows:
                pd = normalize_domain_host(r.primary_domain)
                entry = {"artist_id": r.artist_id, "slug": r.slug, "primary_domain": pd}
                if pd:
                    mapping[pd] = entry
                for alias in re.split(r"[\s,;]+", r.alias_domains or ""):
                    ah = normalize_domain_host(alias)
                    if ah and ah not in mapping:
                        mapping[ah] = entry
        except Exception:
            pass
        finally:
            try:
                gen.close()
            except Exception:
                pass
        _domain_cache["map"] = mapping
        _domain_cache["at"] = now
        return mapping

    _SYSTEM_PREFIXES = (
        "/agency/", "/artist-website/", "/artist-links/", "/uploads/", "/internal/",
        "/api/", "/login", "/logout", "/SAL", "/media-", "/studio-obs", "/ds-vpath",
        "/favicon.ico", "/robots.txt", "/sitemap.xml", "/rss.xml", "/feed.xml",
        "/hub", "/seo/", "/admin", "/http-setup", "/download_cert",
    )

    class ArtistDomainRoutingMiddleware:
        def __init__(self, asgi_app):
            self.asgi_app = asgi_app

        async def __call__(self, scope, receive, send):
            if scope.get("type") == "http":
                raw_host = ""
                xfh = ""
                for hk, hv in scope.get("headers") or ():
                    kl = hk.lower()
                    if kl == b"x-forwarded-host":
                        xfh = hv.decode("latin-1", errors="ignore").split(",", 1)[0].strip()
                    elif kl == b"host":
                        raw_host = hv.decode("latin-1", errors="ignore")
                host = (xfh or raw_host).split(":", 1)[0].strip().lower().rstrip(".")
                path = scope.get("path", "/")
                if host and not path.startswith(_SYSTEM_PREFIXES):
                    info = _get_artist_domain_map().get(host)
                    if info:
                        scope["sal_custom_domain"] = {**info, "host": host}
                        slug = info["slug"]
                        if path == "/" or path == "":
                            scope["path"] = f"/@{slug}"
                        elif path.startswith("/@"):
                            # /@<artist_slug>... bleibt unverändert; /@<LINK_NAME>... bleibt als Link-Liste erhalten
                            pass
                        else:
                            scope["path"] = f"/@{slug}{path}"
            await self.asgi_app(scope, receive, send)

    app.add_middleware(ArtistDomainRoutingMiddleware)

    def site_root(request: Request | None, site) -> str:
        return public_root_for_request(request, site.slug, getattr(site, "primary_domain", "") or "")

    def site_canonical(site, suffix: str = "") -> str:
        pd = normalize_domain_host(getattr(site, "primary_domain", "") or "")
        if pd:
            return f"https://{pd}{suffix or '/'}"
        return ""

    def artist_record(db, artist_id):
        artist = db.get(Artist, artist_id)
        if artist is None:
            raise HTTPException(404)
        return artist

    def suggested_slug(db, artist):
        origin = slug_base(artist.name) or f"artist-{artist.id}"
        candidate = origin
        suffix = 2
        while db.query(ArtistWebsite.artist_id).filter(ArtistWebsite.slug == candidate, ArtistWebsite.artist_id != artist.id).first():
            candidate = f"{origin}-{suffix}"
            suffix += 1
        return candidate

    def published_site(db, slug):
        ensure_artist_website_schema(db)
        norm = slug.strip().lower()
        if len(norm) > 64 or not SLUG.fullmatch(norm):
            raise HTTPException(404)
        result = (db.query(ArtistWebsite, Artist).join(Artist, Artist.id == ArtistWebsite.artist_id)
                  .filter(func.lower(ArtistWebsite.slug) == norm, ArtistWebsite.published.is_(True)).first())
        if result is None:
            raise HTTPException(404)
        return result

    def draft_site_for_slug(db, slug):
        """Findet eine noch nicht veröffentlichte Künstlerwebsite oder einen passenden Künstler per Slug."""
        ensure_artist_website_schema(db)
        norm = slug.strip().lower()
        if len(norm) > 64 or not SLUG.fullmatch(norm):
            return None
        row = (db.query(ArtistWebsite, Artist).join(Artist, Artist.id == ArtistWebsite.artist_id)
               .filter(func.lower(ArtistWebsite.slug) == norm).first())
        if row is not None:
            return row
        for artist in db.query(Artist).all():
            if slug_base(artist.name or "") == norm:
                existing = db.get(ArtistWebsite, artist.id)
                if existing is not None:
                    return existing, artist
                stub = SimpleNamespace(
                    artist_id=artist.id,
                    slug=norm,
                    primary_domain="",
                    alias_domains="",
                    contact_email="",
                    published=False,
                )
                return stub, artist
        return None

    def menu_order(db, artist_id, *, include_disabled=False):
        settings = db.get(WebsiteMenu, artist_id)
        stored = settings.page_order.split(",") if settings else ()
        full = tuple(dict.fromkeys(key for key in (*stored, *MENU_PAGES) if key in MENU_PAGES))
        if include_disabled:
            return full
        enabled = set(active_modules(db, artist_id))
        return tuple(key for key in full if key in enabled)

    def render_public(db, artist, root, content, **options):
        if artist and getattr(artist, "id", None):
            try:
                from modules.artist_website_ext.common import ensure_all_extension_tables
                ensure_all_extension_tables(db)
            except Exception:
                try:
                    db.rollback()
                except Exception:
                    pass
        order = menu_order(db, artist.id) if artist else ("news",)
        artist_content = db.get(ArtistContent, artist.id) if artist else None
        profile = db.get(ArtistProfile, artist.id) if artist else None
        logo = f"{root}/bild" if artist_content and artist_content.image_kind else (https_link(profile.photo_url) if profile else "")
        cur_rel = options.pop("current_rel_path", "")
        chrome = get_public_chrome(
            db, artist, root,
            page=options.get("page", "startseite"),
            current_rel_path=cur_rel,
            default_logo=logo,
        )
        acct_css, acct_hdr, acct_mod = ("", "", "")
        if artist and getattr(artist, "id", None):
            acct_css, acct_hdr, acct_mod = get_header_account_chrome(db, int(artist.id), root, None, None)
            theme = getattr(db.get(ArtistWebsite, artist.id), "website_theme", "standard")
            if theme in THEMES:
                acct_css += THEMES[theme][2]
        allow_frames = bool(options.pop("allow_frames", False)) or bool(chrome["allow_frames"])
        return public_page(
            artist, root, content,
            menu_order=order,
            logo=logo,
            nav_html=chrome["nav_html"],
            banner_html=chrome["banner_html"],
            live_stage_html=chrome["live_stage_html"],
            live_info=chrome["live_info"],
            allow_frames=allow_frames,
            account_css=acct_css,
            account_html=acct_hdr,
            account_modal_html=acct_mod,
            _db_session=db,
            **options,
        )

    def can_manage(db, user, artist_id):
        return user.role == "admin" or artist_access(db, user, artist_id)

    def website_manager(artist_id: int, db=Depends(get_db), user=Depends(account)):
        ensure_artist_website_schema(db)
        if not can_manage(db, user, artist_id):
            raise HTTPException(403)
        return user

    def workspace(db, user, artist_id, active, title, body, notice):
        artist = artist_record(db, artist_id)
        path = f"/agency/artists/{artist_id}/website"
        profile = db.get(ArtistProfile, artist_id)
        content = db.get(ArtistContent, artist_id)

        def photo(candidate, candidate_profile, candidate_content):
            image_url = (f"/agency/artists/{candidate.id}/image" if candidate_content and candidate_content.image_kind
                         else (candidate_profile.photo_url if candidate_profile else ""))
            if image_url:
                logo = " is-logo" if candidate_content and candidate_content.image_kind == "logo" else ""
                return f'<img class="agency-artist-photo{logo}" alt="" src="{e(image_url)}">'
            initials = "".join(part[0] for part in candidate.name.split()[:2]).upper()
            return f'<span class="agency-artist-photo" aria-hidden="true">{e(initials)}</span>'

        candidates = [(candidate, candidate_profile, candidate_content)
                      for candidate, candidate_profile, candidate_content in
                      db.query(Artist, ArtistProfile, ArtistContent)
                      .outerjoin(ArtistProfile, Artist.id == ArtistProfile.artist_id)
                      .outerjoin(ArtistContent, Artist.id == ArtistContent.artist_id)
                      .order_by(Artist.name, Artist.id)
                      if can_manage(db, user, candidate.id)]
        choices = "".join(
            f'<a href="/agency/artists/{candidate.id}/website">{photo(candidate, candidate_profile, candidate_content)}'
            f'<span>{e(candidate.name)}</span></a>'
            for candidate, candidate_profile, candidate_content in candidates
        )
        picker = (f'<div class="artist-workspace-picker">{photo(artist, profile, content)}'
                  f'<details><summary>{e(artist.name)} · Künstler auswählen</summary><div>{choices}</div></details></div>')

        artist_items = [("profile", "Artist Profile", f"/agency/artists?section=profile&artist_id={artist_id}")]
        if can_manage(db, user, artist_id):
            artist_items.extend((("edit-profile", "Profil anpassen", f"/agency/artists?section=edit-profile&artist_id={artist_id}"),
                                 ("releases", "Musik verwalten", f"/agency/artists/{artist_id}/releases"),
                                 ("videos", "Videos verwalten", f"/agency/artists/{artist_id}/videos"),
                                 ("link-lists", "Linklisten verwalten", f"/agency/artists/{artist_id}/link-lists")))
        if user.role in {"admin", "edit"}:
            artist_items.append(("promote", "Werbebeitrag vorbereiten", f"/agency/news?section=create&artist_id={artist_id}"))
        if user.role == "admin":
            artist_items.extend((("channels", "Künstler-Kanäle", f"/agency/artists/{artist_id}/channels"),
                                 ("social", "Social-Media-Konten", f"/agency/artists?section=social&artist_id={artist_id}"),
                                 ("accounts", "Künstlerkonten & Manager", "/agency/website-news")))
        website_items = []
        if can_manage(db, user, artist_id):
            enabled_mods = set(active_modules(db, artist_id))
            website_items.extend((
                ("settings", "Website & Kontakt", path),
                ("mail", "Mail-Server", path + "/mail"),
                ("modules", "Module", path + "/module"),
                ("menu", "Menü verwalten", path + "/menue"),
            ))
            website_items.extend((f"page-{key}", label, f"{path}/seiten/{key}") for key, label in PAGES.items())
            if "fotos" in enabled_mods or active == "fotos":
                website_items.append(("fotos", "Fotos / Galerie", path + "/fotos"))
            website_items.append(("news", "Website-News", f"/agency/website-news?artist_id={artist_id}"))
            website_items.extend(get_extension_sidebar_items(db, artist_id, active=active))
        shop_items = (("shop", "Shop-Einstellungen", f"/agency/artists/{artist_id}/shop"),
                      ("shop-products", "Artikel", f"/agency/artists/{artist_id}/shop?section=products"),
                      ("shop-categories", "Kategorien", f"/agency/artists/{artist_id}/shop?section=categories"),
                      ("shop-orders", "Bestellungen", f"/agency/artists/{artist_id}/shop?section=orders"))

        def menu_links(items):
            return "".join(f'<a href="{e(url)}"' + (' class="active" aria-current="page"' if key == active else '') +
                           f'>{e(label)}</a>' for key, label, url in items)

        site = db.get(ArtistWebsite, artist_id)
        site_open_url = (f"https://{normalize_domain_host(site.primary_domain)}" if (site and normalize_domain_host(site.primary_domain)) else f"/@{e(site.slug)}") if site else ""
        public_link = (f'<hr class="artist-nav-separator"><a href="{e(site_open_url)}" target="_blank" '
                       'rel="noopener noreferrer">Website öffnen ↗</a>') if site and site.published else ""
        website_nav_keys = {
            "settings", "mail", "modules", "menu", "page-startseite", "page-geschichte", "page-musik", "page-videos",
            "fotos", "news", "header-banner", "news-pro", "kummerkasten", "forum", "live-embed", "konto-menu",
            "shop", "shop-products", "shop-categories", "shop-orders",
        }
        in_website_mode = active in website_nav_keys
        if in_website_mode:
            back_url = f"/agency/artists/{artist_id}/releases" if user.role in {"admin", "edit"} else f"/agency/artists?section=profile&artist_id={artist_id}"
            back_link = (
                f'<a href="{e(back_url)}" style="background:#1e3a8a;color:#fff;font-weight:700;margin-bottom:8px">'
                '← Zurück zur Künstlerverwaltung</a>'
            )
            active_nav = (
                '<nav class="admin-subnav" aria-label="Website und Shop verwalten">'
                + back_link
                + '<div class="admin-menu-title">Website verwalten</div>' + menu_links(website_items)
                + '<hr class="artist-nav-separator"><span class="artist-nav-caption">Künstler-Shop</span>'
                + menu_links(shop_items) + public_link + '</nav>'
            )
        else:
            ws_jump = ""
            if can_manage(db, user, artist_id):
                ws_jump = (
                    '<hr class="artist-nav-separator">'
                    f'<a href="{e(path)}" style="background:#1d4ed8;color:#fff;font-weight:700">🌐 Website verwalten →</a>'
                    f'<a href="/agency/artists/{artist_id}/shop" style="background:#0f766e;color:#fff;font-weight:700">🛍️ Künstler-Shop →</a>'
                )
            active_nav = (
                '<nav class="admin-subnav" aria-label="Künstler verwalten">'
                '<div class="admin-menu-title">Künstler verwalten</div>'
                + menu_links(artist_items) + ws_jump + public_link + '</nav>'
            )
        sidebar = f'<div class="artist-workspace-navs">{picker}{active_nav}</div>'
        return portal_page(db, user, "artists", title, body, notice, sidebar=sidebar)

    news_link, artist_access = install_website_news(app, base, get_db, account, admin, portal_page, User, Artist,
                                                   ArtistWebsite, published_site, prepare_image, render_public, workspace)
    releases_service = install_artist_releases(app, base, get_db, account, workspace, Artist, ArtistWebsite,
                                              uploads_dir, artist_access)

    def shop_manager(artist_id: int, db=Depends(get_db), user=Depends(account)):
        ensure_artist_website_schema(db)
        artist_record(db, artist_id)
        if user.role != "admin" and not artist_access(db, user, artist_id):
            raise HTTPException(403)
        return user

    def shop_catalogue(db, artist_id, section):
        enabled_mods = set(active_modules(db, artist_id))
        use_sc = "shop_spreadconnect" in enabled_mods
        use_shirtee = "shop_shirtee" in enabled_mods
        categories = (db.query(ArtistShopCategory).filter_by(artist_id=artist_id)
                      .order_by(ArtistShopCategory.position, ArtistShopCategory.name, ArtistShopCategory.id).all())
        category_names = {category.id: category.name for category in categories}
        category_options = ''.join(f'<option value="{category.id}">{e(category.name)}</option>' for category in categories)
        category_rows = ''.join(
            '<li style="display:flex;align-items:center;justify-content:space-between;gap:10px;padding:10px 12px;border:1px solid #dbe3ec;border-radius:8px;margin-bottom:8px;list-style:none">'
            f'<form method="post" action="/agency/artists/{artist_id}/shop/categories/{category.id}" style="display:flex;gap:8px;align-items:center;flex:1;margin:0">'
            f'<input name="name" maxlength="100" required value="{e(category.name)}" style="margin:0;max-width:320px">'
            '<button type="submit" style="margin:0;padding:6px 10px">Umbenennen</button></form>'
            f'<form method="post" action="/agency/artists/{artist_id}/shop/categories/{category.id}/delete" style="margin:0" onsubmit="return confirm(\'Kategorie löschen? Artikel bleiben erhalten.\');">'
            '<button type="submit" style="margin:0;padding:6px 10px;background:#dc2626">Löschen</button></form></li>'
            for category in categories
        )
        products = (db.query(ArtistShopProduct).filter_by(artist_id=artist_id)
                    .order_by(ArtistShopProduct.article_number.desc()).all())
        sc_key, sc_base, sc_src = artist_spreadconnect_config(db, artist_id) if use_sc else ("", "", "")
        shirtee_key, shirtee_src = artist_shirtee_key(db, artist_id) if use_shirtee else ("", "")

        def _fulfillment_options(selected_val="manual"):
            opts = [f'<option value="manual"{" selected" if selected_val == "manual" else ""}>Manuell</option>']
            if use_sc or selected_val == "spreadconnect":
                opts.append(f'<option value="spreadconnect"{" selected" if selected_val == "spreadconnect" else ""}>Spreadconnect (Print-on-Demand)</option>')
            if use_shirtee or selected_val == "shirtee":
                opts.append(f'<option value="shirtee"{" selected" if selected_val == "shirtee" else ""}>Shirtee / Print-on-Demand</option>')
            opts.append(f'<option value="digital"{" selected" if selected_val == "digital" else ""}>Digitaler Artikel</option>')
            return "".join(opts)

        product_cards = []
        for product in products:
            img_preview = ""
            if product.image:
                img_preview = f'<img src="/agency/artists/{artist_id}/shop/products/{product.id}/image" alt="" style="width:68px;height:68px;object-fit:cover;border-radius:8px;border:1px solid #e2e8f0">'
            elif product.external_image_url and https_link(product.external_image_url):
                img_preview = f'<img src="{e(product.external_image_url)}" alt="" style="width:68px;height:68px;object-fit:cover;border-radius:8px;border:1px solid #e2e8f0">'
            else:
                img_preview = '<div style="width:68px;height:68px;border-radius:8px;background:#f1f5f9;display:grid;place-items:center;font-size:24px;color:#64748b">🛍️</div>'
            state_badge = '<span style="background:#dcfce7;color:#166534;padding:2px 8px;border-radius:999px;font-size:11.5px;font-weight:700">Aktiv</span>' if product.active else '<span style="background:#fee2e2;color:#991b1b;padding:2px 8px;border-radius:999px;font-size:11.5px;font-weight:700">Inaktiv</span>'
            stock_txt = "Unbegrenzt" if product.stock is None else f"{product.stock} Stk."
            if product.fulfillment == "spreadconnect" or product.spreadconnect_sku:
                ful_txt = "📦 Spreadconnect: " + e(product.spreadconnect_sku or product.spreadconnect_article_id or "verknüpft")
            elif product.shirtee_sku:
                ful_txt = "👕 Shirtee: " + e(product.shirtee_sku)
            else:
                ful_txt = {"manual": "Manuelle Erfüllung", "digital": "Digitaler Artikel"}.get(product.fulfillment, "Manuelle Erfüllung")
            row_cat_opts = '<option value="">Ohne Kategorie</option>' + ''.join(
                f'<option value="{c.id}"{" selected" if product.category_id == c.id else ""}>{e(c.name)}</option>' for c in categories
            )
            act_chk = " checked" if product.active else ""
            rm_img_chk = '<label class="check"><input type="checkbox" name="remove_image" value="true"> Hochgeladenes Bild entfernen</label>' if product.image else ""
            price_val = Decimal(product.price or 0)
            price_de = f"{price_val:.2f}".replace(".", ",")
            stock_val = "" if product.stock is None else str(product.stock)
            sc_sku_input = f'<label>Spreadconnect-SKU<input name="spreadconnect_sku" maxlength="128" value="{e(product.spreadconnect_sku or "")}" placeholder="Nur bei Spreadconnect-Verknüpfung"></label>' if (use_sc or product.spreadconnect_sku) else ""
            sh_sku_input = f'<label>Shirtee-SKU<input name="shirtee_sku" maxlength="128" value="{e(product.shirtee_sku or "")}"></label>' if (use_shirtee or product.shirtee_sku) else ""
            product_cards.append(
                '<article class="artist-shop-product">'
                f'<div style="display:flex;gap:12px;align-items:flex-start;flex:1;min-width:0">{img_preview}<div style="flex:1;min-width:0">'
                f'<div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap"><strong>{e(product.name)}</strong> {state_badge}</div>'
                f'<small>{e(product.sku)} · {e(category_names.get(product.category_id, "Ohne Kategorie"))} · Bestand: {e(stock_txt)}</small>'
                f'<small>{ful_txt}</small>'
                f'<details style="margin-top:8px"><summary style="cursor:pointer;font-weight:700;font-size:13px">✏️ Artikel bearbeiten</summary>'
                f'<form method="post" action="/agency/artists/{artist_id}/shop/products/{product.id}" enctype="multipart/form-data" style="display:grid;gap:8px;margin-top:10px;max-width:540px">'
                f'<label>Name<input name="name" maxlength="180" required value="{e(product.name)}"></label>'
                f'<div style="display:grid;grid-template-columns:1fr 1fr;gap:8px">'
                f'<label style="margin:0">Kategorie<select name="category_id">{row_cat_opts}</select></label>'
                f'<label style="margin:0">Preis in €<input name="price" inputmode="decimal" required value="{price_de}"></label></div>'
                f'<div style="display:grid;grid-template-columns:1fr 1fr;gap:8px">'
                f'<label style="margin:0">Lagerbestand (leer = unbegrenzt)<input name="stock" type="number" min="0" max="999999" value="{stock_val}"></label>'
                f'<label style="margin:0">Erfüllung<select name="fulfillment">{_fulfillment_options(product.fulfillment)}</select></label></div>'
                f'{sc_sku_input}{sh_sku_input}'
                f'<label>Beschreibung<textarea name="description" rows="3" maxlength="4000">{e(product.description or "")}</textarea></label>'
                f'<label>Neues Produktbild hochladen (JPG/PNG/WebP)<input type="file" name="image" accept="image/*"></label>'
                f'<label>Oder externe Bild-URL (HTTPS)<input name="external_image_url" maxlength="1024" value="{e(product.external_image_url or "")}"></label>'
                f'{rm_img_chk}'
                f'<label class="check"><input type="checkbox" name="active" value="true"{act_chk}> Im Shop sichtbar (aktiv)</label>'
                '<div style="display:flex;gap:8px;flex-wrap:wrap"><button type="submit">Speichern</button>'
                f'<button type="submit" formaction="/agency/artists/{artist_id}/shop/products/{product.id}/delete" style="background:#dc2626" onclick="return confirm(\'Artikel wirklich löschen?\');">Artikel löschen</button></div>'
                '</form></details></div></div>'
                f'<strong style="white-space:nowrap;font-size:1.1rem">{euro(price_val)}</strong></article>'
            )
        product_rows = "".join(product_cards)

        provider_boxes = []
        if section == "products" and use_sc:
            if sc_key:
                src_label = "Künstler-API-Token" if sc_src == "artist" else "Globaler Server-Token"
                existing_sc_skus = {p.spreadconnect_sku for p in products if p.spreadconnect_sku}
                existing_sc_ids = {p.spreadconnect_article_id for p in products if p.spreadconnect_article_id}
                sc_items = []
                sc_err = ""
                sc_msg = ""
                try:
                    sc_items, sc_msg = fetch_spreadconnect_articles(sc_key, base_url=sc_base, limit=50, offset=0)
                except Exception as err:
                    logging.getLogger(__name__).warning("Spreadconnect catalog fetch error: %s", err)
                    sc_err = str(err) or f"Fehler beim Laden von Spreadconnect ({type(err).__name__})."
                new_count = sum(1 for p in sc_items if not ((p["sku"] in existing_sc_skus) or (p["article_id"] in existing_sc_ids)))
                sc_cards_html = []
                for p in sc_items:
                    already = (p["sku"] in existing_sc_skus) or (p["article_id"] in existing_sc_ids)
                    img_tag = (
                        f'<img src="{e(p["image_url"])}" alt="{e(p["name"])}" style="width:100%;aspect-ratio:4/3;object-fit:cover;border-radius:8px;background:#f1f5f9">'
                        if p.get("image_url") else
                        '<div style="width:100%;aspect-ratio:4/3;border-radius:8px;background:#f1f5f9;display:grid;place-items:center;font-size:32px;color:#94a3b8">📦</div>'
                    )
                    var_info = f'<small style="color:#475569;display:block">{e(p["variants_summary"])}</small>' if p.get("variants_summary") else ""
                    var_cnt = f' · {p["variants_count"]} Varianten' if p.get("variants_count") else ""
                    price_show = str(p.get("price") or "24.90").replace(".", ",")
                    if already:
                        action_html = '<span style="display:inline-block;padding:5px 10px;border-radius:999px;background:#dcfce7;color:#166534;font-size:12px;font-weight:700;width:fit-content;margin-top:auto">✓ Bereits im Shop</span>'
                    else:
                        action_html = (
                            f'<form method="post" action="/agency/artists/{artist_id}/shop/spreadconnect/import-one" style="margin:auto 0 0;display:grid;gap:6px">'
                            f'<input type="hidden" name="article_id" value="{e(p["article_id"])}">'
                            f'<input type="hidden" name="sku" value="{e(p["sku"])}">'
                            f'<input type="hidden" name="name" value="{e(p["name"])}">'
                            f'<input type="hidden" name="description" value="{e(p.get("description") or "")}">'
                            f'<input type="hidden" name="price" value="{e(p.get("price") or "24.90")}">'
                            f'<input type="hidden" name="image_url" value="{e(p.get("image_url") or "")}">'
                            f'<input type="hidden" name="variants_summary" value="{e(p.get("variants_summary") or "")}">'
                            f'<select name="category_id" style="font-size:12.5px;padding:5px 7px;margin:0"><option value="">Ohne Kategorie</option>{category_options}</select>'
                            '<button type="submit" style="width:100%;margin:0">＋ In Shop übernehmen</button></form>'
                        )
                    sc_cards_html.append(
                        '<div style="background:#fff;border:1px solid #cbd5e1;border-radius:10px;padding:12px;display:flex;flex-direction:column;gap:8px">'
                        f'{img_tag}<strong>{e(p["name"])}</strong>'
                        f'<small style="color:#64748b">SKU: {e(p["sku"])} · {e(price_show)} €{var_cnt}</small>'
                        f'{var_info}{action_html}</div>'
                    )
                import_all_form = (
                    f'<form method="post" action="/agency/artists/{artist_id}/shop/spreadconnect/import-all" style="display:flex;gap:8px;flex-wrap:wrap;align-items:center;margin:0">'
                    f'<select name="category_id" style="width:auto;margin:0"><option value="">Kategorie: Ohne</option>{category_options}</select>'
                    f'<button type="submit" style="margin:0;background:#15803d">⬇️ Alle {new_count} neuen importieren</button></form>'
                ) if new_count > 0 else ""
                status_line = (
                    f'<p style="margin:10px 0;color:#b91c1c;font-weight:700">⚠️ {e(sc_err)}</p>'
                    if sc_err else
                    f'<p style="margin:10px 0 12px;color:#14532d;font-weight:600">✅ {e(sc_msg)}</p>'
                )
                grid_html = (
                    f'<div style="display:grid;grid-template-columns:repeat(auto-fill,minmax(240px,1fr));gap:12px">{"".join(sc_cards_html)}</div>'
                    if sc_cards_html else
                    ('' if sc_err else '<p style="color:#475569;margin:0">Keine Artikel im Spreadconnect-Konto gefunden.</p>')
                )
                provider_boxes.append(
                    '<section style="padding:18px;border:1px solid #86efac;border-radius:12px;background:#f0fdf4;margin:16px 0 22px">'
                    '<div style="display:flex;justify-content:space-between;align-items:center;gap:10px;flex-wrap:wrap">'
                    f'<div><h2 style="margin:0 0 4px">📦 Verknüpfte Spreadconnect-Produkte (login.spreadconnect.app)</h2>'
                    f'<small style="color:#166534">Aktiv über: {src_label} ({e(sc_base)}).</small></div>'
                    '<div style="display:flex;gap:8px;flex-wrap:wrap;align-items:center">'
                    f'{import_all_form}'
                    f'<a class="btn" href="/agency/artists/{artist_id}/shop?section=products">🔄 Aktualisieren</a>'
                    '</div></div>'
                    + status_line
                    + grid_html
                    + '</section>'
                )
            else:
                provider_boxes.append(
                    f'<p style="padding:10px 14px;border:1px solid #bbf7d0;border-radius:10px;background:#f0fdf4;color:#166534">'
                    f'<strong>Spreadconnect:</strong> Hinterlege unter <a href="/agency/artists/{artist_id}/shop">Shop-Einstellungen</a> deinen Spreadconnect API-Token (aus <code>login.spreadconnect.app</code>), um deine Produkte hier direkt anzuzeigen und zu importieren.</p>'
                )

        if section == "products" and use_shirtee:
            if shirtee_key:
                src_label = "Künstler-API-Schlüssel" if shirtee_src == "artist" else "Globaler Server-API-Schlüssel"
                provider_boxes.append(
                    '<section style="padding:18px;border:1px solid #bfdbfe;border-radius:12px;background:#eff6ff;margin:16px 0 22px">'
                    f'<div style="display:flex;justify-content:space-between;align-items:center;gap:10px;flex-wrap:wrap">'
                    f'<div><h2 style="margin:0 0 4px">👕 Verknüpfte Shirtee-Produkte (API)</h2>'
                    f'<small style="color:#1e40af">Aktiv über: {src_label}. Lade deine Shirtee-Produkte und übernehme sie per Klick direkt in den Künstler-Shop.</small></div>'
                    '<div style="display:flex;gap:8px;flex-wrap:wrap;align-items:center">'
                    f'<select id="shirtee-import-cat" style="width:auto;margin:0"><option value="">Kategorie: Ohne</option>{category_options}</select>'
                    '<button type="button" id="shirtee-load-btn">🔄 Shirtee-Produkte laden</button>'
                    '<button type="button" id="shirtee-import-all-btn" style="display:none;background:#15803d">⬇️ Alle neuen importieren</button>'
                    '</div></div>'
                    '<p id="shirtee-status" style="margin:10px 0 6px;color:#1e3a8a;font-weight:600"></p>'
                    '<div id="shirtee-grid" style="display:grid;grid-template-columns:repeat(auto-fill,minmax(240px,1fr));gap:12px"></div></section>'
                    f'''<script>(function(){{
                      const loadBtn=document.getElementById('shirtee-load-btn'),
                            importAllBtn=document.getElementById('shirtee-import-all-btn'),
                            catSel=document.getElementById('shirtee-import-cat'),
                            st=document.getElementById('shirtee-status'),
                            grid=document.getElementById('shirtee-grid');
                      if(!loadBtn||!grid)return;
                      let lastItems=[];
                      async function loadShirtee(){{
                        st.textContent='Shirtee-Produktkatalog wird geladen …';
                        grid.innerHTML='';
                        importAllBtn.style.display='none';
                        try{{
                          const r=await fetch('/agency/artists/{artist_id}/shop/shirtee/catalog',{{credentials:'same-origin'}});
                          const d=await r.json();
                          if(!r.ok)throw new Error(d.detail||'Shirtee-Katalog konnte nicht geladen werden.');
                          lastItems=d.products||[];
                          st.textContent=d.message||(lastItems.length+' Produkt(e) gefunden.');
                          const newCount=lastItems.filter(p=>!p.imported).length;
                          if(newCount>0){{importAllBtn.style.display='inline-flex';importAllBtn.textContent='⬇️ Alle '+newCount+' neuen importieren';}}
                          lastItems.forEach(p=>{{
                            const card=document.createElement('div');
                            card.style.cssText='background:#fff;border:1px solid #cbd5e1;border-radius:10px;padding:12px;display:flex;flex-direction:column;gap:8px';
                            if(p.image_url){{
                              const img=document.createElement('img');
                              img.src=p.image_url;img.alt=p.name;
                              img.style.cssText='width:100%;aspect-ratio:4/3;object-fit:cover;border-radius:8px;background:#f1f5f9';
                              card.append(img);
                            }}
                            const title=document.createElement('strong');title.textContent=p.name;
                            const meta=document.createElement('small');meta.style.color='#64748b';
                            meta.textContent='SKU: '+p.sku+' · '+String(p.price).replace('.',',')+' €'+(p.variants_count?' · '+p.variants_count+' Varianten':'');
                            card.append(title,meta);
                            if(p.imported){{
                              const badge=document.createElement('span');
                              badge.style.cssText='display:inline-block;padding:4px 8px;border-radius:999px;background:#dcfce7;color:#166534;font-size:12px;font-weight:700;width:fit-content';
                              badge.textContent='✓ Bereits im Shop';
                              card.append(badge);
                            }}else{{
                              const btn=document.createElement('button');
                              btn.type='button';btn.textContent='＋ In Shop übernehmen';
                              btn.onclick=async()=>{{
                                btn.disabled=true;btn.textContent='Importiert …';
                                const pr=await fetch('/agency/artists/{artist_id}/shop/shirtee/import',{{
                                  method:'POST',credentials:'same-origin',
                                  headers:{{'Content-Type':'application/json','Accept':'application/json'}},
                                  body:JSON.stringify({{items:[p],category_id:catSel.value?Number(catSel.value):null}})
                                }});
                                if(pr.ok){{btn.textContent='✓ Übernommen';setTimeout(()=>window.location.reload(),350);}}
                                else{{btn.disabled=false;btn.textContent='Fehler – erneut';}}
                              }};
                              card.append(btn);
                            }}
                            grid.append(card);
                          }});
                        }}catch(err){{st.textContent=err.message||'Fehler beim Laden von Shirtee.';}}
                      }}
                      loadBtn.addEventListener('click',loadShirtee);
                      importAllBtn.addEventListener('click',async()=>{{
                        const toImport=lastItems.filter(p=>!p.imported);
                        if(!toImport.length)return;
                        importAllBtn.disabled=true;importAllBtn.textContent='Importiere …';
                        const pr=await fetch('/agency/artists/{artist_id}/shop/shirtee/import',{{
                          method:'POST',credentials:'same-origin',
                          headers:{{'Content-Type':'application/json','Accept':'application/json'}},
                          body:JSON.stringify({{items:toImport,category_id:catSel.value?Number(catSel.value):null}})
                        }});
                        if(pr.ok)window.location.reload();
                        else{{importAllBtn.disabled=false;st.textContent='Import fehlgeschlagen.';}}
                      }});
                      loadShirtee();
                    }})();</script>'''
                )

        new_sc_sku = '<label>Spreadconnect-SKU <input name="spreadconnect_sku" maxlength="128" placeholder="Nur bei Spreadconnect-Verknüpfung"></label>' if use_sc else ""
        new_sh_sku = '<label>Shirtee-SKU <input name="shirtee_sku" maxlength="128" placeholder="Nur bei Shirtee-Verknüpfung"></label>' if use_shirtee else ""
        dialogs = f'''<style>
        .artist-shop-toolbar{{display:flex;gap:8px;flex-wrap:wrap;margin-bottom:16px}}.artist-shop-product{{display:flex;justify-content:space-between;gap:16px;align-items:start;padding:14px;border:1px solid #dbe3ec;border-radius:10px;margin:10px 0;background:#fff}}.artist-shop-product small{{display:block;color:#64748b;margin-top:3px}}dialog.artist-shop-dialog{{width:min(600px,calc(100vw - 32px));border:0;border-radius:12px;padding:20px;box-shadow:0 18px 65px #0f172a66}}dialog.artist-shop-dialog::backdrop{{background:#0f172aaa}}.artist-shop-dialog form{{display:grid;gap:10px}}.artist-shop-dialog menu{{display:flex;gap:8px;padding:0;margin:8px 0 0}}.artist-shop-dialog [data-form-error]{{color:#b91c1c;min-height:1.3em}}</style>
        <div class="artist-shop-toolbar"><button type="button" class="btn" data-open-dialog="category-dialog">＋ Kategorie</button><button type="button" class="btn" data-open-dialog="product-dialog">＋ Neuer Artikel</button></div>
        <dialog id="category-dialog" class="artist-shop-dialog"><form method="dialog" data-ajax-form action="/agency/artists/{artist_id}/shop/categories"><h2>Kategorie erstellen</h2><label>Name<input name="name" maxlength="100" required autofocus></label><p data-form-error role="alert"></p><menu><button value="cancel" type="button" data-close-dialog>Abbrechen</button><button>Speichern</button></menu></form></dialog>
        <dialog id="product-dialog" class="artist-shop-dialog"><form method="dialog" data-ajax-form enctype="multipart/form-data" action="/agency/artists/{artist_id}/shop/products"><h2>Artikel erstellen</h2><p>Die Artikelnummer wird beim Speichern automatisch vergeben.</p><label>Name<input name="name" maxlength="180" required></label><label>Kategorie<select name="category_id"><option value="">Ohne Kategorie</option>{category_options}</select></label><label>Beschreibung<textarea name="description" rows="3" maxlength="4000"></textarea></label><div style="display:grid;grid-template-columns:1fr 1fr;gap:8px"><label>Verkaufspreis in €<input name="price" inputmode="decimal" value="19,90" required></label><label>Lagerbestand (leer = unbegrenzt)<input name="stock" type="number" min="0" max="999999" placeholder="Unbegrenzt"></label></div><label>Produktbild (JPG/PNG/WebP)<input type="file" name="image" accept="image/*"></label><label>Oder externe Bild-URL (HTTPS)<input name="external_image_url" maxlength="1024" placeholder="https://..."></label><label>Erfüllung<select name="fulfillment">{_fulfillment_options("manual")}</select></label>{new_sc_sku}{new_sh_sku}<p data-form-error role="alert"></p><menu><button value="cancel" type="button" data-close-dialog>Abbrechen</button><button>Artikel erstellen</button></menu></form></dialog>
        <script>(function(){{document.querySelectorAll('[data-open-dialog]').forEach(function(button){{button.addEventListener('click',function(){{document.getElementById(button.dataset.openDialog).showModal()}})}});document.querySelectorAll('[data-close-dialog]').forEach(function(button){{button.addEventListener('click',function(){{button.closest('dialog').close()}})}});document.querySelectorAll('[data-ajax-form]').forEach(function(form){{form.addEventListener('submit',async function(event){{event.preventDefault();let error=form.querySelector('[data-form-error]');error.textContent='';let url=form.getAttribute('action');let response=await fetch(url,{{method:'POST',body:new FormData(form),headers:{{'Accept':'application/json'}}}});let data=await response.json().catch(function(){{return {{detail:'Speichern fehlgeschlagen.'}}}});if(!response.ok){{error.textContent=data.detail||'Speichern fehlgeschlagen.';return}}window.location.reload()}})}})}})();</script>'''
        if section == "categories":
            return dialogs + '<p>Diese Kategorien ordnen deine Artikel im Künstler-Shop.</p><h2>Kategorien</h2><ul style="padding:0">' + (category_rows or '<li>Noch keine Kategorien.</li>') + '</ul>'
        return dialogs + "".join(provider_boxes) + f'<h2>Eigene &amp; übernommene Shop-Artikel ({len(products)})</h2>' + (product_rows or '<p>Noch keine Artikel im Shop angelegt.</p>')

    @app.get("/agency/artists/{artist_id}/shop/products/{product_id}/image")
    def admin_shop_product_image(artist_id: int, product_id: int, db=Depends(get_db), user=Depends(shop_manager)):
        product = db.get(ArtistShopProduct, product_id)
        if not product or product.artist_id != artist_id or not product.image:
            raise HTTPException(404)
        return Response(product.image, media_type="image/webp", headers={"Cache-Control": "private, max-age=300"})

    def _persist_spreadconnect_items(db, artist_id: int, items: list[dict], category_id: int | None) -> int:
        valid_cat_id = None
        if isinstance(category_id, int) and category_id > 0:
            c = db.get(ArtistShopCategory, category_id)
            if c and c.artist_id == artist_id:
                valid_cat_id = c.id
        existing_skus = {
            row[0]
            for row in db.query(ArtistShopProduct.spreadconnect_sku).filter_by(artist_id=artist_id).all()
            if row[0]
        }
        existing_ids = {
            row[0]
            for row in db.query(ArtistShopProduct.spreadconnect_article_id).filter_by(artist_id=artist_id).all()
            if row[0]
        }
        existing_product_skus = {
            row[0]
            for row in db.query(ArtistShopProduct.sku).all()
            if row[0]
        }
        last_row = (db.query(ArtistShopProduct.article_number)
                    .filter_by(artist_id=artist_id)
                    .order_by(ArtistShopProduct.article_number.desc()).first())
        next_num = (last_row[0] if last_row else 0) + 1
        imported = 0
        for raw in items[:100]:
            if not isinstance(raw, dict):
                continue
            sc_sku = str(raw.get("sku") or "").strip()[:128]
            sc_aid = str(raw.get("article_id") or "").strip()[:64]
            name = str(raw.get("name") or sc_sku).strip()[:180]
            if not sc_sku or not name or sc_sku in existing_skus or (sc_aid and sc_aid in existing_ids):
                continue
            try:
                price = Decimal(str(raw.get("price", "24.90")).replace(",", "."))
                if price < 0 or price > Decimal("999999.99"):
                    price = Decimal("24.90")
            except (InvalidOperation, ValueError):
                price = Decimal("24.90")
            ext_img = str(raw.get("image_url") or "").strip()[:1024]
            if ext_img and not https_link(ext_img):
                ext_img = ""
            desc = str(raw.get("description") or "").strip()
            vs = str(raw.get("variants_summary") or "").strip()
            if vs and vs not in desc:
                desc = (desc + ("\n\n" if desc else "") + vs)[:4000]
            while f"ART-{artist_id}-{next_num:05d}" in existing_product_skus:
                next_num += 1
            local_sku = f"ART-{artist_id}-{next_num:05d}"
            prod = ArtistShopProduct(
                artist_id=artist_id,
                category_id=valid_cat_id,
                article_number=next_num,
                sku=local_sku,
                name=name,
                description=desc[:4000],
                external_image_url=ext_img,
                price=price.quantize(Decimal("0.01")),
                fulfillment="spreadconnect",
                spreadconnect_sku=sc_sku,
                spreadconnect_article_id=sc_aid,
                active=True,
            )
            db.add(prod)
            existing_skus.add(sc_sku)
            existing_product_skus.add(local_sku)
            if sc_aid:
                existing_ids.add(sc_aid)
            next_num += 1
            imported += 1
        try:
            db.commit()
        except IntegrityError:
            db.rollback()
            raise HTTPException(409, "Konflikt beim Übernehmen der Artikelnummer. Bitte erneut versuchen.")
        return imported

    @app.get("/agency/artists/{artist_id}/shop/spreadconnect/catalog")
    def get_spreadconnect_catalog(artist_id: int, db=Depends(get_db), user=Depends(shop_manager)):
        api_key, base_url, _ = artist_spreadconnect_config(db, artist_id)
        if not api_key:
            raise HTTPException(422, "Kein Spreadconnect API-Token hinterlegt.")
        try:
            products, message = fetch_spreadconnect_articles(api_key, base_url=base_url, limit=50, offset=0)
        except ValueError as err:
            raise HTTPException(502, str(err))
        existing_skus = {
            row[0]
            for row in db.query(ArtistShopProduct.spreadconnect_sku).filter_by(artist_id=artist_id).all()
            if row[0]
        }
        existing_ids = {
            row[0]
            for row in db.query(ArtistShopProduct.spreadconnect_article_id).filter_by(artist_id=artist_id).all()
            if row[0]
        }
        for p in products:
            p["imported"] = (p["sku"] in existing_skus) or (p["article_id"] in existing_ids)
        return JSONResponse({"products": products, "message": message}, headers={"Cache-Control": "no-store"})

    @app.post("/agency/artists/{artist_id}/shop/spreadconnect/import")
    async def import_spreadconnect_products(artist_id: int, request: Request, db=Depends(get_db), user=Depends(shop_manager)):
        try:
            body = await request.json()
        except ValueError:
            raise HTTPException(400, "Ungültige JSON-Daten.")
        items = body.get("items") if isinstance(body, dict) else None
        if not isinstance(items, list) or not items:
            raise HTTPException(422, "Keine Artikel zum Import ausgewählt.")
        cat_id = body.get("category_id") if isinstance(body.get("category_id"), int) else None
        imported = _persist_spreadconnect_items(db, artist_id, items, cat_id)
        return JSONResponse({"ok": True, "imported": imported}, status_code=201)

    @app.post("/agency/artists/{artist_id}/shop/spreadconnect/import-one")
    def import_spreadconnect_one(artist_id: int, article_id: str = Form(""), sku: str = Form(""),
                                 name: str = Form(""), description: str = Form(""), price: str = Form("24.90"),
                                 image_url: str = Form(""), variants_summary: str = Form(""), category_id: str = Form(""),
                                 db=Depends(get_db), user=Depends(shop_manager)):
        cat_int = int(category_id) if category_id.strip().isdigit() else None
        payload_item = [{
            "article_id": article_id, "sku": sku, "name": name, "description": description,
            "price": price, "image_url": image_url, "variants_summary": variants_summary,
        }]
        try:
            try:
                imported = _persist_spreadconnect_items(db, artist_id, payload_item, cat_int)
            except Exception:
                db.rollback()
                ensure_artist_website_schema(db, force=True)
                imported = _persist_spreadconnect_items(db, artist_id, payload_item, cat_int)
            msg = "Artikel aus Spreadconnect übernommen." if imported else "Artikel ist bereits im Shop vorhanden."
        except HTTPException as exc:
            msg = f"Import-Fehler: {exc.detail}"
        except Exception as err:
            db.rollback()
            logging.getLogger(__name__).exception("Spreadconnect import-one failed for artist %s", artist_id)
            msg = f"Import fehlgeschlagen ({type(err).__name__}: {str(err)[:220]})"
        return RedirectResponse(f"/agency/artists/{artist_id}/shop?section=products&" + urlencode({"notice": msg}), status_code=303)

    @app.post("/agency/artists/{artist_id}/shop/spreadconnect/import-all")
    def import_spreadconnect_all(artist_id: int, category_id: str = Form(""), db=Depends(get_db), user=Depends(shop_manager)):
        api_key, base_url, _ = artist_spreadconnect_config(db, artist_id)
        if not api_key:
            return RedirectResponse(f"/agency/artists/{artist_id}/shop?section=products&" + urlencode({"notice": "Kein Spreadconnect API-Token hinterlegt."}), status_code=303)
        try:
            products, _ = fetch_spreadconnect_articles(api_key, base_url=base_url, limit=50, offset=0)
        except Exception as err:
            logging.getLogger(__name__).warning("Spreadconnect import-all fetch error: %s", err)
            return RedirectResponse(f"/agency/artists/{artist_id}/shop?section=products&" + urlencode({"notice": str(err) or f"Fehler: {type(err).__name__}"}), status_code=303)
        cat_int = int(category_id) if category_id.strip().isdigit() else None
        try:
            try:
                imported = _persist_spreadconnect_items(db, artist_id, products, cat_int)
            except Exception:
                db.rollback()
                ensure_artist_website_schema(db, force=True)
                imported = _persist_spreadconnect_items(db, artist_id, products, cat_int)
            msg = f"{imported} neue(r) Spreadconnect-Artikel in den Shop übernommen." if imported else "Alle Spreadconnect-Artikel sind bereits im Shop."
        except HTTPException as exc:
            msg = f"Import-Fehler: {exc.detail}"
        except Exception as err:
            db.rollback()
            logging.getLogger(__name__).exception("Spreadconnect import-all failed for artist %s", artist_id)
            msg = f"Import fehlgeschlagen ({type(err).__name__}: {str(err)[:220]})"
        return RedirectResponse(f"/agency/artists/{artist_id}/shop?section=products&" + urlencode({"notice": msg}), status_code=303)

    @app.post("/agency/artists/{artist_id}/shop/spreadconnect")
    def save_spreadconnect(artist_id: int, api_key: str = Form("", max_length=4096),
                           api_base: str = Form("https://rest.spod.com", max_length=255),
                           remove: bool = Form(False), db=Depends(get_db), user=Depends(shop_manager)):
        api_key = api_key.strip()
        api_base = api_base.strip().rstrip("/")
        if api_base not in ALLOWED_SPREADCONNECT_BASES:
            api_base = "https://rest.spod.com"
        if api_key and any(ord(c) < 33 or ord(c) > 126 for c in api_key):
            raise HTTPException(422, "Ungültiger Spreadconnect API-Token.")
        row = db.get(ArtistSpreadconnect, artist_id)
        if remove:
            if row:
                db.delete(row)
        else:
            row = row or ArtistSpreadconnect(artist_id=artist_id)
            row.api_base = api_base
            if api_key:
                row.encrypted_key = shop_cipher().encrypt(api_key.encode())
            db.add(row)
        db.commit()
        return RedirectResponse(f"/agency/artists/{artist_id}/shop?notice=Spreadconnect-Einstellungen+gespeichert", status_code=303)

    @app.post("/agency/artists/{artist_id}/shop/spreadconnect/test")
    def test_spreadconnect(artist_id: int, db=Depends(get_db), user=Depends(shop_manager)):
        key, base_url, _ = artist_spreadconnect_config(db, artist_id)
        if not key:
            raise HTTPException(422, "Zuerst einen Spreadconnect API-Token speichern.")
        try:
            products, message = fetch_spreadconnect_articles(key, base_url=base_url, limit=25, offset=0)
        except ValueError as err:
            body = (
                f'<p style="color:#b91c1c"><strong>Spreadconnect-Verbindungstest fehlgeschlagen:</strong> {e(err)}</p>'
                f'<p><a class="btn" href="/agency/artists/{artist_id}/shop">← Zurück zu Shop-Einstellungen</a></p>'
            )
            return workspace(db, user, artist_id, "shop", "Shop · Spreadconnect", body, "")
        preview_cards = "".join(
            '<div style="display:flex;gap:12px;align-items:center;padding:10px;border:1px solid #dbe3ec;border-radius:10px;background:#fff">'
            + (f'<img src="{e(p["image_url"])}" alt="" style="width:56px;height:56px;object-fit:cover;border-radius:6px">' if p["image_url"] else '<div style="width:56px;height:56px;border-radius:6px;background:#f1f5f9;display:grid;place-items:center">📦</div>')
            + f'<div><strong>{e(p["name"])}</strong><br><small style="color:#64748b">SKU: {e(p["sku"])} · {e(p["price"].replace(".", ","))} €'
            + (f' · {p["variants_count"]} Varianten' if p.get("variants_count") else '')
            + '</small></div></div>'
            for p in products[:20]
        )
        import_now = (
            f'<form method="post" action="/agency/artists/{artist_id}/shop/spreadconnect/import-all" style="display:inline;margin:0 8px 0 0">'
            '<button type="submit" style="background:#15803d">⬇️ Alle Artikel jetzt in den Shop übernehmen</button></form>'
        ) if products else ""
        body = (
            f'<p style="color:#15803d;font-weight:700">✅ Spreadconnect-Verbindung erfolgreich! {e(message)}</p>'
            f'<div style="display:flex;gap:8px;flex-wrap:wrap;align-items:center">{import_now}'
            f'<a class="btn" href="/agency/artists/{artist_id}/shop?section=products">🛍️ Zur Artikel-Liste →</a> '
            f'<a class="btn" href="/agency/artists/{artist_id}/shop">← Zurück</a></div>'
            f'<div style="display:grid;gap:8px;margin-top:14px">{preview_cards or "<p>Keine Artikel in der Vorschau.</p>"}</div>'
        )
        return workspace(db, user, artist_id, "shop", "Shop · Spreadconnect", body, "")

    def _submit_order_to_spreadconnect(db, artist_id: int, order) -> tuple[bool, str]:
        if getattr(order, "spreadconnect_order_id", ""):
            return True, f"Bestellung wurde bereits an Spreadconnect übermittelt (ID: {order.spreadconnect_order_id})."
        api_key, base_url, _ = artist_spreadconnect_config(db, artist_id)
        if not api_key:
            return False, "Kein Spreadconnect API-Token hinterlegt."
        o_items = db.query(ArtistShopOrderItem).filter_by(order_id=order.id).all()
        prod_ids = [it.product_id for it in o_items if it.product_id]
        prod_map = {p.id: p for p in db.query(ArtistShopProduct).filter(ArtistShopProduct.id.in_(prod_ids)).all()} if prod_ids else {}
        sc_items = []
        for it in o_items:
            p = prod_map.get(it.product_id)
            if p and (p.fulfillment == "spreadconnect" or p.spreadconnect_sku):
                sc_items.append({
                    "sku": p.spreadconnect_sku or it.sku,
                    "quantity": it.quantity,
                    "unit_price": str(Decimal(it.unit_price or p.price or 0).quantize(Decimal("0.01"))),
                })
        if not sc_items:
            return False, "Diese Bestellung enthält keine Spreadconnect-Artikel."
        try:
            res = create_spreadconnect_order(
                api_key, base_url=base_url, order_number=order.order_number,
                customer_name=order.customer_name, customer_email=order.customer_email,
                shipping_address=order.shipping_address, order_items=sc_items,
            )
            sc_oid = str(res.get("id") or res.get("orderId") or "gesendet")
            order.spreadconnect_order_id = sc_oid[:128]
            if order.order_status in {"new", "paid"}:
                order.order_status = "processing"
            db.commit()
            return True, f"Bestellung an Spreadconnect übermittelt (ID: {sc_oid})."
        except Exception as err:
            logging.getLogger(__name__).warning("Spreadconnect submit failed for order %s: %s", order.order_number, err)
            return False, str(err)

    @app.post("/agency/artists/{artist_id}/shop/orders/{order_id}/send-spreadconnect")
    def send_order_to_spreadconnect(artist_id: int, order_id: int, db=Depends(get_db), user=Depends(shop_manager)):
        order = db.get(ArtistShopOrder, order_id)
        if not order or order.artist_id != artist_id:
            raise HTTPException(404)
        _, msg = _submit_order_to_spreadconnect(db, artist_id, order)
        return RedirectResponse(f"/agency/artists/{artist_id}/shop?section=orders&" + urlencode({"notice": msg}), status_code=303)

    @app.get("/agency/artists/{artist_id}/shop/shirtee/catalog")
    def get_shirtee_catalog(artist_id: int, db=Depends(get_db), user=Depends(shop_manager)):
        api_key, _ = artist_shirtee_key(db, artist_id)
        if not api_key:
            raise HTTPException(422, "Kein Shirtee-API-Schlüssel hinterlegt.")
        try:
            products, message = fetch_shirtee_products(api_key, limit=100, offset=0)
        except ValueError as err:
            raise HTTPException(502, str(err))
        existing_skus = {
            row[0]
            for row in db.query(ArtistShopProduct.shirtee_sku).filter_by(artist_id=artist_id).all()
            if row[0]
        }
        for p in products:
            p["imported"] = p["sku"] in existing_skus
        return JSONResponse({"products": products, "message": message}, headers={"Cache-Control": "no-store"})

    @app.post("/agency/artists/{artist_id}/shop/shirtee/import")
    async def import_shirtee_products(artist_id: int, request: Request, db=Depends(get_db), user=Depends(shop_manager)):
        try:
            body = await request.json()
        except ValueError:
            raise HTTPException(400, "Ungültige JSON-Daten.")
        items = body.get("items") if isinstance(body, dict) else None
        if not isinstance(items, list) or not items:
            raise HTTPException(422, "Keine Produkte zum Import ausgewählt.")
        cat_id = body.get("category_id")
        valid_cat_id = None
        if isinstance(cat_id, int) and cat_id > 0:
            c = db.get(ArtistShopCategory, cat_id)
            if c and c.artist_id == artist_id:
                valid_cat_id = c.id
        existing_skus = {
            row[0]
            for row in db.query(ArtistShopProduct.shirtee_sku).filter_by(artist_id=artist_id).all()
            if row[0]
        }
        last_row = (db.query(ArtistShopProduct.article_number)
                    .filter_by(artist_id=artist_id)
                    .order_by(ArtistShopProduct.article_number.desc()).first())
        next_num = (last_row[0] if last_row else 0) + 1
        imported = 0
        for raw in items[:100]:
            if not isinstance(raw, dict):
                continue
            s_sku = str(raw.get("sku") or "").strip()[:128]
            name = str(raw.get("name") or s_sku).strip()[:180]
            if not s_sku or not name or s_sku in existing_skus:
                continue
            try:
                price = Decimal(str(raw.get("price", "19.90")).replace(",", "."))
                if price < 0 or price > Decimal("999999.99"):
                    price = Decimal("19.90")
            except (InvalidOperation, ValueError):
                price = Decimal("19.90")
            ext_img = str(raw.get("image_url") or "").strip()[:1024]
            if ext_img and not https_link(ext_img):
                ext_img = ""
            prod = ArtistShopProduct(
                artist_id=artist_id,
                category_id=valid_cat_id,
                article_number=next_num,
                sku=f"ART-{artist_id}-{next_num:05d}",
                name=name,
                description=str(raw.get("description") or "").strip()[:4000],
                external_image_url=ext_img,
                price=price.quantize(Decimal("0.01")),
                fulfillment="shirtee",
                shirtee_sku=s_sku,
                active=True,
            )
            db.add(prod)
            existing_skus.add(s_sku)
            next_num += 1
            imported += 1
        db.commit()
        return JSONResponse({"ok": True, "imported": imported}, status_code=201)

    def invoice_adjustments(settings, subtotal, voucher):
        if not settings:
            return money(0), money(0)
        valid = settings.voucher and voucher.strip().upper() == settings.voucher
        discount = min(subtotal, money(settings.discount)) if valid else money(0)
        return discount, money(settings.fee)

    def invoice_product_image(product):
        if product.image:
            return product.image
        # Fetch only provider image hosts, not arbitrary URLs entered in the catalogue.
        url = product.external_image_url or ""
        try:
            target = urlsplit(url)
            if target.scheme != "https" or target.netloc.lower() not in {
                "image.spreadshirtmedia.net", "image.spreadshirtmedia.com", "images.spod.com"
            }:
                return None
            with httpx.stream("GET", url, timeout=3, follow_redirects=False, trust_env=False) as response:
                if response.status_code != 200:
                    return None
                raw = bytearray()
                for chunk in response.iter_bytes(65536):
                    raw.extend(chunk)
                    if len(raw) > 4 * 1024 * 1024:
                        return None
            return prepare_image(SimpleNamespace(file=BytesIO(raw)))
        except (ValueError, httpx.HTTPError, HTTPException, OSError):
            return None

    def build_shop_invoice(db, artist, settings, checkout, *, number, date, billing, payment, lines,
                           shipping, discount=Decimal(0), fee=Decimal(0), total=None, preview=False, historical=False):
        content = db.get(ArtistContent, artist.id)
        logo = settings.logo if settings else None
        if not logo and content and content.image_kind == "logo":
            logo = content.image
            if not logo:
                from modules.cloud import CLOUD_DIR
                links = base.metadata.tables["agency_artist_cloud_images"]
                files = base.metadata.tables["cloud_items"]
                image = db.execute(files.select().join(links, links.c.item_id == files.c.id)
                                   .where(links.c.artist_id == artist.id, files.c.is_folder.is_(False))).first()
                if image and image.name == os.path.basename(image.name):
                    try:
                        with open(os.path.join(CLOUD_DIR, f"{image.id}_{image.name}"), "rb") as source:
                            logo = source.read(8 * 1024 * 1024)
                    except OSError:
                        pass
        rates = ((settings.product_rate, settings.shipping_rate, settings.fee_rate) if settings and not historical
                 else (None, None, None))
        return invoice_pdf(
            number, date[:10], billing, payment, (settings.company if settings else "") or artist.name,
            settings.address if settings else "", settings.contact if settings else "",
            (settings.bank if settings else "") or ("\n".join(checkout.bank_details[:480].splitlines()[:10]) if checkout else ""),
            settings.note if settings else "", logo, lines,
            rates[0], shipping, rates[1], discount, fee,
            (settings.fee_name if settings else "") or "Zusatzposten", rates[2], total, preview,
            show_images=not settings or settings.show_images,
            show_description=not settings or settings.show_description,
        )

    def shop_invoice_response(pdf, number, *, preview=False):
        filename = re.sub(r"[^A-Za-z0-9_-]", "-", number)
        disposition = "inline" if preview else "attachment"
        return Response(pdf, media_type="application/pdf", headers={
            "Content-Disposition": f'{disposition}; filename="Rechnung-{filename}.pdf"',
            "Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff",
        })

    def stored_shop_invoice(db, artist, order):
        existing = db.get(ArtistOrderInvoice, order.id)
        if existing:
            return existing.pdf
        items = db.query(ArtistShopOrderItem).filter_by(order_id=order.id).order_by(ArtistShopOrderItem.id).all()
        shipping = sum((money(item.unit_price) * item.quantity for item in items if item.sku == "VERSAND"), Decimal(0))
        lines = [InvoiceLine(item.name, " ".join((item.description or "").split())[:350], item.quantity, item.unit_price, item.image)
                 for item in items if item.sku != "VERSAND"]
        pdf = build_shop_invoice(
            db, artist, db.get(ArtistInvoiceSettings, artist.id), db.get(ArtistShopCheckoutSettings, artist.id),
            number=order.order_number, date=order.created_at, billing=order.billing_address,
            payment="PayPal" if order.payment_method == "paypal" else "Vorkasse",
            lines=lines, shipping=shipping, total=order.total, historical=True,
        )
        try:
            with db.begin_nested():
                db.add(ArtistOrderInvoice(order_id=order.id, pdf=pdf))
            db.commit()
        except IntegrityError:
            existing = db.get(ArtistOrderInvoice, order.id)
            if not existing:
                raise
            return existing.pdf
        return pdf

    @app.get("/agency/artists/{artist_id}/shop/orders/{order_id}/invoice")
    def admin_shop_invoice(artist_id: int, order_id: int, db=Depends(get_db), user=Depends(shop_manager)):
        order = db.query(ArtistShopOrder).filter_by(id=order_id, artist_id=artist_id).first()
        if not order:
            raise HTTPException(404)
        return shop_invoice_response(stored_shop_invoice(db, artist_record(db, artist_id), order), order.order_number)

    @app.get("/agency/artists/{artist_id}/shop/invoice/preview")
    def preview_shop_invoice(artist_id: int, db=Depends(get_db), user=Depends(shop_manager)):
        artist = artist_record(db, artist_id)
        settings = db.get(ArtistInvoiceSettings, artist.id)
        checkout = db.get(ArtistShopCheckoutSettings, artist.id)
        product = db.query(ArtistShopProduct).filter_by(artist_id=artist.id, active=True).order_by(ArtistShopProduct.id).first()
        line = (InvoiceLine(product.name, " ".join((product.description or "").split())[:350], 2, product.price, product.image) if product
                else InvoiceLine("Beispielprodukt", "Kurzbeschreibung des Artikels.", 2, Decimal("24.90")))
        discount, fee = invoice_adjustments(settings, line.total, settings.voucher if settings else "")
        pdf = build_shop_invoice(db, artist, settings, checkout, number="VORSCHAU",
                                 date=datetime.utcnow().date().isoformat(),
                                 billing="Musterkunde\nMusterstraße 1\n12345 Musterstadt",
                                 payment="Vorkasse", lines=[line], shipping=shop_shipping_cost(checkout, line.total),
                                 discount=discount, fee=fee)
        return shop_invoice_response(pdf, "Vorschau", preview=True)

    @app.post("/agency/artists/{artist_id}/shop/invoice/settings")
    def save_invoice_settings(artist_id: int, company: str = Form("", max_length=180),
                              address: str = Form("", max_length=360), contact: str = Form("", max_length=360),
                              bank: str = Form("", max_length=480), note: str = Form("", max_length=800),
                              product_rate: str = Form("0", max_length=12), shipping_rate: str = Form("0", max_length=12),
                              fee_rate: str = Form("0", max_length=12), fee_name: str = Form("", max_length=100),
                              fee: str = Form("0", max_length=12), voucher: str = Form("", max_length=64),
                              discount: str = Form("0", max_length=12), logo: UploadFile | None = File(None),
                              show_images: bool = Form(False), show_description: bool = Form(False),
                              use_artist_logo: bool = Form(False), db=Depends(get_db), user=Depends(shop_manager)):
        def decimal_field(value, maximum):
            try:
                result = Decimal(value.strip().replace(",", ".") or "0")
                if result.is_finite() and 0 <= result <= maximum:
                    return money(result)
            except InvalidOperation:
                pass
            raise HTTPException(422, "Bitte gültige, nichtnegative Beträge und MwSt.-Sätze eingeben.")

        settings = db.get(ArtistInvoiceSettings, artist_id) or ArtistInvoiceSettings(artist_id=artist_id)
        settings.company, settings.address = company.strip(), address.strip()
        settings.contact, settings.bank, settings.note = contact.strip(), bank.strip(), note.strip()
        settings.show_images, settings.show_description = show_images, show_description
        if any(len(value.splitlines()) > 10 for value in (settings.address, settings.contact, settings.bank, settings.note)):
            raise HTTPException(422, "Pro Textfeld sind höchstens zehn Zeilen möglich.")
        settings.product_rate = decimal_field(product_rate, 100)
        settings.shipping_rate = decimal_field(shipping_rate, 100)
        settings.fee_rate = decimal_field(fee_rate, 100)
        settings.fee = decimal_field(fee, 999999)
        settings.fee_name = fee_name.strip()
        settings.voucher = voucher.strip().upper()
        settings.discount = decimal_field(discount, 999999)
        if settings.discount and not re.fullmatch(r"[A-Z0-9_-]{1,64}", settings.voucher):
            raise HTTPException(422, "Bitte einen Gutscheincode aus Buchstaben, Zahlen, Bindestrichen oder Unterstrichen eingeben.")
        if logo and logo.filename:
            settings.logo = prepare_image(logo)
        elif use_artist_logo:
            settings.logo = None
        db.add(settings)
        db.commit()
        return RedirectResponse(f"/agency/artists/{artist_id}/shop?notice=Rechnungsvorlage+gespeichert#rechnung", status_code=303)

    @app.get("/agency/artists/{artist_id}/shop")
    def manage_shop(artist_id: int, section: str = "settings", notice: str = "", db=Depends(get_db), user=Depends(shop_manager)):
        if section not in {"settings", "products", "categories", "orders"}:
            raise HTTPException(404)
        enabled_mods = set(active_modules(db, artist_id))
        use_sc = "shop_spreadconnect" in enabled_mods
        use_shirtee = "shop_shirtee" in enabled_mods
        if section in {"products", "categories"}:
            names = {"products": "Artikel", "categories": "Kategorien"}
            try:
                try:
                    body = shop_catalogue(db, artist_id, section)
                except Exception:
                    db.rollback()
                    ensure_artist_website_schema(db, force=True)
                    body = shop_catalogue(db, artist_id, section)
            except Exception as err:
                db.rollback()
                logging.getLogger(__name__).exception("shop_catalogue failed for artist %s (%s)", artist_id, section)
                body = (
                    '<div style="padding:16px;border:1px solid #fecaca;background:#fef2f2;border-radius:10px;color:#991b1b">'
                    f'<h2 style="margin:0 0 8px">⚠️ Fehler beim Laden der Shop-{names[section]}</h2>'
                    f'<p style="margin:0 0 8px"><strong>Ursache:</strong> <code>{e(type(err).__name__)}: {e(str(err)[:400])}</code></p>'
                    f'<p style="margin:0"><a class="btn" href="/agency/artists/{artist_id}/shop">← Zurück zu Shop-Einstellungen</a></p>'
                    '</div>'
                )
            return workspace(db, user, artist_id, f"shop-{section}", f"Shop · {names[section]}", body, notice)
        if section == "orders":
            orders = (db.query(ArtistShopOrder).filter_by(artist_id=artist_id)
                      .order_by(ArtistShopOrder.id.desc()).limit(100).all())
            order_ids = [o.id for o in orders]
            items_map = {}
            prod_ids = set()
            if order_ids:
                for it in db.query(ArtistShopOrderItem).filter(ArtistShopOrderItem.order_id.in_(order_ids)).all():
                    items_map.setdefault(it.order_id, []).append(it)
                    if it.product_id:
                        prod_ids.add(it.product_id)
            prod_map = {p.id: p for p in db.query(ArtistShopProduct).filter(ArtistShopProduct.id.in_(prod_ids)).all()} if prod_ids else {}
            pay_labels = {"open": "Offen", "awaiting_approval": "Wartet auf PayPal", "paid": "Bezahlt", "cancelled": "Abgebrochen", "payment_error": "Zahlungsfehler", "refunded": "Erstattet"}
            ord_labels = {"new": "Neu", "paid": "Bezahlt", "processing": "In Bearbeitung", "shipped": "Versendet", "cancelled": "Storniert"}
            notes = {}
            for entry in db.query(ShopOrderNote).filter(ShopOrderNote.order_id.in_(order_ids)).order_by(ShopOrderNote.id.desc()):
                notes.setdefault(entry.order_id, []).append(f'<li><small>{e(entry.created_at)} · {e(entry.author)}</small><br>{e(entry.body)}</li>')
            rows_html = []
            for order in orders:
                o_items = items_map.get(order.id, [])
                item_summary = "<br>".join(f"{it.quantity}× {e(it.name)} ({euro(it.unit_price)})" for it in o_items) or "—"
                has_sc_items = any((prod_map.get(it.product_id) and (prod_map[it.product_id].fulfillment == "spreadconnect" or prod_map[it.product_id].spreadconnect_sku)) for it in o_items)
                pay_opts = "".join(f'<option value="{k}"{" selected" if order.payment_status == k else ""}>{lbl}</option>' for k, lbl in pay_labels.items())
                ord_opts = "".join(f'<option value="{k}"{" selected" if order.order_status == k else ""}>{lbl}</option>' for k, lbl in ord_labels.items())
                sc_oid = getattr(order, "spreadconnect_order_id", "") or ""
                if sc_oid:
                    sc_btn = f'<div style="margin-top:6px"><span style="display:inline-block;padding:3px 9px;border-radius:999px;background:#dcfce7;color:#166534;font-size:12px;font-weight:700">✅ Spreadconnect: {e(sc_oid)}</span></div>'
                elif use_sc and has_sc_items:
                    hint_lbl = "📦 Jetzt manuell an Spreadconnect senden" if order.payment_method == "bank" else "📦 An Spreadconnect senden"
                    sc_btn = (
                        f'<form method="post" action="/agency/artists/{artist_id}/shop/orders/{order.id}/send-spreadconnect" style="margin:6px 0 0">'
                        f'<button type="submit" style="margin:0;padding:5px 9px;font-size:12px;background:#15803d">{hint_lbl}</button></form>'
                    )
                else:
                    sc_btn = ""
                rows_html.append(
                    f'<tr><td><strong>{e(order.order_number)}</strong><br><small style="color:#64748b">{e(order.created_at)}</small>'
                    f'<br><a href="/agency/artists/{artist_id}/shop/orders/{order.id}/invoice">Rechnung (PDF)</a></td>'
                    f'<td><strong>{e(order.customer_name or order.customer_email)}</strong><br><small style="color:#64748b">{e(order.customer_email)}</small>'
                    f'<details style="margin-top:4px"><summary style="cursor:pointer;font-size:12px">Adresse &amp; Positionen</summary>'
                    f'<div style="font-size:12px;margin-top:4px;white-space:pre-line"><strong>Lieferung:</strong>\n{e(order.shipping_address)}</div>'
                    f'<div style="font-size:12px;margin-top:4px"><strong>Artikel:</strong><br>{item_summary}</div></details></td>'
                    f'<td>{"💳 PayPal" if order.payment_method == "paypal" else "🏦 Vorkasse"}</td>'
                    f'<td><strong>{euro(order.total)}</strong></td>'
                    f'<td><form method="post" action="/agency/artists/{artist_id}/shop/orders/{order.id}/status" style="display:flex;gap:6px;flex-wrap:wrap;align-items:center;margin:0">'
                    f'<select name="payment_status" style="width:auto;margin:0;font-size:12.5px">{pay_opts}</select>'
                    f'<select name="order_status" style="width:auto;margin:0;font-size:12.5px">{ord_opts}</select>'
                    '<button type="submit" style="margin:0;padding:5px 9px;font-size:12px">Speichern</button></form>'
                    f'{sc_btn}<details><summary>Interne Notizen ({len(notes.get(order.id, []))})</summary>'
                    f'<ul>{"".join(notes.get(order.id, []))}</ul><form method="post" action="/agency/artists/{artist_id}/shop/orders/{order.id}/notes">'
                    '<textarea name="note" aria-label="Interne Bestellnotiz" maxlength="4000" required></textarea><button>Notiz speichern</button></form></details></td></tr>'
                )
            empty_ord = '<tr><td colspan="5">Noch keine Bestellungen.</td></tr>'
            body = (
                f'<details><summary>Manuelle Bestellung anlegen</summary><form method="post" enctype="multipart/form-data" action="/agency/artists/{artist_id}/shop/orders/manual">'
                '<label>Kundenname<input name="name" required maxlength="180"></label><label>E-Mail<input type="email" name="email" required></label>'
                '<label>Rechnungsadresse<textarea name="address" required></textarea></label>'
                '<label>Kundenkonto<select name="owner"><option value="">Ohne Kontozuordnung</option>'
                + ''.join(f'<option value="{c.id}">{e(c.name)} · {e(c.email)}</option>' for c in db.query(ArtistShopCustomer).filter_by(artist_id=artist_id).order_by(ArtistShopCustomer.name))
                + '</select></label><label>Alternativ: SAL-Benutzername<input name="portal_name"></label>'
                '<fieldset><legend>Position</legend><label>Artikel<input name="article" maxlength="180" required></label>'
                '<label>Anzahl<input type="number" name="qty" value="1" min="1" max="999" required></label>'
                '<label>Stückpreis (€)<input type="number" step=".01" min="0" name="price" required></label>'
                '<label>Produktbild (optional)<input type="file" name="picture" accept="image/*"></label></fieldset>'
                '<button type="button" onclick="const row=this.previousElementSibling.cloneNode(true);for(const field of row.querySelectorAll(&quot;input&quot;))field.value=field.name===&quot;qty&quot;?1:&quot;&quot;;this.before(row)">Weitere Position</button>'
                '<button>Bestellung anlegen</button></form></details>'
                +
                '<p>Bestellungen aus dem öffentlichen Künstler-Shop inkl. Zahlungs- und Versandstatus.</p>'
                '<div style="overflow-x:auto"><table><thead><tr><th>Nummer</th><th>Kunde &amp; Details</th><th>Zahlungsart</th><th>Summe</th><th>Status &amp; Fulfillment</th></tr></thead><tbody>'
                + ("".join(rows_html) or empty_ord)
                + '</tbody></table></div>'
            )
            return workspace(db, user, artist_id, "shop-orders", "Shop · Bestellungen", body, notice)

        checkout = db.get(ArtistShopCheckoutSettings, artist_id)
        bank_details = checkout.bank_details if checkout else ""
        paypal_client_id = checkout.paypal_client_id if checkout else ""
        paypal_mode = checkout.paypal_mode if checkout else "sandbox"
        paypal_has_secret = bool(checkout and checkout.paypal_secret_encrypted)
        paypal_enabled = True if (not checkout or checkout.paypal_enabled is None) else bool(checkout.paypal_enabled)
        bank_enabled = True if (not checkout or checkout.bank_enabled is None) else bool(checkout.bank_enabled)
        shipping_flat = f"{Decimal(checkout.shipping_flat or 0):.2f}".replace(".", ",") if checkout else "0,00"
        free_from = f"{Decimal(checkout.free_shipping_from):.2f}".replace(".", ",") if (checkout and checkout.free_shipping_from is not None) else ""
        invoice = db.get(ArtistInvoiceSettings, artist_id)
        invoice_form = f"""
        <section class="shop-settings-card" id="rechnung">
            <h3>PDF-Rechnung</h3>
            <p>Die Vorschau verwendet die gespeicherte Vorlage. Bereits ausgestellte PDFs bleiben unverändert.</p>
            <form method="post" enctype="multipart/form-data" action="/agency/artists/{artist_id}/shop/invoice/settings">
                <p>Rechnungslogo: <strong>{"Eigenes Rechnungslogo" if invoice and invoice.logo else "Künstlerlogo (Standard)"}</strong></p>
                <label>Eigenes Rechnungslogo (JPG, PNG, WebP)<input type="file" name="logo" accept="image/jpeg,image/png,image/webp"></label>
                <label class="check"><input type="checkbox" name="use_artist_logo" value="true"> Wieder das Künstlerlogo verwenden</label>
                <label>Unternehmen<input name="company" maxlength="180" value="{e((invoice.company if invoice else "") or artist_record(db, artist_id).name)}"></label>
                <label>Anschrift<textarea name="address" rows="3" maxlength="360">{e(invoice.address if invoice else "")}</textarea></label>
                <label>Kontakt / Firmendaten<textarea name="contact" rows="3" maxlength="360" placeholder="E-Mail, Telefon, Steuernummer oder USt-IdNr.">{e(invoice.contact if invoice else "")}</textarea></label>
                <label>Bankverbindung im Footer<textarea name="bank" rows="3" maxlength="480" placeholder="Leer = Bankverbindung aus den Zahlungseinstellungen">{e(invoice.bank if invoice else "")}</textarea></label>
                <label>Freitext unter der Artikeltabelle<textarea name="note" rows="3" maxlength="800" placeholder="Zum Beispiel: Vielen Dank für deine Bestellung.">{e(invoice.note if invoice else "")}</textarea></label>
                <fieldset><legend>Artikeltabelle</legend>
                    <label class="check"><input type="checkbox" name="show_images" value="true"{" checked" if not invoice or invoice.show_images else ""}> Produktbilder anzeigen</label>
                    <label class="check"><input type="checkbox" name="show_description" value="true"{" checked" if not invoice or invoice.show_description else ""}> Kurzbeschreibungen anzeigen</label>
                </fieldset>
                <fieldset><legend>MwSt. aus Bruttopreisen</legend>
                    <label>Waren (%), für alle Artikel<input name="product_rate" inputmode="decimal" value="{invoice.product_rate if invoice else 0}"></label>
                    <label>Versand (%)<input name="shipping_rate" inputmode="decimal" value="{invoice.shipping_rate if invoice else 0}"></label>
                </fieldset>
                <fieldset><legend>Optionale Preisänderungen im Checkout</legend>
                    <label>Gutscheincode<input name="voucher" maxlength="64" value="{e(invoice.voucher if invoice else "")}"></label>
                    <label>Gutscheinrabatt (€ brutto)<input name="discount" inputmode="decimal" value="{invoice.discount if invoice else 0}"></label>
                    <label>Bezeichnung des Zusatzpostens<input name="fee_name" maxlength="100" value="{e(invoice.fee_name if invoice else "")}"></label>
                    <label>Zusatzposten pro Bestellung (€ brutto)<input name="fee" inputmode="decimal" value="{invoice.fee if invoice else 0}"></label>
                    <label>MwSt. Zusatzposten (%)<input name="fee_rate" inputmode="decimal" value="{invoice.fee_rate if invoice else 0}"></label>
                </fieldset>
                <button type="submit">Rechnungsvorlage speichern</button>
                <a class="btn btn-secondary" href="/agency/artists/{artist_id}/shop/invoice/preview" target="_blank" rel="noopener">PDF-Vorschau</a>
            </form>
        </section>"""
        paypal_state = (
            f'<span style="color:#15803d;font-weight:700">✅ PayPal ist verbunden ({e(paypal_mode.upper())})</span>'
            if (checkout and checkout.paypal_client_id and paypal_has_secret and paypal_enabled)
            else '<span style="color:#b45309;font-weight:700">⚠️ PayPal ist noch nicht vollständig konfiguriert oder deaktiviert.</span>'
        )
        rm_pp_secret = '<label class="check"><input type="checkbox" name="remove_paypal_secret" value="true"> Gespeichertes PayPal-Secret entfernen</label>' if paypal_has_secret else ""

        sc_section = ""
        if use_sc:
            sc_key, sc_base, sc_src = artist_spreadconnect_config(db, artist_id)
            if sc_src == "artist":
                sc_status = f"✅ Eigener Spreadconnect API-Token gespeichert ({e(sc_base)})."
            elif sc_src == "global":
                sc_status = f"✅ Globaler Spreadconnect API-Token aktiv ({e(sc_base)})."
            else:
                sc_status = "Noch kein Spreadconnect API-Token gespeichert."
            sc_ep_opts = "".join(
                f'<option value="{e(url)}"{" selected" if sc_base == url else ""}>{e(lbl)}</option>'
                for url, lbl in SPREADCONNECT_ENDPOINTS
            )
            sc_section = (
                '<section style="padding:18px;border:1px solid #86efac;border-radius:12px;background:#fff;margin-bottom:20px">'
                f'<h2 style="margin-top:0">📦 Spreadconnect-Anbindung (login.spreadconnect.app)</h2><p>{sc_status}</p>'
                '<p style="color:#475569;font-size:13.5px;margin-top:0">Den API-Token findest du nach dem Login auf <a href="https://login.spreadconnect.app/" target="_blank" rel="noopener noreferrer">login.spreadconnect.app</a> unter <strong>Integrationen → Spreadconnect API</strong>. Der Token wird verschlüsselt gespeichert.</p>'
                f'<form method="post" action="/agency/artists/{artist_id}/shop/spreadconnect" style="display:grid;gap:10px;max-width:660px">'
                '<label>Spreadconnect API-Token (X-SPOD-ACCESS-TOKEN)<input type="password" name="api_key" maxlength="4096" autocomplete="new-password" placeholder="Leer lassen zum Behalten"></label>'
                f'<label>Spreadconnect API-Server<select name="api_base">{sc_ep_opts}</select></label>'
                '<label class="check"><input type="checkbox" name="remove" value="true"> Gespeicherten Spreadconnect-Token entfernen</label>'
                '<div style="display:flex;gap:10px;flex-wrap:wrap"><button type="submit">Spreadconnect speichern</button>'
                f'<button type="submit" formaction="/agency/artists/{artist_id}/shop/spreadconnect/test" style="background:#15803d">🔌 Verbindung testen &amp; Artikel prüfen</button>'
                f'<a class="btn" href="/agency/artists/{artist_id}/shop?section=products">🛍️ Artikel laden &amp; importieren →</a></div></form></section>'
            )

        shirtee_section = ""
        if use_shirtee:
            s_key, s_src = artist_shirtee_key(db, artist_id)
            if s_src == "artist":
                shirtee_status = "✅ Eigener Shirtee API-Schlüssel ist gespeichert."
            elif s_src == "global":
                shirtee_status = "✅ Globaler Server-Shirtee-Schlüssel ist aktiv."
            else:
                shirtee_status = "Noch kein Shirtee API-Schlüssel gespeichert."
            shirtee_section = (
                '<section style="padding:18px;border:1px solid #dbe3ec;border-radius:12px;background:#fff;margin-bottom:20px">'
                f'<h2 style="margin-top:0">👕 Shirtee-Anbindung (Print-on-Demand)</h2><p>{shirtee_status}</p>'
                f'<form method="post" action="/agency/artists/{artist_id}/shop" style="display:grid;gap:10px;max-width:660px">'
                '<label>Shirtee API-Schlüssel <input type="password" name="api_key" maxlength="4096" autocomplete="new-password" placeholder="Leer lassen zum Behalten"></label>'
                '<label class="check"><input type="checkbox" name="remove" value="true"> Eigenen Schlüssel entfernen</label>'
                '<div style="display:flex;gap:10px;flex-wrap:wrap"><button type="submit">Shirtee-Schlüssel speichern</button>'
                f'<button type="submit" formaction="/agency/artists/{artist_id}/shop/test" style="background:#334155">🔌 Shirtee testen &amp; Produkte prüfen</button>'
                f'<a class="btn" href="/agency/artists/{artist_id}/shop?section=products">🛍️ Zu den Artikeln &amp; Import →</a></div></form></section>'
            )

        mod_hint = (
            f'<p style="color:#64748b;font-size:13.5px">Print-on-Demand-Anbieter (Spreadconnect / Shirtee) kannst du jederzeit unter '
            f'<a href="/agency/artists/{artist_id}/website/module">Website verwalten → Module</a> aktivieren oder deaktivieren.</p>'
        )
        body = (
            '<section style="padding:18px;border:1px solid #dbe3ec;border-radius:12px;background:#fff;margin-bottom:20px">'
            f'<h2 style="margin-top:0">💳 PayPal-Verknüpfung, Zahlung &amp; Versand</h2><p>{paypal_state}</p>'
            f'<form method="post" action="/agency/artists/{artist_id}/shop/checkout-settings" style="display:grid;gap:10px;max-width:660px">'
            f'<div style="display:flex;gap:18px;flex-wrap:wrap">'
            f'<label class="check"><input type="checkbox" name="paypal_enabled" value="true"{" checked" if paypal_enabled else ""}> PayPal im Checkout anbieten</label>'
            f'<label class="check"><input type="checkbox" name="bank_enabled" value="true"{" checked" if bank_enabled else ""}> Vorkasse / Banküberweisung anbieten</label></div>'
            f'<label>PayPal Client-ID<input name="paypal_client_id" maxlength="255" value="{e(paypal_client_id)}" placeholder="PayPal REST API Client-ID"></label>'
            f'<label>PayPal Client-Secret<input type="password" name="paypal_secret" maxlength="1024" autocomplete="new-password" placeholder="{"Gespeichert – leer lassen zum Behalten" if paypal_has_secret else "PayPal REST API Secret eingeben"}"></label>'
            f'{rm_pp_secret}'
            f'<label>PayPal-Modus<select name="paypal_mode"><option value="sandbox"{" selected" if paypal_mode == "sandbox" else ""}>Sandbox (Testbetrieb)</option><option value="live"{" selected" if paypal_mode == "live" else ""}>Live (Echtbetrieb)</option></select></label>'
            '<div style="display:grid;grid-template-columns:repeat(auto-fit,minmax(200px,1fr));gap:10px">'
            f'<label style="margin:0">Versandkostenpauschale (€)<input name="shipping_flat" inputmode="decimal" value="{shipping_flat}"></label>'
            f'<label style="margin:0">Versandkostenfrei ab (€, optional)<input name="free_shipping_from" inputmode="decimal" value="{free_from}" placeholder="z. B. 50,00"></label></div>'
            f'<label>Bankverbindung für Vorkasse<textarea name="bank_details" rows="3" maxlength="3000" placeholder="Kontoinhaber, IBAN, BIC, Bank">{e(bank_details)}</textarea></label>'
            '<div style="display:flex;gap:10px;flex-wrap:wrap">'
            '<button type="submit">Zahlungseinstellungen speichern</button>'
            f'<button type="submit" formaction="/agency/artists/{artist_id}/shop/paypal/test" style="background:#0070ba">🔌 PayPal-Verbindung testen</button>'
            '</div></form></section>'
            + invoice_form
            + sc_section
            + shirtee_section
            + mod_hint
        )
        return workspace(db, user, artist_id, "shop", "Shop-Einstellungen", body, notice)

    @app.post("/agency/artists/{artist_id}/shop/orders/{order_id}/notes")
    def add_order_note(artist_id: int, order_id: int, note: str = Form(..., max_length=4000),
                       db=Depends(get_db), user=Depends(shop_manager)):
        order = db.query(ArtistShopOrder).filter_by(id=order_id, artist_id=artist_id).first()
        if not order:
            raise HTTPException(404)
        if not note.strip():
            raise HTTPException(422, "Notiz ist leer.")
        db.add(ShopOrderNote(order_id=order.id, author=user.username, body=note.strip(),
                             created_at=datetime.utcnow().isoformat(timespec="seconds")))
        db.commit()
        return RedirectResponse(f"/agency/artists/{artist_id}/shop?section=orders", 303)

    @app.post("/agency/artists/{artist_id}/shop/orders/manual")
    async def create_manual_order(artist_id: int, request: Request, db=Depends(get_db), user=Depends(shop_manager)):
        artist = artist_record(db, artist_id)
        async with request.form() as form:
            email = str(form.get("email", "")).strip().casefold()
            name = str(form.get("name", "")).strip()
            address = str(form.get("address", "")).strip()
            if not EMAIL.fullmatch(email) or len(email)>254 or not 0<len(name)<=180 or not 0<len(address)<=2000:
                raise HTTPException(422, "Kundendaten prüfen.")
            owner = str(form.get("owner", ""))
            portal_name = str(form.get("portal_name", "")).strip()
            customer = db.query(ArtistShopCustomer).filter_by(id=int(owner), artist_id=artist_id).first() if owner.isdecimal() else None
            portal = db.query(User).filter_by(username=portal_name).first() if portal_name else None
            if (owner and not customer) or (portal_name and not portal) or (portal and customer):
                raise HTTPException(422, "Bitte genau ein gültiges Kundenkonto auswählen oder beide Felder leer lassen.")
            now = datetime.utcnow()
            order = ArtistShopOrder(artist_id=artist_id, customer_id=customer.id if customer else None,
                portal_user_id=portal.id if portal else None, customer_name=name, customer_email=email,
                billing_address=name+"\n"+address, shipping_address=name+"\n"+address, payment_method="bank",
                order_number=f"{now:%Y%m%d}-{artist_id}-{secrets.token_hex(5).upper()}", created_at=now.isoformat(timespec="seconds"))
            columns = [form.getlist(k) for k in ("article","qty","price","picture")]
            if not 1<=len(columns[0])<=50 or len({len(c) for c in columns})!=1:
                raise HTTPException(422, "Ungültige Bestellpositionen.")
            db.add(order)
            db.flush()
            lines = []
            total = Decimal(0)
            for title, quantity, price, picture in zip(*columns):
                title = str(title).strip()
                if not 0<len(title)<=180 or not re.fullmatch(r"[1-9][0-9]{0,2}", quantity) or not re.fullmatch(r"[0-9]{1,8}(?:[.,][0-9]{1,2})?", price):
                    raise HTTPException(422, "Artikel, Anzahl oder Preis ungültig.")
                amount, count = Decimal(price.replace(",", ".")), int(quantity)
                image = prepare_image(picture) if getattr(picture, "filename", "") else None
                total += amount*count
                lines.append(InvoiceLine(title, "", count, amount, image))
                db.add(ArtistShopOrderItem(order_id=order.id, sku="MANUELL", name=title, quantity=count, unit_price=amount, image=image))
            if total >= 100000000:
                raise HTTPException(422, "Bestellsumme zu groß.")
            order.total = total
            pdf = build_shop_invoice(db, artist, db.get(ArtistInvoiceSettings, artist_id), db.get(ArtistShopCheckoutSettings, artist_id),
                number=order.order_number, date=order.created_at, billing=order.billing_address, payment="Vorkasse", lines=lines, shipping=0, total=total)
            db.add(ArtistOrderInvoice(order_id=order.id, pdf=pdf))
            db.add(ShopOrderNote(order_id=order.id, author=user.username, body="Bestellung manuell angelegt.", created_at=order.created_at))
            db.commit()
        return RedirectResponse(f"/agency/artists/{artist_id}/shop?section=orders", 303)

    @app.post("/agency/artists/{artist_id}/shop/orders/{order_id}/status")
    def update_shop_order_status(artist_id: int, order_id: int, payment_status: str = Form(...),
                                 order_status: str = Form(...), db=Depends(get_db), user=Depends(shop_manager)):
        order = db.get(ArtistShopOrder, order_id)
        if not order or order.artist_id != artist_id:
            raise HTTPException(404)
        if payment_status not in {"open", "awaiting_approval", "paid", "cancelled", "payment_error", "refunded"}:
            raise HTTPException(422, "Ungültiger Zahlungsstatus.")
        if order_status not in {"new", "paid", "processing", "shipped", "cancelled"}:
            raise HTTPException(422, "Ungültiger Bestellstatus.")
        if (order.payment_status, order.order_status) != (payment_status, order_status):
            db.add(ShopOrderNote(order_id=order.id, author=user.username,
                                 body=f"Zahlung: {order.payment_status} → {payment_status}; Bestellung: {order.order_status} → {order_status}",
                                 created_at=datetime.utcnow().isoformat(timespec="seconds")))
        order.payment_status = payment_status
        order.order_status = order_status
        db.commit()
        return RedirectResponse(f"/agency/artists/{artist_id}/shop?section=orders&notice=Bestellstatus+aktualisiert", status_code=303)

    @app.post("/agency/artists/{artist_id}/shop")
    def save_shop(artist_id: int, api_key: str = Form("", max_length=4096), remove: bool = Form(False),
                  db=Depends(get_db), user=Depends(shop_manager)):
        api_key = api_key.strip()
        if api_key and any(ord(c) < 33 or ord(c) > 126 for c in api_key):
            raise HTTPException(422, "Ungültiger API-Schlüssel.")
        shop = db.get(ArtistShop, artist_id)
        if remove:
            if shop:
                db.delete(shop)
        elif api_key:
            shop = shop or ArtistShop(artist_id=artist_id)
            shop.encrypted_key = shop_cipher().encrypt(api_key.encode())
            db.add(shop)
        db.commit()
        return RedirectResponse(f"/agency/artists/{artist_id}/shop?notice=Shirtee-Einstellungen+gespeichert", status_code=303)

    @app.post("/agency/artists/{artist_id}/shop/checkout-settings")
    def save_checkout_settings(artist_id: int, bank_details: str = Form("", max_length=3000),
                               paypal_client_id: str = Form("", max_length=255), paypal_secret: str = Form("", max_length=1024),
                               paypal_mode: str = Form("sandbox", max_length=12),
                               paypal_enabled: bool = Form(False), bank_enabled: bool = Form(False),
                               remove_paypal_secret: bool = Form(False),
                               shipping_flat: str = Form("0", max_length=24),
                               free_shipping_from: str = Form("", max_length=24),
                               db=Depends(get_db), user=Depends(shop_manager)):
        if paypal_mode not in {"sandbox", "live"}:
            raise HTTPException(422, "Ungültiger PayPal-Modus.")
        try:
            ship_val = Decimal((shipping_flat or "0").strip().replace(",", "."))
            if ship_val < 0 or ship_val > Decimal("9999.99"):
                raise ValueError()
        except (InvalidOperation, ValueError):
            raise HTTPException(422, "Ungültige Versandkostenpauschale.")
        free_val = None
        if free_shipping_from.strip():
            try:
                free_val = Decimal(free_shipping_from.strip().replace(",", "."))
                if free_val <= 0 or free_val > Decimal("99999.99"):
                    raise ValueError()
            except (InvalidOperation, ValueError):
                raise HTTPException(422, "Ungültiger Wert für Versandkostenfrei ab.")
        settings = db.get(ArtistShopCheckoutSettings, artist_id) or ArtistShopCheckoutSettings(artist_id=artist_id)
        settings.bank_details = bank_details.strip()
        settings.paypal_client_id = paypal_client_id.strip()
        settings.paypal_mode = paypal_mode
        settings.paypal_enabled = paypal_enabled
        settings.bank_enabled = bank_enabled
        settings.shipping_flat = ship_val.quantize(Decimal("0.01"))
        settings.free_shipping_from = free_val.quantize(Decimal("0.01")) if free_val is not None else None
        if remove_paypal_secret:
            settings.paypal_secret_encrypted = None
        elif paypal_secret.strip():
            settings.paypal_secret_encrypted = shop_cipher().encrypt(paypal_secret.strip().encode())
        db.add(settings)
        db.commit()
        return RedirectResponse(f"/agency/artists/{artist_id}/shop?notice=Zahlungseinstellungen+gespeichert", status_code=303)

    @app.post("/agency/artists/{artist_id}/shop/paypal/test")
    def test_paypal_connection(artist_id: int, db=Depends(get_db), user=Depends(shop_manager)):
        settings = db.get(ArtistShopCheckoutSettings, artist_id)
        try:
            api, _ = paypal_token(settings)
            msg = f"PayPal-Verbindung erfolgreich ({settings.paypal_mode.upper()} · {api})."
        except ValueError as err:
            msg = str(err)
        return RedirectResponse(f"/agency/artists/{artist_id}/shop?" + urlencode({"notice": msg}), status_code=303)

    @app.post("/agency/artists/{artist_id}/shop/categories")
    def create_shop_category(artist_id: int, name: str = Form(..., max_length=100),
                             db=Depends(get_db), user=Depends(shop_manager)):
        name = name.strip()
        if not name:
            raise HTTPException(422, "Bitte einen Kategorienamen eingeben.")
        category = ArtistShopCategory(artist_id=artist_id, name=name)
        db.add(category)
        try:
            db.commit()
        except IntegrityError:
            db.rollback()
            raise HTTPException(409, "Diese Kategorie gibt es für den Künstler bereits.")
        return JSONResponse({"id": category.id, "name": category.name}, status_code=201)

    @app.post("/agency/artists/{artist_id}/shop/categories/{cat_id}")
    def update_shop_category(artist_id: int, cat_id: int, name: str = Form(..., max_length=100),
                             db=Depends(get_db), user=Depends(shop_manager)):
        category = db.get(ArtistShopCategory, cat_id)
        if not category or category.artist_id != artist_id:
            raise HTTPException(404)
        name = name.strip()
        if not name:
            raise HTTPException(422, "Bitte einen Kategorienamen eingeben.")
        category.name = name
        try:
            db.commit()
            msg = "Kategorie umbenannt."
        except IntegrityError:
            db.rollback()
            msg = "Dieser Kategoriename existiert bereits."
        return RedirectResponse(f"/agency/artists/{artist_id}/shop?section=categories&" + urlencode({"notice": msg}), status_code=303)

    @app.post("/agency/artists/{artist_id}/shop/categories/{cat_id}/delete")
    def delete_shop_category(artist_id: int, cat_id: int, db=Depends(get_db), user=Depends(shop_manager)):
        category = db.get(ArtistShopCategory, cat_id)
        if not category or category.artist_id != artist_id:
            raise HTTPException(404)
        db.delete(category)
        db.commit()
        return RedirectResponse(f"/agency/artists/{artist_id}/shop?section=categories&notice=Kategorie+gel%C3%B6scht", status_code=303)

    @app.post("/agency/artists/{artist_id}/shop/products")
    async def create_shop_product(artist_id: int, name: str = Form(..., max_length=180), category_id: str = Form(""),
                            description: str = Form("", max_length=4000), price: str = Form(..., max_length=24),
                            stock: str = Form("", max_length=12),
                            fulfillment: str = Form("manual", max_length=16), shirtee_sku: str = Form("", max_length=128),
                            spreadconnect_sku: str = Form("", max_length=128),
                            external_image_url: str = Form("", max_length=1024),
                            image: UploadFile | None = File(None),
                            db=Depends(get_db), user=Depends(shop_manager)):
        name, description, shirtee_sku, spreadconnect_sku = name.strip(), description.strip(), shirtee_sku.strip(), spreadconnect_sku.strip()
        if not name:
            raise HTTPException(422, "Bitte einen Artikelnamen eingeben.")
        if fulfillment not in {"manual", "spreadconnect", "shirtee", "digital"}:
            raise HTTPException(422, "Unbekannte Erfüllungsart.")
        if fulfillment == "shirtee" and not shirtee_sku:
            raise HTTPException(422, "Für Shirtee-Artikel ist die Shirtee-SKU erforderlich.")
        if fulfillment == "spreadconnect" and not spreadconnect_sku:
            raise HTTPException(422, "Für Spreadconnect-Artikel ist die Spreadconnect-SKU erforderlich.")
        try:
            amount = Decimal(price.strip().replace(",", "."))
        except (InvalidOperation, ValueError):
            raise HTTPException(422, "Bitte einen gültigen Verkaufspreis eingeben.")
        if amount < 0 or amount > Decimal("99999999.99") or amount.as_tuple().exponent < -2:
            raise HTTPException(422, "Der Verkaufspreis ist ungültig.")
        stock_val = None
        if stock.strip():
            try:
                stock_val = int(stock.strip())
                if stock_val < 0:
                    raise ValueError()
            except ValueError:
                raise HTTPException(422, "Der Lagerbestand muss eine positive ganze Zahl oder leer sein.")
        ext_img = external_image_url.strip()
        if ext_img and not https_link(ext_img):
            raise HTTPException(422, "Die externe Bild-URL muss mit https:// beginnen.")
        category = None
        if category_id.strip():
            try:
                category = db.get(ArtistShopCategory, int(category_id))
            except ValueError:
                raise HTTPException(422, "Die Kategorie ist ungültig.")
            if category is None or category.artist_id != artist_id:
                raise HTTPException(422, "Die Kategorie gehört nicht zu diesem Künstler.")
        last_number = (db.query(ArtistShopProduct.article_number)
                       .filter_by(artist_id=artist_id)
                       .order_by(ArtistShopProduct.article_number.desc()).first())
        article_number = (last_number[0] if last_number else 0) + 1
        sku = f"ART-{artist_id}-{article_number:05d}"
        image_data = prepare_image(image) if image and image.filename else None
        product = ArtistShopProduct(artist_id=artist_id, category_id=category.id if category else None,
                                    article_number=article_number, sku=sku, name=name, description=description,
                                    image=image_data, external_image_url=ext_img, price=amount, stock=stock_val,
                                    fulfillment=fulfillment, shirtee_sku=shirtee_sku, spreadconnect_sku=spreadconnect_sku)
        db.add(product)
        try:
            db.commit()
        except IntegrityError:
            db.rollback()
            raise HTTPException(409, "Die Artikelnummer konnte nicht vergeben werden. Bitte erneut speichern.")
        return JSONResponse({"id": product.id, "sku": product.sku, "article_number": product.article_number}, status_code=201)

    @app.post("/agency/artists/{artist_id}/shop/products/{product_id}")
    async def update_shop_product(artist_id: int, product_id: int, name: str = Form(..., max_length=180),
                                  category_id: str = Form(""), description: str = Form("", max_length=4000),
                                  price: str = Form(..., max_length=24), stock: str = Form("", max_length=12),
                                  fulfillment: str = Form("manual", max_length=16), shirtee_sku: str = Form("", max_length=128),
                                  spreadconnect_sku: str = Form("", max_length=128),
                                  external_image_url: str = Form("", max_length=1024), active: bool = Form(False),
                                  remove_image: bool = Form(False), image: UploadFile | None = File(None),
                                  db=Depends(get_db), user=Depends(shop_manager)):
        product = db.get(ArtistShopProduct, product_id)
        if not product or product.artist_id != artist_id:
            raise HTTPException(404)
        name, description, shirtee_sku, spreadconnect_sku = name.strip(), description.strip(), shirtee_sku.strip(), spreadconnect_sku.strip()
        if not name:
            raise HTTPException(422, "Bitte einen Artikelnamen eingeben.")
        if fulfillment not in {"manual", "spreadconnect", "shirtee", "digital"}:
            raise HTTPException(422, "Unbekannte Erfüllungsart.")
        try:
            amount = Decimal(price.strip().replace(",", "."))
        except (InvalidOperation, ValueError):
            raise HTTPException(422, "Bitte einen gültigen Verkaufspreis eingeben.")
        if amount < 0 or amount > Decimal("99999999.99") or amount.as_tuple().exponent < -2:
            raise HTTPException(422, "Der Verkaufspreis ist ungültig.")
        stock_val = None
        if stock.strip():
            try:
                stock_val = int(stock.strip())
                if stock_val < 0:
                    raise ValueError()
            except ValueError:
                raise HTTPException(422, "Ungültiger Lagerbestand.")
        ext_img = external_image_url.strip()
        if ext_img and not https_link(ext_img):
            raise HTTPException(422, "Die externe Bild-URL muss mit https:// beginnen.")
        cat_obj = None
        if category_id.strip().isdigit():
            cand = db.get(ArtistShopCategory, int(category_id.strip()))
            if cand and cand.artist_id == artist_id:
                cat_obj = cand
        product.name = name
        product.category_id = cat_obj.id if cat_obj else None
        product.description = description
        product.price = amount
        product.stock = stock_val
        product.fulfillment = fulfillment
        product.shirtee_sku = shirtee_sku
        product.spreadconnect_sku = spreadconnect_sku
        product.external_image_url = ext_img
        product.active = active
        if remove_image:
            product.image = None
        elif image and image.filename:
            product.image = prepare_image(image)
        db.commit()
        return RedirectResponse(f"/agency/artists/{artist_id}/shop?section=products&notice=Artikel+gespeichert", status_code=303)

    @app.post("/agency/artists/{artist_id}/shop/products/{product_id}/delete")
    def delete_shop_product(artist_id: int, product_id: int, db=Depends(get_db), user=Depends(shop_manager)):
        product = db.get(ArtistShopProduct, product_id)
        if not product or product.artist_id != artist_id:
            raise HTTPException(404)
        db.delete(product)
        db.commit()
        return RedirectResponse(f"/agency/artists/{artist_id}/shop?section=products&notice=Artikel+gel%C3%B6scht", status_code=303)

    @app.post("/agency/artists/{artist_id}/shop/test")
    def test_shop(artist_id: int, db=Depends(get_db), user=Depends(shop_manager)):
        key, _ = artist_shirtee_key(db, artist_id)
        if not key:
            raise HTTPException(422, "Zuerst einen Shirtee API-Schlüssel speichern.")
        try:
            products, message = fetch_shirtee_products(key, limit=25, offset=0)
        except ValueError as err:
            body = f'<p style="color:#b91c1c"><strong>Verbindungstest fehlgeschlagen:</strong> {e(err)}</p><p><a class="btn" href="/agency/artists/{artist_id}/shop">← Zurück zu Shop-Einstellungen</a></p>'
            return workspace(db, user, artist_id, "shop", "Shop & Shirtee", body, "")
        preview_cards = "".join(
            '<div style="display:flex;gap:12px;align-items:center;padding:10px;border:1px solid #dbe3ec;border-radius:10px;background:#fff">'
            + (f'<img src="{e(p["image_url"])}" alt="" style="width:56px;height:56px;object-fit:cover;border-radius:6px">' if p["image_url"] else '<div style="width:56px;height:56px;border-radius:6px;background:#f1f5f9;display:grid;place-items:center">👕</div>')
            + f'<div><strong>{e(p["name"])}</strong><br><small style="color:#64748b">SKU: {e(p["sku"])} · {e(p["price"].replace(".", ","))} €</small></div></div>'
            for p in products[:20]
        )
        body = (
            f'<p style="color:#15803d;font-weight:700">✅ Verbindung erfolgreich! {e(message)}</p>'
            f'<p><a class="btn" href="/agency/artists/{artist_id}/shop?section=products">🛍️ Produkte jetzt unter Artikel importieren →</a> '
            f'<a class="btn" href="/agency/artists/{artist_id}/shop">← Zurück</a></p>'
            f'<div style="display:grid;gap:8px;margin-top:14px">{preview_cards or "<p>Keine Produkte in der Vorschau.</p>"}</div>'
        )
        return workspace(db, user, artist_id, "shop", "Shop & Shirtee", body, "")

    def page_body(db, artist_id, page, saved_page):
        if saved_page is not None:
            return formatted_html(saved_page.body)
        if page == "geschichte":
            content = db.get(ArtistContent, artist_id)
            if content and content.about:
                return "<p>" + e(content.about).replace("\n", "<br>") + "</p>"
        return ""

    def _sal_music_api_cfg() -> tuple[str, str, str]:
        base_url = os.getenv("SAL_MUSIC_API_URL", "").strip().rstrip("/")
        key = os.getenv("SAL_MUSIC_API_KEY", "").strip()
        source = os.getenv("SAL_MUSIC_SOURCE_ID", "").strip()
        return base_url, key, source

    def _sal_music_catalog(artist_id: int) -> dict | None:
        base_url, key, source = _sal_music_api_cfg()
        parts = urlsplit(base_url)
        if not base_url or not key or not source or parts.scheme not in {"http", "https"} or not parts.hostname:
            return None
        url = f"{base_url}/api/agency/v1/{source}/artists/{artist_id}/catalog"
        req = OutboundRequest(url, headers={"Authorization": "Bearer " + key, "Accept": "application/json"})
        try:
            with build_opener().open(req, timeout=8) as resp:
                data = json.loads(resp.read(4 * 1024 * 1024))
                return data if isinstance(data, dict) else None
        except Exception:
            return None

    def _parse_int_set(raw: str | None) -> set[int]:
        out = set()
        for part in str(raw or "").split(","):
            part = part.strip()
            if part.isdigit():
                out.add(int(part))
        return out

    def _sal_music_public_releases(db, artist_id: int, root: str) -> list[dict]:
        cat = _sal_music_catalog(artist_id)
        if not cat:
            return []
        sel = db.get(ArtistWebsiteMusicSelection, artist_id)
        show_all = True if (sel is None or sel.show_all) else False
        chosen_albums = _parse_int_set(sel.selected_album_ids) if sel else set()
        chosen_tracks = _parse_int_set(sel.selected_track_ids) if sel else set()
        featured_aid = getattr(sel, "featured_album_id", None) if sel else None

        show_technical = bool(sel and sel.show_technical)
        music_url = os.getenv("SAL_MUSIC_PUBLIC_URL", "https://music.sal-sys.de").rstrip("/")
        tracks_by_album = {}
        orphan_tracks = []
        for t in (cat.get("tracks") or []):
            if t.get("status") != "approved" or (t.get("is_technical") and not show_technical):
                continue
            aid = t.get("album_id")
            if aid:
                tracks_by_album.setdefault(aid, []).append(t)
            else:
                orphan_tracks.append(t)

        type_labels = {"album": "Album", "ep": "EP", "single": "Single"}
        out = []
        for a in (cat.get("albums") or []):
            aid = int(a.get("id") or 0)
            if not show_all and aid not in chosen_albums:
                continue
            a_tracks = tracks_by_album.get(aid, [])
            if not a_tracks:
                continue
            cover_tid = a.get("cover_track_id") or next((t["id"] for t in a_tracks if t.get("has_cover")), None)
            for technical in (False, True):
                group = [t for t in a_tracks if bool(t.get("is_technical")) == technical]
                if not group:
                    continue
                out.append({
                    "label": type_labels.get(str(a.get("type") or "album").lower(), "Release"),
                    "title": str(a.get("title") or "Release") + (" – Technik-Version 👑" if technical else ""),
                    "date": str(a.get("release_date") or ""),
                    "description": str(a.get("description") or "") + ("\n\nTechnik-Version: exklusiv für Premium/VIP auf SAL Music." if technical else ""),
                    "cover": f"{root}/sal-music/cover/{cover_tid}" if cover_tid else "",
                    "link": f"{music_url}/albums/{aid}" + ("?version=technical" if technical else "") if technical or any(t.get("access_level") not in (None, "public") for t in group) else "",
                    "technical": technical,
                    "featured": bool(not technical and featured_aid and aid == featured_aid),
                    "tracks": [{"title": str(t.get("title") or "Track"), "date": t.get("release_date"), "src": "" if technical or t.get("access_level") not in (None, "public") else f"{root}/sal-music/stream/{t['id']}"} for t in group],
                })
        for t in orphan_tracks:
            tid = int(t.get("id") or 0)
            if not show_all and tid not in chosen_tracks:
                continue
            technical = bool(t.get("is_technical"))
            restricted = technical or t.get("access_level") not in (None, "public")
            out.append({
                "label": "Single", "title": str(t.get("title") or "Single") + (" – Technik-Version 👑" if technical else ""),
                "date": str(t.get("release_date") or ""),
                "cover": f"{root}/sal-music/cover/{tid}" if t.get("has_cover") else "",
                "link": f"{music_url}/tracks/{tid}" if restricted else "",
                "technical": technical, "featured": False,
                "tracks": [{"title": str(t.get("title") or "Track"), "src": "" if restricted else f"{root}/sal-music/stream/{tid}"}],
            })
        out.sort(key=lambda item: (0 if item.get("featured") else 1))
        return out

    def _music_selection_section(db, artist_id: int) -> str:
        cat = _sal_music_catalog(artist_id)
        if not cat:
            return (
                '<section style="padding:16px;border:1px solid #fde68a;border-radius:12px;background:#fffbeb;margin-bottom:20px">'
                '<strong>SAL Music nicht verknüpft:</strong> Verknüpfe zuerst ein SAL-Music-Künstlerprofil unter '
                f'<a href="/agency/artists/{artist_id}/channels">Künstler-Kanäle</a>, um Alben, EPs und Singles für diese Musik-Seite auszuwählen.</section>'
            )
        sel = db.get(ArtistWebsiteMusicSelection, artist_id)
        show_all = True if (sel is None or sel.show_all) else False
        chosen_albums = _parse_int_set(sel.selected_album_ids) if sel else set()
        chosen_tracks = _parse_int_set(sel.selected_track_ids) if sel else set()
        tracks_by_album = {}
        orphan_tracks = []
        for t in (cat.get("tracks") or []):
            if t.get("album_id"):
                tracks_by_album.setdefault(t["album_id"], []).append(t)
            else:
                orphan_tracks.append(t)

        cards = []
        type_labels = {"album": "ALBUM", "ep": "EP", "single": "SINGLE"}
        for a in (cat.get("albums") or []):
            aid = int(a["id"])
            a_tracks = tracks_by_album.get(aid, [])
            pub_cnt = sum(1 for t in a_tracks if t.get("status") == "approved")
            checked = " checked" if (show_all or aid in chosen_albums) else ""
            cover_tid = a.get("cover_track_id") or next((t["id"] for t in a_tracks if t.get("has_cover")), None)
            thumb = (
                f'<img src="/agency/artists/{artist_id}/platform-content/music/tracks/{cover_tid}/cover" alt="" style="width:52px;height:52px;object-fit:cover;border-radius:8px;flex-shrink:0">'
                if cover_tid else '<div style="width:52px;height:52px;border-radius:8px;background:#1e293b;color:#fff;display:grid;place-items:center;font-size:22px;flex-shrink:0">♫</div>'
            )
            tbadge = type_labels.get(str(a.get("type") or "album").lower(), "ALBUM")
            cards.append(
                '<label style="display:flex;align-items:center;gap:12px;padding:10px 12px;border:1px solid #dbe3ec;border-radius:10px;background:#fff;cursor:pointer;margin:0">'
                f'<input type="checkbox" name="album_ids" value="{aid}"{checked} style="width:18px;height:18px;flex-shrink:0">'
                f'{thumb}<span style="min-width:0"><strong style="display:block;overflow:hidden;text-overflow:ellipsis;white-space:nowrap">{e(a.get("title") or "")}</strong>'
                f'<small style="color:#64748b">{tbadge} · {pub_cnt}/{len(a_tracks)} öffentlich abspielbar</small></span></label>'
            )
        for t in orphan_tracks:
            tid = int(t["id"])
            checked = " checked" if (show_all or tid in chosen_tracks) else ""
            thumb = (
                f'<img src="/agency/artists/{artist_id}/platform-content/music/tracks/{tid}/cover" alt="" style="width:52px;height:52px;object-fit:cover;border-radius:8px;flex-shrink:0">'
                if t.get("has_cover") else '<div style="width:52px;height:52px;border-radius:8px;background:#1e293b;color:#fff;display:grid;place-items:center;font-size:22px;flex-shrink:0">♫</div>'
            )
            st_lbl = "Öffentlich abspielbar" if t.get("status") == "approved" else "Noch nicht öffentlich"
            cards.append(
                '<label style="display:flex;align-items:center;gap:12px;padding:10px 12px;border:1px solid #dbe3ec;border-radius:10px;background:#fff;cursor:pointer;margin:0">'
                f'<input type="checkbox" name="track_ids" value="{tid}"{checked} style="width:18px;height:18px;flex-shrink:0">'
                f'{thumb}<span style="min-width:0"><strong style="display:block;overflow:hidden;text-overflow:ellipsis;white-space:nowrap">{e(t.get("title") or "")}</strong>'
                f'<small style="color:#64748b">SINGLE · {st_lbl}</small></span></label>'
            )
        show_all_chk = " checked" if show_all else ""
        technical_chk = " checked" if sel and sel.show_technical else ""
        featured_aid = getattr(sel, "featured_album_id", None) if sel else None
        feat_opts = ['<option value="">— Kein spezielles Album hervorheben —</option>']
        for a in (cat.get("albums") or []):
            aid = int(a["id"])
            sel_attr = " selected" if featured_aid == aid else ""
            feat_opts.append(f'<option value="{aid}"{sel_attr}>{e(a.get("title") or "")} ({type_labels.get(str(a.get("type") or "album").lower(), "ALBUM")})</option>')
        empty_rel = '<p style="color:#64748b;margin:0">Noch keine Releases im verknüpften SAL-Music-Profil vorhanden.</p>'
        return (
            '<section style="padding:18px;border:1px solid #bfdbfe;border-radius:12px;background:#eff6ff;margin-bottom:22px">'
            '<h2 style="margin-top:0">🎵 Alben, EPs &amp; Singles für die Website auswählen</h2>'
            '<p style="color:#1e3a8a;margin-top:0">Auf der Musik-Seite erscheinen die gewählten Releases als Cover-Grid — beim Klick öffnet sich der Player mit der Playlist.</p>'
            f'<form method="post" action="/agency/artists/{artist_id}/website/musik/selection" style="display:grid;gap:12px">'
            f'<label class="check" style="font-weight:700"><input type="checkbox" name="show_all" value="true"{show_all_chk}> Alle freigegebenen Veröffentlichungen automatisch anzeigen (oder unten gezielt auswählen)</label>'
            f'<label class="check"><input type="checkbox" name="show_technical" value="true"{technical_chk}> Technik-Versionen auf der Website anzeigen (Premium/VIP – Wiedergabe über SAL Music)</label>'
            f'<label style="max-width:440px">Ausgewähltes / Hervorgehobenes Album (wird zuerst gezeigt)<select name="featured_album_id">{"".join(feat_opts)}</select></label>'
            f'<div style="display:grid;grid-template-columns:repeat(auto-fill,minmax(260px,1fr));gap:10px">{"".join(cards) or empty_rel}</div>'
            '<div><button type="submit">Musik-Auswahl speichern</button></div></form></section>'
        )

    @app.post("/agency/artists/{artist_id}/website/musik/selection")
    def save_website_music_selection(
        artist_id: int,
        show_all: bool = Form(False),
        show_technical: bool = Form(False),
        featured_album_id: str = Form(""),
        album_ids: list[str] = Form(default=[]),
        track_ids: list[str] = Form(default=[]),
        db=Depends(get_db),
        user=Depends(website_manager),
    ):
        artist_record(db, artist_id)
        a_clean = [a.strip() for a in album_ids if a.strip().isdigit()]
        t_clean = [t.strip() for t in track_ids if t.strip().isdigit()]
        feat_val = int(featured_album_id.strip()) if featured_album_id.strip().isdigit() else None
        if feat_val and not show_all and str(feat_val) not in a_clean:
            a_clean.append(str(feat_val))
        row = db.get(ArtistWebsiteMusicSelection, artist_id) or ArtistWebsiteMusicSelection(artist_id=artist_id)
        row.show_all = show_all
        row.show_technical = show_technical
        row.selected_album_ids = ",".join(dict.fromkeys(a_clean))
        row.selected_track_ids = ",".join(dict.fromkeys(t_clean))
        row.featured_album_id = feat_val
        db.add(row)
        db.commit()
        return RedirectResponse(f"/agency/artists/{artist_id}/website/seiten/musik?" + urlencode({"notice": "Musik-Auswahl für die Website gespeichert."}), status_code=303)

    def music_content(db, artist, site, root: str = ""):
        effective_root = root if root != "" else ""
        profile = db.get(ArtistProfile, artist.id)
        content = db.get(ArtistContent, artist.id)
        sal_releases = _sal_music_public_releases(db, artist.id, effective_root)
        local_releases = releases_service.public_releases(db, artist.id, site.slug)
        releases = sal_releases + local_releases
        links = artist_link_lists.public_links(db, artist.id)
        if profile and https_link(profile.website):
            links.append(("Website", profile.website))
        if content and content.links:
            for key, url in content.links.get("platforms", {}).items():
                if key in link_labels and https_link(url):
                    links.append((link_labels[key], url))
            links.extend((label, url) for label, url in content.links.get("additional", []) if https_link(url))
        link_items = "".join(f'<li><a href="{e(url)}" rel="noreferrer">{e(label)} <span aria-hidden="true">↗</span></a></li>'
                             for label, url in links)
        link_section = f'<section class="section"><h2>Musik &amp; Links</h2><ul class="links">{link_items}</ul></section>' if links else ""
        return release_section(releases) + link_section

    def artist_website(db, site, artist, feedback="", status=200, request: Request | None = None):
        root = site_root(request, site)
        profile = db.get(ArtistProfile, artist.id)
        content = db.get(ArtistContent, artist.id)
        preview = content.preview if content else ""
        image = f"{root}/bild" if content and content.image_kind else (
            https_link(profile.photo_url) if profile else "")
        initials = "".join(part[0] for part in artist.name.split()[:2]).upper()
        cover = (f'<img src="{e(image)}" alt="{e(artist.name)}" class="{"logo" if content and content.image_kind == "logo" else ""}">'
                 if image else f'<span aria-hidden="true">{e(initials)}</span>')
        genre = f'<p class="eyebrow">{e(profile.genre)}</p>' if profile and profile.genre else ""
        theme = getattr(site, "website_theme", "standard")
        if theme in THEMES and (not genre or theme == "sandro-it"):
            genre = f'<p class="eyebrow">{e(THEMES[theme][1])}</p>'
        intro = f"<p>{e(preview)}</p>" if preview else ""
        hero = (f'<section class="hero"><div>{genre}<h1 data-artist-name>{e(artist.name)}</h1>{intro}'
                f'<a class="button" href="{root}/kontakt">Kontakt aufnehmen <span aria-hidden="true">↗</span></a>'
                f'</div><figure class="cover">{cover}</figure></section>')
        copy = page_body(db, artist.id, "startseite", db.get(WebsitePage, (artist.id, "startseite")))
        introduction = f'<section class="section rich-text">{copy}</section>' if copy else ""
        return render_public(db, artist, root, hero + introduction, description=preview, status=status,
                             image=image, canonical_url=site_canonical(site, "/"))

    def artist_contact_page(db, site, artist, feedback="", status=200, request: Request | None = None):
        root = site_root(request, site)
        message = f'<p class="feedback" role="status">{e(feedback)}</p>' if feedback else ""
        contact = (f'<section class="section contact" id="kontakt"><div><h2>Kontakt</h2>'
                   '<p class="contact-intro">Für Booking, Presse und Anfragen. Deine Angaben werden zur Bearbeitung der Nachricht an das zuständige Postfach übermittelt.</p></div>'
                   f'<form method="post" action="{root}/kontakt#kontakt">{message}'
                   + artist_contact_fields(str(artist.id))
                   + '<button type="submit" class="button">Nachricht senden</button></form></section>')
        return render_public(db, artist, root, contact, page="kontakt", status=status,
                             canonical_url=site_canonical(site, "/kontakt"))

    def front_contact_popup(front):
        root = '/@' + front['slug']
        fields = artist_contact_fields('front-' + str(front['id']))
        return (f'<section class="front-contact-modal" hidden data-front-contact-modal><article><button type="button" class="front-contact-close" data-front-contact-close aria-label="Schließen">×</button><h2>Kontakt</h2><form action="{root}/kontakt" method="post" data-front-contact-form>{fields}<button type="submit">Nachricht senden</button><p data-front-contact-result role="status"></p></form></article></section>'
                '''<script>(function(){const button=document.querySelector('[data-front-contact]'),modal=document.querySelector('[data-front-contact-modal]');if(!button||!modal)return;const close=()=>modal.hidden=true;button.addEventListener('click',()=>modal.hidden=false);modal.querySelector('[data-front-contact-close]').addEventListener('click',close);modal.addEventListener('click',e=>{if(e.target===modal)close()});modal.querySelector('form').addEventListener('submit',async e=>{e.preventDefault();const form=e.currentTarget,result=form.querySelector('[data-front-contact-result]');result.textContent='Wird gesendet …';try{const response=await fetch(form.action,{method:'POST',headers:{'Content-Type':'application/x-www-form-urlencoded'},body:new URLSearchParams(new FormData(form))});const data=await response.json();result.textContent=data.message||'Nachricht gesendet.';if(response.ok)form.reset()}catch(_){result.textContent='Senden fehlgeschlagen. Bitte später erneut versuchen.'}})})()</script>''')

    def redirect_to_editor(artist_id, message):
        return RedirectResponse(f"/agency/artists/{artist_id}/website?" + urlencode({"notice": message}), status_code=303)

    class Websites:
        def can_manage(self, db, user, artist_id):
            return can_manage(db, user, artist_id)

        def workspace(self, db, user, artist_id, active, title, body, notice):
            return workspace(db, user, artist_id, active, title, body, notice)

        def news_controls(self, db, user, artist_id=None):
            return news_link(db, user, artist_id)

        def controls(self, db, artist_id, user):
            site = db.get(ArtistWebsite, artist_id)
            public_link = (f'<p><a href="/@{site.slug}" target="_blank" rel="noopener noreferrer">Öffentliche Künstlerwebsite öffnen</a></p>'
                           if site and site.published else "")
            manage = (f'<p><a href="/agency/artists/{artist_id}/website">Künstlerverwaltung öffnen</a></p>'
                      if can_manage(db, user, artist_id) else "")
            website = f'<section><h3>Künstlerwebsite</h3>{public_link}{manage}</section>' if public_link or manage else ""
            return website + releases_service.controls(db, artist_id, user)

    @app.get("/agency/artists/{artist_id}/website")
    def manage_artist_website(artist_id: int, request: Request, notice: str = "", db=Depends(get_db), user=Depends(website_manager)):
        artist = artist_record(db, artist_id)
        site = db.get(ArtistWebsite, artist_id)
        slug = site.slug if site else suggested_slug(db, artist)
        origin = https_link(os.getenv("SAL_ARTIST_PUBLIC_URL") or os.getenv("SAL_PUBLIC_URL", "")).rstrip("/") or str(request.base_url).rstrip("/")
        backup_url = f"{origin}/@{slug}"
        primary_dom = normalize_domain_host(site.primary_domain) if site else ""
        alias_raw = site.alias_domains if site else ""
        alias_list = [normalize_domain_host(a) for a in re.split(r"[\s,;]+", alias_raw) if normalize_domain_host(a)]
        primary_url = f"https://{primary_dom}" if primary_dom else backup_url
        if site and site.published:
            dom_lines = [f'<div><strong>Haupt-Adresse:</strong> <a href="{e(primary_url)}" target="_blank" rel="noopener noreferrer">{e(primary_url)} ↗</a></div>']
            if primary_dom:
                dom_lines.append(f'<div><strong>Backup-Adresse:</strong> <a href="{e(backup_url)}" target="_blank" rel="noopener noreferrer">{e(backup_url)} ↗</a></div>')
            if alias_list:
                al_html = ", ".join(f'<a href="https://{e(a)}" target="_blank" rel="noopener noreferrer">{e(a)}</a>' for a in alias_list)
                dom_lines.append(f'<div><strong>Alias-Domains:</strong> {al_html}</div>')
            status = '<div style="padding:12px 14px;border:1px solid #bfdbfe;background:#eff6ff;border-radius:10px;margin-bottom:16px;display:grid;gap:4px">' + "".join(dom_lines) + '</div>'
        else:
            status = f'<p style="color:#64748b">Entwurf · Haupt-Adresse: <code>{e(primary_url)}</code> (Backup: <code>{e(backup_url)}</code>)</p>'
        checked = "checked" if site and site.published else ""
        email = site.contact_email if site else ""
        body = (
            f'{status}<form method="post" action="/agency/artists/{artist_id}/website" style="display:grid;gap:12px;max-width:640px">'
            f'{previews(getattr(site, "website_theme", "standard"))}'
            f'<label>URL-Name nach /@ (Backup-Adresse auf {e(origin)}/@...)<input name="slug" maxlength="64" value="{e(slug)}" required></label>'
            f'<label>Haupt-Domain (optional, z. B. empathicleon.de)<input name="primary_domain" maxlength="253" value="{e(primary_dom)}" placeholder="kuenstler-domain.de"></label>'
            '<small style="color:#475569;margin-top:-8px">Wenn eingetragen, wird diese Domain als Hauptadresse für die Website und für Linklisten (<code>https://hauptdomain/@LINK_NAME</code>) genutzt. Die Backup-Adresse bleibt immer erreichbar.</small>'
            f'<label>Alias-Domains (optional, eine pro Zeile oder mit Komma getrennt)<textarea name="alias_domains" rows="3" maxlength="2000" placeholder="www.kuenstler-domain.de&#10;andere-domain.de">{e(alias_raw)}</textarea></label>'
            '<small style="color:#475569;margin-top:-8px">Alias-Domains zeigen direkt mit auf diese Künstler-Website (DNS A-/CNAME-Eintrag auf diesen Server richten).</small>'
            f'<label>Empfänger für das Kontaktformular<input type="email" name="contact_email" maxlength="254" '
            f'value="{e(email)}" placeholder="{AGENCY_EMAIL}"></label>'
            f'<label class="check"><input type="checkbox" name="published" value="true" {checked}> Website veröffentlichen</label>'
            '<button style="width:fit-content">Speichern</button></form>'
        )
        return workspace(db, user, artist_id, "settings", "Website & Kontakt", body, notice)

    @app.post("/agency/artists/{artist_id}/website")
    def save_artist_website(artist_id: int, slug: str = Form("", max_length=64),
                            website_theme: str = Form("", max_length=40),
                            primary_domain: str = Form("", max_length=253),
                            alias_domains: str = Form("", max_length=2000),
                            contact_email: str = Form("", max_length=254), published: bool = Form(False),
                            db=Depends(get_db), user=Depends(website_manager)):
        artist = artist_record(db, artist_id)
        site = db.get(ArtistWebsite, artist_id)
        slug = slug.strip().lower() or (site.slug if site else suggested_slug(db, artist))
        if not SLUG.fullmatch(slug):
            return redirect_to_editor(artist_id, "Als URL-Namen Buchstaben a–z, Zahlen, Bindestriche oder Unterstriche verwenden.")
        email = contact_email.strip()
        if email and not EMAIL.fullmatch(email):
            return redirect_to_editor(artist_id, "Bitte eine gültige E-Mail-Adresse eingeben.")
        pdom = ""
        if primary_domain.strip():
            pdom = normalize_domain_host(primary_domain)
            if not pdom:
                return redirect_to_editor(artist_id, "Ungültige Haupt-Domain (z. B. beispiel.de ohne Pfad angeben).")
        try:
            aliases = parse_alias_domains(alias_domains)
        except ValueError as err:
            return redirect_to_editor(artist_id, str(err))
        aliases = [a for a in aliases if a != pdom]
        portal_host = normalize_domain_host(os.getenv("SAL_PUBLIC_URL", ""))
        claimed = [d for d in ([pdom] + aliases) if d]
        if portal_host and portal_host in claimed:
            return redirect_to_editor(artist_id, f"Die Portal-Domain {portal_host} kann nicht als Künstler-Domain eingetragen werden.")
        if claimed:
            others = db.query(ArtistWebsite).filter(ArtistWebsite.artist_id != artist_id).all()
            taken = set()
            for o in others:
                op = normalize_domain_host(o.primary_domain)
                if op:
                    taken.add(op)
                for oa in re.split(r"[\s,;]+", o.alias_domains or ""):
                    oah = normalize_domain_host(oa)
                    if oah:
                        taken.add(oah)
            conflict = next((d for d in claimed if d in taken), None)
            if conflict:
                return redirect_to_editor(artist_id, f"Die Domain {conflict} wird bereits von einem anderen Künstler verwendet.")
        site = site or ArtistWebsite(artist_id=artist_id)
        site.slug = slug
        site.primary_domain = pdom
        site.alias_domains = "\n".join(aliases)
        if website_theme == "standard" or website_theme in THEMES:
            site.website_theme = website_theme
        site.contact_email = email
        site.published = published
        db.add(site)
        try:
            db.commit()
        except IntegrityError:
            db.rollback()
            return redirect_to_editor(artist_id, "Dieser URL-Name ist bereits vergeben.")
        _invalidate_domain_cache()
        return redirect_to_editor(artist_id, "Künstlerwebsite & Domains gespeichert.")

    def _available_sal_mailboxes(db, user) -> list[str]:
        try:
            lines = Path("/mail-config/postfix-accounts.cf").read_text(encoding="utf-8").splitlines()
            configured = sorted({
                line.partition("|")[0].strip().lower()
                for line in lines
                if "|" in line and "@" in line.partition("|")[0] and not line.lstrip().startswith("#")
            })
        except (OSError, UnicodeError):
            configured = []
        if not configured:
            return []
        if user.role == "admin":
            return configured
        linked = set()
        link_tbl = base.metadata.tables.get("agency_mail_portal_links")
        if link_tbl is not None:
            try:
                rows = db.execute(link_tbl.select().where(link_tbl.c.user_id == user.id)).mappings().all()
                for r in rows:
                    addr = str(r.get("address") or "").strip().lower()
                    if addr:
                        linked.add(addr)
            except Exception:
                pass
        if getattr(user, "email", None):
            linked.add(str(user.email).strip().lower())
        return [addr for addr in configured if addr in linked]

    def _resolve_artist_smtp(db, artist_id: int) -> SMTPSettings | None:
        cfg = db.get(ArtistWebsiteMailSettings, artist_id)
        if not cfg or cfg.mode == "default":
            return None
        tls_verify = os.getenv("SAL_MAIL_TLS_VERIFY", "true").strip().lower() not in {"0", "false", "no"}
        if cfg.mode == "sal_mail" and cfg.sal_mailbox and EMAIL.fullmatch(cfg.sal_mailbox):
            host = os.getenv("SAL_MAIL_SMTP_HOST", os.getenv("SAL_MAIL_HOST", "mail.sal-sys.de")).strip() or "sal-mail"
            pw = ""
            if cfg.sal_password_encrypted:
                try:
                    pw = shop_cipher().decrypt(cfg.sal_password_encrypted).decode("utf-8")
                except (InvalidToken, UnicodeError, HTTPException):
                    pw = ""
            port = int(os.getenv("SAL_MAIL_SMTP_PORT", "587")) if pw else 25
            sec = "starttls" if pw else "plain"
            sender = EmailHeaderAddress(display_name=(cfg.from_name or "").strip(), addr_spec=cfg.sal_mailbox.strip())
            return SMTPSettings(host=host, port=port, security=sec, sender=sender, username=cfg.sal_mailbox.strip() if pw else "", password=pw, tls_verify=tls_verify)
        if cfg.mode == "external" and cfg.smtp_host and cfg.from_email and EMAIL.fullmatch(cfg.from_email):
            pw = ""
            if cfg.smtp_password_encrypted:
                try:
                    pw = shop_cipher().decrypt(cfg.smtp_password_encrypted).decode("utf-8")
                except (InvalidToken, UnicodeError, HTTPException):
                    pw = ""
            sec = cfg.smtp_security if cfg.smtp_security in {"starttls", "ssl", "plain"} else "starttls"
            port = cfg.smtp_port if (1 <= int(cfg.smtp_port or 0) <= 65535) else {"starttls": 587, "ssl": 465, "plain": 25}[sec]
            sender = EmailHeaderAddress(display_name=(cfg.from_name or "").strip(), addr_spec=cfg.from_email.strip())
            return SMTPSettings(host=cfg.smtp_host.strip(), port=int(port), security=sec, sender=sender, username=(cfg.smtp_username or "").strip(), password=pw, tls_verify=True)
        return None

    @app.get("/agency/artists/{artist_id}/website/mail")
    def manage_artist_mail(artist_id: int, notice: str = "", db=Depends(get_db), user=Depends(website_manager)):
        artist = artist_record(db, artist_id)
        cfg = db.get(ArtistWebsiteMailSettings, artist_id)
        site = db.get(ArtistWebsite, artist_id)
        mailboxes = _available_sal_mailboxes(db, user)
        mode = cfg.mode if cfg else "default"
        sel_mb = cfg.sal_mailbox if cfg else ""
        if sel_mb and sel_mb not in mailboxes:
            mailboxes = [sel_mb] + mailboxes
        mb_opts = '<option value="">— Mailbox auswählen —</option>' + "".join(
            f'<option value="{e(mb)}"{" selected" if mb == sel_mb else ""}>{e(mb)}</option>' for mb in mailboxes
        )
        no_mb_note = (
            '<p style="color:#b45309;font-size:13px;margin:4px 0 0">Hinweis: Aktuell ist deinem Konto noch keine SAL-Mail-Mailbox zugeordnet. '
            'Ein Admin kann unter <strong>SAL Mail → Mailboxen</strong> ein Postfach mit deinem Account verknüpfen, oder du trägst unten externe SMTP-Daten ein.</p>'
            if not mailboxes else ""
        )
        sec_cur = cfg.smtp_security if cfg else "starttls"
        sec_opts = "".join(
            f'<option value="{k}"{" selected" if sec_cur == k else ""}>{lbl}</option>'
            for k, lbl in (("starttls", "STARTTLS (Port 587)"), ("ssl", "SSL / TLS (Port 465)"), ("plain", "Unverschlüsselt (Port 25)"))
        )
        has_sal_pw = bool(cfg and cfg.sal_password_encrypted)
        has_ext_pw = bool(cfg and cfg.smtp_password_encrypted)
        test_recipient = (site.contact_email if site and site.contact_email else (getattr(user, "email", "") or AGENCY_EMAIL))
        body = (
            '<p>Lege fest, über welchen Mail-Server E-Mails von dieser Künstler-Website (z. B. Kontaktformular) versendet werden.</p>'
            f'<form method="post" action="/agency/artists/{artist_id}/website/mail" style="display:grid;gap:14px;max-width:680px">'
            '<fieldset style="border:1px solid #cbd5e1;border-radius:10px;padding:14px;display:grid;gap:8px">'
            '<legend style="font-weight:700;padding:0 6px">Versand-Modus wählen</legend>'
            f'<label class="check"><input type="radio" name="mode" value="default"{" checked" if mode == "default" else ""}> Standard (Globaler Portal-Mailserver)</label>'
            f'<label class="check"><input type="radio" name="mode" value="sal_mail"{" checked" if mode == "sal_mail" else ""}> Eigener SAL Mail-Server (verknüpfte Mailbox auswählen)</label>'
            f'<label class="check"><input type="radio" name="mode" value="external"{" checked" if mode == "external" else ""}> Externer SMTP-Server (eigene Zugangsdaten)</label>'
            '</fieldset>'
            f'<label>Absender-Name (optional, z. B. {e(artist.name)})<input name="from_name" maxlength="120" value="{e(cfg.from_name if cfg else artist.name)}"></label>'

            '<section id="mail-box-sal" style="padding:14px;border:1px solid #bfdbfe;border-radius:10px;background:#eff6ff;display:grid;gap:10px">'
            '<h3 style="margin:0">📬 Eigener SAL Mail-Server</h3>'
            f'<label style="margin:0">SAL Mail Postfach (Absender)<select name="sal_mailbox">{mb_opts}</select></label>'
            f'{no_mb_note}'
            f'<label style="margin:0">Mailbox-Passwort (für SMTP-Auth auf Port 587; leer lassen = bestehendes behalten / lokaler Relay)'
            f'<input type="password" name="sal_password" maxlength="256" autocomplete="new-password" placeholder="{"Gespeichert – leer lassen zum Behalten" if has_sal_pw else "Optionales Mailbox-Passwort"}"></label>'
            + ('<label class="check"><input type="checkbox" name="clear_sal_password" value="true"> Gespeichertes Mailbox-Passwort entfernen</label>' if has_sal_pw else '')
            + '</section>'

            '<section id="mail-box-ext" style="padding:14px;border:1px solid #cbd5e1;border-radius:10px;background:#f8fafc;display:grid;gap:10px">'
            '<h3 style="margin:0">🌐 Externer SMTP-Server</h3>'
            '<div style="display:grid;grid-template-columns:2fr 1fr;gap:10px">'
            f'<label style="margin:0">SMTP-Host<input name="smtp_host" maxlength="255" value="{e(cfg.smtp_host if cfg else "")}" placeholder="smtp.beispiel.de"></label>'
            f'<label style="margin:0">Port<input type="number" name="smtp_port" min="1" max="65535" value="{cfg.smtp_port if cfg else 587}"></label></div>'
            f'<label style="margin:0">Verschlüsselung<select name="smtp_security">{sec_opts}</select></label>'
            f'<label style="margin:0">Absender-E-Mail-Adresse (From)<input type="email" name="from_email" maxlength="254" value="{e(cfg.from_email if cfg else "")}" placeholder="info@kuenstler-domain.de"></label>'
            f'<label style="margin:0">SMTP-Benutzername<input name="smtp_username" maxlength="255" value="{e(cfg.smtp_username if cfg else "")}" autocomplete="username"></label>'
            f'<label style="margin:0">SMTP-Passwort<input type="password" name="smtp_password" maxlength="256" autocomplete="new-password" placeholder="{"Gespeichert – leer lassen zum Behalten" if has_ext_pw else "Passwort eingeben"}"></label>'
            + ('<label class="check"><input type="checkbox" name="clear_smtp_password" value="true"> Gespeichertes SMTP-Passwort entfernen</label>' if has_ext_pw else '')
            + '</section>'

            '<div><button type="submit">💾 Mail-Einstellungen speichern</button></div></form>'

            f'<form method="post" action="/agency/artists/{artist_id}/website/mail/test" style="display:flex;gap:8px;flex-wrap:wrap;align-items:end;margin-top:20px;padding:14px;border:1px solid #dbe3ec;border-radius:10px;background:#fff;max-width:680px">'
            f'<label style="margin:0;flex:1;min-width:220px">Test-E-Mail senden an<input type="email" name="test_email" required maxlength="254" value="{e(test_recipient)}"></label>'
            '<button type="submit" style="margin:0;background:#0f766e;color:#fff">✉️ Test-E-Mail senden</button></form>'

            '''<script>(function(){
              const sal=document.getElementById('mail-box-sal'), ext=document.getElementById('mail-box-ext');
              function sync(){
                const v=(document.querySelector('input[name="mode"]:checked')||{}).value||'default';
                if(sal)sal.style.display=v==='sal_mail'?'grid':'none';
                if(ext)ext.style.display=v==='external'?'grid':'none';
              }
              document.querySelectorAll('input[name="mode"]').forEach(r=>r.addEventListener('change',sync));
              sync();
            })();</script>'''
        )
        return workspace(db, user, artist_id, "mail", "Mail-Server", body, notice)

    @app.post("/agency/artists/{artist_id}/website/mail")
    def save_artist_mail(
        artist_id: int,
        mode: str = Form("default"),
        from_name: str = Form("", max_length=120),
        sal_mailbox: str = Form("", max_length=254),
        sal_password: str = Form("", max_length=256),
        clear_sal_password: bool = Form(False),
        smtp_host: str = Form("", max_length=255),
        smtp_port: int = Form(587),
        smtp_security: str = Form("starttls"),
        from_email: str = Form("", max_length=254),
        smtp_username: str = Form("", max_length=255),
        smtp_password: str = Form("", max_length=256),
        clear_smtp_password: bool = Form(False),
        db=Depends(get_db),
        user=Depends(website_manager),
    ):
        artist_record(db, artist_id)
        mode = mode.strip().lower()
        if mode not in {"default", "sal_mail", "external"}:
            mode = "default"
        sal_mb = sal_mailbox.strip().lower()
        if mode == "sal_mail":
            allowed = _available_sal_mailboxes(db, user)
            if not sal_mb or not EMAIL.fullmatch(sal_mb) or (allowed and sal_mb not in allowed and user.role != "admin"):
                return RedirectResponse(f"/agency/artists/{artist_id}/website/mail?" + urlencode({"notice": "Bitte eine gültige verknüpfte SAL-Mail-Mailbox auswählen."}), status_code=303)
        if mode == "external":
            if not smtp_host.strip() or not EMAIL.fullmatch(from_email.strip()):
                return RedirectResponse(f"/agency/artists/{artist_id}/website/mail?" + urlencode({"notice": "Für externen SMTP bitte mindestens SMTP-Host und gültige Absender-E-Mail angeben."}), status_code=303)
        sec = smtp_security.strip().lower()
        if sec not in {"starttls", "ssl", "plain"}:
            sec = "starttls"
        port = smtp_port if 1 <= smtp_port <= 65535 else 587
        cfg = db.get(ArtistWebsiteMailSettings, artist_id) or ArtistWebsiteMailSettings(artist_id=artist_id)
        cfg.mode = mode
        cfg.from_name = from_name.strip()[:120]
        cfg.sal_mailbox = sal_mb
        if clear_sal_password:
            cfg.sal_password_encrypted = None
        elif sal_password:
            cfg.sal_password_encrypted = shop_cipher().encrypt(sal_password.encode("utf-8"))
        cfg.smtp_host = smtp_host.strip()[:255]
        cfg.smtp_port = port
        cfg.smtp_security = sec
        cfg.from_email = from_email.strip()[:254]
        cfg.smtp_username = smtp_username.strip()[:255]
        if clear_smtp_password:
            cfg.smtp_password_encrypted = None
        elif smtp_password:
            cfg.smtp_password_encrypted = shop_cipher().encrypt(smtp_password.encode("utf-8"))
        db.add(cfg)
        db.commit()
        return RedirectResponse(f"/agency/artists/{artist_id}/website/mail?" + urlencode({"notice": "Mail-Server-Einstellungen gespeichert."}), status_code=303)

    @app.post("/agency/artists/{artist_id}/website/mail/test")
    def test_artist_mail(artist_id: int, test_email: str = Form(..., max_length=254), db=Depends(get_db), user=Depends(website_manager)):
        artist = artist_record(db, artist_id)
        recipient = test_email.strip()
        if not EMAIL.fullmatch(recipient):
            return RedirectResponse(f"/agency/artists/{artist_id}/website/mail?" + urlencode({"notice": "Bitte eine gültige Ziel-E-Mail-Adresse eingeben."}), status_code=303)
        smtp_cfg = _resolve_artist_smtp(db, artist_id)
        if smtp_cfg is None:
            from modules.agency_artist_contact import _smtp_settings as _portal_smtp
            try:
                smtp_cfg = _portal_smtp()
            except ValueError as err:
                return RedirectResponse(f"/agency/artists/{artist_id}/website/mail?" + urlencode({"notice": f"Standard-SMTP-Konfiguration fehlerhaft: {err}"}), status_code=303)
        if smtp_cfg is None:
            return RedirectResponse(f"/agency/artists/{artist_id}/website/mail?" + urlencode({"notice": "Kein Mail-Server konfiguriert (weder Künstler-SMTP noch Portal-Standard)."}), status_code=303)
        try:
            send_test_artist_email(smtp_cfg, recipient, artist.name)
            msg = f"✅ Test-E-Mail erfolgreich über {smtp_cfg.host}:{smtp_cfg.port} an {recipient} versendet."
        except Exception as err:
            msg = f"⚠️ Test-Versand fehlgeschlagen ({type(err).__name__}: {str(err)[:220]})"
        return RedirectResponse(f"/agency/artists/{artist_id}/website/mail?" + urlencode({"notice": msg}), status_code=303)

    @app.get("/agency/artists/{artist_id}/website/module")
    def manage_modules(artist_id: int, notice: str = "", db=Depends(get_db), user=Depends(website_manager)):
        from modules.artist_website_ext.common import ensure_all_extension_tables
        from modules.artist_website_ext.account_menu import ensure_account_tables
        ensure_all_extension_tables(db)
        ensure_account_tables(db)
        enabled_set = set(active_modules(db, artist_id))

        def _render_cards(defs):
            out = []
            for key, label, desc, _ in defs:
                checked = " checked" if key in enabled_set else ""
                badge = '<span style="background:#dcfce7;color:#166534;padding:2px 8px;border-radius:999px;font-size:12px;font-weight:700">Aktiv</span>' if key in enabled_set else '<span style="background:#f1f5f9;color:#64748b;padding:2px 8px;border-radius:999px;font-size:12px;font-weight:700">Aus</span>'
                extra_link = ""
                if key == "fotos" and key in enabled_set:
                    extra_link = f' · <a href="/agency/artists/{artist_id}/website/fotos">Alben &amp; Bilder verwalten →</a>'
                elif key in {"shop_spreadconnect", "shop_shirtee"} and key in enabled_set:
                    extra_link = f' · <a href="/agency/artists/{artist_id}/shop">Zu den Shop-Einstellungen →</a>'
                out.append(
                    '<label style="display:flex;align-items:flex-start;gap:12px;padding:14px;border:1px solid #dbe3ec;border-radius:12px;background:#fff;cursor:pointer">'
                    f'<input type="checkbox" name="modules" value="{key}"{checked} style="width:18px;height:18px;margin-top:2px">'
                    f'<span style="flex:1"><strong style="display:flex;align-items:center;gap:8px;flex-wrap:wrap">{e(label)} {badge}</strong>'
                    f'<small style="display:block;color:#64748b;margin-top:3px">{e(desc)}{extra_link}</small></span></label>'
                )
            return "".join(out)

        try:
            _acct_row = db.execute(text("SELECT enabled FROM agency_artist_account_menu WHERE artist_id = :aid"), {"aid": artist_id}).fetchone()
        except Exception:
            db.rollback()
            _acct_row = None
        _acct_on = bool(_acct_row and _acct_row[0])
        _acct_card = (
            '<label style="display:flex;align-items:flex-start;gap:12px;padding:14px;border:1px solid #dbe3ec;border-radius:12px;background:#fff;cursor:pointer;margin:12px 0">'
            f'<input type="checkbox" name="acct_menu_enabled" value="1"{" checked" if _acct_on else ""} style="width:18px;height:18px;margin-top:2px">'
            f'<span style="flex:1"><strong style="display:flex;align-items:center;gap:8px;flex-wrap:wrap">👤 Konto-Menü (oben rechts)</strong>'
            f'<small style="display:block;color:#64748b;margin-top:3px">Zeigt rechts neben dem Menü Login &amp; Registrieren (ausgeloggt) bzw. rundes Profilbild + Profilmenü (eingeloggt), inkl. SAL Login &amp; Backend-Sync. '
            f'<a href="/agency/artists/{artist_id}/website/konto-menu">Einstellungen &amp; Accounts →</a></small></span></label>'
        )
        body = (
            '<p>Aktiviere oder deaktiviere einzelne Seiten für die Künstlerwebsite. Deaktivierte Seiten sind nicht öffentlich '
            f'erreichbar und erscheinen nicht im Menü.</p><form method="post" action="/agency/artists/{artist_id}/website/module">'
            + _render_cards(WEBSITE_MODULES) + get_extension_module_cards_html(db, artist_id) + _acct_card + '<button>Speichern</button></form>'
        )
        return workspace(db, user, artist_id, "modules", "Website- & Shop-Module", body, notice)

    @app.post("/agency/artists/{artist_id}/website/module")
    def save_modules(artist_id: int, modules: list[str] = Form(default=[]), acct_menu_enabled: str = Form(""), db=Depends(get_db), user=Depends(website_manager)):
        from modules.artist_website_ext.account_menu import ensure_account_tables
        ensure_account_tables(db)
        db.execute(
            text(
                "INSERT INTO agency_artist_account_menu (artist_id, enabled, updated_at) VALUES (:aid, :en, NOW()) "
                "ON CONFLICT (artist_id) DO UPDATE SET enabled = EXCLUDED.enabled, updated_at = NOW()"
            ),
            {"aid": int(artist_id), "en": bool(acct_menu_enabled)},
        )
        artist_record(db, artist_id)
        chosen = [m.strip().lower() for m in modules if m.strip().lower() in ALL_MODULE_KEYS]
        row = db.get(WebsiteModules, artist_id) or WebsiteModules(artist_id=artist_id)
        row.enabled_modules = ",".join(dict.fromkeys(chosen))
        db.add(row)
        db.commit()
        return RedirectResponse(f"/agency/artists/{artist_id}/website/module?" + urlencode({"notice": "Website-Module gespeichert."}), status_code=303)

    @app.get("/agency/artists/{artist_id}/website/fotos")
    def manage_photos(artist_id: int, album: str = "", notice: str = "", db=Depends(get_db), user=Depends(website_manager)):
        artist_record(db, artist_id)
        enabled_set = set(active_modules(db, artist_id))
        warn = ""
        if "fotos" not in enabled_set:
            warn = (f'<div style="padding:12px 14px;border:1px solid #fcd34d;background:#fffbeb;border-radius:10px;margin-bottom:16px">'
                    f'<strong>Hinweis:</strong> Das Modul <em>Fotos / Galerie</em> ist aktuell deaktiviert. '
                    f'<a href="/agency/artists/{artist_id}/website/module">Jetzt unter Module aktivieren →</a></div>')
        albums = (db.query(ArtistPhotoAlbum).filter_by(artist_id=artist_id)
                  .order_by(ArtistPhotoAlbum.position, ArtistPhotoAlbum.id.desc()).all())
        photos_by_album = {}
        for p in (db.query(ArtistPhoto).filter_by(artist_id=artist_id)
                  .order_by(ArtistPhoto.position, ArtistPhoto.id.desc()).all()):
            photos_by_album.setdefault(p.album_id, []).append(p)

        selected_album = None
        if album.strip().isdigit():
            aid = int(album.strip())
            selected_album = next((a for a in albums if a.id == aid), None)

        # Stufe 2: Geöffnetes Album mit AJAX-Mehrfach-Upload-Popup
        if selected_album is not None:
            a_photos = photos_by_album.get(selected_album.id, [])
            status_chip = '<span style="background:#dcfce7;color:#166534;padding:2px 8px;border-radius:999px;font-size:12px;font-weight:700">Öffentlich</span>' if selected_album.published else '<span style="background:#f1f5f9;color:#64748b;padding:2px 8px;border-radius:999px;font-size:12px;font-weight:700">Entwurf</span>'
            rm_cov_chk = '<label class="check"><input type="checkbox" name="remove_cover" value="true"> Festgelegtes Vorschaubild entfernen (zufälliges Foto verwenden)</label>' if selected_album.cover_filename else ""
            pub_checked = " checked" if selected_album.published else ""
            thumbs = []
            for p in a_photos:
                thumbs.append(
                    '<div style="border:1px solid #e2e8f0;border-radius:10px;overflow:hidden;background:#fff;display:flex;flex-direction:column">'
                    f'<img src="/agency/artists/{artist_id}/website/fotos/bild/{p.id}" alt="{e(p.caption or selected_album.title)}" style="width:100%;aspect-ratio:4/3;object-fit:cover;display:block">'
                    f'<form method="post" action="/agency/artists/{artist_id}/website/fotos/photos/{p.id}/caption" style="padding:8px;display:grid;gap:6px">'
                    f'<input name="caption" maxlength="250" value="{e(p.caption)}" placeholder="Bildunterschrift …" style="font-size:12.5px;padding:5px 7px">'
                    '<div style="display:flex;gap:6px"><button type="submit" style="font-size:12px;padding:4px 8px">Speichern</button>'
                    f'<button type="submit" formaction="/agency/artists/{artist_id}/website/fotos/photos/{p.id}/delete" style="font-size:12px;padding:4px 8px;background:#dc2626">Löschen</button></div>'
                    '</form></div>'
                )
            empty_photos_msg = '<p style="color:#64748b;padding:20px;border:1px dashed #cbd5e1;border-radius:12px;text-align:center">Noch keine Bilder in diesem Album. Klicke oben auf <strong>„＋ Mehrere Bilder hinzufügen“</strong>.</p>'
            grid_html = f'<div style="display:grid;grid-template-columns:repeat(auto-fill,minmax(185px,1fr));gap:12px;margin-top:16px">{"".join(thumbs)}</div>' if thumbs else empty_photos_msg
            body = (
                warn
                + f'<div style="display:flex;justify-content:space-between;align-items:center;gap:10px;flex-wrap:wrap;margin-bottom:14px">'
                f'<div style="display:flex;gap:8px;align-items:center;flex-wrap:wrap">'
                f'<a class="btn" href="/agency/artists/{artist_id}/website/fotos">← Zurück zu den Alben</a>'
                f'<button type="button" id="open-photo-upload-modal" style="background:#1d4ed8;color:#fff;font-weight:700">＋ Mehrere Bilder hinzufügen</button></div>'
                f'<form method="post" action="/agency/artists/{artist_id}/website/fotos/albums/{selected_album.id}/delete" style="margin:0" onsubmit="return confirm(\'Album inklusive aller Bilder löschen?\');">'
                '<button type="submit" style="margin:0;background:#dc2626">🗑️ Album löschen</button></form></div>'
                f'<div style="padding:16px;border:1px solid #dbe3ec;border-radius:12px;background:#fff;margin-bottom:16px">'
                f'<h2 style="margin:0 0 4px">{e(selected_album.title)} {status_chip}</h2>'
                f'<small style="color:#64748b">{len(a_photos)} Bild(er){(" · " + e(selected_album.description)) if selected_album.description else ""}</small>'
                '<details style="margin-top:10px"><summary style="cursor:pointer;font-weight:700">✏️ Album &amp; Vorschaubild bearbeiten</summary>'
                f'<form method="post" action="/agency/artists/{artist_id}/website/fotos/albums/{selected_album.id}" enctype="multipart/form-data" style="display:grid;gap:8px;max-width:560px;margin-top:10px">'
                f'<label>Titel<input name="title" maxlength="160" required value="{e(selected_album.title)}"></label>'
                f'<label>Beschreibung<textarea name="description" rows="2" maxlength="2000">{e(selected_album.description)}</textarea></label>'
                '<label>Neues Album-Vorschaubild hochladen (optional)<input type="file" name="cover" accept="image/*"></label>'
                f'{rm_cov_chk}'
                f'<label class="check"><input type="checkbox" name="published" value="true"{pub_checked}> Auf der Website veröffentlichen</label>'
                '<div><button type="submit">Änderungen speichern</button></div></form></details></div>'
                + grid_html
                + f'''<dialog id="photo-upload-dialog" style="width:min(680px,95vw);border:0;border-radius:14px;padding:22px;box-shadow:0 20px 60px #0f172a66">
                  <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:12px">
                    <h2 style="margin:0">📷 Mehrere Bilder hochladen · {e(selected_album.title)}</h2>
                    <button type="button" id="close-photo-upload-modal" style="margin:0;padding:4px 10px">✕</button>
                  </div>
                  <div id="photo-dropzone" style="border:2px dashed #94a3b8;border-radius:12px;padding:20px;text-align:center;background:#f8fafc;cursor:pointer;margin-bottom:12px">
                    <strong>Bilder hierher ziehen oder klicken (mehrere auswählbar)</strong><br>
                    <small style="color:#64748b">JPG, PNG, WebP oder GIF · bis zu 30 Bilder pro Upload</small>
                    <input type="file" id="photo-ajax-files" accept="image/*" multiple style="display:none">
                  </div>
                  <label style="display:block;margin-bottom:10px">Gemeinsame Bildunterschrift (optional)<input id="photo-ajax-caption" maxlength="250" placeholder="Optional für alle gewählten Bilder"></label>
                  <div id="photo-ajax-preview" style="display:grid;grid-template-columns:repeat(auto-fill,minmax(92px,1fr));gap:8px;max-height:220px;overflow:auto;margin-bottom:12px"></div>
                  <progress id="photo-ajax-progress" value="0" max="100" hidden style="width:100%;height:14px;margin-bottom:8px"></progress>
                  <p id="photo-ajax-status" style="margin:0 0 12px;font-weight:600;color:#1e3a8a"></p>
                  <div style="display:flex;gap:8px;justify-content:flex-end">
                    <button type="button" id="cancel-photo-upload-modal" style="background:#64748b">Abbrechen</button>
                    <button type="button" id="start-photo-upload-btn" style="background:#15803d;color:#fff" disabled>⬆ Hochladen</button>
                  </div>
                </dialog>
                <script>(function(){{
                  const dlg=document.getElementById('photo-upload-dialog'),openBtn=document.getElementById('open-photo-upload-modal'),
                        closeBtn=document.getElementById('close-photo-upload-modal'),cancelBtn=document.getElementById('cancel-photo-upload-modal'),
                        dz=document.getElementById('photo-dropzone'),inp=document.getElementById('photo-ajax-files'),
                        capEl=document.getElementById('photo-ajax-caption'),prev=document.getElementById('photo-ajax-preview'),
                        prog=document.getElementById('photo-ajax-progress'),st=document.getElementById('photo-ajax-status'),
                        goBtn=document.getElementById('start-photo-upload-btn');
                  if(!dlg||!openBtn)return;
                  let queue=[];
                  function renderQ(){{
                    prev.innerHTML='';
                    queue.forEach((f,idx)=>{{
                      const box=document.createElement('div');
                      box.style.cssText='position:relative;border:1px solid #cbd5e1;border-radius:8px;overflow:hidden;background:#fff';
                      const img=document.createElement('img');
                      img.src=URL.createObjectURL(f);img.style.cssText='width:100%;aspect-ratio:1;object-fit:cover;display:block';
                      const rm=document.createElement('button');
                      rm.type='button';rm.textContent='✕';rm.style.cssText='position:absolute;top:2px;right:2px;padding:1px 5px;font-size:11px;background:#dc2626;color:#fff;margin:0';
                      rm.onclick=()=>{{queue.splice(idx,1);renderQ();}};
                      box.append(img,rm);prev.append(box);
                    }});
                    goBtn.disabled=!queue.length;
                    goBtn.textContent=queue.length?'⬆ '+queue.length+' Bild(er) hochladen':'⬆ Hochladen';
                  }}
                  function addFiles(list){{for(const f of list){{if(queue.length<30)queue.push(f);}}renderQ();}}
                  openBtn.onclick=()=>{{queue=[];renderQ();st.textContent='';prog.hidden=true;dlg.showModal();}};
                  closeBtn.onclick=cancelBtn.onclick=()=>dlg.close();
                  dz.onclick=()=>inp.click();
                  inp.onchange=()=>{{if(inp.files.length)addFiles(inp.files);inp.value='';}};
                  dz.ondragover=ev=>{{ev.preventDefault();dz.style.borderColor='#1d4ed8';}};
                  dz.ondragleave=()=>{{dz.style.borderColor='#94a3b8';}};
                  dz.ondrop=ev=>{{ev.preventDefault();dz.style.borderColor='#94a3b8';if(ev.dataTransfer?.files?.length)addFiles(ev.dataTransfer.files);}};
                  goBtn.onclick=()=>{{
                    if(!queue.length)return;
                    goBtn.disabled=true;prog.hidden=false;prog.value=0;st.textContent='Wird hochgeladen …';
                    const fd=new FormData();
                    queue.forEach(f=>fd.append('files',f));
                    fd.append('caption',capEl.value.trim());
                    const xhr=new XMLHttpRequest();
                    xhr.open('POST','/agency/artists/{artist_id}/website/fotos/albums/{selected_album.id}/upload',true);
                    xhr.setRequestHeader('Accept','application/json');
                    xhr.withCredentials=true;
                    xhr.upload.onprogress=ev=>{{if(ev.lengthComputable){{const p=Math.round((ev.loaded/ev.total)*100);prog.value=p;st.textContent='Upload '+p+'% …';}}}};
                    xhr.onload=()=>{{
                      let d={{}};try{{d=JSON.parse(xhr.responseText||'{{}}');}}catch{{}}
                      if(xhr.status>=200&&xhr.status<300){{st.textContent='✅ '+(d.message||'Bilder hochgeladen!');setTimeout(()=>window.location.reload(),350);}}
                      else{{st.textContent='⚠️ '+(d.detail||'Upload fehlgeschlagen.');goBtn.disabled=false;}}
                    }};
                    xhr.onerror=()=>{{st.textContent='⚠️ Netzwerkfehler beim Upload.';goBtn.disabled=false;}};
                    xhr.send(fd);
                  }};
                }})();</script>'''
            )
            return workspace(db, user, artist_id, "fotos", f"Foto-Album · {selected_album.title}", body, notice)

        # Stufe 1: Klickbare Foto-Alben-Übersicht
        create_form = (
            '<details style="padding:14px 16px;border:1px solid #dbe3ec;border-radius:12px;background:#f8fafc;margin-bottom:20px">'
            '<summary style="cursor:pointer;font-weight:700;font-size:15px">＋ Neues Foto-Album anlegen</summary>'
            f'<form method="post" action="/agency/artists/{artist_id}/website/fotos/albums" enctype="multipart/form-data" style="display:grid;gap:10px;max-width:620px;margin-top:12px">'
            '<label>Album-Titel<input name="title" maxlength="160" required placeholder="z. B. Konzert Berlin 2026"></label>'
            '<label>Beschreibung (optional)<textarea name="description" rows="2" maxlength="2000" placeholder="Kurze Beschreibung zum Album"></textarea></label>'
            '<label>Album-Vorschaubild (optional – ohne Bild wird zufällig ein Foto gewählt)<input type="file" name="cover" accept="image/*"></label>'
            '<label class="check"><input type="checkbox" name="published" value="true" checked> Auf der Website veröffentlichen</label>'
            '<div><button type="submit">＋ Album anlegen</button></div></form></details>'
        )
        album_cards = []
        for alb in albums:
            a_photos = photos_by_album.get(alb.id, [])
            status_chip = '<span style="background:#dcfce7;color:#166534;padding:2px 8px;border-radius:999px;font-size:11.5px;font-weight:700">Öffentlich</span>' if alb.published else '<span style="background:#f1f5f9;color:#64748b;padding:2px 8px;border-radius:999px;font-size:11.5px;font-weight:700">Entwurf</span>'
            if alb.cover_filename:
                thumb = f'<img src="/agency/artists/{artist_id}/website/fotos/albums/{alb.id}/cover" alt="" style="width:100%;aspect-ratio:16/10;object-fit:cover;display:block">'
            elif a_photos:
                thumb = f'<img src="/agency/artists/{artist_id}/website/fotos/bild/{a_photos[0].id}" alt="" style="width:100%;aspect-ratio:16/10;object-fit:cover;display:block">'
            else:
                thumb = '<div style="width:100%;aspect-ratio:16/10;background:#e2e8f0;display:grid;place-items:center;font-size:34px;color:#64748b">📷</div>'
            album_cards.append(
                '<div style="border:1px solid #cbd5e1;border-radius:12px;overflow:hidden;background:#fff;display:flex;flex-direction:column">'
                f'<a href="/agency/artists/{artist_id}/website/fotos?album={alb.id}" style="text-decoration:none;color:inherit;display:block">'
                f'{thumb}'
                f'<div style="padding:12px"><div style="display:flex;justify-content:space-between;align-items:center;gap:6px"><strong>{e(alb.title)}</strong> {status_chip}</div>'
                f'<small style="color:#64748b;display:block;margin-top:4px">{len(a_photos)} Bild(er) · Klicken zum Öffnen &amp; Hinzufügen →</small></div></a>'
                f'<div style="padding:0 12px 12px;display:flex;gap:6px;margin-top:auto">'
                f'<a class="btn" style="flex:1;text-align:center;padding:6px 10px;font-size:13px" href="/agency/artists/{artist_id}/website/fotos?album={alb.id}">📂 Öffnen</a>'
                f'<form method="post" action="/agency/artists/{artist_id}/website/fotos/albums/{alb.id}/delete" style="margin:0" onsubmit="return confirm(\'Album inklusive aller Bilder löschen?\');">'
                '<button type="submit" style="margin:0;padding:6px 10px;font-size:13px;background:#dc2626">🗑️</button></form></div></div>'
            )
        empty_albums = '<p style="color:#64748b">Noch keine Foto-Alben angelegt. Klicke oben auf <strong>„＋ Neues Foto-Album anlegen“</strong>.</p>'
        grid = f'<div style="display:grid;grid-template-columns:repeat(auto-fill,minmax(240px,1fr));gap:14px">{"".join(album_cards)}</div>' if album_cards else empty_albums
        return workspace(db, user, artist_id, "fotos", "Fotos / Galerie", warn + create_form + grid, notice)

    @app.get("/agency/artists/{artist_id}/website/fotos/albums/{album_id}/cover")
    def admin_album_cover(artist_id: int, album_id: int, db=Depends(get_db), user=Depends(website_manager)):
        album = db.get(ArtistPhotoAlbum, album_id)
        if not album or album.artist_id != artist_id or not album.cover_filename:
            raise HTTPException(404)
        path = artist_photos_dir() / album.cover_filename
        if not path.is_file():
            raise HTTPException(404)
        return FileResponse(path, media_type="image/webp", headers={"Cache-Control": "private, max-age=300", "X-Content-Type-Options": "nosniff"})

    @app.get("/agency/artists/{artist_id}/website/fotos/bild/{photo_id}")
    def admin_gallery_photo(artist_id: int, photo_id: int, db=Depends(get_db), user=Depends(website_manager)):
        photo = db.get(ArtistPhoto, photo_id)
        if not photo or photo.artist_id != artist_id:
            raise HTTPException(404)
        path = artist_photos_dir() / photo.filename
        if not path.is_file():
            raise HTTPException(404)
        return FileResponse(path, media_type="image/webp", headers={"Cache-Control": "private, max-age=300", "X-Content-Type-Options": "nosniff"})

    @app.post("/agency/artists/{artist_id}/website/fotos/albums")
    async def create_photo_album(artist_id: int, title: str = Form(..., max_length=160), description: str = Form("", max_length=2000),
                                 published: bool = Form(False), cover: UploadFile | None = File(None),
                                 db=Depends(get_db), user=Depends(website_manager)):
        artist_record(db, artist_id)
        title = title.strip()
        if not title:
            raise HTTPException(422, "Bitte einen Album-Titel eingeben.")
        cover_fn = ""
        if cover and cover.filename:
            raw = await cover.read()
            if raw:
                try:
                    webp = prepare_gallery_photo(raw)
                except ValueError as err:
                    return RedirectResponse(f"/agency/artists/{artist_id}/website/fotos?" + urlencode({"notice": str(err)}), status_code=303)
                cover_fn = f"albumcov_{artist_id}_{secrets.token_hex(10)}.webp"
                (artist_photos_dir() / cover_fn).write_bytes(webp)
        album = ArtistPhotoAlbum(
            artist_id=artist_id, title=title, description=description.strip(),
            cover_filename=cover_fn, published=published,
            created_at=datetime.utcnow().isoformat(timespec="seconds"),
        )
        db.add(album)
        db.commit()
        return RedirectResponse(f"/agency/artists/{artist_id}/website/fotos?" + urlencode({"notice": "Foto-Album angelegt."}), status_code=303)

    @app.post("/agency/artists/{artist_id}/website/fotos/albums/{album_id}")
    async def update_photo_album(artist_id: int, album_id: int, title: str = Form(..., max_length=160),
                                 description: str = Form("", max_length=2000), published: bool = Form(False),
                                 remove_cover: bool = Form(False), cover: UploadFile | None = File(None),
                                 db=Depends(get_db), user=Depends(website_manager)):
        album = db.get(ArtistPhotoAlbum, album_id)
        if not album or album.artist_id != artist_id:
            raise HTTPException(404)
        title = title.strip()
        if not title:
            raise HTTPException(422, "Bitte einen Album-Titel eingeben.")
        album.title, album.description, album.published = title, description.strip(), published
        pdir = artist_photos_dir()
        if remove_cover and album.cover_filename:
            try:
                (pdir / album.cover_filename).unlink(missing_ok=True)
            except OSError:
                pass
            album.cover_filename = ""
        elif cover and cover.filename:
            raw = await cover.read()
            if raw:
                try:
                    webp = prepare_gallery_photo(raw)
                except ValueError as err:
                    return RedirectResponse(f"/agency/artists/{artist_id}/website/fotos?" + urlencode({"notice": str(err)}), status_code=303)
                old_fn = album.cover_filename
                new_fn = f"albumcov_{artist_id}_{secrets.token_hex(10)}.webp"
                (pdir / new_fn).write_bytes(webp)
                album.cover_filename = new_fn
                if old_fn:
                    try:
                        (pdir / old_fn).unlink(missing_ok=True)
                    except OSError:
                        pass
        db.commit()
        return RedirectResponse(f"/agency/artists/{artist_id}/website/fotos?" + urlencode({"notice": "Album gespeichert."}), status_code=303)

    @app.post("/agency/artists/{artist_id}/website/fotos/albums/{album_id}/delete")
    def delete_photo_album(artist_id: int, album_id: int, db=Depends(get_db), user=Depends(website_manager)):
        album = db.get(ArtistPhotoAlbum, album_id)
        if not album or album.artist_id != artist_id:
            raise HTTPException(404)
        photos = db.query(ArtistPhoto).filter_by(album_id=album.id, artist_id=artist_id).all()
        filenames = [p.filename for p in photos]
        db.delete(album)
        db.commit()
        pdir = artist_photos_dir()
        for fn in filenames:
            try:
                (pdir / fn).unlink(missing_ok=True)
            except OSError:
                pass
        return RedirectResponse(f"/agency/artists/{artist_id}/website/fotos?" + urlencode({"notice": "Album gelöscht."}), status_code=303)

    @app.post("/agency/artists/{artist_id}/website/fotos/albums/{album_id}/upload")
    async def upload_album_photos(artist_id: int, album_id: int, request: Request, files: list[UploadFile] = File(...),
                                  caption: str = Form("", max_length=250), db=Depends(get_db), user=Depends(website_manager)):
        album = db.get(ArtistPhotoAlbum, album_id)
        if not album or album.artist_id != artist_id:
            raise HTTPException(404)
        pdir = artist_photos_dir()
        uploaded = 0
        errors = []
        for up in files[:30]:
            if not up or not up.filename:
                continue
            raw = await up.read()
            try:
                webp_bytes = prepare_gallery_photo(raw)
            except ValueError as err:
                errors.append(f"{up.filename}: {err}")
                continue
            fname = f"{artist_id}_{album.id}_{secrets.token_hex(12)}.webp"
            (pdir / fname).write_bytes(webp_bytes)
            db.add(ArtistPhoto(
                album_id=album.id, artist_id=artist_id, filename=fname,
                caption=caption.strip(), created_at=datetime.utcnow().isoformat(timespec="seconds"),
            ))
            uploaded += 1
        db.commit()
        msg = f"{uploaded} Bild(er) hochgeladen." + (f" Fehler: {'; '.join(errors[:3])}" if errors else "")
        if "application/json" in (request.headers.get("accept") or ""):
            return JSONResponse({"ok": True, "uploaded": uploaded, "message": msg}, status_code=201)
        return RedirectResponse(f"/agency/artists/{artist_id}/website/fotos?album={album_id}&" + urlencode({"notice": msg}), status_code=303)

    @app.post("/agency/artists/{artist_id}/website/fotos/photos/{photo_id}/caption")
    def update_photo_caption(artist_id: int, photo_id: int, caption: str = Form("", max_length=250),
                             db=Depends(get_db), user=Depends(website_manager)):
        photo = db.get(ArtistPhoto, photo_id)
        if not photo or photo.artist_id != artist_id:
            raise HTTPException(404)
        aid = photo.album_id
        photo.caption = caption.strip()
        db.commit()
        return RedirectResponse(f"/agency/artists/{artist_id}/website/fotos?album={aid}&" + urlencode({"notice": "Bildunterschrift gespeichert."}), status_code=303)

    @app.post("/agency/artists/{artist_id}/website/fotos/photos/{photo_id}/delete")
    def delete_gallery_photo(artist_id: int, photo_id: int, db=Depends(get_db), user=Depends(website_manager)):
        photo = db.get(ArtistPhoto, photo_id)
        if not photo or photo.artist_id != artist_id:
            raise HTTPException(404)
        aid = photo.album_id
        fname = photo.filename
        db.delete(photo)
        db.commit()
        try:
            (artist_photos_dir() / fname).unlink(missing_ok=True)
        except OSError:
            pass
        return RedirectResponse(f"/agency/artists/{artist_id}/website/fotos?album={aid}&" + urlencode({"notice": "Bild gelöscht."}), status_code=303)

    @app.get("/agency/artists/{artist_id}/website/menue")
    def manage_menu(artist_id: int, notice: str = "", db=Depends(get_db), user=Depends(website_manager)):
        order = menu_order(db, artist_id, include_disabled=True)
        enabled_set = set(active_modules(db, artist_id))
        rows = []
        for key in order:
            label = MENU_PAGES[key]
            state = "" if key in enabled_set else ' <small style="color:#94a3b8">(Modul aus)</small>'
            rows.append(
                f'<li draggable="true" data-menu-key="{key}"><span aria-hidden="true" class="menu-grip">⠿</span>'
                f'<span class="menu-label">{label}{state}</span>'
                f'<button type="button" data-menu-move="up" aria-label="{label} nach oben">↑</button>'
                f'<button type="button" data-menu-move="down" aria-label="{label} nach unten">↓</button></li>'
            )
        body = (
            f'<p>Ziehe die Menüpunkte in die gewünschte Reihenfolge und speichere sie. Module kannst du unter <a href="/agency/artists/{artist_id}/website/module">Module</a> ein- oder ausschalten.</p>'
            + get_menu_editor_toolbar_html(artist_id)
            + f'<form method="post" action="/agency/artists/{artist_id}/website/menue" data-menu-editor>'
            f'<input type="hidden" name="order" value="{",".join(order)}">'
            '<div class="sal-menu-dual-grid">'
            '<div><h3 style="margin:0 0 8px">🧭 Hauptmenü</h3>'
            f'<ol aria-label="Reihenfolge der Menüpunkte" data-menu-list>{"".join(rows)}</ol></div>'
            '<div class="sal-footer-drop-box" id="sal-footer-drop-box">'
            '<h3 style="margin:0 0 4px">⚓ Footer-Menü</h3>'
            '<small style="color:#64748b;display:block">Menüpunkte aus dem Hauptmenü hierher ziehen, um sie unten im Footer anzuzeigen.</small>'
            '<ul class="sal-footer-drop-list" id="sal-footer-menu-list" aria-label="Footer-Menüpunkte"></ul></div>'
            '</div>'
            '<span data-menu-status role="status" class="menu-status"></span><button style="margin-top:14px">Reihenfolge speichern</button></form>'
            '<script src="/artist-website/ui.js" defer></script>'
            + get_menu_editor_modal_html()
        )
        return workspace(db, user, artist_id, "menu", "Menü verwalten", body, notice)

    @app.post("/agency/artists/{artist_id}/website/menue")
    def save_menu(artist_id: int, order: str = Form(..., max_length=128), db=Depends(get_db),
                  user=Depends(website_manager)):
        allowed_set = set(MENU_PAGES) - {"impressum"}
        keys = [k for k in order.split(",") if k in allowed_set]
        if len(keys) != len(allowed_set) or set(keys) != allowed_set:
            raise HTTPException(422, "Jeder Menüpunkt muss genau einmal vorkommen.")
        artist = db.query(Artist).filter_by(id=artist_id).with_for_update().first()
        if artist is None:
            raise HTTPException(404)
        settings = db.get(WebsiteMenu, artist_id) or WebsiteMenu(artist_id=artist_id)
        settings.page_order = ",".join(keys)
        db.add(settings)
        notice = "Menüreihenfolge gespeichert."
        try:
            db.commit()
        except IntegrityError:
            db.rollback()
            notice = "Die Menüreihenfolge konnte nicht gespeichert werden. Bitte erneut versuchen."
        action = f"/agency/artists/{artist_id}/website/menue"
        return RedirectResponse(action + "?" + urlencode({"notice": notice}), status_code=303)

    def _sal_video_lookup(artist_id: int, video_id: str) -> dict | None:
        secret = os.environ.get("SAL_VIDEO_SSO_SECRET") or os.environ.get("SECRET_SALT") or ""
        if not secret or not SAL_VIDEO_ID_RE.fullmatch(video_id):
            return None
        token = jwt.encode(
            {"iss": "sal-agency", "aud": "sal-videos-artist-content", "artist_id": artist_id, "exp": int(time.time()) + 45},
            secret, algorithm="HS256",
        )
        qs = urlencode({"video_id": video_id, "artist_id": artist_id})
        req = OutboundRequest(f"http://sal-videos:8000/internal/agency/videos/search?{qs}",
                              headers={"Authorization": "Bearer " + token, "Accept": "application/json"})
        try:
            with build_opener().open(req, timeout=6) as resp:
                data = json.loads(resp.read(512 * 1024))
                vids = data.get("videos") or []
                return vids[0] if vids else None
        except Exception:
            return None

    def _videos_manager_section(db, artist_id: int, active_cat: str = "") -> str:
        categories = (db.query(ArtistVideoCategory).filter_by(artist_id=artist_id)
                      .order_by(ArtistVideoCategory.position, ArtistVideoCategory.name, ArtistVideoCategory.id).all())
        items = (db.query(ArtistWebsiteVideo).filter_by(artist_id=artist_id)
                 .order_by(ArtistWebsiteVideo.position, ArtistWebsiteVideo.id.desc()).all())
        vids_by_cat: dict[int | None, list] = {}
        for it in items:
            vids_by_cat.setdefault(it.category_id, []).append(it)
        cat_opts = '<option value="">Ohne Kategorie</option>' + "".join(
            f'<option value="{c.id}">{e(c.name)}</option>' for c in categories
        )

        # Stufe 2: Geöffnete Video-Kategorie (?cat=<id> oder ?cat=0 für Ohne Kategorie)
        selected_cat_obj = None
        open_uncategorized = active_cat.strip() == "0"
        if active_cat.strip().isdigit() and int(active_cat.strip()) > 0:
            cid = int(active_cat.strip())
            selected_cat_obj = next((c for c in categories if c.id == cid), None)

        if selected_cat_obj is not None or open_uncategorized:
            target_cid = selected_cat_obj.id if selected_cat_obj is not None else None
            cat_title = selected_cat_obj.name if selected_cat_obj is not None else "Ohne Kategorie"
            cat_items = vids_by_cat.get(target_cid, [])
            video_rows = []
            for item in cat_items:
                row_cat_opts = '<option value="">Ohne Kategorie</option>' + "".join(
                    f'<option value="{c.id}"{" selected" if item.category_id == c.id else ""}>{e(c.name)}</option>' for c in categories
                )
                badge = {"sal_video": "SAL Video", "youtube": "YouTube", "vimeo": "Vimeo", "direct": "Video"}.get(item.source_type, "Video")
                thumb_html = (
                    f'<img src="/agency/artists/{artist_id}/platform-content/video/thumb/{e(item.sal_video_id)}" alt="" style="width:96px;height:54px;object-fit:cover;border-radius:6px;background:#0f172a">'
                    if item.source_type == "sal_video" and item.sal_video_id
                    else '<div style="width:96px;height:54px;border-radius:6px;background:#1e293b;color:#fff;display:grid;place-items:center;font-size:18px">🎬</div>'
                )
                video_rows.append(
                    '<div style="display:grid;grid-template-columns:96px minmax(0,1fr) auto;gap:12px;align-items:center;padding:12px;border:1px solid #e2e8f0;border-radius:10px;background:#fff">'
                    f'{thumb_html}'
                    f'<form method="post" action="/agency/artists/{artist_id}/website/videos/items/{item.id}" style="display:flex;gap:8px;flex-wrap:wrap;align-items:center;margin:0">'
                    f'<input name="title" maxlength="180" value="{e(item.title)}" style="flex:2;min-width:180px;margin:0" placeholder="Videotitel">'
                    f'<select name="category_id" style="flex:1;min-width:140px;margin:0">{row_cat_opts}</select>'
                    f'<span style="font-size:12px;background:#e0e7ff;color:#3730a3;padding:2px 8px;border-radius:999px;font-weight:700">{badge}</span>'
                    '<button type="submit" style="margin:0;padding:6px 10px">Speichern</button></form>'
                    f'<form method="post" action="/agency/artists/{artist_id}/website/videos/items/{item.id}/delete" style="margin:0">'
                    '<button type="submit" style="margin:0;padding:6px 10px;background:#dc2626">Entfernen</button></form></div>'
                )
            empty_vids = '<p style="color:#64748b;padding:20px;border:1px dashed #cbd5e1;border-radius:12px;text-align:center">Noch keine Videos in dieser Kategorie. Klicke oben auf <strong>„＋ Videos hinzufügen (SAL Videos)“</strong>.</p>'
            edit_cat_box = ""
            del_cat_btn = ""
            if selected_cat_obj is not None:
                rm_c_cov = '<label class="check" style="margin:0"><input type="checkbox" name="remove_cover" value="true"> Festgelegtes Vorschaubild entfernen</label>' if selected_cat_obj.cover_filename else ""
                edit_cat_box = (
                    '<details style="margin-top:10px"><summary style="cursor:pointer;font-weight:700">✏️ Kategorie &amp; Vorschaubild bearbeiten</summary>'
                    f'<form method="post" action="/agency/artists/{artist_id}/website/videos/categories/{selected_cat_obj.id}" enctype="multipart/form-data" style="display:grid;gap:8px;max-width:520px;margin-top:8px">'
                    f'<label style="margin:0">Name<input name="name" maxlength="100" required value="{e(selected_cat_obj.name)}"></label>'
                    '<label style="margin:0">Neues Vorschaubild (optional)<input type="file" name="cover" accept="image/*"></label>'
                    f'{rm_c_cov}'
                    '<div><button type="submit" style="padding:5px 10px;font-size:12.5px">Speichern</button></div></form></details>'
                )
                del_cat_btn = (
                    f'<form method="post" action="/agency/artists/{artist_id}/website/videos/categories/{selected_cat_obj.id}/delete" style="margin:0" onsubmit="return confirm(\'Kategorie löschen? Videos bleiben erhalten.\');">'
                    '<button type="submit" style="margin:0;background:#dc2626">🗑️ Kategorie löschen</button></form>'
                )
            target_cid_str = str(target_cid) if target_cid is not None else ""
            return (
                '<div style="display:flex;justify-content:space-between;align-items:center;gap:10px;flex-wrap:wrap;margin-bottom:14px">'
                '<div style="display:flex;gap:8px;align-items:center;flex-wrap:wrap">'
                f'<a class="btn" href="/agency/artists/{artist_id}/website/seiten/videos">← Zurück zu den Kategorien</a>'
                '<button type="button" id="open-sal-vid-picker" style="background:#1d4ed8;color:#fff;font-weight:700">＋ Videos hinzufügen (SAL Videos)</button>'
                '</div>'
                f'{del_cat_btn}</div>'

                '<section style="padding:16px;border:1px solid #dbe3ec;border-radius:12px;background:#fff;margin-bottom:16px">'
                f'<h2 style="margin:0 0 4px">🎬 Kategorie: {e(cat_title)} ({len(cat_items)} Videos)</h2>'
                f'{edit_cat_box}'
                '<details style="margin-top:10px"><summary style="cursor:pointer;font-weight:700">🔗 Externes Video per Link hinzufügen (SAL Video / YouTube / Vimeo / MP4)</summary>'
                f'<form method="post" action="/agency/artists/{artist_id}/website/videos/items" style="display:grid;gap:8px;max-width:620px;margin-top:8px">'
                f'<input type="hidden" name="category_id" value="{target_cid_str}">'
                '<label>Video-Link oder SAL-Video-ID<input name="source_url" maxlength="2048" required placeholder="https://videos.sal-sys.de/watch/... oder YouTube-Link"></label>'
                '<label>Titel (optional)<input name="title" maxlength="180" placeholder="Automatisch oder eigener Titel"></label>'
                '<div><button type="submit">＋ Link hinzufügen</button></div></form></details></section>'

                f'<div style="display:grid;gap:10px;margin-bottom:22px">{"".join(video_rows) or empty_vids}</div>'

                f'''<dialog id="sal-vid-picker-dialog" style="width:min(920px,96vw);max-height:90vh;border:0;border-radius:14px;padding:20px;box-shadow:0 22px 65px #0f172a77">
                  <div style="display:flex;justify-content:space-between;align-items:center;gap:10px;margin-bottom:12px">
                    <h2 style="margin:0">📺 Videos aus SAL Videos auswählen · {e(cat_title)}</h2>
                    <button type="button" id="close-sal-vid-picker" style="margin:0;padding:4px 10px">✕</button>
                  </div>
                  <div style="display:flex;gap:8px;flex-wrap:wrap;align-items:center;margin-bottom:10px">
                    <input type="search" id="svp-q" placeholder="Video suchen …" style="flex:2;min-width:180px;margin:0">
                    <button type="button" id="svp-scope-channel" style="margin:0">📺 Mein Kanal</button>
                    <button type="button" id="svp-scope-all" style="margin:0;background:#475569">🔍 Alle SAL Videos</button>
                    <div style="display:flex;gap:4px;margin-left:auto">
                      <button type="button" id="svp-view-grid" style="margin:0;padding:6px 10px;font-size:13px">⊞ Grid</button>
                      <button type="button" id="svp-view-list" style="margin:0;padding:6px 10px;font-size:13px;background:#64748b">☰ Liste</button>
                    </div>
                  </div>
                  <div style="display:flex;justify-content:space-between;align-items:center;gap:8px;flex-wrap:wrap;margin-bottom:10px;font-size:13px">
                    <span id="svp-status" style="color:#475569">Klicke auf „Mein Kanal“ oder gib einen Suchbegriff ein …</span>
                    <div style="display:flex;gap:8px;align-items:center">
                      <button type="button" id="svp-select-all" style="margin:0;padding:4px 9px;font-size:12px;background:#475569">Alle auswählen</button>
                      <strong id="svp-count" style="color:#1d4ed8">0 ausgewählt</strong>
                    </div>
                  </div>
                  <div id="svp-results" style="max-height:50vh;overflow:auto;padding:4px"></div>
                  <div style="display:flex;justify-content:flex-end;gap:8px;margin-top:14px;border-top:1px solid #e2e8f0;padding-top:12px">
                    <button type="button" id="svp-cancel" style="margin:0;background:#64748b">Abbrechen</button>
                    <button type="button" id="svp-submit" style="margin:0;background:#15803d;color:#fff;font-weight:700" disabled>✓ Ausgewählte Videos hinzufügen</button>
                  </div>
                </dialog>
                <script>(function(){{
                  const dlg=document.getElementById('sal-vid-picker-dialog'),openBtn=document.getElementById('open-sal-vid-picker'),
                        closeBtn=document.getElementById('close-sal-vid-picker'),cancelBtn=document.getElementById('svp-cancel'),
                        qEl=document.getElementById('svp-q'),stEl=document.getElementById('svp-status'),
                        resEl=document.getElementById('svp-results'),cntEl=document.getElementById('svp-count'),
                        subBtn=document.getElementById('svp-submit'),gridBtn=document.getElementById('svp-view-grid'),
                        listBtn=document.getElementById('svp-view-list'),selAllBtn=document.getElementById('svp-select-all');
                  if(!dlg||!openBtn)return;
                  let viewMode='grid', loadedVideos=[], selected=new Map();
                  function syncCount(){{
                    cntEl.textContent=selected.size+' ausgewählt';
                    subBtn.disabled=selected.size===0;
                    subBtn.textContent=selected.size?'✓ '+selected.size+' Video(s) hinzufügen':'✓ Ausgewählte Videos hinzufügen';
                  }}
                  function renderList(){{
                    resEl.innerHTML='';
                    gridBtn.style.background=viewMode==='grid'?'#1d4ed8':'#64748b';
                    listBtn.style.background=viewMode==='list'?'#1d4ed8':'#64748b';
                    resEl.style.display='grid';
                    resEl.style.gap='10px';
                    resEl.style.gridTemplateColumns=viewMode==='grid'?'repeat(auto-fill,minmax(200px,1fr))':'1fr';
                    loadedVideos.forEach(v=>{{
                      const isSel=selected.has(v.id);
                      const card=document.createElement('label');
                      card.style.cssText=(viewMode==='grid'
                        ?'display:flex;flex-direction:column;gap:6px;padding:8px;'
                        :'display:grid;grid-template-columns:22px 110px minmax(0,1fr);align-items:center;gap:12px;padding:8px 10px;')
                        +'border:2px solid '+(isSel?'#1d4ed8':'#cbd5e1')+';border-radius:10px;background:'+(isSel?'#eff6ff':'#fff')+';cursor:pointer;margin:0';
                      const cb=document.createElement('input');
                      cb.type='checkbox';cb.checked=isSel;cb.style.cssText='width:18px;height:18px;margin:0';
                      cb.onchange=()=>{{
                        if(cb.checked)selected.set(v.id,v);else selected.delete(v.id);
                        card.style.borderColor=cb.checked?'#1d4ed8':'#cbd5e1';
                        card.style.background=cb.checked?'#eff6ff':'#fff';
                        syncCount();
                      }};
                      const img=document.createElement('img');
                      img.src='/agency/artists/{artist_id}/platform-content/video/thumb/'+v.id;
                      img.alt='';
                      img.style.cssText=viewMode==='grid'
                        ?'width:100%;aspect-ratio:16/9;object-fit:cover;border-radius:6px;background:#0f172a'
                        :'width:110px;height:62px;object-fit:cover;border-radius:6px;background:#0f172a';
                      const info=document.createElement('div');
                      info.style.minWidth='0';
                      const st=document.createElement('strong');
                      st.textContent=v.title;st.style.cssText='display:block;font-size:13.5px;line-height:1.3;overflow:hidden;text-overflow:ellipsis';
                      const meta=document.createElement('small');
                      meta.style.color='#64748b';
                      meta.textContent=(v.channel_title||'')+(v.created_at?' · '+v.created_at:'');
                      info.append(st,meta);
                      if(viewMode==='grid'){{
                        const top=document.createElement('div');top.style.cssText='display:flex;align-items:center;gap:6px';
                        top.append(cb,info);card.append(img,top);
                      }}else{{
                        card.append(cb,img,info);
                      }}
                      resEl.append(card);
                    }});
                  }}
                  async function fetchVideos(scope){{
                    stEl.textContent='Lade Videos aus SAL Videos …';
                    resEl.innerHTML='';
                    try{{
                      const url='/agency/artists/{artist_id}/platform-content/video/search?scope='+encodeURIComponent(scope)+'&q='+encodeURIComponent(qEl.value.trim());
                      const r=await fetch(url,{{credentials:'same-origin'}});
                      const d=await r.json();
                      if(!r.ok)throw new Error(d.detail||'Videos konnten nicht geladen werden.');
                      loadedVideos=d.videos||[];
                      stEl.textContent=loadedVideos.length?loadedVideos.length+' Video(s) gefunden — wähle ein oder mehrere aus:':'Keine öffentlichen Videos gefunden.';
                      renderList();
                    }}catch(err){{stEl.textContent='⚠️ '+(err.message||'Suche fehlgeschlagen.');}}
                  }}
                  openBtn.onclick=()=>{{selected.clear();syncCount();dlg.showModal();fetchVideos('channel');}};
                  closeBtn.onclick=cancelBtn.onclick=()=>dlg.close();
                  gridBtn.onclick=()=>{{viewMode='grid';renderList();}};
                  listBtn.onclick=()=>{{viewMode='list';renderList();}};
                  document.getElementById('svp-scope-channel').onclick=()=>fetchVideos('channel');
                  document.getElementById('svp-scope-all').onclick=()=>fetchVideos('all');
                  qEl.onkeydown=ev=>{{if(ev.key==='Enter'){{ev.preventDefault();fetchVideos('all');}}}};
                  selAllBtn.onclick=()=>{{
                    const allIn=loadedVideos.length&&loadedVideos.every(v=>selected.has(v.id));
                    loadedVideos.forEach(v=>{{if(allIn)selected.delete(v.id);else selected.set(v.id,v);}});
                    syncCount();renderList();
                  }};
                  subBtn.onclick=async()=>{{
                    if(!selected.size)return;
                    subBtn.disabled=true;subBtn.textContent='Wird hinzugefügt …';
                    try{{
                      const vids=Array.from(selected.values()).map(v=>({{sal_video_id:v.id,title:v.title}}));
                      const pr=await fetch('/agency/artists/{artist_id}/website/videos/items/batch',{{
                        method:'POST',credentials:'same-origin',
                        headers:{{'Content-Type':'application/json','Accept':'application/json'}},
                        body:JSON.stringify({{category_id:{target_cid if target_cid is not None else 'null'},videos:vids}})
                      }});
                      const pd=await pr.json().catch(()=>({{}}));
                      if(!pr.ok)throw new Error(pd.detail||'Hinzufügen fehlgeschlagen.');
                      stEl.textContent='✅ '+(pd.added||0)+' Video(s) hinzugefügt!';
                      setTimeout(()=>window.location.reload(),350);
                    }}catch(err){{stEl.textContent='⚠️ '+err.message;subBtn.disabled=false;syncCount();}}
                  }};
                }})();</script>'''
            )

        # Stufe 1: Klickbare Video-Kategorien-Übersicht
        cat_cards = []
        for c in categories:
            c_vids = vids_by_cat.get(c.id, [])
            if c.cover_filename:
                c_thumb = f'<img src="/agency/artists/{artist_id}/website/videos/categories/{c.id}/cover" alt="" style="width:100%;aspect-ratio:16/10;object-fit:cover;display:block">'
            elif c_vids and c_vids[0].sal_video_id:
                c_thumb = f'<img src="/agency/artists/{artist_id}/platform-content/video/thumb/{e(c_vids[0].sal_video_id)}" alt="" style="width:100%;aspect-ratio:16/10;object-fit:cover;display:block">'
            else:
                c_thumb = '<div style="width:100%;aspect-ratio:16/10;background:#1e293b;color:#fff;display:grid;place-items:center;font-size:32px">🎬</div>'
            cat_cards.append(
                '<div style="border:1px solid #cbd5e1;border-radius:12px;overflow:hidden;background:#fff;display:flex;flex-direction:column">'
                f'<a href="/agency/artists/{artist_id}/website/seiten/videos?cat={c.id}" style="text-decoration:none;color:inherit;display:block">'
                f'{c_thumb}<div style="padding:12px"><strong>{e(c.name)}</strong>'
                f'<small style="display:block;color:#64748b;margin-top:3px">{len(c_vids)} Video(s) · Klicken zum Öffnen &amp; Hinzufügen →</small></div></a>'
                f'<div style="padding:0 12px 12px;display:flex;gap:6px;margin-top:auto">'
                f'<a class="btn" style="flex:1;text-align:center;padding:6px 10px;font-size:13px" href="/agency/artists/{artist_id}/website/seiten/videos?cat={c.id}">📂 Öffnen</a>'
                f'<form method="post" action="/agency/artists/{artist_id}/website/videos/categories/{c.id}/delete" style="margin:0" onsubmit="return confirm(\'Kategorie löschen?\');">'
                '<button type="submit" style="margin:0;padding:6px 10px;font-size:13px;background:#dc2626">🗑️</button></form></div></div>'
            )
        uncat_vids = vids_by_cat.get(None, [])
        cat_cards.append(
            '<div style="border:1px dashed #94a3b8;border-radius:12px;overflow:hidden;background:#f8fafc;display:flex;flex-direction:column">'
            f'<a href="/agency/artists/{artist_id}/website/seiten/videos?cat=0" style="text-decoration:none;color:inherit;display:block">'
            '<div style="width:100%;aspect-ratio:16/10;background:#e2e8f0;color:#475569;display:grid;place-items:center;font-size:32px">📁</div>'
            f'<div style="padding:12px"><strong>Ohne Kategorie / Allgemein</strong>'
            f'<small style="display:block;color:#64748b;margin-top:3px">{len(uncat_vids)} Video(s) · Klicken zum Öffnen →</small></div></a>'
            f'<div style="padding:0 12px 12px;margin-top:auto"><a class="btn" style="display:block;text-align:center;padding:6px 10px;font-size:13px" href="/agency/artists/{artist_id}/website/seiten/videos?cat=0">📂 Öffnen</a></div></div>'
        )
        return (
            '<section style="padding:16px;border:1px solid #dbe3ec;border-radius:12px;background:#f8fafc;margin-bottom:18px">'
            '<h2 style="margin-top:0">Video-Kategorien</h2>'
            '<p style="color:#475569;margin-top:0">Klicke auf eine Kategorie, um sie zu öffnen und mehrere Videos aus SAL Videos (per AJAX-Popup mit Grid-/Listen-Ansicht) hinzuzufügen.</p>'
            f'<div style="display:grid;grid-template-columns:repeat(auto-fill,minmax(235px,1fr));gap:14px;margin-bottom:16px">{"".join(cat_cards)}</div>'
            '<details><summary style="cursor:pointer;font-weight:700">＋ Neue Video-Kategorie anlegen</summary>'
            f'<form method="post" action="/agency/artists/{artist_id}/website/videos/categories" enctype="multipart/form-data" style="display:flex;gap:10px;flex-wrap:wrap;align-items:end;margin-top:10px">'
            '<label style="margin:0;flex:1;min-width:190px">Neue Kategorie<input name="name" maxlength="100" required placeholder="z. B. Musikvideos, Live, Interviews"></label>'
            '<label style="margin:0;flex:1;min-width:210px">Vorschaubild (optional – sonst zufällig)<input type="file" name="cover" accept="image/*"></label>'
            '<button type="submit" style="margin:0">＋ Kategorie anlegen</button></form></details></section>'
        )

    @app.get("/agency/artists/{artist_id}/website/videos/categories/{cat_id}/cover")
    def admin_video_cat_cover(artist_id: int, cat_id: int, db=Depends(get_db), user=Depends(website_manager)):
        cat = db.get(ArtistVideoCategory, cat_id)
        if not cat or cat.artist_id != artist_id or not cat.cover_filename:
            raise HTTPException(404)
        path = artist_photos_dir() / cat.cover_filename
        if not path.is_file():
            raise HTTPException(404)
        return FileResponse(path, media_type="image/webp", headers={"Cache-Control": "private, max-age=300", "X-Content-Type-Options": "nosniff"})

    @app.post("/agency/artists/{artist_id}/website/videos/categories")
    async def create_video_category(artist_id: int, name: str = Form(..., max_length=100),
                                    cover: UploadFile | None = File(None),
                                    db=Depends(get_db), user=Depends(website_manager)):
        artist_record(db, artist_id)
        name = name.strip()
        if not name:
            raise HTTPException(422, "Bitte einen Kategorienamen eingeben.")
        cover_fn = ""
        if cover and cover.filename:
            raw = await cover.read()
            if raw:
                try:
                    webp = prepare_gallery_photo(raw)
                except ValueError as err:
                    return RedirectResponse(f"/agency/artists/{artist_id}/website/seiten/videos?" + urlencode({"notice": str(err)}), status_code=303)
                cover_fn = f"vidcat_{artist_id}_{secrets.token_hex(10)}.webp"
                (artist_photos_dir() / cover_fn).write_bytes(webp)
        db.add(ArtistVideoCategory(artist_id=artist_id, name=name, cover_filename=cover_fn))
        try:
            db.commit()
            msg = "Video-Kategorie angelegt."
        except IntegrityError:
            db.rollback()
            if cover_fn:
                try:
                    (artist_photos_dir() / cover_fn).unlink(missing_ok=True)
                except OSError:
                    pass
            msg = "Diese Kategorie existiert bereits."
        return RedirectResponse(f"/agency/artists/{artist_id}/website/seiten/videos?" + urlencode({"notice": msg}), status_code=303)

    @app.post("/agency/artists/{artist_id}/website/videos/categories/{cat_id}")
    async def update_video_category(artist_id: int, cat_id: int, name: str = Form(..., max_length=100),
                                    remove_cover: bool = Form(False), cover: UploadFile | None = File(None),
                                    db=Depends(get_db), user=Depends(website_manager)):
        cat = db.get(ArtistVideoCategory, cat_id)
        if not cat or cat.artist_id != artist_id:
            raise HTTPException(404)
        name = name.strip()
        if not name:
            raise HTTPException(422, "Bitte einen Kategorienamen eingeben.")
        cat.name = name
        pdir = artist_photos_dir()
        if remove_cover and cat.cover_filename:
            try:
                (pdir / cat.cover_filename).unlink(missing_ok=True)
            except OSError:
                pass
            cat.cover_filename = ""
        elif cover and cover.filename:
            raw = await cover.read()
            if raw:
                try:
                    webp = prepare_gallery_photo(raw)
                except ValueError as err:
                    return RedirectResponse(f"/agency/artists/{artist_id}/website/seiten/videos?" + urlencode({"notice": str(err)}), status_code=303)
                old_fn = cat.cover_filename
                new_fn = f"vidcat_{artist_id}_{secrets.token_hex(10)}.webp"
                (pdir / new_fn).write_bytes(webp)
                cat.cover_filename = new_fn
                if old_fn:
                    try:
                        (pdir / old_fn).unlink(missing_ok=True)
                    except OSError:
                        pass
        try:
            db.commit()
            msg = "Video-Kategorie gespeichert."
        except IntegrityError:
            db.rollback()
            msg = "Dieser Kategoriename existiert bereits."
        return RedirectResponse(f"/agency/artists/{artist_id}/website/seiten/videos?" + urlencode({"notice": msg}), status_code=303)

    @app.post("/agency/artists/{artist_id}/website/videos/categories/{cat_id}/delete")
    def delete_video_category(artist_id: int, cat_id: int, db=Depends(get_db), user=Depends(website_manager)):
        cat = db.get(ArtistVideoCategory, cat_id)
        if not cat or cat.artist_id != artist_id:
            raise HTTPException(404)
        cov = cat.cover_filename
        db.delete(cat)
        db.commit()
        if cov:
            try:
                (artist_photos_dir() / cov).unlink(missing_ok=True)
            except OSError:
                pass
        return RedirectResponse(f"/agency/artists/{artist_id}/website/seiten/videos?" + urlencode({"notice": "Video-Kategorie gelöscht."}), status_code=303)

    @app.post("/agency/artists/{artist_id}/website/videos/items/batch")
    async def add_website_videos_batch(artist_id: int, request: Request, db=Depends(get_db), user=Depends(website_manager)):
        artist_record(db, artist_id)
        try:
            payload = await request.json()
        except ValueError:
            raise HTTPException(400, "Ungültige JSON-Daten.")
        raw_vids = payload.get("videos") if isinstance(payload, dict) else None
        if not isinstance(raw_vids, list) or not raw_vids:
            raise HTTPException(422, "Bitte mindestens ein Video auswählen.")
        cat_val = payload.get("category_id")
        cat_int = None
        if isinstance(cat_val, int) and cat_val > 0:
            c = db.get(ArtistVideoCategory, cat_val)
            if c and c.artist_id == artist_id:
                cat_int = c.id
        existing = {
            row[0]
            for row in db.query(ArtistWebsiteVideo.sal_video_id)
            .filter_by(artist_id=artist_id, category_id=cat_int)
            .all()
            if row[0]
        }
        added = 0
        now_iso = datetime.utcnow().isoformat(timespec="seconds")
        for entry in raw_vids[:100]:
            if not isinstance(entry, dict):
                continue
            vid = str(entry.get("sal_video_id") or "").strip().lower()
            if not SAL_VIDEO_ID_RE.fullmatch(vid) or vid in existing:
                continue
            title = str(entry.get("title") or "").strip()[:180] or f"SAL Video {vid[:8]}"
            db.add(ArtistWebsiteVideo(
                artist_id=artist_id,
                category_id=cat_int,
                title=title,
                source_type="sal_video",
                source_url=f"/SALVideos/watch/{vid}",
                sal_video_id=vid,
                created_at=now_iso,
            ))
            existing.add(vid)
            added += 1
        db.commit()
        return JSONResponse({"ok": True, "added": added}, status_code=201)

    @app.post("/agency/artists/{artist_id}/website/videos/items")
    def add_website_video(artist_id: int, request: Request, source_url: str = Form(..., max_length=2048),
                          title: str = Form("", max_length=180), category_id: str = Form(""),
                          db=Depends(get_db), user=Depends(website_manager)):
        artist_record(db, artist_id)
        parsed = extract_video_source(source_url)
        if not parsed["source_type"]:
            msg = "Bitte einen gültigen SAL-Video-, YouTube-, Vimeo- oder MP4/WebM-Link eingeben."
            if "application/json" in request.headers.get("accept", ""):
                raise HTTPException(422, msg)
            return RedirectResponse(f"/agency/artists/{artist_id}/website/seiten/videos?" + urlencode({"notice": msg}), status_code=303)
        cat_obj = None
        if category_id.strip().isdigit():
            cand = db.get(ArtistVideoCategory, int(category_id.strip()))
            if cand and cand.artist_id == artist_id:
                cat_obj = cand
        clean_title = title.strip()
        if parsed["source_type"] == "sal_video" and not clean_title:
            meta = _sal_video_lookup(artist_id, parsed["sal_video_id"])
            if meta and meta.get("title"):
                clean_title = str(meta["title"])[:180]
        if not clean_title:
            clean_title = "Video"
        entry = ArtistWebsiteVideo(
            artist_id=artist_id,
            category_id=cat_obj.id if cat_obj else None,
            title=clean_title,
            source_type=parsed["source_type"],
            source_url=parsed["source_url"],
            sal_video_id=parsed["sal_video_id"],
            created_at=datetime.utcnow().isoformat(timespec="seconds"),
        )
        db.add(entry)
        db.commit()
        if "application/json" in request.headers.get("accept", ""):
            return JSONResponse({"ok": True, "id": entry.id}, status_code=201)
        return RedirectResponse(f"/agency/artists/{artist_id}/website/seiten/videos?" + urlencode({"notice": "Video zur Website hinzugefügt."}), status_code=303)

    @app.post("/agency/artists/{artist_id}/website/videos/items/{vid_id}")
    def update_website_video(artist_id: int, vid_id: int, title: str = Form("", max_length=180),
                             category_id: str = Form(""), db=Depends(get_db), user=Depends(website_manager)):
        entry = db.get(ArtistWebsiteVideo, vid_id)
        if not entry or entry.artist_id != artist_id:
            raise HTTPException(404)
        if title.strip():
            entry.title = title.strip()
        if category_id.strip().isdigit():
            cand = db.get(ArtistVideoCategory, int(category_id.strip()))
            entry.category_id = cand.id if cand and cand.artist_id == artist_id else None
        else:
            entry.category_id = None
        db.commit()
        return RedirectResponse(f"/agency/artists/{artist_id}/website/seiten/videos?" + urlencode({"notice": "Video aktualisiert."}), status_code=303)

    @app.post("/agency/artists/{artist_id}/website/videos/items/{vid_id}/delete")
    def delete_website_video(artist_id: int, vid_id: int, db=Depends(get_db), user=Depends(website_manager)):
        entry = db.get(ArtistWebsiteVideo, vid_id)
        if not entry or entry.artist_id != artist_id:
            raise HTTPException(404)
        db.delete(entry)
        db.commit()
        return RedirectResponse(f"/agency/artists/{artist_id}/website/seiten/videos?" + urlencode({"notice": "Video entfernt."}), status_code=303)

    def page_editor(db, user, artist, page, body, video_urls, notice="", active_cat: str = ""):
        action = f"/agency/artists/{artist.id}/website/seiten/{page}"
        extra_top = ""
        if page == "videos":
            extra_top = _videos_manager_section(db, artist.id, active_cat=active_cat)
        elif page == "musik":
            extra_top = _music_selection_section(db, artist.id)
        videos = ""
        if page == "videos":
            videos = ('<details style="margin:14px 0"><summary style="cursor:pointer;font-weight:700">Weitere Video-URLs (klassische Textliste, optional)</summary>'
                      '<label>Video-URLs (eine HTTPS-Adresse pro Zeile, maximal 20)'
                      f'<textarea name="video_urls" rows="4" maxlength="16000">{e(video_urls)}</textarea></label>'
                      '<p>YouTube, Vimeo, SAL Video und direkte MP4- oder WebM-Adressen werden als Player angezeigt.</p></details>')
        form = (extra_top + f'<form method="post" action="{action}">{formatting_editor(body)}{videos}'
                '<button>Seite speichern</button></form>')
        return workspace(db, user, artist.id, f"page-{page}", PAGES[page], form, notice)

    @app.get("/agency/artists/{artist_id}/website/seiten/{page}")
    def manage_page(artist_id: int, page: str, cat: str = "", notice: str = "", db=Depends(get_db), user=Depends(website_manager)):
        if page not in PAGES:
            raise HTTPException(404)
        artist = artist_record(db, artist_id)
        saved_page = db.get(WebsitePage, (artist_id, page))
        return page_editor(db, user, artist, page, page_body(db, artist_id, page, saved_page),
                           saved_page.video_urls if saved_page else "", notice, active_cat=cat)

    @app.post("/agency/artists/{artist_id}/website/seiten/{page}")
    def save_page(artist_id: int, page: str, body: str = Form("", max_length=CONTENT_LIMIT),
                  video_urls: str = Form("", max_length=16_000), db=Depends(get_db), user=Depends(website_manager)):
        if page not in PAGES:
            raise HTTPException(404)
        artist = artist_record(db, artist_id)
        body = formatted_html(body)
        urls = [line.strip() for line in video_urls.splitlines() if line.strip()] if page == "videos" else []
        if len(body) > CONTENT_LIMIT:
            return page_editor(db, user, artist, page, body, video_urls, "Der formatierte Seiteninhalt ist zu lang.")
        if len(urls) > 20 or any(not https_link(url) for url in urls):
            return page_editor(db, user, artist, page, body, video_urls, "Bitte höchstens 20 gültige HTTPS-Adressen eintragen.")
        saved_page = db.get(WebsitePage, (artist_id, page)) or WebsitePage(artist_id=artist_id, page=page)
        saved_page.body, saved_page.video_urls = body, "\n".join(urls)
        db.add(saved_page)
        try:
            db.commit()
        except IntegrityError:
            db.rollback()
            return page_editor(db, user, artist, page, body, video_urls,
                               "Die Seite konnte nicht gespeichert werden. Bitte erneut versuchen.")
        action = f"/agency/artists/{artist_id}/website/seiten/{page}"
        return RedirectResponse(action + "?" + urlencode({"notice": "Seite gespeichert."}), status_code=303)

    @app.get("/@{artist_slug}/@{list_slug}", response_class=HTMLResponse)
    @app.get("/ARTIST/@{artist_slug}/@{list_slug}", response_class=HTMLResponse)
    def public_artist_nested_link_list(artist_slug: str, list_slug: str, request: Request, db=Depends(get_db)):
        aid = None
        try:
            site, artist = published_site(db, artist_slug)
            aid = artist.id
        except HTTPException:
            pass
        resp = artist_link_lists.render_public_by_slug(db, list_slug, request, artist_id=aid)
        if resp is None and aid is not None:
            resp = artist_link_lists.render_public_by_slug(db, list_slug, request)
        if resp is None:
            raise HTTPException(404, "Linkliste nicht gefunden.")
        return resp

    @app.get("/@{slug}", response_class=HTMLResponse)
    @app.get("/ARTIST/@{slug}", response_class=HTMLResponse)
    def public_artist_website(slug: str, request: Request, db=Depends(get_db)):
        cd = request.scope.get("sal_custom_domain")
        # Wenn auf eigener Künstler-Domain /@LINK_NAME aufgerufen wird (nicht der eigene Website-Slug):
        # zuerst passende Linkliste des Künstlers prüfen!
        if isinstance(cd, dict) and cd.get("slug") != slug.lower():
            link_resp = artist_link_lists.render_public_by_slug(db, slug, request, artist_id=cd.get("artist_id"))
            if link_resp is not None:
                return link_resp
        try:
            site, artist = published_site(db, slug)
        except HTTPException as error:
            if error.status_code != 404:
                raise
            pages = base.metadata.tables.get("agency_front_pages")
            front = (db.execute(pages.select().where(pages.c.slug == slug.lower(), pages.c.published.is_(True))).mappings().first()
                     if pages is not None else None)
            if front is None:
                link_resp = artist_link_lists.render_public_by_slug(db, slug, request)
                if link_resp is not None:
                    return link_resp
                draft = draft_site_for_slug(db, slug)
                if draft is not None:
                    draft_site, draft_artist = draft
                    viewer = current_user(request, db)
                    if viewer and (getattr(viewer, "role", "") == "admin" or can_manage(db, viewer, draft_artist.id)):
                        preview_resp = artist_website(db, draft_site, draft_artist, request=request)
                        if isinstance(preview_resp, HTMLResponse):
                            banner = (
                                '<div style="position:sticky;top:0;z-index:9999;background:#fef3c7;color:#92400e;'
                                'border-bottom:2px solid #f59e0b;padding:10px 16px;font:600 13.5px/1.4 system-ui,sans-serif;'
                                'display:flex;flex-wrap:wrap;gap:12px;align-items:center;justify-content:center;">'
                                '<span>⚠️ Entwurf-Vorschau: Diese Künstlerwebsite ist noch nicht veröffentlicht.</span>'
                                f'<a href="/agency/artists/{draft_artist.id}/website" style="background:#d97706;color:#fff;'
                                'padding:5px 12px;border-radius:6px;text-decoration:none;">Jetzt veröffentlichen →</a>'
                                '</div>'
                            )
                            body_html = preview_resp.body.decode("utf-8", errors="replace")
                            if "<body>" in body_html:
                                body_html = body_html.replace("<body>", "<body>" + banner, 1)
                            else:
                                body_html = banner + body_html
                            return HTMLResponse(body_html, status_code=200)
                        return preview_resp
                    return HTMLResponse(
                        '<!doctype html><html lang="de"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">'
                        f'<title>{e(draft_artist.name)} – Entwurf</title></head>'
                        '<body style="font-family:system-ui,sans-serif;max-width:560px;margin:10vh auto;padding:24px;text-align:center;color:#0f172a">'
                        f'<h1>{e(draft_artist.name)}</h1>'
                        '<p style="color:#475569">Diese Künstlerwebsite befindet sich derzeit noch im Entwurf und ist noch nicht veröffentlicht.</p>'
                        '<p><a href="/" style="color:#2563eb">Zum Portal anmelden</a></p>'
                        '</body></html>',
                        status_code=404,
                    )
                return HTMLResponse(
                    '<!doctype html><html lang="de"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">'
                    '<title>Seite nicht gefunden · SAL Agency</title></head>'
                    '<body style="font-family:system-ui,sans-serif;max-width:560px;margin:10vh auto;padding:24px;text-align:center;color:#0f172a">'
                    '<h1>Seite nicht gefunden (404)</h1>'
                    f'<p style="color:#475569">Unter <code>/@{e(slug)}</code> ist aktuell keine veröffentlichte Künstlerwebsite, Front-Page oder Linkliste vorhanden.</p>'
                    '<p><a href="/" style="color:#2563eb">Zur Startseite</a></p>'
                    '</body></html>',
                    status_code=404,
                )
            root = "/@" + front["slug"]
            sections_table = base.metadata.tables.get("agency_front_page_sections")
            home = (db.execute(sections_table.select().where(
                sections_table.c.front_page_id == front["id"], sections_table.c.slug == "startseite"
            )).mappings().first() if sections_table is not None else None)
            if home and home.get("private"):
                viewer = current_user(request, db)
                if not viewer or viewer.role != "admin":
                    return HTMLResponse('<h1>Anmeldung erforderlich</h1><p>Diese Seite ist nur für Administratoren zugänglich.</p><p><a href="/">Zum Portal anmelden</a></p>', status_code=401)
            copy = formatted_html((home or front).get("body") or front["description"] or "")
            header = front.get("header_filename") or ""
            header_html = f'<img src="/uploads/{e(header)}" alt="" style="width:100%;max-height:360px;object-fit:cover;border-radius:12px">' if header else ''
            content = (f'<section class="hero"><div><p class="eyebrow">SAL Unternehmensgruppe</p><h1>{e(front["title"] or front["name"])}</h1>'
                       + (f'<p>{e(front["description"])}</p>' if front["description"] else '')
                       + '</div></section>' + header_html + (f'<section class="section rich-text">{copy}</section>' if copy else ''))
            return public_page(SimpleNamespace(name=front["name"]), root, content, title=front["title"] or front["name"],
                               description=front["description"] or "", logo=("/uploads/" + front["logo_filename"]) if front.get("logo_filename") else "", menu_order=(),
                               extra_style='' if front.get('style_variant') == 'classic' else FRONT_CORPORATE_STYLE, contact_popup=front_contact_popup(front))
        if slug != site.slug:
            return RedirectResponse(site_root(request, site) or "/", status_code=308)
        return artist_website(db, site, artist, request=request)

    @app.get("/@{slug}/go/{link_id}")
    def public_at_link_go(slug: str, link_id: int, request: Request, db=Depends(get_db)):
        return artist_link_lists.follow_by_slug(db, slug, link_id, request)

    @app.get("/@{slug}/bild")
    def public_artist_image(slug: str, request: Request, db=Depends(get_db)):
        cd = request.scope.get("sal_custom_domain")
        if isinstance(cd, dict) and cd.get("slug") != slug.lower():
            limg = artist_link_lists.serve_image_by_slug(db, slug)
            if limg is not None:
                return limg
        try:
            _, artist = published_site(db, slug)
        except HTTPException as err:
            if err.status_code == 404:
                limg = artist_link_lists.serve_image_by_slug(db, slug)
                if limg is not None:
                    return limg
            raise
        content = db.get(ArtistContent, artist.id)
        from modules.cloud import CLOUD_DIR
        refs = base.metadata.tables.get("agency_artist_cloud_images")
        linked = db.execute(refs.select().where(refs.c.artist_id == artist.id)).first() if refs is not None else None
        if linked:
            table = base.metadata.tables["cloud_items"]
            item = db.execute(table.select().where(table.c.id == linked.item_id)).first()
            path = os.path.join(CLOUD_DIR, f"{item.id}_{item.name}") if item and not item.is_folder else ""
            media_type = {".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png", ".webp": "image/webp"}.get(os.path.splitext(item.name)[1].lower()) if item else None
            if not media_type or not os.path.isfile(path):
                raise HTTPException(404)
            return FileResponse(path, media_type=media_type, headers={"Cache-Control": "no-cache", "X-Content-Type-Options": "nosniff"})
        data = content.image if content and content.image_kind else None
        if not data:
            raise HTTPException(404)
        return Response(data, media_type="image/webp", headers={
            "Cache-Control": "no-cache", "X-Content-Type-Options": "nosniff",
        })

    @app.get("/@{slug}/impressum", response_class=HTMLResponse)
    def public_artist_imprint(slug: str, request: Request, db=Depends(get_db)):
        front_pages = base.metadata.tables.get("agency_front_pages")
        front = (db.execute(front_pages.select().where(front_pages.c.slug == slug.lower(), front_pages.c.published.is_(True))).mappings().first()
                 if front_pages is not None else None)
        if front is not None:
            root = '/@' + front['slug']
            body = ('<section class="legal"><h1>Impressum</h1>'
                    f'<p><strong>{e(front["name"])} der SAL Unternehmensgruppe</strong></p>'
                    '<address>Vertretung durch die SAL Unternehmensgruppe<br>c/o Sandro Salvatore<br>Warnemünder Straße 56<br>13059 Berlin<br>Deutschland</address>'
                    f'<p><a href="mailto:{e(front.get("contact_email") or AGENCY_EMAIL)}">{e(front.get("contact_email") or AGENCY_EMAIL)}</a><br><a href="tel:+493091458694">+49 30 914 586 94</a></p>'
                    '<p>Verantwortlich für den Inhalt nach § 18 Abs. 2 MStV: SAL Unternehmensgruppe.</p></section>')
            return public_page(SimpleNamespace(name=front['name']), root, body, page='impressum', title='Impressum · ' + front['name'],
                               logo=('/uploads/' + front['logo_filename']) if front.get('logo_filename') else '', menu_order=(),
                               extra_style='' if front.get('style_variant') == 'classic' else FRONT_CORPORATE_STYLE,
                               contact_popup=front_contact_popup(front))
        site, artist = published_site(db, slug)
        central = https_link(os.getenv("SAL_ARTIST_IMPRINT_URL", CENTRAL_IMPRINT)) or CENTRAL_IMPRINT
        body = (
            '<section class="legal"><h1>Impressum</h1>'
            f'<p><strong>Künstlerwebsite von {e(artist.name)}</strong></p>'
            '<address>Vertretung durch SAL Agency · SAL Unternehmensgruppe<br>'
            'c/o Sandro Salvatore<br>Warnemünder Straße 56<br>13059 Berlin<br>Deutschland</address>'
            f'<p><a href="mailto:{AGENCY_EMAIL}">{AGENCY_EMAIL}</a><br>'
            '<a href="tel:+493091458694">+49 30 914 586 94</a></p>'
            f'<p><a href="{e(central)}" rel="noreferrer">Impressum der SAL Unternehmensgruppe</a></p></section>'
        )
        return render_public(db, artist, site_root(request, site), body, page="impressum",
                             canonical_url=site_canonical(site, "/impressum"))

    def shop_controls(root, cart_count, customer, portal_user):
        identity = customer.name or customer.email if customer else (portal_user.display_name or portal_user.username if portal_user else "")
        account = (f'<a href="{root}/shop/account">◉ Mein Konto</a>' if identity else
                   f'<a href="{root}/shop/login">Anmelden / Registrieren</a>')
        return f'<div class="shop-actions"><a href="{root}/shop/cart">🛒 Warenkorb ({cart_count})</a>{account}</div>'

    def shop_shell(db, artist, root, request, title, inner, *, page="shop"):
        cart = get_cart(request, artist.id)
        customer, portal_user = shop_identity(request, db, artist.id)
        body = f'<section class="subpage"><div class="shop-head"><h1>{e(title)}</h1>{shop_controls(root, sum(cart.values()), customer, portal_user)}</div>{inner}</section>'
        return render_public(db, artist, root, body, page=page)

    def address_block(prefix, values=None):
        values = values or {}
        get = lambda key, default="": e(values.get(key, default))
        required = " required" if prefix == "billing" else ""
        return (f'<div class="shop-form"><label>Vollständiger Name<input name="{prefix}_name"{required} maxlength="180" value="{get("name")}"></label>'
                f'<label>Straße und Hausnummer<input name="{prefix}_street"{required} maxlength="180" value="{get("street")}"></label>'
                f'<label>PLZ<input name="{prefix}_postal_code"{required} maxlength="20" value="{get("postal_code")}"></label>'
                f'<label>Ort<input name="{prefix}_city"{required} maxlength="120" value="{get("city")}"></label>'
                f'<label>Land<input name="{prefix}_country"{required} maxlength="80" value="{get("country", "Deutschland")}"></label></div>')

    def address_from_form(prefix, name, street, postal_code, city, country):
        fields = {"name": name.strip(), "street": street.strip(), "postal_code": postal_code.strip(), "city": city.strip(), "country": country.strip()}
        if not all(fields.values()):
            raise HTTPException(422, "Bitte die vollständige Adresse angeben.")
        return fields, "\n".join((fields["name"], fields["street"], f'{fields["postal_code"]} {fields["city"]}', fields["country"]))

    @app.post("/@{slug}/shop/cart/add")
    def shop_add_to_cart(slug: str, request: Request, product_id: int = Form(...), quantity: int = Form(1), db=Depends(get_db)):
        site, artist = published_site(db, slug)
        root = site_root(request, site)
        product = db.get(ArtistShopProduct, product_id)
        if not product or product.artist_id != artist.id or not product.active:
            raise HTTPException(404, "Artikel nicht verfügbar.")
        cart = get_cart(request, artist.id)
        cart[product.id] = min(99, max(1, cart.get(product.id, 0) + max(1, min(quantity, 99))))
        response = RedirectResponse(f"{root}/shop/cart", status_code=303)
        set_cart_cookie(response, artist.id, cart)
        return response

    @app.get("/@{slug}/shop/cart", response_class=HTMLResponse)
    def shop_cart(slug: str, request: Request, db=Depends(get_db)):
        site, artist = published_site(db, slug)
        root = site_root(request, site)
        lines, total = shop_cart_lines(request, db, artist.id)
        if not lines:
            return shop_shell(db, artist, root, request, "Warenkorb", f'<div class="shop-card"><p>Dein Warenkorb ist noch leer.</p><a class="button" href="{root}/shop">Zum Shop</a></div>')
        rows = ''.join(f'<div class="shop-line"><div><strong>{e(product.name)}</strong><br><small>{euro(product.price or 0)} pro Stück</small></div><form method="post" action="{root}/shop/cart/update"><input type="hidden" name="product_id" value="{product.id}"><input type="number" name="quantity" min="0" max="99" value="{quantity}" aria-label="Menge für {e(product.name)}"><button type="submit">Aktualisieren</button></form><strong>{euro(Decimal(product.price or 0) * quantity)}</strong></div>' for product, quantity in lines)
        inner = f'<div class="shop-card">{rows}<div class="shop-total"><span>Gesamtsumme</span><span>{euro(total)}</span></div><p class="shop-note">Versandkosten werden vor dem endgültigen Abschluss ergänzt, falls sie für den Artikel anfallen.</p><a class="button" href="{root}/shop/checkout">Weiter zur Kasse</a></div>'
        return shop_shell(db, artist, root, request, "Warenkorb", inner)

    @app.post("/@{slug}/shop/cart/update")
    def shop_update_cart(slug: str, request: Request, product_id: int = Form(...), quantity: int = Form(...), db=Depends(get_db)):
        site, artist = published_site(db, slug)
        root = site_root(request, site)
        cart = get_cart(request, artist.id)
        if quantity <= 0:
            cart.pop(product_id, None)
        elif product_id in cart:
            cart[product_id] = min(quantity, 99)
        response = RedirectResponse(f"{root}/shop/cart", status_code=303)
        set_cart_cookie(response, artist.id, cart)
        return response

    def shop_backend():
        from modules.artist_website_ext.account_menu import _backend_origin
        return _backend_origin()

    @app.get("/@{slug}/shop/sso")
    def shop_sso_start(slug: str, request: Request, provider: str = "", db=Depends(get_db)):
        site, artist = published_site(db, slug)
        nonce = secrets.token_urlsafe(32)
        custom = int(bool(site.primary_domain and not site_root(request, site)))
        path = f"/agency/shop-login/{site.slug}?state={nonce}&custom={custom}"
        if custom and request.url.hostname != normalize_domain_host(site.primary_domain):
            return RedirectResponse(site_canonical(site, "/shop/sso") + "?" + urlencode({"provider":provider}), 303)
        if provider:
            providers = dict(app.state.agency_shop_login_providers(db))
            if provider not in providers:
                raise HTTPException(404)
            path = f"/auth/social/{provider}/start?" + urlencode({"return_to": path})
        response = RedirectResponse(shop_backend() + path, 303)
        response.set_cookie(f"sal_shop_flow_{artist.id}", nonce, httponly=True, secure=request.url.scheme=="https", samesite="lax", max_age=600)
        return response

    @app.get("/agency/shop-login/{slug}")
    def shop_sso_authorize(slug: str, request: Request, state: str, custom: int, db=Depends(get_db)):
        site, artist = published_site(db, slug)
        if not re.fullmatch(r"[a-zA-Z0-9_-]{43}", state) or custom not in (0,1):
            raise HTTPException(400)
        portal = current_user(request, db)
        if not portal:
            path = f"/agency/shop-login/{site.slug}?state={state}&custom={custom}"
            return RedirectResponse(shop_backend() + "/?" + urlencode({"return_to":path}), 303)
        ticket = signed_payload({"purpose":"shop-login", "artist":artist.id, "uid":portal.id, "state":state, "exp":int(time.time())+120})
        target = site_canonical(site, "/shop/sso/finish") if custom else shop_backend()+f"/@{site.slug}/shop/sso/finish"
        if not target:
            raise HTTPException(400)
        return RedirectResponse(target+"?"+urlencode({"ticket":ticket}), 303, headers={"Cache-Control":"no-store","Referrer-Policy":"no-referrer"})

    @app.get("/@{slug}/shop/sso/finish")
    def shop_sso_finish(slug: str, request: Request, ticket: str, db=Depends(get_db)):
        site, artist = published_site(db, slug)
        flow = f"sal_shop_flow_{artist.id}"
        data = read_signed_payload(ticket) or {}
        if (data.get("purpose")!="shop-login" or data.get("artist")!=artist.id or data.get("exp",0)<=time.time()
                or not hmac.compare_digest(data["state"],request.cookies.get(flow,""))):
            raise HTTPException(400, "Anmeldung abgelaufen. Bitte erneut beim Shop anmelden.")
        response = RedirectResponse(site_root(request, site)+"/shop/account", 303, headers={"Cache-Control":"no-store","Referrer-Policy":"no-referrer"})
        response.delete_cookie(flow)
        response.delete_cookie(customer_cookie_name(artist.id))
        session = signed_payload({"purpose":"shop-session","artist":artist.id,"uid":data["uid"],"exp":int(time.time())+86400})
        response.set_cookie(f"sal_shop_portal_{artist.id}", session, max_age=86400, httponly=True, secure=request.url.scheme=="https", samesite="lax")
        return response

    @app.get("/@{slug}/shop/login", response_class=HTMLResponse)
    def shop_login(slug: str, request: Request, db=Depends(get_db)):
        site, artist = published_site(db, slug)
        customer, portal_user = shop_identity(request, db, artist.id)
        if customer or portal_user:
            return RedirectResponse(f"{site_root(request, site)}/shop/account", status_code=303)
        inner = (f'<div class="shop-checkout"><div class="shop-card"><h2>Anmelden</h2><form class="shop-form" method="post" action="/@{e(site.slug)}/shop/login"><label>E-Mail / Portal-Benutzername<input name="login" required maxlength="254" autocomplete="username"></label><label>Passwort<input type="password" name="password" required maxlength="256" autocomplete="current-password"></label><button class="button">Anmelden</button></form><p class="shop-note">Du kannst dich mit einem bestehenden Portal-Konto oder einem Shop-Konto anmelden.</p></div><div class="shop-card"><h2>Shop-Konto erstellen</h2><form class="shop-form" method="post" action="/@{e(site.slug)}/shop/register"><label>Name<input name="name" required maxlength="180"></label><label>E-Mail<input type="email" name="email" required maxlength="254" autocomplete="email"></label><label>Passwort<input type="password" name="password" required minlength="10" maxlength="256" autocomplete="new-password"></label><button class="button">Konto erstellen</button></form><p class="shop-note">Als Gast kannst du auch direkt an der Kasse bestellen.</p></div></div>')
        root = site_root(request, site)
        inner = inner.replace(f"/@{site.slug}/shop/", root + "/shop/")
        alerts = {"error":"Anmeldedaten nicht korrekt.", "exists":"Für diese E-Mail besteht bereits ein Shop-Konto."}
        message = next((msg for key,msg in alerts.items() if request.query_params.get(key)), "")
        inner = (f'<p role="alert">{message}</p>' if message else "") + f'<p><a class="button" href="{root}/shop/sso">Mit SAL Agency anmelden</a></p>' + inner
        providers = getattr(app.state, "agency_shop_login_providers", lambda db: [])(db)
        social = "".join(f'<a class="button" href="{root}/shop/sso?provider={key}">Mit {e(label)} anmelden</a>' for key, label in providers)
        inner = f'<div class="shop-actions">{social}</div>' + inner
        return shop_shell(db, artist, root, request, "Konto", inner)

    @app.post("/@{slug}/shop/login")
    def shop_login_post(slug: str, request: Request, login: str = Form(..., max_length=254), password: str = Form(..., max_length=256), db=Depends(get_db)):
        site, artist = published_site(db, slug)
        login = login.strip()
        # Existing portal users authenticate via their normal password hash.
        portal_user = db.query(User).filter(User.username == login).first()
        if portal_user and bcrypt.checkpw(password.encode(), portal_user.password_hash.encode()):
            response = RedirectResponse(f"{site_root(request, site)}/shop/account", status_code=303)
            response.delete_cookie(customer_cookie_name(artist.id))
            set_session_cookie(response, portal_user)
            return response
        customer = db.query(ArtistShopCustomer).filter_by(artist_id=artist.id, email=login.casefold()).first()
        if not customer or not bcrypt.checkpw(password.encode(), customer.password_hash.encode()):
            return RedirectResponse(f"{site_root(request, site)}/shop/login?error=1", status_code=303)
        response = RedirectResponse(f"{site_root(request, site)}/shop/account", status_code=303)
        set_customer_cookie(response, artist.id, customer)
        return response

    @app.post("/@{slug}/shop/register")
    def shop_register(slug: str, request: Request, name: str = Form(..., max_length=180), email: str = Form(..., max_length=254), password: str = Form(..., min_length=10, max_length=256), db=Depends(get_db)):
        site, artist = published_site(db, slug)
        email, name = email.strip().casefold(), name.strip()
        if not EMAIL.fullmatch(email) or not name:
            raise HTTPException(422, "Bitte Name, E-Mail-Adresse und ein Passwort mit mindestens 10 Zeichen angeben.")
        if db.query(ArtistShopCustomer).filter_by(artist_id=artist.id, email=email).first():
            return RedirectResponse(f"{site_root(request, site)}/shop/login?exists=1", status_code=303)
        customer = ArtistShopCustomer(artist_id=artist.id, email=email, name=name,
                                      password_hash=bcrypt.hashpw(password.encode(), bcrypt.gensalt()).decode(),
                                      created_at=datetime.utcnow().isoformat(timespec="seconds"))
        db.add(customer); db.commit()
        response = RedirectResponse(f"{site_root(request, site)}/shop/account", status_code=303)
        set_customer_cookie(response, artist.id, customer)
        return response

    @app.post("/@{slug}/shop/logout")
    def shop_logout(slug: str, request: Request, db=Depends(get_db)):
        site, artist = published_site(db, slug)
        response = RedirectResponse(site_root(request, site)+"/shop/login", 303)
        for cookie in (customer_cookie_name(artist.id), f"sal_shop_portal_{artist.id}", "ret_user", order_cookie_name(artist.id)):
            response.delete_cookie(cookie)
        return response

    @app.get("/@{slug}/shop/account", response_class=HTMLResponse)
    def shop_account(slug: str, request: Request, db=Depends(get_db)):
        site, artist = published_site(db, slug)
        customer, portal_user = shop_identity(request, db, artist.id)
        if not customer and not portal_user:
            return RedirectResponse(f"{site_root(request, site)}/shop/login", status_code=303)
        orders_query = db.query(ArtistShopOrder).filter_by(artist_id=artist.id).order_by(ArtistShopOrder.id.desc())
        orders = (orders_query.filter_by(customer_id=customer.id).all() if customer else orders_query.filter_by(portal_user_id=portal_user.id).all())
        statuses = {"new":"Neu", "open":"Offen", "paid":"Bezahlt", "processing":"In Bearbeitung", "shipped":"Versendet", "cancelled":"Storniert", "awaiting_approval":"Wartet auf PayPal", "refunded":"Erstattet", "payment_error":"Zahlungsfehler"}
        root = site_root(request, site)
        rows = ''.join(f'<tr><th scope="row">{e(o.order_number)}</th><td>{e(o.created_at[:10])}</td><td>{e(statuses.get(o.payment_status,o.payment_status))}</td>'
                       f'<td>{e(statuses.get(o.order_status,o.order_status))}</td><td>{euro(o.total)}</td><td><a href="{root}/shop/invoice/{e(o.order_number)}">PDF herunterladen</a></td></tr>' for o in orders)
        order_rows = ('<div style="overflow-x:auto"><table><thead><tr><th>Bestellung</th><th>Datum</th><th>Zahlung</th><th>Bestellstatus</th><th>Summe</th><th>Rechnung</th></tr></thead><tbody>'
                      + rows + '</tbody></table></div>') if rows else '<p>Noch keine Bestellungen.</p>'
        name = customer.name if customer else (portal_user.display_name or portal_user.username)
        return shop_shell(db, artist, root, request, "Mein Konto", f'<div class="shop-card"><p>Angemeldet als <strong>{e(name)}</strong>.</p><form method="post" action="{root}/shop/logout"><button>Abmelden</button></form><h2>Meine Bestellungen</h2>{order_rows}</div>')

    @app.get("/@{slug}/shop/checkout", response_class=HTMLResponse)
    def shop_checkout(slug: str, request: Request, voucher: str = "", db=Depends(get_db)):
        site, artist = published_site(db, slug)
        root = site_root(request, site)
        try:
            lines, subtotal = shop_cart_lines(request, db, artist.id)
            if not lines:
                return RedirectResponse(f"{root}/shop/cart", status_code=303)
            customer, portal_user = shop_identity(request, db, artist.id)
            email = customer.email if customer else ((portal_user.email or "") if portal_user else "")
            try:
                checkout = db.get(ArtistShopCheckoutSettings, artist.id)
            except Exception:
                db.rollback()
                ensure_artist_website_schema(db, force=True)
                checkout = db.get(ArtistShopCheckoutSettings, artist.id)
            shipping = shop_shipping_cost(checkout, subtotal)
            invoice = db.get(ArtistInvoiceSettings, artist.id)
            discount, fee = invoice_adjustments(invoice, subtotal, voucher)
            grand_total = subtotal - discount + shipping + fee
            voucher_form = ""
            if invoice and invoice.voucher and invoice.discount:
                voucher_status = "Gutschein angewendet." if discount else "Gutscheincode ung?ltig." if voucher else ""
                voucher_form = (
                    f'<form class="shop-card" method="get" action="{root}/shop/checkout">'
                    f'<label>Gutscheincode<input name="voucher" maxlength="64" value="{e(voucher[:64])}"></label>'
                    f'<button type="submit">Gutschein anwenden</button><p role="status">{voucher_status}</p></form>'
                )
            paypal_ready = is_paypal_ready(checkout)
            bank_ready = True if (not checkout or checkout.bank_enabled is None) else bool(checkout.bank_enabled)
            method_opts = []
            if paypal_ready:
                method_opts.append('<option value="paypal">💳 PayPal (Sofort bezahlen)</option>')
            if bank_ready or not method_opts:
                method_opts.append('<option value="bank">🏦 Vorkasse / Banküberweisung</option>')
            methods = "".join(method_opts)
            summary = ''.join(f'<div class="shop-line"><span>{quantity} × {e(product.name)}</span><strong>{euro(Decimal(product.price or 0) * quantity)}</strong></div>' for product, quantity in lines)
            ship_line = f'<div class="shop-line"><span>Versandkosten</span><strong>{euro(shipping)}</strong></div>' if shipping > 0 else '<div class="shop-line"><span>Versandkosten</span><strong>Kostenlos</strong></div>'
            adjustments = ""
            if discount:
                adjustments += f'<div class="shop-line"><span>Gutscheinrabatt</span><strong>?{euro(discount)}</strong></div>'
            if fee:
                adjustments += f'<div class="shop-line"><span>{e(invoice.fee_name or "Zusatzposten")}</span><strong>{euro(fee)}</strong></div>'
            applied_voucher = voucher[:64] if discount else ""
            inner = voucher_form + (f'<form class="shop-checkout" method="post" action="{root}/shop/checkout"><input type="hidden" name="voucher" value="{e(applied_voucher)}"><input type="hidden" name="displayed_total" value="{grand_total:.2f}"><div class="shop-card"><h2>Kontakt</h2><div class="shop-form"><label>E-Mail für Bestätigung und Rechnung<input type="email" name="email" required maxlength="254" value="{e(email)}"></label></div></div><div class="shop-card"><h2>Rechnungsadresse</h2>{address_block("billing", {"name": customer.name if customer else (portal_user.display_name or portal_user.username if portal_user else "")})}</div><div class="shop-card"><label class="inline"><input type="checkbox" name="shipping_same" value="1" checked> Versandadresse entspricht Rechnungsadresse</label><details><summary>Abweichende Versandadresse</summary>{address_block("shipping")}</details></div><div class="shop-card"><h2>Bestellübersicht</h2>{summary}{adjustments}{ship_line}<div class="shop-total"><span>Gesamtsumme</span><span>{euro(grand_total)}</span></div><label class="shop-form">Zahlungsart<select name="payment_method">{methods}</select></label><button class="button">Zahlungspflichtig bestellen</button></div></form>')
            return shop_shell(db, artist, root, request, "Kasse", inner)
        except HTTPException:
            raise
        except Exception as err:
            db.rollback()
            logging.getLogger(__name__).exception("shop_checkout GET failed for artist %s", artist.id)
            err_box = f'<div class="shop-card shop-error"><h2>Kasse konnte nicht geladen werden</h2><p>Technischer Hinweis: <code>{e(type(err).__name__)}: {e(str(err)[:300])}</code></p><a class="button" href="{root}/shop/cart">Zurück zum Warenkorb</a></div>'
            return shop_shell(db, artist, root, request, "Kasse", err_box)

    def _start_paypal_checkout(settings, site, order, request: Request, db):
        root = site_root(request, site)
        origin = public_origin(request)
        if root == "" and normalize_domain_host(getattr(site, "primary_domain", "") or ""):
            origin = f"https://{normalize_domain_host(site.primary_domain)}"
        paypal_order = paypal_call(settings, "/v2/checkout/orders", {
            "intent": "CAPTURE",
            "purchase_units": [{
                "reference_id": order.order_number,
                "description": f"Bestellung {order.order_number}",
                "amount": {"currency_code": "EUR", "value": f"{Decimal(order.total or 0):.2f}"},
            }],
            "application_context": {
                "return_url": f"{origin}{root}/shop/paypal/return",
                "cancel_url": f"{origin}{root}/shop/paypal/cancel",
                "user_action": "PAY_NOW",
            },
        })
        approval = next((link.get("href") for link in paypal_order.get("links", []) if link.get("rel") == "approve"), "")
        if not paypal_order.get("id") or not approval:
            raise ValueError("PayPal hat keinen Freigabelink geliefert.")
        order.payment_reference, order.payment_status = paypal_order["id"], "awaiting_approval"
        db.commit()
        return approval

    @app.post("/@{slug}/shop/checkout")
    def shop_checkout_post(slug: str, request: Request, email: str = Form(..., max_length=254),
                           billing_name: str = Form(...), billing_street: str = Form(...), billing_postal_code: str = Form(...), billing_city: str = Form(...), billing_country: str = Form(...),
                           shipping_same: str = Form(""), shipping_name: str = Form(""), shipping_street: str = Form(""), shipping_postal_code: str = Form(""), shipping_city: str = Form(""), shipping_country: str = Form(""), payment_method: str = Form("bank"),
                           voucher: str = Form("", max_length=64), displayed_total: str = Form("", max_length=24), db=Depends(get_db)):
        site, artist = published_site(db, slug)
        root = site_root(request, site)
        lines, subtotal = shop_cart_lines(request, db, artist.id)
        if not lines or not EMAIL.fullmatch(email.strip()):
            raise HTTPException(422, "Der Warenkorb oder die E-Mail-Adresse ist ungültig.")
        for product, quantity in lines:
            if product.stock is not None and product.stock < quantity:
                raise HTTPException(422, f"Der Artikel „{product.name}“ ist nicht mehr in der gewünschten Menge verfügbar.")
        billing, billing_text = address_from_form("billing", billing_name, billing_street, billing_postal_code, billing_city, billing_country)
        shipping_text = billing_text
        if not shipping_same:
            _, shipping_text = address_from_form("shipping", shipping_name, shipping_street, shipping_postal_code, shipping_city, shipping_country)
        settings = db.get(ArtistShopCheckoutSettings, artist.id)
        if payment_method not in {"bank", "paypal"} or (payment_method == "paypal" and not is_paypal_ready(settings)):
            raise HTTPException(422, "Diese Zahlungsart ist aktuell nicht verfügbar.")
        shipping = shop_shipping_cost(settings, subtotal)
        invoice = db.get(ArtistInvoiceSettings, artist.id)
        discount, fee = invoice_adjustments(invoice, subtotal, voucher)
        grand_total = subtotal - discount + shipping + fee
        if (voucher and not discount) or (displayed_total and displayed_total != f"{grand_total:.2f}"):
            raise HTTPException(409, "Die Bestellsumme hat sich ge?ndert. Bitte ?ffne die Kasse erneut.")
        customer, portal_user = shop_identity(request, db, artist.id)

        def _create_order_records():
            ord_obj = ArtistShopOrder(
                artist_id=artist.id,
                customer_id=customer.id if customer else None,
                portal_user_id=portal_user.id if portal_user else None,
                order_number=f"{datetime.utcnow():%Y%m%d}-{artist.id}-{secrets.token_hex(3).upper()}",
                customer_email=email.strip().casefold(),
                customer_name=billing["name"],
                billing_address=billing_text,
                shipping_address=shipping_text,
                payment_method=payment_method,
                payment_status="open",
                order_status="new",
                total=grand_total,
                created_at=datetime.utcnow().isoformat(timespec="seconds"),
            )
            db.add(ord_obj)
            db.flush()
            invoice_lines = []
            for product, quantity in lines:
                description = " ".join((product.description or "").split())[:350]
                image = invoice_product_image(product)
                invoice_lines.append(InvoiceLine(product.name, description, quantity, money(product.price), image))
                db.add(ArtistShopOrderItem(
                    order_id=ord_obj.id,
                    product_id=product.id,
                    sku=product.sku,
                    name=product.name,
                    description=description, image=image,
                    quantity=quantity,
                    unit_price=Decimal(product.price or 0),
                ))
                if product.stock is not None:
                    product.stock = max(0, product.stock - quantity)
            if shipping > 0:
                db.add(ArtistShopOrderItem(
                    order_id=ord_obj.id,
                    product_id=None,
                    sku="VERSAND",
                    name="Versandkosten",
                    description="",
                    quantity=1,
                    unit_price=shipping,
                ))
            for sku, name, value in (("GUTSCHEIN", "Gutscheinrabatt", -discount),
                                     ("ZUSATZPOSTEN", (invoice.fee_name or "Zusatzposten") if invoice else "Zusatzposten", fee)):
                if value:
                    db.add(ArtistShopOrderItem(order_id=ord_obj.id, sku=sku, name=name, quantity=1, unit_price=value))
            pdf = build_shop_invoice(
                db, artist, invoice, settings, number=ord_obj.order_number, date=ord_obj.created_at,
                billing=billing_text, payment="PayPal" if payment_method == "paypal" else "Vorkasse",
                lines=invoice_lines, shipping=shipping, discount=discount, fee=fee, total=grand_total,
            )
            db.add(ArtistOrderInvoice(order_id=ord_obj.id, pdf=pdf))
            db.commit()
            return ord_obj

        try:
            try:
                order = _create_order_records()
            except Exception:
                db.rollback()
                ensure_artist_website_schema(db, force=True)
                order = _create_order_records()
        except Exception as err:
            db.rollback()
            logging.getLogger(__name__).exception("shop_checkout POST failed for artist %s", artist.id)
            err_box = f'<div class="shop-card shop-error"><h2>Bestellung konnte nicht gespeichert werden</h2><p>Technischer Hinweis: <code>{e(type(err).__name__)}: {e(str(err)[:300])}</code></p><a class="button" href="{root}/shop/checkout">Zurück zur Kasse</a></div>'
            return shop_shell(db, artist, root, request, "Kasse", err_box)

        if payment_method == "paypal":
            try:
                approval = _start_paypal_checkout(settings, site, order, request, db)
                response = RedirectResponse(approval, status_code=303)
                set_cart_cookie(response, artist.id, {})
                set_order_cookie(response, artist.id, order.order_number)
                return response
            except Exception as err:
                logging.getLogger(__name__).warning("PayPal checkout start failed for order %s: %s", order.order_number, err)
                order.payment_status = "payment_error"
                db.commit()
        response = RedirectResponse(f"{root}/shop/complete/{order.order_number}", status_code=303)
        set_cart_cookie(response, artist.id, {})
        set_order_cookie(response, artist.id, order.order_number)
        return response

    @app.post("/@{slug}/shop/paypal/retry/{order_number}")
    def shop_paypal_retry(slug: str, order_number: str, request: Request, db=Depends(get_db)):
        site, artist = published_site(db, slug)
        order = db.query(ArtistShopOrder).filter_by(artist_id=artist.id, order_number=order_number).first()
        customer, portal_user = shop_identity(request, db, artist.id)
        allowed = has_order_cookie(request, artist.id, order_number) or (customer and order and order.customer_id == customer.id) or (portal_user and order and order.portal_user_id == portal_user.id)
        if not order or not allowed or order.payment_status == "paid":
            raise HTTPException(404)
        settings = db.get(ArtistShopCheckoutSettings, artist.id)
        if not is_paypal_ready(settings):
            raise HTTPException(422, "PayPal ist aktuell nicht verfügbar.")
        order.payment_method = "paypal"
        try:
            approval = _start_paypal_checkout(settings, site, order, request, db)
            return RedirectResponse(approval, status_code=303)
        except ValueError:
            order.payment_status = "payment_error"
            db.commit()
            return RedirectResponse(f"/@{site.slug}/shop/complete/{order.order_number}", status_code=303)

    @app.get("/@{slug}/shop/paypal/return")
    def shop_paypal_return(slug: str, request: Request, token: str = "", db=Depends(get_db)):
        site, artist = published_site(db, slug)
        order = db.query(ArtistShopOrder).filter_by(artist_id=artist.id, payment_reference=token).first()
        if not order:
            raise HTTPException(404)
        try:
            result = paypal_call(db.get(ArtistShopCheckoutSettings, artist.id), f"/v2/checkout/orders/{token}/capture", {})
            if result.get("status") == "COMPLETED":
                order.payment_status, order.order_status = "paid", "paid"
                db.commit()
                # Nach erfolgreicher PayPal-Bezahlung automatisch an Spreadconnect übermitteln (nur Vorkasse manuell!)
                if "shop_spreadconnect" in set(active_modules(db, artist.id)):
                    _submit_order_to_spreadconnect(db, artist.id, order)
            else:
                order.payment_status = "capture_pending"
                db.commit()
        except ValueError:
            order.payment_status = "payment_error"
            db.commit()
        root = site_root(request, site)
        response = RedirectResponse(f"{root}/shop/complete/{order.order_number}", status_code=303)
        set_order_cookie(response, artist.id, order.order_number)
        return response

    @app.get("/@{slug}/shop/paypal/cancel")
    def shop_paypal_cancel(slug: str, request: Request, token: str = "", db=Depends(get_db)):
        site, artist = published_site(db, slug)
        order = db.query(ArtistShopOrder).filter_by(artist_id=artist.id, payment_reference=token).first()
        if order:
            order.payment_status = "cancelled"
            db.commit()
            response = RedirectResponse(f"/@{site.slug}/shop/complete/{order.order_number}", status_code=303)
            set_order_cookie(response, artist.id, order.order_number)
            return response
        return RedirectResponse(f"/@{site.slug}/shop/cart", status_code=303)

    @app.get("/@{slug}/shop/complete/{order_number}", response_class=HTMLResponse)
    def shop_complete(slug: str, order_number: str, request: Request, db=Depends(get_db)):
        site, artist = published_site(db, slug)
        order = db.query(ArtistShopOrder).filter_by(artist_id=artist.id, order_number=order_number).first()
        customer, portal_user = shop_identity(request, db, artist.id)
        allowed = has_order_cookie(request, artist.id, order_number) or (customer and order and order.customer_id == customer.id) or (portal_user and order and order.portal_user_id == portal_user.id)
        if not order or not allowed:
            raise HTTPException(404)
        settings = db.get(ArtistShopCheckoutSettings, artist.id)
        retry_btn = ""
        if order.payment_status != "paid" and is_paypal_ready(settings):
            retry_btn = f'<form method="post" action="/@{e(site.slug)}/shop/paypal/retry/{e(order.order_number)}" style="margin:12px 0"><button class="button" type="submit">💳 Jetzt mit PayPal bezahlen</button></form>'
        if order.payment_method == "bank":
            payment = '<p>Deine Bestellung wurde angelegt. Bitte überweise den Rechnungsbetrag mit der Bestellnummer als Verwendungszweck an:</p><pre>' + e((settings.bank_details if settings else "") or "Die Bankverbindung wird dir separat mitgeteilt.") + '</pre>' + retry_btn
        elif order.payment_status == "paid":
            payment = '<p><strong>✅ Deine PayPal-Zahlung wurde erfolgreich abgeschlossen!</strong></p>'
        else:
            status_de = {"cancelled": "Abgebrochen", "payment_error": "Fehlgeschlagen", "awaiting_approval": "Noch nicht abgeschlossen", "capture_pending": "In Prüfung"}.get(order.payment_status, order.payment_status)
            payment = f'<p>PayPal-Zahlungsstatus: <strong>{e(status_de)}</strong>.</p>' + retry_btn
        inner = f'<div class="shop-card"><h2>Danke für deine Bestellung</h2><p>Bestellnummer: <strong>{e(order.order_number)}</strong> · Summe: <strong>{euro(order.total)}</strong></p>{payment}<p><a class="button" href="/@{e(site.slug)}/shop/invoice/{e(order.order_number)}">Rechnung öffnen</a></p></div>'
        return shop_shell(db, artist, f"/@{site.slug}", request, "Bestellung eingegangen", inner)

    @app.get("/@{slug}/shop/invoice/{order_number}")
    def shop_invoice(slug: str, order_number: str, request: Request, db=Depends(get_db)):
        site, artist = published_site(db, slug)
        order = db.query(ArtistShopOrder).filter_by(artist_id=artist.id, order_number=order_number).first()
        customer, portal_user = shop_identity(request, db, artist.id)
        if not order or not (has_order_cookie(request, artist.id, order_number) or (customer and order.customer_id == customer.id) or (portal_user and order.portal_user_id == portal_user.id)):
            raise HTTPException(404)
        return shop_invoice_response(stored_shop_invoice(db, artist, order), order.order_number)

    @app.post("/@{slug}/kontakt", response_class=HTMLResponse)
    async def public_artist_contact(slug: str, request: Request, db=Depends(get_db)):
        front_pages = base.metadata.tables.get("agency_front_pages")
        front = (db.execute(front_pages.select().where(front_pages.c.slug == slug.lower(), front_pages.c.published.is_(True))).mappings().first()
                 if front_pages is not None else None)
        if front is not None:
            result = await send_artist_contact(request, artist_key='front-' + str(front['id']), artist_name=front['name'],
                                               recipient=front.get('contact_email') or AGENCY_EMAIL)
            return JSONResponse({'message': result.message}, status_code=result.status_code)
        site, artist = published_site(db, slug)
        result = await send_artist_contact(
            request,
            artist_key=str(artist.id),
            artist_name=artist.name,
            recipient=site.contact_email or AGENCY_EMAIL,
            smtp_override=_resolve_artist_smtp(db, artist.id),
        )
        return artist_contact_page(db, site, artist, feedback=result.message, status=result.status_code, request=request)

    @app.get("/@{slug}/fotos/bild/{photo_id}")
    def public_gallery_photo(slug: str, photo_id: int, db=Depends(get_db)):
        _, artist = published_site(db, slug)
        if "fotos" not in set(active_modules(db, artist.id)):
            raise HTTPException(404)
        photo = (db.query(ArtistPhoto)
                 .join(ArtistPhotoAlbum, ArtistPhotoAlbum.id == ArtistPhoto.album_id)
                 .filter(ArtistPhoto.id == photo_id, ArtistPhoto.artist_id == artist.id, ArtistPhotoAlbum.published.is_(True))
                 .first())
        if not photo:
            raise HTTPException(404)
        path = artist_photos_dir() / photo.filename
        if not path.is_file():
            raise HTTPException(404)
        return FileResponse(path, media_type="image/webp", headers={"Cache-Control": "public, max-age=3600", "X-Content-Type-Options": "nosniff"})

    @app.get("/@{slug}/videos/item/{item_id}")
    def public_artist_video_item(slug: str, item_id: int, db=Depends(get_db)):
        _, artist = published_site(db, slug)
        item = db.query(ArtistWebsiteVideo).filter_by(id=item_id, artist_id=artist.id).first()
        if not item:
            raise HTTPException(404)
        if item.source_type == "sal_video" and SAL_VIDEO_ID_RE.fullmatch(item.sal_video_id):
            source = f"/SALVideos/embed/{item.sal_video_id.lower()}?interactive=1&details=1"
            kind = "sal_video"
        else:
            parsed = extract_video_source(item.source_url)
            source = parsed["embed_url"] or (parsed["source_url"] if parsed["source_type"] == "direct" else "")
            kind = parsed["source_type"]
        if not source:
            raise HTTPException(404)
        return JSONResponse({"title": item.title, "source": source, "kind": kind}, headers={"Cache-Control": "no-store"})

    @app.get("/@{slug}/videos/sal-thumb/{video_id}")
    def public_sal_video_thumb(slug: str, video_id: str, db=Depends(get_db)):
        _, artist = published_site(db, slug)
        if not SAL_VIDEO_ID_RE.fullmatch(video_id):
            raise HTTPException(404)
        linked = db.query(ArtistWebsiteVideo.id).filter_by(artist_id=artist.id, sal_video_id=video_id.lower()).first()
        if not linked:
            raise HTTPException(404)
        req = OutboundRequest(f"http://sal-videos:8000/api/videos/{video_id.lower()}/thumbnail")
        try:
            with build_opener().open(req, timeout=6) as resp:
                ct = resp.headers.get("Content-Type", "image/jpeg")
                data = resp.read(2 * 1024 * 1024)
            return Response(data, media_type=ct, headers={"Cache-Control": "public, max-age=600", "X-Content-Type-Options": "nosniff"})
        except Exception:
            raise HTTPException(404)

    @app.get("/@{slug}/videos/sal-media/{video_id}")
    async def public_sal_video_media(slug: str, video_id: str, request: Request, db=Depends(get_db)):
        _, artist = published_site(db, slug)
        if not SAL_VIDEO_ID_RE.fullmatch(video_id):
            raise HTTPException(404)
        linked = db.query(ArtistWebsiteVideo.id).filter_by(artist_id=artist.id, sal_video_id=video_id.lower()).first()
        if not linked:
            raise HTTPException(404)
        headers = {}
        if request.headers.get("range"):
            headers["Range"] = request.headers["range"]
        client = httpx.AsyncClient(timeout=httpx.Timeout(30.0, read=120.0), trust_env=False)
        try:
            upstream = await client.send(
                client.build_request("GET", f"http://sal-videos:8000/media/{video_id.lower()}", headers=headers),
                stream=True,
            )
        except httpx.HTTPError:
            await client.aclose()
            raise HTTPException(502, "SAL Videos nicht erreichbar.")
        if upstream.status_code not in {200, 206}:
            await upstream.aclose()
            await client.aclose()
            raise HTTPException(upstream.status_code if upstream.status_code in {404, 416} else 502)
        out_headers = {"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"}
        for h in ("content-length", "content-range", "accept-ranges"):
            if h in upstream.headers:
                out_headers[h.title()] = upstream.headers[h]
        media_type = upstream.headers.get("content-type", "video/mp4")

        async def _stream():
            try:
                async for chunk in upstream.aiter_bytes(chunk_size=65536):
                    yield chunk
            finally:
                await upstream.aclose()
                await client.aclose()

        return StreamingResponse(_stream(), status_code=upstream.status_code, media_type=media_type, headers=out_headers)

    @app.get("/@{slug}/sal-music/cover/{track_id}")
    def public_sal_music_cover(slug: str, track_id: int, db=Depends(get_db)):
        _, artist = published_site(db, slug)
        if "musik" not in set(active_modules(db, artist.id)):
            raise HTTPException(404)
        base_url, key, source = _sal_music_api_cfg()
        if not base_url or not key or not source:
            raise HTTPException(404)
        url = f"{base_url}/api/agency/v1/{source}/artists/{artist.id}/catalog/tracks/{track_id}/cover"
        try:
            with httpx.Client(timeout=10.0, trust_env=False, follow_redirects=True) as client:
                resp = client.get(url, headers={"Authorization": "Bearer " + key})
            if resp.status_code != 200 or not resp.content:
                raise HTTPException(404)
            ct = (resp.headers.get("content-type") or "image/webp").split(";", 1)[0].strip()
            return Response(resp.content[:5 * 1024 * 1024], media_type=ct, headers={"Cache-Control": "public, max-age=3600", "X-Content-Type-Options": "nosniff"})
        except HTTPException:
            raise
        except Exception as exc:
            logging.getLogger(__name__).warning("SAL Music cover fetch failed (artist=%s, track=%s): %s", artist.id, track_id, exc)
            raise HTTPException(404)

    @app.get("/@{slug}/sal-music/stream/{track_id}")
    async def public_sal_music_stream(slug: str, track_id: int, request: Request, db=Depends(get_db)):
        _, artist = published_site(db, slug)
        if "musik" not in set(active_modules(db, artist.id)):
            raise HTTPException(404)
        base_url, key, source = _sal_music_api_cfg()
        if not base_url or not key or not source:
            raise HTTPException(404)
        url = f"{base_url}/api/agency/v1/{source}/artists/{artist.id}/catalog/tracks/{track_id}/stream"
        headers = {"Authorization": "Bearer " + key}
        if request.headers.get("range"):
            headers["Range"] = request.headers["range"]
        client = httpx.AsyncClient(timeout=httpx.Timeout(30.0, read=120.0), trust_env=False)
        try:
            upstream = await client.send(client.build_request("GET", url, headers=headers), stream=True)
        except httpx.HTTPError:
            await client.aclose()
            raise HTTPException(502, "SAL Music nicht erreichbar.")
        if upstream.status_code not in {200, 206}:
            await upstream.aclose()
            await client.aclose()
            raise HTTPException(upstream.status_code if upstream.status_code in {404, 416} else 502)
        out_headers = {"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"}
        for h in ("content-length", "content-range", "accept-ranges"):
            if h in upstream.headers:
                out_headers[h.title()] = upstream.headers[h]
        media_type = upstream.headers.get("content-type", "audio/mpeg")

        async def _stream():
            try:
                async for chunk in upstream.aiter_bytes(chunk_size=65536):
                    yield chunk
            finally:
                await upstream.aclose()
                await client.aclose()

        return StreamingResponse(_stream(), status_code=upstream.status_code, media_type=media_type, headers=out_headers)

    @app.get("/@{slug}/fotos/album-cover/{album_id}")
    def public_album_cover(slug: str, album_id: int, db=Depends(get_db)):
        _, artist = published_site(db, slug)
        if "fotos" not in set(active_modules(db, artist.id)):
            raise HTTPException(404)
        album = db.get(ArtistPhotoAlbum, album_id)
        if not album or album.artist_id != artist.id or not album.published or not album.cover_filename:
            raise HTTPException(404)
        path = artist_photos_dir() / album.cover_filename
        if not path.is_file():
            raise HTTPException(404)
        return FileResponse(path, media_type="image/webp", headers={"Cache-Control": "public, max-age=3600", "X-Content-Type-Options": "nosniff"})

    @app.get("/@{slug}/fotos/photo/{photo_id}.json")
    def public_gallery_photo_json(slug: str, photo_id: int, db=Depends(get_db)):
        site, artist = published_site(db, slug)
        if "fotos" not in set(active_modules(db, artist.id)):
            raise HTTPException(404)
        row = (db.query(ArtistPhoto, ArtistPhotoAlbum)
               .join(ArtistPhotoAlbum, ArtistPhotoAlbum.id == ArtistPhoto.album_id)
               .filter(ArtistPhoto.id == photo_id, ArtistPhoto.artist_id == artist.id, ArtistPhotoAlbum.published.is_(True))
               .first())
        if not row:
            raise HTTPException(404)
        photo, album = row
        return JSONResponse({
            "id": photo.id,
            "src": f"/@{site.slug}/fotos/bild/{photo.id}",
            "caption": photo.caption or album.title,
            "album_title": album.title,
            "created_at": photo.created_at,
        }, headers={"Cache-Control": "no-store"})

    @app.get("/@{slug}/videos/cat-cover/{cat_id}")
    def public_video_cat_cover(slug: str, cat_id: int, db=Depends(get_db)):
        _, artist = published_site(db, slug)
        cat = db.get(ArtistVideoCategory, cat_id)
        if not cat or cat.artist_id != artist.id or not cat.cover_filename:
            raise HTTPException(404)
        path = artist_photos_dir() / cat.cover_filename
        if not path.is_file():
            raise HTTPException(404)
        return FileResponse(path, media_type="image/webp", headers={"Cache-Control": "public, max-age=3600", "X-Content-Type-Options": "nosniff"})

    @app.get("/@{slug}/shop/product/{product_id}/image")
    def public_shop_product_image(slug: str, product_id: int, db=Depends(get_db)):
        _, artist = published_site(db, slug)
        product = db.get(ArtistShopProduct, product_id)
        if not product or product.artist_id != artist.id or not product.active or not product.image:
            raise HTTPException(404)
        return Response(product.image, media_type="image/webp", headers={"Cache-Control": "public, max-age=3600", "X-Content-Type-Options": "nosniff"})

    ext_services = install_artist_website_extensions(
        app, get_db, website_manager, current_user, workspace, render_public, Artist, ArtistWebsite,
    )
    try:
        from modules.artist_website_ext.account_menu import register_account_menu_routes
        register_account_menu_routes(app, get_db, current_user, website_manager, workspace, render_public, Artist, ArtistWebsite)
    except Exception:
        logging.getLogger(__name__).exception("register_account_menu_routes failed")

    @app.get("/@{slug}/{page}", response_class=HTMLResponse)
    @app.get("/@{slug}/{page}/", response_class=HTMLResponse)
    def public_artist_subpage(slug: str, page: str, request: Request, q: str = "", category: str = "",
                              album: str = "", kategorie: str = "", db=Depends(get_db)):
        front_pages = base.metadata.tables.get("agency_front_pages")
        front = (db.execute(front_pages.select().where(front_pages.c.slug == slug.lower(), front_pages.c.published.is_(True))).mappings().first()
                 if front_pages is not None else None)
        if front is not None:
            sections_table = base.metadata.tables.get("agency_front_page_sections")
            item = (db.execute(sections_table.select().where(
                sections_table.c.front_page_id == front["id"], sections_table.c.slug == page
            )).mappings().first() if sections_table is not None else None)
            if not item or not item.get("visible"):
                raise HTTPException(404)
            if item.get("private"):
                viewer = current_user(request, db)
                if not viewer or viewer.role != "admin":
                    return HTMLResponse('<h1>Anmeldung erforderlich</h1><p>Diese Seite ist nur für Administratoren zugänglich.</p><p><a href="/">Zum Portal anmelden</a></p>', status_code=401)
            visible = db.execute(sections_table.select().where(
                sections_table.c.front_page_id == front["id"], sections_table.c.visible.is_(True)
            ).order_by(sections_table.c.sort_order, sections_table.c.id)).mappings().all()
            nav = ''.join(f'<a href="/@{e(front["slug"] if entry["slug"] == "startseite" else front["slug"] + "/" + entry["slug"])}">{e(entry["title"])}</a>'
                          for entry in visible if not entry.get("private"))
            copy = formatted_html(item.get("body") or "")
            header = front.get("header_filename") or ""
            header_html = f'<img src="/uploads/{e(header)}" alt="" style="width:100%;max-height:360px;object-fit:cover;border-radius:12px">' if header else ''
            content = f'<nav style="display:flex;flex-wrap:wrap;gap:14px;margin:0 0 24px">{nav}</nav>{header_html}<section class="subpage"><h1>{e(item["title"])}</h1><div class="rich-text">{copy}</div></section>'
            return public_page(SimpleNamespace(name=front["name"]), "/@" + front["slug"], content,
                               title=item["title"] + " · " + front["name"], description=front.get("description") or "",
                               logo=("/uploads/" + front["logo_filename"]) if front.get("logo_filename") else "", menu_order=(),
                               extra_style='' if front.get('style_variant') == 'classic' else FRONT_CORPORATE_STYLE, contact_popup=front_contact_popup(front))
        site, artist = published_site(db, slug)
        root = site_root(request, site)
        from modules.artist_website_ext.common import (
            ensure_all_extension_tables,
            get_effective_page_label,
            get_effective_page_slug,
            resolve_page_key_for_slug,
        )
        try:
            ensure_all_extension_tables(db)
        except Exception:
            try:
                db.rollback()
            except Exception:
                pass
        try:
            resolved_key = resolve_page_key_for_slug(db, artist.id, page)
        except Exception:
            try:
                db.rollback()
            except Exception:
                pass
            resolved_key = page if page in {"geschichte", "musik", "videos", "fotos", "kontakt", "shop", "news", "kummerkasten", "forum"} else None
        if resolved_key == "kummerkasten":
            eff_kk = get_effective_page_slug(db, artist.id, "kummerkasten")
            if page.lower() != eff_kk:
                return RedirectResponse(f"{root}/{eff_kk}", status_code=308)
            from modules.artist_website_ext.kummerkasten import render_public_kummerkasten_for_artist
            return render_public_kummerkasten_for_artist(db, site, artist, request)
        if resolved_key == "forum":
            eff_fo = get_effective_page_slug(db, artist.id, "forum")
            if page.lower() != eff_fo:
                return RedirectResponse(f"{root}/{eff_fo}", status_code=308)
            from modules.artist_website_ext.forum import render_public_forum_for_artist
            return render_public_forum_for_artist(db, site, artist, request)
        if resolved_key == "news":
            eff_nw = get_effective_page_slug(db, artist.id, "news")
            _np_svc = ext_services.get("news_pro") if isinstance(ext_services, dict) else None
            if _np_svc and _np_svc["is_enabled"](db, artist.id):
                if page.lower() != eff_nw:
                    return RedirectResponse(f"{root}/{eff_nw}/", status_code=308)
                return _np_svc["serve_index"](site.slug, request)
        if resolved_key not in {"geschichte", "musik", "videos", "fotos", "kontakt", "shop"}:
            _np_svc = ext_services.get("news_pro") if isinstance(ext_services, dict) else None
            np_resp = _np_svc["serve_post_if_exists"](db, site.slug, artist.id, page, request) if _np_svc else None
            if np_resp is not None:
                return np_resp
            raise HTTPException(404)
        page_key = resolved_key
        eff_slug = get_effective_page_slug(db, artist.id, page_key)
        if slug != site.slug or page.lower() != eff_slug:
            qs = request.url.query
            dest = f"{root}/{eff_slug}" + (f"?{qs}" if qs else "")
            return RedirectResponse(dest, status_code=308)
        if page_key not in set(active_modules(db, artist.id)):
            raise HTTPException(404)
        page = page_key
        if page == "kontakt":
            return artist_contact_page(db, site, artist, request=request)
        if page == "fotos":
            albums = (db.query(ArtistPhotoAlbum).filter_by(artist_id=artist.id, published=True)
                      .order_by(ArtistPhotoAlbum.position, ArtistPhotoAlbum.id.desc()).all())
            photos_by_album = {}
            for p in (db.query(ArtistPhoto).filter_by(artist_id=artist.id)
                      .order_by(ArtistPhoto.position, ArtistPhoto.id.desc()).all()):
                photos_by_album.setdefault(p.album_id, []).append(p)
            selected_album = None
            if album.strip().isdigit():
                aid = int(album.strip())
                selected_album = next((a for a in albums if a.id == aid), None)
            if selected_album is not None:
                a_photos = photos_by_album.get(selected_album.id, [])
                tiles = []
                for p in a_photos:
                    img_src = f"{root}/fotos/bild/{p.id}"
                    ajax_url = f"{root}/fotos/photo/{p.id}.json"
                    cap = p.caption or selected_album.title
                    cap_html = f'<span>{e(p.caption)}</span>' if p.caption else ''
                    tiles.append(
                        f'<button type="button" class="photo-tile" data-gallery-item data-src="{e(img_src)}" '
                        f'data-ajax-url="{e(ajax_url)}" data-caption="{e(cap)}">'
                        f'<img src="{e(img_src)}" alt="{e(cap)}" loading="lazy">{cap_html}</button>'
                    )
                lightbox = (
                    '<div class="photo-lightbox" data-photo-lightbox hidden role="dialog" aria-modal="true" aria-label="Foto-Ansicht">'
                    '<div class="photo-lightbox-inner"><img data-lb-img src="" alt="">'
                    '<div class="photo-lightbox-bar"><span data-lb-caption></span>'
                    '<div class="photo-lightbox-controls"><span data-lb-count style="align-self:center;opacity:.8"></span>'
                    '<button type="button" data-lb-prev aria-label="Vorheriges Foto">◀</button>'
                    '<button type="button" data-lb-next aria-label="Nächstes Foto">▶</button>'
                    '<button type="button" data-lb-close aria-label="Schließen">✕</button></div></div></div></div>'
                )
                desc_html = f'<p class="photo-album-desc">{e(selected_album.description)}</p>' if selected_album.description else ''
                grid_part = f'<div class="photo-gallery-grid">{"".join(tiles)}</div>' if tiles else '<p class="contact-intro">Dieses Album enthält noch keine Bilder.</p>'
                body = (
                    '<div class="subpage">'
                    f'<div class="media-back-row"><a class="media-back-btn" href="{root}/fotos">← Zurück zu den Alben</a></div>'
                    f'<h1>{e(selected_album.title)}</h1>{desc_html}{grid_part}</div>' + (lightbox if tiles else "")
                )
                return render_public(db, artist, root, body, page="fotos", title=f"{selected_album.title} · Fotos · {artist.name}")

            # 1. Stufe: Nur Foto-Alben als Grid (festgelegtes Cover oder zufälliges Foto aus dem Album)
            folder_cards = []
            for alb in albums:
                a_photos = photos_by_album.get(alb.id, [])
                if not a_photos and not alb.cover_filename:
                    continue
                if alb.cover_filename:
                    cov_src = f"{root}/fotos/album-cover/{alb.id}"
                elif a_photos:
                    picked = random.choice(a_photos)
                    cov_src = f"{root}/fotos/bild/{picked.id}"
                else:
                    cov_src = ""
                thumb_html = f'<img src="{e(cov_src)}" alt="{e(alb.title)}" loading="lazy">' if cov_src else '<span aria-hidden="true">📷</span>'
                desc_p = f'<p>{e(alb.description[:120])}</p>' if alb.description else ''
                folder_cards.append(
                    f'<a class="media-folder-card" href="{root}/fotos?album={alb.id}">'
                    f'<div class="media-folder-thumb">{thumb_html}<span class="media-folder-count">{len(a_photos)} Foto{"s" if len(a_photos) != 1 else ""}</span></div>'
                    f'<div class="media-folder-body"><h2>{e(alb.title)}</h2>{desc_p}</div></a>'
                )
            empty_gal = '<p class="contact-intro">Aktuell sind noch keine Foto-Alben veröffentlicht.</p>'
            body = f'<div class="subpage"><h1>Fotos</h1>' + (f'<div class="media-folder-grid">{"".join(folder_cards)}</div>' if folder_cards else empty_gal) + '</div>'
            return render_public(db, artist, root, body, page="fotos")
        if page == "shop":
            cat_list = (db.query(ArtistShopCategory).filter_by(artist_id=artist.id)
                        .order_by(ArtistShopCategory.position, ArtistShopCategory.name, ArtistShopCategory.id).all())
            categories = {c.id: c.name for c in cat_list}
            prod_q = db.query(ArtistShopProduct).filter_by(artist_id=artist.id, active=True)
            active_cat = int(category) if category.strip().isdigit() else 0
            if active_cat and active_cat in categories:
                prod_q = prod_q.filter(ArtistShopProduct.category_id == active_cat)
            products = prod_q.order_by(ArtistShopProduct.article_number.desc()).all()
            q_clean = q.strip().lower()
            if q_clean:
                products = [p for p in products if q_clean in p.name.lower() or q_clean in (p.description or "").lower()]
            pills = [f'<a class="shop-filter-pill{" is-active" if not active_cat else ""}" href="{root}/shop">Alle</a>']
            for c in cat_list:
                pills.append(f'<a class="shop-filter-pill{" is-active" if active_cat == c.id else ""}" href="{root}/shop?category={c.id}">{e(c.name)}</a>')
            search_form = (
                f'<form class="shop-search-form" method="get" action="{root}/shop">'
                + (f'<input type="hidden" name="category" value="{active_cat}">' if active_cat else '')
                + f'<input type="search" name="q" value="{e(q)}" placeholder="Artikel suchen …">'
                '<button class="button" type="submit" style="padding:7px 12px">Suchen</button></form>'
            )
            filter_bar = f'<div class="shop-filter-bar">{"".join(pills)}{search_form}</div>'
            card_parts = []
            for product in products:
                img_html = ""
                if product.image:
                    img_html = f'<img class="shop-product-img" src="{root}/shop/product/{product.id}/image" alt="{e(product.name)}" loading="lazy">'
                elif product.external_image_url and https_link(product.external_image_url):
                    img_html = f'<img class="shop-product-img" src="{e(product.external_image_url)}" alt="{e(product.name)}" loading="lazy">'
                out_of_stock = product.stock is not None and product.stock <= 0
                stock_html = ""
                if product.stock is not None:
                    stock_html = '<span class="shop-stock-badge out">Ausverkauft</span>' if out_of_stock else f'<span class="shop-stock-badge">{product.stock} verfügbar</span>'
                buy_btn = (
                    '<button class="button" type="button" disabled style="opacity:.5;cursor:not-allowed">Aktuell ausverkauft</button>'
                    if out_of_stock else
                    f'<form method="post" action="{root}/shop/cart/add"><input type="hidden" name="product_id" value="{product.id}"><input type="hidden" name="quantity" value="1"><button class="button">In den Warenkorb</button></form>'
                )
                desc_html = format_product_description(product.description or "")
                card_parts.append(
                    f'<article class="shop-product">{img_html}<small>{e(categories.get(product.category_id, "Artikel"))}</small>'
                    f'<h2>{e(product.name)}</h2>{stock_html}{desc_html}'
                    f'<strong>{euro(product.price or 0)}</strong>{buy_btn}</article>'
                )
            cards = "".join(card_parts)
            content = filter_bar + ('<div class="shop-grid">' + cards + '</div>' if cards else '<div class="shop-card"><p>Aktuell sind keine passenden Artikel verfügbar.</p></div>')
            return shop_shell(db, artist, root, request, "Shop", content)
        saved_page = db.get(WebsitePage, (artist.id, page))
        copy = page_body(db, artist.id, page, saved_page)
        rich_text = f'<div class="rich-text">{copy}</div>' if copy else ""
        extra = ""
        if page == "musik":
            extra = music_content(db, artist, site, root=root)
        elif page == "videos":
            vid_cats = (db.query(ArtistVideoCategory).filter_by(artist_id=artist.id)
                        .order_by(ArtistVideoCategory.position, ArtistVideoCategory.name, ArtistVideoCategory.id).all())
            vid_cat_map = {c.id: c for c in vid_cats}
            site_videos = (db.query(ArtistWebsiteVideo).filter_by(artist_id=artist.id)
                           .order_by(ArtistWebsiteVideo.position, ArtistWebsiteVideo.id.desc()).all())

            def _render_video_cards(vlist):
                out_cards = []
                for v in vlist:
                    player_html = ""
                    if v.source_type == "sal_video" and v.sal_video_id:
                        player_html = (
                            f'<iframe class="sal-video-embed-frame" '
                            f'src="/SALVideos/embed/{e(v.sal_video_id)}?interactive=1" '
                            f'title="{e(v.title)}" loading="lazy" allowfullscreen></iframe>'
                        )
                    else:
                        parsed = extract_video_source(v.source_url)
                        if parsed["embed_url"]:
                            player_html = f'<iframe src="{e(parsed["embed_url"])}" title="{e(v.title)}" loading="lazy" allowfullscreen></iframe>'
                        elif parsed["source_type"] == "direct":
                            player_html = f'<video src="{e(v.source_url)}" controls playsinline preload="metadata" aria-label="{e(v.title)}"></video>'
                    if player_html:
                        out_cards.append(f'<article class="video-card">{player_html}<div class="video-card-title">{e(v.title)}</div></article>')
                return f'<div class="artist-videos">{"".join(out_cards)}</div>' if out_cards else '<p class="contact-intro">In dieser Kategorie sind noch keine Videos vorhanden.</p>'

            def _video_thumb_url(v):
                if v.source_type == "sal_video" and v.sal_video_id:
                    return f"{root}/videos/sal-thumb/{e(v.sal_video_id)}"
                parsed = extract_video_source(v.source_url)
                if parsed["source_type"] == "youtube" and "/embed/" in parsed["embed_url"]:
                    yt_id = parsed["embed_url"].rsplit("/", 1)[-1]
                    return f"https://i.ytimg.com/vi/{yt_id}/hqdefault.jpg"
                return ""

            if vid_cats and kategorie.strip() != "":
                # 2. Stufe: Ausgewählte Video-Kategorie -> Zurück-Button + Videos als Grid
                chosen_cat_id = int(kategorie.strip()) if kategorie.strip().isdigit() else -1
                if chosen_cat_id == 0:
                    cat_title = "Weitere Videos"
                    filtered_v = [v for v in site_videos if not v.category_id or v.category_id not in vid_cat_map]
                elif chosen_cat_id in vid_cat_map:
                    cat_title = vid_cat_map[chosen_cat_id].name
                    filtered_v = [v for v in site_videos if v.category_id == chosen_cat_id]
                else:
                    raise HTTPException(404)
                tiles = []
                for video in filtered_v:
                    thumb = _video_thumb_url(video)
                    image = f'<img src="{e(thumb)}" alt="" loading="lazy">' if thumb else ""
                    tiles.append(
                        f'<button type="button" class="media-folder-card artist-video-tile" '
                        f'data-artist-video="{e(root)}/videos/item/{video.id}" aria-haspopup="dialog">'
                        f'<span class="media-folder-thumb">{image}<span class="artist-video-play" aria-hidden="true">▶</span></span>'
                        f'<span class="media-folder-body">{e(video.title or "Video")}</span></button>'
                    )
                grid = f'<div class="media-folder-grid">{"".join(tiles)}</div>' if tiles else (
                    '<p class="contact-intro">In dieser Kategorie sind noch keine Videos vorhanden.</p>'
                )
                body = (
                    '<div class="subpage">'
                    f'<div class="media-back-row"><a class="media-back-btn" href="{root}/videos">← Zurück zu den Kategorien</a></div>'
                    f'<h1>{e(cat_title)}</h1>{grid}</div>'
                    '<dialog class="artist-video-dialog" data-artist-video-dialog aria-labelledby="artist-video-title">'
                    '<header class="artist-video-dialog-header"><h2 id="artist-video-title">Video</h2>'
                    '<form method="dialog"><button aria-label="Video schließen">✕</button></form></header>'
                    '<p role="status" hidden></p><div data-artist-video-player></div></dialog>'
                )
                return render_public(db, artist, root, body, page="videos", title=f"{cat_title} · Videos · {artist.name}")

            if vid_cats:
                # 1. Stufe: Nur Video-Kategorien als Grid mit Vorschaubild (festgelegt oder zufällig)
                vids_by_cat = {}
                uncat = []
                for v in site_videos:
                    if v.category_id and v.category_id in vid_cat_map:
                        vids_by_cat.setdefault(v.category_id, []).append(v)
                    else:
                        uncat.append(v)
                folder_cards = []
                for c in vid_cats:
                    c_vids = vids_by_cat.get(c.id, [])
                    if c.cover_filename:
                        cov_src = f"{root}/videos/cat-cover/{c.id}"
                    else:
                        thumbs = [_video_thumb_url(v) for v in c_vids]
                        thumbs = [t for t in thumbs if t]
                        cov_src = random.choice(thumbs) if thumbs else ""
                    thumb_html = f'<img src="{e(cov_src)}" alt="{e(c.name)}" loading="lazy">' if cov_src else '<span aria-hidden="true">🎬</span>'
                    folder_cards.append(
                        f'<a class="media-folder-card" href="{root}/videos?kategorie={c.id}">'
                        f'<div class="media-folder-thumb">{thumb_html}<span class="media-folder-count">{len(c_vids)} Video{"s" if len(c_vids) != 1 else ""}</span></div>'
                        f'<div class="media-folder-body"><h2>{e(c.name)}</h2></div></a>'
                    )
                if uncat:
                    thumbs = [t for t in (_video_thumb_url(v) for v in uncat) if t]
                    cov_src = random.choice(thumbs) if thumbs else ""
                    thumb_html = f'<img src="{e(cov_src)}" alt="Weitere Videos" loading="lazy">' if cov_src else '<span aria-hidden="true">🎬</span>'
                    folder_cards.append(
                        f'<a class="media-folder-card" href="{root}/videos?kategorie=0">'
                        f'<div class="media-folder-thumb">{thumb_html}<span class="media-folder-count">{len(uncat)} Video{"s" if len(uncat) != 1 else ""}</span></div>'
                        '<div class="media-folder-body"><h2>Weitere Videos</h2></div></a>'
                    )
                structured = f'<div class="media-folder-grid">{"".join(folder_cards)}</div>'
            else:
                structured = _render_video_cards(site_videos) if site_videos else ""
            legacy = video_section(saved_page.video_urls) if saved_page and saved_page.video_urls else ""
            extra = structured + legacy
        custom_heading = get_effective_page_label(db, artist.id, page, PAGES[page])
        body = f'<div class="subpage"><h1>{e(custom_heading)}</h1>{rich_text}{extra}</div>'
        return render_public(db, artist, root, body, page=page, title=f"{custom_heading} · {artist.name}")

    return Websites()
