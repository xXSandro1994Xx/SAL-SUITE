import os
import sys
import unittest
from pathlib import Path

os.environ["DATABASE_URL"] = "sqlite://"
os.environ["SECRET_KEY"] = "test-only-social-modules"
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import app as core


class SocialModuleManagerTests(unittest.TestCase):
    def setUp(self):
        core.app.config.update(TESTING=True)
        self.ctx = core.app.app_context()
        self.ctx.push()
        core.db.drop_all()
        core.db.create_all()
        self.admin = core.User(
            username="sadmin",
            nickname="sadmin",
            display_name="Social Admin",
            password_hash="x",
            is_admin=True,
        )
        core.db.session.add(self.admin)
        core.db.session.commit()
        self.client = core.app.test_client()
        with self.client.session_transaction() as st:
            st["user_id"] = self.admin.id

    def tearDown(self):
        core.db.session.remove()
        self.ctx.pop()

    def test_core_module_cannot_be_disabled(self):
        resp = self.client.post(
            "/api/admin/modules/toggle",
            data={"module_id": "core_social", "enable": "false"},
        )
        self.assertEqual(resp.status_code, 400)

    def test_disable_and_reenable_forum_and_live(self):
        self.assertEqual(self.client.get("/forum").status_code, 200)

        off = self.client.post(
            "/api/admin/modules/toggle",
            data={"module_id": "forum", "enable": "false"},
        )
        self.assertEqual(off.status_code, 200)
        self.assertFalse(off.get_json()["enabled"])

        # Forum blockiert mit 503
        blocked = self.client.get("/forum")
        self.assertEqual(blocked.status_code, 503)
        self.assertIn("deaktiviert", blocked.get_data(as_text=True))

        # Admin-Modulseite bleibt erreichbar
        admin_page = self.client.get("/admin/modules")
        self.assertEqual(admin_page.status_code, 200)
        self.assertIn("Module &amp; Plugins (SAL Social)", admin_page.get_data(as_text=True))

        # Wieder aktivieren -> wieder 200
        on = self.client.post(
            "/api/admin/modules/toggle",
            data={"module_id": "forum", "enable": "true"},
        )
        self.assertEqual(on.status_code, 200)
        self.assertEqual(self.client.get("/forum").status_code, 200)

    def test_admin_modules_api_summary(self):
        resp = self.client.get("/api/admin/modules")
        self.assertEqual(resp.status_code, 200)
        ids = {m["id"] for m in resp.get_json()["modules"]}
        self.assertTrue({"core_social", "entdecken", "feed", "chat", "forum", "groups", "live", "pages"}.issubset(ids))


if __name__ == "__main__":
    unittest.main()
