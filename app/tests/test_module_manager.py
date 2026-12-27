import os
import unittest

os.environ["DATABASE_URL"] = "sqlite://"

import main
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from modules.plugin_manager import (
    SYSTEM_MODULES,
    get_disabled_plugins,
    is_module_enabled,
    set_plugin_enabled,
)


class SuiteModuleManagerTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine(
            "sqlite://",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
        )
        main.Base.metadata.create_all(self.engine)
        self.Session = sessionmaker(bind=self.engine)
        with self.Session() as db:
            self.admin = main.User(
                username="mod-admin",
                password_hash="x",
                role="admin",
                allowed_views="home,news,artists,cloud,tasks",
            )
            db.add(self.admin)
            db.commit()
            self.admin_token = main.create_session_token(self.admin)

        def get_test_db():
            db = self.Session()
            try:
                yield db
            finally:
                db.close()

        self.orig_session_local = main.SessionLocal
        main.SessionLocal = self.Session
        main.app.dependency_overrides[main.get_db] = get_test_db
        self.client = TestClient(main.app)
        self.client.cookies.set("ret_user", self.admin_token)

    def tearDown(self):
        main.SessionLocal = self.orig_session_local
        main.app.dependency_overrides.clear()

    def test_core_modules_cannot_be_disabled(self):
        with self.Session() as db:
            self.assertIn("core_auth", SYSTEM_MODULES)
            self.assertFalse(set_plugin_enabled(db, main.Setting, "core_auth", False))
            self.assertTrue(is_module_enabled(db, main.Setting, "core_auth"))

        resp = self.client.post(
            "/api/admin/modules/toggle",
            data={"module_id": "core_auth", "enable": "false"},
        )
        self.assertEqual(resp.status_code, 400)

    def test_disable_and_reenable_module_blocks_route_and_hides_ui(self):
        # Aktiv: Notizen und Passwörter sind erreichbar
        r_active = self.client.get("/agency/notes")
        self.assertEqual(r_active.status_code, 200)

        # Über API deaktivieren
        r_off = self.client.post(
            "/api/admin/modules/toggle",
            data={"module_id": "service_notes", "enable": "false"},
        )
        self.assertEqual(r_off.status_code, 200)
        self.assertFalse(r_off.json()["enabled"])

        # Route wird vom Guard mit 503 gesperrt
        r_blocked = self.client.get("/agency/notes")
        self.assertEqual(r_blocked.status_code, 503)
        self.assertIn("deaktiviert", r_blocked.text)

        # JSON-API liefert 503 JSON für deaktiviertes Modul (z.B. service_bookmarks)
        self.client.post(
            "/api/admin/modules/toggle",
            data={"module_id": "service_bookmarks", "enable": "false"},
        )
        r_api_blocked = self.client.get("/agency/api/extension/bookmarks")
        self.assertEqual(r_api_blocked.status_code, 503)
        self.assertEqual(r_api_blocked.json()["module_id"], "service_bookmarks")

        # Admin-Plugin-Verwaltung bleibt erreichbar und listet Status
        r_admin = self.client.get("/?tab=admin&sec=plugins")
        self.assertEqual(r_admin.status_code, 200)
        self.assertIn("Modul- &amp; Plugin-Verwaltung", r_admin.text)
        self.assertNotIn("/agency/notes", r_admin.text.split("Meine Dienste")[-1].split("</nav>")[0])

        # Wieder aktivieren -> sofort wieder erreichbar
        r_on = self.client.post(
            "/api/admin/modules/toggle",
            data={"module_id": "service_notes", "enable": "true"},
        )
        self.assertEqual(r_on.status_code, 200)
        self.assertEqual(self.client.get("/agency/notes").status_code, 200)

    def test_module_summary_api_lists_modules_and_plugins(self):
        resp = self.client.get("/api/admin/modules")
        self.assertEqual(resp.status_code, 200)
        payload = resp.json()
        self.assertTrue(payload["ok"])
        module_ids = {m["id"] for m in payload["modules"]}
        self.assertTrue({"core_auth", "agency_artists", "portal_mail", "service_passwords", "cloud", "store"}.issubset(module_ids))


if __name__ == "__main__":
    unittest.main()
