import asyncio
from contextlib import closing
import io
import json
import os
import tempfile
import unittest
from datetime import datetime, timedelta
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit
from urllib.error import HTTPError, URLError
from unittest.mock import MagicMock, patch

os.environ["DATABASE_URL"] = "sqlite://"

import main
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker
from starlette.datastructures import FormData, UploadFile


class FormRequest:
    def __init__(self, cookies, fields=()):
        self.cookies = cookies
        self.headers = {}
        self.fields = FormData(fields)

    async def form(self):
        return self.fields


class ReturnDraftTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite:///:memory:")
        main.Base.metadata.create_all(self.engine)
        self.db = sessionmaker(bind=self.engine)()
        self.user = main.User(username="technician", password_hash="hash", role="edit", department="Technik01", allowed_views="work,invoices", allowed_groups="Technik01")
        self.db.add(self.user)
        self.db.add(main.Shop(name=main.DEFAULT_SHOP_NAME, support_channel="Technik01"))
        self.db.commit()
        self.cookies = {"ret_user": main.create_session_token(self.user)}

    def tearDown(self):
        self.db.close()
        self.engine.dispose()

    def create_draft(self, invoice="RE-1"):
        response = asyncio.run(main.create_return_draft(FormRequest(self.cookies, [
            ("invoice_no", invoice), ("shop", main.DEFAULT_SHOP_NAME),
        ]), self.db))
        return json.loads(response.body)["id"]

    def test_platform_content_authorization_origin_and_service_failures(self):
        from fastapi.testclient import TestClient
        from sqlalchemy.pool import StaticPool

        engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        main.Base.metadata.create_all(engine)
        factory = sessionmaker(bind=engine)
        with factory() as db:
            user = main.User(username="platform-editor", password_hash="hash", role="edit", department="",
                             allowed_views="", allowed_groups="")
            db.add(user)
            db.flush()
            user_id = user.id
            cookie = main.create_session_token(user)
            db.execute(text("INSERT INTO agency_artists (id,name,contact,notes) VALUES (7,'Artist','',''),(8,'Other','','')"))
            db.execute(text("INSERT INTO agency_artist_managers (artist_id,user_id) VALUES (7,:uid)"), {"uid": user_id})
            db.execute(text("INSERT INTO agency_music_artist_sync (artist_id,music_artist_id,status,last_error) VALUES (7,55,'synced','')"))
            db.commit()

        def db_override():
            with factory() as db:
                yield db

        opener = MagicMock()
        requests = []
        def remote(request, timeout):
            requests.append(request)
            if "sal-videos" in request.full_url:
                return io.BytesIO(b'{"channel_id":10,"name":"Video","videos":[]}')
            return io.BytesIO(b'{"artist_id":55,"name":"Music","albums":[],"tracks":[]}')
        opener.open.side_effect = remote
        env = {"SAL_MUSIC_API_URL": "http://sal-music:8000", "SAL_MUSIC_API_KEY": "music-key",
               "SAL_MUSIC_SOURCE_ID": "agency", "SAL_VIDEO_SSO_SECRET": "video-key"}
        main.app.dependency_overrides[main.get_db] = db_override
        try:
            with patch.object(main, "AGENCY_MODE", True), patch.dict(os.environ, env), \
                 patch("modules.agency.build_opener", return_value=opener), \
                 closing(TestClient(main.app, base_url="https://testserver", follow_redirects=False)) as client:
                client.cookies.set("ret_user", cookie)
                music = "/agency/artists/7/platform-content/music"
                video = "/agency/artists/7/platform-content/video"
                self.assertEqual(client.get(music).json()["artist_id"], 55)
                self.assertEqual(client.get(video).json()["channel_id"], 10)
                claims = main.jwt.decode(requests[-1].get_header("Authorization").removeprefix("Bearer "),
                                         "video-key", algorithms=["HS256"], issuer="sal-agency",
                                         audience="sal-videos-artist-content")
                self.assertEqual((claims["artist_id"], claims["sub"]), (7, str(user_id)))
                self.assertEqual(client.get("/agency/artists/8/platform-content/video").status_code, 403)
                self.assertEqual(client.post("/agency/artists/8/platform-content/video/" + "a" * 32,
                                             json={"channel_id": 10, "title": "Title", "description": "", "visibility": "private"},
                                             headers={"origin": "https://testserver"}).status_code, 403)
                self.assertIn('data-platform-content="music"', client.get("/agency/artists/7/releases").text)
                page = client.get("/agency/artists/7/videos")
                self.assertIn('data-platform-content="video"', page.text)
                self.assertIn('/agency/artists/7/website/seiten/videos', page.text)
                edit = {"artist_id": 55, "title": "Title"}
                self.assertEqual(client.post(music + "/albums/1", json=edit,
                                             headers={"origin": "https://evil.test"}).status_code, 403)
                self.assertEqual(client.post(music + "/albums/1", json=edit).status_code, 403)
                self.assertEqual(client.post(music + "/albums/1", json={**edit, "artist_id": 56},
                                             headers={"origin": "https://testserver"}).status_code, 409)
                self.assertEqual(client.post(music + "/albums/1", json=edit,
                                             headers={"origin": "https://testserver"}).status_code, 200)
                self.assertEqual(client.post(video + "/" + "a" * 32,
                                             json={"channel_id": 10, "title": "Title", "description": "", "visibility": "private"},
                                             headers={"origin": "https://testserver"}).status_code, 200)
                opener.open.side_effect = URLError("unavailable")
                self.assertEqual(client.get(music).status_code, 503)
                self.assertEqual(client.get(video).status_code, 503)
                with factory() as db:
                    db.execute(text("DELETE FROM agency_music_artist_sync WHERE artist_id=7"))
                    db.commit()
                self.assertEqual(client.get(music).status_code, 409)
                client.cookies.clear()
                self.assertNotEqual(client.get(video).status_code, 200)
        finally:
            main.app.dependency_overrides.pop(main.get_db, None)
            engine.dispose()

    def test_agency_profile_menu_keeps_backend_account_context(self):
        with patch.object(main, "AGENCY_MODE", True):
            page = main.index(request=FormRequest(self.cookies), tab="profile", db=self.db)
        self.assertIn('data-profile-switch', page)
        self.assertIn('data-music-base="/SALMUSIC/"', page)
        self.assertIn('data-stay-on-page="true"', page)
        self.assertIn('/SALMUSIC/static/profile-switch.js?v=6', page)
        self.assertIn('/logout', page)
        self.assertEqual(main.validate_session_token(self.cookies["ret_user"], self.db).id, self.user.id)
        with patch.object(main, "AGENCY_MODE", False):
            page = main.index(request=FormRequest(self.cookies), tab="profile", db=self.db)
        self.assertNotIn('data-profile-switch', page)

    def test_music_sso_callback_can_use_music_public_origin(self):
        state = "a" * 43
        environment = {
            "SAL_MUSIC_SSO_SECRET": "test-sso-key",
            "SAL_PUBLIC_URL": "https://suite.example.test",
            "SAL_MUSIC_PUBLIC_URL": "https://music.example.test",
        }
        with patch.dict(os.environ, environment):
            response = main.music_sso_authorize(FormRequest(self.cookies), state, self.db)
            self.assertEqual(response.status_code, 303)
            callback = urlsplit(response.headers["location"])
            self.assertEqual((callback.scheme, callback.netloc, callback.path),
                             ("https", "music.example.test", "/SALMUSIC/sso/callback"))
            claims = main.jwt.decode(parse_qs(callback.query)["token"][0], environment["SAL_MUSIC_SSO_SECRET"],
                                     algorithms=["HS256"], issuer="sal-agency", audience="sal-music-sso")
            self.assertEqual(claims["state"], state)
            os.environ["SAL_MUSIC_PUBLIC_URL"] = ""
            fallback = main.music_sso_authorize(FormRequest(self.cookies), state, self.db)
            self.assertEqual(urlsplit(fallback.headers["location"]).netloc, "suite.example.test")
            os.environ["SAL_MUSIC_PUBLIC_URL"] = "https://evil.example.test@trusted.example.test"
            with self.assertRaises(main.HTTPException):
                main.music_sso_authorize(FormRequest(self.cookies), state, self.db)

    def test_domain_alias_settings_and_routing(self):
        request = SimpleNamespace(headers={}, url=SimpleNamespace(hostname='suite.example.test'))
        self.user.role = 'admin'
        with patch.object(main, 'AGENCY_MODE', True), patch.object(main, 'get_current_user', return_value=self.user), \
             patch.dict(os.environ, {'SAL_PUBLIC_URL': 'https://suite.example.test', 'SAL_MUSIC_PUBLIC_URL': ''}):
            main.save_platform_domains(request, 'social.example.test\ncommunity.example.test',
                                       'music.example.test', 'video.example.test', self.db)
            self.assertEqual(main.platform_aliases(self.db)['community.example.test'], 'social')
            main.save_platform_domains(request, 'social.example.test', 'music-alias.example.test', 'video.example.test', self.db, music_primary='music.example.test')
            self.assertEqual(main.platform_primary_domains(self.db), {'music': 'music.example.test'})
            self.assertEqual(main.platform_aliases(self.db)['music.example.test'], 'music')
            self.assertEqual(json.loads(main.public_platform_domains(self.db).body), {'music': 'https://music.example.test/'})
            main.save_platform_domains(request, 'social.example.test\ncommunity.example.test', 'music.example.test', 'video.example.test', self.db)
            for domain, service in [('music.example.test', 'music'), ('video.example.test', 'video'),
                                    ('community.example.test', 'social'), ('other.example.test', 'suite')]:
                result = main.platform_domain_route(SimpleNamespace(headers={'x-original-host': domain}), self.db)
                self.assertEqual(result.headers['x-platform-service'], service)
                dispatch = main.platform_domain_route(SimpleNamespace(headers={'x-original-host': domain}), self.db, True)
                self.assertEqual(dispatch.status_code, {'music': 401, 'video': 403}.get(service, 204))
            for social, music in [('same.example.test', 'same.example.test'), ('https://evil.example.test/', ''),
                                  ('suite.example.test', '')]:
                with self.assertRaises(main.HTTPException):
                    main.save_platform_domains(request, social, music, '', self.db)
            self.db.execute(main.Base.metadata.tables['agency_front_pages'].insert().values(
                name='Front', slug='front', alias_domain='front.example.test'))
            self.db.commit()
            with self.assertRaises(main.HTTPException):
                main.save_platform_domains(request, 'front.example.test', '', '', self.db)
            self.assertEqual(main.platform_aliases(self.db)['community.example.test'], 'social')
            self.user.role = 'edit'
            with self.assertRaises(main.HTTPException) as error:
                main.save_platform_domains(request, '', '', '', self.db)
            self.assertEqual(error.exception.status_code, 403)

    def test_alias_sso_returns_only_to_matching_configured_domain(self):
        self.db.add(main.Setting(key='platform_domain_aliases', value=json.dumps({
            'video.example.test': 'video', 'music.example.test': 'music', 'social.example.test': 'social',
        })))
        self.db.commit()
        state = 'a' * 43
        environment = {'SAL_MUSIC_SSO_SECRET': 'music-key', 'SAL_VIDEO_SSO_SECRET': 'video-key',
                       'SAL_PUBLIC_URL': 'https://suite.example.test', 'SAL_MUSIC_PUBLIC_URL': ''}
        with patch.dict(os.environ, environment):
            for service, endpoint, path in [('video', main.video_sso_authorize, '/sso/callback'),
                                             ('music', main.music_sso_authorize, '/sso/callback'),
                                             ('social', main.social_sso_authorize, '/suite/callback')]:
                response = endpoint(FormRequest(self.cookies), state, self.db, alias=service + '.example.test')
                url = urlsplit(response.headers['location'])
                self.assertEqual((url.scheme, url.netloc, url.path), ('https', service + '.example.test', path))
                with self.assertRaises(main.HTTPException):
                    endpoint(FormRequest(self.cookies), state, self.db, alias='evil.example.test')
                with self.assertRaises(main.HTTPException):
                    endpoint(FormRequest(self.cookies), state, self.db, alias='music.example.test' if service != 'music' else 'video.example.test')
                anonymous = endpoint(FormRequest({}), state, self.db, alias=service + '.example.test')
                return_path = parse_qs(urlsplit(anonymous.headers['location']).query)['return_to'][0]
                self.assertTrue(main.valid_sso_return_path(return_path))
                self.assertIn('alias=' + service + '.example.test', return_path)
                if service in ('music', 'video'):
                    silent = endpoint(FormRequest({}), state, self.db, alias=service + '.example.test', silent=1)
                    self.assertEqual(silent.headers['location'], 'https://' + service + '.example.test/login?sso_unavailable=1')
                    with self.assertRaises(main.HTTPException):
                        endpoint(FormRequest({}), state, self.db, alias='evil.example.test', silent=1)
                with patch.object(main, 'AGENCY_MODE', True):
                    login_page = main.index(request=FormRequest({}), return_to=return_path, db=self.db).body.decode()
                    self.assertIn(return_path.replace('&', '&amp;'), login_page)
                    self.assertEqual(main.login_redirect_path(self.user, return_path), return_path)
            self.assertFalse(main.valid_sso_return_path('/agency/music-login?state=' + state + '&alias=evil.example.test@trusted.example.test'))

    def test_artist_platform_options_and_unlink_use_platform_apis(self):
        routes = {route.path: route.endpoint for route in main.app.routes if hasattr(route, "endpoint")}
        options = routes["/agency/artists/{artist_id}/platform-links/video/admin-options"]
        unlink = routes["/agency/artists/{artist_id}/platform-links/music/disconnect"]
        self.db.execute(text("INSERT INTO agency_artists (id,name,contact,notes) VALUES (7,'Artist','','')"))
        self.db.execute(text("INSERT INTO agency_music_artist_sync (artist_id,music_artist_id,status,last_error) VALUES (7,55,'synced','')"))
        self.db.commit()
        opener = MagicMock()
        opener.open.return_value.__enter__.return_value = io.BytesIO(json.dumps({
            "channels": [{"id": 9, "name": "other", "title": "Other", "artist_id": 7}],
        }).encode())
        env = {"SECRET_SALT": "test-key", "SAL_VIDEO_SSO_SECRET": "video-key",
               "SAL_MUSIC_API_URL": "http://music", "SAL_MUSIC_API_KEY": "music-key", "SAL_MUSIC_SOURCE_ID": "agency"}
        with patch.dict(os.environ, env), patch("modules.agency.build_opener", return_value=opener):
            result = json.loads(options(7, self.db, self.user).body)
            self.assertEqual(result["channels"][0]["id"], 9)
            opener.open.return_value.__enter__.return_value = io.BytesIO(b'{"ok":true}')
            unlink(7, self.db, self.user)
            request = opener.open.call_args.args[0]
            self.assertEqual(request.method, "DELETE")
            self.assertTrue(request.full_url.endswith("/api/agency/v1/agency/artists/7/link"))
        self.assertIsNone(self.db.execute(text("SELECT artist_id FROM agency_music_artist_sync WHERE artist_id=7")).first())

    def test_artist_channel_page_contains_profile_selection_table(self):
        route = next(route for route in main.app.routes
                     if route.path == "/agency/artists/{artist_id}/channels" and "GET" in route.methods)
        self.db.execute(text("INSERT INTO agency_artists (id,name,contact,notes) VALUES (7,'Artist','','')"))
        self.db.commit()
        self.user.role = "admin"
        page = route.endpoint(7, "", self.db, self.user).body.decode()
        self.assertIn('data-platform-row="video"', page)
        self.assertIn('data-platform-row="music"', page)
        self.assertIn('data-platform-row="social"', page)
        self.assertIn("video/admin-options", page)
        self.assertIn("Keine Verknüpfung", page)
        self.assertIn('href="/SALMUSIC/admin#artist-list"', page)
        self.assertIn("Die Auswahl von SAL Videos hier ändert diese Zuordnung nicht.", page)

    def test_artist_social_options_and_link_use_internal_api(self):
        routes = {route.path: route.endpoint for route in main.app.routes if hasattr(route, "endpoint")}
        options = routes["/agency/artists/{artist_id}/platform-links/social/options"]
        link = routes["/agency/artists/{artist_id}/platform-links/social"]
        self.db.execute(text("INSERT INTO agency_artists (id,name,contact,notes) VALUES (7,'Artist','','')"))
        self.db.execute(text("INSERT INTO agency_music_artist_sync (artist_id,music_artist_id,status,last_error) VALUES (7,55,'synced','')"))
        self.db.commit()
        opener = MagicMock()
        opener.open.return_value.__enter__.return_value = io.BytesIO(b'{"pages":[{"id":12,"music_artist_id":55}]}')
        with patch.dict(os.environ, {'SECRET_SALT': 'test-social-secret'}), \
             patch('modules.agency.build_opener', return_value=opener):
            payload = json.loads(options(7, self.db, self.user).body)
            self.assertEqual(payload['music_artist_id'], 55)
            self.assertEqual(payload['pages'][0]['id'], 12)
            token = opener.open.call_args.args[0].get_header('Authorization').removeprefix('Bearer ')
            claims = main.jwt.decode(token, 'test-social-secret', algorithms=['HS256'],
                                     issuer='sal-agency', audience='sal-social-admin')
            self.assertIs(claims['fanpage_admin'], True)
            opener.open.return_value.__enter__.return_value = io.BytesIO(b'{"ok":true}')
            link(7, 13, 12, self.db, self.user)
            request = opener.open.call_args.args[0]
            self.assertEqual(parse_qs(request.data.decode()), {'music_artist_id': ['55'], 'page_id': ['13'],
                                                              'previous_page_id': ['12']})
            opener.open.side_effect = URLError('offline')
            with self.assertRaises(main.HTTPException) as error:
                link(7, 0, 13, self.db, self.user)
            self.assertEqual(error.exception.status_code, 503)

    def test_platform_link_failures_preserve_state_and_report_conflict(self):
        routes = {route.path: route.endpoint for route in main.app.routes if hasattr(route, "endpoint")}
        unlink = routes["/agency/artists/{artist_id}/platform-links/music/disconnect"]
        video_link = routes["/agency/artists/{artist_id}/platform-links/video"]
        self.db.execute(text("INSERT INTO agency_artists (id,name,contact,notes) VALUES (7,'Artist','','')"))
        self.db.execute(text("INSERT INTO agency_music_artist_sync (artist_id,music_artist_id,status,last_error) VALUES (7,55,'synced','')"))
        self.db.commit()
        opener = MagicMock()
        env = {"SECRET_SALT": "test-key", "SAL_VIDEO_SSO_SECRET": "video-key",
               "SAL_MUSIC_API_URL": "http://music", "SAL_MUSIC_API_KEY": "music-key", "SAL_MUSIC_SOURCE_ID": "agency"}
        with patch.dict(os.environ, env), patch("modules.agency.build_opener", return_value=opener):
            opener.open.side_effect = URLError("offline")
            with self.assertRaises(main.HTTPException) as error:
                unlink(7, self.db, self.user)
            self.assertEqual(error.exception.status_code, 503)
            self.assertIsNotNone(self.db.execute(text("SELECT artist_id FROM agency_music_artist_sync WHERE artist_id=7")).first())
            opener.open.side_effect = HTTPError("http://video", 409, "conflict", {}, io.BytesIO(
                b'{"detail":"Channel ist bereits einem anderen Kuenstler zugeordnet."}'))
            with self.assertRaises(main.HTTPException) as error:
                video_link(7, 9, self.db, self.user)
            self.assertEqual(error.exception.status_code, 409)
            self.assertIn("bereits", error.exception.detail)
            request = opener.open.call_args.args[0]
            token = request.get_header("Authorization").removeprefix("Bearer ")
            claims = main.jwt.decode(token, "video-key", algorithms=["HS256"],
                                     issuer="sal-agency", audience="sal-videos-admin")
            self.assertIs(claims["channel_admin"], True)
            self.assertEqual(claims["sub"], str(self.user.id))

    def test_sidebar_marks_overdue_returns_after_handover_and_resets_after_closure(self):
        now = datetime.now()
        self.db.add_all([
            main.ReturnLog(invoice_no="OLD-T01", status="open", created_at=now - timedelta(days=4)),
            main.ReturnLog(invoice_no="OLD-T02", status="open", created_at=now - timedelta(days=4)),
            main.ReturnLog(invoice_no="OLD-T02", status="technik02", created_at=now - timedelta(days=1)),
            main.ReturnLog(invoice_no="REOPENED", status="open", created_at=now - timedelta(days=8)),
            main.ReturnLog(invoice_no="REOPENED", status="closed", created_at=now - timedelta(days=5)),
            main.ReturnLog(invoice_no="REOPENED", status="open", created_at=now - timedelta(days=1)),
            main.ReturnLog(invoice_no="WAITING", status="waiting", to_technik02=True, created_at=now - timedelta(days=5)),
        ])
        self.db.commit()
        sidebar = main.build_left_sidebar(self.db, user=self.user)
        self.assertEqual(sidebar.count("Über 3 Tage"), 2)
        for invoice_no in ("OLD-T01", "OLD-T02"):
            self.assertRegex(sidebar, rf'invoice_no={invoice_no}" class="[^"]*overdue-return')
        for invoice_no in ("REOPENED", "WAITING"):
            self.assertNotRegex(sidebar, rf'invoice_no={invoice_no}" class="[^"]*overdue-return')

    def test_page_starts_empty_and_drafts_are_independent(self):
        page = main.index(request=FormRequest(self.cookies), tab="work", db=self.db)
        self.assertIn('<div id="return-forms"></div>', page)
        self.assertIn('onclick="createReturnForm()"', page)
        self.assertNotIn("Zwischenspeichern (T01)", page)
        first = self.create_draft("RE-1")
        second = self.create_draft("RE-2")
        request = FormRequest(self.cookies, [
            ("invoice_no", "RE-1"), ("shop", main.DEFAULT_SHOP_NAME),
            ("description", "Geprüft"), ("has_psu", "true"),
        ])
        self.assertTrue(json.loads(asyncio.run(main.save_return_draft(first, request, self.db)).body)["ok"])
        restored = json.loads(main.get_return_draft(first, FormRequest(self.cookies), self.db).body)["data"]
        other = json.loads(main.get_return_draft(second, FormRequest(self.cookies), self.db).body)["data"]
        self.assertEqual(restored["description"], "Geprüft")
        self.assertTrue(restored["has_psu"])
        self.assertEqual(other["invoice_no"], "RE-2")
        sidebar = main.build_left_sidebar(self.db, user=self.user)
        self.assertIn(f'href="/?tab=work&draft_id={first}"', sidebar)
        self.assertIn(f'href="/?tab=work&draft_id={second}"', sidebar)
        page = main.index(request=FormRequest(self.cookies), tab="work", draft_id=first, db=self.db)
        self.assertIn('data-draft-id="1"', page)
        self.assertEqual(self.db.query(main.ReturnLog).count(), 0)

    def test_draft_photos_survive_and_attach_on_submission(self):
        draft_id = self.create_draft()
        draft = self.db.get(main.ReturnDraft, draft_id)
        draft.timer_started_at = datetime.now() - timedelta(seconds=65)
        self.db.commit()
        photo = UploadFile(file=io.BytesIO(b"image-data"), filename="test.png")
        uploaded = asyncio.run(main.upload_return_draft_photos(
            draft_id, FormRequest(self.cookies, [("photos", photo), ("image_stage", "Ausgang (Versand)")]), self.db,
        ))
        self.assertEqual(json.loads(uploaded.body)["count"], 1)
        with tempfile.TemporaryDirectory() as upload_dir, patch.object(main, "UPLOADS_DIR", upload_dir), patch.object(main, "sync_to_matrix"):
            result = asyncio.run(main.add_log(
                invoice_no="RE-1", shop=main.DEFAULT_SHOP_NAME, has_psu="false", is_prio="false",
                description="Geprüft", image_stage="Eingang (Ankunft)", photos=[],
                to_technik02="false", wait_reason="", action_type="close", return_draft_id=draft_id,
                request=FormRequest(self.cookies), db=self.db,
            ))
            self.assertEqual(result.status_code, 302)
            image = self.db.query(main.ReturnImage).one()
            with open(os.path.join(upload_dir, image.filename), "rb") as saved:
                self.assertEqual(saved.read(), b"image-data")
            self.assertEqual(image.stage, "Ausgang (Versand)")
            log = self.db.query(main.ReturnLog).one()
            self.assertEqual(log.status, "closed")
            self.assertGreaterEqual(log.processing_seconds, 65)
            page = main.index(request=FormRequest(self.cookies), tab="work", invoice_no="RE-1", db=self.db)
            self.assertIn(f"Bearbeitungszeit: {main.format_elapsed_time(log.processing_seconds)}", page)
            self.assertIsNone(self.db.get(main.ReturnDraft, draft_id))
            self.assertEqual(self.db.query(main.ReturnDraftImage).count(), 0)

    def test_other_user_cannot_access_or_cancel_draft(self):
        draft_id = self.create_draft()
        other = main.User(username="other", password_hash="hash", role="edit", allowed_views="work")
        self.db.add(other)
        self.db.commit()
        request = FormRequest({"ret_user": main.create_session_token(other)})
        self.assertEqual(main.get_return_draft(draft_id, request, self.db).status_code, 404)
        self.assertEqual(main.cancel_return_draft(draft_id, request, self.db).status_code, 404)
        self.assertIsNotNone(self.db.get(main.ReturnDraft, draft_id))

    def test_invalid_photo_does_not_save_partial_upload(self):
        draft_id = self.create_draft()
        request = FormRequest(self.cookies, [
            ("photos", UploadFile(file=io.BytesIO(b"ok"), filename="ok.png")),
            ("photos", UploadFile(file=io.BytesIO(b"bad"), filename="bad.txt")),
        ])
        response = asyncio.run(main.upload_return_draft_photos(draft_id, request, self.db))
        self.assertEqual(response.status_code, 400)
        self.assertEqual(self.db.query(main.ReturnDraftImage).count(), 0)

    def test_cancel_removes_draft_and_photos_without_history(self):
        draft_id = self.create_draft()
        self.db.add(main.ReturnDraftImage(draft_id=draft_id, filename="a.png", stage="Eingang (Ankunft)", content=b"x"))
        self.db.commit()
        self.assertTrue(json.loads(main.cancel_return_draft(draft_id, FormRequest(self.cookies), self.db).body)["ok"])
        self.assertEqual(self.db.query(main.ReturnDraftImage).count(), 0)
        self.assertEqual(self.db.query(main.ReturnLog).count(), 0)

    def test_timer_survives_saves_and_is_in_sidebar_and_api(self):
        draft_id = self.create_draft()
        draft = self.db.get(main.ReturnDraft, draft_id)
        started = datetime.now() - timedelta(seconds=75)
        draft.timer_started_at = started
        self.db.commit()
        result = asyncio.run(main.save_return_draft(draft_id, FormRequest(self.cookies, [
            ("invoice_no", "RE-TIMER"), ("shop", main.DEFAULT_SHOP_NAME),
        ]), self.db))
        self.assertGreaterEqual(json.loads(result.body)["elapsed_seconds"], 75)
        self.assertEqual(draft.timer_started_at, started)
        listed = json.loads(main.list_return_drafts(FormRequest(self.cookies), self.db).body)["drafts"]
        self.assertGreaterEqual(listed[0]["elapsed_seconds"], 75)
        restored = json.loads(main.get_return_draft(draft_id, FormRequest(self.cookies), self.db).body)
        self.assertGreaterEqual(restored["elapsed_seconds"], 75)
        sidebar = main.build_left_sidebar(self.db, user=self.user)
        self.assertIn('class="return-draft-timer"', sidebar)
        self.assertIn("00:01:", sidebar)
        page = main.index(request=FormRequest(self.cookies), tab="work", draft_id=draft_id, db=self.db)
        self.assertIn('data-elapsed-seconds="', page)

    def test_existing_database_is_migrated_without_losing_drafts(self):
        engine = create_engine("sqlite:///:memory:")
        try:
            with engine.begin() as conn:
                conn.execute(text("CREATE TABLE return_drafts (id INTEGER PRIMARY KEY, updated_at TIMESTAMP)"))
                conn.execute(text("CREATE TABLE return_logs (id INTEGER PRIMARY KEY)"))
                conn.execute(text("INSERT INTO return_drafts (id, updated_at) VALUES (1, '2026-01-02 03:04:05')"))
            main.migrate_return_timers(engine)
            main.migrate_return_timers(engine)
            with engine.connect() as conn:
                row = conn.execute(text("SELECT updated_at, timer_started_at FROM return_drafts WHERE id=1")).one()
                self.assertEqual(row.updated_at, row.timer_started_at)
                self.assertIn("processing_seconds", {col["name"] for col in main.inspect(conn).get_columns("return_logs")})
        finally:
            engine.dispose()


if __name__ == "__main__":
    unittest.main()
