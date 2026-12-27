import os
import re
import json
import sqlite3
import tempfile
import time
import unittest
import wave
import gc
from io import BytesIO
from pathlib import Path
from urllib.parse import parse_qs, urlsplit
from unittest.mock import patch

import jwt
from PIL import Image


TEMP = tempfile.TemporaryDirectory()
ROOT = Path(TEMP.name)
DATABASE = ROOT / "test.db"
with sqlite3.connect(DATABASE) as connection:
    connection.execute(
        "CREATE TABLE artists (id INTEGER PRIMARY KEY, name VARCHAR(150) NOT NULL, "
        "bio TEXT NOT NULL, musicbrainz_id VARCHAR(36) UNIQUE, linked_user_id INTEGER UNIQUE)"
    )
    connection.execute(
        "CREATE TABLE tracks (id INTEGER PRIMARY KEY, title VARCHAR(200) NOT NULL, "
        "filename VARCHAR(80) NOT NULL UNIQUE, artist_id INTEGER NOT NULL, "
        "play_count INTEGER NOT NULL, created_at DATETIME NOT NULL)"
    )
    connection.execute("INSERT INTO artists (id, name, bio) VALUES (10, 'Legacy Artist', ?)", ("x" * 550,))
    connection.execute(
        "INSERT INTO tracks (id, title, filename, artist_id, play_count, created_at) "
        "VALUES (10, 'Legacy Track', 'legacy.wav', 10, 0, '2026-01-01 00:00:00')"
    )
connection.close()

os.environ.update(
    DATABASE_URL="sqlite:///" + DATABASE.as_posix(),
    AUDIO_DIR=str(ROOT / "audio"),
    ARTIST_IMAGE_DIR=str(ROOT / "artist-images"),
    SESSION_SECRET="integration-test-secret-with-at-least-thirty-two-characters",
    SAL_ADMIN_USERNAME="admin",
    SAL_ADMIN_PASSWORD="test-admin-password-123",
    COOKIE_SECURE="false",
)

from fastapi.testclient import TestClient
from mutagen.id3 import TIT2, TPE1
from mutagen.wave import WAVE
from sqlalchemy import select

from app.db import SessionLocal, engine
from app import main as app_module
from app.main import app
from app.models import Album, Artist, Track


app_module.CHANGELOG_FILE = ROOT / "CHANGELOG.md"
app_module.ROADMAP_FILE = ROOT / "ROADMAP.md"


def token(response):
    match = re.search(r'name="csrf_token" value="([^"]+)"', response.text)
    if match is None:
        raise AssertionError("CSRF token missing")
    return match.group(1)


class PlatformTest(unittest.TestCase):
    def test_artist_handle_is_case_insensitive_unique_and_keeps_old_url(self):
        with TestClient(app, follow_redirects=False) as admin, TestClient(app, follow_redirects=False) as visitor:
            login = admin.get('/login')
            admin.post('/login', data={'csrf_token': token(login), 'username': 'admin', 'password': 'test-admin-password-123'})
            with SessionLocal() as db:
                first = Artist(name='Handle One'); second = Artist(name='Handle Two')
                db.add_all([first, second]); db.commit(); first_id, second_id = first.id, second.id
            page = admin.get(f'/artists/{first_id}/manage')
            response = admin.post(f'/artists/{first_id}/manage', data={'csrf_token': token(page), 'name': 'Handle One', 'handle': 'EmpathicLeon', 'social_fanpage_url': 'https://social.example.test/@artist'})
            self.assertEqual(response.status_code, 303)
            self.assertEqual(visitor.get('/@empathicleon').status_code, 200)
            self.assertIn('https://social.example.test/@artist', visitor.get('/@empathicleon').text)
            self.assertEqual(visitor.get(f'/artists/{first_id}').status_code, 200)
            page = admin.get(f'/artists/{second_id}/manage')
            response = admin.post(f'/artists/{second_id}/manage', data={'csrf_token': token(page), 'name': 'Handle Two', 'handle': 'EMPATHICLEON'})
            self.assertEqual(response.status_code, 409)
            self.assertEqual(visitor.get('/@unknownhandle').status_code, 404)
            with SessionLocal() as db:
                db.delete(db.get(Artist, first_id)); db.delete(db.get(Artist, second_id)); db.commit()
    def test_artist_statistics_require_admin_and_preserve_play_counts(self):
        with TestClient(app, follow_redirects=False) as admin, TestClient(app, follow_redirects=False) as visitor:
            login = admin.get('/login')
            admin.post('/login', data={'csrf_token': token(login), 'username': 'admin', 'password': 'test-admin-password-123'})
            page = admin.get('/admin')
            with SessionLocal() as db:
                artist = Artist(name='Statistics Artist')
                db.add(artist); db.commit(); artist_id = artist.id
            data = {'csrf_token': token(page), 'subscribers': '7', 'views': '12'}
            self.assertEqual(visitor.post(f'/admin/artists/{artist_id}/statistics', data=data).status_code, 401)
            self.assertEqual(admin.post(f'/admin/artists/{artist_id}/statistics', data=data).status_code, 303)
            profile = visitor.get(f'/artists/{artist_id}')
            self.assertIn('12 Music-Wiedergaben', profile.text)
            self.assertIn('7 Abos', profile.text)
            with SessionLocal() as db:
                artist = db.get(Artist, artist_id)
                self.assertEqual((artist.subscriber_boost, artist.view_boost), (7, 12))
                db.delete(artist); db.commit()
    def test_label_collaboration_upload_records_album_and_participants(self):
        from app.models import Label, AlbumParticipant, AlbumLabel, User
        with TestClient(app, follow_redirects=False) as admin:
            login = admin.get('/login')
            admin.post('/login', data={'csrf_token': token(login), 'username': 'admin', 'password': 'test-admin-password-123'})
            with SessionLocal() as db:
                user = db.scalar(select(User).where(User.username == 'admin'))
                label = Label(name='Collaboration upload test', linked_user_id=user.id)
                artist = Artist(name='Collab lead', label=label)
                guest = Artist(name='Collab guest')
                db.add_all([label, artist, guest]); db.commit()
                label_id, artist_id, guest_id = label.id, artist.id, guest.id
            audio = BytesIO()
            with wave.open(audio, 'wb') as stream:
                stream.setnchannels(1); stream.setsampwidth(2); stream.setframerate(8000); stream.writeframes(b'\x00\x00' * 800)
            page = admin.get('/cp/label', params={'label_id': label_id})
            response = admin.post('/tracks', data={'csrf_token': token(page), 'collaboration_label_id': str(label_id), 'artist_id': str(artist_id), 'collaboration_artist_ids': str(guest_id), 'release_type': 'ep', 'release_title': 'Shared EP'}, files=[('audios', ('one.wav', audio.getvalue(), 'audio/wav')), ('audios', ('two.wav', audio.getvalue(), 'audio/wav'))])
            self.assertEqual(response.status_code, 303, response.text)
            with SessionLocal() as db:
                album = db.scalar(select(Album).where(Album.artist_id == artist_id, Album.title == 'Shared EP'))
                self.assertIsNotNone(album)
                self.assertIsNotNone(db.get(AlbumLabel, (album.id, label_id)))
                self.assertIsNotNone(db.get(AlbumParticipant, (album.id, guest_id)))
                self.assertEqual(len(db.scalars(select(Track).where(Track.album_id == album.id)).all()), 2)
    def test_collaboration_tables_are_created_without_changing_existing_tracks(self):
        from sqlalchemy import inspect
        from app.db import Base
        with TestClient(app):
            with SessionLocal() as db:
                original = db.get(Track, 10)
                self.assertIsNotNone(original)
                before = (original.title, original.artist_id)
            Base.metadata.create_all(bind=engine)
            Base.metadata.create_all(bind=engine)
            self.assertTrue({'album_participants', 'track_participants', 'album_labels'} <= set(inspect(engine).get_table_names()))
            with SessionLocal() as db:
                original = db.get(Track, 10)
                self.assertEqual((original.title, original.artist_id), before)
    def test_public_label_releases_include_artist_and_direct_label_tracks_only_when_public(self):
        from app.models import Label, Artist, Track
        import uuid
        with TestClient(app):
            with SessionLocal() as db:
                label = Label(name='Release test label')
                member = Artist(name='Release test member', label=label)
                guest = Artist(name='Release test guest')
                db.add_all([label, member, guest])
                db.flush()
                def track(title, artist, **kwargs):
                    return Track(title=title, filename=str(uuid.uuid4()) + '.mp3', artist_id=artist.id, **kwargs)
                db.add_all([track('Member public', member, status='approved', show_in_video=True),
                            track('Collaboration', guest, label_id=label.id, status='approved', show_in_video=True),
                            track('Pending', member, status='pending', show_in_video=True),
                            track('Hidden', member, status='approved', show_in_video=False),
                            track('Unrelated', guest, status='approved', show_in_video=True)])
                db.flush()
                result = app_module.public_label_data(db, label)
                self.assertEqual({item['title'] for item in result['releases']}, {'Member public', 'Collaboration'})
                db.rollback()
    def test_player_reactions_are_exclusive_and_use_favorites(self):
        from app.models import Favorite, TrackDislike, User
        with TestClient(app) as client:
            with SessionLocal() as db:
                artist = Artist(name="Reaction test artist")
                db.add(artist)
                db.flush()
                track = Track(title="Reaction test", filename="reaction-test.wav", artist_id=artist.id, status="approved")
                db.add(track)
                db.commit()
                track_id = track.id
            path = f"/tracks/{track_id}/reaction"
            self.assertEqual(client.get(path).json()["reaction"], None)
            self.assertNotEqual(client.post(path, data={"reaction": "like"}).status_code, 200)
            client.post("/login", data={"csrf_token": token(client.get("/login")), "username": "admin", "password": "test-admin-password-123"})
            csrf = token(client.get("/"))
            self.assertNotEqual(client.post(path, data={"reaction": "like", "csrf_token": "wrong"}).status_code, 200)
            def vote(choice):
                response = client.post(path, data={"reaction": choice, "csrf_token": csrf})
                self.assertEqual(response.status_code, 200)
                return response.json()
            self.assertEqual(vote("like"), {"reaction": "like", "likes": 1})
            self.assertEqual(vote("dislike"), {"reaction": "dislike", "likes": 0})
            with SessionLocal() as db:
                user = db.scalar(select(User).where(User.username == "admin"))
                self.assertIsNone(db.get(Favorite, (user.id, track_id)))
                self.assertIsNotNone(db.get(TrackDislike, (user.id, track_id)))
            self.assertEqual(client.get(path).json()["reaction"], "dislike")
            self.assertEqual(vote("dislike"), {"reaction": None, "likes": 0})
            self.assertEqual(vote("dislike")["reaction"], "dislike")
            client.post(f"/tracks/{track_id}/favorite", data={"csrf_token": csrf})
            self.assertEqual(client.get(path).json()["reaction"], "like")
            with SessionLocal() as db:
                self.assertIsNone(db.get(TrackDislike, (user.id, track_id)))

    def test_agency_catalog_scopes_edits_and_moderation_to_linked_artist(self):
        from app.models import AgencyArtistLink, AgencyReleaseLink, AgencyTrackLink
        headers = {"Authorization": "Bearer catalog-test-key"}
        path = "/api/agency/v1/catalog-test/artists/123/catalog"
        with patch.dict(os.environ, {"SAL_AGENCY_API_KEY": "catalog-test-key"}), TestClient(app) as client:
            with SessionLocal() as db:
                artist, other = Artist(name="Catalog artist"), Artist(name="Other artist")
                db.add_all([artist, other])
                db.flush()
                album = Album(title="Album", artist_id=artist.id, release_type="ep")
                foreign_album = Album(title="Other", artist_id=other.id)
                db.add_all([album, foreign_album])
                db.flush()
                track = Track(title="Private", filename="catalog-private.wav", artist_id=artist.id,
                              album_id=album.id, status="approved", lyrics="Words")
                foreign = Track(title="Foreign", filename="catalog-foreign.wav", artist_id=other.id)
                db.add_all([track, foreign, AgencyArtistLink(source="catalog-test", external_id=123, artist_id=artist.id)])
                db.flush()
                db.add_all([AgencyReleaseLink(source="catalog-test", external_id=17, album_id=album.id),
                            AgencyTrackLink(source="catalog-test", external_id=18, track_id=track.id)])
                db.commit()
                aid, oid, album_id, foreign_album_id, tid, foreign_id = artist.id, other.id, album.id, foreign_album.id, track.id, foreign.id
            self.assertEqual(client.get(path).status_code, 401)
            catalogue = client.get(path, headers=headers)
            self.assertEqual(catalogue.status_code, 200)
            self.assertEqual(catalogue.headers["cache-control"], "no-store")
            self.assertEqual([entry["id"] for entry in catalogue.json()["tracks"]], [tid])
            self.assertTrue(catalogue.json()["tracks"][0]["agency_source"])
            self.assertTrue(catalogue.json()["albums"][0]["agency_source"])
            self.assertEqual(client.get(f"{path}/tracks/{tid}", headers=headers).json()["lyrics"], "Words")
            self.assertEqual(client.get(f"{path}/tracks/{foreign_id}", headers=headers).status_code, 404)
            edit = {"artist_id": aid, "title": "Changed", "genre": "Pop", "lyrics": "New",
                    "release_date": "2026-01-02", "album_id": album_id, "download_allowed": True}
            self.assertEqual(client.put(f"{path}/tracks/{foreign_id}", json=edit, headers=headers).status_code, 404)
            self.assertEqual(client.put(f"{path}/tracks/{tid}", json={**edit, "album_id": foreign_album_id}, headers=headers).status_code, 400)
            self.assertEqual(client.put(f"{path}/tracks/{tid}", json={**edit, "release_date": "bad"}, headers=headers).status_code, 400)
            self.assertEqual(client.put(f"{path}/tracks/{tid}", json=edit, headers=headers).status_code, 200)
            with SessionLocal() as db:
                updated = db.get(Track, tid)
                self.assertEqual((updated.title, updated.lyrics, updated.status, updated.download_allowed),
                                 ("Changed", "New", "pending", True))
                updated.status = "approved"
                db.commit()
            self.assertEqual(client.put(f"{path}/albums/{album_id}", json={"artist_id": aid, "title": "New EP"}, headers=headers).status_code, 200)
            with SessionLocal() as db:
                self.assertEqual(db.get(Track, tid).status, "pending")
                db.get(AgencyArtistLink, ("catalog-test", 123)).artist_id = oid
                db.commit()
            self.assertEqual(client.put(f"{path}/tracks/{tid}", json=edit, headers=headers).status_code, 409)
            self.assertEqual(client.put(f"{path}/albums/{album_id}", json={"artist_id": aid, "title": "Wrong"}, headers=headers).status_code, 409)
            self.assertEqual(client.get("/api/agency/v1/catalog-test/artists/999/catalog", headers=headers).status_code, 409)

    def test_share_buttons_for_public_music_content(self):
        with TestClient(app) as visitor:
            with SessionLocal() as db:
                artist = Artist(name="Sharing Artist")
                db.add(artist)
                db.flush()
                album = Album(title="Sharing EP", artist_id=artist.id, release_type="ep")
                db.add(album)
                db.flush()
                song = Track(title="Sharing Song", filename="share-song.wav", artist_id=artist.id,
                             album_id=album.id, status="approved")
                private = Track(title="Private Song", filename="share-private.wav", artist_id=artist.id,
                                status="pending")
                db.add_all([song, private])
                db.commit()
                artist_id, album_id, song_id, private_id = artist.id, album.id, song.id, private.id
            try:
                for path in (f"/artists/{artist_id}", f"/albums/{album_id}", f"/tracks/{song_id}"):
                    response = visitor.get(path)
                    self.assertEqual(response.status_code, 200)
                    self.assertIn(f'data-share-url="{path}"', response.text)
                self.assertEqual(visitor.get(f"/tracks/{private_id}").status_code, 401)
                login = visitor.get("/login")
                visitor.post("/login", data={"csrf_token": token(login), "username": "admin", "password": "test-admin-password-123"})
                self.assertNotIn(f'data-share-url="/tracks/{private_id}"', visitor.get(f"/tracks/{private_id}").text)
            finally:
                with SessionLocal() as db:
                    db.delete(db.get(Artist, artist_id))
                    db.delete(db.get(Album, album_id))
                    db.commit()

    def test_private_playlist_share_is_opt_in_read_only_and_revocable(self):
        from app.models import Playlist, PlaylistShare, PlaylistTrack
        with TestClient(app, follow_redirects=False) as owner, TestClient(app, follow_redirects=False) as guest:
            login = owner.get("/login")
            owner.post("/login", data={"csrf_token": token(login), "username": "admin", "password": "test-admin-password-123"})
            with SessionLocal() as db:
                admin = db.scalar(select(app_module.User).where(app_module.User.username == "admin"))
                user_id = admin.id
                other = app_module.User(username="share-visitor", password_hash=admin.password_hash)
                db.add(other)
                playlist = Playlist(user_id=user_id, name="Shared Music")
                db.add(playlist)
                db.flush()
                private = Track(title="Hidden Song", filename="hidden-share.wav", artist_id=10, status="pending")
                db.add(private)
                db.flush()
                db.add_all([PlaylistTrack(playlist_id=playlist.id, track_id=10),
                            PlaylistTrack(playlist_id=playlist.id, track_id=private.id)])
                db.commit()
                playlist_id, private_id, other_id = playlist.id, private.id, other.id
            try:
                path = f"/playlists/{playlist_id}"
                page = owner.get(path)
                csrf = token(page)
                self.assertIn("Freigabelink erstellen", page.text)
                self.assertIn("Hidden Song", page.text)
                self.assertNotIn('data-share-url="/shared-playlists/', page.text)
                self.assertEqual(guest.get(path).status_code, 401)
                self.assertEqual(guest.post(path + "/sharing", data={"csrf_token": csrf, "action": "enable"}).status_code, 401)
                login = guest.get("/login")
                guest.post("/login", data={"csrf_token": token(login), "username": "share-visitor", "password": "test-admin-password-123"})
                other_csrf = token(guest.get("/playlists"))
                self.assertEqual(guest.post(path + "/sharing", data={"csrf_token": other_csrf, "action": "enable"}).status_code, 404)
                guest.cookies.clear()
                self.assertEqual(owner.post(path + "/sharing", data={"csrf_token": "wrong", "action": "enable"}).status_code, 403)
                self.assertEqual(owner.post(path + "/sharing", data={"csrf_token": csrf, "action": "enable"}).status_code, 303)
                with SessionLocal() as db:
                    share_token = db.get(PlaylistShare, playlist_id).token
                self.assertEqual(owner.post(path + "/sharing", data={"csrf_token": csrf, "action": "enable"}).status_code, 303)
                with SessionLocal() as db:
                    self.assertEqual(db.get(PlaylistShare, playlist_id).token, share_token)
                shared = guest.get("/shared-playlists/" + share_token)
                self.assertEqual(shared.status_code, 200)
                self.assertEqual(shared.headers["referrer-policy"], "same-origin")
                self.assertIn("Legacy Track", shared.text)
                self.assertNotIn("Hidden Song", shared.text)
                self.assertNotIn("Freigabe beenden", shared.text)
                self.assertNotIn('value="remove"', shared.text)
                self.assertIn('data-share-url="/shared-playlists/' + share_token + '"', shared.text)
                with SessionLocal() as db:
                    db.get(Track, private_id).status = "approved"
                    db.commit()
                self.assertIn("Hidden Song", guest.get("/shared-playlists/" + share_token).text)
                self.assertEqual(owner.post(path + "/sharing", data={"csrf_token": csrf, "action": "disable"}).status_code, 303)
                self.assertEqual(guest.get("/shared-playlists/" + share_token).status_code, 404)
                self.assertEqual(owner.post(path + "/sharing", data={"csrf_token": csrf, "action": "enable"}).status_code, 303)
                with SessionLocal() as db:
                    new_token = db.get(PlaylistShare, playlist_id).token
                self.assertNotEqual(new_token, share_token)
                self.assertEqual(guest.get("/shared-playlists/" + share_token).status_code, 404)
                self.assertEqual(guest.get("/shared-playlists/" + new_token).status_code, 200)
                self.assertEqual(guest.get("/shared-playlists/invalid").status_code, 404)
            finally:
                with SessionLocal() as db:
                    db.execute(app_module.delete(PlaylistShare).where(PlaylistShare.playlist_id == playlist_id))
                    db.execute(app_module.delete(PlaylistTrack).where(PlaylistTrack.playlist_id == playlist_id))
                    db.delete(db.get(Playlist, playlist_id))
                    db.delete(db.get(Track, private_id))
                    db.delete(db.get(app_module.User, other_id))
                    db.commit()

    def test_artist_subscription_visible_and_toggleable(self):
        with TestClient(app, follow_redirects=False) as visitor:
            artist_url = "/artists/10"
            self.assertIn('href="/login">Abonnieren</a>', visitor.get(artist_url).text)
            login = visitor.get("/login")
            self.assertEqual(visitor.post("/login", data={
                "csrf_token": token(login), "username": "admin", "password": "test-admin-password-123",
            }).status_code, 303)
            page = visitor.get(artist_url)
            self.assertIn('>Abonnieren</button>', page.text)
            csrf = token(page)
            self.assertEqual(visitor.post(artist_url + "/subscribe", data={"csrf_token": csrf}).status_code, 303)
            self.assertIn('Abonniert · Abo beenden', visitor.get(artist_url).text)
            self.assertEqual(visitor.post(artist_url + "/subscribe", data={"csrf_token": "invalid"}).status_code, 403)
            self.assertEqual(visitor.post(artist_url + "/subscribe", data={"csrf_token": csrf}).status_code, 303)
            self.assertIn('>Abonnieren</button>', visitor.get(artist_url).text)

    def test_artist_subscriptions_follow_active_profile_and_migrate_legacy(self):
        from app.models import ArtistAccount, ArtistProfileSubscription, ArtistSubscription
        with TestClient(app, follow_redirects=False) as visitor:
            login = visitor.get("/login")
            visitor.post("/login", data={"csrf_token": token(login), "username": "admin", "password": "test-admin-password-123"})
            with SessionLocal() as db:
                user_id = db.scalar(select(app_module.User.id).where(app_module.User.username == "admin"))
                first, second = Artist(name="Subscription First"), Artist(name="Subscription Second")
                db.add_all([first, second])
                db.flush()
                first_id, second_id = first.id, second.id
                db.add_all([ArtistAccount(artist_id=first_id, user_id=user_id),
                            ArtistAccount(artist_id=second_id, user_id=user_id),
                            ArtistSubscription(user_id=user_id, artist_id=10)])
                db.commit()
            try:
                page = visitor.get("/artists/10")
                csrf = token(page)
                self.assertIn("Abonniert · Abo beenden", page.text)
                with SessionLocal() as db:
                    self.assertIsNone(db.get(ArtistSubscription, (user_id, 10)))
                    self.assertIsNotNone(db.get(ArtistProfileSubscription, (first_id, 10)))
                self.assertIn("Dein Künstlerprofil", visitor.get(f"/artists/{first_id}").text)
                self.assertEqual(visitor.post(f"/artists/{first_id}/subscribe", data={"csrf_token": csrf}).status_code, 422)
                self.assertEqual(visitor.post(f"/artists/{second_id}/subscribe", data={"csrf_token": csrf}).status_code, 303)
                self.assertIn("Abonniert · Abo beenden", visitor.get(f"/artists/{second_id}").text)
                visitor.post("/cp/artist/select", data={"csrf_token": csrf, "artist_id": second_id})
                self.assertIn(">Abonnieren</button>", visitor.get("/artists/10").text)
                self.assertIn("Dein Künstlerprofil", visitor.get(f"/artists/{second_id}").text)
                self.assertEqual(visitor.post(f"/artists/{second_id}/subscribe", data={"csrf_token": csrf}).status_code, 422)
                self.assertEqual(visitor.post(f"/artists/{first_id}/subscribe", data={"csrf_token": csrf}).status_code, 303)
                self.assertIn("Abonniert · Abo beenden", visitor.get(f"/artists/{first_id}").text)
                visitor.post("/cp/artist/select", data={"csrf_token": csrf, "artist_id": first_id})
                self.assertIn("Abonniert · Abo beenden", visitor.get(f"/artists/{second_id}").text)
            finally:
                with SessionLocal() as db:
                    db.execute(app_module.delete(ArtistProfileSubscription).where(
                        ArtistProfileSubscription.subscriber_artist_id.in_([first_id, second_id])))
                    db.execute(app_module.delete(ArtistAccount).where(ArtistAccount.artist_id.in_([first_id, second_id])))
                    db.delete(db.get(Artist, first_id))
                    db.delete(db.get(Artist, second_id))
                    db.commit()

    def test_suite_sso_keeps_direct_alias(self):
        with patch.dict(os.environ, {"SAL_MUSIC_SSO_SECRET": "test-sso-secret", "SAL_SUITE_URL": "https://suite.example.test"}):
            with TestClient(app, base_url="https://music.example.test", follow_redirects=False) as visitor:
                start = visitor.get("/sso/start", headers={"X-SAL-Direct-Alias": "music"})
                query = parse_qs(urlsplit(start.headers["location"]).query)
                self.assertEqual(query["alias"], ["music.example.test"])
                now = int(time.time())
                token = jwt.encode({"sub": "9999", "name": "alias", "state": query["state"][0],
                                    "iss": "sal-agency", "aud": "sal-music-sso", "iat": now, "exp": now + 60},
                                   "test-sso-secret", algorithm="HS256")
                self.assertEqual(visitor.get("/sso/callback", params={"token": token}).status_code, 303)

    def test_agency_unlink_keeps_artist_and_allows_relinking(self):
        from app.models import AgencyArtistLink
        with patch.dict(os.environ, {"SAL_AGENCY_API_KEY": "test-key"}), TestClient(app) as visitor:
            with SessionLocal() as db:
                artist = Artist(name="Unlink Artist")
                db.add(artist)
                db.flush()
                artist_id = artist.id
                db.add(AgencyArtistLink(source="test", external_id=44, artist_id=artist_id))
                db.commit()
            path = "/api/agency/v1/test/artists/44/link"
            self.assertEqual(visitor.delete(path).status_code, 401)
            self.assertEqual(visitor.delete(path, headers={"Authorization": "Bearer test-key"}).status_code, 200)
            with SessionLocal() as db:
                self.assertIsNotNone(db.get(Artist, artist_id))
                self.assertIsNone(db.get(AgencyArtistLink, ("test", 44)))
            response = visitor.put(f"/api/agency/v1/test/artists/45/link/{artist_id}",
                                   headers={"Authorization": "Bearer test-key"})
            self.assertEqual(response.status_code, 200)

    def test_suite_login_bypasses_music_navigation(self):
        with patch.dict(os.environ, {"SAL_MUSIC_SSO_SECRET": "test-sso-secret", "SAL_SUITE_URL": "https://suite.example.test"}):
            with TestClient(app, follow_redirects=False) as visitor:
                login = visitor.get("/login")
                self.assertRegex(login.text, r'<a\b(?=[^>]*\bhref="/sso/start")(?=[^>]*\bdata-navigation-direct\b)[^>]*>')
                start = visitor.get("/sso/start")
                self.assertEqual(start.status_code, 303)
                self.assertTrue(start.headers["location"].startswith("https://suite.example.test/agency/music-login?state="))
                state = parse_qs(urlsplit(start.headers["location"]).query)["state"][0]
                now = int(time.time())
                signed = jwt.encode({
                    "sub": "7654321", "name": "suite-test", "state": state,
                    "iss": "sal-agency", "aud": "sal-music-sso", "iat": now, "exp": now + 60,
                }, "test-sso-secret", algorithm="HS256")
                callback = visitor.get("/sso/callback", params={"token": signed})
                self.assertEqual(callback.status_code, 303)
                self.assertIn("suite-test", visitor.get("/cp/user").text)
                login = visitor.get("/login")
                local_login = visitor.post("/login", data={
                    "csrf_token": token(login), "username": "admin", "password": "test-admin-password-123",
                })
                self.assertEqual(local_login.status_code, 303)
                self.assertIn("admin", visitor.get("/cp/user").text)

    def test_live_search_only_exposes_public_tracks_and_escapes_wildcards(self):
        with TestClient(app) as visitor:
            with SessionLocal() as db:
                artist = Artist(name="Lookup Artist", profile_image_filename="a" * 32 + ".webp", video_channel_id=9123)
                db.add(artist)
                db.flush()
                tracks = [
                    Track(title="Lookup 100% Song", filename="lookup-public.wav", artist_id=artist.id,
                          status="approved", source_cover_url="https://example.test/cover"),
                    Track(title="Lookup Private", filename="lookup-private.wav", artist_id=artist.id, status="pending"),
                ]
                db.add_all(tracks)
                db.commit()
                artist_id, public_id = artist.id, tracks[0].id
            try:
                result = visitor.get("/api/search/suggestions", params={"q": "Lookup"}).json()
                self.assertIn({"id": artist_id, "name": "Lookup Artist", "image": "a" * 32 + ".webp"}, result["artists"])
                self.assertEqual([item["id"] for item in result["tracks"]], [public_id])
                self.assertTrue(result["tracks"][0]["image"])
                self.assertEqual(visitor.get("/api/search/suggestions", params={"q": "%"}).json()["tracks"][0]["id"], public_id)
                self.assertEqual(visitor.get("/api/search/suggestions", params={"q": "_"}).json()["tracks"], [])
                self.assertEqual(visitor.get("/api/search/suggestions", params={"q": " "}).json(), {"artists": [], "tracks": []})
                from httpx import Request, Response
                channels = [{"id": 9123, "name": "linked", "title": "Linked", "avatar": True},
                            {"id": 9124, "name": "separate", "title": "Separate", "avatar": True}]
                with patch.dict(os.environ, {"SAL_VIDEO_URL": "https://example.test/SALVideos"}), \
                     patch.object(app_module.httpx, "get", return_value=Response(200, json=channels, request=Request("GET", "https://example.test"))):
                    channel_data = visitor.get("/api/search/channel-suggestions", params={"q": "lookup"}).json()
                    self.assertEqual(channel_data["video_base"], "https://example.test/SALVideos")
                    self.assertEqual(channel_data["channels"], [{"id": 9124, "name": "separate", "title": "Separate", "image": True}])
                with patch.dict(os.environ, {"SAL_VIDEO_URL": "https://example.test/SALVideos"}), \
                     patch.object(app_module.httpx, "get", return_value=Response(503, request=Request("GET", "https://example.test"))):
                    self.assertEqual(visitor.get("/api/search/channel-suggestions", params={"q": "lookup"}).status_code, 503)
                with patch.object(app_module, "video_channel_search", return_value=[]):
                    page = visitor.get("/search", params={"q": "Lookup"}).text
                self.assertIn("Lookup 100% Song", page)
                self.assertNotIn("Lookup Private", page)
                self.assertIn(f'data-queue-track="{public_id}"', page)
                self.assertIn(f'data-track-menu="{public_id}"', page)
            finally:
                with SessionLocal() as db:
                    db.delete(db.get(Artist, artist_id))
                    db.commit()

    def test_playlist_menu_respects_ownership_csrf_and_creates_with_track(self):
        from app.models import Playlist, PlaylistTrack, User

        with TestClient(app, follow_redirects=False) as owner, TestClient(app, follow_redirects=False) as other, TestClient(app) as guest:
            for client, username in ((owner, "playlist_menu_owner"), (other, "playlist_menu_other")):
                self.assertEqual(client.post("/register", data={"csrf_token": token(client.get("/register")),
                    "username": username, "password": "long-test-password"}).status_code, 303)
            with SessionLocal() as db:
                owner_id = db.scalar(select(User.id).where(User.username == "playlist_menu_owner"))
                other_id = db.scalar(select(User.id).where(User.username == "playlist_menu_other"))
                artist = Artist(name="Playlist Menu Artist")
                db.add(artist)
                db.flush()
                public = Track(title="Public", filename="menu-public.wav", artist_id=artist.id, status="approved")
                pending = Track(title="Pending", filename="menu-pending.wav", artist_id=artist.id, status="pending")
                foreign = Playlist(user_id=other_id, name="Foreign")
                db.add_all([public, pending, foreign])
                db.commit()
                artist_id, public_id, pending_id, foreign_id = artist.id, public.id, pending.id, foreign.id
            try:
                self.assertEqual(guest.get("/api/playlists").status_code, 401)
                choices = owner.get("/api/playlists")
                self.assertEqual(choices.headers["cache-control"], "private, no-store")
                self.assertEqual(choices.json()["playlists"], [])
                csrf = choices.json()["csrf_token"]
                headers = {"Accept": "application/json"}
                self.assertEqual(owner.post("/playlists", headers=headers, data={"csrf_token": "wrong", "name": "Bad", "track_id": public_id}).status_code, 403)
                self.assertEqual(owner.post("/playlists", headers=headers, data={"csrf_token": csrf, "name": "Bad", "track_id": pending_id}).status_code, 404)
                self.assertEqual(owner.get("/api/playlists").json()["playlists"], [])
                created = owner.post("/playlists", headers=headers, data={"csrf_token": csrf, "name": "My list", "track_id": public_id})
                self.assertEqual(created.status_code, 200)
                playlist_id = created.json()["id"]
                self.assertTrue(created.json()["added"])
                with SessionLocal() as db:
                    entries = db.scalars(select(PlaylistTrack).where(PlaylistTrack.playlist_id == playlist_id)).all()
                    self.assertEqual([entry.track_id for entry in entries], [public_id])
                self.assertFalse(owner.post("/playlists/add", headers=headers, data={"csrf_token": csrf, "playlist_id": playlist_id, "track_id": public_id}).json()["added"])
                self.assertEqual(owner.post("/playlists/add", headers=headers, data={"csrf_token": csrf, "playlist_id": foreign_id, "track_id": public_id}).status_code, 404)
                self.assertEqual(owner.post("/playlists/add", headers=headers, data={"csrf_token": csrf, "playlist_id": playlist_id, "track_id": pending_id}).status_code, 404)
            finally:
                with SessionLocal() as db:
                    for playlist in db.scalars(select(Playlist).where(Playlist.user_id.in_([owner_id, other_id]))).all():
                        for entry in db.scalars(select(PlaylistTrack).where(PlaylistTrack.playlist_id == playlist.id)).all():
                            db.delete(entry)
                        db.delete(playlist)
                    db.delete(db.get(Artist, artist_id))
                    db.delete(db.get(User, owner_id))
                    db.delete(db.get(User, other_id))
                    db.commit()

    def test_social_profile_scopes_artists_and_published_tracks(self):
        from app.models import AgencyUserLink, ArtistAccount, User

        with TestClient(app) as client, patch.dict(os.environ, {"SAL_AGENCY_API_KEY": "social-test-key"}):
            with SessionLocal() as db:
                user = User(username="social_test_user", password_hash="unused")
                db.add(user)
                db.flush()
                artist = Artist(name="Social Artist", linked_user_id=user.id, video_channel_id=42)
                other = Artist(name="Foreign Artist")
                db.add_all([artist, other])
                db.flush()
                album = Album(title="Test Album", artist_id=artist.id, release_type="album")
                db.add(album)
                db.flush()
                db.add_all([AgencyUserLink(agency_user_id=98765, music_user_id=user.id),
                            Track(title="Published", filename="social-published.wav", artist_id=artist.id,
                                  album_id=album.id, status="approved", show_in_video=False),
                            Track(title="Pending", filename="social-pending.wav", artist_id=artist.id,
                                  status="pending")])
                db.commit()
                user_id, artist_id, other_id = user.id, artist.id, other.id
            try:
                url = "/api/agency/v1/social-profile/98765"
                self.assertEqual(client.get(url).status_code, 401)
                result = client.get(url, headers={"Authorization": "Bearer social-test-key"})
                self.assertEqual(result.status_code, 200)
                self.assertEqual(result.headers["cache-control"], "no-store")
                artists = result.json()["artists"]
                self.assertEqual([item["id"] for item in artists], [artist_id])
                self.assertEqual(artists[0]["video_channel_id"], 42)
                self.assertEqual([item["title"] for item in artists[0]["tracks"]], ["Published"])
                self.assertEqual(artists[0]["tracks"][0]["release_type"], "album")
                self.assertEqual(client.get("/api/agency/v1/social-profile/98766",
                                 headers={"Authorization": "Bearer social-test-key"}).json(), {"artists": []})
            finally:
                with SessionLocal() as db:
                    db.delete(db.get(User, user_id))
                    db.delete(db.get(Artist, artist_id))
                    db.delete(db.get(Artist, other_id))
                    db.commit()

    def test_artist_choices_are_scoped_and_expose_linked_channels(self):
        from app.models import User

        with TestClient(app, follow_redirects=False) as owner, TestClient(app, follow_redirects=False) as guest:
            self.assertEqual(guest.get("/api/profile/artist-choices").status_code, 401)
            self.assertEqual(owner.post("/register", data={"csrf_token": token(owner.get("/register")),
                "username": "switch_test_user", "password": "long-test-password"}).status_code, 303)
            with SessionLocal() as db:
                user_id = db.scalar(select(User.id).where(User.username == "switch_test_user"))
                artist = Artist(name="Switch Test Artist", linked_user_id=user_id, video_channel_id=91)
                foreign = Artist(name="Switch Foreign Artist")
                db.add_all([artist, foreign])
                db.commit()
                artist_id, foreign_id = artist.id, foreign.id
            try:
                response = owner.get("/api/profile/artist-choices")
                self.assertEqual(response.headers["cache-control"], "no-store")
                choices = response.json()
                self.assertEqual(choices["selected"], artist_id)
                self.assertEqual([(item["id"], item["video_channel_id"]) for item in choices["artists"]], [(artist_id, 91)])
                self.assertEqual(owner.post("/cp/artist/select", data={"csrf_token": choices["csrf_token"], "artist_id": foreign_id}).status_code, 403)
                menu = owner.get("/account").text
                self.assertLess(menu.index("Mein Profil"), menu.index("Profil wechseln"))
                self.assertIn('data-profile-switch', menu)
                selected = owner.post("/cp/artist/select", data={"csrf_token": choices["csrf_token"], "artist_id": artist_id},
                                      headers={"Accept": "application/json"})
                self.assertEqual(selected.json(), {"ok": True, "artist_id": artist_id})
            finally:
                with SessionLocal() as db:
                    db.delete(db.get(Artist, artist_id))
                    db.delete(db.get(Artist, foreign_id))
                    db.delete(db.get(User, user_id))
                    db.commit()

    def test_artist_page_displays_only_linked_music_videos(self):
        external_id = "a" * 32
        with TestClient(app, follow_redirects=False) as admin, TestClient(app, follow_redirects=False) as visitor:
            admin.post("/login", data={"csrf_token": token(admin.get("/login")), "username": "admin", "password": "test-admin-password-123"})
            with SessionLocal() as db:
                artist = Artist(name="Video Section Artist", section_order="albums,new,videos,singles", video_channel_id=42)
                db.add(artist)
                db.flush()
                tracks = [
                    Track(title="Linked External", filename="section-external.wav", artist_id=artist.id, status="approved", video_external_id=external_id, cover_filename="cover.webp"),
                    Track(title="Linked Upload", filename="section-upload.wav", artist_id=artist.id, status="approved", video_filename="section-video.mp4"),
                    Track(title="Audio Only", filename="section-audio.wav", artist_id=artist.id, status="approved"),
                    Track(title="Pending Video", filename="section-pending.wav", artist_id=artist.id, status="pending", video_filename="pending-video.mp4"),
                ]
                db.add_all(tracks)
                db.commit()
                artist_id = artist.id
                external_track_id, uploaded_track_id = tracks[0].id, tracks[1].id
            try:
                with patch.dict(os.environ, {"SAL_VIDEO_URL": "https://sal.example/SALVideos"}), patch.object(app_module, "linked_video_summary", return_value={}):
                    profile = visitor.get(f"/artists/{artist_id}").text
                self.assertNotIn("Neuerscheinung", profile)
                self.assertLess(profile.index("<h2>Alben</h2>"), profile.index("<h2>Musikvideos</h2>"))
                videos = profile.split("<h2>Musikvideos</h2>", 1)[1].split("</section>", 1)[0]
                self.assertIn("Linked External", videos)
                self.assertIn("Linked Upload", videos)
                self.assertNotIn("Audio Only", videos)
                self.assertNotIn("Pending Video", videos)
                self.assertIn(f"https://sal.example/SALVideos/api/videos/{external_id}/thumbnail", videos)
                self.assertIn(f'/tracks/{uploaded_track_id}/video#t=0.1', videos)
                self.assertNotIn(f'/tracks/{external_track_id}/cover', videos)
                self.assertEqual(videos.count("data-play-video"), 2)
                management = admin.get(f"/artists/{artist_id}/manage")
                self.assertNotIn("Neuerscheinung", management.text)
                self.assertIn('<option value="albums" selected>', management.text)
                csrf = token(management)
                self.assertEqual(admin.post(f"/artists/{artist_id}/manage", data={
                    "csrf_token": csrf, "name": artist.name,
                    "section_order": ["singles", "videos", "albums"],
                }).status_code, 303)
                with SessionLocal() as db:
                    self.assertEqual(db.get(Artist, artist_id).section_order, "singles,videos,albums")
                self.assertEqual(admin.post(f"/artists/{artist_id}/manage", data={
                    "csrf_token": csrf, "name": artist.name,
                    "section_order": ["videos", "videos", "albums"],
                }).status_code, 400)
                self.assertEqual(admin.post(f"/artists/{artist_id}/manage", data={
                    "csrf_token": csrf, "name": artist.name,
                    "section_order": ["albums", "new", "videos", "singles"],
                }).status_code, 303)
                with SessionLocal() as db:
                    self.assertEqual(db.get(Artist, artist_id).section_order, "albums,videos,singles")
            finally:
                with SessionLocal() as db:
                    db.delete(db.get(Artist, artist_id))
                    db.commit()

    def test_multiple_artist_accounts_and_switching(self):
        from app.models import ArtistAccount, User

        with TestClient(app, follow_redirects=False) as admin, TestClient(app, follow_redirects=False) as owner, TestClient(app, follow_redirects=False) as outsider:
            admin.post("/login", data={"csrf_token": token(admin.get("/login")), "username": "admin", "password": "test-admin-password-123"})
            for client, username in ((owner, "multi_artist_owner"), (outsider, "multi_artist_outsider")):
                self.assertEqual(client.post("/register", data={"csrf_token": token(client.get("/register")), "username": username, "password": "long-test-password"}).status_code, 303)
            csrf = token(admin.get("/admin"))
            owner_csrf = token(owner.get("/account"))
            with SessionLocal() as db:
                owner_id = db.scalar(select(User.id).where(User.username == "multi_artist_owner"))
                outsider_id = db.scalar(select(User.id).where(User.username == "multi_artist_outsider"))
                legacy = Artist(name="Multi A Legacy", linked_user_id=owner_id)
                second = Artist(name="Multi B Added", profile_image_filename="b" * 32 + ".webp")
                third = Artist(name="Multi C Linked")
                foreign = Artist(name="Multi D Foreign", linked_user_id=outsider_id)
                db.add_all([legacy, second, third, foreign])
                db.commit()
                first_id, second_id, third_id, foreign_id = legacy.id, second.id, third.id, foreign.id
            try:
                self.assertEqual(admin.post(f"/admin/users/{owner_id}/artist", data={"csrf_token": csrf, "artist_id": second_id, "action": "add"}).status_code, 303)
                self.assertEqual(admin.post(f"/admin/artists/{third_id}/link", data={"csrf_token": csrf, "user_id": owner_id}).status_code, 303)
                self.assertEqual(admin.post("/admin/artists", data={"csrf_token": csrf, "name": "Multi E Created", "user_id": owner_id}).status_code, 303)
                self.assertEqual(admin.post(f"/admin/users/{owner_id}/artist", data={"csrf_token": csrf, "artist_id": foreign_id, "action": "add"}).status_code, 409)
                self.assertEqual(admin.post(f"/admin/artists/{third_id}/link", data={"csrf_token": csrf, "user_id": outsider_id}).status_code, 303)
                self.assertEqual(owner.get(f"/artists/{third_id}/manage").status_code, 403)
                self.assertEqual(admin.post(f"/admin/artists/{third_id}/link", data={"csrf_token": csrf, "user_id": owner_id}).status_code, 303)
                with SessionLocal() as db:
                    created_id = db.scalar(select(Artist.id).where(Artist.name == "Multi E Created"))
                    self.assertEqual({a.id for a in app_module.artists_for_user(db, owner_id)}, {first_id, second_id, third_id, created_id})
                dashboard = admin.get("/admin").text
                self.assertIn(f'<option value="{owner_id}" selected>', dashboard)
                menu = owner.get("/account").text
                self.assertIn("Multi A Legacy", menu)
                choices = owner.get("/api/profile/artist-choices").json()["artists"]
                self.assertIn("Multi B Added", [artist["name"] for artist in choices])
                self.assertIn("Profil wechseln", menu)
                self.assertEqual(next(artist for artist in choices if artist["id"] == second_id)["profile_image_filename"], "b" * 32 + ".webp")
                self.assertEqual(owner.get("/cp/artist").headers["location"], f"/artists/{first_id}/manage")
                self.assertEqual(owner.post("/cp/artist/select", data={"csrf_token": "wrong", "artist_id": second_id}).status_code, 403)
                self.assertEqual(owner.post("/cp/artist/select", data={"csrf_token": owner_csrf, "artist_id": foreign_id}).status_code, 403)
                self.assertEqual(owner.post("/cp/artist/select", data={"csrf_token": owner_csrf, "artist_id": second_id}).status_code, 303)
                self.assertEqual(owner.get("/cp/artist").headers["location"], f"/artists/{second_id}/manage")
                self.assertIn("ARTIST CP · Multi B Added", owner.get("/account").text)
                for artist_id in (first_id, second_id, third_id, created_id):
                    self.assertEqual(owner.get(f"/artists/{artist_id}/manage").status_code, 200)
                self.assertEqual(outsider.get(f"/artists/{second_id}/manage").status_code, 403)

                audio = BytesIO()
                with wave.open(audio, "wb") as stream:
                    stream.setnchannels(1)
                    stream.setsampwidth(2)
                    stream.setframerate(8000)
                    stream.writeframes(b"\0\0" * 800)
                upload = owner.post("/tracks", data={"csrf_token": owner_csrf, "title": "Multi Song"},
                                    files={"audios": ("song.wav", audio.getvalue(), "audio/wav")})
                self.assertEqual(upload.status_code, 303, upload.text)
                with SessionLocal() as db:
                    track = db.scalar(select(Track).where(Track.title == "Multi Song"))
                    self.assertEqual(track.artist_id, second_id)
                    track_id = track.id
                self.assertEqual(owner.get(f"/artists/{second_id}/tracks/{track_id}/edit").status_code, 200)
                self.assertEqual(outsider.get(f"/artists/{second_id}/tracks/{track_id}/edit").status_code, 403)
                self.assertEqual(owner.get(f"/stream/{track_id}").status_code, 200)
                self.assertNotEqual(outsider.get(f"/stream/{track_id}").status_code, 200)

                self.assertEqual(admin.post(f"/admin/users/{owner_id}/artist", data={"csrf_token": csrf, "artist_id": second_id, "action": "remove"}).status_code, 303)
                self.assertEqual(owner.get("/cp/artist").headers["location"], f"/artists/{first_id}/manage")
                self.assertEqual(owner.get(f"/artists/{second_id}/manage").status_code, 403)
                self.assertEqual(owner.post("/cp/artist/select", data={"csrf_token": owner_csrf, "artist_id": second_id}).status_code, 403)
                with SessionLocal() as db:
                    self.assertEqual({a.id for a in app_module.artists_for_user(db, owner_id)}, {first_id, third_id, created_id})
                self.assertEqual(owner.post(f"/artists/{created_id}/delete", data={"csrf_token": owner_csrf}).status_code, 303)
                with SessionLocal() as db:
                    self.assertIsNone(db.get(ArtistAccount, created_id))
                self.assertEqual(admin.post(f"/admin/users/{owner_id}/delete", data={"csrf_token": csrf}).status_code, 303)
                with SessionLocal() as db:
                    self.assertIsNone(db.get(Artist, first_id).linked_user_id)
                    self.assertIsNone(db.get(ArtistAccount, third_id))
                    self.assertIsNone(db.get(ArtistAccount, created_id))
            finally:
                with SessionLocal() as db:
                    ids = [first_id, second_id, third_id, foreign_id]
                    created_id = db.scalar(select(Artist.id).where(Artist.name == "Multi E Created"))
                    if created_id:
                        ids.append(created_id)
                    db.execute(app_module.delete(ArtistAccount).where(ArtistAccount.artist_id.in_(ids)))
                    for artist_id in ids:
                        artist = db.get(Artist, artist_id)
                        if artist:
                            db.delete(artist)
                    for user_id in (owner_id, outsider_id):
                        user = db.get(User, user_id)
                        if user:
                            db.delete(user)
                    db.commit()

    def test_label_profile_images_and_manager_permissions(self):
        from app.models import Label, LabelManager, User

        with TestClient(app, follow_redirects=False) as admin, TestClient(app, follow_redirects=False) as manager, TestClient(app, follow_redirects=False) as outsider:
            admin.post("/login", data={"csrf_token": token(admin.get("/login")), "username": "admin", "password": "test-admin-password-123"})
            for client, username in ((manager, "label_profile_manager"), (outsider, "label_profile_outsider")):
                client.post("/register", data={"csrf_token": token(client.get("/register")), "username": username, "password": "long-test-password"})
            with SessionLocal() as db:
                manager_id = db.scalar(select(User.id).where(User.username == "label_profile_manager"))
                outsider_id = db.scalar(select(User.id).where(User.username == "label_profile_outsider"))
                label = Label(name="Profile Label", description="Original")
                db.add(label)
                db.flush()
                db.add(LabelManager(label_id=label.id, user_id=manager_id))
                db.commit()
                label_id = label.id
            image = BytesIO()
            Image.new("RGB", (20, 10), "red").save(image, format="PNG")
            url = f"/cp/label/{label_id}/profile"
            try:
                cp = manager.get(f"/cp/label?label_id={label_id}")
                self.assertIn('id="label-profile"', cp.text)
                csrf = token(cp)
                self.assertEqual(outsider.post(url, data={"csrf_token": token(outsider.get("/account")), "description": "Wrong"}).status_code, 403)
                self.assertEqual(manager.post(url, data={"csrf_token": "wrong", "description": "Wrong"}).status_code, 403)
                response = manager.post(url, data={"csrf_token": csrf, "description": "Über uns\nUnser Label"},
                                        files={"profile_image": ("profile.png", image.getvalue(), "image/png"),
                                               "banner_image": ("banner.png", image.getvalue(), "image/png")})
                self.assertEqual(response.status_code, 303)
                self.assertEqual(response.headers["location"], f"/cp/label?label_id={label_id}#label-profile")
                with SessionLocal() as db:
                    label = db.get(Label, label_id)
                    profile, banner = label.profile_image_filename, label.banner_image_filename
                    self.assertEqual(label.description, "Über uns\nUnser Label")
                public = outsider.get(f"/labels/{label_id}")
                self.assertIn("Über uns\nUnser Label", public.text)
                self.assertIn("/media/" + profile, public.text)
                self.assertIn("/media/" + banner, public.text)
                self.assertEqual(outsider.get("/media/" + profile).status_code, 200)
                self.assertEqual(outsider.get("/media/" + banner).status_code, 200)
                invalid = manager.post(url, data={"csrf_token": csrf, "description": "Invalid"},
                                       files={"profile_image": ("bad.png", b"not an image", "image/png")})
                self.assertEqual(invalid.status_code, 400)
                with SessionLocal() as db:
                    self.assertEqual(db.get(Label, label_id).description, "Über uns\nUnser Label")
                self.assertEqual(manager.post(url, data={"csrf_token": csrf, "description": "Neu", "remove_profile_image": "on"},
                    files={"banner_image": ("new.png", image.getvalue(), "image/png")}).status_code, 303)
                with SessionLocal() as db:
                    label = db.get(Label, label_id)
                    new_banner = label.banner_image_filename
                    self.assertIsNone(label.profile_image_filename)
                    self.assertNotEqual(banner, new_banner)
                self.assertFalse((app_module.ARTIST_IMAGE_DIR / profile).exists())
                self.assertFalse((app_module.ARTIST_IMAGE_DIR / banner).exists())
                with SessionLocal() as db:
                    db.delete(db.get(LabelManager, (label_id, manager_id)))
                    db.commit()
                self.assertEqual(manager.post(url, data={"csrf_token": csrf, "description": "Revoked"}).status_code, 403)
                admin_csrf = token(admin.get("/admin"))
                self.assertEqual(admin.post(f"/admin/labels/{label_id}/delete", data={"csrf_token": admin_csrf}).status_code, 303)
                self.assertFalse((app_module.ARTIST_IMAGE_DIR / new_banner).exists())
            finally:
                with SessionLocal() as db:
                    member = db.get(LabelManager, (label_id, manager_id))
                    if member: db.delete(member)
                    label = db.get(Label, label_id)
                    if label: db.delete(label)
                    for user_id in (manager_id, outsider_id):
                        user = db.get(User, user_id)
                        if user: db.delete(user)
                    db.commit()

    def test_legacy_label_image_columns_are_migrated(self):
        from sqlalchemy import create_engine, inspect
        from sqlalchemy.orm import sessionmaker
        from app.models import Label

        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "legacy-label.sqlite3"
            connection = sqlite3.connect(path)
            with connection as db:
                db.execute("CREATE TABLE labels (id INTEGER PRIMARY KEY, name VARCHAR(150) NOT NULL, description TEXT NOT NULL DEFAULT '', website_url VARCHAR(500), linked_user_id INTEGER UNIQUE)")
                db.execute("INSERT INTO labels (id,name,description) VALUES (1,'Legacy Label','Old description')")
            connection.close()
            test_engine = create_engine("sqlite:///" + path.as_posix())
            try:
                with patch.object(app_module, "engine", test_engine), patch.object(app_module, "SessionLocal", sessionmaker(bind=test_engine, expire_on_commit=False)):
                    app_module.initialize_database()
                    app_module.initialize_database()
                    columns = {column["name"] for column in inspect(test_engine).get_columns("labels")}
                    self.assertTrue({"profile_image_filename", "banner_image_filename"}.issubset(columns))
                    with app_module.SessionLocal() as db:
                        label = db.get(Label, 1)
                        self.assertEqual(label.description, "Old description")
                        self.assertIsNone(label.profile_image_filename)
                        self.assertIsNone(label.banner_image_filename)
            finally:
                test_engine.dispose()

    def test_existing_artist_link_survives_account_table_migration(self):
        from sqlalchemy import create_engine, inspect, text
        from sqlalchemy.orm import sessionmaker
        from app.models import User

        with tempfile.TemporaryDirectory() as directory:
            test_engine = create_engine("sqlite:///" + (Path(directory) / "legacy.sqlite3").as_posix())
            try:
                factory = sessionmaker(bind=test_engine, expire_on_commit=False)
                with patch.object(app_module, "engine", test_engine), patch.object(app_module, "SessionLocal", factory):
                    app_module.initialize_database()
                    with factory() as db:
                        user_id = db.scalar(select(User.id).where(User.username == "admin"))
                        artist = Artist(name="Legacy Linked Artist", linked_user_id=user_id)
                        db.add(artist)
                        db.commit()
                        artist_id = artist.id
                    with test_engine.begin() as connection:
                        connection.execute(text("DROP TABLE artist_accounts"))
                    app_module.initialize_database()
                    app_module.initialize_database()
                    self.assertIn("artist_accounts", inspect(test_engine).get_table_names())
                    with factory() as db:
                        self.assertEqual(db.get(Artist, artist_id).linked_user_id, user_id)
                        self.assertEqual([artist.id for artist in app_module.artists_for_user(db, user_id)], [artist_id])
            finally:
                test_engine.dispose()

    def test_guest_playback_only_allows_approved_tracks(self):
        with TestClient(app, follow_redirects=False) as guest:
            with SessionLocal() as db:
                artist = Artist(name="Guest Playback Artist")
                db.add(artist)
                db.flush()
                approved = Track(title="Public Song", filename="guest-public.wav", artist_id=artist.id, status="approved", show_in_video=False)
                pending = Track(title="Unreleased Song", filename="guest-pending.wav", artist_id=artist.id, status="pending")
                db.add_all([approved, pending])
                db.commit()
                artist_id, approved_id, pending_id = artist.id, approved.id, pending.id
            audio = app_module.AUDIO_DIR / "guest-public.wav"
            audio.write_bytes(b"test audio")
            try:
                home = guest.get("/")
                self.assertIn(f'data-play-track="{approved_id}"', home.text)
                self.assertIn('id="global-player"', home.text)
                self.assertEqual(guest.get(f"/stream/{approved_id}").content, b"test audio")
                self.assertEqual(guest.get(f"/tracks/{approved_id}/metadata").status_code, 200)
                self.assertIn(f'data-play-track="{approved_id}"', guest.get(f"/tracks/{approved_id}").text)
                self.assertNotEqual(guest.get(f"/stream/{pending_id}").status_code, 200)
                self.assertNotEqual(guest.get(f"/tracks/{pending_id}/metadata").status_code, 200)
                self.assertEqual(guest.get(f"/stream/public/{approved_id}").status_code, 404)
            finally:
                audio.unlink()
                with SessionLocal() as db:
                    db.delete(db.get(Artist, artist_id))
                    db.commit()

    def test_admin_users_and_artist_label_assignment(self):
        from app.models import Label, LabelManager, Playlist, PlaylistTrack, TrackComment, User

        with TestClient(app, follow_redirects=False) as admin, TestClient(app, follow_redirects=False) as guest:
            admin.post("/login", data={"csrf_token": token(admin.get("/login")), "username": "admin", "password": "test-admin-password-123"})
            csrf = token(admin.get("/admin"))
            self.assertEqual(guest.post("/admin/users", data={"csrf_token": csrf, "username": "managed_user", "password": "strong-password"}).status_code, 401)
            self.assertEqual(admin.post("/admin/users", data={"csrf_token": csrf, "username": "managed_user", "password": "strong-password"}).status_code, 303)
            with SessionLocal() as db:
                user_id = db.scalar(select(User.id).where(User.username == "managed_user"))
                label = Label(name="Managed Label")
                artist = Artist(name="Managed Artist")
                db.add_all([label, artist])
                db.commit()
                label_id, artist_id = label.id, artist.id
                admin_id = db.scalar(select(User.id).where(User.username == "admin"))
            try:
                self.assertIn("Benutzer erstellen", admin.get("/admin").text)
                self.assertEqual(admin.post(f"/admin/users/{user_id}/settings", data={"csrf_token": csrf, "role": "admin", "membership": "vip", "password": "replacement-password"}).status_code, 303)
                self.assertEqual(admin.post(f"/admin/users/{admin_id}/settings", data={"csrf_token": csrf, "role": "user", "membership": "standard"}).status_code, 409)
                self.assertEqual(admin.post(f"/admin/users/{user_id}/artist", data={"csrf_token": csrf, "artist_id": artist_id}).status_code, 303)
                self.assertEqual(admin.post(f"/admin/users/{admin_id}/artist", data={"csrf_token": csrf, "artist_id": artist_id}).status_code, 409)
                self.assertEqual(admin.post(f"/admin/artists/{artist_id}/label", data={"csrf_token": csrf, "label_id": label_id}).status_code, 303)
                self.assertEqual(admin.post(f"/admin/users/{user_id}/label", data={"csrf_token": csrf, "label_id": label_id, "action": "add"}).status_code, 303)
                with SessionLocal() as db:
                    self.assertEqual(db.get(User, user_id).role, "admin")
                    self.assertEqual(db.get(User, user_id).membership, "vip")
                    self.assertTrue(app_module.PASSWORD_HASHER.verify("replacement-password", db.get(User, user_id).password_hash))
                    self.assertEqual(db.get(Artist, artist_id).linked_user_id, user_id)
                    self.assertEqual(db.get(Artist, artist_id).label_id, label_id)
                    self.assertIsNotNone(db.get(LabelManager, (label_id, user_id)))
                    track = Track(title="Retained Track", filename="retained-track.wav", artist_id=artist_id, status="approved")
                    playlist = Playlist(user_id=user_id, name="Personal Playlist")
                    db.add_all([track, playlist])
                    db.flush()
                    db.add_all([PlaylistTrack(playlist_id=playlist.id, track_id=track.id), TrackComment(track_id=track.id, user_id=user_id, body="Personal Comment")])
                    db.commit()
                    track_id, playlist_id = track.id, playlist.id
                self.assertEqual(admin.post(f"/admin/users/{admin_id}/delete", data={"csrf_token": csrf}).status_code, 409)
                self.assertEqual(admin.post(f"/admin/users/{user_id}/delete", data={"csrf_token": csrf}).status_code, 303)
                with SessionLocal() as db:
                    self.assertIsNone(db.get(User, user_id))
                    self.assertIsNone(db.get(Artist, artist_id).linked_user_id)
                    self.assertEqual(db.get(Artist, artist_id).label_id, label_id)
                    self.assertIsNone(db.get(LabelManager, (label_id, user_id)))
                    self.assertIsNotNone(db.get(Track, track_id))
                    self.assertIsNone(db.get(Playlist, playlist_id))
                    self.assertEqual(db.scalar(select(app_module.func.count()).select_from(TrackComment).where(TrackComment.user_id == user_id)), 0)
            finally:
                with SessionLocal() as db:
                    db.execute(app_module.delete(LabelManager).where(LabelManager.label_id == label_id))
                    artist = db.get(Artist, artist_id)
                    if artist: db.delete(artist)
                    label = db.get(Label, label_id)
                    if label: db.delete(label)
                    user = db.get(User, user_id)
                    if user: db.delete(user)
                    db.commit()

    def test_public_label_directory_search(self):
        from app.models import Label
        with TestClient(app) as visitor:
            with SessionLocal() as db:
                label = Label(name="Special Search Label", profile_image_filename="a" * 32 + ".webp")
                fallback = Label(name="Fallback Search Label", video_channel_id=42)
                db.add_all([label, fallback])
                db.commit()
                label_id = label.id
            try:
                directory = visitor.get("/labels?q=Search").text
                self.assertIn(f'/labels/{label_id}', directory)
                self.assertIn('/media/' + 'a' * 32 + '.webp', directory)
                self.assertIn('/SALVideos/channels/42/avatar', directory)
                self.assertNotIn(f'/labels/{label_id}', visitor.get("/labels?q=NotFound").text)
                with patch.dict(os.environ, {"SAL_AGENCY_API_KEY": "test-key"}):
                    self.assertEqual(visitor.get("/api/agency/v1/label-directory").status_code, 401)
                    data = visitor.get("/api/agency/v1/label-directory?q=Search", headers={"Authorization": "Bearer test-key"}).json()
                    self.assertIn({"id": label_id, "name": "Special Search Label", "profile_image_filename": "a" * 32 + ".webp", "video_channel_id": None}, data)
            finally:
                with SessionLocal() as db:
                    db.delete(db.get(Label, label_id))
                    db.delete(db.get(Label, fallback.id))
                    db.commit()

    def test_label_managers_public_pages_and_safe_delete(self):
        from app.models import Label, LabelManager, User

        with TestClient(app, follow_redirects=False) as admin, TestClient(app, follow_redirects=False) as manager, TestClient(app, follow_redirects=False) as outsider:
            login = admin.get("/login")
            admin.post("/login", data={"csrf_token": token(login), "username": "admin", "password": "test-admin-password-123"})
            for client, username in ((manager, "shared_label_manager"), (outsider, "other_label_user")):
                register = client.get("/register")
                self.assertEqual(client.post("/register", data={"csrf_token": token(register), "username": username, "password": "long-test-password"}).status_code, 303)
            with SessionLocal() as db:
                manager_id = db.scalar(select(User.id).where(User.username == "shared_label_manager"))
                outsider_id = db.scalar(select(User.id).where(User.username == "other_label_user"))
                first = Label(name="Shared Label", linked_user_id=outsider_id, description="Public label")
                second = Label(name="Second Label")
                artist = Artist(name="Label Artist", label=first, banner_image_filename="b" * 32 + ".webp")
                db.add_all([first, second, artist])
                db.flush()
                track = Track(title="Pending Label Track", filename="label-pending-test.wav", artist_id=artist.id, status="pending", label_id=first.id)
                db.add(track)
                db.commit()
                first_id, second_id, artist_id, track_id = first.id, second.id, artist.id, track.id
            try:
                dashboard = admin.get("/admin")
                csrf = token(dashboard)
                self.assertEqual(manager.post(f"/admin/labels/{first_id}/managers", data={"csrf_token": token(manager.get("/account")), "user_id": manager_id, "action": "add"}).status_code, 403)
                self.assertEqual(admin.post(f"/admin/labels/{first_id}/managers", data={"csrf_token": csrf, "user_id": manager_id, "action": "add"}).status_code, 303)
                self.assertEqual(admin.post(f"/admin/labels/{second_id}/managers", data={"csrf_token": csrf, "user_id": manager_id, "action": "add"}).status_code, 303)
                self.assertIn("Shared Label", manager.get("/account").text)
                self.assertEqual(manager.get(f"/cp/label?label_id={first_id}").status_code, 200)
                self.assertEqual(manager.get(f"/cp/label?label_id={second_id}").status_code, 200)
                self.assertEqual(outsider.get(f"/cp/label?label_id={second_id}").status_code, 403)
                self.assertEqual(manager.get(f"/tracks/{track_id}").status_code, 200)
                self.assertEqual(admin.post(f"/admin/labels/{first_id}/edit", data={"csrf_token": csrf, "name": "Renamed Label", "description": "Updated"}).status_code, 303)
                self.assertIn("Renamed Label", manager.get(f"/labels/{first_id}").text)
                self.assertIn("Label Artist", manager.get(f"/labels/{first_id}?view=artists").text)
                self.assertIn(f'href="/labels/{first_id}"', manager.get(f"/artists/{artist_id}").text)
                with patch.dict(os.environ, {"SAL_AGENCY_API_KEY": "test-key"}):
                    response = manager.get(f"/api/agency/v1/public-labels/{first_id}", headers={"Authorization": "Bearer test-key"})
                self.assertEqual(response.json()["artists"][0]["id"], artist_id)
                self.assertEqual(response.json()["artists"][0]["banner_image_filename"], "b" * 32 + ".webp")
                self.assertEqual(admin.post(f"/admin/labels/{first_id}/managers", data={"csrf_token": csrf, "user_id": manager_id, "action": "remove"}).status_code, 303)
                self.assertEqual(manager.get(f"/cp/label?label_id={first_id}").status_code, 403)
                self.assertEqual(manager.get(f"/tracks/{track_id}").status_code, 404)
                self.assertEqual(admin.post(f"/admin/labels/{first_id}/delete", data={"csrf_token": csrf}).status_code, 303)
                with SessionLocal() as db:
                    self.assertIsNone(db.get(Artist, artist_id).label_id)
                    self.assertIsNone(db.get(Track, track_id).label_id)
                    self.assertIsNotNone(db.get(Track, track_id))
            finally:
                with SessionLocal() as db:
                    db.query(LabelManager).filter(LabelManager.label_id.in_([first_id, second_id])).delete(synchronize_session=False)
                    track = db.get(Track, track_id)
                    if track:
                        db.delete(track)
                    artist = db.get(Artist, artist_id)
                    if artist:
                        db.delete(artist)
                    for label_id in (first_id, second_id):
                        label = db.get(Label, label_id)
                        if label:
                            db.delete(label)
                    for user_id in (manager_id, outsider_id):
                        db.delete(db.get(User, user_id))
                    db.commit()

    def test_artist_admin_table_and_label_channel_assignment(self):
        from app.models import Label, User

        channels = {"channels": [{"id": 42, "title": "Label Kanal", "name": "label", "music_artist_id": None}]}
        def video_api(method, path, data=None):
            return channels if path.endswith("/channels") else {"channels": [], "videos": []}

        with patch.object(app_module, "video_admin_request", side_effect=video_api):
            with TestClient(app, follow_redirects=False) as admin, TestClient(app, follow_redirects=False) as visitor:
                login = admin.get("/login")
                admin.post("/login", data={"csrf_token": token(login), "username": "admin", "password": "test-admin-password-123"})
                with SessionLocal() as db:
                    user = db.scalar(select(User).where(User.username == "admin"))
                    label = Label(name="Test Label", linked_user_id=user.id)
                    artist = Artist(name="Table Artist", label=label)
                    db.add_all([label, artist])
                    db.commit()
                    label_id, artist_id = label.id, artist.id
                try:
                    dashboard = admin.get("/admin")
                    self.assertIn('id="artist-admin-table"', dashboard.text)
                    self.assertIn(f'artist-account-{artist_id}', dashboard.text)
                    self.assertIn(f'artist-channel-{artist_id}', dashboard.text)
                    table = re.search(r'<table class="admin-table" id="artist-admin-table">.*?</table>', dashboard.text, re.S).group()
                    artist_rows = re.findall(r'<tr>.*?</tr>', table, re.S)
                    self.assertEqual(sum("Table Artist" in row for row in artist_rows), 1)
                    fields = {"csrf_token": token(dashboard), "channel_id": "42"}
                    url = f"/admin/labels/{label_id}/video-channel"
                    self.assertEqual(visitor.post(url, data=fields).status_code, 401)
                    self.assertEqual(admin.post(url, data={**fields, "channel_id": "99"}).status_code, 404)
                    self.assertEqual(admin.post(url, data=fields).status_code, 303)
                    profile = visitor.get(f"/artists/{artist_id}")
                    self.assertIn(f'href="/labels/{label_id}"', profile.text)
                    self.assertIn('Label: Test Label', profile.text)
                    with patch.dict(os.environ, {"SAL_AGENCY_API_KEY": "test-key"}):
                        response = visitor.get(f"/api/agency/v1/public-artists/{artist_id}",
                                               headers={"Authorization": "Bearer test-key"})
                    self.assertEqual(response.json()["label"], {"id": label_id, "name": "Test Label", "video_channel_id": 42})
                finally:
                    with SessionLocal() as db:
                        db.delete(db.get(Artist, artist_id))
                        db.delete(db.get(Label, label_id))
                        db.commit()

    def test_video_statistics_require_admin_and_forward_adjustments(self):
        statistics = {"channels": [{"id": 4, "title": "Artist", "subscribers": 3, "subscriber_boost": 5}],
                      "videos": [{"id": "b" * 32, "title": "Video", "channel_title": "Artist",
                                  "views": 10, "likes": 2, "view_boost": 8, "like_boost": 1}]}
        def video_api(method, path, data=None):
            if path.endswith("/statistics"):
                return statistics
            if path.endswith("/channels"):
                return {"channels": []}
            return {"ok": True}

        with patch.object(app_module, "video_admin_request", side_effect=video_api) as api:
            with TestClient(app, follow_redirects=False) as admin, TestClient(app, follow_redirects=False) as visitor:
                login = admin.get("/login")
                self.assertEqual(admin.post("/login", data={
                    "csrf_token": token(login), "username": "admin", "password": "test-admin-password-123",
                }).status_code, 303)
                dashboard = admin.get("/admin")
                self.assertIn("Tatsächliche Aufrufe: 10", dashboard.text)
                fields = {"csrf_token": token(dashboard), "views": "20", "likes": "4"}
                url = "/admin/video-statistics/videos/" + "b" * 32
                self.assertEqual(visitor.post(url, data=fields).status_code, 401)
                self.assertEqual(admin.post(url, data={**fields, "views": "-1"}).status_code, 422)
                self.assertEqual(admin.post(url, data=fields).status_code, 303)
                api.assert_any_call("POST", "/internal/music/admin/statistics/videos/" + "b" * 32,
                                    {"views": "20", "likes": "4"})

    def test_linked_channel_video_requires_manager_and_remains_public(self):
        from app.models import User

        video_id = "a" * 32
        response_data = {"channel_id": 42, "videos": [{"id": video_id, "title": "Official Video"}]}
        with TestClient(app, follow_redirects=False) as artist, TestClient(app, follow_redirects=False) as outsider:
            for client, name in ((artist, "video_artist"), (outsider, "video_outsider")):
                register = client.get("/register")
                self.assertEqual(client.post("/register", data={
                    "csrf_token": token(register), "username": name, "password": "artist-password-long",
                }).status_code, 303)
            with SessionLocal() as db:
                user_id = db.scalar(select(User.id).where(User.username == "video_artist"))
                outsider_id = db.scalar(select(User.id).where(User.username == "video_outsider"))
                profile = Artist(name="Video Artist", linked_user_id=user_id, video_channel_id=42)
                db.add(profile)
                db.flush()
                track = Track(title="Linked Song", filename="linked-test.wav", artist_id=profile.id)
                db.add(track)
                db.commit()
                artist_id, track_id = profile.id, track.id
            def cleanup():
                with SessionLocal() as db:
                    db.delete(db.get(Artist, artist_id))
                    db.delete(db.get(User, user_id))
                    db.delete(db.get(User, outsider_id))
                    db.commit()
            self.addCleanup(cleanup)
            with patch.dict(os.environ, {"SAL_VIDEO_URL": "https://sal.example/SALVideos"}), patch.object(app_module, "video_admin_request", return_value=response_data):
                management = artist.get(f"/artists/{artist_id}/manage")
                self.assertIn("Official Video", management.text)
                self.assertEqual(outsider.get(f"/artists/{artist_id}/video-studio").status_code, 403)
                studio = artist.get(f"/artists/{artist_id}/video-studio")
                self.assertEqual(studio.status_code, 200)
                self.assertEqual(studio.json()["tracks"][0]["title"], "Linked Song")
                self.assertIsNone(studio.json()["tracks"][0]["video_external_id"])
                self.assertEqual(studio.json()["videos"][0]["id"], video_id)
                self.assertEqual(studio.json()["csrf_token"], token(management))
                form = {"csrf_token": token(management), "track_id": str(track_id), "video_id": video_id}
                self.assertEqual(outsider.post(f"/artists/{artist_id}/videos/link", data=form).status_code, 403)
                self.assertEqual(artist.post(f"/artists/{artist_id}/videos/link", data=form).status_code, 303)
                self.assertEqual(artist.get(f"/artists/{artist_id}/video-studio").json()["tracks"][0]["video_external_id"], video_id)
                with SessionLocal() as db:
                    track = db.get(Track, track_id)
                    self.assertEqual(track.video_external_id, video_id)
                    self.assertEqual(track.status, "pending")
                    track.status = "approved"
                    db.commit()
                self.assertEqual(artist.get(f"/tracks/{track_id}/metadata").json()["video"], f"/tracks/{track_id}/video")
                media = artist.get(f"/tracks/{track_id}/video")
                self.assertEqual(media.status_code, 307)
                self.assertTrue(media.headers["location"].endswith("/SALVideos/media/" + video_id))
                public_media = outsider.get(f"/tracks/{track_id}/video/public")
                self.assertEqual(public_media.status_code, 307)
                self.assertEqual(public_media.headers["location"], media.headers["location"])
                with TestClient(app, follow_redirects=False) as guest:
                    self.assertEqual(guest.get(f"/tracks/{track_id}/video/public").status_code, 307)
                    self.assertEqual(guest.get(f"/tracks/{track_id}/video").status_code, 401)
                with SessionLocal() as db:
                    track = db.get(Track, track_id)
                    track.show_in_video = False
                    db.commit()
                self.assertEqual(outsider.get(f"/tracks/{track_id}/video/public").status_code, 404)
                self.assertEqual(outsider.get(f"/stream/public/{track_id}").status_code, 404)
                with SessionLocal() as db:
                    track = db.get(Track, track_id)
                    track.show_in_video = True
                    track.status = "pending"
                    db.commit()
                self.assertEqual(outsider.get(f"/tracks/{track_id}/video/public").status_code, 404)
                with SessionLocal() as db:
                    track = db.get(Track, track_id)
                    track.status = "approved"
                    db.commit()
            with patch.object(app_module, "video_admin_request", return_value={"channel_id": 42, "videos": []}):
                self.assertEqual(artist.get(f"/tracks/{track_id}/video").status_code, 404)
                self.assertEqual(outsider.get(f"/tracks/{track_id}/video/public").status_code, 404)
                self.assertEqual(artist.post(f"/artists/{artist_id}/videos/link", data=form).status_code, 400)
            with patch.object(app_module, "video_admin_request", return_value={"channel_id": 43, "videos": []}):
                self.assertEqual(artist.get(f"/artists/{artist_id}/video-studio").status_code, 409)

    def test_artist_upload_moderation_and_library(self):
        image = BytesIO()
        Image.new("RGB", (20, 20), "red").save(image, format="PNG")
        audio = BytesIO()
        with wave.open(audio, "wb") as stream:
            stream.setnchannels(1)
            stream.setsampwidth(2)
            stream.setframerate(8000)
            stream.writeframes(b"\0\0" * 800)

        with TestClient(app, follow_redirects=False) as artist, TestClient(app, follow_redirects=False) as admin, TestClient(app, follow_redirects=False) as listener:
            self.assertIn("Legacy Track", listener.get("/").text)
            self.assertEqual(len(listener.get("/artists/10/about-data").json()["about"]), 550)
            register = artist.get("/register")
            self.assertEqual(artist.post("/register", data={
                "csrf_token": token(register), "username": "artist_user",
                "password": "artist-password-long",
            }).status_code, 303)
            login = admin.get("/login")
            self.assertEqual(admin.post("/login", data={
                "csrf_token": token(login), "username": "admin", "password": "test-admin-password-123",
            }).status_code, 303)
            dashboard = admin.get("/admin")
            self.assertEqual(admin.post("/admin/artists", data={
                "csrf_token": token(dashboard), "name": "Test Artist", "user_id": "2",
            }).status_code, 303)
            with SessionLocal() as db:
                artist_id = db.scalar(select(Artist.id).where(Artist.name == "Test Artist"))
            management = artist.get(f"/artists/{artist_id}/manage")
            self.assertEqual(management.status_code, 200)
            self.assertEqual(artist.post(f"/artists/{artist_id}/albums", data={
                "csrf_token": token(management), "title": "New Album",
            }).status_code, 303)
            management = artist.get(f"/artists/{artist_id}/manage")
            with SessionLocal() as db:
                album_id = db.scalar(select(Album.id).where(Album.artist_id == artist_id, Album.title == "New Album"))
            result = artist.post("/tracks", data={
                "csrf_token": token(management), "artist_id": str(artist_id),
                "album_id": str(album_id), "title": "Unreleased Song", "lyrics": "Artist-written lyrics",
                "genre": "Pop", "release_date": "2026-11-15", "download_allowed": "on",
            }, files=[
                ("audios", ("song.wav", audio.getvalue(), "audio/wav")),
                ("cover", ("cover.png", image.getvalue(), "image/png")),
                ("video", ("video.mp4", b"video-data", "video/mp4")),
            ])
            self.assertEqual(result.status_code, 303, result.text)
            dashboard = admin.get("/admin")
            track_id = int(re.search(r'/tracks/(\d+)">Unreleased Song', dashboard.text).group(1))
            self.assertNotIn("Unreleased Song", listener.get("/").text)
            self.assertEqual(listener.get(f"/tracks/{track_id}").status_code, 401)
            self.assertEqual(listener.get(f"/tracks/{track_id}/cover").status_code, 401)
            self.assertEqual(artist.get(f"/tracks/{track_id}/video").status_code, 200)
            self.assertEqual(admin.post(f"/admin/tracks/{track_id}/review", data={
                "csrf_token": token(dashboard), "action": "approve",
            }).status_code, 303)
            self.assertIn("Unreleased Song", listener.get("/").text)
            self.assertIn("New Album", listener.get(f"/artists/{artist_id}").text)
            register = listener.get("/register")
            self.assertEqual(listener.post("/register", data={
                "csrf_token": token(register), "username": "listener_user",
                "password": "listener-password-long",
            }).status_code, 303)
            detail = listener.get(f"/tracks/{track_id}")
            self.assertIn("Artist-written lyrics", detail.text)
            self.assertEqual(listener.post(f"/tracks/{track_id}/favorite", data={"csrf_token": token(detail)}).status_code, 303)
            self.assertIn("Unreleased Song", listener.get("/library").text)
            playlists = listener.get("/playlists")
            created = listener.post("/playlists", data={"csrf_token": token(playlists), "name": "Test Playlist"})
            self.assertEqual(created.status_code, 303)
            playlist_id = int(created.headers["location"].rsplit("/", 1)[-1])
            detail = listener.get(f"/tracks/{track_id}")
            self.assertEqual(listener.post("/playlists/add", data={
                "csrf_token": token(detail), "playlist_id": str(playlist_id), "track_id": str(track_id),
            }).status_code, 303)
            self.assertIn("Unreleased Song", listener.get(f"/playlists/{playlist_id}").text)
            self.assertEqual(listener.get(f"/tracks/{track_id}/download").content, audio.getvalue())
            self.assertIn("Unreleased Song", listener.get("/downloads").text)
            self.assertEqual(listener.get(f"/artists/{artist_id}/manage").status_code, 403)
            edit = artist.get(f"/artists/{artist_id}/tracks/{track_id}/edit")
            fields = {
                "csrf_token": token(edit), "title": "Revised Song", "album_id": str(album_id),
                "genre": "Pop", "lyrics": "Revised lyrics", "release_date": "2026-11-15",
            }
            self.assertEqual(artist.post(f"/artists/{artist_id}/tracks/{track_id}/edit", data=fields).status_code, 303)
            self.assertEqual(listener.get(f"/tracks/{track_id}").status_code, 404)
            self.assertEqual(listener.get(f"/tracks/{track_id}/download").status_code, 404)
            dashboard = admin.get("/admin")
            self.assertEqual(admin.post(f"/admin/tracks/{track_id}/review", data={
                "csrf_token": token(dashboard), "action": "reject", "reason": "Bitte korrigieren",
            }).status_code, 303)
            self.assertIn("Bitte korrigieren", artist.get(f"/artists/{artist_id}/albums/{album_id}/edit").text)
            edit = artist.get(f"/artists/{artist_id}/tracks/{track_id}/edit")
            fields["csrf_token"] = token(edit)
            self.assertEqual(artist.post(f"/artists/{artist_id}/tracks/{track_id}/edit", data=fields).status_code, 303)
            dashboard = admin.get("/admin")
            self.assertEqual(admin.post(f"/admin/tracks/{track_id}/review", data={
                "csrf_token": token(dashboard), "action": "approve",
            }).status_code, 303)
            self.assertIn("Revised Song", listener.get("/library").text)
            self.assertEqual(listener.get(f"/tracks/{track_id}/download").status_code, 404)
            dashboard = admin.get("/admin")
            self.assertEqual(admin.post("/admin/users/3/membership", data={
                "csrf_token": token(dashboard), "membership": "vip",
            }).status_code, 303)
            self.assertIn("VIP", listener.get("/account").text)

            management = artist.get(f"/artists/{artist_id}/manage")
            self.assertEqual(artist.post(f"/artists/{artist_id}/manage", data=dict(
                name="Test Artist", csrf_token=token(management),
                section_order=["albums", "singles", "videos"],
            )).status_code, 303)
            profile = listener.get(f"/artists/{artist_id}").text
            self.assertLess(profile.index("<h2>Alben</h2>"), profile.index("<h2>Singles</h2>"))
            self.assertLess(profile.index("<h2>Singles</h2>"), profile.index("<h2>Musikvideos</h2>"))
            self.assertNotIn("<h2>Neuerscheinung</h2>", profile)

            tagged_path = ROOT / "tagged.wav"
            tagged_path.write_bytes(audio.getvalue())
            tagged = WAVE(tagged_path)
            tagged.add_tags()
            tagged.tags.add(TIT2(encoding=3, text=["Batch Song"]))
            tagged.tags.add(TPE1(encoding=3, text=["Imported Artist"]))
            tagged.save()
            dashboard = admin.get("/admin")
            batch = admin.post("/tracks", data={"csrf_token": token(dashboard), "artist_id": ""}, files=[
                ("audios", ("one.wav", tagged_path.read_bytes(), "audio/wav")),
                ("audios", ("two.wav", tagged_path.read_bytes(), "audio/wav")),
            ])
            self.assertEqual(batch.status_code, 303, batch.text)
            self.assertIn("Batch Song", listener.get("/").text)

    def test_release_wizard_about_and_footer_settings(self):
        image = BytesIO()
        Image.new("RGB", (20, 20), "blue").save(image, format="PNG")
        audio = BytesIO()
        with wave.open(audio, "wb") as stream:
            stream.setnchannels(1)
            stream.setsampwidth(2)
            stream.setframerate(8000)
            stream.writeframes(b"\0\0" * 800)
        with TestClient(app, follow_redirects=False) as artist, TestClient(app, follow_redirects=False) as admin, TestClient(app, follow_redirects=False) as visitor:
            register = artist.get("/register")
            self.assertEqual(artist.post("/register", data={
                "csrf_token": token(register), "username": "wizard_artist",
                "password": "artist-password-long",
            }).status_code, 303)
            login = admin.get("/login")
            self.assertEqual(admin.post("/login", data={
                "csrf_token": token(login), "username": "admin", "password": "test-admin-password-123",
            }).status_code, 303)
            from app.models import User
            with SessionLocal() as db:
                user_id = db.scalar(select(User.id).where(User.username == "wizard_artist"))
            dashboard = admin.get("/admin")
            self.assertEqual(admin.post("/admin/artists", data={
                "csrf_token": token(dashboard), "name": "Wizard Artist", "user_id": str(user_id),
            }).status_code, 303)
            with SessionLocal() as db:
                artist_id = db.scalar(select(Artist.id).where(Artist.name == "Wizard Artist"))
            management = artist.get(f"/artists/{artist_id}/manage")
            self.assertEqual(artist.post(f"/artists/{artist_id}/manage", data={
                "csrf_token": token(management), "name": "Wizard Artist",
                "bio": "Kurztext", "about_text": "Ausführlicher Text\nWeitere Zeile",
            }).status_code, 303)
            profile = visitor.get(f"/artists/{artist_id}")
            self.assertIn("Kurztext", profile.text)
            self.assertNotIn("Weitere Zeile", profile.text)
            self.assertIn("data-about-url", profile.text)
            self.assertIn("Weitere Zeile", visitor.get(f"/artists/{artist_id}/about").text)
            self.assertIn("Weitere Zeile", visitor.get(f"/artists/{artist_id}/about-data").json()["about"])
            wizard = artist.get(f"/artists/{artist_id}/release?kind=album")
            self.assertEqual(wizard.status_code, 200)
            self.assertEqual(visitor.get(f"/artists/{artist_id}/release").status_code, 401)

            def submit(kind, count, cover=True):
                files = [("audios", (f"song-{i}.wav", audio.getvalue(), "audio/wav")) for i in range(count)]
                if cover:
                    files.append(("cover", ("cover.png", image.getvalue(), "image/png")))
                return artist.post("/tracks", data={
                    "csrf_token": token(wizard), "artist_id": str(artist_id),
                    "release_type": kind, "release_title": f"Release {kind} {count}",
                }, files=files)

            for kind, count in (("single", 2), ("ep", 1), ("ep", 7), ("album", 6), ("album", 31)):
                self.assertEqual(submit(kind, count).status_code, 400, (kind, count))
            self.assertEqual(submit("single", 1, cover=False).status_code, 400)
            self.assertEqual(submit("single", 1).status_code, 303)
            self.assertEqual(submit("ep", 2).status_code, 303)
            self.assertEqual(submit("ep", 6).status_code, 303)
            self.assertEqual(submit("album", 7).status_code, 303)
            self.assertEqual(submit("album", 30).status_code, 303)
            ajax_upload = artist.post("/tracks", headers={"X-Requested-With": "XMLHttpRequest"}, data={
                "csrf_token": token(wizard), "artist_id": str(artist_id),
                "release_type": "single", "release_title": "AJAX Single",
            }, files=[
                ("audios", ("ajax.wav", audio.getvalue(), "audio/wav")),
                ("cover", ("cover.png", image.getvalue(), "image/png")),
            ])
            self.assertEqual(ajax_upload.status_code, 200)
            self.assertEqual(ajax_upload.json()["redirect"], f"/artists/{artist_id}/manage#uploads")
            with patch.object(app_module, "MAX_AUDIO_BYTES", len(audio.getvalue())), patch.object(
                app_module, "MAX_BATCH_BYTES", len(audio.getvalue())
            ):
                self.assertEqual(submit("single", 1).status_code, 303)
            with patch.object(app_module, "MAX_AUDIO_BYTES", len(audio.getvalue()) - 1):
                self.assertEqual(submit("single", 1).status_code, 413)
            with patch.object(app_module, "MAX_BATCH_BYTES", len(audio.getvalue()) * 2 - 1):
                self.assertEqual(submit("ep", 2).status_code, 413)
            self.assertEqual(app_module.MAX_AUDIO_BYTES, 24 * 1024**3)
            self.assertEqual(app_module.MAX_BATCH_BYTES, 24 * 1024**3)
            failed = artist.post("/tracks", data={
                "csrf_token": token(wizard), "artist_id": str(artist_id),
                "release_type": "ep", "release_title": "Invalid Batch",
            }, files=[
                ("audios", ("good.wav", audio.getvalue(), "audio/wav")),
                ("audios", ("empty.wav", b"", "audio/wav")),
                ("cover", ("cover.png", image.getvalue(), "image/png")),
            ])
            self.assertEqual(failed.status_code, 400)
            with SessionLocal() as db:
                ep = db.scalar(select(Album).where(Album.artist_id == artist_id, Album.release_type == "ep"))
                album = db.scalar(select(Album).where(Album.artist_id == artist_id, Album.title == "Release album 30"))
                tracks = db.scalars(select(Track).where(Track.album_id == album.id)).all()
                self.assertEqual(len(tracks), 30)
                self.assertTrue(all(track.status == "pending" and track.cover_filename for track in tracks))
                self.assertEqual(len({track.cover_filename for track in tracks}), 30)
                self.assertIsNotNone(ep)
                self.assertIsNone(db.scalar(select(Album).where(Album.title == "Invalid Batch")))
                ep_track_id = db.scalar(select(Track.id).where(Track.album_id == ep.id).limit(1))
                album_id = album.id
                album_track_ids = [track.id for track in tracks]
                self.assertEqual([track.sort_order for track in tracks], list(range(30)))
            management = artist.get(f"/artists/{artist_id}/manage")
            self.assertIn('data-cp-panel="profil"', management.text)
            self.assertIn('data-cp-panel="uploads"', management.text)
            self.assertIn(f"/artists/{artist_id}/albums/{album_id}/edit", management.text)
            self.assertNotIn("song-0", management.text.split('id="uploads"')[1].split('id="videos"')[0])
            album_edit = artist.get(f"/artists/{artist_id}/albums/{album_id}/edit")
            self.assertIn("song-0", album_edit.text)
            self.assertIn("data-sortable-tracks", album_edit.text)
            self.assertIn('src="/static/sortable-tracks.js"', album_edit.text)
            self.assertEqual(visitor.get(f"/artists/{artist_id}/albums/{album_id}/edit").status_code, 401)
            sorted_ids = list(reversed(album_track_ids))
            reordered = artist.post(f"/artists/{artist_id}/tracks/order", data={
                "csrf_token": token(management), "track_ids": json.dumps(sorted_ids), "album_id": str(album_id),
            })
            self.assertEqual(reordered.status_code, 200, reordered.text)
            self.assertEqual(artist.post(f"/artists/{artist_id}/tracks/order", data={
                "csrf_token": token(management), "track_ids": json.dumps([sorted_ids[0], sorted_ids[0]]),
            }).status_code, 400)
            self.assertEqual(artist.post(f"/artists/{artist_id}/tracks/order", data={
                "csrf_token": token(management), "track_ids": json.dumps(sorted_ids[:-1]), "album_id": str(album_id),
            }).status_code, 400)
            with SessionLocal() as db:
                self.assertEqual(db.scalars(
                    select(Track.id).where(Track.album_id == album_id).order_by(Track.sort_order)
                ).all(), sorted_ids)
            self.assertNotIn("Release album 30", visitor.get(f"/artists/{artist_id}").text)
            self.assertEqual(visitor.get(f"/tracks/{ep_track_id}/cover").status_code, 401)
            dashboard = admin.get("/admin")
            self.assertEqual(admin.post(f"/admin/tracks/{ep_track_id}/review", data={
                "csrf_token": token(dashboard), "action": "approve",
            }).status_code, 303)
            self.assertEqual(visitor.get(f"/tracks/{ep_track_id}/cover").status_code, 200)
            self.assertIn(f"/tracks/{ep_track_id}/cover", visitor.get(f"/artists/{artist_id}").text)

            for track_id in sorted_ids[:2]:
                dashboard = admin.get("/admin")
                self.assertEqual(admin.post(f"/admin/tracks/{track_id}/review", data={
                    "csrf_token": token(dashboard), "action": "approve",
                }).status_code, 303)
            register = visitor.get("/register")
            self.assertEqual(visitor.post("/register", data={
                "csrf_token": token(register), "username": "label_user",
                "password": "label-password-long",
            }).status_code, 303)
            with SessionLocal() as db:
                from app.models import User
                label_user_id = db.scalar(select(User.id).where(User.username == "label_user"))
            dashboard = admin.get("/admin")
            self.assertIn('id="labels"', dashboard.text)
            self.assertEqual(admin.post("/admin/labels", data={
                "csrf_token": token(dashboard), "name": "Test Label",
                "description": "Label description", "user_id": str(label_user_id),
            }).status_code, 303)
            with SessionLocal() as db:
                from app.models import Label
                label = db.scalar(select(Label).where(Label.name == "Test Label"))
            dashboard = admin.get("/admin")
            self.assertEqual(admin.post(f"/admin/labels/{label.id}/artists", data={
                "csrf_token": token(dashboard), "artist_id": str(artist_id), "action": "assign",
            }).status_code, 303)
            self.assertEqual(visitor.get("/cp/label").status_code, 200)
            self.assertIn("Wizard Artist", visitor.get("/cp/label").text)
            self.assertIn("LABEL CP", visitor.get("/account").text)
            self.assertEqual(visitor.get("/cp/artist").status_code, 403)
            self.assertEqual(visitor.get(f"/artists/{artist_id}/albums/{album_id}/edit").status_code, 403)
            album_page = visitor.get(f"/albums/{album_id}")
            self.assertIn(f'data-play-queue="{sorted_ids[0]},{sorted_ids[1]}"', album_page.text)
            self.assertEqual(visitor.get(f"/tracks/{sorted_ids[0]}/metadata").status_code, 200)
            self.assertEqual(artist.post(f"/artists/{artist_id}/albums/{album_id}/edit", data={
                "csrf_token": token(album_edit), "title": "Umbenannt",
            }).status_code, 303)
            with SessionLocal() as db:
                self.assertEqual(db.get(Album, album_id).title, "Umbenannt")
                self.assertEqual(db.get(Track, sorted_ids[0]).status, "pending")
                self.assertEqual(db.get(Track, sorted_ids[1]).status, "pending")
            self.assertEqual(admin.get("/cp/admin").status_code, 303)

            dashboard = admin.get("/admin")
            self.assertEqual(admin.post("/admin/site-settings", data={
                "csrf_token": token(dashboard), "changelog": "Neue Version",
                "roadmap": "Nächstes Ziel", "github_url": "https://github.com/example/project",
                "donation_url": "https://example.com/donate", "roadmap_progress": "63",
            }).status_code, 303)
            self.assertIn("Neue Version", visitor.get("/changelog").text)
            self.assertIn("Nächstes Ziel", visitor.get("/roadmap").text)
            self.assertEqual(visitor.get("/info/roadmap.json").json()["progress"], 63)
            dashboard = admin.get("/admin")
            self.assertIn('value="63"', dashboard.text)
            footer = visitor.get("/").text
            self.assertIn("https://github.com/example/project", footer)
            self.assertIn("https://example.com/donate", footer)
            self.assertEqual(artist.post("/admin/site-settings", data={
                "csrf_token": token(wizard), "github_url": "https://example.com",
            }).status_code, 403)

    def test_z_release_deletion_video_and_cover_fallback(self):
        from app.models import Download, Favorite, Label, Playlist, PlaylistTrack, User

        with TestClient(app, follow_redirects=False) as artist, TestClient(app, follow_redirects=False) as label, TestClient(app, follow_redirects=False) as outsider, TestClient(app, follow_redirects=False) as admin:
            for client, username in ((artist, "delete_artist"), (label, "delete_label"), (outsider, "delete_outsider")):
                self.assertEqual(client.post("/register", data={
                    "csrf_token": token(client.get("/register")), "username": username,
                    "password": "password-long-enough",
                }).status_code, 303)
            self.assertEqual(admin.post("/login", data={
                "csrf_token": token(admin.get("/login")), "username": "admin", "password": "test-admin-password-123",
            }).status_code, 303)
            with SessionLocal() as db:
                artist_user = db.scalar(select(User).where(User.username == "delete_artist"))
                label_user = db.scalar(select(User).where(User.username == "delete_label"))
                owner = Artist(name="Deletion Artist", linked_user_id=artist_user.id)
                other = Artist(name="Other Artist")
                label_model = Label(name="Deletion Label", linked_user_id=label_user.id)
                owner.label = label_model
                db.add_all([owner, other])
                db.flush()
                album = Album(title="Deletion EP", release_type="ep", artist_id=owner.id)
                db.add(album)
                db.flush()
                first = Track(title="First", filename="delete_first.wav", cover_filename="delete_shared.webp", artist_id=owner.id, album_id=album.id, status="approved")
                second = Track(title="Second", filename="delete_second.wav", artist_id=owner.id, album_id=album.id, status="approved")
                third = Track(title="Third", filename="delete_third.wav", cover_filename="delete_shared.webp", artist_id=owner.id, album_id=album.id, status="approved")
                other_track = Track(title="Other", filename="delete_other.wav", artist_id=other.id, status="approved")
                db.add_all([first, second, third, other_track])
                db.flush()
                playlist = Playlist(user_id=label_user.id, name="Deletion Playlist")
                db.add(playlist)
                db.flush()
                db.add_all([Favorite(user_id=label_user.id, track_id=first.id),
                            Download(user_id=label_user.id, track_id=first.id),
                            PlaylistTrack(playlist_id=playlist.id, track_id=first.id)])
                db.commit()
                artist_id, other_id, album_id = owner.id, other.id, album.id
                first_id, second_id, third_id, other_track_id = first.id, second.id, third.id, other_track.id
                label_id = label_user.id
                playlist_id = playlist.id
            for name in ("delete_first.wav", "delete_second.wav", "delete_third.wav", "delete_other.wav", "delete_shared.webp"):
                (ROOT / "audio" / name).write_bytes(b"test")
            metadata = outsider.get(f"/tracks/{second_id}/metadata").json()
            self.assertEqual(metadata["cover"], f"/tracks/{first_id}/cover")
            self.assertIsNone(metadata["video"])
            playlist_page = label.get(f"/playlists/{playlist_id}")
            self.assertIn(f'data-play-queue="{first_id}"', playlist_page.text)
            self.assertEqual(outsider.get(f"/artists/{artist_id}/albums/{album_id}/delete").status_code, 403)
            self.assertEqual(label.get(f"/artists/{other_id}/tracks/{other_track_id}/delete").status_code, 403)
            label_cp = label.get("/cp/label")
            self.assertIn(f"/artists/{artist_id}/albums/{album_id}/delete", label_cp.text)
            self.assertIn("alle zugehörigen Titel", label.get(f"/artists/{artist_id}/albums/{album_id}/delete").text)
            self.assertEqual(outsider.post(f"/artists/{artist_id}/videos", data={
                "csrf_token": token(outsider.get("/account")), "track_id": str(second_id),
            }, files={"video": ("video.mp4", b"video-data", "video/mp4")}).status_code, 403)
            self.assertEqual(label.post(f"/artists/{artist_id}/videos", data={
                "csrf_token": token(label_cp), "track_id": str(other_track_id),
            }, files={"video": ("video.mp4", b"video-data", "video/mp4")}).status_code, 400)
            video_upload = label.post(f"/artists/{artist_id}/videos", headers={"X-Requested-With": "XMLHttpRequest"}, data={
                "csrf_token": token(label_cp), "track_id": str(second_id),
            }, files={"video": ("video.mp4", b"video-data", "video/mp4")})
            self.assertEqual(video_upload.status_code, 200, video_upload.text)
            self.assertEqual(video_upload.json()["redirect"], "/cp/label#label-releases")
            self.assertEqual(outsider.get(f"/tracks/{second_id}/metadata").status_code, 404)
            self.assertEqual(label.get(f"/tracks/{second_id}/metadata").json()["video"], f"/tracks/{second_id}/video")
            self.assertEqual(label.get(f"/tracks/{second_id}/video").content, b"video-data")
            with SessionLocal() as db:
                video_name = db.get(Track, second_id).video_filename
                self.assertEqual(db.get(Track, second_id).status, "pending")
            replacement = artist.post(f"/artists/{artist_id}/videos", data={
                "csrf_token": token(artist.get(f"/artists/{artist_id}/manage")), "track_id": str(second_id),
            }, files={"video": ("replacement.webm", b"replacement", "video/webm")})
            self.assertEqual(replacement.status_code, 303)
            self.assertFalse((ROOT / "audio" / video_name).exists())
            with SessionLocal() as db:
                video_name = db.get(Track, second_id).video_filename
            self.assertEqual(label.post(f"/artists/{artist_id}/tracks/{first_id}/delete", data={"csrf_token": "bad"}).status_code, 403)
            self.assertEqual(label.post(f"/artists/{artist_id}/tracks/{first_id}/delete", data={"csrf_token": token(label_cp)}).status_code, 303)
            self.assertFalse((ROOT / "audio" / "delete_first.wav").exists())
            self.assertTrue((ROOT / "audio" / "delete_shared.webp").exists())
            with SessionLocal() as db:
                self.assertIsNone(db.get(Track, first_id))
                self.assertIsNone(db.get(Favorite, (label_id, first_id)))
                self.assertIsNone(db.get(Download, (label_id, first_id)))
                self.assertIsNone(db.scalar(select(PlaylistTrack).where(PlaylistTrack.track_id == first_id)))
            confirm = artist.get(f"/artists/{artist_id}/albums/{album_id}/delete")
            self.assertEqual(artist.post(f"/artists/{artist_id}/albums/{album_id}/delete", data={"csrf_token": token(confirm)}).status_code, 303)
            for name in ("delete_second.wav", "delete_third.wav", "delete_shared.webp", video_name):
                self.assertFalse((ROOT / "audio" / name).exists(), name)
            with SessionLocal() as db:
                self.assertIsNone(db.get(Album, album_id))
                self.assertIsNone(db.get(Track, second_id))
                self.assertIsNone(db.get(Track, third_id))
            confirm = admin.get(f"/artists/{other_id}/tracks/{other_track_id}/delete")
            self.assertEqual(admin.post(f"/artists/{other_id}/tracks/{other_track_id}/delete", data={"csrf_token": token(confirm)}).status_code, 303)
            self.assertFalse((ROOT / "audio" / "delete_other.wav").exists())


def tearDownModule():
    gc.collect()
    engine.dispose()
    TEMP.cleanup()


if __name__ == "__main__":
    unittest.main()
