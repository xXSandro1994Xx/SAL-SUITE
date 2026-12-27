"""SAL Agency Plugin: Künstler Header-Banner v1.0.0 — Cover-Banner mit überlappendem Logo links (Facebook-Style)."""
import html
import mimetypes
import os
import re
import secrets
import urllib.parse
from pathlib import Path
from typing import Optional

from fastapi import APIRouter, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse
from sqlalchemy import text

PLUGIN_NAME = "Künstler Header-Banner (Facebook-Style)"
PLUGIN_VERSION = "1.2.0"
PLUGIN_DESCRIPTION = (
    "Aktiviert pro Künstler ein Titelbild / Header-Banner auf der Künstler-Website mit links "
    "überlappendem Logo (wie bei Facebook), Upload in die Private Cloud (.KuenstlerWebsite), "
    "Höhen- & Fokus-Einstellung sowie wahlweiser Anzeige auf allen Seiten oder nur der Startseite."
)
PLUGIN_NAV = None
PLUGIN_ADMIN = None
PLUGIN_META = {
    "id": "artist_header_banner",
    "name": PLUGIN_NAME,
    "version": PLUGIN_VERSION,
    "author": "SAL Agency",
    "description": PLUGIN_DESCRIPTION,
    "nav_tab": None,
    "admin_sec": None,
    "route_prefixes": ("/api/artist-header-banner", "/agency/artist-header-banner"),
}

UPLOADS_ROOT = Path(os.getenv("SAL_UPLOADS_DIR", "/app/uploads")).resolve()
FALLBACK_UPLOAD_DIR = UPLOADS_ROOT / "artist_header_banner"
HIDDEN_CLOUD_FOLDER = ".KuenstlerWebsite"
ALLOWED_IMG_EXTS = {".jpg", ".jpeg", ".png", ".webp", ".gif"}
MAX_IMG_BYTES = 10 * 1024 * 1024

router = APIRouter()


def _safe_rollback(db) -> None:
    try:
        db.rollback()
    except Exception:
        pass


def ensure_banner_tables(db) -> None:
    db.execute(text("""
        CREATE TABLE IF NOT EXISTS agency_artist_header_banners (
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
        );
    """))
    db.commit()


def _ensure_private_cloud_folder(db, owner_id: int) -> Optional[int]:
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
    ext = Path(orig_filename or "banner.jpg").suffix.lower()
    if ext not in ALLOWED_IMG_EXTS:
        ext = ".jpg"
    clean_base = re.sub(r"[^A-Za-z0-9._-]+", "_", Path(orig_filename or f"banner{ext}").name).strip("_")
    if not clean_base.lower().endswith(ext):
        clean_base = f"{Path(clean_base).stem or 'banner'}{ext}"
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
            return f"/api/artist-header-banner/cloud-media/{int(owner_id)}/{storage_key}"
        except Exception:
            _safe_rollback(db)

    FALLBACK_UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
    fname = f"banner_{int(owner_id)}_{secrets.token_hex(8)}{ext}"
    (FALLBACK_UPLOAD_DIR / fname).write_bytes(raw_bytes)
    return f"/api/artist-header-banner/media/{fname}"


def _get_settings(db, artist_id: int) -> dict:
    ensure_banner_tables(db)
    row = db.execute(
        text(
            "SELECT enabled, banner_image, logo_image, tagline, banner_height, focal_pos, logo_shape, show_on_subpages "
            "FROM agency_artist_header_banners WHERE artist_id = :aid"
        ),
        {"aid": int(artist_id)},
    ).fetchone()
    if not row:
        return {
            "enabled": False,
            "banner_image": "",
            "logo_image": "",
            "tagline": "",
            "banner_height": 280,
            "focal_pos": "center",
            "logo_shape": "circle",
            "show_on_subpages": True,
        }
    return {
        "enabled": bool(row[0]),
        "banner_image": str(row[1] or ""),
        "logo_image": str(row[2] or ""),
        "tagline": str(row[3] or ""),
        "banner_height": max(160, min(520, int(row[4] or 280))),
        "focal_pos": str(row[5] or "center") if str(row[5] or "center") in ("top", "center", "bottom") else "center",
        "logo_shape": str(row[6] or "circle") if str(row[6] or "circle") in ("circle", "rounded") else "circle",
        "show_on_subpages": bool(row[7]),
    }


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


def _render_website_sidebar(artist: dict) -> str:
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
        <a href="{path}/header-banner" class="active" aria-current="page">Header-Banner</a>
        <hr style="border:0;border-top:1px solid #334155;margin:8px 0">
        <div class="admin-menu-title">Künstler-Shop</div>
        <a href="/agency/artists/{aid}/shop">Shop-Einstellungen</a>
        <a href="/agency/artists/{aid}/shop?section=products">Artikel</a>
        <a href="/agency/artists/{aid}/shop?section=categories">Kategorien</a>
        <a href="/agency/artists/{aid}/shop?section=orders">Bestellungen</a>
        {pub_link}
    </nav>
    """


def _render_backpanel(artist: dict, db, msg: str = "") -> str:
    aid = artist["id"]
    aname = artist["name"]
    st = _get_settings(db, aid)
    alert_html = f'<div class="alert">✅ {html.escape(msg)}</div>' if msg else ""
    site_open = f"https://{artist['primary_domain']}" if artist.get("primary_domain") else (f"/@{artist['slug']}" if artist.get("slug") else "")
    pub_btn = (
        f'<a href="{html.escape(site_open, quote=True)}" target="_blank" rel="noopener" class="btn btn-secondary" style="padding:6px 12px;font-size:12px;">🌐 Website öffnen ↗</a>'
        if site_open and artist.get("published") else ""
    )
    status_badge = (
        '<span class="badge bg-green">🟢 Auf Website aktiv</span>'
        if st["enabled"]
        else '<span class="badge bg-slate">⚪ Aktuell deaktiviert</span>'
    )

    preview_logo = st["logo_image"] or (f"/@{artist['slug']}/bild" if artist.get("slug") else "")
    logo_radius = "999px" if st["logo_shape"] == "circle" else "18px"
    bg_style = (
        f"background:url('{html.escape(st['banner_image'], quote=True)}') center {st['focal_pos']}/cover no-repeat;"
        if st["banner_image"]
        else "background:linear-gradient(135deg,#1e1b4b,#312e81,#0f172a);"
    )

    preview_html = f"""
    <div style="margin:14px 0 22px;border-radius:14px;overflow:visible;border:1px solid #cbd5e1;background:#0f172a;padding-bottom:14px;">
        <div style="position:relative;height:{min(220, st['banner_height'])}px;border-radius:14px 14px 0 0;overflow:hidden;{bg_style}">
            <div style="position:absolute;inset:0;background:linear-gradient(180deg,rgba(15,23,42,.08),rgba(15,23,42,.68));"></div>
        </div>
        <div style="display:flex;align-items:flex-end;gap:14px;padding:0 18px;margin-top:-46px;position:relative;z-index:2;">
            <div style="width:92px;height:92px;border-radius:{logo_radius};border:4px solid #0f172a;background:#1e293b;overflow:hidden;flex:none;box-shadow:0 8px 22px rgba(0,0,0,.45);">
                {f'<img src="{html.escape(preview_logo, quote=True)}" alt="" style="width:100%;height:100%;object-fit:cover;display:block;">' if preview_logo else ''}
            </div>
            <div style="padding-bottom:4px;color:#f8fafc;">
                <strong style="font-size:18px;display:block;">{html.escape(aname)}</strong>
                {f'<span style="font-size:12.5px;color:#cbd5e1;">{html.escape(st["tagline"])}</span>' if st["tagline"] else '<span style="font-size:12px;color:#94a3b8;">Vorschau: Logo links über dem Header-Banner</span>'}
            </div>
        </div>
    </div>
    """

    remove_btn_html = ""
    if st["banner_image"]:
        remove_btn_html = (
            f'<form method="post" action="/agency/artists/{aid}/website/header-banner/remove-image" '
            'style="margin-top:12px;" onsubmit="return confirm(\'Hochgeladenes Banner-Bild entfernen?\');">'
            '<button type="submit" class="btn-danger" style="padding:6px 12px;font-size:12px;">🗑 Banner-Bild entfernen</button>'
            '</form>'
        )

    sidebar = _render_website_sidebar(artist)
    return f"""
    {alert_html}
    <div class="admin-workspace">
        {sidebar}
        <div>
            <div class="card">
                <div style="display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:12px;margin-bottom:10px;">
                    <div>
                        <h2 style="margin:0;">🖼️ Header-Banner · {html.escape(aname)}</h2>
                        <div style="margin-top:6px;display:flex;gap:8px;align-items:center;flex-wrap:wrap;">
                            {status_badge}
                            {pub_btn}
                        </div>
                    </div>
                </div>

                {preview_html}

                <form method="post" action="/agency/artists/{aid}/website/header-banner/save" enctype="multipart/form-data" style="display:flex;flex-direction:column;gap:14px;max-width:760px;">
                    <label style="display:inline-flex;align-items:center;gap:8px;font-weight:700;cursor:pointer;">
                        <input type="checkbox" name="enabled" value="1" {"checked" if st["enabled"] else ""} style="width:auto;">
                        Header-Banner auf der Künstler-Website anzeigen
                    </label>

                    <div style="display:grid;grid-template-columns:1fr 1fr;gap:12px;">
                        <label style="font-size:12px;font-weight:700;">Header-Banner-Bild hochladen (→ <code>.KuenstlerWebsite</code>)
                            <input type="file" name="banner_file" accept="image/*" style="width:100%;margin-top:4px;background:#fff;">
                            <small style="color:#64748b;">Empfohlen: Querformat, z. B. 1600 × 450 px (JPG, PNG, WEBP)</small>
                        </label>
                        <label style="font-size:12px;font-weight:700;">Eigenes Logo für das Banner (optional)
                            <input type="file" name="logo_file" accept="image/*" style="width:100%;margin-top:4px;background:#fff;">
                            <small style="color:#64748b;">Leer lassen = nutzt automatisch das bestehende Künstler-Logo</small>
                        </label>
                    </div>

                    <label style="font-size:12px;font-weight:700;">Untertitel / Slogan neben dem Logo (optional)
                        <input name="tagline" value="{html.escape(st['tagline'], quote=True)}" maxlength="180" placeholder="z. B. Empathic Spoken Pop · Berlin" style="width:100%;margin-top:4px;">
                    </label>

                    <div style="display:grid;grid-template-columns:1fr 1fr 1fr;gap:12px;">
                        <label style="font-size:12px;font-weight:700;">Banner-Höhe (px)
                            <input type="number" name="banner_height" min="160" max="520" step="10" value="{st['banner_height']}" style="width:100%;margin-top:4px;">
                        </label>
                        <label style="font-size:12px;font-weight:700;">Bild-Fokus (Ausschnitt)
                            <select name="focal_pos" style="width:100%;margin-top:4px;">
                                <option value="top" {"selected" if st["focal_pos"] == "top" else ""}>Oben</option>
                                <option value="center" {"selected" if st["focal_pos"] == "center" else ""}>Mitte</option>
                                <option value="bottom" {"selected" if st["focal_pos"] == "bottom" else ""}>Unten</option>
                            </select>
                        </label>
                        <label style="font-size:12px;font-weight:700;">Logo-Form
                            <select name="logo_shape" style="width:100%;margin-top:4px;">
                                <option value="circle" {"selected" if st["logo_shape"] == "circle" else ""}>Rund (wie Facebook)</option>
                                <option value="rounded" {"selected" if st["logo_shape"] == "rounded" else ""}>Abgerundetes Quadrat</option>
                            </select>
                        </label>
                    </div>

                    <label style="display:inline-flex;align-items:center;gap:8px;font-size:13px;font-weight:600;cursor:pointer;">
                        <input type="checkbox" name="show_on_subpages" value="1" {"checked" if st["show_on_subpages"] else ""} style="width:auto;">
                        Banner auch auf Unterseiten (News, Forum, Kummerkasten, Musik usw.) anzeigen
                    </label>

                    <div style="display:flex;gap:10px;flex-wrap:wrap;align-items:center;">
                        <button type="submit" class="btn-success" style="padding:9px 18px;">💾 Header-Banner speichern</button>
                    </div>
                </form>

                {remove_btn_html}
            </div>
        </div>
    </div>
    """


MODULE_TOGGLE_JS = r"""(() => {
  if (window.__salHbModuleToggleBound) return;
  window.__salHbModuleToggleBound = true;
  document.addEventListener('change', async (ev) => {
    const cb = ev.target.closest('input[data-hb-module-toggle]');
    if (!cb) return;
    const aid = cb.dataset.hbArtistId;
    const badge = document.querySelector('[data-hb-module-badge]');
    const manageLink = document.querySelector('[data-hb-manage-link]');
    const sideLink = document.querySelector('[data-hb-sidebar-link]');
    const want = cb.checked;
    cb.disabled = true;
    try {
      const fd = new FormData();
      fd.append('enabled', want ? '1' : '0');
      const r = await fetch(`/api/artist-header-banner/${encodeURIComponent(aid)}/toggle`, {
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

    if f'{path}/header-banner' not in body_txt and 'aria-label="Website und Shop verwalten"' in body_txt:
        disp = "" if enabled else ' style="display:none"'
        side_link = f'<a href="{path}/header-banner" data-hb-sidebar-link="1"{disp}>Header-Banner</a>'
        body_txt = re.sub(
            r'(<a href="/agency/website-news\?artist_id=\d+"[^>]*>Website-News</a>)',
            lambda m: m.group(1) + side_link,
            body_txt,
            count=1,
        )

    if "data-hb-module-toggle" not in body_txt and "Website-Seiten &amp; Module" in body_txt:
        checked = " checked" if enabled else ""
        badge = (
            '<span data-hb-module-badge style="background:#dcfce7;color:#166534;padding:2px 8px;border-radius:999px;font-size:12px;font-weight:700">Aktiv</span>'
            if enabled else
            '<span data-hb-module-badge style="background:#f1f5f9;color:#64748b;padding:2px 8px;border-radius:999px;font-size:12px;font-weight:700">Aus</span>'
        )
        manage_disp = "" if enabled else ' style="display:none"'
        card = (
            '<label style="display:flex;align-items:flex-start;gap:12px;padding:14px;border:1px solid #dbe3ec;border-radius:12px;background:#fff;cursor:pointer">'
            f'<input type="checkbox" data-hb-module-toggle="1" data-hb-artist-id="{artist_id}"{checked} style="width:18px;height:18px;margin-top:2px">'
            f'<span style="flex:1"><strong style="display:flex;align-items:center;gap:8px;flex-wrap:wrap">Header-Banner {badge}</strong>'
            f'<small style="display:block;color:#64748b;margin-top:3px">Titelbild-Banner über der Website mit links überlappendem Logo (Facebook-Style).'
            f'<span data-hb-manage-link{manage_disp}> · <a href="{path}/header-banner">Banner verwalten →</a></span>'
            '</small></span></label>'
        )
        marker = '<h2 style="margin:14px 0 0">🛍️ Shop-Anbieter &amp; Print-on-Demand</h2>'
        if marker in body_txt:
            body_txt = body_txt.replace(marker, card + marker, 1)
        script_tag = '<script src="/api/artist-header-banner/module-toggle.js?v=1.2.0" defer></script>'
        if script_tag not in body_txt:
            body_txt = body_txt.replace("</body>", script_tag + "</body>", 1) if "</body>" in body_txt else (body_txt + script_tag)

    return body_txt


def _inject_public_banner(body_txt: str, artist: dict, st: dict, root: str) -> str:
    if not st["enabled"] or not st["banner_image"] or "sal-hb-hero" in body_txt:
        return body_txt

    logo_src = st["logo_image"] or f"{root}/bild"
    logo_radius = "999px" if st["logo_shape"] == "circle" else "20px"
    h_px = int(st["banner_height"])
    h_mob = max(150, int(round(h_px * 0.62)))
    focal = st["focal_pos"]
    home_href = root or "/"

    banner_css = f"""<style>
.site-nav .brand,header .brand,.topbar .brand{{display:none !important}}
.site-nav,header .nav-row{{justify-content:center !important}}
.sal-hb-hero{{position:relative;max-width:1120px;margin:10px auto 12px;padding:0 16px}}
.sal-hb-cover{{position:relative;width:100%;height:{h_px}px;border-radius:18px;overflow:hidden;border:1px solid rgba(255,255,255,0.12);background:#0f172a;box-shadow:0 16px 40px rgba(0,0,0,0.35)}}
.sal-hb-cover img{{width:100%;height:100%;object-fit:cover;object-position:center {focal};display:block}}
.sal-hb-cover::after{{content:"";position:absolute;inset:0;background:linear-gradient(180deg,rgba(11,15,28,0.05) 35%,rgba(11,15,28,0.72) 100%);pointer-events:none}}
.sal-hb-overlay{{position:relative;z-index:2;display:flex;align-items:flex-end;gap:18px;padding:0 24px;margin-top:-66px}}
.sal-hb-logo-link{{width:132px;height:132px;border-radius:{logo_radius};overflow:hidden;flex:none;border:4px solid #161426;background:#1e1b33;box-shadow:0 12px 30px rgba(0,0,0,0.55);display:block}}
.sal-hb-logo-link img{{width:100%;height:100%;object-fit:cover;display:block}}
.sal-hb-meta{{padding-bottom:8px;min-width:0}}
.sal-hb-meta strong{{display:block;font-size:clamp(20px,3vw,28px);line-height:1.15;color:#fff;text-shadow:0 2px 10px rgba(0,0,0,0.55)}}
.sal-hb-meta span{{display:block;margin-top:4px;font-size:13.5px;color:rgba(248,250,252,0.82)}}
@media(max-width:680px){{
  .sal-hb-cover{{height:{h_mob}px;border-radius:14px}}
  .sal-hb-overlay{{padding:0 14px;margin-top:-46px;gap:12px}}
  .sal-hb-logo-link{{width:92px;height:92px;border-width:3px}}
}}
</style>"""

    banner_html = (
        '<section class="sal-hb-hero" aria-label="Header-Banner">'
        '<div class="sal-hb-cover">'
        f'<img src="{html.escape(st["banner_image"], quote=True)}" alt="{html.escape(artist["name"], quote=True)}">'
        '</div>'
        '<div class="sal-hb-overlay">'
        f'<a class="sal-hb-logo-link" href="{html.escape(home_href, quote=True)}" aria-label="{html.escape(artist["name"], quote=True)}">'
        f'<img src="{html.escape(logo_src, quote=True)}" alt="">'
        '</a>'
        '<div class="sal-hb-meta">'
        f'<strong>{html.escape(artist["name"])}</strong>'
        + (f'<span>{html.escape(st["tagline"])}</span>' if st["tagline"] else '')
        + '</div></div></section>'
    )

    if "</head>" in body_txt:
        body_txt = body_txt.replace("</head>", banner_css + "</head>", 1)
    else:
        body_txt = banner_css + body_txt

    if re.search(r"<header\b[^>]*>", body_txt, flags=re.IGNORECASE):
        body_txt = re.sub(r"(<header\b[^>]*>)", lambda m: banner_html + m.group(1), body_txt, count=1, flags=re.IGNORECASE)
    elif "<main>" in body_txt:
        body_txt = body_txt.replace("<main>", banner_html + "<main>", 1)

    return body_txt


def _install_route_hooks(app, SessionLocal) -> None:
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
        is_public = rpath.startswith("/@{slug}")
        if not (is_backpanel or is_public):
            continue
        if getattr(route, "_sal_hb_v111_hooked", False):
            continue
        orig_app = getattr(route, "app", None)
        if orig_app is None:
            continue

        def _make_wrapped(wrapped_orig, bp_flag, pub_flag):
            async def hb_wrapped(scope, receive, send):
                if scope.get("type") != "http":
                    await wrapped_orig(scope, receive, send)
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
                                    req_path = scope.get("path", "")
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
                                        m_slug = re.match(r"^/@([^/]+)(/.*)?$", req_path)
                                        if m_slug:
                                            slug = urllib.parse.unquote(m_slug.group(1))
                                            sub = (m_slug.group(2) or "").strip("/")
                                            db = SessionLocal()
                                            try:
                                                art = _get_artist_by_slug(db, slug)
                                                if art:
                                                    st = _get_settings(db, art["id"])
                                                    if st["enabled"] and st["banner_image"] and (not sub or st["show_on_subpages"]):
                                                        root = "" if scope.get("sal_custom_domain") else f"/@{art['slug']}"
                                                        body_txt = _inject_public_banner(body_txt, art, st, root)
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

            return hb_wrapped

        route.app = _make_wrapped(orig_app, is_backpanel, is_public)
        route._sal_hb_v111_hooked = True


def register_plugin(app, SessionLocal, get_current_user):
    FALLBACK_UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
    db_init = SessionLocal()
    try:
        ensure_banner_tables(db_init)
    finally:
        db_init.close()

    _install_route_hooks(app, SessionLocal)

    @router.get("/api/artist-header-banner/module-toggle.js")
    def api_hb_toggle_js():
        return HTMLResponse(content=MODULE_TOGGLE_JS, media_type="application/javascript; charset=utf-8", headers={"Cache-Control": "no-cache"})

    @router.get("/api/artist-header-banner/cloud-media/{owner_id}/{storage_key}")
    def api_hb_cloud_media(owner_id: int, storage_key: str):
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
            orig_name = str(row[0] or "banner.jpg")
        finally:
            db.close()

        cloud_dir = (UPLOADS_ROOT / "private-cloud" / str(int(owner_id))).resolve()
        fpath = (cloud_dir / storage_key).resolve()
        if cloud_dir not in fpath.parents or not fpath.is_file():
            raise HTTPException(404)
        mime, _ = mimetypes.guess_type(orig_name)
        return FileResponse(str(fpath), media_type=mime or "image/jpeg", headers={"Cache-Control": "public, max-age=86400"})

    @router.get("/api/artist-header-banner/media/{filename}")
    def api_hb_media(filename: str):
        clean = Path(filename).name
        if not clean or clean != filename or Path(clean).suffix.lower() not in ALLOWED_IMG_EXTS:
            raise HTTPException(404)
        fpath = (FALLBACK_UPLOAD_DIR / clean).resolve()
        if FALLBACK_UPLOAD_DIR not in fpath.parents or not fpath.is_file():
            raise HTTPException(404)
        mime, _ = mimetypes.guess_type(str(fpath))
        return FileResponse(str(fpath), media_type=mime or "image/jpeg", headers={"Cache-Control": "public, max-age=86400"})

    @router.post("/api/artist-header-banner/{artist_id}/toggle")
    def api_hb_toggle(artist_id: int, enabled: str = Form("0"), request: Request = None):
        db = SessionLocal()
        try:
            user = get_current_user(request, db)
            if not _user_can_manage_artist(db, user, artist_id):
                raise HTTPException(403, "Keine Berechtigung.")
            ensure_banner_tables(db)
            want = enabled.strip().lower() in ("1", "true", "yes", "on")
            db.execute(
                text("""
                    INSERT INTO agency_artist_header_banners (artist_id, enabled, updated_at)
                    VALUES (:aid, :en, NOW())
                    ON CONFLICT (artist_id) DO UPDATE SET enabled = EXCLUDED.enabled, updated_at = NOW()
                """),
                {"aid": int(artist_id), "en": want},
            )
            db.commit()
            return JSONResponse({"ok": True, "enabled": want})
        finally:
            db.close()

    @router.get("/agency/artists/{artist_id}/website/header-banner", response_class=HTMLResponse)
    def artist_hb_backpanel(artist_id: int, request: Request, msg: str = ""):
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
            content = _render_backpanel(artist, db, msg=msg)
            import main as app_main
            return HTMLResponse(app_main.render_layout(user, db, "artists", content), headers={"Cache-Control": "no-store"})
        finally:
            db.close()

    @router.post("/agency/artists/{artist_id}/website/header-banner/save")
    async def artist_hb_save(
        artist_id: int,
        enabled: str = Form(""),
        tagline: str = Form(""),
        banner_height: int = Form(280),
        focal_pos: str = Form("center"),
        logo_shape: str = Form("circle"),
        show_on_subpages: str = Form(""),
        banner_file: UploadFile = File(None),
        logo_file: UploadFile = File(None),
        request: Request = None,
    ):
        b_raw = await banner_file.read(MAX_IMG_BYTES + 1) if (banner_file and banner_file.filename) else b""
        l_raw = await logo_file.read(MAX_IMG_BYTES + 1) if (logo_file and logo_file.filename) else b""

        db = SessionLocal()
        try:
            user = get_current_user(request, db)
            if not _user_can_manage_artist(db, user, artist_id):
                raise HTTPException(403)
            ensure_banner_tables(db)
            b_url = _save_image_to_private_cloud(db, int(user.id), banner_file.filename, b_raw) if (b_raw and len(b_raw) <= MAX_IMG_BYTES) else ""
            l_url = _save_image_to_private_cloud(db, int(user.id), logo_file.filename, l_raw) if (l_raw and len(l_raw) <= MAX_IMG_BYTES) else ""
            h_val = max(160, min(520, int(banner_height)))
            f_val = focal_pos if focal_pos in ("top", "center", "bottom") else "center"
            s_val = logo_shape if logo_shape in ("circle", "rounded") else "circle"

            db.execute(
                text("""
                    INSERT INTO agency_artist_header_banners
                    (artist_id, enabled, banner_image, logo_image, tagline, banner_height, focal_pos, logo_shape, show_on_subpages, updated_at)
                    VALUES (:aid, :en, :bimg, :limg, :tag, :bh, :fp, :ls, :sub, NOW())
                    ON CONFLICT (artist_id) DO UPDATE SET
                        enabled = EXCLUDED.enabled,
                        banner_image = CASE WHEN EXCLUDED.banner_image != '' THEN EXCLUDED.banner_image ELSE agency_artist_header_banners.banner_image END,
                        logo_image = CASE WHEN EXCLUDED.logo_image != '' THEN EXCLUDED.logo_image ELSE agency_artist_header_banners.logo_image END,
                        tagline = EXCLUDED.tagline,
                        banner_height = EXCLUDED.banner_height,
                        focal_pos = EXCLUDED.focal_pos,
                        logo_shape = EXCLUDED.logo_shape,
                        show_on_subpages = EXCLUDED.show_on_subpages,
                        updated_at = NOW()
                """),
                {
                    "aid": int(artist_id),
                    "en": bool(enabled),
                    "bimg": b_url,
                    "limg": l_url,
                    "tag": tagline.strip()[:180],
                    "bh": h_val,
                    "fp": f_val,
                    "ls": s_val,
                    "sub": bool(show_on_subpages),
                },
            )
            db.commit()
        finally:
            db.close()
        return RedirectResponse(f"/agency/artists/{artist_id}/website/header-banner?msg=Header-Banner+gespeichert", status_code=303)

    @router.post("/agency/artists/{artist_id}/website/header-banner/remove-image")
    def artist_hb_remove_image(artist_id: int, request: Request = None):
        db = SessionLocal()
        try:
            user = get_current_user(request, db)
            if not _user_can_manage_artist(db, user, artist_id):
                raise HTTPException(403)
            db.execute(
                text("UPDATE agency_artist_header_banners SET banner_image = '', updated_at = NOW() WHERE artist_id = :aid"),
                {"aid": int(artist_id)},
            )
            db.commit()
        finally:
            db.close()
        return RedirectResponse(f"/agency/artists/{artist_id}/website/header-banner?msg=Banner-Bild+entfernt", status_code=303)

    app.include_router(router)
