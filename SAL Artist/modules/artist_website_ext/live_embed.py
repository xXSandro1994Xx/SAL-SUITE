"""SAL Videos Live-Stream & LIVE-Logo Backpanel (integriert in agency_artist_website.py)."""
import html

from fastapi import Depends, Form, HTTPException
from fastapi.responses import JSONResponse, RedirectResponse
from sqlalchemy import text

from modules.artist_website_ext.common import (
    check_channel_live,
    clean_handle,
    clear_live_cache,
    ensure_all_extension_tables,
)


def _get_settings(db, artist_id: int) -> dict:
    ensure_all_extension_tables(db)
    row = db.execute(
        text(
            "SELECT enabled, channel_handle, sal_videos_public_url, embed_chat, force_test_live "
            "FROM agency_artist_live_embed WHERE artist_id = :aid"
        ),
        {"aid": int(artist_id)},
    ).fetchone()
    if not row:
        return {
            "enabled": False,
            "channel_handle": "",
            "sal_videos_public_url": "https://videos.sal-sys.de",
            "embed_chat": True,
            "force_test_live": False,
        }
    return {
        "enabled": bool(row[0]),
        "channel_handle": str(row[1] or ""),
        "sal_videos_public_url": str(row[2] or "https://videos.sal-sys.de").rstrip("/"),
        "embed_chat": bool(row[3]),
        "force_test_live": bool(row[4]),
    }


def register_live_embed_routes(app, get_db, website_manager, workspace, Artist) -> None:
    @app.post("/api/artist-live-embed/{artist_id}/toggle")
    def ext_le_toggle(artist_id: int, enabled: str = Form("0"), db=Depends(get_db), user=Depends(website_manager)):
        ensure_all_extension_tables(db)
        want = enabled.strip().lower() in ("1", "true", "yes", "on")
        db.execute(
            text("""
                INSERT INTO agency_artist_live_embed (artist_id, enabled, force_test_live, updated_at)
                VALUES (:aid, :en, CASE WHEN :en = FALSE THEN FALSE ELSE agency_artist_live_embed.force_test_live END, NOW())
                ON CONFLICT (artist_id) DO UPDATE SET
                    enabled = EXCLUDED.enabled,
                    force_test_live = CASE WHEN EXCLUDED.enabled = FALSE THEN FALSE ELSE agency_artist_live_embed.force_test_live END,
                    updated_at = NOW()
            """),
            {"aid": int(artist_id), "en": want},
        )
        db.commit()
        clear_live_cache()
        return JSONResponse({"ok": True, "enabled": want})

    @app.get("/agency/artists/{artist_id}/website/live-embed")
    def ext_le_backpanel(artist_id: int, msg: str = "", check: int = 0, db=Depends(get_db), user=Depends(website_manager)):
        artist = db.get(Artist, artist_id)
        if not artist:
            raise HTTPException(404)
        st = _get_settings(db, artist_id)
        live_info = check_channel_live(st["channel_handle"], st["sal_videos_public_url"], force_test=st["force_test_live"], bypass_cache=bool(check))
        live_pill = (
            '<span class="badge bg-prio">🔴 AKTUELL LIVE</span>'
            if live_info["is_live"]
            else '<span class="badge bg-slate">⚪ Aktuell offline</span>'
        )
        body = f"""
        <div style="display:flex;gap:10px;align-items:center;flex-wrap:wrap;margin-bottom:14px;">
            {live_pill}
            <a href="/agency/artists/{artist_id}/website/live-embed?check=1" class="btn btn-cyan" style="padding:5px 10px;font-size:12px;">🔄 Live-Status jetzt prüfen</a>
        </div>
        <p style="font-size:13px;color:#475569;margin-top:0;">
            Sobald der verknüpfte Kanal auf <b>SAL Videos</b> live geht, erscheint auf der Startseite automatisch der eingebettete Livestream inkl. Chat.
            Das Künstler-Logo bekommt auf allen Seiten einen pulsierenden <b>roten Live-Rahmen</b> und das rote <b>LIVE</b>-Badge am unteren Rand mit Direktlink zum Stream.
        </p>
        <form method="post" action="/agency/artists/{artist_id}/website/live-embed/save" style="display:flex;flex-direction:column;gap:12px;max-width:680px;">
            <label style="display:inline-flex;align-items:center;gap:8px;font-weight:700;cursor:pointer;">
                <input type="checkbox" name="enabled" value="1" {"checked" if st["enabled"] else ""} style="width:auto;">
                Automatische Live-Erkennung &amp; Startseiten-Einbettung aktivieren
            </label>
            <div style="display:grid;grid-template-columns:1fr 1fr;gap:12px;">
                <label style="font-size:12px;font-weight:700;">Verknüpfter SAL-Videos-Kanal *
                    <input name="channel_handle" value="{html.escape(('@' + st['channel_handle']) if st['channel_handle'] else '', quote=True)}" placeholder="z. B. @EmpathicLeon" style="width:100%;margin-top:4px;">
                </label>
                <label style="font-size:12px;font-weight:700;">Öffentliche SAL-Videos-Adresse
                    <input name="sal_videos_public_url" value="{html.escape(st['sal_videos_public_url'], quote=True)}" placeholder="https://videos.sal-sys.de" style="width:100%;margin-top:4px;">
                </label>
            </div>
            <label style="display:inline-flex;align-items:center;gap:8px;font-size:13px;font-weight:600;cursor:pointer;">
                <input type="checkbox" name="embed_chat" value="1" {"checked" if st["embed_chat"] else ""} style="width:auto;">
                Live-Chat mit auf der Startseite anzeigen
            </label>
            <label style="display:inline-flex;align-items:center;gap:8px;font-size:13px;font-weight:600;color:#b91c1c;cursor:pointer;">
                <input type="checkbox" name="force_test_live" value="1" {"checked" if st["force_test_live"] else ""} style="width:auto;">
                🧪 Test-Modus: Live-Ansicht (roter Rahmen, LIVE-Badge &amp; Startseiten-Player) zum Testen erzwingen
            </label>
            <div><button type="submit" class="btn-success" style="padding:9px 18px;">💾 Einstellungen speichern</button></div>
        </form>
        """
        return workspace(db, user, artist_id, "live-embed", f"🔴 Live-Stream · {artist.name}", body, msg)

    @app.post("/agency/artists/{artist_id}/website/live-embed/save")
    def ext_le_save(
        artist_id: int,
        enabled: str = Form(""),
        channel_handle: str = Form(""),
        sal_videos_public_url: str = Form("https://videos.sal-sys.de"),
        embed_chat: str = Form(""),
        force_test_live: str = Form(""),
        db=Depends(get_db),
        user=Depends(website_manager),
    ):
        ensure_all_extension_tables(db)
        clean_h = clean_handle(channel_handle)
        pub_u = (sal_videos_public_url or "https://videos.sal-sys.de").strip().rstrip("/")[:255]
        db.execute(
            text("""
                INSERT INTO agency_artist_live_embed
                (artist_id, enabled, channel_handle, sal_videos_public_url, embed_chat, force_test_live, updated_at)
                VALUES (:aid, :en, :ch, :pub, :chat, :ftest, NOW())
                ON CONFLICT (artist_id) DO UPDATE SET
                    enabled = EXCLUDED.enabled,
                    channel_handle = EXCLUDED.channel_handle,
                    sal_videos_public_url = EXCLUDED.sal_videos_public_url,
                    embed_chat = EXCLUDED.embed_chat,
                    force_test_live = EXCLUDED.force_test_live,
                    updated_at = NOW()
            """),
            {"aid": int(artist_id), "en": bool(enabled), "ch": clean_h, "pub": pub_u, "chat": bool(embed_chat), "ftest": bool(force_test_live)},
        )
        db.commit()
        clear_live_cache()
        return RedirectResponse(f"/agency/artists/{artist_id}/website/live-embed?msg=Live-Einstellungen+gespeichert", status_code=303)
