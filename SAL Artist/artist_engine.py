# ==============================================================================
# SAL Artist – Eigenständige Datenbank- & Modul-Engine
# ==============================================================================
# Bindet alle physisch in `SAL Artist/modules/` liegenden Artist-Module
# (Website, Header-Banner, Fotos/Galerie, Mail-Server, Module, Menü, News Pro,
# Kummerkasten, Forum, Live-Stream, Künstler-Shop, Releases & Linklisten)
# direkt an die PostgreSQL-Datenbank (DATABASE_URL) und das Upload-Volume an.
# ==============================================================================

from __future__ import annotations

import html
import io
import os
import re
from pathlib import Path
from typing import Any, Callable

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, Response
from sqlalchemy import Boolean, Column, DateTime, ForeignKey, Integer, JSON, LargeBinary, String, Text, create_engine, text
from sqlalchemy.orm import Session, declarative_base, deferred, sessionmaker

try:
    from PIL import Image
except Exception:
    Image = None  # type: ignore

DATABASE_URL = (os.getenv("DATABASE_URL") or "").strip()
UPLOADS_DIR = Path(os.getenv("SAL_UPLOADS_DIR") or os.getenv("SAL_AGENCY_UPLOADS_DIR") or "/app/uploads").resolve()
UPLOADS_DIR.mkdir(parents=True, exist_ok=True)

Base = declarative_base()
engine = create_engine(
    DATABASE_URL,
    pool_size=5,
    max_overflow=10,
    pool_recycle=300,
    pool_timeout=20,
    pool_pre_ping=True,
) if DATABASE_URL else None
SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine) if engine is not None else None
_DB_ARTISTS_CACHE: dict[str, Any] = {"ts": 0.0, "rows": []}


class User(Base):
    __tablename__ = "users"
    id = Column(Integer, primary_key=True)
    username = Column(String(120), unique=True, nullable=False)
    password_hash = Column(String(255), nullable=False, default="")
    role = Column(String(50), nullable=False, default="artist")
    email = Column(String(254), nullable=True)
    display_name = Column(String(160), nullable=True)
    allowed_views = Column(Text, nullable=True)
    allowed_groups = Column(Text, nullable=True)


class CloudItem(Base):
    """Shared Agency table referenced by website and link-list images."""
    __tablename__ = "cloud_items"
    id = Column(Integer, primary_key=True)
    name = Column(String)
    is_folder = Column(Boolean, default=False)
    parent_id = Column(Integer, nullable=True, index=True)
    owner = Column(String)
    perm_type = Column(String, default="public")
    allowed_group = Column(String)
    allowed_users = Column(String)
    file_size = Column(Integer, default=0)
    share_token = Column(String, index=True)
    created_at = Column(DateTime)


class PermissionGroup(Base):
    __tablename__ = "permission_groups"
    id = Column(Integer, primary_key=True)
    name = Column(String(120), nullable=False, unique=True)


class PermissionGroupMember(Base):
    __tablename__ = "permission_group_members"
    group_id = Column(Integer, ForeignKey("permission_groups.id", ondelete="CASCADE"), primary_key=True)
    user_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)


class Artist(Base):
    __tablename__ = "agency_artists"
    id = Column(Integer, primary_key=True)
    name = Column(String(160), nullable=False)
    contact = Column(String(320), nullable=False, default="")
    notes = Column(Text, nullable=False, default="")


class ArtistProfile(Base):
    __tablename__ = "agency_artist_profiles"
    artist_id = Column(Integer, ForeignKey(Artist.id), primary_key=True)
    genre = Column(String(120), nullable=False, default="")
    photo_url = Column(String(2048), nullable=False, default="")
    website = Column(String(2048), nullable=False, default="")


class ArtistContent(Base):
    __tablename__ = "agency_artist_content"
    artist_id = Column(Integer, ForeignKey(Artist.id), primary_key=True)
    preview = Column(String(280), nullable=False, default="")
    about = Column(Text, nullable=False, default="")
    links = Column(JSON, nullable=False, default=dict)
    image_kind = Column(String(8), nullable=False, default="")
    image = deferred(Column(LargeBinary, nullable=True))


ARTIST_LINK_LABELS = {
    "website_url": "Website",
    "instagram_url": "Instagram",
    "tiktok_url": "TikTok",
    "youtube_url": "YouTube",
    "spotify_url": "Spotify",
    "soundcloud_url": "SoundCloud",
}


def get_db():
    if SessionLocal is None:
        raise HTTPException(503, "DATABASE_URL ist für SAL Artist nicht konfiguriert.")
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def list_db_artists(force: bool = False) -> list[dict[str, Any]]:
    """Liest alle Künstler direkt aus PostgreSQL (mit 30s-Cache zur Reduzierung der DB-Zugriffe)."""
    import time as _t
    if SessionLocal is None:
        return []
    now = _t.time()
    if not force and _DB_ARTISTS_CACHE["rows"] and (now - float(_DB_ARTISTS_CACHE["ts"])) < 30.0:
        return list(_DB_ARTISTS_CACHE["rows"])
    db = SessionLocal()
    try:
        try:
            rows = db.execute(text("""
                SELECT a.id, a.name, COALESCE(w.slug, ''), COALESCE(w.primary_domain, '')
                FROM agency_artists a
                LEFT JOIN agency_artist_websites w ON w.artist_id = a.id
                ORDER BY a.name ASC, a.id ASC
            """)).fetchall()
            out = [
                {"id": int(r[0]), "name": str(r[1] or ""), "slug": str(r[2] or ""), "primary_domain": str(r[3] or "")}
                for r in rows
            ]
        except Exception:
            db.rollback()
            rows = db.execute(text("SELECT id, name FROM agency_artists ORDER BY name ASC, id ASC")).fetchall()
            out = [{"id": int(r[0]), "name": str(r[1] or ""), "slug": "", "primary_domain": ""} for r in rows]
        _DB_ARTISTS_CACHE["ts"] = now
        _DB_ARTISTS_CACHE["rows"] = out
        return list(out)
    except Exception:
        return list(_DB_ARTISTS_CACHE["rows"])
    finally:
        db.close()


def prepare_artist_image(raw: bytes, max_size: int = 1600) -> tuple[bytes, str, str]:
    if not raw:
        raise HTTPException(400, "Leere Bilddatei.")
    if Image is not None:
        try:
            im = Image.open(io.BytesIO(raw))
            if im.mode not in ("RGB", "RGBA"):
                im = im.convert("RGB")
            im.thumbnail((max_size, max_size))
            out = io.BytesIO()
            im.save(out, format="WEBP", quality=86)
            return out.getvalue(), "image/webp", ".webp"
        except Exception:
            pass
    return raw, "image/jpeg", ".jpg"


def install_standalone_artist_modules(
    app: FastAPI,
    get_session_user: Callable[[Request], dict[str, str] | None],
    render_shell: Callable[[Request, str, str, str], HTMLResponse],
) -> bool:
    """
    Installiert alle Artist-Module direkt im SAL Artist Container auf Basis
    der gemeinsamen PostgreSQL-Datenbank (ohne Proxy-Umweg).
    """
    if engine is None or SessionLocal is None:
        return False

    from modules.agency_artist_links import install_artist_links
    from modules.agency_artist_website import install_artist_website

    def _resolve_db_user(request: Request, db: Session) -> User | None:
        sess = get_session_user(request)
        if not sess:
            return None
        uname = str(sess.get("username") or "").strip()
        u = db.query(User).filter(User.username == uname).first() if uname else None
        if not u and str(sess.get("role") or "") == "admin":
            u = db.query(User).filter(User.role == "admin").order_by(User.id.asc()).first()
        return u

    def account(request: Request, db: Session = Depends(get_db)) -> User:
        u = _resolve_db_user(request, db)
        if not u:
            raise HTTPException(401, "Anmeldung erforderlich.")
        return u

    def admin(user: User = Depends(account)) -> User:
        if (user.role or "").lower() != "admin":
            raise HTTPException(403, "Nur für Administratoren.")
        return user

    def current_user(request: Request, db: Session = Depends(get_db)) -> User | None:
        return _resolve_db_user(request, db)

    def set_session_cookie(response: Response, user: User) -> Response:
        return response

    def portal_page(db: Session, user: User, section: str, title: str, body: str, notice: str = "", sidebar: str = ""):
        # Wird von den nativen Artist-Modulen zurückgegeben – kompakt im modernen Artist-Stil
        notice_html = f'<div class="alert alert-ok">{html.escape(notice)}</div>' if notice else ""
        return HTMLResponse(
            f"""<!doctype html><html lang="de"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
            <title>{html.escape(str(title))} – SAL Artist</title>
            <style>
              body{{margin:0;padding:18px 22px;font-family:'Inter',-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,sans-serif;background:#f8fafc;color:#0f172a;line-height:1.5;}}
              .card,section{{background:#fff;border:1px solid #e2e8f0;border-radius:14px;padding:18px 20px;margin-bottom:16px;box-shadow:0 1px 3px rgba(15,23,42,.05);}}
              h1,h2,h3{{margin-top:0;color:#0f172a;}}
              input[type=text],input[type=email],input[type=url],input[type=date],input[type=number],input[type=password],select,textarea{{width:100%;box-sizing:border-box;padding:9px 11px;border:1px solid #cbd5e1;border-radius:9px;font-size:14px;background:#fff;}}
              button,.btn{{display:inline-flex;align-items:center;gap:6px;padding:8px 14px;border-radius:9px;border:1px solid #cbd5e1;background:#2563eb;color:#fff;font-size:13px;font-weight:600;cursor:pointer;text-decoration:none;}}
              button.secondary,.btn.secondary{{background:#fff;color:#0f172a;}}
              label{{display:block;font-size:13px;font-weight:600;color:#334155;margin-bottom:4px;}}
              label.check{{display:flex;align-items:center;gap:8px;}}
              label.check input{{width:auto;}}
              .alert-ok{{background:#dcfce7;color:#166534;border:1px solid #86efac;padding:11px 14px;border-radius:10px;margin-bottom:14px;}}
              table{{width:100%;border-collapse:collapse;font-size:14px;}}
              th,td{{text-align:left;padding:9px 10px;border-bottom:1px solid #e2e8f0;}}
              .artist-workspace-navs{{display:none !important;}}
              dialog[data-platform-dialog], dialog.pc-upload-dialog, dialog.pc-review-dialog {{
                width: min(1140px, 95vw) !important;
                max-width: 1140px !important;
                max-height: 88vh !important;
                margin: 24px auto auto !important;
                border-radius: 18px !important;
                padding: 22px 26px !important;
                overflow-y: auto !important;
                box-shadow: 0 24px 60px rgba(15,23,42,.35) !important;
              }}
              dialog[data-platform-dialog] [data-dialog-fields] {{
                display: grid !important;
                grid-template-columns: repeat(2, minmax(0, 1fr)) !important;
                gap: 12px 22px !important;
                align-items: start !important;
              }}
              dialog[data-platform-dialog] [data-dialog-fields] > *:has(textarea),
              dialog[data-platform-dialog] [data-dialog-fields] > fieldset,
              dialog[data-platform-dialog] [data-dialog-fields] > details,
              dialog[data-platform-dialog] [data-dialog-fields] > hr,
              dialog[data-platform-dialog] [data-dialog-fields] > h3,
              dialog[data-platform-dialog] [data-dialog-fields] > h4,
              dialog[data-platform-dialog] [data-dialog-fields] > .pc-bulk-box,
              dialog[data-platform-dialog] [data-dialog-fields] > .pc-section-box {{
                grid-column: 1 / -1 !important;
              }}
              @media (max-width: 780px) {{
                dialog[data-platform-dialog] [data-dialog-fields] {{
                  grid-template-columns: 1fr !important;
                }}
              }}
            </style></head><body>
            <h2 style="margin:0 0 14px;">{html.escape(str(title))}</h2>
            {notice_html}{body}
            <script>
              (() => {{
                const sendH = () => {{
                  try {{
                    const h = Math.max(document.documentElement.scrollHeight, document.body.scrollHeight, 760);
                    window.parent.postMessage({{ type: 'sal-artist-height', h }}, '*');
                  }} catch (_) {{}}
                }};
                const origShowModal = HTMLDialogElement.prototype.showModal;
                HTMLDialogElement.prototype.showModal = function(...args) {{
                  const res = origShowModal.apply(this, args);
                  try {{
                    window.scrollTo({{ top: 0, behavior: 'instant' }});
                    window.parent.postMessage({{ type: 'sal-artist-scroll-top' }}, '*');
                  }} catch (_) {{}}
                  return res;
                }};
                window.addEventListener('load', sendH);
                new MutationObserver(sendH).observe(document.documentElement, {{ childList: true, subtree: true }});
                setInterval(sendH, 800);
              }})();
            </script>
            </body></html>"""
        )

    artist_websites_holder: dict[str, Any] = {}

    def artist_manager(artist_id: int, db: Session = Depends(get_db), user: User = Depends(account)) -> User:
        a = db.get(Artist, artist_id)
        if not a:
            raise HTTPException(404, "Künstler nicht gefunden.")
        aw = artist_websites_holder.get("svc")
        if aw and not aw.can_manage(db, user, artist_id):
            raise HTTPException(403, "Keine Berechtigung für diesen Künstler.")
        return user

    artist_link_lists = install_artist_links(
        app, Base, get_db, artist_manager, portal_page, Artist,
        lambda *args: artist_websites_holder["svc"].workspace(*args),
        ArtistContent, ArtistProfile, prepare_artist_image,
    )
    artist_websites = install_artist_website(
        app, Base, get_db, portal_page, Artist, ArtistProfile, ArtistContent,
        artist_link_lists, ARTIST_LINK_LABELS, UPLOADS_DIR,
        account, admin, prepare_artist_image, User, current_user, set_session_cookie,
    )
    artist_websites_holder["svc"] = artist_websites

    @app.get("/agency/platform-content.js", include_in_schema=False)
    def serve_platform_content_js():
        p = Path(__file__).resolve().parent / "modules" / "agency_platform_content.js"
        if not p.exists():
            raise HTTPException(404)
        return Response(content=p.read_bytes(), media_type="application/javascript", headers={"Cache-Control": "no-cache"})

    @app.get("/agency/cloud/media-picker.js", include_in_schema=False)
    def serve_cloud_media_picker_js():
        p = Path(__file__).resolve().parent / "modules" / "cloud_media_picker.js"
        if not p.exists():
            raise HTTPException(404)
        return Response(content=p.read_bytes(), media_type="application/javascript", headers={"Cache-Control": "no-cache"})

    @app.get("/agency/artists/{artist_id}/image")
    def artist_image(artist_id: int, db: Session = Depends(get_db)):
        content = db.get(ArtistContent, artist_id)
        if not content or not content.image:
            raise HTTPException(404, "Kein Bild vorhanden.")
        return Response(content=bytes(content.image), media_type="image/webp")

    @app.get("/agency/artists/{artist_id}/videos")
    def manage_platform_videos(artist_id: int, db: Session = Depends(get_db), user: User = Depends(artist_manager)):
        from modules.agency_platform_content import platform_content
        artist = db.get(Artist, artist_id)
        if not artist:
            raise HTTPException(404, "Künstler nicht gefunden.")
        body = platform_content(artist_id, "video")
        body += (
            f'<p style="margin-top:14px"><a class="btn secondary" href="/agency/artists/{artist_id}/website/seiten/videos">'
            'Videos auf der Künstlerwebsite bearbeiten</a></p>'
        )
        return artist_websites.workspace(db, user, artist_id, "videos", f"Videos · {artist.name}", body, "")

    @app.api_route("/agency/artists/{artist_id}/platform-content/music{subpath:path}", methods=["GET", "POST", "PUT", "PATCH", "DELETE"])
    async def native_platform_music_bridge(artist_id: int, subpath: str, request: Request, db: Session = Depends(get_db), user: User = Depends(artist_manager)):
        """Direkte SAL-Music-Katalog-Bridge für Releases, Tracks, Cover, recordJet-ZIP & Bulk-Metadaten."""
        import httpx
        from fastapi.responses import JSONResponse
        base_url = (os.getenv("SAL_MUSIC_API_URL") or os.getenv("SAL_MUSIC_INTERNAL_URL") or "http://sal-music:8000").strip().rstrip("/")
        key = (os.getenv("SAL_MUSIC_API_KEY") or os.getenv("SAL_SESSION_SECRET") or "").strip()
        source = (os.getenv("SAL_MUSIC_SOURCE_ID") or "sal-agency").strip()
        qs = request.url.query
        target = f"{base_url}/api/agency/v1/{source}/artists/{artist_id}/catalog{subpath}" + (f"?{qs}" if qs else "")
        headers = {"Authorization": f"Bearer {key}"}
        if request.headers.get("content-type"):
            headers["Content-Type"] = request.headers["content-type"]
        body = await request.body()
        try:
            async with httpx.AsyncClient(timeout=120.0) as client:
                r = await client.request(request.method, target, headers=headers, content=body if body else None)
        except Exception as exc:
            raise HTTPException(503, f"SAL Music nicht erreichbar: {exc}")
        ct = (r.headers.get("content-type") or "").lower()
        if "application/json" in ct:
            try:
                data = r.json()
                if isinstance(data, dict) and not subpath:
                    data["is_admin"] = (user.role or "").lower() == "admin"
                return JSONResponse(data, status_code=r.status_code, headers={"Cache-Control": "no-store"})
            except Exception:
                pass
        out_headers = {"Cache-Control": "no-store"}
        if r.headers.get("content-disposition"):
            out_headers["Content-Disposition"] = r.headers["content-disposition"]
        return Response(content=r.content, status_code=r.status_code, media_type=r.headers.get("content-type"), headers=out_headers)

    @app.api_route("/agency/artists/{artist_id}/platform-content/video{subpath:path}", methods=["GET", "POST", "PUT", "PATCH", "DELETE"])
    async def native_platform_video_bridge(artist_id: int, subpath: str, request: Request, db: Session = Depends(get_db), user: User = Depends(artist_manager)):
        """Direkte SAL-Videos-Bridge für das Video-Verwaltungsmodul (mit exaktem sal-videos-artist-content JWT)."""
        import httpx, jwt, time
        base_url = (os.getenv("SAL_VIDEO_INTERNAL_URL") or "http://sal-videos:8000").strip().rstrip("/")
        secret = (os.getenv("SAL_VIDEO_SSO_SECRET") or os.getenv("SAL_SUITE_SSO_SECRET") or os.getenv("SAL_SESSION_SECRET") or "").strip()
        tok = jwt.encode(
            {
                "iss": "sal-agency",
                "aud": "sal-videos-artist-content",
                "sub": str(user.id),
                "artist_id": int(artist_id),
                "exp": int(time.time()) + 120,
            },
            secret,
            algorithm="HS256",
        )
        qs = request.url.query
        if subpath.startswith("/thumb/"):
            vid_id = subpath.split("/thumb/", 1)[1].strip("/")
            target = f"{base_url}/api/videos/{vid_id}/thumbnail"
            headers = {}
        elif subpath == "/search":
            extra = f"artist_id={artist_id}&{qs}" if qs else f"artist_id={artist_id}"
            target = f"{base_url}/internal/agency/videos/search?{extra}"
            headers = {"Authorization": f"Bearer {tok}", "Accept": "application/json"}
        elif subpath == "/podcasts":
            target = f"{base_url}/internal/agency/artists/{artist_id}/podcasts" + (f"?{qs}" if qs else "")
            headers = {"Authorization": f"Bearer {tok}", "Accept": "application/json"}
        else:
            target = f"{base_url}/internal/agency/artists/{artist_id}/videos{subpath}" + (f"?{qs}" if qs else "")
            headers = {"Authorization": f"Bearer {tok}", "Accept": "application/json"}
        if request.headers.get("content-type"):
            headers["Content-Type"] = request.headers["content-type"]
        body = await request.body()
        try:
            async with httpx.AsyncClient(timeout=120.0) as client:
                r = await client.request(request.method, target, headers=headers, content=body if body else None)
        except Exception as exc:
            raise HTTPException(503, f"SAL Videos nicht erreichbar: {exc}")
        return Response(content=r.content, status_code=r.status_code, media_type=r.headers.get("content-type"), headers={"Cache-Control": "no-store"})

    return True
