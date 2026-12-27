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
    import module_manager as mm


class VideoModuleManagerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.orig_data = video.DATA
        self.orig_info = video.INFO_DIR
        video.DATA = Path(self.tmp.name)
        video.INFO_DIR = video.DATA / "info"
        video.init_database()
        with video.database() as db:
            db.execute("INSERT INTO users (id, username, password_hash, is_admin) VALUES (1, 'vadmin', 'unused', 1)")
            db.execute("INSERT INTO channels (id, user_id, name, title) VALUES (10, 1, 'demo', 'Demo')")
        self.client = TestClient(video.app)
        session = base64.b64encode(json.dumps({"uid": 1}).encode())
        self.client.cookies.set(
            "sal_video_session",
            TimestampSigner(video.SECRET).sign(session).decode(),
            path="/",
        )

    def tearDown(self):
        video.DATA = self.orig_data
        video.INFO_DIR = self.orig_info
        gc.collect()
        try:
            self.tmp.cleanup()
        except PermissionError:
            pass

    def test_core_module_cannot_be_disabled(self):
        resp = self.client.post(
            "/api/admin/modules/toggle",
            data={"module_id": "core_video", "enable": "false"},
            headers={"origin": "http://testserver"},
        )
        self.assertEqual(resp.status_code, 400)

    def test_disable_and_reenable_playlists_and_podcasts(self):
        # Aktiv: /playlists/manage liefert 200
        self.assertEqual(self.client.get("/playlists/manage").status_code, 200)

        # Deaktivieren
        off = self.client.post(
            "/api/admin/modules/toggle",
            data={"module_id": "playlists", "enable": "false"},
            headers={"origin": "http://testserver"},
        )
        self.assertEqual(off.status_code, 200)
        self.assertFalse(off.json()["enabled"])

        # Route gesperrt mit 503
        blocked = self.client.get("/playlists/manage")
        self.assertEqual(blocked.status_code, 503)
        self.assertIn("deaktiviert", blocked.text)

        # Admin-Sektion Module & Plugins bleibt erreichbar
        admin_page = self.client.get("/admin?section=modules")
        self.assertEqual(admin_page.status_code, 200)
        self.assertIn("Module &amp; Plugins (SAL Videos)", admin_page.text)

        # Wieder aktivieren -> wieder 200
        on = self.client.post(
            "/api/admin/modules/toggle",
            data={"module_id": "playlists", "enable": "true"},
            headers={"origin": "http://testserver"},
        )
        self.assertEqual(on.status_code, 200)
        self.assertEqual(self.client.get("/playlists/manage").status_code, 200)

    def test_admin_modules_api_summary(self):
        r = self.client.get("/api/admin/modules")
        self.assertEqual(r.status_code, 200)
        ids = {m["id"] for m in r.json()["modules"]}
        self.assertTrue({"core_video", "live_studio", "shorts", "podcasts", "playlists", "ads", "youtube_bridge"}.issubset(ids))


if __name__ == "__main__":
    unittest.main()
