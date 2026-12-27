"""Gemeinsame Basis für alle integrierten Künstler-Website-Erweiterungen (DB, CSS, Einheitliches Menü, Banner, Live & Konto)."""
import html
import json
import os
import re
import secrets
import time
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from fastapi import Request
from sqlalchemy import text

UPLOADS_ROOT = Path(os.getenv("SAL_UPLOADS_DIR", "/app/uploads")).resolve()
HIDDEN_CLOUD_FOLDER = ".KuenstlerWebsite"
ALLOWED_IMG_EXTS = {".jpg", ".jpeg", ".png", ".webp", ".gif"}
MAX_IMG_BYTES = 10 * 1024 * 1024
SAL_VIDEOS_INTERNAL = os.getenv("SAL_VIDEOS_INTERNAL_URL", "http://sal-videos:8000").rstrip("/")

STANDARD_PAGES = [
    ("startseite", "Startseite", ""),
    ("news", "News", "/news"),
    ("geschichte", "Meine Geschichte", "/geschichte"),
    ("fotos", "Fotos", "/fotos"),
    ("musik", "Musik", "/musik"),
    ("videos", "Videos", "/videos"),
    ("shop", "Shop", "/shop"),
    ("kontakt", "Kontakt", "/kontakt"),
    ("impressum", "Impressum", "/impressum"),
]
STANDARD_PAGE_MAP = {k: (lbl, suffix) for k, lbl, suffix in STANDARD_PAGES}

_LIVE_CACHE: Dict[str, Dict[str, Any]] = {}
_LIVE_CACHE_TTL = 15.0

EXTENSIONS_PUBLIC_CSS = """
/* === Header-Banner (Facebook-Style) === */
.site-nav.has-header-banner .brand{display:none !important}
.site-nav.has-header-banner{justify-content:center !important}
.sal-hb-hero{position:relative;margin:8px 0 14px}
.sal-hb-cover{position:relative;width:100%;height:var(--sal-hb-h,280px);border-radius:18px;overflow:hidden;border:1px solid rgba(255,255,255,0.12);background:#0f172a;box-shadow:0 16px 40px rgba(0,0,0,0.35)}
.sal-hb-cover img{width:100%;height:100%;object-fit:cover;object-position:center var(--sal-hb-focal,center);display:block}
.sal-hb-cover::after{content:"";position:absolute;inset:0;background:linear-gradient(180deg,rgba(11,15,28,0.05) 35%,rgba(11,15,28,0.72) 100%);pointer-events:none}
.sal-hb-overlay{position:relative;z-index:2;display:flex;align-items:flex-end;gap:18px;padding:0 24px;margin-top:-66px}
.sal-hb-logo-link{width:132px;height:132px;border-radius:var(--sal-hb-rad,999px);overflow:hidden;flex:none;border:4px solid #161426;background:#1e1b33;box-shadow:0 12px 30px rgba(0,0,0,0.55);display:block}
.sal-hb-logo-link img{width:100%;height:100%;object-fit:cover;display:block}
.sal-hb-meta{padding-bottom:8px;min-width:0}
.sal-hb-meta strong{display:block;font-size:clamp(20px,3vw,28px);line-height:1.15;color:#fff;text-shadow:0 2px 10px rgba(0,0,0,0.55)}
.sal-hb-meta span{display:block;margin-top:4px;font-size:13.5px;color:rgba(248,250,252,0.82)}
@media(max-width:680px){
  .sal-hb-cover{height:var(--sal-hb-hmob,180px);border-radius:14px}
  .sal-hb-overlay{padding:0 14px;margin-top:-46px;gap:12px}
  .sal-hb-logo-link{width:92px;height:92px;border-width:3px}
}

/* === SAL Videos Live-Stream & Facebook-Style LIVE-Logo === */
@keyframes salLivePulse{
  0%,100%{box-shadow:0 0 0 0 rgba(239,68,68,0.72),0 10px 26px rgba(0,0,0,0.55)}
  50%{box-shadow:0 0 0 8px rgba(239,68,68,0),0 10px 26px rgba(0,0,0,0.55)}
}
.sal-hb-logo-link.is-live-ring{border:4px solid #ef4444 !important;position:relative !important;overflow:visible !important;animation:salLivePulse 1.8s infinite}
.sal-hb-logo-link.is-live-ring img{border-radius:inherit}
.sal-live-logo-pill{position:absolute;left:50%;bottom:-10px;transform:translateX(-50%);background:#ef4444;color:#fff;font-size:11px;font-weight:900;letter-spacing:.08em;padding:2px 9px;border-radius:999px;border:2px solid #161426;line-height:1.25;white-space:nowrap;z-index:5;box-shadow:0 4px 12px rgba(239,68,68,0.55)}
.site-nav .brand.is-live-brand img{border:2.5px solid #ef4444 !important;box-shadow:0 0 0 3px rgba(239,68,68,0.28)}
.sal-nav-live-pill{display:inline-flex;align-items:center;gap:4px;margin-left:8px;padding:2px 8px;border-radius:999px;background:#ef4444;color:#fff;font-size:10.5px;font-weight:900;letter-spacing:.06em}
.sal-live-stage{margin:10px auto 30px;width:100%;max-width:1280px;border-radius:18px;overflow:hidden;border:1px solid rgba(239,68,68,0.45);background:linear-gradient(180deg,rgba(239,68,68,0.12),rgba(15,23,42,0.85));box-shadow:0 18px 44px rgba(0,0,0,0.42)}
.sal-live-stage-head{display:flex;justify-content:space-between;align-items:center;gap:12px;flex-wrap:wrap;padding:13px 18px;background:rgba(15,23,42,0.88);border-bottom:1px solid rgba(255,255,255,0.1)}
.sal-live-dot{display:inline-block;width:10px;height:10px;border-radius:999px;background:#ef4444;box-shadow:0 0 10px #ef4444;margin-right:7px}
.sal-live-frame-wrap{position:relative;width:100%;height:660px;background:#020617}
.sal-live-frame-wrap iframe{width:100%;height:100%;border:0;display:block}
@media(max-width:720px){.sal-live-frame-wrap{height:460px}}

/* === News & Blog Pro === */
.np-wrap{max-width:960px;margin:0 auto;padding:12px 0 44px}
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
.np-comments{margin-top:26px}
.np-comment-card{background:rgba(255,255,255,0.04);border:1px solid rgba(255,255,255,0.11);border-radius:14px;padding:14px 16px;margin-bottom:10px}
.np-comment-card.is-artist{border-left:3px solid #38bdf8;background:rgba(56,189,248,0.07)}
.np-comment-form{background:rgba(255,255,255,0.04);border:1px solid rgba(255,255,255,0.12);border-radius:14px;padding:18px;margin-top:16px}
.np-comment-form label{display:flex;flex-direction:column;gap:5px;font-size:13px;font-weight:700}
.np-comment-form input,.np-comment-form textarea{width:100%;padding:10px 12px;border-radius:10px;border:1px solid rgba(255,255,255,0.18);background:rgba(15,23,42,0.65);color:inherit;font:inherit}
.np-ok{padding:12px 15px;border-radius:12px;background:rgba(34,197,94,0.18);border:1px solid rgba(34,197,94,0.45);margin-bottom:14px;font-weight:700}

/* === Kummerkasten === */
.kk-section{max-width:820px;margin:0 auto;padding:12px 0 36px}
.kk-box{background:rgba(255,255,255,0.04);border:1px solid rgba(255,255,255,0.12);border-radius:16px;padding:22px;margin-bottom:22px}
.kk-grid{display:grid;grid-template-columns:1fr 1fr;gap:12px}
@media(max-width:640px){.kk-grid{grid-template-columns:1fr}}
.kk-box label{display:flex;flex-direction:column;gap:5px;font-size:13px;font-weight:700}
.kk-box input,.kk-box select,.kk-box textarea{width:100%;padding:10px 12px;border-radius:10px;border:1px solid rgba(255,255,255,0.18);background:rgba(15,23,42,0.65);color:inherit;font:inherit}
.kk-chips{display:flex;gap:8px;flex-wrap:wrap;margin-bottom:16px}
.kk-chip{padding:6px 13px;border-radius:999px;border:1px solid rgba(255,255,255,0.18);text-decoration:none;color:inherit;font-size:12.5px;font-weight:700}
.kk-chip.is-active{background:var(--accent,#f6b488);color:#111;border-color:transparent}
.kk-card{background:rgba(255,255,255,0.04);border:1px solid rgba(255,255,255,0.11);border-radius:14px;padding:16px 18px;margin-bottom:12px}
.kk-card-head{display:flex;justify-content:space-between;align-items:center;gap:8px;margin-bottom:8px}
.kk-tag{padding:3px 10px;border-radius:999px;font-size:11.5px;font-weight:700;background:rgba(246,180,136,0.18);color:var(--accent,#f6b488)}
.kk-q{white-space:pre-wrap;line-height:1.55;font-size:14.5px}
.kk-a{margin-top:12px;padding:12px 14px;border-radius:10px;background:rgba(34,197,94,0.12);border-left:3px solid #22c55e;white-space:pre-wrap;line-height:1.55;font-size:14px}
.kk-ok{padding:12px 15px;border-radius:12px;background:rgba(34,197,94,0.18);border:1px solid rgba(34,197,94,0.45);margin-bottom:16px;font-weight:700}

/* === Mini-Forum === */
.af-wrap{max-width:920px;margin:0 auto;padding:12px 0 40px}
.af-hero{background:rgba(255,255,255,0.04);border:1px solid rgba(255,255,255,0.12);border-radius:16px;padding:22px;margin-bottom:20px}
.af-cat-box{background:rgba(255,255,255,0.03);border:1px solid rgba(255,255,255,0.12);border-radius:16px;overflow:hidden;margin-bottom:18px}
.af-cat-head{padding:13px 18px;background:rgba(255,255,255,0.05);border-bottom:1px solid rgba(255,255,255,0.1)}
.af-cat-head h2{margin:0;font-size:17px}
.af-cat-head p{margin:3px 0 0;font-size:12.5px;opacity:.72}
.af-board-row{display:flex;justify-content:space-between;align-items:center;gap:12px;flex-wrap:wrap;padding:14px 18px;text-decoration:none;color:inherit;border-bottom:1px solid rgba(255,255,255,0.08);transition:background .15s}
.af-board-row:last-child{border-bottom:none}
.af-board-row:hover{background:rgba(255,255,255,0.05)}
.af-thread{display:block;text-decoration:none;color:inherit;background:rgba(255,255,255,0.04);border:1px solid rgba(255,255,255,0.11);border-radius:14px;padding:15px 18px;margin-bottom:10px;transition:border-color .15s}
.af-thread:hover{border-color:var(--accent,#f6b488)}
.af-thread-top{display:flex;justify-content:space-between;align-items:center;gap:10px;flex-wrap:wrap;margin-bottom:6px}
.af-tag{padding:3px 9px;border-radius:999px;font-size:11px;font-weight:700;background:rgba(246,180,136,0.18);color:var(--accent,#f6b488)}
.af-tag.is-artist{background:rgba(59,130,246,0.22);color:#93c5fd}
.af-tag.is-pin{background:rgba(168,85,247,0.22);color:#d8b4fe}
.af-tag.is-lock{background:rgba(148,163,184,0.22);color:#cbd5e1}
.af-post{background:rgba(255,255,255,0.04);border:1px solid rgba(255,255,255,0.11);border-radius:14px;padding:16px 18px;margin-bottom:12px}
.af-post.is-artist{border-left:3px solid #38bdf8;background:rgba(56,189,248,0.06)}
.af-form{background:rgba(255,255,255,0.04);border:1px solid rgba(255,255,255,0.12);border-radius:14px;padding:18px;margin-top:18px}
.af-form label{display:flex;flex-direction:column;gap:5px;font-size:13px;font-weight:700}
.af-form input,.af-form select,.af-form textarea{width:100%;padding:10px 12px;border-radius:10px;border:1px solid rgba(255,255,255,0.18);background:rgba(15,23,42,0.65);color:inherit;font:inherit}
.af-ok{padding:12px 15px;border-radius:12px;background:rgba(34,197,94,0.18);border:1px solid rgba(34,197,94,0.45);margin-bottom:16px;font-weight:700}
.af-crumb{font-size:13px;margin:0 0 14px;opacity:.85}
.af-crumb a{color:var(--accent,#f6b488);text-decoration:none;font-weight:700}
"""


def safe_rollback(db) -> None:
    try:
        db.rollback()
    except Exception:
        pass


def slugify(value: str) -> str:
    s = (value or "").strip().lower()
    for a, b in (("ä", "ae"), ("ö", "oe"), ("ü", "ue"), ("ß", "ss")):
        s = s.replace(a, b)
    s = re.sub(r"[^a-z0-9]+", "-", s).strip("-")
    return s[:120] or f"beitrag-{secrets.token_hex(3)}"


def fmt_dt(val) -> str:
    if hasattr(val, "strftime"):
        return val.strftime("%d.%m.%Y %H:%M")
    return str(val or "")


def public_root_for_request(request: Optional[Request], slug: str, primary_domain: str = "") -> str:
    if request is not None:
        if request.scope.get("sal_custom_domain"):
            return ""
        req_host = (request.headers.get("x-forwarded-host") or request.headers.get("host") or "").split(",")[0].split(":")[0].strip().lower()
        pdom = (primary_domain or "").strip().lower()
        if pdom and req_host == pdom:
            return ""
        if req_host.startswith("artist."):
            return f"/@{slug}"
        raw_uri = (request.headers.get("x-original-uri") or request.headers.get("x-forwarded-uri") or "").strip()
        if raw_uri and not raw_uri.startswith(("/@", "/ARTIST/", "/Artist/", "/SALArtist/")):
            return ""
    return f"/@{slug}"


def ensure_private_cloud_folder(db, owner_id: int) -> Optional[int]:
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
        safe_rollback(db)
        return None


def save_image_to_private_cloud(db, owner_id: int, orig_filename: str, raw_bytes: bytes, *, route_prefix: str, fallback_subdir: str) -> str:
    ext = Path(orig_filename or "bild.jpg").suffix.lower()
    if ext not in ALLOWED_IMG_EXTS:
        ext = ".jpg"
    clean_base = re.sub(r"[^A-Za-z0-9._-]+", "_", Path(orig_filename or f"bild{ext}").name).strip("_")
    if not clean_base.lower().endswith(ext):
        clean_base = f"{Path(clean_base).stem or 'bild'}{ext}"
    clean_base = clean_base[:180]

    folder_id = ensure_private_cloud_folder(db, owner_id)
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
            return f"{route_prefix}/cloud-media/{int(owner_id)}/{storage_key}"
        except Exception:
            safe_rollback(db)

    fb_dir = (UPLOADS_ROOT / fallback_subdir).resolve()
    fb_dir.mkdir(parents=True, exist_ok=True)
    fname = f"img_{int(owner_id)}_{secrets.token_hex(8)}{ext}"
    (fb_dir / fname).write_bytes(raw_bytes)
    return f"{route_prefix}/media/{fname}"


def download_external_image_to_cloud(db, owner_id: int, img_url: str, *, route_prefix: str, fallback_subdir: str) -> Optional[str]:
    u = (img_url or "").strip()
    if not u.startswith(("http://", "https://")):
        return None
    try:
        req = urllib.request.Request(u, headers={"User-Agent": "SAL-Agency-WP-Importer/1.2"})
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
            return save_image_to_private_cloud(db, owner_id, url_name, raw, route_prefix=route_prefix, fallback_subdir=fallback_subdir)
    except Exception:
        return None


_EXT_TABLES_READY = False


def ensure_all_extension_tables(db) -> None:
    global _EXT_TABLES_READY
    if _EXT_TABLES_READY:
        return
    stmts = (
        """CREATE TABLE IF NOT EXISTS agency_artist_header_banners (
            artist_id INTEGER PRIMARY KEY,
            enabled BOOLEAN NOT NULL DEFAULT FALSE,
            banner_image VARCHAR(300) NOT NULL DEFAULT '',
            logo_image VARCHAR(300) NOT NULL DEFAULT '',
            tagline VARCHAR(180) NOT NULL DEFAULT '',
            banner_height INTEGER NOT NULL DEFAULT 280,
            focal_pos VARCHAR(20) NOT NULL DEFAULT 'center',
            logo_shape VARCHAR(20) NOT NULL DEFAULT 'circle',
            show_on_subpages BOOLEAN NOT NULL DEFAULT TRUE,
            updated_at TIMESTAMP DEFAULT NOW()
        );""",
        """CREATE TABLE IF NOT EXISTS agency_artist_custom_menu_items (
            id SERIAL PRIMARY KEY,
            artist_id INTEGER NOT NULL,
            label VARCHAR(80) NOT NULL,
            target_url VARCHAR(500) NOT NULL,
            is_external BOOLEAN NOT NULL DEFAULT FALSE,
            sort_order INTEGER NOT NULL DEFAULT 0,
            created_at TIMESTAMP DEFAULT NOW()
        );""",
        """CREATE TABLE IF NOT EXISTS agency_artist_custom_menu_order (
            artist_id INTEGER PRIMARY KEY,
            full_order TEXT NOT NULL DEFAULT '',
            updated_at TIMESTAMP DEFAULT NOW()
        );""",
        """CREATE TABLE IF NOT EXISTS agency_artist_live_embed (
            artist_id INTEGER PRIMARY KEY,
            enabled BOOLEAN NOT NULL DEFAULT FALSE,
            channel_handle VARCHAR(120) NOT NULL DEFAULT '',
            sal_videos_public_url VARCHAR(255) NOT NULL DEFAULT 'https://videos.sal-sys.de',
            embed_chat BOOLEAN NOT NULL DEFAULT TRUE,
            force_test_live BOOLEAN NOT NULL DEFAULT FALSE,
            updated_at TIMESTAMP DEFAULT NOW()
        );""",
        """CREATE TABLE IF NOT EXISTS agency_kummerkasten_settings (
            artist_id INTEGER PRIMARY KEY,
            enabled BOOLEAN NOT NULL DEFAULT FALSE,
            intro_text TEXT NOT NULL DEFAULT 'Hier kannst du mit deinem Namen oder Spitznamen deine Frage stellen. Niemand ist allein.',
            updated_at TIMESTAMP DEFAULT NOW()
        );""",
        """CREATE TABLE IF NOT EXISTS agency_kummerkasten_topics (
            id SERIAL PRIMARY KEY,
            artist_id INTEGER NOT NULL,
            name VARCHAR(100) NOT NULL,
            is_default BOOLEAN NOT NULL DEFAULT FALSE,
            created_at TIMESTAMP DEFAULT NOW(),
            UNIQUE (artist_id, name)
        );""",
        """CREATE TABLE IF NOT EXISTS agency_kummerkasten_entries (
            id SERIAL PRIMARY KEY,
            artist_id INTEGER NOT NULL,
            topic_id INTEGER NULL,
            topic_name VARCHAR(100) NOT NULL DEFAULT 'Sonstiges',
            sender_name VARCHAR(100) NOT NULL,
            question TEXT NOT NULL,
            answer TEXT NOT NULL DEFAULT '',
            is_published BOOLEAN NOT NULL DEFAULT FALSE,
            is_self_created BOOLEAN NOT NULL DEFAULT FALSE,
            created_at TIMESTAMP DEFAULT NOW(),
            answered_at TIMESTAMP NULL
        );""",
        """CREATE TABLE IF NOT EXISTS agency_forum_settings (
            artist_id INTEGER PRIMARY KEY,
            enabled BOOLEAN NOT NULL DEFAULT FALSE,
            forum_title VARCHAR(140) NOT NULL DEFAULT 'Community-Forum',
            intro_text TEXT NOT NULL DEFAULT 'Tausche dich hier freundlich und respektvoll mit anderen Fans aus.',
            updated_at TIMESTAMP DEFAULT NOW()
        );""",
        """CREATE TABLE IF NOT EXISTS agency_forum_categories (
            id SERIAL PRIMARY KEY,
            artist_id INTEGER NOT NULL,
            name VARCHAR(120) NOT NULL,
            description VARCHAR(300) NOT NULL DEFAULT '',
            sort_order INTEGER NOT NULL DEFAULT 0,
            created_at TIMESTAMP DEFAULT NOW()
        );""",
        """CREATE TABLE IF NOT EXISTS agency_forum_boards (
            id SERIAL PRIMARY KEY,
            artist_id INTEGER NOT NULL,
            category_id INTEGER NOT NULL REFERENCES agency_forum_categories(id) ON DELETE CASCADE,
            name VARCHAR(120) NOT NULL,
            description VARCHAR(300) NOT NULL DEFAULT '',
            sort_order INTEGER NOT NULL DEFAULT 0,
            created_at TIMESTAMP DEFAULT NOW()
        );""",
        """CREATE TABLE IF NOT EXISTS agency_forum_threads (
            id SERIAL PRIMARY KEY,
            artist_id INTEGER NOT NULL,
            board_id INTEGER NOT NULL REFERENCES agency_forum_boards(id) ON DELETE CASCADE,
            title VARCHAR(200) NOT NULL,
            author_name VARCHAR(100) NOT NULL,
            is_artist BOOLEAN NOT NULL DEFAULT FALSE,
            is_pinned BOOLEAN NOT NULL DEFAULT FALSE,
            is_locked BOOLEAN NOT NULL DEFAULT FALSE,
            created_at TIMESTAMP DEFAULT NOW(),
            last_post_at TIMESTAMP DEFAULT NOW()
        );""",
        """CREATE TABLE IF NOT EXISTS agency_forum_posts (
            id SERIAL PRIMARY KEY,
            thread_id INTEGER NOT NULL REFERENCES agency_forum_threads(id) ON DELETE CASCADE,
            artist_id INTEGER NOT NULL,
            author_name VARCHAR(100) NOT NULL,
            is_artist BOOLEAN NOT NULL DEFAULT FALSE,
            body TEXT NOT NULL,
            created_at TIMESTAMP DEFAULT NOW()
        );""",
        """CREATE TABLE IF NOT EXISTS agency_newspro_settings (
            artist_id INTEGER PRIMARY KEY,
            enabled BOOLEAN NOT NULL DEFAULT FALSE,
            blog_title VARCHAR(140) NOT NULL DEFAULT 'News & Blog',
            intro_text TEXT NOT NULL DEFAULT 'Aktuelle Neuigkeiten, Hintergründe und Artikel.',
            updated_at TIMESTAMP DEFAULT NOW()
        );""",
        """CREATE TABLE IF NOT EXISTS agency_newspro_categories (
            id SERIAL PRIMARY KEY,
            artist_id INTEGER NOT NULL,
            name VARCHAR(100) NOT NULL,
            slug VARCHAR(120) NOT NULL,
            is_default BOOLEAN NOT NULL DEFAULT FALSE,
            show_in_filter BOOLEAN NOT NULL DEFAULT TRUE,
            created_at TIMESTAMP DEFAULT NOW(),
            UNIQUE (artist_id, name)
        );""",
        """CREATE TABLE IF NOT EXISTS agency_newspro_posts (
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
        );""",
        """CREATE TABLE IF NOT EXISTS agency_newspro_comments (
            id SERIAL PRIMARY KEY,
            post_id INTEGER NOT NULL REFERENCES agency_newspro_posts(id) ON DELETE CASCADE,
            artist_id INTEGER NOT NULL,
            author_name VARCHAR(100) NOT NULL,
            is_artist BOOLEAN NOT NULL DEFAULT FALSE,
            body TEXT NOT NULL,
            created_at TIMESTAMP DEFAULT NOW()
        );""",
        "ALTER TABLE agency_newspro_posts ADD COLUMN IF NOT EXISTS social_title VARCHAR(200) NOT NULL DEFAULT '';",
        "ALTER TABLE agency_newspro_posts ADD COLUMN IF NOT EXISTS social_description VARCHAR(320) NOT NULL DEFAULT '';",
        "ALTER TABLE agency_newspro_posts ADD COLUMN IF NOT EXISTS social_image VARCHAR(300) NOT NULL DEFAULT '';",
        "ALTER TABLE agency_newspro_categories ADD COLUMN IF NOT EXISTS show_in_filter BOOLEAN NOT NULL DEFAULT TRUE;",
        """CREATE TABLE IF NOT EXISTS agency_artist_menu_overrides (
            artist_id INTEGER NOT NULL,
            menu_key VARCHAR(40) NOT NULL,
            custom_label VARCHAR(80) NOT NULL DEFAULT '',
            custom_slug VARCHAR(120) NOT NULL DEFAULT '',
            updated_at TIMESTAMP DEFAULT NOW(),
            PRIMARY KEY (artist_id, menu_key)
        );""",
        """CREATE TABLE IF NOT EXISTS agency_artist_footer_menu (
            artist_id INTEGER PRIMARY KEY,
            footer_order TEXT NOT NULL DEFAULT '',
            updated_at TIMESTAMP DEFAULT NOW()
        );""",
        """CREATE TABLE IF NOT EXISTS agency_artist_hidden_menu_items (
            artist_id INTEGER NOT NULL,
            menu_key VARCHAR(40) NOT NULL,
            PRIMARY KEY (artist_id, menu_key)
        );""",
    )
    for sql in stmts:
        try:
            db.execute(text(sql))
        except Exception:
            safe_rollback(db)
    try:
        db.commit()
        _EXT_TABLES_READY = True
    except Exception:
        safe_rollback(db)


def clean_handle(raw: str) -> str:
    val = (raw or "").strip()
    if val.startswith(("http://", "https://")):
        m = re.search(r"/@([A-Za-z0-9._-]+)", val)
        if m:
            val = m.group(1)
    return val.lstrip("@").strip()[:100]


def _http_get_text(url: str, timeout: float = 2.5) -> Optional[str]:
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "SAL-Agency-LiveCheck/1.0"})
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            if getattr(resp, "status", 200) != 200:
                return None
            return resp.read(250_000).decode("utf-8", errors="ignore")
    except Exception:
        return None


def check_channel_live(handle: str, public_base: str, force_test: bool = False, bypass_cache: bool = False, embed_chat: bool = True) -> Dict[str, Any]:
    clean = clean_handle(handle)
    pub = (public_base or "https://videos.sal-sys.de").rstrip("/")
    live_page_url = f"{pub}/@{urllib.parse.quote(clean)}/live" if clean else f"{pub}/live"
    chat_qs = "?chat=1" if embed_chat else ""
    clean_embed_url = f"{pub}/@{urllib.parse.quote(clean)}/live/embed{chat_qs}" if clean else f"{pub}/live"
    base_res = {
        "is_live": False,
        "handle": clean,
        "title": f"Livestream · @{clean}" if clean else "Livestream",
        "live_url": live_page_url,
        "embed_url": clean_embed_url,
        "checked_at": int(time.time()),
    }
    if not clean:
        return base_res
    if force_test:
        return {**base_res, "is_live": True, "title": f"🔴 LIVE (Test-Modus) · @{clean}"}

    cache_key = f"{clean.lower()}|{pub}|{int(bool(embed_chat))}"
    now = time.monotonic()
    cached = _LIVE_CACHE.get(cache_key)
    if not bypass_cache and cached and (now - cached["ts"]) < _LIVE_CACHE_TTL:
        return cached["data"]

    is_live = False
    stream_title = base_res["title"]
    embed_url = clean_embed_url

    for base in (SAL_VIDEOS_INTERNAL, pub):
        if not base.startswith(("http://", "https://")):
            continue
        for ep in (f"/api/live/{urllib.parse.quote(clean)}", f"/api/channels/{urllib.parse.quote(clean)}/live"):
            raw = _http_get_text(base + ep, timeout=2.0)
            if raw and raw.lstrip().startswith("{"):
                try:
                    data = json.loads(raw)
                    if isinstance(data, dict) and (data.get("is_live") or data.get("live") or data.get("online")):
                        is_live = True
                        if data.get("title"):
                            stream_title = str(data["title"])[:140]
                        if data.get("embed_url"):
                            embed_url = str(data["embed_url"])
                        break
                except Exception:
                    pass
        if is_live:
            break

    res = {
        "is_live": is_live,
        "handle": clean,
        "title": stream_title,
        "live_url": live_page_url,
        "embed_url": embed_url,
        "checked_at": int(time.time()),
    }
    _LIVE_CACHE[cache_key] = {"ts": now, "data": res}
    return res


def clear_live_cache() -> None:
    _LIVE_CACHE.clear()


def get_extension_flags(db, artist_id: int) -> Dict[str, bool]:
    flags = {
        "header_banner": False,
        "news_pro": False,
        "kummerkasten": False,
        "forum": False,
        "live_embed": False,
    }
    queries = (
        ("header_banner", "SELECT enabled FROM agency_artist_header_banners WHERE artist_id = :aid LIMIT 1"),
        ("news_pro", "SELECT enabled FROM agency_newspro_settings WHERE artist_id = :aid LIMIT 1"),
        ("kummerkasten", "SELECT enabled FROM agency_kummerkasten_settings WHERE artist_id = :aid LIMIT 1"),
        ("forum", "SELECT enabled FROM agency_forum_settings WHERE artist_id = :aid LIMIT 1"),
        ("live_embed", "SELECT enabled FROM agency_artist_live_embed WHERE artist_id = :aid LIMIT 1"),
    )
    for key, q in queries:
        try:
            row = db.execute(text(q), {"aid": int(artist_id)}).fetchone()
            if row:
                flags[key] = bool(row[0])
        except Exception:
            safe_rollback(db)
    return flags


def get_extension_sidebar_items(db, artist_id: int, active: str = "") -> List[Tuple[str, str, str]]:
    flags = get_extension_flags(db, artist_id)
    path = f"/agency/artists/{artist_id}/website"
    items: List[Tuple[str, str, str]] = []
    specs = (
        ("header_banner", "header-banner", "Header-Banner", f"{path}/header-banner"),
        ("news_pro", "news-pro", "News & Blog Pro", f"{path}/blog"),
        ("kummerkasten", "kummerkasten", "Kummerkasten", f"{path}/kummerkasten"),
        ("forum", "forum", "Forum", f"{path}/forum"),
        ("live_embed", "live-embed", "🔴 Live-Stream", f"{path}/live-embed"),
    )
    for flag_key, nav_key, label, url in specs:
        if flags.get(flag_key) or active == nav_key:
            items.append((nav_key, label, url))
    return items


def get_extension_module_cards_html(db, artist_id: int) -> str:
    flags = get_extension_flags(db, artist_id)
    path = f"/agency/artists/{artist_id}/website"
    defs = (
        ("header_banner", "Header-Banner", "Titelbild-Banner über dem Menü mit links überlappendem Logo (Facebook-Style).", f"{path}/header-banner", "Banner verwalten →", f"/api/artist-header-banner/{artist_id}/toggle"),
        ("news_pro", "News & Blog Pro", "WordPress-ähnliches News- & Blog-System (Grid-Ansicht, Kommentare, Kategorien-Filter, Private Cloud & WP-Import).", f"{path}/blog", "Blog verwalten →", f"/api/artist-news-pro/{artist_id}/toggle"),
        ("kummerkasten", "Kummerkasten", "Besucher stellen Fragen mit Namen & Thema auf der Website, Künstler antworten im Backpanel.", f"{path}/kummerkasten", "Kummerkasten verwalten →", f"/api/kummerkasten/{artist_id}/toggle"),
        ("forum", "Mini-Forum", "Kategorien, Foren-Boards & Diskussionsthemen direkt auf der Künstler-Website.", f"{path}/forum", "Forum verwalten →", f"/api/artist-forum/{artist_id}/toggle"),
        ("live_embed", "🔴 SAL Videos Live-Stream", "Erkennt automatisch Livestreams auf SAL Videos, bettet Player & Chat auf der Startseite ein und zeigt ein LIVE-Logo.", f"{path}/live-embed", "Live-Einstellungen →", f"/api/artist-live-embed/{artist_id}/toggle"),
    )
    cards = []
    for key, label, desc, manage_url, manage_txt, toggle_url in defs:
        on = bool(flags.get(key))
        checked = " checked" if on else ""
        badge = (
            '<span data-ext-badge style="background:#dcfce7;color:#166534;padding:2px 8px;border-radius:999px;font-size:12px;font-weight:700">Aktiv</span>'
            if on else
            '<span data-ext-badge style="background:#f1f5f9;color:#64748b;padding:2px 8px;border-radius:999px;font-size:12px;font-weight:700">Aus</span>'
        )
        link_disp = "" if on else ' style="display:none"'
        cards.append(
            '<label data-ext-card style="display:flex;align-items:flex-start;gap:12px;padding:14px;border:1px solid #dbe3ec;border-radius:12px;background:#fff;cursor:pointer">'
            f'<input type="checkbox" data-ext-toggle="{html.escape(toggle_url, quote=True)}"{checked} style="width:18px;height:18px;margin-top:2px">'
            f'<span style="flex:1"><strong style="display:flex;align-items:center;gap:8px;flex-wrap:wrap">{html.escape(label)} {badge}</strong>'
            f'<small style="display:block;color:#64748b;margin-top:3px">{html.escape(desc)}'
            f'<span data-ext-manage{link_disp}> · <a href="{html.escape(manage_url, quote=True)}">{html.escape(manage_txt)}</a></span>'
            '</small></span></label>'
        )
    toggle_js = """
    <script>
    (() => {
      if (window.__salExtToggleBound) return;
      window.__salExtToggleBound = true;
      document.addEventListener('change', async ev => {
        const cb = ev.target.closest('input[data-ext-toggle]');
        if (!cb) return;
        const card = cb.closest('[data-ext-card]');
        const badge = card?.querySelector('[data-ext-badge]');
        const manage = card?.querySelector('[data-ext-manage]');
        const want = cb.checked;
        cb.disabled = true;
        try {
          const fd = new FormData();
          fd.append('enabled', want ? '1' : '0');
          const r = await fetch(cb.dataset.extToggle, { method: 'POST', body: fd, credentials: 'same-origin' });
          if (r.ok) {
            if (badge) {
              badge.textContent = want ? 'Aktiv' : 'Aus';
              badge.style.background = want ? '#dcfce7' : '#f1f5f9';
              badge.style.color = want ? '#166534' : '#64748b';
            }
            if (manage) manage.style.display = want ? '' : 'none';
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
    </script>
    """
    return "".join(cards) + toggle_js



MENU_SLUG_RE = re.compile(r"^[a-z0-9]+(?:[-_][a-z0-9]+)*$")


def normalize_menu_slug(raw: str) -> str:
    val = (raw or "").strip().strip("/").lower()
    for a, b in (("ä", "ae"), ("ö", "oe"), ("ü", "ue"), ("ß", "ss")):
        val = val.replace(a, b)
    val = re.sub(r"[^a-z0-9_-]+", "-", val).strip("-_")
    return val[:80]


def get_menu_overrides(db, artist_id: int) -> Dict[str, Dict[str, str]]:
    out: Dict[str, Dict[str, str]] = {}
    if not artist_id:
        return out
    try:
        rows = db.execute(
            text(
                "SELECT menu_key, custom_label, custom_slug FROM agency_artist_menu_overrides "
                "WHERE artist_id = :aid"
            ),
            {"aid": int(artist_id)},
        ).fetchall()
        for r in rows:
            mk = str(r[0] or "").strip()
            if mk:
                out[mk] = {
                    "label": str(r[1] or "").strip(),
                    "slug": normalize_menu_slug(str(r[2] or "")),
                }
    except Exception:
        safe_rollback(db)
    return out


def resolve_page_key_for_slug(db, artist_id: int, requested_slug: str) -> Optional[str]:
    cand = (requested_slug or "").strip().strip("/").lower()
    if not cand:
        return None
    overrides = get_menu_overrides(db, artist_id)
    for mk, ov in overrides.items():
        if ov.get("slug") and ov["slug"] == cand:
            return mk
    if cand in STANDARD_PAGE_MAP or cand in ("kummerkasten", "forum"):
        return cand
    return None


def get_effective_page_slug(db, artist_id: int, page_key: str) -> str:
    if page_key == "startseite":
        return ""
    ov = get_menu_overrides(db, artist_id).get(page_key, {})
    return ov.get("slug") or page_key


def get_effective_page_label(db, artist_id: int, page_key: str, default_label: str = "") -> str:
    ov = get_menu_overrides(db, artist_id).get(page_key, {})
    if ov.get("label"):
        return ov["label"]
    if default_label:
        return default_label
    if page_key in STANDARD_PAGE_MAP:
        return STANDARD_PAGE_MAP[page_key][0]
    return {"kummerkasten": "Kummerkasten", "forum": "Forum"}.get(page_key, page_key)



def get_hidden_menu_keys(db, artist_id: int) -> List[str]:
    if not artist_id:
        return []
    try:
        rows = db.execute(
            text("SELECT menu_key FROM agency_artist_hidden_menu_items WHERE artist_id = :aid"),
            {"aid": int(artist_id)},
        ).fetchall()
        return [str(r[0] or "").strip() for r in rows if r and str(r[0] or "").strip()]
    except Exception:
        safe_rollback(db)
        return []

def get_footer_menu_keys(db, artist_id: int) -> List[str]:
    if not artist_id:
        return []
    try:
        row = db.execute(
            text("SELECT footer_order FROM agency_artist_footer_menu WHERE artist_id = :aid LIMIT 1"),
            {"aid": int(artist_id)},
        ).fetchone()
        if not row or not row[0]:
            return []
        return [k.strip() for k in str(row[0]).split(",") if k.strip()]
    except Exception:
        safe_rollback(db)
        return []


def build_footer_links_html(db, artist_id: int, root: str, imprint_url: str, privacy_url: str = "") -> Optional[str]:
    """Baut den rechten Footer-Linkbereich, falls eigene Footer-Menüpunkte konfiguriert sind."""
    footer_keys = get_footer_menu_keys(db, artist_id)
    if not footer_keys:
        return None

    flags = get_extension_flags(db, artist_id)
    overrides = get_menu_overrides(db, artist_id)
    catalog: Dict[str, Tuple[str, str, bool]] = {}

    for k, (default_lbl, default_suffix) in STANDARD_PAGE_MAP.items():
        ov = overrides.get(k, {})
        lbl = ov.get("label") or default_lbl
        if k == "startseite":
            href = root or "/"
        elif ov.get("slug"):
            suffix = f"/{ov['slug']}/" if (k == "news" and flags["news_pro"]) else f"/{ov['slug']}"
            href = f"{root}{suffix}"
        else:
            suffix = "/news/" if (k == "news" and flags["news_pro"]) else default_suffix
            href = f"{root}{suffix}"
        catalog[k] = (lbl, href, False)

    if flags["kummerkasten"]:
        ov_kk = overrides.get("kummerkasten", {})
        kk_slug = ov_kk.get("slug") or "kummerkasten"
        catalog["kummerkasten"] = (ov_kk.get("label") or "Kummerkasten", f"{root}/{kk_slug}", False)
    if flags["forum"]:
        ov_fo = overrides.get("forum", {})
        fo_slug = ov_fo.get("slug") or "forum"
        catalog["forum"] = (ov_fo.get("label") or "Forum", f"{root}/{fo_slug}", False)

    try:
        rows = db.execute(
            text(
                "SELECT id, label, target_url, is_external FROM agency_artist_custom_menu_items "
                "WHERE artist_id = :aid ORDER BY sort_order ASC, id ASC"
            ),
            {"aid": int(artist_id)},
        ).fetchall()
        for r in rows:
            ck = f"custom_{int(r[0])}"
            is_ext = bool(r[3])
            turl = str(r[2] or "")
            href = turl if is_ext else f"{root}{turl}"
            catalog[ck] = (str(r[1] or ""), href, is_ext)
    except Exception:
        safe_rollback(db)

    links: List[str] = []
    if "impressum" not in footer_keys:
        links.append(f'<a href="{html.escape(imprint_url, quote=True)}">Impressum</a>')
    for fk in footer_keys:
        if fk == "impressum":
            imp_lbl = overrides.get("impressum", {}).get("label") or "Impressum"
            links.append(f'<a href="{html.escape(imprint_url, quote=True)}">{html.escape(imp_lbl)}</a>')
        elif fk in catalog:
            lbl, href, is_ext = catalog[fk]
            if is_ext:
                links.append(f'<a href="{html.escape(href, quote=True)}" target="_blank" rel="noopener noreferrer">{html.escape(lbl)}</a>')
            else:
                links.append(f'<a href="{html.escape(href, quote=True)}">{html.escape(lbl)}</a>')
    if privacy_url:
        links.append(f'<a href="{html.escape(privacy_url, quote=True)}" rel="noreferrer">Datenschutz</a>')
    return "".join(links)


def build_unified_menu_html(db, artist_id: int, root: str, active_page: str = "", current_rel_path: str = "") -> str:
    flags = get_extension_flags(db, artist_id)
    enabled_std: List[str] = []
    try:
        row = db.execute(
            text("SELECT enabled_modules FROM agency_artist_website_modules WHERE artist_id = :aid LIMIT 1"),
            {"aid": int(artist_id)},
        ).fetchone()
        if row and row[0]:
            enabled_std = [m.strip() for m in str(row[0]).split(",") if m.strip() in STANDARD_PAGE_MAP]
    except Exception:
        safe_rollback(db)
    if not enabled_std:
        enabled_std = [k for k, _, _ in STANDARD_PAGES if k != "impressum"]
    if "startseite" not in enabled_std:
        enabled_std.insert(0, "startseite")
    if flags["news_pro"] and "news" not in enabled_std:
        enabled_std.append("news")
    enabled_std_set = set(enabled_std)

    std_order = [k for k, _, _ in STANDARD_PAGES]
    try:
        row = db.execute(
            text("SELECT page_order FROM agency_artist_website_menus WHERE artist_id = :aid LIMIT 1"),
            {"aid": int(artist_id)},
        ).fetchone()
        if row and row[0]:
            stored = [k.strip() for k in str(row[0]).split(",") if k.strip() in STANDARD_PAGE_MAP]
            std_order = list(dict.fromkeys([*stored, *std_order]))
    except Exception:
        safe_rollback(db)

    custom_items: List[dict] = []
    try:
        rows = db.execute(
            text(
                "SELECT id, label, target_url, is_external FROM agency_artist_custom_menu_items "
                "WHERE artist_id = :aid ORDER BY sort_order ASC, id ASC"
            ),
            {"aid": int(artist_id)},
        ).fetchall()
        for r in rows:
            custom_items.append({
                "key": f"custom_{int(r[0])}",
                "label": str(r[1]),
                "target_url": str(r[2]),
                "is_external": bool(r[3]),
            })
    except Exception:
        safe_rollback(db)

    full_order: List[str] = []
    try:
        row = db.execute(
            text("SELECT full_order FROM agency_artist_custom_menu_order WHERE artist_id = :aid LIMIT 1"),
            {"aid": int(artist_id)},
        ).fetchone()
        if row and row[0]:
            full_order = [k.strip() for k in str(row[0]).split(",") if k.strip()]
    except Exception:
        safe_rollback(db)

    overrides = get_menu_overrides(db, artist_id)
    entries_by_key: Dict[str, dict] = {}
    for k in std_order:
        if k not in enabled_std_set:
            continue
        default_lbl, default_suffix = STANDARD_PAGE_MAP[k]
        ov = overrides.get(k, {})
        lbl = ov.get("label") or default_lbl
        if k == "startseite":
            suffix = ""
        elif ov.get("slug"):
            suffix = f"/{ov['slug']}/" if (k == "news" and flags["news_pro"]) else f"/{ov['slug']}"
        else:
            suffix = "/news/" if (k == "news" and flags["news_pro"]) else default_suffix
        entries_by_key[k] = {
            "key": k,
            "label": lbl,
            "href": (f"{root}{suffix}" if suffix else (root or "/")),
            "match_path": (suffix or "/").rstrip("/") or "/",
            "is_external": False,
        }

    plugin_keys: List[str] = []
    if flags["kummerkasten"]:
        plugin_keys.append("kummerkasten")
        ov_kk = overrides.get("kummerkasten", {})
        kk_slug = ov_kk.get("slug") or "kummerkasten"
        entries_by_key["kummerkasten"] = {
            "key": "kummerkasten",
            "label": ov_kk.get("label") or "Kummerkasten",
            "href": f"{root}/{kk_slug}",
            "match_path": f"/{kk_slug}",
            "is_external": False,
        }
    if flags["forum"]:
        plugin_keys.append("forum")
        ov_fo = overrides.get("forum", {})
        fo_slug = ov_fo.get("slug") or "forum"
        entries_by_key["forum"] = {
            "key": "forum",
            "label": ov_fo.get("label") or "Forum",
            "href": f"{root}/{fo_slug}",
            "match_path": f"/{fo_slug}",
            "is_external": False,
        }

    for it in custom_items:
        entries_by_key[it["key"]] = {
            "key": it["key"],
            "label": it["label"],
            "href": it["target_url"] if it["is_external"] else f"{root}{it['target_url']}",
            "match_path": "" if it["is_external"] else (it["target_url"].rstrip("/") or "/"),
            "is_external": bool(it["is_external"]),
        }

    try:
        hidden_set = set(get_hidden_menu_keys(db, artist_id))
    except Exception:
        safe_rollback(db)
        hidden_set = set()
    final_keys: List[str] = []
    seen = set()
    for k in [*full_order, *std_order, *plugin_keys, *(it["key"] for it in custom_items)]:
        if k in entries_by_key and k not in seen and k not in hidden_set:
            final_keys.append(k)
            seen.add(k)

    norm_cur = (current_rel_path or "").rstrip("/") or "/"
    links_html: List[str] = []
    for k in final_keys:
        e = entries_by_key[k]
        lbl = html.escape(e["label"])
        href = html.escape(e["href"], quote=True)
        if e["is_external"]:
            links_html.append(f'<a href="{href}" target="_blank" rel="noopener noreferrer">{lbl}</a>')
        else:
            if active_page and active_page == k:
                is_act = True
            elif active_page in ("news", "news_post") and k == "news":
                is_act = True
            elif current_rel_path:
                mp = e["match_path"]
                is_act = (norm_cur == "/") if mp == "/" else ((norm_cur == mp) or norm_cur.startswith(mp + "/"))
            else:
                is_act = False
            act_attr = ' aria-current="page"' if is_act else ""
            links_html.append(f'<a href="{href}"{act_attr}>{lbl}</a>')

    return "".join(links_html)


def get_header_account_chrome(db, artist_id: int, root: str, request: Optional[Request] = None, portal_user=None) -> tuple[str, str, str]:
    try:
        from modules.artist_website_ext.account_menu import (
            ACCOUNT_MENU_CSS,
            build_account_modal_html,
            build_header_account_html,
            get_active_site_session,
        )
        cur_url = str(request.url) if request is not None else (root or "/")
        sess = get_active_site_session(db, request, portal_user=portal_user)
        hdr_html = build_header_account_html(db, int(artist_id), root, sess, current_url=cur_url)
        mod_html = build_account_modal_html(db, int(artist_id), root, current_url=cur_url)
        return ACCOUNT_MENU_CSS, hdr_html, mod_html
    except Exception:
        safe_rollback(db)
        return "", "", ""


def get_public_chrome(db, artist, root: str, *, page: str = "startseite", current_rel_path: str = "", default_logo: str = "") -> Dict[str, Any]:
    res: Dict[str, Any] = {
        "nav_html": "",
        "banner_html": "",
        "live_stage_html": "",
        "live_info": None,
        "allow_frames": page in ("videos", "news", "news_post"),
    }
    if not artist or not getattr(artist, "id", None):
        return res

    aid = int(artist.id)
    aname = str(getattr(artist, "name", "") or "")
    is_home = (page == "startseite")

    res["nav_html"] = build_unified_menu_html(db, aid, root, active_page=page, current_rel_path=current_rel_path)

    live_info = None
    try:
        lrow = db.execute(
            text(
                "SELECT enabled, channel_handle, sal_videos_public_url, embed_chat, force_test_live "
                "FROM agency_artist_live_embed WHERE artist_id = :aid LIMIT 1"
            ),
            {"aid": aid},
        ).fetchone()
        if lrow and bool(lrow[0]) and str(lrow[1] or "").strip():
            cand = check_channel_live(
                str(lrow[1]),
                str(lrow[2] or "https://videos.sal-sys.de"),
                force_test=bool(lrow[4]),
                embed_chat=bool(lrow[3]),
            )
            if cand.get("is_live"):
                live_info = cand
                res["live_info"] = cand
                res["allow_frames"] = True
    except Exception:
        safe_rollback(db)

    live_target = live_info["live_url"] if live_info else (root or "/")

    try:
        hb = db.execute(
            text(
                "SELECT enabled, banner_image, logo_image, tagline, banner_height, focal_pos, logo_shape, show_on_subpages "
                "FROM agency_artist_header_banners WHERE artist_id = :aid LIMIT 1"
            ),
            {"aid": aid},
        ).fetchone()
        if hb and bool(hb[0]) and str(hb[1] or "").strip() and (is_home or bool(hb[7])):
            b_img = str(hb[1]).strip()
            l_img = str(hb[2] or "").strip() or default_logo or f"{root}/bild"
            tag_txt = str(hb[3] or "").strip()
            h_px = max(160, min(520, int(hb[4] or 280)))
            h_mob = max(150, int(round(h_px * 0.62)))
            focal = str(hb[5] or "center") if str(hb[5] or "center") in ("top", "center", "bottom") else "center"
            l_rad = "999px" if str(hb[6] or "circle") == "circle" else "20px"
            logo_href = live_target if live_info else (root or "/")
            ring_cls = " is-live-ring" if live_info else ""
            live_pill = '<span class="sal-live-logo-pill">LIVE</span>' if live_info else ""
            logo_title = ' title="Jetzt LIVE – zum Livestream"' if live_info else ""

            res["banner_html"] = (
                f'<section class="sal-hb-hero" aria-label="Header-Banner" '
                f'style="--sal-hb-h:{h_px}px;--sal-hb-hmob:{h_mob}px;--sal-hb-focal:{focal};--sal-hb-rad:{l_rad}">'
                f'<div class="sal-hb-cover"><img src="{html.escape(b_img, quote=True)}" alt="{html.escape(aname, quote=True)}"></div>'
                '<div class="sal-hb-overlay">'
                f'<a class="sal-hb-logo-link{ring_cls}" href="{html.escape(logo_href, quote=True)}" aria-label="{html.escape(aname, quote=True)}"{logo_title}' + (' target="_blank" rel="noopener noreferrer"' if live_info else '') + '>'
                f'<img src="{html.escape(l_img, quote=True)}" alt="">{live_pill}</a>'
                f'<div class="sal-hb-meta"><strong>{html.escape(aname)}</strong>'
                + (f'<span>{html.escape(tag_txt)}</span>' if tag_txt else "")
                + '</div></div></section>'
            )
    except Exception:
        safe_rollback(db)

    if is_home and live_info:
        res["live_stage_html"] = (
            '<section class="sal-live-stage" id="sal-live-stream" aria-label="Aktueller Livestream">'
            '<div class="sal-live-stage-head">'
            '<div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap">'
            '<span class="sal-live-dot"></span>'
            f'<strong style="font-size:16px;color:#fff">{html.escape(live_info["title"])}</strong>'
            '</div>'
            f'<a href="{html.escape(live_info["live_url"], quote=True)}" target="_blank" rel="noopener noreferrer" '
            'style="background:#ef4444;color:#fff;text-decoration:none;padding:6px 13px;border-radius:999px;font-size:12.5px;font-weight:800">'
            'Auf SAL Videos öffnen ↗</a>'
            '</div>'
            '<div class="sal-live-frame-wrap">'
            f'<iframe src="{html.escape(live_info["embed_url"], quote=True)}" allow="autoplay; fullscreen; picture-in-picture" '
            'allowfullscreen title="SAL Videos Livestream & Chat"></iframe>'
            '</div>'
            '</section>'
        )

    return res
