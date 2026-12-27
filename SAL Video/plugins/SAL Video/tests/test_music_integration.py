import base64
import errno
import gc
import json
import os
import tempfile
import time
import unittest
from io import BytesIO
from pathlib import Path
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

import jwt
from fastapi import FastAPI
from fastapi import HTTPException
from fastapi.testclient import TestClient
from itsdangerous import TimestampSigner
from PIL import Image

os.environ["SAL_VIDEO_SESSION_SECRET"] = "test-video-session-secret"
os.environ["SAL_MUSIC_API_KEY"] = "test-platform-key"
original_mkdir = Path.mkdir


def safe_mkdir(path, *args, **kwargs):
    if path == Path("/data"):
        return None
    return original_mkdir(path, *args, **kwargs)


with patch.object(Path, "mkdir", safe_mkdir):
    import app as video


class MusicIntegrationTest(unittest.TestCase):
    def test_guest_invitation_from_chat_is_private_and_revoked_with_room(self):
        with video.database() as db:
            db.execute("INSERT INTO users (id,username,password_hash) VALUES (2,'guest','unused')")
            db.execute("INSERT INTO channel_live_chat(id,channel_id,user_id,body) VALUES (101,10,2,'Hallo')")
        self.assertEqual(self.client.post('/SALVideos/studio/live/guests').status_code, 200)
        self.assertEqual(self.client.post('/SALVideos/studio/live/guests/invite/101').status_code, 200)
        with video.database() as db:
            notification = db.execute('SELECT target_url FROM notifications WHERE user_id=2').fetchone()
        self.assertIsNotNone(notification)
        url = notification['target_url']
        self.assertEqual(self.client.get(url).status_code, 404)
        self.client.cookies.clear()
        session = base64.b64encode(json.dumps({'uid': 2}).encode())
        self.client.cookies.set('sal_video_session', TimestampSigner(video.SECRET).sign(session).decode(), path='/SALVideos')
        self.assertEqual(self.client.get(url).status_code, 200)
        self.assertIn('Einladung öffnen', self.client.get('/SALVideos/notifications').text)

    def test_guest_invitation_can_target_same_account_for_second_device(self):
        with video.database() as db:
            db.execute("INSERT INTO channel_live_chat(id,channel_id,user_id,body) VALUES (102,10,1,'Test')")
        self.assertEqual(self.client.post('/SALVideos/studio/live/guests').status_code, 200)
        self.assertEqual(self.client.post('/SALVideos/studio/live/guests/invite/102').status_code, 200)
        self.assertIn('Einladung öffnen', self.client.get('/SALVideos/notifications').text)

    def test_guest_room_invite_is_channel_bound_revocable_and_admin_only(self):
        response = self.client.post('/SALVideos/studio/live/guests')
        self.assertEqual(response.status_code, 200)
        data = response.json()
        from urllib.parse import parse_qs
        room_fragment = parse_qs(urlsplit(data['director']).fragment)
        self.assertLessEqual(len(room_fragment['director'][0]), 30)
        self.assertIn('no-store', response.headers['cache-control'])
        self.assertEqual(self.client.get(data['invite']).status_code, 200)
        self.assertIn('scene=1', data['obs'])
        self.assertEqual(self.client.get(data['invite'].replace('/10/', '/11/')).status_code, 404)
        self.assertEqual(self.client.post('/SALVideos/studio/live/guests/close').status_code, 200)
        self.assertEqual(self.client.get(data['invite']).status_code, 404)
        self.client.cookies.clear()
        self.assertEqual(self.client.post('/SALVideos/studio/live/guests').status_code, 401)

    def test_live_embed_requires_public_stream_and_supports_chat_choice(self):
        with video.database() as db:
            db.execute("INSERT INTO channel_live_settings(channel_id,title,enabled,live_public) VALUES (10,'Live',1,1)")
        plain = self.client.get('/SALVideos/live/10/embed')
        self.assertEqual(plain.status_code, 200)
        self.assertIn('frame-ancestors *', plain.headers['content-security-policy'])
        self.assertIn('.live-watch-layout>.live-chat{display:none}', plain.text)
        with_chat = self.client.get('/SALVideos/live/10/embed?chat=1')
        self.assertIn('.live-watch-layout>.live-chat{display:flex}', with_chat.text)
        self.assertIn('data-overlay-toggle', with_chat.text)
        with video.database() as db:
            db.execute('UPDATE channel_live_settings SET live_public=0 WHERE channel_id=10')
        self.assertEqual(self.client.get('/SALVideos/live/10/embed').status_code, 404)

    def test_restream_target_is_channel_bound_and_rejects_other_hosts(self):
        calls = []
        def fake_request(method, path, payload=None):
            calls.append((method, path, payload))
            return [] if method == 'GET' else {}
        with patch.dict(os.environ, {'SAL_MEDIA_AUTH_KEY': 'internal-test-secret'}), patch.object(video, 'restream_request', side_effect=fake_request):
            bad = self.client.post('/SALVideos/studio/live/restream', data={'name':'Bad', 'address':'rtmp://localhost/live/key'})
            self.assertEqual(bad.status_code, 422)
            good = self.client.post('/SALVideos/studio/live/restream', data={'name':'YouTube', 'address':'rtmps://a.rtmp.youtube.com/live2/test-key'})
            self.assertEqual(good.status_code, 200)
            self.assertIn('/video-10/index.m3u8', calls[-1][2]['input'][0]['address'])
            split = self.client.post('/SALVideos/studio/live/restream', data={'name':'Split', 'address':'rtmp://a.rtmp.youtube.com/live2/', 'stream_key':'example-key'})
            self.assertEqual(split.status_code, 200)
            self.assertEqual(calls[-1][2]['output'][0]['address'], 'rtmp://a.rtmp.youtube.com/live2/example-key')
            self.assertEqual(self.client.post('/SALVideos/studio/live/restream', data={'name':'Bad', 'address':'rtmp://a.rtmp.youtube.com/live2?x=1', 'stream_key':'abc'}).status_code, 422)
            with video.database() as db:
                process_id = db.execute('SELECT id FROM channel_restream_targets WHERE channel_id=10').fetchone()[0]
            self.assertEqual(self.client.post('/SALVideos/studio/live/restream/' + process_id, data={'command':'start'}).status_code, 200)
            self.client.cookies.clear()
            self.assertIn(self.client.post('/SALVideos/studio/live/restream/' + process_id, data={'command':'stop'}).status_code, (401, 403))

    def test_live_chat_media_is_bounded_and_only_visible_when_authorized(self):
        with video.database() as db:
            db.execute("INSERT INTO channel_live_settings(channel_id,title,enabled,live_public) VALUES (10,'Live',1,1)")
        image = BytesIO()
        Image.new('RGB', (8, 8), 'red').save(image, 'PNG')
        with patch.object(video, 'music_label_data', return_value=[{'id': 1}]):
            response = self.client.post('/SALVideos/api/live/10/chat', data={'body': 'Hallo 😀'}, files={'media': ('test.png', image.getvalue(), 'image/png')})
            self.assertEqual(response.status_code, 200)
            message = self.client.get('/SALVideos/api/live/10/chat').json()['messages'][0]
            self.assertEqual(message['username'], 'Artist')
            self.assertTrue(message['is_label'])
            self.assertEqual(self.client.get(message['media_url']).headers['content-type'], 'image/jpeg')
        bad = self.client.post('/SALVideos/api/live/10/chat', files={'media': ('bad.mp4', b'not video', 'video/mp4')})
        self.assertEqual(bad.status_code, 422)
        with video.database() as db:
            db.execute('UPDATE channel_live_settings SET live_public=0 WHERE channel_id=10')
        self.client.cookies.clear()
        self.assertIn(self.client.get(message['media_url']).status_code, (401, 403, 404))

    def test_webcam_token_is_admin_only_short_lived_and_channel_bound(self):
        with patch.dict(os.environ, {'SAL_MEDIA_AUTH_KEY': 'internal-test-secret'}):
            response = self.client.post('/SALVideos/studio/live/webcam-token')
            self.assertEqual(response.status_code, 200)
            token = response.json()['token']
            headers = {'authorization': 'Bearer internal-test-secret'}
            endpoint = '/SALVideos/internal/live/authorize'
            self.assertEqual(self.client.post(endpoint, headers=headers, json={'path': 'video-10', 'token': token}).status_code, 200)
            self.assertEqual(self.client.post(endpoint, headers=headers, json={'path': 'video-11', 'token': token}).status_code, 401)
            expired = jwt.encode({'sub': '10', 'aud': 'sal-video-webcam', 'iat': int(time.time()) - 600, 'exp': int(time.time()) - 1, 'jti': 'test'}, video.SECRET, algorithm='HS256')
            self.assertEqual(self.client.post(endpoint, headers=headers, json={'path': 'video-10', 'token': expired}).status_code, 401)
            self.client.cookies.clear()
            self.assertEqual(self.client.post('/SALVideos/studio/live/webcam-token').status_code, 401)

    def test_short_can_link_only_same_channel_normal_video_and_hides_private(self):
        short_id = 'b' * 32
        with video.database() as db:
            db.execute('INSERT INTO videos(id,channel_id,filename,title,is_short,visibility) VALUES (?,?,?,?,1,?)', (short_id, 10, 'short.mp4', 'Short', 'public'))
        response = self.client.post(f'/SALVideos/studio/shorts/{short_id}/related', data={'video_id': 'a' * 32}, follow_redirects=False)
        self.assertEqual(response.status_code, 303)
        self.assertIn('/watch/' + 'a' * 32, self.client.get('/SALVideos/shorts').text)
        self.assertEqual(self.client.post(f'/SALVideos/studio/shorts/{short_id}/related', data={'video_id': short_id}).status_code, 422)
        with video.database() as db:
            db.execute("UPDATE videos SET visibility='private' WHERE id=?", ('a' * 32,))
        self.assertNotIn('/watch/' + 'a' * 32, self.client.get('/SALVideos/shorts').text)
        self.client.cookies.clear()
        self.assertIn(self.client.post(f'/SALVideos/studio/shorts/{short_id}/related', data={'video_id': ''}).status_code, (401, 403, 404))

    def test_channel_sharing_metadata_uses_alias_and_image_fallbacks(self):
        profile = {'id': 7, 'name': 'Artist', 'tracks': [], 'profile_image_filename': 'b' * 32 + '.webp'}
        with patch.dict(os.environ, {'SAL_SUITE_URL': 'https://example.local'}), patch.object(video, 'linked_music_profile', return_value=profile):
            response = self.client.get('/SALVideos/@artist', headers={'host': 'example.local', 'x-sal-direct-alias': 'video', 'x-forwarded-proto': 'https'})
            self.assertIn('property="og:title" content="Artist - SAL Videos"', response.text)
            self.assertIn('property="og:type" content="website"', response.text)
            self.assertIn('property="og:url" content="https://example.local/@artist"', response.text)
            self.assertIn('property="og:image" content="https://example.local/SALMusic/media/' + profile['profile_image_filename'], response.text)
        with video.database() as db:
            db.execute('DELETE FROM music_artist_channels WHERE channel_id=10')
        with patch.dict(os.environ, {'SAL_SUITE_URL': 'https://example.local'}):
            response = self.client.get('/SALVideos/@artist')
            self.assertIn('property="og:image" content="https://example.local/SALVideos/social-logo.png"', response.text)
            image = self.client.get('/SALVideos/social-logo.png')
            self.assertEqual(image.status_code, 200)
            self.assertEqual(image.headers['content-type'], 'image/png')
            image_name = 'a' * 32 + '.jpg'
            (video.DATA / 'images').mkdir(exist_ok=True)
            (video.DATA / 'images' / image_name).write_bytes(b'test image')
            with video.database() as db:
                db.execute('UPDATE channels SET avatar=? WHERE id=10', (image_name,))
            response = self.client.get('/SALVideos/@artist')
            self.assertIn('property="og:image" content="https://example.local/SALVideos/channels/10/avatar"', response.text)

    def test_live_studio_admin_drafts_are_channel_scoped(self):
        response = self.client.get('/SALVideos/studio/live')
        self.assertEqual(response.status_code, 200)
        self.assertIn('Öffentlicher Status', response.text)
        response = self.client.post('/SALVideos/studio/live', data={'title': 'Mein Stream', 'description': 'Test'}, follow_redirects=False)
        self.assertEqual(response.status_code, 303)
        with video.database() as db:
            settings = db.execute('SELECT title,enabled FROM channel_live_settings WHERE channel_id=10').fetchone()
            self.assertEqual((settings['title'], settings['enabled']), ('Mein Stream', 0))
        self.client.cookies.clear()
        self.assertEqual(self.client.get('/SALVideos/studio/live').status_code, 401)

    def test_live_key_visibility_and_channel_authorization(self):
        with patch.dict(os.environ, {'SAL_MEDIA_AUTH_KEY': 'internal-test-secret', 'SAL_SUITE_URL': 'https://example.local', 'SAL_VIDEO_WEBRTC_URL': ''}):
            self.client.post('/SALVideos/studio/live', data={'title': 'Mein Stream'})
            self.assertEqual(self.client.post('/SALVideos/studio/live/visibility', data={'visible': 1}).status_code, 422)
            created = self.client.post('/SALVideos/studio/live/key')
            self.assertEqual(created.status_code, 200)
            self.assertIn('https://example.local/media-webrtc/video-10/whip', created.text)
            import re
            key = re.search(r'Streamschlüssel<input readonly value="([^"]+)"', created.text).group(1)
            with video.database() as db:
                self.assertNotEqual(db.execute('SELECT stream_key_hash FROM channel_live_settings WHERE channel_id=10').fetchone()[0], key)
            headers = {'authorization': 'Bearer internal-test-secret'}
            path = '/SALVideos/internal/live/authorize'
            self.assertEqual(self.client.post(path, headers=headers, json={'path': 'video-10', 'token': key}).status_code, 200)
            self.assertEqual(self.client.post(path, headers=headers, json={'path': 'video-11', 'token': key}).status_code, 401)
            self.assertEqual(self.client.post(path, headers=headers, json={'path': 'video-10', 'action': 'read'}).status_code, 401)
            self.assertEqual(self.client.post('/SALVideos/studio/live/visibility', data={'visible': 1}, follow_redirects=False).status_code, 303)
            self.assertEqual(self.client.post(path, headers=headers, json={'path': 'video-10', 'action': 'read'}).status_code, 200)
            self.assertEqual(self.client.get('/SALVideos/live/10').status_code, 200)
            with patch.object(video, 'live_ready_paths', return_value=set()):
                self.assertNotIn('Jetzt live', self.client.get('/SALVideos/').text)
            with patch.object(video, 'live_ready_paths', return_value={'video-10'}):
                self.assertIn('Jetzt live', self.client.get('/SALVideos/').text)
                self.assertIn('Live ansehen', self.client.get('/SALVideos/@artist').text)
            self.client.post('/SALVideos/studio/live/key')
            self.assertEqual(self.client.post(path, headers=headers, json={'path': 'video-10', 'token': key}).status_code, 401)
            self.client.post('/SALVideos/studio/live/visibility', data={'visible': 0})
            self.assertEqual(self.client.get('/SALVideos/live/10').status_code, 404)
            self.assertEqual(self.client.post(path, headers=headers, json={'path': 'video-10', 'action': 'read'}).status_code, 401)
    def test_live_settings_table_is_created_for_existing_database(self):
        video.init_database()
        with video.database() as db:
            columns = {row['name'] for row in db.execute('PRAGMA table_info(channel_live_settings)')}
            self.assertTrue({'channel_id', 'stream_key_hash', 'enabled'} <= columns)
            self.assertIsNotNone(db.execute('SELECT id FROM channels WHERE id=10').fetchone())
    def test_channel_list_contains_statistics_and_saves_them_together(self):
        page = self.client.get('/SALVideos/admin?section=channel_list')
        self.assertIn('/admin/channels/10/statistics', page.text)
        self.assertIn('Zusätzliche Kanalaufrufe', page.text)
        response = self.client.post('/SALVideos/admin/channels/10/statistics', data={'subscribers': 7, 'views': 12}, follow_redirects=False)
        self.assertEqual(response.status_code, 303)
        self.assertIn('section=channel_list', response.headers['location'])
        with video.database() as db:
            channel = db.execute('SELECT subscriber_boost,view_boost FROM channels WHERE id=10').fetchone()
            self.assertEqual((channel['subscriber_boost'], channel['view_boost']), (7, 12))
        self.client.cookies.clear()
        self.assertIn(self.client.post('/SALVideos/admin/channels/10/statistics', data={'subscribers': 8, 'views': 13}).status_code, (401, 403))
    def test_channel_view_boost_is_admin_only_and_does_not_change_video_views(self):
        path = '/SALVideos/admin/channels/10/views'
        response = self.client.post(path, data={'views': 12}, follow_redirects=False)
        self.assertEqual(response.status_code, 303)
        self.assertIn('12 Aufrufe', self.client.get('/SALVideos/@artist').text)
        with video.database() as db:
            self.assertEqual(db.execute('SELECT view_boost FROM videos WHERE id=?', ('a' * 32,)).fetchone()[0], 0)
        self.client.cookies.clear()
        self.assertIn(self.client.post(path, data={'views': 25}, follow_redirects=False).status_code, (401, 403))
    def test_label_releases_are_grouped_and_artist_filterable(self):
        labels = [{'releases': [{'id': 1, 'title': 'First', 'artist_id': 7, 'artist_name': 'Alpha', 'album_id': None, 'release_type': 'single'},
                                {'id': 2, 'title': 'Second', 'artist_id': 8, 'artist_name': 'Beta', 'album_id': None, 'release_type': 'single'}]}]
        result = video.label_release_rows(labels)
        self.assertEqual(result.count('<h2>Singles</h2>'), 1)
        self.assertIn('data-release-artist="7"', result)
        self.assertIn('data-release-artist="8"', result)
        self.assertIn('class="release-artist">Alpha', result)
        self.assertIn('class="release-artist">Beta', result)
        self.assertIn('data-release-filter', result)
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        video.DATA = Path(self.temp.name)
        video.INFO_DIR = video.DATA / "info"
        video.init_database()
        with video.database() as db:
            db.execute("INSERT INTO users (id,username,password_hash) VALUES (1,'owner','unused')")
            db.execute("INSERT INTO channels (id,user_id,name,title,description,about) VALUES (10,1,'artist','Artist','','Video biography')")
            db.execute("INSERT INTO music_artist_channels (artist_id,channel_id) VALUES (7,10)")
            db.execute("INSERT INTO agency_artist_channels (artist_id,channel_id) VALUES (99,10)")
            db.execute("INSERT INTO videos (id,channel_id,filename,title,visibility) VALUES (?,?,?,?,?)",
                       ("a" * 32, 10, "example.mp4", "Official Video", "public"))
        wrapper = FastAPI()
        wrapper.mount("/SALVideos", video.app)
        self.client = TestClient(wrapper, base_url="https://testserver", headers={"origin": "https://testserver"})
        session = base64.b64encode(json.dumps({"uid": 1, "channel_id": 10, "admin_until": int(time.time()) + 600}).encode())
        cookie = TimestampSigner(video.SECRET).sign(session).decode()
        self.client.cookies.set("sal_video_session", cookie, path="/SALVideos")

    def tearDown(self):
        self.client.close()
        gc.collect()
        self.temp.cleanup()

    def test_mobile_navigation_is_available_for_visitors(self):
        response = self.client.get('/SALVideos/')
        self.assertEqual(response.status_code, 200)
        self.assertIn('class="video-mobile-menu-toggle"', response.text)
        self.assertIn('id="video-mobile-sidebar"', response.text)
        self.assertIn('aria-controls="video-mobile-sidebar"', response.text)
        self.assertIn('video-menu-open', response.text)

    def test_home_and_recommendations_show_video_statistics(self):
        other = 'b' * 32
        with video.database() as db:
            db.execute("INSERT INTO videos (id,channel_id,filename,title,visibility,view_boost,like_boost) VALUES (?,10,'b.mp4','Another video','public',7,3)", (other,))
            db.execute("INSERT INTO video_reactions (video_id,user_id,value) VALUES (?,1,-1)", (other,))
            db.execute("INSERT INTO video_comments (video_id,user_id,body) VALUES (?,1,'Hello')", (other,))
        for path in ('/SALVideos/', '/SALVideos/watch/' + 'a' * 32):
            response = self.client.get(path)
            self.assertEqual(response.status_code, 200)
            self.assertIn('aria-label="7 Aufrufe"', response.text)
            self.assertIn('aria-label="3 Likes"', response.text)
            self.assertIn('aria-label="1 Dislikes"', response.text)
            self.assertIn('aria-label="1 Kommentare"', response.text)

    def test_youtube_import_jobs_download_and_skip_duplicates(self):
        from types import SimpleNamespace
        from unittest.mock import patch
        source_id = 'abcdefghijk'
        self.assertEqual(video.youtube_import_url('https://youtu.be/' + source_id, 'video'), 'https://www.youtube.com/watch?v=' + source_id)
        with self.assertRaises(HTTPException):
            video.youtube_import_url('https://youtube.com.evil.example/watch?v=' + source_id, 'video')
        job_id = 'd' * 32
        with video.database() as db:
            db.execute("INSERT INTO youtube_import_jobs(id,user_id,channel_id,status) VALUES (?,1,10,'queued')", (job_id,))
        def download(args, **kwargs):
            output = args[args.index('--output') + 1].replace('.%(ext)s', '')
            Path(output + '.mp4').write_bytes(b'local video')
            Path(output + '.info.json').write_text(json.dumps({'title':'Imported title','description':'Imported description','tags':['one','two']}), encoding='utf8')
            return SimpleNamespace(returncode=0, stdout='')
        with patch.object(video.subprocess, 'run', side_effect=download), patch.object(video, 'generate_thumbnails'):
            video.run_youtube_import(job_id, 'https://www.youtube.com/watch?v=' + source_id, 'video', 10)
        with video.database() as db:
            row = db.execute('SELECT * FROM videos WHERE youtube_id=?', (source_id,)).fetchone()
            self.assertEqual((row['title'], row['description'], row['visibility']), ('Imported title', 'Imported description', 'private'))
            self.assertEqual(json.loads(row['tags']), ['one', 'two'])
            self.assertTrue((video.DATA / 'videos' / row['filename']).is_file())
        status = self.client.get('/SALVideos/api/youtube-import/' + job_id).json()
        self.assertEqual((status['status'], status['imported']), ('completed', 1))
        with patch.object(video.subprocess, 'run', side_effect=AssertionError('duplicate downloaded')):
            video.run_youtube_import(job_id, 'https://www.youtube.com/watch?v=' + source_id, 'video', 10)
        self.assertEqual(self.client.get('/SALVideos/api/youtube-import/' + job_id).json()['skipped'], 1)
        self.assertEqual(self.client.post('/SALVideos/api/youtube-import', data={'kind':'video','url':'https://example.com/'}).status_code, 422)

    def test_home_displays_video_and_short_statistics_and_german_date(self):
        video_id = 'a' * 32
        short_id = 'e' * 32
        with video.database() as db:
            db.execute("UPDATE videos SET created_at='2026-01-31 13:15:00',published_at='2026-01-31 13:15:00',like_boost=2,view_boost=3 WHERE id=?", (video_id,))
            db.execute("INSERT INTO videos(id,channel_id,filename,title,visibility,is_short,created_at,published_at) VALUES (?,10,'short.mp4','Short Stat','public',1,'2026-01-31 13:15:00','2026-01-31 13:15:00')", (short_id,))
            for item in (video_id, short_id):
                db.execute('INSERT INTO video_reactions(video_id,user_id,value) VALUES (?,1,1)', (item,))
                db.execute('INSERT INTO video_reactions(video_id,user_id,value) VALUES (?,2,-1)', (item,))
                db.execute("INSERT INTO video_comments(video_id,user_id,body) VALUES (?,1,'Hello')", (item,))
        html = self.client.get('/SALVideos/').text
        self.assertEqual(html.count('31.01.2026'), 2)
        self.assertIn('&#128077; 3', html)
        self.assertIn('&#128077; 1', html)
        self.assertEqual(html.count('&#128078; 1'), 2)
        self.assertEqual(html.count('&#128172; 1'), 2)
        self.assertIn('3 Aufrufe', html)

    def test_youtube_import_script_is_served_for_the_dialog(self):
        page = self.client.get('/SALVideos/')
        self.assertIn('id="youtube-import-dialog"', page.text)
        self.assertIn('src="/SALVideos/youtube-import.js"', page.text)
        script = self.client.get('/SALVideos/youtube-import.js')
        self.assertEqual(script.status_code, 200)
        self.assertIn('javascript', script.headers['content-type'])
        self.assertIn("open('video')", script.text)
        self.assertIn("open('channel')", script.text)

    def test_short_feed_votes_and_comments_use_existing_video_interactions(self):
        short_id = 'e' * 32
        with video.database() as db:
            db.execute("INSERT INTO videos(id,channel_id,filename,title,visibility,is_short,like_boost) VALUES (?,10,'short.mp4','Short','public',1,2)", (short_id,))
        feed = self.client.get('/SALVideos/shorts')
        self.assertIn('data-short-vote="1"', feed.text)
        self.assertIn('data-short-comments', feed.text)
        self.assertEqual(self.client.get('/SALVideos/short-interactions.js').status_code, 200)
        headers = {'accept': 'application/json'}
        vote = self.client.post('/SALVideos/interactions/video/' + short_id + '/vote', data={'value': 1}, headers=headers)
        self.assertEqual(vote.json(), {'likes': 3, 'dislikes': 0, 'selected': 1})
        vote = self.client.post('/SALVideos/interactions/video/' + short_id + '/vote', data={'value': -1}, headers=headers)
        self.assertEqual(vote.json(), {'likes': 2, 'dislikes': 1, 'selected': -1})
        result = self.client.post('/SALVideos/watch/' + short_id + '/comments', data={'body': 'Test comment'}, headers=headers)
        self.assertEqual(result.status_code, 200)
        comments = self.client.get('/SALVideos/api/shorts/' + short_id + '/comments').json()['comments']
        self.assertEqual(comments[0]['body'], 'Test comment')
        parent = comments[0]['id']
        reply = self.client.post('/SALVideos/watch/' + short_id + '/comments', data={'body': 'Reply', 'parent_id': parent}, headers=headers)
        self.assertEqual(reply.status_code, 200)
        self.assertEqual(self.client.get('/SALVideos/api/shorts/' + short_id + '/comments').json()['comments'][1]['parent_id'], parent)
        self.assertIn('short-comment-panel', feed.text)
        self.assertIn('data-short-comment-form', feed.text)
        self.assertNotIn(short_id, self.client.get('/SALVideos/watch/' + 'a'*32).text)

        self.assertEqual(self.client.get('/SALVideos/api/shorts/' + 'a'*32 + '/comments').status_code, 404)
        with video.database() as db:
            db.execute("UPDATE videos SET visibility='private' WHERE id=?", (short_id,))
        self.assertEqual(self.client.get('/SALVideos/api/shorts/' + short_id + '/comments').status_code, 404)

    def test_publish_import_with_maximum_multiline_description(self):
        video_id = 'a' * 32
        description = ('line\n' * 1000)
        self.assertEqual(len(description), 5000)
        response = self.client.post('/SALVideos/api/videos/' + video_id + '/details', files={
            'title': (None, 'Christmas'), 'description': (None, description.replace('\n', '\r\n')),
            'visibility': (None, 'public'), 'thumbnail': (None, ''), 'tags': (None, 'music, christmas')})
        self.assertEqual(response.status_code, 200)
        with video.database() as db:
            row = db.execute('SELECT description,visibility FROM videos WHERE id=?', (video_id,)).fetchone()
            self.assertEqual(row['description'], description)
            self.assertEqual(row['visibility'], 'public')
        invalid = self.client.post('/SALVideos/api/videos/' + video_id + '/details', data={'title': 'Christmas', 'description': 'x' * 5001, 'visibility': 'public'})
        self.assertEqual(invalid.status_code, 422)
        self.assertIn('5000', invalid.json()['detail'])

    def test_posts_and_podcasts_are_scoped_to_the_active_channel(self):
        post = self.client.post('/SALVideos/studio/posts', data={'body':'A channel update'}, follow_redirects=False)
        self.assertEqual(post.status_code, 303)
        self.assertIn('A channel update', self.client.get('/SALVideos/@artist?view=posts').text)
        episode = 'a' * 32
        created = self.client.post('/SALVideos/studio/podcasts', data={'title':'My podcast', 'description':'Description', 'visibility':'public', 'videos':episode}, follow_redirects=False)
        self.assertEqual(created.status_code, 303)
        self.assertIn('My podcast', self.client.get('/SALVideos/studio?tab=podcasts').text)
        self.assertIn('My podcast', self.client.get('/SALVideos/@artist?view=podcasts').text)
        self.assertIn('Official Video', self.client.get(created.headers['location'].replace('/studio/podcasts/', '/podcasts/')).text)
        self.assertIn('Podcast bearbeiten', self.client.get(created.headers['location']).text)
        other = self.client.post('/SALVideos/studio/podcasts', data={'title':'Invalid','visibility':'public','videos':'f'*32})
        self.assertEqual(other.status_code, 422)
        watch = self.client.get('/SALVideos/watch/' + episode)
        self.assertIn('data-recommend-filter="similar"', watch.text)
        self.assertIn('data-recommend-filter="channel"', watch.text)

    def test_podcast_popup_is_available_from_menu_and_studio(self):
        page = self.client.get('/SALVideos/studio?tab=podcasts')
        self.assertEqual(page.status_code, 200)
        self.assertGreaterEqual(page.text.count('data-podcast-create'), 2)
        self.assertIn('id="podcast-create-dialog"', page.text)
        script = self.client.get('/SALVideos/podcast-popup.js')
        self.assertEqual(script.status_code, 200)
        self.assertIn('showModal()', script.text)
        self.assertIn('form[action$', script.text)

    def test_podcast_playlist_import_and_episode_upload_assignment(self):
        from types import SimpleNamespace
        playlist_id = 'PL1234567890abc'
        self.assertEqual(video.youtube_import_url('https://www.youtube.com/playlist?list=' + playlist_id, 'playlist'), 'https://www.youtube.com/playlist?list=' + playlist_id)
        with video.database() as db:
            db.execute("INSERT INTO podcasts(id,channel_id,title) VALUES (9,10,'Podcast')")
            db.execute("UPDATE videos SET youtube_id='abcdefghijk' WHERE id=?", ('a'*32,))
            db.execute("INSERT INTO youtube_import_jobs(id,user_id,channel_id,status) VALUES (?,1,10,'queued')", ('d'*32,))
        def execute(args, **kwargs):
            if '--flat-playlist' in args:
                return SimpleNamespace(stdout=json.dumps({'title':'Imported podcast','description':'Podcast details','entries':[{'id':'abcdefghijk'}, {'id':'lmnopqrstuv'}]}), returncode=0)
            output = args[args.index('--output') + 1].replace('.%(ext)s','')
            Path(output + '.mp4').write_bytes(b'local file')
            Path(output + '.info.json').write_text(json.dumps({'title':'Episode','description':'Details','tags':['tag']}), encoding='utf8')
            return SimpleNamespace(stdout='', returncode=0)
        with patch.object(video.subprocess,'run',side_effect=execute), patch.object(video,'generate_thumbnails'):
            video.run_youtube_import('d'*32, 'https://www.youtube.com/playlist?list='+playlist_id, 'playlist', 10, 9, True)
        with video.database() as db:
            self.assertEqual(db.execute('SELECT title FROM podcasts WHERE id=9').fetchone()[0], 'Imported podcast')
            rows = db.execute('SELECT v.youtube_id,v.title,v.tags FROM podcast_episodes e JOIN videos v ON v.id=e.video_id WHERE e.podcast_id=9 ORDER BY e.position').fetchall()
            self.assertEqual([r['youtube_id'] for r in rows], ['abcdefghijk','lmnopqrstuv'])
            self.assertEqual(json.loads(rows[1]['tags']), ['tag'])
        self.assertEqual(self.client.post('/SALVideos/api/podcasts/9/episodes',data={'video_id':'a'*32}).status_code,200)
        self.assertEqual(self.client.post('/SALVideos/api/podcasts/999/episodes',data={'video_id':'a'*32}).status_code,404)
        form = self.client.get('/SALVideos/studio/podcasts/9').text
        self.assertIn('data-podcast-files', form)
        self.assertIn('data-podcast-youtube', form)

    def test_podcast_cover_is_uploaded_and_visible_for_public_podcast(self):
        image = BytesIO()
        Image.new('RGB',(16,16),(255,0,0)).save(image,format='PNG')
        with video.database() as db:
            db.execute("INSERT INTO podcasts(id,channel_id,title,visibility) VALUES (9,10,'Cover podcast','public')")
        result = self.client.post('/SALVideos/api/podcasts/9/cover', files={'image':('cover.png',image.getvalue(),'image/png')})
        self.assertEqual(result.status_code,200)
        self.assertEqual(self.client.get('/SALVideos/podcasts/9/cover').status_code,200)
        self.assertIn('/SALVideos/podcasts/9/cover', self.client.get('/SALVideos/@artist?view=podcasts').text)
        self.assertEqual(self.client.post('/SALVideos/api/podcasts/9/cover',files={'image':('bad.png',b'bad','image/png')}).status_code,422)

    def test_podcast_new_episodes_can_be_added_at_top(self):
        first, second = 'a'*32, 'f'*32
        with video.database() as db:
            db.execute("INSERT INTO podcasts(id,channel_id,title,add_position) VALUES (9,10,'Ordered','top')")
            db.execute("INSERT INTO videos(id,channel_id,filename,title,visibility) VALUES (?,10,'second.mp4','Second','public')", (second,))
            db.execute('INSERT INTO podcast_episodes(podcast_id,video_id,position) VALUES (9,?,0)', (first,))
        result = self.client.post('/SALVideos/api/podcasts/9/episodes',data={'video_id':second})
        self.assertEqual(result.status_code,200)
        with video.database() as db:
            ids = [row['video_id'] for row in db.execute('SELECT video_id FROM podcast_episodes WHERE podcast_id=9 ORDER BY position')]
        self.assertEqual(ids,[second,first])

    def test_create_menu_contains_short_upload_button(self):
        page = self.client.get('/SALVideos/')
        self.assertIn('id="open-short-upload"', page.text)
        self.assertIn('Short Video hochladen', page.text)
        self.assertIn('id="upload-dialog"', page.text)
        self.assertIn("openUpload(true)", (Path(video.__file__).parent / 'ui.js').read_text(encoding='utf8'))

    def test_shorts_upload_duration_and_public_visibility(self):
        from types import SimpleNamespace
        fake_mp4 = b"\x00\x00\x00\x18ftypisom" + b"x" * 32
        with patch.object(video.subprocess, "run", return_value=SimpleNamespace(returncode=0, stdout="181.0")):
            rejected = self.client.post("/SALVideos/api/videos/upload?ext=mp4&short=1", content=fake_mp4)
        self.assertEqual(rejected.status_code, 422)
        self.assertEqual(list((video.DATA / "videos").glob("*")), [])
        with patch.object(video.subprocess, "run", return_value=SimpleNamespace(returncode=0, stdout="180.0")), patch.object(video, "generate_thumbnails"):
            accepted = self.client.post("/SALVideos/api/videos/upload?ext=mp4&short=1", content=fake_mp4)
        self.assertEqual(accepted.status_code, 200)
        video_id = accepted.json()["id"]
        self.assertIn(video_id, self.client.get("/SALVideos/studio?tab=shorts").text)
        self.assertNotIn(video_id, self.client.get("/SALVideos/shorts").text)
        with video.database() as db:
            db.execute("UPDATE videos SET title='Public Short',visibility='public' WHERE id=?", (video_id,))
        self.assertIn("Public Short", self.client.get("/SALVideos/shorts").text)
        self.assertIn("Public Short", self.client.get("/SALVideos/@artist?view=shorts").text)
        self.assertIn("Public Short", self.client.get("/SALVideos/").text)
        self.assertNotIn(video_id, self.client.get("/SALVideos/studio?tab=videos").text)

    def test_agency_artist_video_catalog_checks_scoped_token_and_link_on_save(self):
        secret = "test-video-sso-secret"
        token = jwt.encode({"iss": "sal-agency", "aud": "sal-videos-artist-content", "sub": "2",
                            "artist_id": 99, "exp": int(time.time()) + 60}, secret, algorithm="HS256")
        headers = {"Authorization": "Bearer " + token}
        path = "/SALVideos/internal/agency/artists/99/videos"
        private_id, foreign_id = "b" * 32, "c" * 32
        with video.database() as db:
            db.execute("INSERT INTO users (id,username,password_hash) VALUES (2,'other','unused')")
            db.execute("INSERT INTO channels (id,user_id,name,title) VALUES (11,2,'other','Other')")
            db.execute("INSERT INTO videos (id,channel_id,filename,title,visibility) VALUES (?,?,?,?,?)",
                       (private_id, 10, "private.mp4", "Private", "private"))
            db.execute("INSERT INTO videos (id,channel_id,filename,title,visibility) VALUES (?,?,?,?,?)",
                       (foreign_id, 11, "other.mp4", "Other", "private"))
        with patch.dict(os.environ, {"SAL_VIDEO_SSO_SECRET": secret}):
            self.assertEqual(self.client.get(path).status_code, 403)
            self.assertEqual(self.client.get(path.replace("/99/", "/98/"), headers=headers).status_code, 403)
            admin_token = jwt.encode({"iss": "sal-agency", "aud": "sal-videos-admin", "sub": "2",
                                      "artist_id": 99, "exp": int(time.time()) + 60}, secret, algorithm="HS256")
            self.assertEqual(self.client.get(path, headers={"Authorization": "Bearer " + admin_token}).status_code, 403)
            listing = self.client.get(path, headers=headers)
            self.assertEqual(listing.status_code, 200)
            self.assertEqual({v["id"] for v in listing.json()["videos"]}, {"a" * 32, private_id})
            self.assertEqual(self.client.get(path + "/" + private_id, headers=headers).json()["title"], "Private")
            self.assertEqual(self.client.get(path + "/" + foreign_id, headers=headers).status_code, 404)
            data = {"channel_id": 10, "title": "Updated", "description": "Description", "visibility": "public"}
            self.assertEqual(self.client.post(path + "/" + foreign_id, data=data, headers=headers).status_code, 404)
            self.assertEqual(self.client.post(path + "/" + private_id, data={**data, "visibility": "bad"}, headers=headers).status_code, 422)
            self.assertEqual(self.client.post(path + "/" + private_id, data=data, headers=headers).status_code, 200)
            with video.database() as db:
                changed = db.execute("SELECT title,visibility FROM videos WHERE id=?", (private_id,)).fetchone()
                self.assertEqual((changed["title"], changed["visibility"]), ("Updated", "public"))
                db.execute("UPDATE agency_artist_channels SET channel_id=11 WHERE artist_id=99")
            self.assertEqual(self.client.post(path + "/" + private_id, data=data, headers=headers).status_code, 409)
            with video.database() as db:
                db.execute("DELETE FROM agency_artist_channels WHERE artist_id=99")
            self.assertEqual(self.client.get(path, headers=headers).status_code, 409)

    def test_suite_sso_keeps_direct_alias(self):
        with patch.dict(os.environ, {"SAL_VIDEO_SSO_SECRET": "test-sso-secret", "SAL_SUITE_URL": "https://suite.example.test"}):
            with TestClient(video.app, base_url="https://video.example.test", follow_redirects=False) as visitor:
                start = visitor.get("/sso/start", headers={"X-SAL-Direct-Alias": "video"})
                query = parse_qs(urlsplit(start.headers["location"]).query)
                self.assertEqual(query["alias"], ["video.example.test"])
                session = visitor.cookies.get("sal_video_session")
                visitor.cookies.clear()
                visitor.cookies.set("sal_video_session", session, path="/")
                now = int(time.time())
                signed = jwt.encode({"sub": "1234", "name": "alias", "state": query["state"][0],
                                     "iss": "sal-agency", "aud": "sal-videos", "iat": now, "exp": now + 60},
                                    "test-sso-secret", algorithm="HS256")
                self.assertEqual(visitor.get("/sso/callback", params={"token": signed}).status_code, 303)

    def test_agency_admin_can_assign_and_unlink_another_accounts_channel(self):
        secret = "test-video-sso-secret"
        with video.database() as db:
            db.execute("INSERT INTO agency_accounts VALUES (2,1)")
            db.execute("INSERT INTO users (id,username,password_hash) VALUES (2,'other','unused')")
            db.execute("INSERT INTO channels (id,user_id,name,title) VALUES (11,2,'other','Other')")
        claims = {"iss": "sal-agency", "aud": "sal-videos-admin", "exp": int(time.time()) + 60, "sub": "2"}
        def headers(admin=False):
            payload = dict(claims)
            if admin:
                payload["channel_admin"] = True
            return {"Authorization": "Bearer " + jwt.encode(payload, secret, algorithm="HS256")}
        path = "/SALVideos/internal/agency/artist-channel"
        with patch.dict(os.environ, {"SAL_VIDEO_SSO_SECRET": secret}):
            data = {"artist_id": 99, "channel_id": 11, "owner_agency_id": 2}
            self.assertEqual(self.client.post(path, data=data, headers=headers()).status_code, 404)
            self.assertEqual(self.client.post(path, data=data, headers=headers(True)).status_code, 200)
            self.assertEqual(self.client.post(path + "/disconnect", data={"artist_id": 99, "owner_agency_id": 2},
                                              headers=headers()).status_code, 403)
            self.assertEqual(self.client.post(path + "/disconnect", data={"artist_id": 99, "owner_agency_id": 999},
                                              headers=headers(True)).status_code, 200)
        with video.database() as db:
            self.assertIsNone(db.execute("SELECT 1 FROM agency_artist_channels WHERE artist_id=99").fetchone())
            self.assertIsNotNone(db.execute("SELECT 1 FROM channels WHERE id=11").fetchone())

    def test_internal_channel_link_authenticates_without_browser_origin(self):
        secret = "test-video-sso-secret"
        claims = {"iss": "sal-agency", "aud": "sal-videos-admin", "exp": int(time.time()) + 60,
                  "sub": "2", "channel_admin": True}
        with patch.dict(os.environ, {"SAL_VIDEO_SSO_SECRET": secret}):
            with TestClient(video.app, base_url="https://testserver") as client:
                data = {"artist_id": 100, "channel_id": 10}
                self.assertEqual(client.post("/internal/agency/artist-channel", data=data).status_code, 403)
                response = client.post("/internal/agency/artist-channel", data=data,
                                       headers={"Authorization": "Bearer " + jwt.encode(claims, secret, algorithm="HS256")})
                self.assertEqual(response.status_code, 409)
                data["channel_id"] = 11
                with video.database() as db:
                    db.execute("INSERT INTO users (id,username,password_hash) VALUES (2,'other','unused')")
                    db.execute("INSERT INTO channels (id,user_id,name,title) VALUES (11,2,'other','Other')")
                self.assertEqual(client.post("/internal/agency/artist-channel", data=data,
                                             headers={"Authorization": "Bearer " + jwt.encode(claims, secret, algorithm="HS256")}).status_code, 200)
                self.assertEqual(client.post("/login", data={"username": "x", "password": "x"}).status_code, 403)

    def test_social_profile_only_returns_owned_channels_and_public_videos(self):
        with video.database() as db:
            db.execute("INSERT INTO agency_accounts VALUES (2,1)")
            db.execute("INSERT INTO users (id,username,password_hash) VALUES (2,'other','unused')")
            db.execute("INSERT INTO channels (id,user_id,name,title) VALUES (11,2,'other','Other')")
            db.execute("INSERT INTO channel_members (channel_id,user_id,role) VALUES (11,1,'admin')")
            db.execute("INSERT INTO videos (id,channel_id,filename,title,visibility) VALUES (?,?,?,?,?)",
                       ("b" * 32, 10, "private.mp4", "Private", "private"))
        url = "/SALVideos/internal/social-profile/2"
        self.assertEqual(self.client.get(url).status_code, 401)
        response = self.client.get(url, headers={"Authorization": "Bearer test-platform-key"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers["cache-control"], "no-store")
        channels = response.json()["channels"]
        self.assertEqual([item["id"] for item in channels], [10])
        self.assertEqual([item["title"] for item in channels[0]["videos"]], ["Official Video"])
        self.assertEqual(self.client.get("/SALVideos/internal/social-profile/3",
                         headers={"Authorization": "Bearer test-platform-key"}).json(), {"channels": []})
        linked = self.client.get("/SALVideos/internal/social-profile/2?linked_channel_id=11",
                                 headers={"Authorization": "Bearer test-platform-key"}).json()["channels"]
        self.assertEqual({item["id"] for item in linked}, {10, 11})

    def test_channel_uses_music_mapping_and_profile(self):
        profile = {
            "id": 7, "name": "Artist", "about_text": "Music biography",
            "profile_image_filename": "b" * 32 + ".webp",
            "banner_image_filename": "c" * 32 + ".webp",
            "tracks": [{"id": 5, "title": "Linked Song", "release_type": "single"}],
        }
        with patch.object(video, "linked_music_profile", return_value=profile) as fetch:
            page = self.client.get("/SALVideos/@artist?view=music")
            self.assertEqual(page.status_code, 200)
            self.assertIn("Linked Song", page.text)
            self.assertIn("?view=music", page.text)
            self.assertIn("/SALMusic/media/" + profile["profile_image_filename"], page.text)
            self.assertIn("/SALMusic/media/" + profile["banner_image_filename"], page.text)
            self.assertIn("Music biography", self.client.get("/SALVideos/@artist?view=about").text)
            studio = self.client.get("/SALVideos/studio?tab=music")
            self.assertIn('data-artist-id="7"', studio.text)
            self.assertIn("/SALVideos/music-studio.js", studio.text)
            self.assertTrue(all(call.args == (7,) for call in fetch.call_args_list))

    def test_channel_switcher_uses_music_avatar_and_video_fallback(self):
        image = "b" * 32 + ".webp"
        with patch.object(video, "music_artist_topics", return_value=[{"id": 7, "profile_image_filename": image}]):
            data = self.client.get("/SALVideos/api/channels").json()
        self.assertEqual(data["channels"][0]["avatar_url"], "/SALMusic/media/" + image)
        with video.database() as db:
            db.execute("UPDATE channels SET avatar=? WHERE id=10", ("c" * 32 + ".jpg",))
        with patch.object(video, "music_artist_topics", return_value=[]):
            data = self.client.get("/SALVideos/api/channels").json()
        self.assertEqual(data["channels"][0]["avatar_url"], "/SALVideos/channels/10/avatar")

    def test_profile_menu_groups_switches_before_management(self):
        page = self.client.get("/SALVideos/").text
        items = ["Mein Kanal", "Benachrichtigungen", "Profil wechseln", "Label CP", "Moderation CP", "Admin CP"]
        positions = [page.index(item) for item in items]
        self.assertEqual(positions, sorted(positions))
        self.assertIn('data-music-base="/SALMUSIC/"', page)
        self.assertIn('/SALMUSIC/static/profile-switch.js', page)
        switched = self.client.post("/SALVideos/channels/10/select", headers={"accept": "application/json"})
        self.assertEqual(switched.json(), {"ok": True, "channel_id": 10})
        self.assertEqual(self.client.post("/SALVideos/channels/999/select", headers={"accept": "application/json"}).status_code, 404)

    def test_search_thumbnails_suggestions_and_public_visibility(self):
        public_id, private_id = "a" * 32, "b" * 32
        with video.database() as db:
            db.execute("UPDATE videos SET title=?,thumbnail=? WHERE id=?",
                       ("Schüchtern im Takt", public_id + "-0.jpg", public_id))
            db.execute("INSERT INTO videos (id,channel_id,filename,title,visibility) VALUES (?,?,?,?,?)",
                       (private_id, 10, "private.mp4", "Schüchtern privat", "private"))
        with TestClient(self.client.app, base_url="https://testserver") as guest:
            page = guest.get("/SALVideos/search", params={"q": "schüchtern"})
            self.assertEqual(page.status_code, 200)
            self.assertIn(f'/SALVideos/api/videos/{public_id}/thumbnail', page.text)
            self.assertIn(f'/SALVideos/watch/{public_id}', page.text)
            self.assertIn('name="q" value="schüchtern"', page.text)
            self.assertNotIn("Schüchtern privat", page.text)
            self.assertNotIn('class="button top-videos"', page.text)
            suggestions = guest.get("/SALVideos/api/search/suggestions", params={"q": "schüchtern"})
            self.assertEqual(suggestions.headers["cache-control"], "no-store")
            self.assertEqual([item["title"] for item in suggestions.json()["videos"]], ["Schüchtern im Takt"])
            self.assertEqual(suggestions.json()["videos"][0]["image"], f"/SALVideos/api/videos/{public_id}/thumbnail")
            self.assertEqual(guest.get("/SALVideos/api/search/suggestions", params={"q": "%"}).json()["videos"], [])
            self.assertEqual(guest.get("/SALVideos/api/search/suggestions").json(), {"videos": [], "channels": []})
        channels = self.client.get("/SALVideos/api/search/suggestions", params={"q": "artist"}).json()["channels"]
        self.assertEqual(channels[0]["url"], "/SALVideos/@artist")
        shell = self.client.get("/SALVideos/").text
        self.assertLess(shell.index("＋ Erstellen"), shell.index('class="button top-videos"'))
        self.assertIn('href="/SALVideos/studio?tab=videos">Meine Videos</a>', shell)
        self.assertIn('/SALVideos/search.js', shell)

    def test_public_channel_lookup_exposes_avatar_availability(self):
        response = self.client.get("/SALVideos/internal/public/channel-search", params={"q": "artist"})
        self.assertEqual(response.status_code, 200)
        self.assertFalse(response.json()[0]["avatar"])
        with video.database() as db:
            db.execute("UPDATE channels SET avatar=? WHERE id=10", ("c" * 32 + ".jpg",))
        self.assertTrue(self.client.get("/SALVideos/internal/public/channel-search", params={"q": "artist"}).json()[0]["avatar"])

    def test_label_directory_and_social_link_display(self):
        image = "a" * 32 + ".webp"
        labels = [{"id": 12, "name": "Search Label", "profile_image_filename": image},
                  {"id": 13, "name": "Fallback Label", "profile_image_filename": '../bad"><script>', "video_channel_id": 10}]
        with patch.object(video, "music_label_data", return_value=labels) as fetch:
            response = self.client.get("/SALVideos/labels?q=Search")
            self.assertEqual(response.status_code, 200)
            self.assertIn("/SALVideos/label/12", response.text)
            self.assertIn("/SALMusic/media/" + image, response.text)
            self.assertNotIn("../bad", response.text)
            self.assertIn('/SALVideos/channels/10/avatar', response.text)
            fetch.assert_called_once_with("/api/agency/v1/label-directory?q=Search")
        with patch.object(video, "music_label_data", return_value={"id": 12, "name": "Search Label", "artists": [], "profile_image_filename": image}):
            self.assertIn("/SALMusic/media/" + image, self.client.get("/SALVideos/label/12").text)
        with patch.object(video, "music_label_data", side_effect=HTTPException(503, "Music nicht erreichbar")):
            self.assertEqual(self.client.get("/SALVideos/labels").status_code, 503)
        with patch.object(video, "linked_music_profile", return_value={"id": 7, "name": "Artist", "tracks": []}):
            self.assertEqual(self.client.post("/SALVideos/studio/links", data={"title": "Mein Facebook", "url": "https://facebook.com/example"}).status_code, 200)
            with video.database() as db:
                link_id = db.execute("SELECT id FROM channel_links").fetchone()["id"]
            channel = self.client.get("/SALVideos/@artist").text
            self.assertIn('aria-label="Mein Facebook"', channel)
            self.assertNotIn("<span>Mein Facebook</span>", channel)
            self.assertIn("#0866ff", channel)
            self.assertEqual(self.client.post(f"/SALVideos/studio/links/{link_id}/display", data={"show_title": "1"}).status_code, 200)
            self.assertIn("<span>Mein Facebook</span>", self.client.get("/SALVideos/@artist").text)
            self.assertEqual(self.client.post(f"/SALVideos/studio/links/{link_id}/display", data={}).status_code, 200)
            self.assertNotIn("<span>Mein Facebook</span>", self.client.get("/SALVideos/@artist").text)
        self.assertIn("https://example.org/favicon.ico", video.channel_link_icon("Site", "https://example.org/page"))
        self.assertNotIn("#0866ff", video.channel_link_icon("facebook", "https://example.org"))

    def test_existing_social_links_survive_display_migration(self):
        with video.database() as db:
            db.execute("DROP TABLE channel_links")
            db.execute("CREATE TABLE channel_links (id INTEGER PRIMARY KEY, channel_id INTEGER NOT NULL, title TEXT NOT NULL, url TEXT NOT NULL)")
            db.execute("INSERT INTO channel_links(channel_id,title,url) VALUES (10,'Old Link','https://example.org')")
        video.init_database()
        video.init_database()
        with video.database() as db:
            link = db.execute("SELECT title,show_title FROM channel_links").fetchone()
        self.assertEqual((link["title"], link["show_title"]), ("Old Link", 0))

    def test_label_channel_and_artist_links(self):
        label = {"id": 12, "name": "Test Label", "description": "Label description", "video_channel_id": 10,
                 "artists": [{"id": 7, "name": "Artist", "video_channel_id": 10, "banner_image_filename": "b" * 32 + ".webp"},
                             {"id": 8, "name": "Topic Artist", "video_channel_id": None, "banner_image_filename": '../invalid'}]}
        profile = {"id": 7, "name": "Artist", "tracks": [], "label": {"id": 12, "name": "Test Label", "video_channel_id": 10}}
        def labels(path):
            return [label] if "video_channel_id=" in path else label
        with patch.dict(os.environ, {"SAL_MUSIC_API_URL": "http://music"}), patch.object(video, "music_label_data", side_effect=labels), patch.object(video, "linked_music_profile", return_value=profile):
            page = self.client.get("/SALVideos/@artist?view=artists")
            self.assertEqual(page.status_code, 200)
            self.assertIn("Unsere Künstler", page.text)
            self.assertIn("/SALVideos/label/12", page.text)
            self.assertIn("/SALVideos/Topic/8", page.text)
            self.assertIn("/SALMusic/media/" + "b" * 32 + ".webp", page.text)
            self.assertNotIn("../invalid", page.text)
            redirect = self.client.get("/SALVideos/label/12?view=artists", follow_redirects=False)
            self.assertEqual(redirect.headers["location"], "/SALVideos/@artist?view=artists")
            label["video_channel_id"] = None
            topic = self.client.get("/SALVideos/label/12?view=artists")
            self.assertIn("Test Label", topic.text)
            self.assertIn("Topic Artist", topic.text)

    def test_topic_uses_music_images_releases_and_label(self):
        profile = {"id": 8, "name": "Topic Artist", "profile_image_filename": "b" * 32 + ".webp",
                   "banner_image_filename": "c" * 32 + ".webp",
                   "label": {"name": "Test Label", "video_channel_id": 10},
                   "tracks": [{"id": 5, "title": "Topic Song", "release_type": "single"}]}
        with patch.object(video, "linked_music_profile", return_value=profile):
            page = self.client.get("/SALVideos/Topic/8")
        self.assertEqual(page.status_code, 200)
        self.assertIn(profile["profile_image_filename"], page.text)
        self.assertIn(profile["banner_image_filename"], page.text)
        self.assertIn("Topic Song", page.text)
        self.assertIn("/SALVideos/channel/10", page.text)
        redirect = self.client.get("/SALVideos/channel/10", follow_redirects=False)
        self.assertEqual(redirect.headers["location"], "/SALVideos/@artist")
        self.assertEqual(self.client.get("/SALVideos/channel/999").status_code, 404)
        with patch.object(video, "linked_music_profile", side_effect=HTTPException(503, "Music nicht erreichbar")):
            response = self.client.get("/SALVideos/Topic/8")
        self.assertEqual(response.status_code, 503)
        self.assertIn("Music nicht erreichbar", response.text)

    def test_linked_images_are_managed_in_music(self):
        studio = self.client.get("/SALVideos/studio?tab=channel")
        self.assertIn("Bilder in SAL Music bearbeiten", studio.text)
        for kind in ("avatar", "banner"):
            self.assertEqual(self.client.post(f"/SALVideos/my/{kind}/remove").status_code, 409)
            image = BytesIO()
            Image.new("RGB", (10, 10)).save(image, format="PNG")
            self.assertEqual(self.client.post(f"/SALVideos/my/{kind}",
                files={"image": ("image.png", image.getvalue(), "image/png")}).status_code, 409)
        with video.database() as db:
            db.execute("DELETE FROM music_artist_channels WHERE channel_id=10")
        image = BytesIO()
        Image.new("RGB", (10, 10)).save(image, format="PNG")
        self.assertEqual(self.client.post("/SALVideos/my/avatar",
            files={"image": ("image.png", image.getvalue(), "image/png")}).status_code, 200)

    def test_channel_team_permissions_and_revocation(self):
        with video.database() as db:
            db.execute("INSERT INTO users (id,username,password_hash) VALUES (2,'helper','unused'),(3,'outsider','unused')")
            db.execute("INSERT INTO channels (id,user_id,name,title) VALUES (20,2,'helper','Helper'),(30,3,'outsider','Outsider')")
            db.execute("UPDATE videos SET visibility='private' WHERE id=?", ("a" * 32,))
            db.execute("INSERT INTO video_comments(id,video_id,user_id,body) VALUES (1,?,3,'Test comment')", ("a" * 32,))
        def signed_client(uid):
            client = TestClient(self.client.app, base_url="https://testserver",
                                headers={"origin": "https://testserver"}, follow_redirects=False)
            session = base64.b64encode(json.dumps({"uid": uid, "channel_id": 10}).encode())
            client.cookies.set("sal_video_session", TimestampSigner(video.SECRET).sign(session).decode(), path="/SALVideos")
            return client
        with signed_client(2) as helper, signed_client(3) as outsider:
            self.assertEqual(outsider.post("/SALVideos/channels/10/team", data={"username": "outsider", "role": "admin"}).status_code, 403)
            self.assertEqual(self.client.post("/SALVideos/channels/10/team", data={"username": "owner", "role": "admin"}).status_code, 409)
            self.assertEqual(self.client.post("/SALVideos/channels/10/team", data={"username": "helper", "role": "moderator"}, follow_redirects=False).status_code, 303)
            self.assertEqual(helper.get("/SALVideos/channels/10/comments").status_code, 200)
            self.assertEqual(helper.post("/SALVideos/channels/10/comments/1/remove").status_code, 303)
            self.assertEqual(helper.get("/SALVideos/watch/" + "a" * 32).status_code, 200)
            self.assertEqual(helper.post("/SALVideos/api/videos/" + "a" * 32 + "/details", data={"title": "Bad"}).status_code, 404)
            self.assertEqual(helper.post("/SALVideos/my", data={"title": "Bad"}).status_code, 403)
            self.assertEqual(helper.post("/SALVideos/api/videos/upload?ext=mp4", content=b"0000ftyp").status_code, 403)
            self.assertEqual(self.client.post("/SALVideos/channels/10/team", data={"username": "helper", "role": "uploader"}, follow_redirects=False).status_code, 303)
            self.assertEqual(helper.get("/SALVideos/channels/10/comments").status_code, 403)
            self.assertEqual(helper.post("/SALVideos/api/videos/" + "a" * 32 + "/details", data={"title": "Updated"}).status_code, 200)
            self.assertEqual(helper.post("/SALVideos/my", data={"title": "Bad"}).status_code, 403)
            self.assertEqual(helper.post("/SALVideos/playlists", data={"title": "Bad"}).status_code, 403)
            with patch.object(video, "generate_thumbnails"):
                uploaded = helper.post("/SALVideos/api/videos/upload?ext=mp4", content=b"\x00\x00\x00\x18ftypisom")
            self.assertEqual(uploaded.status_code, 200)
            with video.database() as db:
                self.assertEqual(db.execute("SELECT channel_id FROM videos WHERE id=?", (uploaded.json()["id"],)).fetchone()["channel_id"], 10)
            self.assertEqual(self.client.post("/SALVideos/channels/10/team", data={"username": "helper", "role": "admin"}, follow_redirects=False).status_code, 303)
            self.assertEqual(helper.post("/SALVideos/my", data={"title": "Admin update"}).status_code, 303)
            self.assertEqual(helper.get("/SALVideos/channels/10/team").status_code, 200)
            self.assertEqual(helper.post("/SALVideos/channels/10/team", data={"username": "helper", "role": "owner"}).status_code, 422)
            self.assertEqual(helper.post("/SALVideos/channels/10/delete").status_code, 404)
            self.assertEqual(self.client.post("/SALVideos/channels/10/team/remove", data={"username": "helper"}, follow_redirects=False).status_code, 303)
            self.assertEqual(helper.get("/SALVideos/watch/" + "a" * 32).status_code, 404)
            self.assertEqual(helper.get("/SALVideos/channels/10/team").status_code, 403)

    def test_studio_content_tabs_and_counts(self):
        video_id = "a" * 32
        with video.database() as db:
            db.execute("INSERT INTO video_views(video_id,viewer,day) VALUES (?, 'viewer', '2026-01-01')", (video_id,))
            db.execute("UPDATE videos SET view_boost=5 WHERE id=?", (video_id,))
            db.execute("INSERT INTO video_comments(video_id,user_id,body) VALUES (?,1,'Test')", (video_id,))
            db.execute("INSERT INTO playlists(channel_id,title) VALUES (10,'Test playlist')")
        page = self.client.get("/SALVideos/studio?tab=videos")
        self.assertIn("Musik-Releases", page.text)
        self.assertIn("<th>Aufrufe</th><th>Kommentare</th>", page.text)
        self.assertIn("<td>6</td><td>1</td>", page.text)
        self.assertNotIn('id="music-studio"', page.text)
        self.assertIn('data-artist-id="7"', self.client.get("/SALVideos/studio?tab=music").text)
        self.assertIn("Test playlist", self.client.get("/SALVideos/playlists/manage").text)
        self.assertIn("Meine Podcasts", self.client.get("/SALVideos/studio?tab=podcasts").text)

    def test_channel_tabs_and_home_playlist_selection(self):
        video_id = "a" * 32
        private_id = "b" * 32
        with video.database() as db:
            db.execute("UPDATE channels SET trailer_video_id=? WHERE id=10", (video_id,))
            db.execute("INSERT INTO videos (id,channel_id,filename,title,visibility) VALUES (?,10,'private.mp4','Private secret','private')", (private_id,))
            db.execute("INSERT INTO playlists (id,channel_id,title,position) VALUES (1,10,'First shelf',1),(2,10,'Second shelf',2)")
            db.execute("INSERT INTO playlist_videos (playlist_id,video_id) VALUES (1,?),(1,?),(2,?)", (video_id, private_id, video_id))
            db.execute("INSERT INTO users (id,username,password_hash) VALUES (2,'other','unused')")
            db.execute("INSERT INTO channels (id,user_id,name,title) VALUES (20,2,'other','Other')")
            db.execute("INSERT INTO playlists (id,channel_id,title) VALUES (3,20,'Other shelf')")
        profile = {"id": 7, "name": "Artist", "tracks": [], "about_text": "Music biography"}
        with patch.object(video, "linked_music_profile", return_value=profile):
            overview = self.client.get("/SALVideos/@artist").text
            labels = ['Startseite</a>', 'Videos</a>', 'Musik-Veröffentlichungen</a>', 'Shorts</a>', 'Podcasts</a>', 'Über mich</a>', 'Beiträge</a>']
            positions = [overview.index(label, overview.index('aria-label="Kanalbereiche"')) for label in labels]
            self.assertEqual(positions, sorted(positions))
            self.assertLess(overview.index('aria-label="Kanaltrailer"'), overview.index('First shelf'))
            self.assertLess(overview.index('First shelf'), overview.index('Second shelf'))
            self.assertNotIn('Private secret', overview)
            self.assertEqual(self.client.post("/SALVideos/playlists/home", data={"playlist_ids": ["2", "3"]}).status_code, 403)
            self.assertIn('First shelf', self.client.get("/SALVideos/@artist").text)
            self.assertEqual(self.client.post("/SALVideos/playlists/home", data={"playlist_ids": "2"}).status_code, 200)
            overview = self.client.get("/SALVideos/@artist").text
            self.assertNotIn('First shelf', overview)
            self.assertIn('Second shelf', overview)
            video_tab = self.client.get("/SALVideos/@artist?view=videos").text
            self.assertIn('Official Video', video_tab)
            self.assertNotIn('Second shelf', video_tab)
            self.assertNotIn('aria-label="Kanaltrailer"', video_tab)
            self.assertNotIn('Private secret', video_tab)
            self.assertIn('noch keine Shorts', self.client.get('/SALVideos/@artist?view=shorts').text)
            self.assertIn('Noch keine Podcasts', self.client.get('/SALVideos/@artist?view=podcasts').text)
            self.assertIn('Noch keine Beitr', self.client.get('/SALVideos/@artist?view=posts').text)
            self.assertEqual(self.client.get("/SALVideos/@artist?view=missing").status_code, 404)
            self.assertEqual(self.client.post("/SALVideos/playlists/home", data={}).status_code, 200)
            self.assertNotIn('Second shelf', self.client.get("/SALVideos/@artist").text)
        with video.database() as db:
            db.execute("DELETE FROM music_artist_channels WHERE channel_id=10")
        self.assertNotIn('?view=music', self.client.get("/SALVideos/@artist").text)

    def test_watch_ajax_comments_and_reactions(self):
        video_id = "a" * 32
        url = "/SALVideos/watch/" + video_id
        with video.database() as db:
            db.execute("UPDATE videos SET like_boost=4,view_boost=7 WHERE id=?", (video_id,))
            db.execute("UPDATE channels SET avatar='test.jpg' WHERE id=10")
        page = self.client.get(url)
        self.assertIn('id="player-theater"', page.text)
        self.assertIn('id="comment-list"', page.text)
        headers = {"Accept": "application/json"}
        response = self.client.post(url + "/comments", headers=headers, data={"body": "<b>Hello</b>"})
        self.assertEqual(response.status_code, 200)
        comment = response.json()
        self.assertIn("&lt;b&gt;Hello&lt;/b&gt;", comment["html"])
        self.assertIn('/channels/10/avatar', comment["html"])
        reply = self.client.post(url + "/comments", headers=headers, data={"body": "Reply", "parent_id": comment["id"]})
        self.assertEqual(reply.json()["parent_id"], comment["id"])
        self.assertEqual(self.client.post(url + "/comments", headers=headers, data={"body": " ", "parent_id": comment["id"]}).status_code, 422)
        self.assertEqual(self.client.post(url + "/comments", headers=headers, data={"body": "Reply", "parent_id": 999}).status_code, 404)
        vote = "/SALVideos/interactions/video/" + video_id + "/vote"
        self.assertEqual(self.client.post(vote, headers=headers, data={"value": 1}).json(), {"likes": 5, "dislikes": 0, "selected": 1})
        self.assertEqual(self.client.post(vote, headers=headers, data={"value": -1}).json(), {"likes": 4, "dislikes": 1, "selected": -1})
        self.assertEqual(self.client.post(vote, headers=headers, data={"value": -1}).json(), {"likes": 4, "dislikes": 0, "selected": 0})
        comment_vote = "/SALVideos/interactions/comment/" + str(comment["id"]) + "/vote"
        self.assertEqual(self.client.post(comment_vote, headers=headers, data={"value": 1}).json()["likes"], 1)
        page = self.client.get(url)
        self.assertIn('aria-pressed="true"', page.text)
        self.assertEqual(self.client.post(vote, data={"value": 1}, follow_redirects=False).status_code, 303)
        self.client.cookies.clear()
        self.assertEqual(self.client.post(vote, headers=headers, data={"value": 1}).status_code, 401)
        self.assertEqual(self.client.post(url + "/comments", headers=headers, data={"body": "No"}).status_code, 401)

    def test_watch_ad_overlay_contains_skip_button(self):
        with video.database() as db:
            db.execute("INSERT INTO ad_campaigns(title,filename,position) VALUES ('Pre <ad>','pre.webm','before')")
            db.execute("INSERT INTO ad_campaigns(title,filename,position) VALUES ('Post','post.webm','after')")
        page = self.client.get("/SALVideos/watch/" + "a" * 32).text
        self.assertIn('id="ad-skip">Werbung überspringen</button>', page)
        self.assertIn("Werbung: Pre &lt;ad&gt;", page)
        self.assertIn('data-after-title="Post"', page)

    def test_subscriptions_on_channel_and_watch_pages(self):
        video_id = "a" * 32
        watch = "/SALVideos/watch/" + video_id
        channel = "/SALVideos/@artist?view=videos"
        with video.database() as db:
            db.execute("INSERT INTO users (id,username,password_hash) VALUES (2,'viewer','unused')")
            db.execute("DELETE FROM music_artist_channels WHERE channel_id=10")
        self.assertIn("Dein Kanal", self.client.get(watch).text)
        self.assertNotIn('class="subscription-button', self.client.get(channel).text)
        self.assertEqual(self.client.post("/SALVideos/channels/10/subscribe", follow_redirects=False).status_code, 422)

        session = base64.b64encode(json.dumps({"uid": 2}).encode())
        self.client.cookies.clear()
        self.client.cookies.set("sal_video_session", TimestampSigner(video.SECRET).sign(session).decode(), path="/SALVideos")
        for path in (channel, watch):
            self.assertIn('class="subscription-button" type="submit">Abonnieren', self.client.get(path).text)
        response = self.client.post("/SALVideos/channels/10/subscribe", data={"back": channel}, follow_redirects=False)
        self.assertEqual(response.headers["location"], channel)
        for path in (channel, watch):
            self.assertIn('Abonniert · Abo beenden', self.client.get(path).text)
        response = self.client.post("/SALVideos/channels/10/subscribe", data={"back": watch}, follow_redirects=False)
        self.assertEqual(response.headers["location"], watch)
        self.assertIn('class="subscription-button" type="submit">Abonnieren', self.client.get(channel).text)
        self.client.cookies.clear()
        self.assertIn('class="button subscription-button" href="/SALVideos/login">Abonnieren', self.client.get(watch).text)

    def test_channel_subscriptions_follow_active_profile_and_migrate_legacy(self):
        with video.database() as db:
            db.execute("DELETE FROM music_artist_channels WHERE channel_id=10")
            db.execute("INSERT INTO channels(id,user_id,name,title) VALUES (11,1,'second','Second')")
            db.execute("INSERT INTO users(id,username,password_hash) VALUES (2,'other','unused')")
            db.execute("INSERT INTO channels(id,user_id,name,title) VALUES (12,2,'other','Other')")
            db.execute("INSERT INTO channel_subscriptions(channel_id,user_id) VALUES (12,1)")
            db.execute("INSERT INTO videos(id,channel_id,filename,title,visibility) VALUES (?,?,?,?,?)",
                       ("b" * 32, 11, "other.mp4", "Second Video", "public"))
        self.assertIn("Abonniert · Abo beenden", self.client.get("/SALVideos/@other").text)
        with video.database() as db:
            self.assertEqual(db.execute("SELECT channel_id,subscriber_channel_id FROM channel_profile_subscriptions").fetchall()[0][:], (12, 10))
            self.assertEqual(db.execute("SELECT count(*) FROM channel_subscriptions WHERE user_id=1").fetchone()[0], 0)
        self.assertEqual(self.client.post("/SALVideos/channels/11/subscribe", follow_redirects=False).status_code, 303)
        self.assertIn("Abonniert · Abo beenden", self.client.get("/SALVideos/watch/" + "b" * 32).text)
        self.assertEqual(self.client.get("/SALVideos/internal/public/channel-summary/11").json()["subscribers"], 1)
        from admin import statistics
        with video.database() as db:
            self.assertEqual(next(row for row in statistics(db)["channels"] if row["id"] == 11)["subscribers"], 1)
        self.assertIn("Second Video", self.client.get("/SALVideos/feed/subscriptions").text)
        self.assertEqual(self.client.post("/SALVideos/channels/10/subscribe").status_code, 422)
        self.client.post("/SALVideos/channels/11/select")
        self.assertIn("Dein Kanal", self.client.get("/SALVideos/watch/" + "b" * 32).text)
        self.assertNotIn("Second Video", self.client.get("/SALVideos/feed/subscriptions").text)
        self.assertIn("Abonnieren", self.client.get("/SALVideos/@other").text)
        self.assertEqual(self.client.post("/SALVideos/channels/10/subscribe", follow_redirects=False).status_code, 303)
        self.assertIn("Official Video", self.client.get("/SALVideos/feed/subscriptions").text)
        self.assertEqual(self.client.post("/SALVideos/channels/11/subscribe").status_code, 422)
        self.client.post("/SALVideos/channels/10/select")
        self.assertIn("Abonniert · Abo beenden", self.client.get("/SALVideos/@second").text)
        self.assertEqual(self.client.post("/SALVideos/channels/11/subscribe", follow_redirects=False).status_code, 303)
        self.assertIn("Abonnieren", self.client.get("/SALVideos/@second").text)
        self.client.post("/SALVideos/channels/11/subscribe")
        self.assertEqual(self.client.post("/SALVideos/channels/11/delete", follow_redirects=False).status_code, 303)
        with video.database() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM channel_profile_subscriptions WHERE channel_id=11 OR subscriber_channel_id=11").fetchone()[0], 0)
            self.assertEqual(db.execute("SELECT count(*) FROM channel_profile_subscriptions WHERE channel_id=12 AND subscriber_channel_id=10").fetchone()[0], 1)

    def test_subscription_schema_preserves_existing_account_subscriptions(self):
        with video.database() as db:
            db.execute("INSERT INTO channel_subscriptions(channel_id,user_id) VALUES (10,1)")
            db.execute("DROP TABLE channel_profile_subscriptions")
        video.init_database()
        with video.database() as db:
            self.assertEqual(db.execute("SELECT channel_id,user_id FROM channel_subscriptions").fetchone()[:], (10, 1))
            self.assertEqual(db.execute("SELECT count(*) FROM channel_profile_subscriptions").fetchone()[0], 0)

    def test_member_without_owned_channel_keeps_account_subscriptions(self):
        with video.database() as db:
            db.execute("INSERT INTO users(id,username,password_hash) VALUES (2,'member','unused')")
            db.execute("INSERT INTO channel_members(channel_id,user_id,role) VALUES (10,2,'admin')")
            db.execute("INSERT INTO channels(id,user_id,name,title) VALUES (11,1,'other','Other')")
            db.execute("INSERT INTO channel_subscriptions(channel_id,user_id) VALUES (11,2)")
            db.execute("INSERT INTO videos(id,channel_id,filename,title,visibility) VALUES (?,?,?,?,?)",
                       ("b" * 32, 11, "other.mp4", "Other Video", "public"))
        session = base64.b64encode(json.dumps({"uid": 2, "channel_id": 10}).encode())
        self.client.cookies.clear()
        self.client.cookies.set("sal_video_session", TimestampSigner(video.SECRET).sign(session).decode(), path="/SALVideos")
        self.assertIn("Abonniert · Abo beenden", self.client.get("/SALVideos/@other").text)
        self.assertIn("Other Video", self.client.get("/SALVideos/feed/subscriptions").text)
        with video.database() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM channel_subscriptions WHERE user_id=2").fetchone()[0], 1)

    def test_channel_video_cards_show_metadata_and_menu(self):
        with video.database() as db:
            db.execute("UPDATE videos SET view_boost=12 WHERE id=?", ("a" * 32,))
            db.execute("DELETE FROM music_artist_channels WHERE channel_id=10")
        page = self.client.get("/SALVideos/@artist?view=videos")
        self.assertIn("12 Aufrufe", page.text)
        self.assertIn('class="channel-video-menu-button"', page.text)
        self.assertIn('id="channel-menu-share"', page.text)
        self.assertIn("Artist<br>", page.text)
        self.assertEqual(self.client.get("/SALVideos/watch.js").status_code, 200)
        self.assertEqual(self.client.get("/SALVideos/watch.css").status_code, 200)

    def test_share_buttons_for_public_video_and_channel(self):
        video_id = "a" * 32
        with video.database() as db:
            db.execute("DELETE FROM music_artist_channels WHERE channel_id=10")
        watch = self.client.get("/SALVideos/watch/" + video_id)
        self.assertIn('data-share-url="/SALVideos/watch/' + video_id + '"', watch.text)
        channel = self.client.get("/SALVideos/@artist")
        self.assertIn('data-share-url="/SALVideos/@artist"', channel.text)
        with video.database() as db:
            db.execute("UPDATE videos SET visibility='private' WHERE id=?", (video_id,))
        self.assertNotIn('data-share-url="/SALVideos/watch/' + video_id + '"',
                         self.client.get("/SALVideos/watch/" + video_id).text)

    def test_playlist_share_is_opt_in_and_only_shows_public_videos(self):
        public_id, private_id = "a" * 32, "b" * 32
        with video.database() as db:
            db.execute("DELETE FROM music_artist_channels WHERE channel_id=10")
            db.execute("INSERT INTO users (id,username,password_hash) VALUES (2,'visitor','unused')")
            db.execute("INSERT INTO playlists(id,channel_id,title,show_on_home) VALUES (50,10,'Hidden Shelf',0)")
            db.execute("INSERT INTO videos(id,channel_id,filename,title,visibility) VALUES (?,?,?,?,?)",
                       (private_id, 10, "private.mp4", "Private Video", "private"))
            db.executemany("INSERT INTO playlist_videos(playlist_id,video_id,position) VALUES (50,?,?)",
                           [(public_id, 0), (private_id, 1)])
        path = "/SALVideos/playlists/50"
        self.assertEqual(self.client.get("/SALVideos/playlists/public/50").status_code, 404)
        edit = self.client.get(path + "/edit")
        self.assertIn("Freigabelink erstellen", edit.text)
        self.assertNotIn('data-share-url="/SALVideos/shared-playlists/', edit.text)
        self.assertEqual(self.client.post(path + "/sharing", data={"action": "enable"}, headers={"origin": "https://other.example"}).status_code, 403)
        self.assertEqual(self.client.post(path + "/sharing", data={"action": "enable"}, follow_redirects=False).status_code, 303)
        with video.database() as db:
            token = db.execute("SELECT share_token FROM playlists WHERE id=50").fetchone()[0]
        self.assertEqual(self.client.post(path + "/sharing", data={"action": "enable"}, follow_redirects=False).status_code, 303)
        with video.database() as db:
            self.assertEqual(db.execute("SELECT share_token FROM playlists WHERE id=50").fetchone()[0], token)
        with TestClient(self.client.app, base_url="https://testserver", headers={"origin": "https://testserver"}) as guest:
            self.assertEqual(guest.post(path + "/sharing", data={"action": "disable"}).status_code, 401)
            session = base64.b64encode(json.dumps({"uid": 2}).encode())
            guest.cookies.set("sal_video_session", TimestampSigner(video.SECRET).sign(session).decode(), path="/SALVideos")
            self.assertEqual(guest.post(path + "/sharing", data={"action": "disable"}).status_code, 404)
            guest.cookies.clear()
            shared = guest.get("/SALVideos/shared-playlists/" + token)
            self.assertEqual(shared.status_code, 200)
            self.assertEqual(shared.headers["referrer-policy"], "same-origin")
            self.assertIn("Official Video", shared.text)
            self.assertNotIn("Private Video", shared.text)
            self.assertIn('data-share-url="/SALVideos/shared-playlists/' + token + '"', shared.text)
            self.assertEqual(self.client.post(path + "/sharing", data={"action": "disable"}, follow_redirects=False).status_code, 303)
            self.assertEqual(guest.get("/SALVideos/shared-playlists/" + token).status_code, 404)
            self.assertEqual(self.client.post(path + "/sharing", data={"action": "enable"}, follow_redirects=False).status_code, 303)
            with video.database() as db:
                new_token = db.execute("SELECT share_token FROM playlists WHERE id=50").fetchone()[0]
            self.assertNotEqual(token, new_token)
            self.assertEqual(guest.get("/SALVideos/shared-playlists/" + token).status_code, 404)
            self.assertEqual(guest.get("/SALVideos/shared-playlists/" + new_token).status_code, 200)
            with video.database() as db:
                db.execute("UPDATE playlists SET show_on_home=1 WHERE id=50")
            public = guest.get("/SALVideos/playlists/public/50")
            self.assertEqual(public.status_code, 200)
            self.assertIn("Official Video", public.text)
            self.assertNotIn("Private Video", public.text)
            self.assertIn('data-share-url="/SALVideos/playlists/public/50"', guest.get("/SALVideos/@artist").text)
            with video.database() as db:
                db.execute("UPDATE videos SET visibility='private' WHERE id=?", (public_id,))
            self.assertEqual(guest.get("/SALVideos/playlists/public/50").status_code, 404)
            self.assertNotIn('data-share-url="/SALVideos/playlists/public/50"', guest.get("/SALVideos/@artist").text)
            with video.database() as db:
                db.execute("UPDATE playlists SET show_on_home=0 WHERE id=50")
            self.assertEqual(guest.get("/SALVideos/playlists/public/50").status_code, 404)

    def test_share_migration_preserves_existing_playlists(self):
        with video.database() as db:
            db.execute("INSERT INTO playlists(id,channel_id,title) VALUES (50,10,'Existing playlist')")
            db.execute("DROP INDEX playlist_share_token_idx")
            db.execute("ALTER TABLE playlists DROP COLUMN share_token")
        video.init_database()
        video.init_database()
        with video.database() as db:
            playlist = db.execute("SELECT title,share_token FROM playlists WHERE id=50").fetchone()
            self.assertEqual(tuple(playlist), ("Existing playlist", None))

    def test_music_releases_use_video_portal_and_studio_shows_public_tracks(self):
        tracks = [
            {"id": 5, "title": "First", "album_id": 4, "album_title": "Album", "sort_order": 2, "release_type": "album", "has_music_video": True},
            {"id": 6, "title": "Second", "album_id": 4, "album_title": "Album", "sort_order": 1, "release_type": "album", "cover_filename": "cover.webp"},
            {"id": 7, "title": "Single", "release_type": "single"},
        ]
        with patch.object(video, "linked_music_profile", return_value={"id": 7, "tracks": tracks}):
            page = self.client.get("/SALVideos/@artist?view=music")
            self.assertIn('/SALVideos/music-playlist/7/4?track=5', page.text)
            self.assertIn('/SALVideos/music-playlist/7/4', page.text)
            self.assertIn('/SALVideos/music-playlist/7/0?track=7', page.text)
            self.assertNotIn('href="/SALMusic/tracks/5"', page.text)
            studio = self.client.get("/SALVideos/studio?tab=music")
            self.assertIn("First", studio.text)
            self.assertIn('data-release-categories', studio.text)
            self.assertIn('id="music-release-dialog"', studio.text)
            self.assertIn('id="music-track-dialog"', studio.text)
            self.assertIn('"album_id": 4', studio.text)
            self.assertEqual(self.client.get('/SALVideos/music-studio.js').status_code, 200)
            self.assertIn("Veröffentlicht", studio.text)
            album = self.client.get("/SALVideos/music-playlist/7/4?track=5")
            self.assertEqual(album.status_code, 200)
            self.assertIn('data-track-video="true"', album.text)
            self.assertIn('data-track-cover="/SALMusic/tracks/6/cover"', album.text)
            self.assertLess(album.text.index('data-track-id="6"'), album.text.index('data-track-id="5"'))
            self.assertEqual(self.client.get("/SALVideos/music-playlist/7/4?track=7").status_code, 404)
            self.assertEqual(self.client.get("/SALVideos/music-playlist/7/0?track=7").status_code, 200)
            self.assertEqual(self.client.get("/SALVideos/music-playlist.js").status_code, 200)

    def test_channel_watermark_upload_settings_and_rendering(self):
        image = BytesIO()
        Image.new("RGBA", (40, 40), (255, 0, 0, 0)).save(image, format="PNG")
        url = "/SALVideos/my/watermark"
        self.assertNotIn('class="video-watermark"', self.client.get("/SALVideos/watch/" + "a" * 32).text)
        response = self.client.post(url, files={"image": ("logo.png", image.getvalue(), "image/png")}, follow_redirects=False)
        self.assertEqual(response.status_code, 303)
        with video.database() as db:
            row = db.execute("SELECT watermark FROM channels WHERE id=10").fetchone()
            name = row["watermark"]
            db.execute("UPDATE channels SET trailer_video_id=? WHERE id=10", ("a" * 32,))
        self.assertTrue((video.DATA / "images" / name).is_file())
        public = self.client.get("/SALVideos/channels/10/watermark")
        self.assertEqual(public.status_code, 200)
        self.assertEqual(Image.open(BytesIO(public.content)).getpixel((0, 0))[3], 0)
        self.assertEqual(self.client.post(url + "/settings", data={"mode": "custom", "start": 10}, follow_redirects=False).status_code, 303)
        watch = self.client.get("/SALVideos/watch/" + "a" * 32).text
        self.assertIn('data-mode="custom" data-start="10"', watch)
        self.assertIn('/SALVideos/@artist', watch)
        profile = {"id": 7, "name": "Artist", "tracks": [{"id": 5, "title": "Song", "release_type": "single", "has_music_video": True}]}
        with patch.object(video, "linked_music_profile", return_value=profile):
            self.assertIn('data-video-id="channel-trailer-video"', self.client.get("/SALVideos/@artist").text)
            self.assertIn('data-video-id="music-playlist-video"', self.client.get("/SALVideos/music-playlist/7/0?track=5").text)
        self.assertEqual(self.client.post(url + "/settings", data={"mode": "unknown", "start": 0}).status_code, 422)
        self.assertEqual(self.client.post(url + "/settings", data={"mode": "custom", "start": -1}).status_code, 422)
        self.assertEqual(self.client.post(url, files={"image": ("bad.png", b"not an image", "image/png")}).status_code, 422)
        gif = BytesIO()
        Image.new("RGB", (4, 4), "red").save(gif, format="GIF", save_all=True, append_images=[Image.new("RGB", (4, 4), "blue")], duration=100)
        self.assertEqual(self.client.post(url, files={"image": ("animated.gif", gif.getvalue(), "image/gif")}).status_code, 422)
        self.assertEqual(self.client.get("/SALVideos/channels/10/watermark").content, public.content)
        self.assertEqual(self.client.post(url, files={"image": ("logo.png", image.getvalue(), "image/png")}, follow_redirects=False).status_code, 303)
        self.assertFalse((video.DATA / "images" / name).exists())
        with video.database() as db:
            name = db.execute("SELECT watermark FROM channels WHERE id=10").fetchone()["watermark"]
        self.assertEqual(self.client.post(url + "/remove", follow_redirects=False).status_code, 303)
        self.assertFalse((video.DATA / "images" / name).exists())
        self.assertEqual(self.client.get("/SALVideos/channels/10/watermark").status_code, 404)
        self.client.cookies.clear()
        self.assertEqual(self.client.post(url, files={"image": ("logo.png", image.getvalue(), "image/png")}).status_code, 401)
        self.assertEqual(self.client.post(url + "/settings", data={"mode": "entire", "start": 0}).status_code, 401)

    def test_watermark_migration_preserves_existing_channels(self):
        with video.database() as db:
            for name in ("watermark", "watermark_mode", "watermark_start"):
                db.execute("ALTER TABLE channels DROP COLUMN " + name)
        video.init_database()
        with video.database() as db:
            row = db.execute("SELECT watermark,watermark_mode,watermark_start FROM channels WHERE id=10").fetchone()
            self.assertEqual(tuple(row), ("", "entire", 0))

    def test_existing_playlists_remain_visible_after_migration(self):
        with video.database() as db:
            db.execute("ALTER TABLE playlists DROP COLUMN show_on_home")
            db.execute("INSERT INTO playlists(id,channel_id,title) VALUES (10,10,'Existing playlist')")
        video.init_database()
        with video.database() as db:
            self.assertEqual(db.execute("SELECT show_on_home FROM playlists WHERE id=10").fetchone()[0], 1)

    def test_admin_user_rows_and_impersonation(self):
        with video.database() as db:
            db.execute("INSERT INTO users (id,username,password_hash,email,status) VALUES (2,'target','old','old@example.test','active')")
            db.execute("INSERT INTO users (id,username,password_hash,status) VALUES (3,'blocked','old','blocked')")
            db.execute("INSERT INTO users (id,username,password_hash,status) VALUES (4,'nochannel','old','active')")
            db.execute("INSERT INTO channels (id,user_id,name,title) VALUES (20,2,'target','Target Channel')")
        listing = self.client.get("/SALVideos/admin?section=users&status=blocked")
        self.assertIn('<option value="blocked" selected>Gebannt</option>', listing.text)
        listing = self.client.get("/SALVideos/admin?section=users")
        self.assertIn('form="user-edit-2" name="email"', listing.text)
        self.assertIn('/admin/users/2/impersonate', listing.text)
        self.assertNotIn('/admin/users/3/impersonate', listing.text)
        response = self.client.post("/SALVideos/admin/users/2", data={"email": "new@example.test", "status": "inactive", "password": "new-password-long"}, follow_redirects=False)
        self.assertEqual(response.status_code, 303)
        with video.database() as db:
            changed = db.execute("SELECT * FROM users WHERE id=2").fetchone()
            self.assertEqual((changed["email"], changed["status"]), ("new@example.test", "inactive"))
            self.assertTrue(video.passwords.verify("new-password-long", changed["password_hash"]))
        self.assertEqual(self.client.post("/SALVideos/admin/users/2/impersonate", follow_redirects=False).status_code, 404)
        self.assertEqual(self.client.post("/SALVideos/admin/users/1/impersonate", follow_redirects=False).status_code, 422)
        self.client.post("/SALVideos/admin/users/2", data={"email": "new@example.test", "status": "active"})
        response = self.client.post("/SALVideos/admin/users/2/impersonate", follow_redirects=False)
        self.assertEqual(response.headers["location"], "/SALVideos/studio?tab=videos")
        self.assertIn("Nachahmung aktiv: target", self.client.get("/SALVideos/studio?tab=videos").text)
        self.assertEqual(self.client.get("/SALVideos/admin?section=users").status_code, 403)
        self.assertEqual(self.client.post("/SALVideos/admin/impersonation/stop", follow_redirects=False).headers["location"], "/SALVideos/admin?section=users")
        self.assertEqual(self.client.get("/SALVideos/admin?section=users").status_code, 200)
        response = self.client.post("/SALVideos/admin/users/4/impersonate", follow_redirects=False)
        self.assertEqual(response.headers["location"], "/SALVideos/account")
        self.assertIn("Nachahmung aktiv: nochannel", self.client.get("/SALVideos/account").text)

    def test_statistics_are_authorized_and_preserve_real_events(self):
        video_id = "a" * 32
        url = "/SALVideos/internal/music/admin/statistics"
        self.assertEqual(self.client.get(url).status_code, 401)
        headers = {"Authorization": "Bearer test-platform-key"}
        self.assertEqual(self.client.post(url + "/channels/10", headers=headers, data={"subscribers": 12}).status_code, 200)
        self.assertEqual(self.client.post(url + "/videos/" + video_id, headers=headers, data={"views": 20, "likes": 4}).status_code, 200)
        self.assertEqual(self.client.post(url + "/videos/" + video_id, headers=headers, data={"views": -1, "likes": 4}).status_code, 422)
        data = self.client.get(url, headers=headers).json()
        self.assertEqual((data["channels"][0]["subscribers"], data["channels"][0]["subscriber_boost"]), (0, 12))
        self.assertEqual((data["videos"][0]["views"], data["videos"][0]["view_boost"], data["videos"][0]["like_boost"]), (0, 20, 4))
        self.assertIn("20 Aufrufe", self.client.get("/SALVideos/").text)
        self.assertIn("Video-Statistiken", self.client.get("/SALVideos/admin?section=statistics").text)

    def test_video_upload_errors_and_saved_thumbnail_failure(self):
        url = "/SALVideos/api/videos/upload?ext=mp4"
        invalid = self.client.post(url, content=b"not a video")
        self.assertEqual(invalid.status_code, 422)
        self.assertEqual(invalid.json()["detail"], "Ungültige Videodatei.")
        self.assertEqual(list((video.DATA / "videos").iterdir()), [])
        valid = b"\x00\x00\x00\x18ftypisom\x00\x00\x00\x00"
        with patch.object(video, "generate_thumbnails", side_effect=OSError("test")):
            response = self.client.post(url, content=valid)
        self.assertEqual(response.status_code, 200)
        self.assertIn("Video wurde gespeichert", response.json()["warning"])
        video_id = response.json()["id"]
        self.assertEqual((video.DATA / "videos" / (video_id + ".mp4")).read_bytes(), valid)
        with video.database() as db:
            self.assertIsNotNone(db.execute("SELECT id FROM videos WHERE id=?", (video_id,)).fetchone())
        with patch.object(Path, "mkdir", side_effect=OSError(errno.ENOSPC, "disk full")):
            response = self.client.post(url, content=valid)
        self.assertEqual(response.status_code, 507)
        self.assertIn("Nicht genügend Speicherplatz", response.json()["detail"])

    def test_video_upload_requires_session_and_channel(self):
        with TestClient(self.client.app, base_url="https://testserver", headers={"origin": "https://testserver"}) as guest:
            response = guest.post("/SALVideos/api/videos/upload?ext=mp4", content=b"test")
            self.assertEqual(response.status_code, 401)
            self.assertIn("anmelden", response.json()["detail"])
        with video.database() as db:
            db.execute("DELETE FROM channels WHERE user_id=1")
        response = self.client.post("/SALVideos/api/videos/upload?ext=mp4", content=b"test")
        self.assertEqual(response.status_code, 403)
        self.assertIn("Kanal", response.json()["detail"])


if __name__ == "__main__":
    unittest.main()
