"""Header-Banner Backpanel & Medien-Routen (integriert in agency_artist_website.py)."""
import html
import mimetypes
import re
from pathlib import Path

from fastapi import Depends, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse
from sqlalchemy import text

from modules.artist_website_ext.common import (
    ALLOWED_IMG_EXTS,
    HIDDEN_CLOUD_FOLDER,
    MAX_IMG_BYTES,
    UPLOADS_ROOT,
    ensure_all_extension_tables,
    save_image_to_private_cloud,
)

FALLBACK_DIR = (UPLOADS_ROOT / "artist_header_banner").resolve()


def _get_settings(db, artist_id: int) -> dict:
    ensure_all_extension_tables(db)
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


def register_header_banner_routes(app, get_db, website_manager, workspace, Artist, ArtistWebsite) -> None:
    FALLBACK_DIR.mkdir(parents=True, exist_ok=True)

    @app.get("/api/artist-header-banner/cloud-media/{owner_id}/{storage_key}")
    def ext_hb_cloud_media(owner_id: int, storage_key: str, db=Depends(get_db)):
        if not re.fullmatch(r"[a-f0-9]{64}", storage_key):
            raise HTTPException(404)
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
        cloud_dir = (UPLOADS_ROOT / "private-cloud" / str(int(owner_id))).resolve()
        fpath = (cloud_dir / storage_key).resolve()
        if cloud_dir not in fpath.parents or not fpath.is_file():
            raise HTTPException(404)
        mime, _ = mimetypes.guess_type(orig_name)
        return FileResponse(str(fpath), media_type=mime or "image/jpeg", headers={"Cache-Control": "public, max-age=86400"})

    @app.get("/api/artist-header-banner/media/{filename}")
    def ext_hb_media(filename: str):
        clean = Path(filename).name
        if not clean or clean != filename or Path(clean).suffix.lower() not in ALLOWED_IMG_EXTS:
            raise HTTPException(404)
        fpath = (FALLBACK_DIR / clean).resolve()
        if FALLBACK_DIR not in fpath.parents or not fpath.is_file():
            raise HTTPException(404)
        mime, _ = mimetypes.guess_type(str(fpath))
        return FileResponse(str(fpath), media_type=mime or "image/jpeg", headers={"Cache-Control": "public, max-age=86400"})

    @app.post("/api/artist-header-banner/{artist_id}/toggle")
    def ext_hb_toggle(artist_id: int, enabled: str = Form("0"), db=Depends(get_db), user=Depends(website_manager)):
        ensure_all_extension_tables(db)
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

    @app.get("/agency/artists/{artist_id}/website/header-banner")
    def ext_hb_backpanel(artist_id: int, msg: str = "", db=Depends(get_db), user=Depends(website_manager)):
        artist = db.get(Artist, artist_id)
        if not artist:
            raise HTTPException(404)
        site = db.get(ArtistWebsite, artist_id)
        st = _get_settings(db, artist_id)
        aname = artist.name
        slug = site.slug if site else ""
        preview_logo = st["logo_image"] or (f"/@{slug}/bild" if slug else "")
        logo_radius = "999px" if st["logo_shape"] == "circle" else "18px"
        bg_style = (
            f"background:url('{html.escape(st['banner_image'], quote=True)}') center {st['focal_pos']}/cover no-repeat;"
            if st["banner_image"]
            else "background:linear-gradient(135deg,#1e1b4b,#312e81,#0f172a);"
        )
        preview_html = f"""
        <div style="margin:0 0 20px;border-radius:14px;overflow:visible;border:1px solid #cbd5e1;background:#0f172a;padding-bottom:14px;max-width:760px;">
            <div style="position:relative;height:{min(220, st['banner_height'])}px;border-radius:14px 14px 0 0;overflow:hidden;{bg_style}">
                <div style="position:absolute;inset:0;background:linear-gradient(180deg,rgba(15,23,42,.08),rgba(15,23,42,.68));"></div>
            </div>
            <div style="display:flex;align-items:flex-end;gap:14px;padding:0 18px;margin-top:-46px;position:relative;z-index:2;">
                <div style="width:92px;height:92px;border-radius:{logo_radius};border:4px solid #0f172a;background:#1e293b;overflow:hidden;flex:none;box-shadow:0 8px 22px rgba(0,0,0,.45);">
                    {f'<img src="{html.escape(preview_logo, quote=True)}" alt="" style="width:100%;height:100%;object-fit:cover;display:block;">' if preview_logo else ''}
                </div>
                <div style="padding-bottom:4px;color:#f8fafc;">
                    <strong style="font-size:18px;display:block;">{html.escape(aname)}</strong>
                    {f'<span style="font-size:12.5px;color:#cbd5e1;">{html.escape(st["tagline"])}</span>' if st["tagline"] else '<span style="font-size:12px;color:#94a3b8;">Vorschau: Banner über dem Menü (doppeltes Logo oben wird ausgeblendet)</span>'}
                </div>
            </div>
        </div>
        """
        remove_btn = (
            f'<form method="post" action="/agency/artists/{artist_id}/website/header-banner/remove-image" '
            'style="margin-top:12px;" onsubmit="return confirm(\'Hochgeladenes Banner-Bild entfernen?\');">'
            '<button type="submit" class="btn-danger" style="padding:6px 12px;font-size:12px;">🗑 Banner-Bild entfernen</button></form>'
            if st["banner_image"] else ""
        )
        body = f"""
        {preview_html}
        <form method="post" action="/agency/artists/{artist_id}/website/header-banner/save" enctype="multipart/form-data" style="display:flex;flex-direction:column;gap:14px;max-width:760px;">
            <label style="display:inline-flex;align-items:center;gap:8px;font-weight:700;cursor:pointer;">
                <input type="checkbox" name="enabled" value="1" {"checked" if st["enabled"] else ""} style="width:auto;">
                Header-Banner über dem Menü auf der Künstler-Website anzeigen
            </label>
            <div style="display:grid;grid-template-columns:1fr 1fr;gap:12px;">
                <label style="font-size:12px;font-weight:700;">Header-Banner-Bild hochladen (→ <code>.KuenstlerWebsite</code>)
                    <input type="file" name="banner_file" accept="image/*" style="width:100%;margin-top:4px;background:#fff;">
                    <small style="color:#64748b;">Empfohlen: Querformat, z. B. 1600 × 450 px</small>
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
                <label style="font-size:12px;font-weight:700;">Bild-Fokus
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
            <div><button type="submit" class="btn-success" style="padding:9px 18px;">💾 Header-Banner speichern</button></div>
        </form>
        {remove_btn}
        """
        return workspace(db, user, artist_id, "header-banner", f"Header-Banner · {aname}", body, msg)

    @app.post("/agency/artists/{artist_id}/website/header-banner/save")
    async def ext_hb_save(
        artist_id: int,
        enabled: str = Form(""),
        tagline: str = Form(""),
        banner_height: int = Form(280),
        focal_pos: str = Form("center"),
        logo_shape: str = Form("circle"),
        show_on_subpages: str = Form(""),
        banner_file: UploadFile = File(None),
        logo_file: UploadFile = File(None),
        db=Depends(get_db),
        user=Depends(website_manager),
    ):
        b_raw = await banner_file.read(MAX_IMG_BYTES + 1) if (banner_file and banner_file.filename) else b""
        l_raw = await logo_file.read(MAX_IMG_BYTES + 1) if (logo_file and logo_file.filename) else b""
        ensure_all_extension_tables(db)
        b_url = save_image_to_private_cloud(db, int(user.id), banner_file.filename, b_raw, route_prefix="/api/artist-header-banner", fallback_subdir="artist_header_banner") if (b_raw and len(b_raw) <= MAX_IMG_BYTES) else ""
        l_url = save_image_to_private_cloud(db, int(user.id), logo_file.filename, l_raw, route_prefix="/api/artist-header-banner", fallback_subdir="artist_header_banner") if (l_raw and len(l_raw) <= MAX_IMG_BYTES) else ""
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
            {"aid": int(artist_id), "en": bool(enabled), "bimg": b_url, "limg": l_url, "tag": tagline.strip()[:180], "bh": h_val, "fp": f_val, "ls": s_val, "sub": bool(show_on_subpages)},
        )
        db.commit()
        return RedirectResponse(f"/agency/artists/{artist_id}/website/header-banner?msg=Header-Banner+gespeichert", status_code=303)

    @app.post("/agency/artists/{artist_id}/website/header-banner/remove-image")
    def ext_hb_remove_image(artist_id: int, db=Depends(get_db), user=Depends(website_manager)):
        db.execute(text("UPDATE agency_artist_header_banners SET banner_image = '', updated_at = NOW() WHERE artist_id = :aid"), {"aid": int(artist_id)})
        db.commit()
        return RedirectResponse(f"/agency/artists/{artist_id}/website/header-banner?msg=Banner-Bild+entfernt", status_code=303)
