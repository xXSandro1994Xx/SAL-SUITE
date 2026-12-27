"""Downloads-Modul für SAL Music."""
from fastapi import Depends, Request
from sqlalchemy import func, select
from sqlalchemy.orm import joinedload

from app.models import Download, Playlist, PlaylistTrack, Track


def install_downloads_module(app, get_db, require_user, page):
    @app.get("/downloads")
    def downloads_page(request: Request, db=Depends(get_db)):
        user = require_user(request, db)
        tracks = db.scalars(
            select(Track)
            .join(Download, Download.track_id == Track.id)
            .where(Download.user_id == user.id, Track.status == "approved", Track.download_allowed.is_(True))
            .options(joinedload(Track.artist))
            .order_by(Download.created_at.desc())
        ).all()
        user_playlists = db.scalars(
            select(Playlist).where(Playlist.user_id == user.id).order_by(Playlist.name, Playlist.id)
        ).all()
        counts_rows = db.execute(
            select(PlaylistTrack.playlist_id, func.count(PlaylistTrack.id))
            .where(PlaylistTrack.playlist_id.in_([p.id for p in user_playlists]))
            .group_by(PlaylistTrack.playlist_id)
        ).all() if user_playlists else []
        playlist_counts = {int(pid): int(cnt) for pid, cnt in counts_rows}
        playlists_view = [
            {"id": p.id, "name": p.name, "track_count": playlist_counts.get(p.id, 0)}
            for p in user_playlists
        ]
        return page(request, "downloads.html", tracks=tracks, user_playlists=playlists_view)
