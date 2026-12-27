import os
import unittest
from types import SimpleNamespace

os.environ["DATABASE_URL"] = "sqlite://"

import main


class DesktopLoginRedirectTests(unittest.TestCase):
    def test_admin_can_return_only_to_the_client_landing_page(self):
        admin = SimpleNamespace(role="admin")
        target = main.DESKTOP_ADMIN_RETURN_TO
        self.assertEqual(main.login_redirect_path(admin, target), target)
        self.assertEqual(main.login_redirect_path(admin, "https://example.com"), "/")
        self.assertEqual(main.login_redirect_path(admin, "/?tab=admin&sec=servers"), "/")

    def test_login_form_preserves_only_the_client_landing_path(self):
        from sqlalchemy import create_engine
        from sqlalchemy.orm import sessionmaker

        engine = create_engine("sqlite:///:memory:")
        main.Base.metadata.create_all(engine)
        db = sessionmaker(bind=engine)()
        request = SimpleNamespace(cookies={})
        try:
            page = main.index(
                request=request,
                return_to=main.DESKTOP_ADMIN_RETURN_TO,
                db=db,
            )
            self.assertIn(
                f'value="{main.DESKTOP_ADMIN_RETURN_TO}"',
                page,
            )
            untrusted_page = main.index(
                request=request,
                return_to="https://example.com",
                db=db,
            )
            self.assertIn('name="return_to" value=""', untrusted_page)
        finally:
            db.close()
            engine.dispose()

    def test_non_admin_does_not_inherit_the_admin_redirect(self):
        employee = SimpleNamespace(role="edit")
        self.assertEqual(
            main.login_redirect_path(employee, main.DESKTOP_ADMIN_RETURN_TO),
            "/",
        )

    def test_desktop_session_api_requires_login_and_reports_role(self):
        from sqlalchemy import create_engine
        from sqlalchemy.orm import sessionmaker

        engine = create_engine("sqlite:///:memory:")
        main.Base.metadata.create_all(engine)
        db = sessionmaker(bind=engine)()
        try:
            unauthorized = main.desktop_session(SimpleNamespace(cookies={}), db)
            self.assertEqual(unauthorized.status_code, 401)

            admin = main.User(username="admin", password_hash="test-hash", role="admin")
            db.add(admin)
            db.commit()
            token = main.create_session_token(admin)
            response = main.desktop_session(
                SimpleNamespace(cookies={"ret_user": token}),
                db,
            )
            self.assertEqual(response.status_code, 200)
            self.assertEqual(
                response.body,
                b'{"role":"admin","username":"admin","display_name":"admin","profile_image":""}',
            )
        finally:
            db.close()
            engine.dispose()


if __name__ == "__main__":
    unittest.main()
