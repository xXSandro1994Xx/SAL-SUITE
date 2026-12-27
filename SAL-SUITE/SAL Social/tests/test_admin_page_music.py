import os
import sys
import unittest
import time
from urllib.parse import parse_qs, urlsplit
from pathlib import Path
from unittest.mock import MagicMock, Mock, patch
import jwt

os.environ['DATABASE_URL'] = 'sqlite://'
os.environ['SECRET_KEY'] = 'test-only'
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import app as core


class AdminPageMusicTests(unittest.TestCase):
    def test_admin_can_link_label_without_overwriting_artist(self):
        core.db.session.add(core.PageMusicLink(social_page_id=self.page.id, music_artist_id=5))
        core.db.session.commit()
        with self.client.session_transaction() as state:
            state['admin_page_music_csrf'] = 'csrf-test'
        labels = [{'id': 8, 'name': 'SAL Record', 'video_channel_id': 7}]
        with patch.object(core, 'music_label_catalog', return_value=labels):
            response = self.client.post('/admin/page-music', data={'csrf_token': 'csrf-test', 'page_id': self.page.id, 'link_action': 'label_link', 'label_id': 8})
            self.assertEqual(response.status_code, 303)
            self.assertEqual(core.db.session.get(core.PageMusicLabelLink, self.page.id).music_label_id, 8)
            self.assertEqual(core.db.session.get(core.PageMusicLink, self.page.id).music_artist_id, 5)
            response = self.client.post('/admin/page-music', data={'csrf_token': 'csrf-test', 'page_id': self.page.id, 'link_action': 'label_unlink'})
            self.assertEqual(response.status_code, 303)
            self.assertIsNone(core.db.session.get(core.PageMusicLabelLink, self.page.id))
            self.assertEqual(core.db.session.get(core.PageMusicLink, self.page.id).music_artist_id, 5)
    def setUp(self):
        core.app.config.update(TESTING=True)
        self.context = core.app.app_context()
        self.context.push()
        core.db.drop_all()
        core.db.create_all()
        self.admin = core.User(username='admin', nickname='admin', display_name='Admin', password_hash='x', is_admin=True)
        self.owner = core.User(username='owner', nickname='owner', display_name='Owner', password_hash='x')
        core.db.session.add_all([self.admin, self.owner])
        core.db.session.flush()
        self.page = core.User(username='page', nickname='page', display_name='Page', password_hash='x',
                              is_page=True, owner_id=self.owner.id)
        core.db.session.add(self.page)
        core.db.session.flush()
        core.db.session.add(core.SuiteProfileSelection(social_user_id=self.page.id, music_artist_id=2, video_channel_id=3))
        core.db.session.commit()
        self.client = core.app.test_client()
        self.login(self.admin.id)
        self.artists = [{'id': 5, 'name': 'Music Artist', 'video_channel_id': 7}]
        self.owner_artists = [{'id': 2, 'name': 'Owner Artist', 'tracks': []}]
        self.owner_channels = [{'id': 3, 'title': 'Owner Channel', 'videos': []}]

    def tearDown(self):
        core.db.session.remove()
        self.context.pop()

    def login(self, user_id):
        with self.client.session_transaction() as state:
            state['user_id'] = user_id

    def token(self):
        with patch.object(core, 'music_artist_catalog', return_value=self.artists):
            self.assertEqual(self.client.get('/admin?cat=pages').status_code, 200)
        with self.client.session_transaction() as state:
            return state['admin_page_music_csrf']

    def test_suite_sso_keeps_direct_alias(self):
        with patch.dict(os.environ, {'SAL_SUITE_SSO_SECRET': 'test-social-secret',
                                     'SAL_SUITE_URL': 'https://suite.example.test'}):
            response = self.client.get('/suite/login', base_url='https://social.example.test',
                                       headers={'X-SAL-Direct-Alias': 'social'})
            query = parse_qs(urlsplit(response.location).query)
            self.assertEqual(query['alias'], ['social.example.test'])
            now = int(time.time())
            signed = jwt.encode({'sub': '1234', 'name': 'alias', 'state': query['state'][0],
                                 'iss': 'sal-agency', 'aud': 'sal-social', 'iat': now, 'exp': now + 60},
                                'test-social-secret', algorithm='HS256')
            callback = self.client.get('/suite/callback', query_string={'token': signed},
                                       base_url='https://social.example.test')
            self.assertEqual(callback.status_code, 303)

    def test_profile_switch_targets_social_alias_root(self):
        with self.client.session_transaction(base_url='https://social.example.test') as state:
            state['user_id'] = self.admin.id
        response = self.client.get('/feed', base_url='https://social.example.test',
                                   headers={'X-SAL-Direct-Alias': 'social'})
        self.assertIn(b'data-social-base="&#47;"', response.data)
        response = self.client.get('/feed')
        self.assertIn(b'data-social-base="&#47;SALSocial&#47;"', response.data)

    def test_agency_can_link_change_and_unlink_a_fanpage_safely(self):
        other = core.User(username='second', nickname='second', display_name='Second', password_hash='x',
                          is_page=True, owner_id=self.owner.id)
        core.db.session.add_all([other, core.PageMusicLink(social_page_id=self.page.id, music_artist_id=5)])
        core.db.session.commit()
        now = int(time.time())
        claims = {'iss': 'sal-agency', 'aud': 'sal-social-admin', 'exp': now + 60,
                  'sub': '42', 'fanpage_admin': True}
        secret = 'test-agency-secret'
        headers = {'Authorization': 'Bearer ' + jwt.encode(claims, secret, algorithm='HS256')}
        with patch.dict(os.environ, {'SAL_SUITE_SSO_SECRET': secret}):
            self.assertEqual(self.client.get('/internal/agency/fanpages').status_code, 403)
            items = self.client.get('/internal/agency/fanpages', headers=headers).json['pages']
            self.assertEqual(next(item for item in items if item['id'] == self.page.id)['music_artist_id'], 5)
            data = {'music_artist_id': 5, 'previous_page_id': self.page.id, 'page_id': other.id}
            with patch.object(core, 'music_artist_catalog', return_value=self.artists):
                self.assertEqual(self.client.post('/internal/agency/fanpage-link', data=data, headers=headers).status_code, 200)
            self.assertIsNone(core.db.session.get(core.PageMusicLink, self.page.id))
            self.assertEqual(core.db.session.get(core.PageMusicLink, other.id).music_artist_id, 5)
            data.update(previous_page_id=other.id, page_id=0)
            self.assertEqual(self.client.post('/internal/agency/fanpage-link', data=data, headers=headers).status_code, 200)
            self.assertIsNone(core.db.session.get(core.PageMusicLink, other.id))

    def test_agency_link_conflict_and_music_failure_preserve_existing(self):
        other = core.User(username='second', nickname='second', display_name='Second', password_hash='x',
                          is_page=True, owner_id=self.owner.id)
        core.db.session.add(other)
        core.db.session.flush()
        core.db.session.add_all([core.PageMusicLink(social_page_id=self.page.id, music_artist_id=5),
                                 core.PageMusicLink(social_page_id=other.id, music_artist_id=6)])
        core.db.session.commit()
        secret = 'test-agency-secret'
        token = jwt.encode({'iss': 'sal-agency', 'aud': 'sal-social-admin', 'exp': int(time.time()) + 60,
                            'sub': '42', 'fanpage_admin': True}, secret, algorithm='HS256')
        data = {'music_artist_id': 5, 'previous_page_id': self.page.id, 'page_id': other.id}
        with patch.dict(os.environ, {'SAL_SUITE_SSO_SECRET': secret}):
            headers = {'Authorization': 'Bearer ' + token}
            with patch.object(core, 'music_artist_catalog', return_value=self.artists):
                self.assertEqual(self.client.post('/internal/agency/fanpage-link', data=data, headers=headers).status_code, 409)
            with patch.object(core, 'music_artist_catalog', side_effect=ValueError('offline')):
                self.assertEqual(self.client.post('/internal/agency/fanpage-link', data=data, headers=headers).status_code, 503)
        self.assertEqual(core.db.session.get(core.PageMusicLink, self.page.id).music_artist_id, 5)
        self.assertEqual(core.db.session.get(core.PageMusicLink, other.id).music_artist_id, 6)

    def test_postgres_table_creation_uses_transaction_lock(self):
        engine = core.db.engine
        connection = Mock()
        context = MagicMock()
        context.__enter__.return_value = connection
        with patch.object(engine.dialect, 'name', 'postgresql'), patch.object(engine, 'begin', return_value=context), \
             patch.object(core.db.metadata, 'create_all') as create_all:
            core.create_database_tables()
        self.assertIn('pg_advisory_xact_lock', str(connection.execute.call_args.args[0]))
        create_all.assert_called_once_with(bind=connection)

    def post(self, token, **kwargs):
        data = {'csrf_token': token, 'page_id': self.page.id, 'link_action': 'link', 'artist_id': 5}
        data.update(kwargs)
        return self.client.post('/admin/page-music', data=data)

    def test_admin_link_render_unlink_preserves_owner_selection(self):
        token = self.token()
        with patch.object(core, 'music_artist_catalog', return_value=self.artists):
            self.assertEqual(self.post(token).status_code, 303)
        selection = core.db.session.get(core.SuiteProfileSelection, self.page.id)
        self.assertEqual((selection.music_artist_id, selection.video_channel_id), (2, 3))

        catalog, detail, video = Mock(), Mock(), Mock()
        catalog.json.return_value = self.artists
        detail.json.return_value = {'id': 5, 'tracks': [
            {'id': 10, 'title': 'Public Track', 'cover_filename': '', 'release_type': 'single'}]}
        video.json.return_value = [{'id': 'a' * 32, 'title': 'Public Video', 'thumbnail': False}]
        env = {'SAL_MUSIC_API_URL': 'http://music', 'SAL_MUSIC_API_KEY': 'key',
               'SAL_VIDEO_INTERNAL_URL': 'http://video'}
        choices = (self.owner_artists, self.owner_channels, [])
        with patch.dict(os.environ, env), patch.object(core, 'suite_profile_choices', return_value=choices), \
             patch.object(core.requests, 'get', side_effect=[catalog, detail, video]) as get:
            html = self.client.get('/@page?tab=music').get_data(as_text=True)
        self.assertIn('&#47;SALMUSIC/artists/5', html)
        self.assertIn('&#47;SALVideos/channel/7', html)
        self.assertIn('Public Track', html)
        self.assertNotIn('&#47;SALVideos/channel/3', html)
        self.assertEqual(get.call_args_list[1].kwargs['headers'], {'Authorization': 'Bearer key'})
        self.assertEqual(get.call_args_list[2].args[0], 'http://video/internal/public/channel-videos/7')

        with patch.object(core, 'music_artist_catalog', side_effect=core.requests.Timeout()):
            self.assertEqual(self.post(token, link_action='unlink').status_code, 303)
        self.assertIsNone(core.db.session.get(core.PageMusicLink, self.page.id))
        with patch.object(core, 'suite_profile_choices', return_value=choices):
            html = self.client.get('/@page').get_data(as_text=True)
        self.assertIn('&#47;SALMUSIC/artists/2', html)
        self.assertIn('&#47;SALVideos/channel/3', html)

    def test_authorization_csrf_and_choice_validation(self):
        token = self.token()
        with patch.object(core, 'music_artist_catalog', return_value=self.artists):
            self.assertEqual(self.post('bad').status_code, 403)
            self.assertEqual(self.post(token, page_id=self.owner.id).status_code, 404)
            self.assertEqual(self.post(token, artist_id=999).status_code, 400)
            self.login(self.owner.id)
            self.assertEqual(self.post(token).status_code, 403)
        self.assertIsNone(core.db.session.get(core.PageMusicLink, self.page.id))

    def test_owner_can_change_own_choice_without_changing_admin_link(self):
        core.db.session.add(core.PageMusicLink(social_page_id=self.page.id, music_artist_id=5))
        core.db.session.commit()
        self.login(self.page.id)
        choices = (self.owner_artists + [{'id': 4, 'name': 'Second Artist', 'tracks': []}],
                   self.owner_channels, [])
        linked = ({'id': 5, 'name': 'Admin Artist', 'tracks': []}, None, [])
        with patch.object(core, 'suite_profile_choices', return_value=choices), \
             patch.object(core, 'admin_page_music_profile', return_value=linked):
            html = self.client.get('/@page').get_data(as_text=True)
            self.assertIn('Deine Auswahl bleibt gespeichert', html)
            self.assertIn('profile-switch.js?v=6', html)
            with self.client.session_transaction() as state:
                token = state['suite_profile_csrf']
            result = self.client.post('/profile/suite-platform',
                                      data={'csrf_token': token, 'kind': 'music', 'profile_id': 4})
            self.assertEqual(result.status_code, 303)
            self.assertIn('&#47;SALMUSIC/artists/5', self.client.get('/@page').get_data(as_text=True))
        self.assertEqual(core.db.session.get(core.SuiteProfileSelection, self.page.id).music_artist_id, 4)
        self.assertEqual(core.db.session.get(core.PageMusicLink, self.page.id).music_artist_id, 5)

    def test_outages_and_missing_artist_do_not_replace_or_expose_link(self):
        core.db.session.add(core.PageMusicLink(social_page_id=self.page.id, music_artist_id=5))
        core.db.session.commit()
        token = self.token()
        with patch.object(core, 'music_artist_catalog', side_effect=core.requests.Timeout()):
            self.assertEqual(self.post(token, artist_id=6).status_code, 303)
            self.assertEqual(core.db.session.get(core.PageMusicLink, self.page.id).music_artist_id, 5)
        with patch.object(core, 'suite_profile_choices', return_value=(self.owner_artists, self.owner_channels, [])), \
             patch.object(core, 'music_artist_catalog', return_value=[]):
            html = self.client.get('/@page').get_data(as_text=True)
        self.assertIn('nicht gefunden', html)
        self.assertNotIn('&#47;SALMUSIC/artists/', html)
        self.assertNotIn('&#47;SALVideos/channel/', html)

    def test_video_outage_keeps_music_link_only(self):
        catalog, detail = Mock(), Mock()
        catalog.json.return_value = self.artists
        detail.json.return_value = {'id': 5, 'tracks': []}
        with patch.dict(os.environ, {'SAL_MUSIC_API_URL': 'http://music', 'SAL_MUSIC_API_KEY': 'key',
                                     'SAL_VIDEO_INTERNAL_URL': 'http://video'}), \
             patch.object(core.requests, 'get', side_effect=[catalog, detail, core.requests.Timeout()]):
            artist, channel, errors = core.admin_page_music_profile(5)
        self.assertEqual(artist['id'], 5)
        self.assertIsNone(channel)
        self.assertTrue(errors)

    def test_fanpage_choices_use_admin_links_only_for_owned_pages(self):
        second = core.User(username='second', nickname='second', display_name='Second', password_hash='x',
                           is_page=True, owner_id=self.owner.id)
        foreign = core.User(username='foreign', nickname='foreign', display_name='Foreign', password_hash='x',
                            is_page=True, owner_id=self.admin.id)
        core.db.session.add_all([second, foreign])
        core.db.session.flush()
        core.db.session.add_all([
            core.PageMusicLink(social_page_id=self.page.id, music_artist_id=5),
            core.PageMusicLink(social_page_id=second.id, music_artist_id=6),
            core.PageMusicLink(social_page_id=foreign.id, music_artist_id=99),
        ])
        core.db.session.commit()
        self.login(self.owner.id)
        catalog = self.artists + [{'id': 6, 'name': 'No Channel', 'video_channel_id': None}]
        with patch.object(core, 'music_artist_catalog', return_value=catalog) as lookup:
            response = self.client.get('/api/profile/fanpage-choices')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers['Cache-Control'], 'no-store')
        self.assertEqual(response.get_json()['warnings'], [])
        lookup.assert_called_once_with()
        pages = {item['id']: item for item in response.get_json()['pages']}
        self.assertEqual(set(pages), {self.page.id, second.id})
        self.assertEqual((pages[self.page.id]['music_artist_id'], pages[self.page.id]['video_channel_id']), (5, 7))
        self.assertEqual((pages[second.id]['music_artist_id'], pages[second.id]['video_channel_id']), (6, None))
        selection = core.db.session.get(core.SuiteProfileSelection, self.page.id)
        self.assertEqual((selection.music_artist_id, selection.video_channel_id), (2, 3))

        core.db.session.delete(core.db.session.get(core.PageMusicLink, self.page.id))
        core.db.session.delete(core.db.session.get(core.PageMusicLink, second.id))
        core.db.session.commit()
        self.login(self.page.id)
        with patch.object(core, 'music_artist_catalog') as lookup:
            pages = self.client.get('/api/profile/fanpage-choices').get_json()['pages']
        lookup.assert_not_called()
        page = next(item for item in pages if item['id'] == self.page.id)
        self.assertEqual((page['music_artist_id'], page['video_channel_id']), (2, 3))

    def test_fanpage_choices_remain_selectable_when_catalog_unavailable_or_invalid(self):
        second = core.User(username='second', nickname='second', display_name='Second', password_hash='x',
                           is_page=True, owner_id=self.owner.id)
        foreign = core.User(username='foreign', nickname='foreign', display_name='Foreign', password_hash='x',
                            is_page=True, owner_id=self.admin.id)
        core.db.session.add_all([second, foreign])
        core.db.session.flush()
        core.db.session.add(core.SuiteProfileSelection(social_user_id=second.id, music_artist_id=11, video_channel_id=12))
        core.db.session.add(core.PageMusicLink(social_page_id=self.page.id, music_artist_id=5))
        core.db.session.commit()
        self.login(self.owner.id)
        for outcome, warning in ((core.requests.Timeout(), 'SAL Music'), ([], 'nicht gefunden'),
                                 ([{'id': 5, 'name': 'Bad', 'video_channel_id': '7'}], 'ungültig'),
                                 ([{'id': 5, 'name': 'Missing channel'}], 'ungültig')):
            with self.subTest(outcome=outcome):
                kwargs = {'side_effect': outcome} if isinstance(outcome, Exception) else {'return_value': outcome}
                with patch.object(core, 'music_artist_catalog', **kwargs):
                    response = self.client.get('/api/profile/fanpage-choices')
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.headers['Cache-Control'], 'no-store')
                data = response.get_json()
                self.assertEqual(len(data['warnings']), 1)
                self.assertIn(warning, data['warnings'][0])
                pages = {item['id']: item for item in data['pages']}
                self.assertEqual(set(pages), {self.page.id, second.id})
                self.assertEqual((pages[self.page.id]['music_artist_id'], pages[self.page.id]['video_channel_id']), (5, None))
                self.assertEqual((pages[second.id]['music_artist_id'], pages[second.id]['video_channel_id']), (11, 12))
                self.assertEqual(self.client.post('/api/profile/fanpage-select', data={
                    'csrf_token': data['csrf_token'], 'page_id': foreign.id}).status_code, 403)
                self.assertEqual(self.client.post('/api/profile/fanpage-select', data={
                    'csrf_token': data['csrf_token'], 'page_id': self.page.id}).status_code, 200)
                self.login(self.owner.id)
        selection = core.db.session.get(core.SuiteProfileSelection, self.page.id)
        self.assertEqual((selection.music_artist_id, selection.video_channel_id), (2, 3))

    def test_fanpage_choices_resolve_valid_links_when_another_artist_is_missing(self):
        second = core.User(username='second', nickname='second', display_name='Second', password_hash='x',
                           is_page=True, owner_id=self.owner.id)
        core.db.session.add(second)
        core.db.session.flush()
        core.db.session.add_all([core.PageMusicLink(social_page_id=self.page.id, music_artist_id=5),
                                 core.PageMusicLink(social_page_id=second.id, music_artist_id=6)])
        core.db.session.commit()
        self.login(self.owner.id)
        with patch.object(core, 'music_artist_catalog', return_value=self.artists):
            data = self.client.get('/api/profile/fanpage-choices').get_json()
        pages = {page['id']: page for page in data['pages']}
        self.assertEqual((pages[self.page.id]['music_artist_id'], pages[self.page.id]['video_channel_id']), (5, 7))
        self.assertEqual((pages[second.id]['music_artist_id'], pages[second.id]['video_channel_id']), (6, None))
        self.assertEqual(len(data['warnings']), 1)
        self.assertIn('Second', data['warnings'][0])


if __name__ == '__main__':
    unittest.main()
