import os
import unittest

os.environ["DATABASE_URL"] = "sqlite://"

import main
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool


class AdminUiAjaxTests(unittest.TestCase):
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
                username="ui-admin",
                password_hash=main.hash_pw("AdminPass!1234"),
                role="admin",
                allowed_views="home,news,artists,cloud",
            )
            db.add(self.admin)
            db.commit()
            self.admin_id = self.admin.id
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
        self.ajax_headers = {
            "X-Requested-With": "XMLHttpRequest",
            "Accept": "application/json",
            "Origin": "http://testserver",
        }

    def tearDown(self):
        main.SessionLocal = self.orig_session_local
        main.app.dependency_overrides.clear()

    def test_admin_ajax_script_and_users_table_ui(self):
        js = self.client.get("/admin/admin-ajax.js")
        self.assertEqual(js.status_code, 200)
        self.assertIn("data-admin-ajax", js.text)

        page = self.client.get("/?tab=admin&sec=users")
        self.assertEqual(page.status_code, 200)
        self.assertIn('id="users-tbody"', page.text)
        self.assertIn('id="dlg-create-user"', page.text)
        self.assertIn('data-dialog-open="dlg-create-user"', page.text)
        self.assertIn('/admin/admin-ajax.js', page.text)

    def test_user_crud_via_ajax(self):
        # 1. Erstellen über Popup-Endpunkt per AJAX
        created = self.client.post(
            "/admin/add_user",
            data={
                "username": "eva.test",
                "password": "StartPassword!99",
                "role": "edit",
                "views_list": ["home", "cloud"],
            },
            headers=self.ajax_headers,
        )
        self.assertEqual(created.status_code, 200)
        payload = created.json()
        self.assertTrue(payload["ok"])
        uid = payload["user_id"]

        # Doppelter Benutzername liefert sauberen 409 JSON-Fehler
        dup = self.client.post(
            "/admin/add_user",
            data={"username": "eva.test", "password": "AnotherPassword!99", "role": "edit"},
            headers=self.ajax_headers,
        )
        self.assertEqual(dup.status_code, 409)

        # 2. Inline-Bearbeitung per AJAX
        updated = self.client.post(
            "/admin/update_user",
            data={
                "user_id": str(uid),
                "username": "eva.neu",
                "role": "view",
                "views_list": ["cloud"],
                "new_password": "",
            },
            headers=self.ajax_headers,
        )
        self.assertEqual(updated.status_code, 200)
        self.assertTrue(updated.json()["ok"])

        with self.Session() as db:
            u = db.get(main.User, uid)
            self.assertEqual(u.username, "eva.neu")
            self.assertEqual(u.role, "view")
            self.assertEqual(u.allowed_views, "cloud")

        # 3. Löschen per AJAX
        deleted = self.client.post(
            "/admin/delete_user",
            data={"user_id": str(uid)},
            headers=self.ajax_headers,
        )
        self.assertEqual(deleted.status_code, 200)
        self.assertTrue(deleted.json()["ok"])

        # Admin-Konto bleibt gegen Löschen geschützt
        del_admin = self.client.post(
            "/admin/delete_user",
            data={"user_id": str(self.admin_id)},
            headers=self.ajax_headers,
        )
        self.assertEqual(del_admin.status_code, 409)

    def test_groups_table_and_ajax_crud(self):
        page = self.client.get("/admin/groups")
        self.assertEqual(page.status_code, 200)
        self.assertIn('id="groups-tbody"', page.text)
        self.assertIn('id="dlg-create-group"', page.text)

        created = self.client.post(
            "/admin/groups/save",
            data={"group_id": "0", "name": "Redaktion", "members": [str(self.admin_id)]},
            headers=self.ajax_headers,
        )
        self.assertEqual(created.status_code, 200)
        gid = created.json()["group_id"]

        renamed = self.client.post(
            "/admin/groups/save",
            data={"group_id": str(gid), "name": "Medien-Team", "members": [str(self.admin_id)]},
            headers=self.ajax_headers,
        )
        self.assertEqual(renamed.status_code, 200)

        deleted = self.client.post(
            "/admin/groups/delete",
            data={"group_id": str(gid)},
            headers=self.ajax_headers,
        )
        self.assertEqual(deleted.status_code, 200)

    def test_plugins_ui_has_modal_and_ajax_toggle(self):
        page = self.client.get("/?tab=admin&sec=plugins")
        self.assertEqual(page.status_code, 200)
        self.assertIn('id="modules-tbody"', page.text)
        self.assertIn('id="dlg-upload-plugin"', page.text)

        toggled = self.client.post(
            "/admin/plugins/toggle",
            data={"plugin_id": "service_notes", "enable": "false"},
            headers=self.ajax_headers,
        )
        self.assertEqual(toggled.status_code, 200)
        self.assertTrue(toggled.json()["ok"])
        self.assertFalse(toggled.json()["enabled"])


if __name__ == "__main__":
    unittest.main()
