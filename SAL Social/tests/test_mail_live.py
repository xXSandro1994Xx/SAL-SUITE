import os
import sqlite3
import subprocess
import sys
import tempfile
import unittest
import time
from contextlib import closing
from pathlib import Path
from unittest.mock import Mock, patch
from werkzeug.security import generate_password_hash
import jwt

os.environ['DATABASE_URL'] = 'sqlite://'
os.environ['SECRET_KEY'] = 'test-only'
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import app as core
from v5_features import LiveStream


class MailAndLiveTests(unittest.TestCase):
    def setUp(self):
        core.app.config.update(TESTING=True)
        self.context = core.app.app_context()
        self.context.push()
        core.db.drop_all()
        core.db.create_all()
        self.alice = core.User(username='alice', nickname='alice', display_name='Alice', password_hash='x', is_admin=True)
        self.bob = core.User(username='bob', nickname='bob', display_name='Bob', password_hash='x')
        self.carol = core.User(username='carol', nickname='carol', display_name='Carol', password_hash='x')
        core.db.session.add_all([self.alice, self.bob, self.carol])
        core.db.session.commit()
        self.client = core.app.test_client()
        self.login(self.alice.id)

    def tearDown(self):
        core.db.session.remove()
        self.context.pop()

    def login(self, user_id):
        with self.client.session_transaction() as session:
            session['user_id'] = user_id

    def test_guest_reading_and_local_login_do_not_require_suite(self):
        self.bob.password_hash = generate_password_hash('local-password')
        core.db.session.add_all([
            core.Post(user_id=self.bob.id, content='Public post', visibility='public'),
            core.Post(user_id=self.bob.id, content='Private post', visibility='private'),
        ])
        core.db.session.commit()
        with self.client.session_transaction() as saved:
            saved.clear()
        with patch.dict(os.environ, {'SAL_SUITE_SSO_SECRET': 'configured-suite-secret'}):
            home = self.client.get('/', follow_redirects=True)
            self.assertEqual(home.status_code, 200)
            self.assertNotIn('/agency/', home.request.path)
            feed = self.client.get('/feed').get_data(as_text=True)
            self.assertIn('Public post', feed)
            self.assertNotIn('Private post', feed)
            login_page = self.client.get('/login')
            self.assertEqual(login_page.status_code, 200)
            self.assertIn('name="password"', login_page.get_data(as_text=True))
            result = self.client.post('/login', data={'username': 'bob', 'password': 'local-password'})
            self.assertEqual(result.status_code, 302)
            self.assertTrue(result.headers['Location'].endswith('/@bob'))
            with self.client.session_transaction() as saved:
                self.assertEqual(saved['user_id'], self.bob.id)

    def test_suite_admin_claim_updates_existing_link_without_granting_regular_accounts(self):
        core.db.session.add(core.SuiteAccountLink(suite_user_id=2, social_user_id=self.bob.id))
        core.db.session.commit()
        key, state = 'social-test-secret-with-enough-length', 'state'
        def callback(role, social_admin=False):
            with self.client.session_transaction() as saved:
                saved['suite_sso_state'] = state
            token = jwt.encode({'sub': '2', 'name': 'admin', 'role': role, 'social_admin': social_admin, 'state': state,
                                'iss': 'sal-agency', 'aud': 'sal-social',
                                'iat': int(time.time()), 'exp': int(time.time()) + 60}, key, algorithm='HS256')
            return self.client.get('/suite/callback', query_string={'token': token})
        with patch.dict(os.environ, {'SAL_SUITE_SSO_SECRET': key}):
            self.assertEqual(callback('user').status_code, 303)
            self.assertFalse(core.db.session.get(core.User, self.bob.id).is_admin)
            self.assertEqual(callback('user', social_admin=True).status_code, 303)
            self.assertTrue(core.db.session.get(core.User, self.bob.id).is_admin)
            self.assertTrue(core.db.session.get(core.User, self.bob.id).is_moderator)
            self.assertEqual(self.client.get('/admin').status_code, 200)

    def test_suite_profile_displays_selected_public_media_and_requires_own_selection(self):
        core.db.session.add(core.SuiteAccountLink(suite_user_id=2, social_user_id=self.alice.id))
        core.db.session.commit()
        artists = [{'id': 5, 'name': 'Artist', 'tracks': [
            {'id': 8, 'title': 'Single', 'album_id': None, 'release_type': 'single', 'cover': False},
            {'id': 9, 'title': 'Album Track', 'album_id': 3, 'album_title': 'Album', 'release_type': 'album', 'cover': True},
            {'id': 10, 'title': 'EP Track', 'album_id': 4, 'album_title': 'EP', 'release_type': 'ep', 'cover': False}]}]
        channels = [{'id': 7, 'name': 'channel', 'title': 'Channel', 'videos': [
            {'id': 'a' * 32, 'title': 'Public Video', 'thumbnail': True}]}]
        with patch.object(core, 'suite_profile_choices', return_value=(artists, channels, [])):
            music = self.client.get('/@alice?tab=music').get_data(as_text=True)
            self.assertIn('&#47;SALMUSIC/artists/5', music)
            self.assertIn('&#47;SALVideos/channel/7', music)
            self.assertLess(music.index('>Album</strong>'), music.index('>EP</strong>'))
            self.assertLess(music.index('>EP</strong>'), music.index('>Single</strong>'))
            self.assertIn('data-music-track="9"', music)
            video = self.client.get('/@alice?tab=videos').get_data(as_text=True)
            self.assertIn('Public Video', video)
            self.assertIn('&#47;SALVideos/api/videos/' + 'a' * 32 + '/thumbnail', video)
            multiple = artists + [{'id': 6, 'name': 'Other', 'tracks': []}]
            with patch.object(core, 'suite_profile_choices', return_value=(multiple, channels, [])):
                page = self.client.get('/@alice').get_data(as_text=True)
                self.assertNotIn('&#47;SALMUSIC/artists/5', page)
                with self.client.session_transaction() as saved:
                    csrf = saved['suite_profile_csrf']
                self.assertEqual(self.client.post('/profile/suite-platform', data={'kind': 'music', 'profile_id': '99', 'csrf_token': csrf}).status_code, 403)
                self.assertEqual(self.client.post('/profile/suite-platform', data={'kind': 'music', 'profile_id': '5', 'csrf_token': 'wrong'}).status_code, 403)
                self.assertEqual(self.client.post('/profile/suite-platform', data={'kind': 'music', 'profile_id': '5', 'csrf_token': csrf}).status_code, 303)
                self.assertIn('&#47;SALMUSIC/artists/5', self.client.get('/@alice').get_data(as_text=True))
            with patch.object(core, 'suite_profile_choices', return_value=([artists[0] | {'id': 6}], channels, [])):
                self.assertNotIn('&#47;SALMUSIC/artists/5', self.client.get('/@alice').get_data(as_text=True))

    def test_suite_profile_fetch_uses_linked_id_and_reports_unavailable_service(self):
        core.db.session.add(core.SuiteAccountLink(suite_user_id=2, social_user_id=self.alice.id))
        core.db.session.commit()
        music = Mock()
        music.json.return_value = {'artists': [{'id': 5, 'name': 'Artist', 'video_channel_id': 7, 'tracks': []}]}
        with patch.dict(os.environ, {'SAL_MUSIC_API_URL': 'http://music', 'SAL_VIDEO_INTERNAL_URL': 'http://video',
                                     'SAL_MUSIC_API_KEY': 'key'}), \
             patch.object(core.requests, 'get', side_effect=[music, core.requests.Timeout('offline')]) as get:
            artists, channels, errors = core.suite_profile_choices(self.alice)
        self.assertEqual(artists[0]['id'], 5)
        self.assertEqual(channels, [])
        self.assertEqual(errors, ['SAL Videos ist derzeit nicht erreichbar.'])
        self.assertEqual(get.call_args_list[0].args[0], 'http://music/api/agency/v1/social-profile/2')
        self.assertEqual(get.call_args_list[1].args[0], 'http://video/internal/social-profile/2')
        self.assertEqual(get.call_args_list[1].kwargs['params'], {'linked_channel_id': 7})
        self.assertEqual(get.call_args_list[0].kwargs['headers']['Authorization'], 'Bearer key')

    def test_fanpage_linking_and_identity_switch_are_owner_scoped(self):
        page = core.User(username='page_one', nickname='page-one', display_name='Page One',
                         password_hash='x', is_page=True, owner_id=self.alice.id)
        foreign = core.User(username='page_two', nickname='page-two', display_name='Page Two',
                            password_hash='x', is_page=True, owner_id=self.bob.id)
        core.db.session.add_all([page, foreign, core.SuiteAccountLink(suite_user_id=2, social_user_id=self.alice.id)])
        core.db.session.commit()
        artists = [{'id': 5, 'name': 'Artist', 'video_channel_id': 7, 'tracks': []}]
        channels = [{'id': 7, 'name': 'channel', 'title': 'Channel', 'videos': []}]
        with patch.object(core, 'suite_profile_choices', return_value=(artists, channels, [])):
            response = self.client.get('/api/profile/fanpage-choices')
            self.assertEqual(response.headers['Cache-Control'], 'no-store')
            choices = response.get_json()
            self.assertEqual([item['id'] for item in choices['pages']], [page.id])
            self.assertEqual(self.client.post('/api/profile/fanpage-select', data={
                'csrf_token': choices['csrf_token'], 'page_id': foreign.id}).status_code, 403)
            self.assertEqual(self.client.post('/api/profile/fanpage-select', data={
                'csrf_token': 'bad', 'page_id': page.id}).status_code, 403)
            self.assertEqual(self.client.post('/api/profile/fanpage-select', data={
                'csrf_token': choices['csrf_token'], 'page_id': page.id}).status_code, 200)
            before = self.client.get('/@page-one').get_data(as_text=True)
            self.assertNotIn('&#47;SALMUSIC/artists/5', before)
            self.assertIn('Plattformprofile verbinden und auswählen', before)
            with self.client.session_transaction() as state:
                csrf = state['suite_profile_csrf']
            self.assertEqual(self.client.post('/profile/suite-platform', data={
                'csrf_token': csrf, 'kind': 'music', 'profile_id': 5}).status_code, 303)
            after = self.client.get('/@page-one').get_data(as_text=True)
            self.assertIn('&#47;SALMUSIC/artists/5', after)
            self.assertIn('&#47;SALVideos/channel/7', after)
            self.assertEqual(self.client.get('/api/profile/fanpage-choices').get_json()['pages'][0]['music_artist_id'], 5)
        self.login(self.bob.id)
        with self.client.session_transaction() as state:
            csrf = state.get('fanpage_switch_csrf', '')
        self.assertEqual(self.client.post('/api/profile/fanpage-select', data={
            'csrf_token': csrf, 'page_id': page.id}).status_code, 403)

    def test_fanpage_uses_owners_suite_identity_only_after_explicit_link(self):
        page = core.User(username='owned_page', nickname='owned-page', display_name='Owned Page',
                         password_hash='x', is_page=True, owner_id=self.alice.id)
        core.db.session.add_all([page, core.SuiteAccountLink(suite_user_id=2, social_user_id=self.alice.id)])
        core.db.session.commit()
        music, video = Mock(), Mock()
        music.json.return_value = {'artists': [{'id': 5, 'name': 'Artist', 'video_channel_id': 7, 'tracks': []}]}
        video.json.return_value = {'channels': []}
        with patch.dict(os.environ, {'SAL_MUSIC_API_URL': 'http://music', 'SAL_VIDEO_INTERNAL_URL': 'http://video',
                                     'SAL_MUSIC_API_KEY': 'key'}), \
             patch.object(core.requests, 'get', side_effect=[music, video, music, video]) as get:
            core.suite_profile_choices(page)
            self.assertEqual(get.call_args_list[0].args[0], 'http://music/api/agency/v1/social-profile/2')
            self.assertEqual(get.call_args_list[1].kwargs['params'], {})
            core.db.session.add(core.SuiteProfileSelection(social_user_id=page.id, music_artist_id=5))
            core.db.session.commit()
            core.suite_profile_choices(page)
            self.assertEqual(get.call_args_list[3].kwargs['params'], {'linked_channel_id': 7})

    def test_mail_summary_and_read_are_scoped_to_contact_and_recipient(self):
        messages = [
            core.Message(sender_id=self.bob.id, receiver_id=self.alice.id, content='First'),
            core.Message(sender_id=self.carol.id, receiver_id=self.alice.id, content='Another'),
            core.Message(sender_id=self.bob.id, receiver_id=self.alice.id, content='Latest'),
            core.Message(sender_id=self.bob.id, receiver_id=self.carol.id, content='Private'),
        ]
        core.db.session.add_all(messages)
        core.db.session.commit()
        summary = self.client.get('/api/mail-summary').get_json()
        self.assertEqual(summary['unread'], 3)
        self.assertEqual([(m['sender_name'], m['unread']) for m in summary['messages']], [('Bob', 2), ('Carol', 1)])
        self.assertEqual(summary['messages'][0]['content'], 'Latest')
        self.assertEqual(self.client.post(f'/api/chat/{self.bob.id}/read', json={'last_id': messages[0].id}).status_code, 200)
        summary = self.client.get('/api/mail-summary').get_json()
        self.assertEqual(summary['unread'], 2)
        self.assertEqual(summary['messages'][0]['unread'], 1)
        self.assertFalse(core.db.session.get(core.Message, messages[3].id).is_read)
        self.assertEqual(self.client.post(f'/api/chat/{self.bob.id}/read', json={'last_id': True}).status_code, 400)
        self.login(self.bob.id)
        self.assertEqual(self.client.get('/api/mail-summary').get_json()['unread'], 0)

    def test_chat_returns_latest_sixty_in_order(self):
        core.db.session.add_all([core.Message(sender_id=self.bob.id, receiver_id=self.alice.id, content=str(i)) for i in range(70)])
        core.db.session.commit()
        data = self.client.get(f'/api/chat/{self.bob.id}').get_json()['messages']
        self.assertEqual(len(data), 60)
        self.assertEqual((data[0]['content'], data[-1]['content']), ('10', '69'))

    def test_direct_chat_never_sends_private_content_to_matrix_notification_room(self):
        core.set_setting('matrix_enabled', '1')
        core.set_setting('matrix_homeserver', 'https://matrix.example.test')
        core.set_setting('matrix_access_token', 'test-token')
        core.set_setting('matrix_notify_room', '!notifications:example.test')
        core.db.session.commit()
        with patch.object(core, 'push_to_matrix') as notify:
            response = self.client.post(f'/api/chat/{self.bob.id}', data={'content': 'private'})
        self.assertEqual(response.status_code, 200)
        notify.assert_not_called()
        self.assertEqual(core.Message.query.one().content, 'private')

    def test_matrix_auth_uses_portal_password_and_canonical_id(self):
        self.alice.password_hash = generate_password_hash('first-password')
        core.db.session.commit()
        secret = 'a' * 32
        headers = {'Authorization': f'Bearer {secret}'}
        with patch.dict(os.environ, {'MATRIX_AUTH_SHARED_SECRET': secret}):
            def authenticate(user, password, auth_headers=headers):
                return self.client.post('/internal/matrix/auth', json={'user': user, 'password': password}, headers=auth_headers)

            self.assertEqual(authenticate('alice', 'first-password', {}).status_code, 401)
            self.assertTrue(authenticate('alice', 'first-password').get_json()['authenticated'])
            self.assertTrue(authenticate(f'@sal_{self.alice.id}:example.local', 'first-password').get_json()['authenticated'])
            self.assertFalse(authenticate('@alice:other.example', 'first-password').get_json()['authenticated'])
            self.assertFalse(authenticate('@sal_999999999999:example.local', 'first-password').get_json()['authenticated'])
            self.alice.password_hash = generate_password_hash('new-password')
            core.db.session.commit()
            self.assertFalse(authenticate('alice', 'first-password').get_json()['authenticated'])
            self.assertTrue(authenticate('alice', 'new-password').get_json()['authenticated'])
        with patch.dict(os.environ, {'MATRIX_AUTH_SHARED_SECRET': ''}):
            self.assertEqual(self.client.post('/internal/matrix/auth', json={}, headers=headers).status_code, 503)

    def test_matrix_test_access_is_explicitly_gated(self):
        with patch.dict(os.environ, {'MATRIX_TEST_PUBLIC_URL': ''}):
            self.assertNotIn('Matrix-Webchat öffnen (Test)', self.client.get('/entdecken').get_data(as_text=True))
        with patch.dict(os.environ, {'MATRIX_TEST_PUBLIC_URL': 'http://127.0.0.1:15055/matrix/'}):
            self.assertIn('Matrix-Webchat öffnen (Test)', self.client.get('/entdecken').get_data(as_text=True))
            settings = self.client.get('/settings?section=matrix').get_data(as_text=True)
            self.assertIn(f'@sal_{self.alice.id}:example.local', settings)
            self.assertIn('synchronisiert noch keine Plattformchats', settings)
            self.assertIn('nicht auf einem anderen Handy', settings)

    def test_mail_html_has_direct_chat_and_badge(self):
        core.db.session.add(core.Message(sender_id=self.bob.id, receiver_id=self.alice.id, content='Hallo'))
        core.db.session.commit()
        html = self.client.get('/entdecken').get_data(as_text=True)
        self.assertIn('data-sender-name="Bob"', html)
        self.assertIn('onclick="openMailChat(event, this)"', html)
        self.assertIn('id="v6-top-mail-badge"', html)

    def test_live_studio_and_profile_indicator(self):
        self.assertEqual(self.client.get('/live').status_code, 200)
        response = self.client.post('/live/direct-start', data={'title': 'Mein Stream', 'stream_mode': 'browser'})
        self.assertEqual(response.status_code, 302)
        stream = LiveStream.query.filter_by(user_id=self.alice.id, is_live=True).one()
        key = stream.stream_url.rstrip('/').split('/')[-1]
        self.assertRegex(key, r'^[a-f0-9]{32}$')
        self.assertTrue(stream.publish_key)
        self.assertEqual(stream.stream_mode, 'browser')
        profile = self.client.get('/@alice').get_data(as_text=True)
        self.assertIn('Jetzt live: Mein Stream', profile)
        self.assertIn(f'#stream-{stream.id}', profile)
        cockpit = self.client.get(response.location)
        self.assertEqual(cockpit.status_code, 200)
        cockpit_html = cockpit.get_data(as_text=True)
        self.assertIn('/whip', cockpit_html)
        self.assertIn('broadcastStart', cockpit_html)
        self.assertIn('Übertragung starten', cockpit_html)
        self.assertIn(key + '?user=publisher&amp;pass=', cockpit_html)
        self.assertIn(':8889/' + key, stream.stream_url)
        self.assertEqual(self.client.post('/api/mediamtx/auth', json={'action':'publish', 'path':key, 'user':'publisher', 'password':stream.publish_key}).status_code, 204)
        self.assertEqual(self.client.post('/api/mediamtx/auth', json={'action':'publish', 'path':key, 'user':'publisher', 'password':'wrong'}).status_code, 401)
        self.assertEqual(self.client.post('/api/mediamtx/auth', json={'action':'read', 'path':key}).status_code, 204)
        self.assertEqual(self.client.post(f'/api/live-chat/{stream.id}', json={'content':'<script>alert(1)</script>'}).status_code, 200)
        chat = self.client.get(f'/api/live-chat/{stream.id}').get_json()['messages']
        self.assertEqual(chat[0]['content'], '<script>alert(1)</script>')
        self.assertIn('document.createTextNode(m.content)', cockpit_html)
        self.login(self.bob.id)
        self.assertEqual(self.client.post('/live', data={'action': 'stop_stream', 'stream_id': stream.id}).status_code, 403)
        self.login(self.alice.id)
        self.assertEqual(self.client.post('/live', data={'action': 'stop_stream', 'stream_id': stream.id}).status_code, 302)
        self.assertEqual(self.client.post('/api/mediamtx/auth', json={'action':'publish', 'path':key, 'user':'publisher', 'password':stream.publish_key}).status_code, 401)
        self.assertEqual(self.client.get(f'/api/live-chat/{stream.id}').status_code, 404)
        self.assertNotIn('Jetzt live: Mein Stream', self.client.get('/@alice').get_data(as_text=True))

    def test_live_navigation_and_permission_guidance(self):
        page = self.client.get('/entdecken').get_data(as_text=True)
        self.assertIn('href="/live" class="nav-btn">🔴 Live & Studio', page)
        self.assertIn('href="/live">🔴 Live & Studio', page)
        self.assertIn('href="/live/vorschau"', self.client.get('/live').get_data(as_text=True))
        self.login(self.bob.id)
        self.assertIn('keine Berechtigung zum Streamen', self.client.get('/live').get_data(as_text=True))
        with self.client.session_transaction() as session:
            session.clear()
        self.assertIn('Zum Starten eines Streams bitte zuerst', self.client.get('/live').get_data(as_text=True))

    def test_browser_cockpit_reports_connection_state(self):
        response = self.client.post('/live/direct-start', data={'title': 'Test', 'stream_mode': 'browser'})
        html = self.client.get(response.location).get_data(as_text=True)
        self.assertIn("peer.connectionState === 'connected'", html)
        self.assertIn("peer.connectionState === 'failed'", html)
        self.assertIn('Medienverbindung wird aufgebaut', html)
        self.assertIn('Netzwerkverbindung konnte nicht vorbereitet werden', html)

    def test_mail_requires_authentication(self):
        with self.client.session_transaction() as session:
            session.clear()
        self.assertEqual(self.client.get('/api/mail-summary').status_code, 401)
        self.assertEqual(self.client.post('/api/chat/1/read', json={'last_id': 1}).status_code, 401)

    def test_local_studio_preview_is_permission_gated_and_does_not_start_stream(self):
        self.assertIn('href="/live/vorschau"', self.client.get('/live').get_data(as_text=True))
        response = self.client.get('/live/vorschau')
        self.assertEqual(response.status_code, 200)
        html = response.get_data(as_text=True)
        self.assertIn('Du bist nicht live.', html)
        self.assertIn('getDisplayMedia', html)
        self.assertIn('getUserMedia', html)
        self.assertIn("window.addEventListener('pagehide', stopAll)", html)
        self.assertEqual(LiveStream.query.count(), 0)
        self.login(self.bob.id)
        self.assertEqual(self.client.get('/live/vorschau').status_code, 302)
        with self.client.session_transaction() as session:
            session.clear()
        self.assertEqual(self.client.get('/live/vorschau').status_code, 302)

    def test_document_endpoints_and_footer(self):
        with self.client.session_transaction() as session:
            session.clear()
        for name, filename in [('roadmap', 'ROADMAP.md'), ('changelog', 'CHANGELOG.md')]:
            response = self.client.get('/dokumente/' + name)
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.mimetype, 'text/plain')
            self.assertEqual(response.get_data(), (Path(core.app.root_path) / filename).read_bytes())
        self.assertEqual(self.client.get('/dokumente/README.md').status_code, 404)
        html = self.client.get('/willkommen').get_data(as_text=True)
        self.assertIn('href="/dokumente/roadmap"', html)
        self.assertIn('href="/dokumente/changelog"', html)
        self.assertIn('content.textContent = text', html)
        self.assertIn('color:var(--text); line-height:1.75', html)

    def test_theme_selection_and_platform_default(self):
        html = self.client.get('/entdecken').get_data(as_text=True)
        self.assertIn('data-theme="community"', html)
        self.assertIn('id="themeChoice"', html)
        self.assertIn("localStorage.setItem('dating-theme', theme)", html)
        core.set_setting('platform_style', 'dating')
        core.db.session.commit()
        html = self.client.get('/entdecken').get_data(as_text=True)
        self.assertIn('data-theme="dating"', html)


class MigrationTests(unittest.TestCase):
    def test_existing_sqlite_messages_gain_read_column(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'old.db'
            with closing(sqlite3.connect(path)) as connection:
                connection.execute('CREATE TABLE messages (id INTEGER PRIMARY KEY, sender_id INTEGER NOT NULL, receiver_id INTEGER, group_id INTEGER, content TEXT, media_file VARCHAR(255), media_type VARCHAR(20), created_at VARCHAR(40), created_date VARCHAR(20))')
                connection.execute("INSERT INTO messages (id, sender_id, receiver_id, content) VALUES (1, 1, 2, 'old')")
                connection.execute('CREATE TABLE live_streams (id INTEGER PRIMARY KEY, user_id INTEGER NOT NULL, title VARCHAR(200) NOT NULL, description TEXT, stream_url VARCHAR(500) NOT NULL, is_live BOOLEAN, started_at VARCHAR(40))')
                connection.commit()
            env = os.environ.copy()
            env['DATABASE_URL'] = 'sqlite:///' + path.as_posix()
            project = str(Path(__file__).resolve().parent.parent)
            result = subprocess.run([sys.executable, '-c', 'import sys; sys.path.insert(0, sys.argv[1]); import app', project], env=env, capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            with closing(sqlite3.connect(path)) as connection:
                self.assertEqual(connection.execute('SELECT is_read FROM messages WHERE id=1').fetchone()[0], 0)
                live_columns = {row[1] for row in connection.execute('PRAGMA table_info(live_streams)')}
                self.assertIn('publish_key', live_columns)
                self.assertIn('stream_mode', live_columns)


if __name__ == '__main__':
    unittest.main()
