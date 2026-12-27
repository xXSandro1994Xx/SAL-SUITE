"""Playlisten- und Freigabe-Modul für SAL Music."""
import re
import secrets

from fastapi import Depends, HTTPException, Request
from fastapi.responses import JSONResponse, RedirectResponse
from sqlalchemy import select
from sqlalchemy.orm import Session, joinedload

from app.models import Playlist, PlaylistShare, PlaylistTrack, Track, User


def install_playlists_module(app, get_db, require_user, csrf_token, checked_form, page):
    def owned_playlist(playlist_id: int, user: User, db: Session) -> Playlist:
        playlist = db.get(Playlist, playlist_id)
        if playlist is None or playlist.user_id != user.id:
            raise HTTPException(status_code=404, detail="Playlist nicht gefunden.")
        return playlist

    def render_playlist(request: Request, db: Session, playlist: Playlist, *, can_edit: bool, share_token: str | None):
        query = (
            select(PlaylistTrack)
            .join(Track)
            .where(PlaylistTrack.playlist_id == playlist.id)
            .options(joinedload(PlaylistTrack.track).joinedload(Track.artist))
            .order_by(PlaylistTrack.id)
        )
        if not can_edit:
            query = query.where(Track.status == "approved")
        entries = db.scalars(query).all()
        response = page(
            request,
            "playlist.html",
            playlist=playlist,
            entries=entries,
            can_edit=can_edit,
            share_token=share_token,
            collaboration_invite=playlist.collaboration_token if can_edit else None,
            collaboration_form=request.url.path.startswith("/collaborate-playlists/"),
        )
        response.headers["Cache-Control"] = "private, no-store"
        response.headers["Referrer-Policy"] = "same-origin"
        response.headers["X-Robots-Tag"] = "noindex, nofollow"
        return response

    @app.get("/playlists")
    def playlists_page(request: Request, db: Session = Depends(get_db)):
        require_user(request, db)
        return RedirectResponse("/library?view=playlists", status_code=303)

    @app.get("/api/playlists")
    def playlist_choices(request: Request, db: Session = Depends(get_db)):
        user = require_user(request, db)
        playlists = db.scalars(
            select(Playlist).where(Playlist.user_id == user.id).order_by(Playlist.name, Playlist.id)
        ).all()
        return JSONResponse(
            {
                "playlists": [{"id": playlist.id, "name": playlist.name} for playlist in playlists],
                "csrf_token": csrf_token(request),
            },
            headers={"Cache-Control": "private, no-store"},
        )

    @app.get("/api/playlists/{playlist_id}/tracks")
    def playlist_tracks_api(playlist_id: int, request: Request, db: Session = Depends(get_db)):
        from app.main import can_play_track, current_user, public_release_url
        from app.models import Artist

        user = current_user(request)
        playlist = db.get(Playlist, playlist_id)
        owner = bool(playlist and user and playlist.user_id == user.id)
        if not playlist or (not owner and playlist.visibility != "public"):
            raise HTTPException(status_code=404, detail="Playlist nicht gefunden.")

        query = (
            select(PlaylistTrack)
            .join(Track)
            .where(PlaylistTrack.playlist_id == playlist.id)
            .options(joinedload(PlaylistTrack.track).joinedload(Track.artist), joinedload(PlaylistTrack.track).joinedload(Track.album))
            .order_by(PlaylistTrack.id)
        )
        if not owner:
            query = query.where(Track.status == "approved")
        entries = db.scalars(query).all()

        items = []
        playlist_cover = None
        for entry in entries:
            t = entry.track
            if not t or not can_play_track(t, user):
                continue
            cover_url = f"/tracks/{t.id}/cover" if (t.cover_filename or t.source_cover_url) else None
            if not cover_url and t.album_id:
                cov_t = db.scalar(
                    select(Track)
                    .where(
                        Track.album_id == t.album_id,
                        Track.status == "approved",
                        (Track.cover_filename.is_not(None) | Track.source_cover_url.is_not(None)),
                    )
                    .order_by(Track.sort_order, Track.id)
                    .limit(1)
                )
                if cov_t:
                    cover_url = f"/tracks/{cov_t.id}/cover"
            if not playlist_cover and cover_url:
                playlist_cover = cover_url
            album_artist = db.get(Artist, t.album.artist_id) if t.album else t.artist
            items.append(
                {
                    "id": t.id,
                    "title": t.title,
                    "artist": t.artist.name if t.artist else "",
                    "artist_url": f"/@{t.artist.handle}" if (t.artist and t.artist.handle) else (f"/artists/{t.artist.id}" if t.artist else "/"),
                    "track_url": public_release_url(t, t.artist),
                    "release_title": t.album.title if t.album else t.title,
                    "release_url": public_release_url(t.album, album_artist) if t.album else public_release_url(t, t.artist),
                    "release_type": t.album.release_type if t.album else "single",
                    "cover": cover_url,
                    "lyrics": t.lyrics or "",
                    "lyrics_synced": t.lyrics_synced or "",
                    "lyrics_source": t.lyrics_source or "",
                    "stream_url": f"/stream/{t.id}",
                    "video": f"/tracks/{t.id}/video" if (t.video_filename or t.video_external_id) else None,
                }
            )

        return JSONResponse(
            {
                "id": playlist.id,
                "name": playlist.name,
                "description": playlist.description or "",
                "cover": playlist_cover,
                "track_count": len(items),
                "tracks": items,
            },
            headers={"Cache-Control": "private, no-store"},
        )

    @app.post("/playlists")
    async def create_playlist(request: Request, db: Session = Depends(get_db)):
        user = require_user(request, db)
        form = await checked_form(request)
        name = str(form.get("name", "")).strip()
        if not name or len(name) > 100:
            raise HTTPException(status_code=400, detail="Playlist-Name muss 1–100 Zeichen lang sein.")
        track = None
        if "track_id" in form:
            try:
                track_id = int(str(form.get("track_id", "")))
            except ValueError:
                raise HTTPException(status_code=400, detail="Ungültiger Titel.")
            track = db.get(Track, track_id)
            if track is None or track.status != "approved":
                raise HTTPException(status_code=404, detail="Titel nicht gefunden.")
        visibility = str(form.get("visibility", "private"))
        description = str(form.get("description", "")).strip()
        if visibility not in ("public", "unlisted", "private") or len(description) > 2000:
            raise HTTPException(400, "Ungültige Sichtbarkeit oder Beschreibung.")
        playlist = Playlist(user_id=user.id, name=name, description=description, visibility=visibility,
                            collaboration_token=secrets.token_urlsafe(32) if form.get("collaborative") == "on" else None)
        db.add(playlist)
        if track is not None:
            db.flush()
            db.add(PlaylistTrack(playlist_id=playlist.id, track_id=track.id))
        if visibility == "unlisted":
            db.flush()
            db.add(PlaylistShare(playlist_id=playlist.id, token=secrets.token_urlsafe(32)))
        db.commit()
        if "application/json" in request.headers.get("accept", ""):
            return {"id": playlist.id, "name": playlist.name, "added": track is not None}
        return RedirectResponse(f"/playlists/{playlist.id}", status_code=303)

    @app.post("/playlists/add")
    async def add_to_playlist(request: Request, db: Session = Depends(get_db)):
        user = require_user(request, db)
        form = await checked_form(request)
        try:
            playlist_id = int(str(form.get("playlist_id", "")))
            track_id = int(str(form.get("track_id", "")))
        except ValueError:
            raise HTTPException(status_code=400, detail="Ungültiger Titel oder Playlist.")
        playlist = owned_playlist(playlist_id, user, db)
        track = db.get(Track, track_id)
        if track is None or track.status != "approved":
            raise HTTPException(status_code=404, detail="Titel nicht gefunden.")
        entry = db.scalar(
            select(PlaylistTrack).where(
                PlaylistTrack.playlist_id == playlist.id,
                PlaylistTrack.track_id == track.id,
            )
        )
        if entry is None:
            db.add(PlaylistTrack(playlist_id=playlist.id, track_id=track.id))
            db.commit()
        if "application/json" in request.headers.get("accept", ""):
            return {"added": entry is None, "playlist": playlist.name}
        return RedirectResponse(f"/playlists/{playlist.id}", status_code=303)

    @app.get("/playlist/{playlist_id}")
    @app.get("/playlists/{playlist_id}")
    def playlist_detail(playlist_id: int, request: Request, db: Session = Depends(get_db)):
        from app.main import current_user
        user = current_user(request)
        playlist = db.get(Playlist, playlist_id)
        owner = bool(playlist and user and playlist.user_id == user.id)
        if not playlist or (not owner and playlist.visibility != "public"):
            raise HTTPException(404, "Playlist nicht gefunden.")
        share = db.get(PlaylistShare, playlist.id) if owner else None
        return render_playlist(request, db, playlist, can_edit=owner, share_token=share.token if share else None)

    @app.get("/shared-playlists/{token}")
    def shared_playlist(token: str, request: Request, db: Session = Depends(get_db)):
        if not re.fullmatch(r"[A-Za-z0-9_-]{43}", token):
            raise HTTPException(404, "Playlist nicht gefunden.")
        playlist = db.scalar(select(Playlist).join(PlaylistShare).where(PlaylistShare.token == token, Playlist.visibility != "private"))
        if not playlist:
            raise HTTPException(404, "Playlist nicht gefunden.")
        return render_playlist(request, db, playlist, can_edit=False, share_token=token)

    @app.get("/collaborate-playlists/{token}")
    def collaboration_page(token: str, request: Request, db: Session = Depends(get_db)):
        require_user(request, db)
        if not re.fullmatch(r"[A-Za-z0-9_-]{43}", token):
            raise HTTPException(404, "Einladung ungültig.")
        playlist = db.scalar(select(Playlist).where(Playlist.collaboration_token == token))
        if not playlist:
            raise HTTPException(404, "Einladung ungültig.")
        response = render_playlist(request, db, playlist, can_edit=False, share_token=None)
        return response

    @app.post("/collaborate-playlists/{token}")
    async def collaboration_add(token: str, request: Request, db: Session = Depends(get_db)):
        require_user(request, db)
        form = await checked_form(request)
        playlist = db.scalar(select(Playlist).where(Playlist.collaboration_token == token).with_for_update()) if re.fullmatch(r"[A-Za-z0-9_-]{43}", token) else None
        if not playlist:
            raise HTTPException(404, "Einladung ungültig.")
        try:
            track_id = int(str(form.get("track_id", "")))
        except ValueError:
            raise HTTPException(400, "Ungültiger Titel.")
        track = db.get(Track, track_id)
        if not track or track.status != "approved":
            raise HTTPException(404, "Titel nicht gefunden.")
        if not db.scalar(select(PlaylistTrack).where(PlaylistTrack.playlist_id == playlist.id, PlaylistTrack.track_id == track_id)):
            db.add(PlaylistTrack(playlist_id=playlist.id, track_id=track_id))
            db.commit()
        return RedirectResponse(f"/collaborate-playlists/{token}", status_code=303)

    @app.post("/playlists/{playlist_id}/sharing")
    async def playlist_sharing(playlist_id: int, request: Request, db: Session = Depends(get_db)):
        user = require_user(request, db)
        form = await checked_form(request)
        playlist = db.scalar(
            select(Playlist).where(Playlist.id == playlist_id, Playlist.user_id == user.id).with_for_update()
        )
        if not playlist:
            raise HTTPException(404, "Playlist nicht gefunden.")
        action = form.get("action")
        share = db.get(PlaylistShare, playlist.id)
        if action == "enable":
            if playlist.visibility == "private":
                playlist.visibility = "unlisted"
            if not share:
                db.add(PlaylistShare(playlist_id=playlist.id, token=secrets.token_urlsafe(32)))
        elif action == "disable":
            playlist.visibility = "private"
            playlist.collaboration_token = None
            if share:
                db.delete(share)
        else:
            raise HTTPException(400, "Ungültige Aktion.")
        db.commit()
        return RedirectResponse(f"/playlists/{playlist.id}", status_code=303)

    @app.post("/playlists/{playlist_id}/tracks/{track_id}")
    async def playlist_track(playlist_id: int, track_id: int, request: Request, db: Session = Depends(get_db)):
        playlist = owned_playlist(playlist_id, require_user(request, db), db)
        form = await checked_form(request)
        action = str(form.get("action", "add"))
        entry = db.scalar(
            select(PlaylistTrack).where(
                PlaylistTrack.playlist_id == playlist.id,
                PlaylistTrack.track_id == track_id,
            )
        )
        if action == "remove":
            if entry:
                db.delete(entry)
        elif action == "add":
            track = db.get(Track, track_id)
            if track is None or track.status != "approved":
                raise HTTPException(status_code=404, detail="Titel nicht gefunden.")
            if not entry:
                db.add(PlaylistTrack(playlist_id=playlist.id, track_id=track_id))
        else:
            raise HTTPException(status_code=400, detail="Ungültige Aktion.")
        db.commit()
        return RedirectResponse(f"/playlists/{playlist.id}", status_code=303)

    return owned_playlist, render_playlist
