import os
import re
import tempfile
import unittest
from pathlib import Path

TEMP = tempfile.TemporaryDirectory()
ROOT = Path(TEMP.name)
DATABASE = ROOT / "music_modules_test.db"

os.environ.update(
    DATABASE_URL="sqlite:///" + DATABASE.as_posix(),
    AUDIO_DIR=str(ROOT / "audio"),
    ARTIST_IMAGE_DIR=str(ROOT / "artist-images"),
    SESSION_SECRET="music-module-test-secret-with-at-least-thirty-two-chars",
    SAL_ADMIN_USERNAME="admin",
    SAL_ADMIN_PASSWORD="test-admin-password-123",
    COOKIE_SECURE="false",
)

from fastapi.testclient import TestClient
from app.main import app


class MusicModuleManagerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.client_cm = TestClient(app)
        cls.client = cls.client_cm.__enter__()
        login_page = cls.client.get("/login").text
        token = re.search(r'name="csrf_token" value="([^"]+)"', login_page).group(1)
        resp = cls.client.post(
            "/login",
            data={
                "csrf_token": token,
                "username": "admin",
                "password": "test-admin-password-123",
            },
            follow_redirects=False,
        )
        assert resp.status_code == 303
        cls.csrf = token

    @classmethod
    def tearDownClass(cls):
        cls.client_cm.__exit__(None, None, None)
        from app.db import engine
        engine.dispose()

    def _fresh_csrf(self):
        page_html = self.client.get("/cp/admin/modules").text
        return re.search(r'name="csrf_token" value="([^"]+)"', page_html).group(1)

    def test_core_module_cannot_be_disabled(self):
        csrf = self._fresh_csrf()
        resp = self.client.post(
            "/api/admin/modules/toggle",
            data={"csrf_token": csrf, "module_id": "core_music", "enable": "false"},
        )
        self.assertEqual(resp.status_code, 400)

    def test_disable_and_reenable_playlists_and_downloads(self):
        csrf = self._fresh_csrf()
        self.assertEqual(self.client.get("/playlists").status_code, 200)
        self.assertEqual(self.client.get("/downloads").status_code, 200)

        off = self.client.post(
            "/api/admin/modules/toggle",
            data={"csrf_token": csrf, "module_id": "playlists", "enable": "false"},
        )
        self.assertEqual(off.status_code, 200)
        self.assertFalse(off.json()["enabled"])

        # HTML- und JSON-Routen werden mit 503 blockiert
        self.assertEqual(self.client.get("/playlists").status_code, 503)
        api_blocked = self.client.get("/api/playlists")
        self.assertEqual(api_blocked.status_code, 503)
        self.assertEqual(api_blocked.json()["module_id"], "playlists")

        # Wieder aktivieren -> wieder 200
        on = self.client.post(
            "/api/admin/modules/toggle",
            data={"csrf_token": csrf, "module_id": "playlists", "enable": "true"},
        )
        self.assertEqual(on.status_code, 200)
        self.assertEqual(self.client.get("/playlists").status_code, 200)

    def test_admin_modules_api_summary(self):
        admin_html = self.client.get("/admin").text
        self.assertIn('href="#module"', admin_html)
        self.assertIn('data-cp-panel="module"', admin_html)
        resp = self.client.get("/api/admin/modules")
        self.assertEqual(resp.status_code, 200)
        ids = {m["id"] for m in resp.json()["modules"]}
        self.assertTrue({"core_music", "playlists", "downloads", "labels", "moderation", "agency_api"}.issubset(ids))


if __name__ == "__main__":
    unittest.main()
