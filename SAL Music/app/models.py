from datetime import datetime, timezone

from sqlalchemy import Boolean, CheckConstraint, DateTime, ForeignKey, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db import Base


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


class User(Base):
    __tablename__ = "users"

    id: Mapped[int] = mapped_column(primary_key=True)
    username: Mapped[str] = mapped_column(String(50), unique=True, index=True)
    email: Mapped[str | None] = mapped_column(String(254), nullable=True, unique=True)
    legal_accepted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    legal_version: Mapped[str | None] = mapped_column(String(64), nullable=True)
    password_hash: Mapped[str] = mapped_column(String(255))
    role: Mapped[str] = mapped_column(String(20), default="user")
    status: Mapped[str] = mapped_column(String(20), default="active", server_default="active")
    membership: Mapped[str] = mapped_column(String(20), default="standard", server_default="standard")
    is_premium: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    is_vip: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    is_community_partner: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    creator_addon_slug: Mapped[str] = mapped_column(String(40), default="", server_default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)
    artist: Mapped["Artist | None"] = relationship(back_populates="linked_user", uselist=False)
    label: Mapped["Label | None"] = relationship(back_populates="linked_user", uselist=False)


class Label(Base):
    __tablename__ = "labels"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(150), index=True)
    description: Mapped[str] = mapped_column(Text, default="", server_default="")
    profile_image_filename: Mapped[str | None] = mapped_column(String(80), nullable=True)
    banner_image_filename: Mapped[str | None] = mapped_column(String(80), nullable=True)
    website_url: Mapped[str | None] = mapped_column(String(500), nullable=True)
    video_channel_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    linked_user_id: Mapped[int | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), unique=True, nullable=True
    )
    linked_user: Mapped[User | None] = relationship(back_populates="label")
    artists: Mapped[list["Artist"]] = relationship(back_populates="label")


class LabelManager(Base):
    __tablename__ = "label_managers"
    label_id: Mapped[int] = mapped_column(ForeignKey("labels.id", ondelete="CASCADE"), primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)


class Artist(Base):
    __tablename__ = "artists"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(150), index=True)
    real_name: Mapped[str] = mapped_column(String(150), default="", server_default="")
    spotify_uri: Mapped[str] = mapped_column(String(120), default="", server_default="")
    apple_artist_id: Mapped[str] = mapped_column(String(80), default="", server_default="")
    country: Mapped[str] = mapped_column(String(8), default="DE", server_default="DE")
    handle: Mapped[str | None] = mapped_column(String(40), nullable=True)
    social_fanpage_url: Mapped[str | None] = mapped_column(String(500), nullable=True)
    bio: Mapped[str] = mapped_column(Text, default="")
    about_text: Mapped[str] = mapped_column(Text, default="", server_default="")
    musicbrainz_id: Mapped[str | None] = mapped_column(String(36), unique=True, nullable=True)
    profile_image_filename: Mapped[str | None] = mapped_column(String(80), nullable=True)
    banner_image_filename: Mapped[str | None] = mapped_column(String(80), nullable=True)
    website_url: Mapped[str | None] = mapped_column(String(500), nullable=True)
    instagram_url: Mapped[str | None] = mapped_column(String(500), nullable=True)
    youtube_url: Mapped[str | None] = mapped_column(String(500), nullable=True)
    tiktok_url: Mapped[str | None] = mapped_column(String(500), nullable=True)
    spotify_url: Mapped[str | None] = mapped_column(String(500), nullable=True)
    soundcloud_url: Mapped[str | None] = mapped_column(String(500), nullable=True)
    banner_button_label: Mapped[str | None] = mapped_column(String(40), nullable=True)
    banner_button_url: Mapped[str | None] = mapped_column(String(500), nullable=True)
    label_id: Mapped[int | None] = mapped_column(ForeignKey("labels.id"), nullable=True, index=True)
    section_order: Mapped[str] = mapped_column(
        String(80), default="videos,singles,albums", server_default="videos,singles,albums"
    )
    video_channel_id: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)
    subscriber_boost: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    view_boost: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    linked_user_id: Mapped[int | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), unique=True, nullable=True
    )
    linked_user: Mapped[User | None] = relationship(back_populates="artist")
    label: Mapped[Label | None] = relationship(back_populates="artists")
    tracks: Mapped[list["Track"]] = relationship(
        back_populates="artist", cascade="all, delete-orphan"
    )


class ArtistAccount(Base):
    __tablename__ = "artist_accounts"
    artist_id: Mapped[int] = mapped_column(ForeignKey("artists.id", ondelete="CASCADE"), primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)


class AgencyArtistLink(Base):
    __tablename__ = "agency_artist_links"
    source: Mapped[str] = mapped_column(String(64), primary_key=True)
    external_id: Mapped[int] = mapped_column(Integer, primary_key=True)
    artist_id: Mapped[int] = mapped_column(ForeignKey("artists.id", ondelete="CASCADE"), unique=True, nullable=False)


class AgencyUserLink(Base):
    __tablename__ = "agency_user_links"
    agency_user_id: Mapped[int] = mapped_column(Integer, primary_key=True)
    music_user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), unique=True, nullable=False)


class AgencyMembership(Base):
    __tablename__ = "agency_memberships"
    agency_user_id: Mapped[int] = mapped_column(Integer, primary_key=True)
    is_premium: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    is_vip: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    is_community_partner: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    creator_addon_slug: Mapped[str] = mapped_column(String(40), default="", server_default="")


class Track(Base):
    __tablename__ = "tracks"

    id: Mapped[int] = mapped_column(primary_key=True)
    title: Mapped[str] = mapped_column(String(200))
    filename: Mapped[str] = mapped_column(String(80), unique=True)
    # Agency releases use the shared, read-only Agency upload volume.  This
    # keeps a platform entry without copying the original audio file.
    source_filename: Mapped[str | None] = mapped_column(String(80), nullable=True, unique=True)
    source_cover_url: Mapped[str | None] = mapped_column(String(2048), nullable=True)
    is_technical: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    technical_vip_only: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    access_level: Mapped[str] = mapped_column(String(12), default="public", server_default="public")
    early_days: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    early_group: Mapped[str] = mapped_column(String(12), default="premium", server_default="premium")
    show_in_video: Mapped[bool] = mapped_column(Boolean, default=True, server_default="true")
    artist_id: Mapped[int] = mapped_column(
        ForeignKey("artists.id", ondelete="CASCADE"), index=True
    )
    play_count: Mapped[int] = mapped_column(Integer, default=0)
    status: Mapped[str] = mapped_column(String(20), default="approved", server_default="approved", index=True)
    cover_filename: Mapped[str | None] = mapped_column(String(80), nullable=True)
    video_filename: Mapped[str | None] = mapped_column(String(80), nullable=True)
    video_external_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    lyrics: Mapped[str] = mapped_column(Text, default="", server_default="")
    lyrics_synced: Mapped[str] = mapped_column(Text, default="", server_default="")
    lyrics_source: Mapped[str] = mapped_column(String(24), default="", server_default="")
    genre: Mapped[str] = mapped_column(String(100), default="", server_default="")
    release_date: Mapped[str] = mapped_column(String(10), default="", server_default="")
    download_allowed: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    rejection_reason: Mapped[str] = mapped_column(Text, default="", server_default="")
    album_id: Mapped[int | None] = mapped_column(ForeignKey("albums.id"), nullable=True, index=True)
    label_id: Mapped[int | None] = mapped_column(ForeignKey("labels.id"), nullable=True, index=True)
    sort_order: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    track_number: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    disc_number: Mapped[int] = mapped_column(Integer, default=1, server_default="1")
    version: Mapped[str] = mapped_column(String(120), default="", server_default="")
    isrc: Mapped[str] = mapped_column(String(32), default="", server_default="")
    explicit_content: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    is_instrumental: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    language: Mapped[str] = mapped_column(String(40), default="Deutsch", server_default="Deutsch")
    preview_start_sec: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    composers: Mapped[str] = mapped_column(String(300), default="", server_default="")
    lyricists: Mapped[str] = mapped_column(String(300), default="", server_default="")
    featuring_artists: Mapped[str] = mapped_column(String(300), default="", server_default="")
    ai_used: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)
    artist: Mapped[Artist] = relationship(back_populates="tracks")
    album: Mapped["Album | None"] = relationship(back_populates="tracks")


class Album(Base):
    __tablename__ = "albums"
    id: Mapped[int] = mapped_column(primary_key=True)
    title: Mapped[str] = mapped_column(String(200))
    release_type: Mapped[str] = mapped_column(String(10), default="album", server_default="album")
    version: Mapped[str] = mapped_column(String(120), default="", server_default="")
    release_date: Mapped[str] = mapped_column(String(20), default="", server_default="")
    original_release_date: Mapped[str] = mapped_column(String(20), default="", server_default="")
    upc_ean: Mapped[str] = mapped_column(String(32), default="", server_default="")
    label_name: Mapped[str] = mapped_column(String(150), default="", server_default="")
    c_line: Mapped[str] = mapped_column(String(200), default="", server_default="")
    p_line: Mapped[str] = mapped_column(String(200), default="", server_default="")
    primary_genre: Mapped[str] = mapped_column(String(100), default="", server_default="")
    secondary_genre: Mapped[str] = mapped_column(String(100), default="", server_default="")
    language: Mapped[str] = mapped_column(String(40), default="Deutsch", server_default="Deutsch")
    description: Mapped[str] = mapped_column(Text, default="", server_default="")
    cover_filename: Mapped[str] = mapped_column(String(120), default="", server_default="")
    artist_id: Mapped[int] = mapped_column(ForeignKey("artists.id"), index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)
    tracks: Mapped[list[Track]] = relationship(back_populates="album")


class AlbumParticipant(Base):
    """Additional artists credited on an album; the existing main artist remains unchanged."""
    __tablename__ = "album_participants"
    album_id: Mapped[int] = mapped_column(ForeignKey("albums.id", ondelete="CASCADE"), primary_key=True)
    artist_id: Mapped[int] = mapped_column(ForeignKey("artists.id", ondelete="CASCADE"), primary_key=True, index=True)


class TrackParticipant(Base):
    """Additional artists credited on an individual track."""
    __tablename__ = "track_participants"
    track_id: Mapped[int] = mapped_column(ForeignKey("tracks.id", ondelete="CASCADE"), primary_key=True)
    artist_id: Mapped[int] = mapped_column(ForeignKey("artists.id", ondelete="CASCADE"), primary_key=True, index=True)


class AlbumLabel(Base):
    """Explicit album-to-label links for label releases and collaborations."""
    __tablename__ = "album_labels"
    album_id: Mapped[int] = mapped_column(ForeignKey("albums.id", ondelete="CASCADE"), primary_key=True)
    label_id: Mapped[int] = mapped_column(ForeignKey("labels.id", ondelete="CASCADE"), primary_key=True, index=True)


class AgencyReleaseLink(Base):
    __tablename__ = "agency_release_links"
    source: Mapped[str] = mapped_column(String(64), primary_key=True)
    external_id: Mapped[int] = mapped_column(Integer, primary_key=True)
    album_id: Mapped[int] = mapped_column(ForeignKey("albums.id", ondelete="CASCADE"), unique=True)


class AgencyTrackLink(Base):
    __tablename__ = "agency_track_links"
    source: Mapped[str] = mapped_column(String(64), primary_key=True)
    external_id: Mapped[int] = mapped_column(Integer, primary_key=True)
    track_id: Mapped[int] = mapped_column(ForeignKey("tracks.id", ondelete="CASCADE"), unique=True)


class TrackComment(Base):
    __tablename__ = "track_comments"
    id: Mapped[int] = mapped_column(primary_key=True)
    track_id: Mapped[int] = mapped_column(ForeignKey('tracks.id', ondelete='CASCADE'), index=True)
    user_id: Mapped[int] = mapped_column(ForeignKey('users.id', ondelete='CASCADE'))
    body: Mapped[str] = mapped_column(Text)
    author_name: Mapped[str] = mapped_column(String(150), default='', server_default='')
    author_avatar: Mapped[str] = mapped_column(String(255), default='', server_default='')
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)
    user: Mapped[User] = relationship()


class AlbumComment(Base):
    __tablename__ = "album_comments"
    id: Mapped[int] = mapped_column(primary_key=True)
    album_id: Mapped[int] = mapped_column(ForeignKey('albums.id', ondelete='CASCADE'), index=True)
    user_id: Mapped[int] = mapped_column(ForeignKey('users.id', ondelete='CASCADE'))
    body: Mapped[str] = mapped_column(Text)
    author_name: Mapped[str] = mapped_column(String(150), default="", server_default="")
    author_avatar: Mapped[str] = mapped_column(String(255), default="", server_default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)
    user: Mapped[User] = relationship()


class Favorite(Base):
    __tablename__ = "favorites"
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    track_id: Mapped[int] = mapped_column(ForeignKey("tracks.id", ondelete="CASCADE"), primary_key=True)


class TrackDislike(Base):
    __tablename__ = "track_dislikes"
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    track_id: Mapped[int] = mapped_column(ForeignKey("tracks.id", ondelete="CASCADE"), primary_key=True)


class ArtistSubscription(Base):
    __tablename__ = "artist_subscriptions"
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    artist_id: Mapped[int] = mapped_column(ForeignKey("artists.id", ondelete="CASCADE"), primary_key=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)


class ArtistProfileSubscription(Base):
    __tablename__ = "artist_profile_subscriptions"
    __table_args__ = (CheckConstraint("subscriber_artist_id <> artist_id"),)
    subscriber_artist_id: Mapped[int] = mapped_column(ForeignKey("artists.id", ondelete="CASCADE"), primary_key=True)
    artist_id: Mapped[int] = mapped_column(ForeignKey("artists.id", ondelete="CASCADE"), primary_key=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)


class Playlist(Base):
    __tablename__ = "playlists"
    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    name: Mapped[str] = mapped_column(String(100))
    description: Mapped[str] = mapped_column(Text, default="", server_default="")
    visibility: Mapped[str] = mapped_column(String(12), default="private", server_default="private")
    collaboration_token: Mapped[str | None] = mapped_column(String(64), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)


class PlaylistShare(Base):
    __tablename__ = "playlist_shares"
    playlist_id: Mapped[int] = mapped_column(ForeignKey("playlists.id", ondelete="CASCADE"), primary_key=True)
    token: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)


class PlaylistTrack(Base):
    __tablename__ = "playlist_tracks"
    __table_args__ = (UniqueConstraint("playlist_id", "track_id"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    playlist_id: Mapped[int] = mapped_column(ForeignKey("playlists.id", ondelete="CASCADE"), index=True)
    track_id: Mapped[int] = mapped_column(ForeignKey("tracks.id", ondelete="CASCADE"))
    track: Mapped[Track] = relationship()


class Download(Base):
    __tablename__ = "downloads"
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    track_id: Mapped[int] = mapped_column(ForeignKey("tracks.id", ondelete="CASCADE"), primary_key=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)


class SiteSettings(Base):
    __tablename__ = "site_settings"
    legal_terms: Mapped[str] = mapped_column(Text, default="", server_default="")
    legal_privacy: Mapped[str] = mapped_column(Text, default="", server_default="")
    legal_imprint: Mapped[str] = mapped_column(Text, default="", server_default="")
    social_public_url: Mapped[str] = mapped_column(String(500), default="", server_default="")
    video_public_url: Mapped[str] = mapped_column(String(500), default="", server_default="")
    id: Mapped[int] = mapped_column(primary_key=True)
    changelog: Mapped[str] = mapped_column(Text, default="", server_default="")
    roadmap: Mapped[str] = mapped_column(Text, default="", server_default="")
    roadmap_progress: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    planned_permissions: Mapped[str] = mapped_column(Text, default="{}", server_default="{}")
    github_url: Mapped[str] = mapped_column(String(500), default="", server_default="")
    donation_url: Mapped[str] = mapped_column(String(500), default="", server_default="")


class RoadmapItem(Base):
    __tablename__ = 'roadmap_items'
    id: Mapped[int] = mapped_column(primary_key=True)
    version: Mapped[str] = mapped_column(String(40))
    title: Mapped[str] = mapped_column(String(200))
    description: Mapped[str] = mapped_column(Text, default='', server_default='')
    progress: Mapped[int] = mapped_column(Integer, default=0, server_default='0')


class ProfileApiKey(Base):
    __tablename__ = "profile_api_keys"
    name: Mapped[str] = mapped_column(String(80), primary_key=True)
    digest: Mapped[str] = mapped_column(String(64), unique=True)
