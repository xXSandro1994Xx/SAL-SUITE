"""Branding-, Changelog- und Bild-Metadaten-Routen der SAL Suite."""
import html
import os
import urllib.parse
from fastapi import Depends, Form, Request
from fastapi.responses import JSONResponse, RedirectResponse
from sqlalchemy.orm import Session

from modules.branding import (
    SUITE_TITLE,
    SUITE_VERSION,
    ensure_branding_settings,
    markdown_to_html,
    read_changelog_md,
    write_changelog_md,
)


def register_branding_and_media_routes(
    app,
    get_db,
    get_current_user,
    Setting,
    ReturnImage,
    ChatMessage,
    uploads_dir: str,
    chat_media_dir: str,
):
    @app.get("/api/changelog")
    def api_get_changelog():
        md_txt = read_changelog_md()
        return JSONResponse({
            "markdown": md_txt,
            "html": markdown_to_html(md_txt),
        })

    @app.post("/admin/save_branding")
    def admin_save_branding(
        suite_title: str = Form(SUITE_TITLE),
        suite_version: str = Form(SUITE_VERSION),
        footer_text: str = Form("Ein Projekt von SAL Suite Maintainer & der GPC GmbH"),
        changelog_md: str = Form(""),
        request: Request = None,
        db: Session = Depends(get_db),
    ):
        user = get_current_user(request, db)
        if user and user.role == "admin":
            ensure_branding_settings(db, Setting)
            for k, val in [
                ("suite_title", suite_title.strip() or SUITE_TITLE),
                ("suite_version", suite_version.strip() or SUITE_VERSION),
                ("footer_text", footer_text.strip() or "Ein Projekt von SAL Suite Maintainer & der GPC GmbH"),
            ]:
                s = db.query(Setting).filter_by(key=k).first()
                if s:
                    s.value = val
                else:
                    db.add(Setting(key=k, value=val))
            db.commit()
            if changelog_md.strip():
                write_changelog_md(changelog_md)
        return RedirectResponse(
            "/?tab=admin&sec=general&gsub=branding&msg=Branding,+Footer+und+CHANGELOG.md+gespeichert",
            status_code=302,
        )

    @app.get("/api/image_info")
    def api_get_image_info(url: str = "", db: Session = Depends(get_db)):
        clean_url = urllib.parse.unquote(url.strip())
        fname = os.path.basename(clean_url)
        if not fname:
            return JSONResponse({"ok": False})

        if "/uploads/" in clean_url:
            fpath = os.path.join(uploads_dir, fname)
            size_kb = round(os.path.getsize(fpath) / 1024, 1) if os.path.exists(fpath) else 0
            rec = db.query(ReturnImage).filter_by(filename=fname).first() if ReturnImage is not None else None
            if rec:
                dt_str = rec.created_at.strftime("%d.%m.%Y %H:%M") if rec.created_at else "-"
                return JSONResponse({
                    "ok": True,
                    "title": f"Foto {rec.invoice_no} – {rec.stage}",
                    "details": (
                        f"📄 Vorgang: <b>{html.escape(rec.invoice_no or '-')}</b> | "
                        f"📌 Status: <b>{html.escape(rec.stage or '-')}</b> | "
                        f"👤 Erfasst von: <b>{html.escape(rec.uploaded_by or '-')}</b> am {dt_str}"
                    ),
                    "size_kb": size_kb,
                })
            return JSONResponse({
                "ok": True,
                "title": f"Hochgeladenes Bild ({fname})",
                "details": f"Datei: {html.escape(fname)}",
                "size_kb": size_kb,
            })

        if "/chat_media/" in clean_url:
            fpath = os.path.join(chat_media_dir, fname)
            size_kb = round(os.path.getsize(fpath) / 1024, 1) if os.path.exists(fpath) else 0
            msg_rec = (
                db.query(ChatMessage)
                .filter(ChatMessage.media_url.like(f"%{fname}%"))
                .order_by(ChatMessage.id.desc())
                .first()
            )
            if msg_rec:
                dt_str = msg_rec.created_at.strftime("%d.%m.%Y %H:%M") if msg_rec.created_at else "-"
                ch_info = (
                    f"1:1 an {msg_rec.recipient_user}"
                    if msg_rec.recipient_user
                    else f"Gruppe: {msg_rec.channel}"
                )
                return JSONResponse({
                    "ok": True,
                    "title": f"Chat-Bild von {msg_rec.sender} ({dt_str})",
                    "details": (
                        f"💬 {html.escape(ch_info)} | "
                        f"👤 Gesendet von: <b>{html.escape(msg_rec.sender or '-')}</b> "
                        f"({html.escape(msg_rec.department or '-')}) am {dt_str}"
                    ),
                    "size_kb": size_kb,
                })
            return JSONResponse({
                "ok": True,
                "title": f"Chat-Bild ({fname})",
                "details": f"Datei: {html.escape(fname)}",
                "size_kb": size_kb,
            })

        return JSONResponse({"ok": False})
