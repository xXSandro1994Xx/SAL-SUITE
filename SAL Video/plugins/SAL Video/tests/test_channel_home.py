import base64
import gc
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient
from itsdangerous import TimestampSigner

os.environ["SAL_VIDEO_SESSION_SECRET"] = "test-video-session-secret"
os.environ["SAL_MUSIC_API_KEY"] = "test-platform-key"
original_mkdir = Path.mkdir


def safe_mkdir(path, *args, **kwargs):
    if path == Path("/data"):
        return None
    return original_mkdir(path, *args, **kwargs)


with patch.object(Path, "mkdir", safe_mkdir):
    import app as video


class ChannelHomeAndHeaderTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.orig_data = video.DATA
        self.orig_info = video.INFO_DIR
        video.DATA = Path(self.tmp.name)
        video.INFO_DIR = video.DATA / "info"
        (video.DATA / "videos").mkdir(parents=True, exist_ok=True)
        (video.DATA / "images").mkdir(parents=True, exist_ok=True)
        video.init_database()

        self.vid1 = "a" * 32
        self.vid2 = "b" * 32
        with video.database() as db:
            db.execute("INSERT INTO users (id, username, password_hash) VALUES (1, 'leon', 'unused'), (2, 'partner', 'unused')")
            db.execute("INSERT INTO channels (id, user_id, name, title, description) VALUES (10, 1, 'EmpathicLeon', 'Empathic Leon', 'Artist Bio')")
            db.execute("INSERT INTO channels (id, user_id, name, title, subscriber_boost) VALUES (20, 2, 'PartnerChannel', 'Partner Kanal', 42)")
            db.execute("INSERT INTO music_artist_channels (channel_id, artist_id) VALUES (10, 7)")
            db.execute(
                "INSERT INTO videos (id, channel_id, filename, title, visibility) VALUES (?, 10, 'v1.mp4', 'Allgemeines Video Eins', 'public')",
                (self.vid1,),
            )
            db.execute(
                "INSERT INTO videos (id, channel_id, filename, title, visibility) VALUES (?, 10, 'v2.mp4', 'Playlist Video Zwei', 'public')",
                (self.vid2,),
            )
            db.execute(
                "INSERT INTO playlists (id, channel_id, title, description, show_on_home, position) VALUES (1, 10, 'Beste Auftritte', 'Ausgewählte Clips', 0, 1)"
            )
            db.execute(
                "INSERT INTO playlist_videos (playlist_id, video_id, position) VALUES (1, ?, 0)",
                (self.vid2,),
            )

        self.client = TestClient(video.app, follow_redirects=False)
        session = base64.b64encode(json.dumps({"uid": 1, "channel_id": 10}).encode())
        self.client.cookies.set(
            "sal_video_session",
            TimestampSigner(video.SECRET).sign(session).decode(),
            path="/",
        )
        self.headers = {"origin": "http://testserver"}

    def tearDown(self):
        video.DATA = self.orig_data
        video.INFO_DIR = self.orig_info
        gc.collect()
        try:
            self.tmp.cleanup()
        except PermissionError:
            pass

    def test_artist_badge_clean_and_label_below_channel_name(self):
        profile = {
            "id": 7,
            "name": "Empathic Leon",
            "tracks": [{"id": 99, "title": "Licht im Sturm", "release_type": "single"}],
            "label": {"id": 12, "name": "SAL Record", "video_channel_id": 20},
        }
        with patch.object(video, "linked_music_profile", return_value=profile):
            res = self.client.get("/@EmpathicLeon")
        self.assertEqual(res.status_code, 200)
        html = res.text
        self.assertIn('<span class="artist-label-badge">Artist-Profil</span>', html)
        self.assertNotIn("LABEL · Artist-Profil", html)
        self.assertIn('<div class="channel-label-meta">Label: <a href="/SALVideos/label/12">SAL Record</a></div>', html)
        # Label muss unter dem Kanalnamen (<h2>) stehen, nicht darüber im Badge
        self.assertLess(html.index("<h2>Empathic Leon</h2>"), html.index('class="channel-label-meta"'))
        # Trennzeichen-Bug behoben (kein "? ... Aufrufe")
        self.assertNotIn("Abos ? ", html)
        self.assertIn("Abos · ", html)

    def test_overview_hides_general_video_list_while_videos_tab_keeps_it(self):
        profile = {"id": 7, "name": "Empathic Leon", "tracks": []}
        with patch.object(video, "linked_music_profile", return_value=profile):
            overview = self.client.get("/@EmpathicLeon")
            videos_tab = self.client.get("/@EmpathicLeon?view=videos")
        self.assertEqual(overview.status_code, 200)
        self.assertNotIn('<section id="videos">', overview.text)
        self.assertNotIn("Allgemeines Video Eins", overview.text)
        self.assertIn("Startseiten-Abschnitte verwalten", overview.text)

        self.assertEqual(videos_tab.status_code, 200)
        self.assertIn('<section id="videos">', videos_tab.text)
        self.assertIn("Allgemeines Video Eins", videos_tab.text)

    def test_studio_home_sections_crud_and_rendering(self):
        profile = {
            "id": 7,
            "name": "Empathic Leon",
            "tracks": [{"id": 99, "title": "Licht im Sturm", "release_type": "single"}],
        }
        studio = self.client.get("/studio/home")
        self.assertEqual(studio.status_code, 200)
        self.assertIn("Startseiten-Abschnitte", studio.text)

        # 1. Playlist-Abschnitt anlegen
        r1 = self.client.post(
            "/studio/home/sections",
            data={"kind": "playlist", "title": "Meine Highlights", "description": "Handverlesen", "playlist_id": "1"},
            headers=self.headers,
        )
        self.assertEqual(r1.status_code, 303)

        # 2. Verlinkte Kanäle-Abschnitt anlegen
        r2 = self.client.post(
            "/studio/home/sections",
            data={"kind": "channels", "title": "Empfohlene Kanäle", "channel_ids": ["20"]},
            headers=self.headers,
        )
        self.assertEqual(r2.status_code, 303)

        # 3. Musik-Veröffentlichungen-Abschnitt anlegen
        r3 = self.client.post(
            "/studio/home/sections",
            data={"kind": "music_releases", "title": "Aktuelle Musik", "description": "Neu auf SAL Music"},
            headers=self.headers,
        )
        self.assertEqual(r3.status_code, 303)

        with patch.object(video, "linked_music_profile", return_value=profile):
            html = self.client.get("/@EmpathicLeon").text

        # Keine allgemeine Videoliste auf Startseite
        self.assertNotIn('<section id="videos">', html)
        self.assertNotIn("Allgemeines Video Eins", html)
        # Alle 3 Abschnitte sind sichtbar in der angelegten Reihenfolge
        self.assertIn("Meine Highlights", html)
        self.assertIn("Playlist Video Zwei", html)
        self.assertIn("Empfohlene Kanäle", html)
        self.assertIn("Partner Kanal", html)
        self.assertIn("@PartnerChannel", html)
        self.assertIn("42 Abos", html)
        self.assertIn("Aktuelle Musik", html)
        self.assertIn("Licht im Sturm", html)
        self.assertLess(html.index("Meine Highlights"), html.index("Empfohlene Kanäle"))
        self.assertLess(html.index("Empfohlene Kanäle"), html.index("Aktuelle Musik"))

        # Reihenfolge umkehren via AJAX-Endpoint
        with video.database() as db:
            ids = [str(r["id"]) for r in db.execute("SELECT id FROM channel_home_sections ORDER BY position, id").fetchall()]
        self.assertEqual(len(ids), 3)
        reorder = self.client.post(
            "/studio/home/reorder",
            data={"order": ",".join(reversed(ids))},
            headers=self.headers,
        )
        self.assertEqual(reorder.status_code, 200)

        with patch.object(video, "linked_music_profile", return_value=profile):
            html_reordered = self.client.get("/@EmpathicLeon").text
        self.assertLess(html_reordered.index("Aktuelle Musik"), html_reordered.index("Empfohlene Kanäle"))
        self.assertLess(html_reordered.index("Empfohlene Kanäle"), html_reordered.index("Meine Highlights"))

        # Abschnitt bearbeiten & löschen
        upd = self.client.post(
            f"/studio/home/sections/{ids[1]}",
            data={"title": "Partner & Freunde", "description": "Schau vorbei", "channel_ids": ["20"]},
            headers=self.headers,
        )
        self.assertEqual(upd.status_code, 303)
        delete = self.client.post(
            f"/studio/home/sections/{ids[0]}/delete",
            headers=self.headers,
        )
        self.assertEqual(delete.status_code, 303)

        with patch.object(video, "linked_music_profile", return_value=profile):
            html_after = self.client.get("/@EmpathicLeon").text
        self.assertIn("Partner &amp; Freunde", html_after)
        self.assertNotIn("Meine Highlights", html_after)

    def test_playlist_overview_and_watch_playlist_sidebar(self):
        # Zwei öffentliche Videos + 1 privates Video in Playlist 1 (über Startseite freigegeben)
        priv_id = "c" * 32
        with video.database() as db:
            db.execute("UPDATE playlists SET show_on_home=1 WHERE id=1")
            db.execute(
                "INSERT INTO videos (id, channel_id, filename, title, visibility) VALUES (?, 10, 'priv.mp4', 'Geheimclip', 'private')",
                (priv_id,),
            )
            db.execute("INSERT INTO playlist_videos (playlist_id, video_id, position) VALUES (1, ?, 1)", (self.vid1,))
            db.execute("INSERT INTO playlist_videos (playlist_id, video_id, position) VALUES (1, ?, 2)", (priv_id,))

        # 1. Kanal-Startseite: Alle-abspielen-Button & kurzer zufälliger Playlist-Code (/playlist/{code})
        from modules.playlists import get_playlist_public_code
        with video.database() as db:
            pl_code = get_playlist_public_code(db, 1)
        self.assertRegex(pl_code, r"^[a-f0-9]{12}$")

        profile = {"id": 7, "name": "Empathic Leon", "tracks": []}
        with patch.object(video, "linked_music_profile", return_value=profile):
            ch_html = self.client.get("/@EmpathicLeon").text
        self.assertIn(f"/SALVideos/playlist/{pl_code}", ch_html)
        self.assertIn("Alle abspielen", ch_html)

        # 2. Playlist-Übersicht (Bild 2) als Gast – kein <aside> mehr, damit dunkle Hero-Karte sauber lesbar bleibt
        guest = TestClient(video.app, follow_redirects=False)
        pl_page = guest.get("/playlists/public/1")
        self.assertEqual(pl_page.status_code, 200)
        self.assertIn('<div class="pl-hero-card">', pl_page.text)
        self.assertIn("Alle abspielen", pl_page.text)
        self.assertIn(f"/SALVideos/playlist/{pl_code}", pl_page.text)
        self.assertIn("Playlist Video Zwei", pl_page.text)
        self.assertIn("Allgemeines Video Eins", pl_page.text)
        self.assertNotIn("Geheimclip", pl_page.text)

        # 3. Legacy-Nummer /playlist/1 leitet sauber auf den kurzen Code weiter; /playlist/{code} rendert Player + Sidebar
        legacy_redir = guest.get("/playlist/1")
        self.assertEqual(legacy_redir.status_code, 302)
        self.assertEqual(legacy_redir.headers["location"], f"/SALVideos/playlist/{pl_code}")

        watch_page = guest.get(f"/playlist/{pl_code}")
        self.assertEqual(watch_page.status_code, 200)
        self.assertIn('watch-layout has-playlist', watch_page.text)
        self.assertIn('id="watch-playlist"', watch_page.text)
        self.assertIn(f'data-playlist-code="{pl_code}"', watch_page.text)
        self.assertIn("Beste Auftritte", watch_page.text)
        self.assertIn("Empathic Leon · 1/2", watch_page.text)
        self.assertIn('id="pl-toggle-loop"', watch_page.text)
        self.assertIn('id="pl-toggle-shuffle"', watch_page.text)
        self.assertNotIn("Geheimclip", watch_page.text)

        # 4. Nahtloses Umschalten per JSON-API über den kurzen Code ohne Seiten-Reload
        api_res = guest.get(f"/api/playlists/{pl_code}/video/{self.vid1}")
        self.assertEqual(api_res.status_code, 200)
        payload = api_res.json()
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["playlist_code"], pl_code)
        self.assertEqual(payload["title"], "Allgemeines Video Eins")
        self.assertEqual(payload["index"], 2)
        self.assertEqual(payload["total"], 2)
        # Privates Video darf über die Playlist-API nicht abrufbar sein
        self.assertEqual(guest.get(f"/api/playlists/{pl_code}/video/{priv_id}").status_code, 404)


if __name__ == "__main__":
    unittest.main()
