import base64
import gc
import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient
from itsdangerous import TimestampSigner

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

os.environ.setdefault("SAL_VIDEO_SESSION_SECRET", "test-secret-live-stage-1234567890")
os.environ.setdefault("SAL_MEDIA_AUTH_KEY", "internal-live-test-key")

_orig_mkdir = Path.mkdir


def _safe_mkdir(path, *args, **kwargs):
    if path == Path("/data") or str(path).startswith("\\data"):
        return None
    return _orig_mkdir(path, *args, **kwargs)


with patch.object(Path, "mkdir", _safe_mkdir):
    import app as video
from modules.live_stage import build_restreamer_process_payload, make_stage_token, verify_stage_token
from youtube_oauth import cipher


class LiveStageAndRestreamTest(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.old_data = video.DATA
        self.old_info = video.INFO_DIR
        video.DATA = Path(self.tmpdir.name)
        video.INFO_DIR = video.DATA / "info"
        video.init_database()
        with video.database() as db:
            db.execute(
                "INSERT INTO users (id, username, password_hash, is_admin) VALUES (1, 'hostadmin', 'hash', 1)"
            )
            db.execute(
                "INSERT INTO users (id, username, password_hash, is_admin) VALUES (2, 'viewer_max', 'hash', 0)"
            )
            db.execute(
                "INSERT INTO channels (id, user_id, name, title, description) VALUES (10, 1, 'hostch', 'Host Kanal', '')"
            )
            db.execute(
                "INSERT INTO channel_live_settings (channel_id, title, description, enabled, live_public) VALUES (10, 'Abend-Live', 'Beschreibung', 1, 1)"
            )
        from fastapi import FastAPI
        wrapper = FastAPI()
        wrapper.mount("/SALVideos", video.app)
        self.client = TestClient(wrapper, base_url="https://testserver")
        self.client.headers.update({"origin": "https://testserver", "host": "testserver"})
        self._login(1, is_admin=True)

    def tearDown(self):
        video.DATA = self.old_data
        video.INFO_DIR = self.old_info
        gc.collect()
        try:
            self.tmpdir.cleanup()
        except PermissionError:
            pass

    def _login(self, uid: int, is_admin: bool = False):
        self.client.cookies.clear()
        payload = {"uid": uid, "channel_id": 10 if uid == 1 else None}
        if is_admin:
            payload["admin_until"] = int(time.time()) + 3600
        raw = base64.b64encode(json.dumps(payload).encode())
        signed = TimestampSigner(video.SECRET).sign(raw).decode()
        self.client.cookies.set("sal_video_session", signed, path="/SALVideos")

    def test_restream_payload_is_youtube_facebook_compliant(self):
        payload = build_restreamer_process_payload(
            "sal-video-1234",
            "YouTube Live",
            "http://sal-restream:secret@mediamtx:8888/video-10/index.m3u8",
            "rtmps://a.rtmps.youtube.com/live2/my-key",
        )
        out_opts = payload["output"][0]["options"]
        self.assertIn("libx264", out_opts)
        self.assertIn("yuv420p", out_opts)
        self.assertIn("aac", out_opts)
        self.assertIn("44100", out_opts)
        self.assertIn("flv", out_opts)
        self.assertNotIn("copy", out_opts)

    def test_restream_allows_facebook_twitch_and_exposes_last_log(self):
        calls = []

        def fake_restream(method, path, payload=None):
            calls.append((method, path, payload))
            if method == "GET":
                pid = calls[0][2]["id"]
                return [{"id": pid, "state": {"order": "start", "exec": "failed", "last_logline": "Connection refused"}}]
            return {}

        with patch.object(video, "restream_request", side_effect=fake_restream):
            fb = self.client.post(
                "/SALVideos/studio/live/restream",
                data={
                    "name": "Facebook Live",
                    "address": "rtmps://live-api-s.facebook.com:443/rtmp/",
                    "stream_key": "FB-12345-0-abc",
                },
            )
            self.assertEqual(fb.status_code, 200)
            self.assertEqual(
                calls[-1][2]["output"][0]["address"],
                "rtmps://live-api-s.facebook.com:443/rtmp/FB-12345-0-abc",
            )
            self.assertIn("libx264", calls[-1][2]["output"][0]["options"])

            tw = self.client.post(
                "/SALVideos/studio/live/restream",
                data={"name": "Twitch", "address": "rtmps://live.twitch.tv/app/live_abc"},
            )
            self.assertEqual(tw.status_code, 200)

            bad = self.client.post(
                "/SALVideos/studio/live/restream",
                data={"name": "Local", "address": "rtmp://localhost/live/key"},
            )
            self.assertEqual(bad.status_code, 422)

            listing = self.client.get("/SALVideos/studio/live/restream").json()
            self.assertEqual(listing["targets"][0]["last_log"], "Connection refused")

    def test_one_click_youtube_status_and_auto_restream(self):
        # 1. Noch nicht konfiguriert
        st0 = self.client.get("/SALVideos/studio/live/youtube-status")
        self.assertEqual(st0.status_code, 200)
        self.assertFalse(st0.json()["oauth_configured"])
        self.assertFalse(st0.json()["connected"])
        self.assertIn("next=live", st0.json()["connect_url"])

        # 2. OAuth konfiguriert + YouTube-Kanal verbunden
        with video.database() as db:
            db.execute(
                "INSERT OR REPLACE INTO video_settings(key,value) VALUES ('youtube_client_id','cid-123')"
            )
            db.execute(
                "INSERT OR REPLACE INTO video_settings(key,value) VALUES ('youtube_client_secret',?)",
                (cipher().encrypt(b"csec-456").decode(),),
            )
            db.execute(
                "CREATE TABLE IF NOT EXISTS youtube_channel_connections (channel_id INTEGER PRIMARY KEY, youtube_channel_id TEXT NOT NULL, youtube_title TEXT NOT NULL, refresh_token TEXT NOT NULL)"
            )
            db.execute(
                "INSERT INTO youtube_channel_connections(channel_id,youtube_channel_id,youtube_title,refresh_token) VALUES (10,'UC_TEST','SAL Official YT',?)",
                (cipher().encrypt(b"refresh-xyz").decode(),),
            )

        st1 = self.client.get("/SALVideos/studio/live/youtube-status").json()
        self.assertTrue(st1["oauth_configured"])
        self.assertTrue(st1["connected"])
        self.assertEqual(st1["youtube_title"], "SAL Official YT")

        # 3. 1-Klick YouTube-Auto-Restream
        class FakeResp:
            def __init__(self, data, status_code=200):
                self._data = data
                self.status_code = status_code

            def raise_for_status(self):
                if self.status_code >= 400:
                    raise RuntimeError("http error")

            def json(self):
                return self._data

        class FakeHttpxClient:
            def __init__(self, *a, **kw):
                pass

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def post(self, url, **kw):
                if "oauth2.googleapis.com" in url:
                    return FakeResp({"access_token": "acc-token"})
                if "liveBroadcasts/bind" in url:
                    return FakeResp({"id": "bc-1"})
                if "liveBroadcasts" in url:
                    return FakeResp({"id": "bc-1"})
                return FakeResp({})

            def get(self, url, **kw):
                return FakeResp(
                    {
                        "items": [
                            {
                                "id": "ls-1",
                                "cdn": {
                                    "ingestionInfo": {
                                        "rtmpsIngestionAddress": "rtmps://a.rtmps.youtube.com/live2",
                                        "streamName": "yt-auto-key-999",
                                    }
                                },
                            }
                        ]
                    }
                )

        restream_calls = []

        def fake_restream(method, path, payload=None):
            restream_calls.append((method, path, payload))
            return {}

        with patch("modules.live_stage.httpx.Client", FakeHttpxClient), patch.object(
            video, "restream_request", side_effect=fake_restream
        ):
            res = self.client.post("/SALVideos/studio/live/youtube-auto-restream", data={"privacy": "public"})
            self.assertEqual(res.status_code, 200)
            self.assertTrue(res.json()["ok"])
            self.assertEqual(
                restream_calls[-1][2]["output"][0]["address"],
                "rtmps://a.rtmps.youtube.com/live2/yt-auto-key-999",
            )

    def test_chat_invite_auto_creates_room_shows_banner_and_native_guest_page(self):
        with video.database() as db:
            db.execute(
                "INSERT INTO channel_live_chat(id,channel_id,user_id,body) VALUES (201,10,2,'Hol mich mal rein!')"
            )
        # Ohne vorherigen Gast-Raum direkt aus dem Chat einladen:
        inv = self.client.post("/SALVideos/studio/live/guests/invite/201")
        self.assertEqual(inv.status_code, 200)
        invite_url = inv.json()["invite_url"]

        # Zuschauer 2 sieht my_invite_url direkt in /api/live/10/chat
        self._login(2, is_admin=False)
        chat_data = self.client.get("/SALVideos/api/live/10/chat").json()
        self.assertEqual(chat_data["my_invite_url"], invite_url)

        # Native Live-Gast-Seite öffnet sich ohne externes VDO.Ninja-Iframe
        guest_page = self.client.get(invite_url)
        self.assertEqual(guest_page.status_code, 200)
        self.assertIn("Als Live-Gast bei Host Kanal", guest_page.text)
        self.assertIn("/stage", guest_page.text)
        self.assertNotIn("rtc.ninja", guest_page.text)

    def test_stage_layout_switching_and_webrtc_signaling(self):
        # Layout umschalten: grid -> host_focus -> spotlight
        for mode, spot in (("grid", ""), ("host_focus", ""), ("spotlight", "guest-2-abcd")):
            res = self.client.post(
                "/SALVideos/studio/live/stage/layout",
                data={"layout_mode": mode, "spotlight_id": spot},
            )
            self.assertEqual(res.status_code, 200)
            st = self.client.get("/SALVideos/api/live/10/stage/state").json()
            self.assertEqual(st["layout"]["layout_mode"], mode)
            self.assertEqual(st["layout"]["spotlight_id"], spot)

        # Ungültiges Layout abgelehnt
        self.assertEqual(
            self.client.post("/SALVideos/studio/live/stage/layout", data={"layout_mode": "invalid"}).status_code,
            422,
        )

        # Token & WebRTC Signaling zwischen Gast und Host
        pid = "guest-2-abcd"
        exp = int(time.time()) + 3600
        tok = make_stage_token(10, pid, exp)
        self.assertTrue(verify_stage_token(tok, 10, pid))
        self.assertFalse(verify_stage_token(tok, 11, pid))

        # Gast tritt bei und sendet Offer
        self._login(2, is_admin=False)
        self.assertEqual(
            self.client.post(
                "/SALVideos/api/live/10/stage/join",
                data={"participant_id": pid, "token": tok, "display_name": "Max"},
            ).status_code,
            200,
        )
        self.assertEqual(
            self.client.post(
                "/SALVideos/api/live/10/stage/signal",
                data={
                    "participant_id": pid,
                    "token": tok,
                    "to_id": "host",
                    "kind": "offer",
                    "payload": json.dumps({"type": "offer", "sdp": "v=0..."}),
                },
            ).status_code,
            200,
        )

        # Host pollt Signale und sieht Gast + Offer
        self._login(1, is_admin=True)
        host_sigs = self.client.get("/SALVideos/api/live/10/stage/signals?participant_id=host").json()
        self.assertEqual(len(host_sigs["signals"]), 1)
        self.assertEqual(host_sigs["signals"][0]["kind"], "offer")
        self.assertEqual(host_sigs["participants"][0]["display_name"], "Max")

        # Host sendet Answer zurück
        self.assertEqual(
            self.client.post(
                "/SALVideos/api/live/10/stage/signal",
                data={
                    "participant_id": "host",
                    "to_id": pid,
                    "kind": "answer",
                    "payload": json.dumps({"type": "answer", "sdp": "v=0-ans"}),
                },
            ).status_code,
            200,
        )

        # Gast empfängt Answer
        self._login(2, is_admin=False)
        guest_sigs = self.client.get(
            f"/SALVideos/api/live/10/stage/signals?participant_id={pid}&token={tok}"
        ).json()
        self.assertEqual(len(guest_sigs["signals"]), 1)
        self.assertEqual(guest_sigs["signals"][0]["kind"], "answer")

        # Host entfernt Gast -> Gast erhält 410 Gone
        self._login(1, is_admin=True)
        self.assertEqual(self.client.post(f"/SALVideos/studio/live/stage/kick/{pid}").status_code, 200)
        self._login(2, is_admin=False)
        self.assertEqual(
            self.client.get(f"/SALVideos/api/live/10/stage/signals?participant_id={pid}&token={tok}").status_code,
            410,
        )

    def test_live_studio_page_renders_stage_controls_and_youtube_box(self):
        res = self.client.get("/SALVideos/studio/live")
        self.assertEqual(res.status_code, 200)
        html = res.text
        self.assertIn("data-live-canvas", html)
        self.assertIn("data-stage-controls", html)
        self.assertIn('data-layout-btn="grid"', html)
        self.assertIn('data-layout-btn="host_focus"', html)
        self.assertIn('data-layout-btn="spotlight"', html)
        self.assertIn("data-yt-restream", html)
        self.assertIn('data-rtmp-preset="facebook"', html)
        # Aufklappbare Bereiche für Teilen/Einbetten & Streaming-Links/Keys (standardmäßig eingeklappt)
        self.assertIn("<details class=\"live-accordion live-pane\" data-pane=\"encoder\" data-encoder-accordion>", html)
        self.assertIn("<details class=\"live-accordion\" data-share-accordion>", html)
        # Webcam-Buttons stehen direkt unter der Video-Vorschau, oberhalb der Detail-Tabs & Teilen-Box
        pos_preview = html.index("data-live-preview-wrap")
        pos_webcam = html.index('data-pane="webcam"')
        pos_tabs = html.index("data-detail-tabs")
        pos_share = html.index("data-share-accordion")
        self.assertLess(pos_preview, pos_webcam)
        self.assertLess(pos_webcam, pos_tabs)
        self.assertLess(pos_tabs, pos_share)
        self.assertIn("data-camera-flip", html)
        self.assertIn("data-host-camera-select", html)
        self.assertIn("data-host-mic-select", html)
        self.assertIn("data-host-mic-mute", html)
        self.assertIn("data-host-video-hide", html)
        self.assertIn("data-host-mic-gain", html)
        self.assertIn("data-host-mic-vu", html)
        self.assertIn("data-host-monitor-vol", html)
        self.assertIn("data-host-speaker-mute", html)
        self.assertIn("Mikrofon-Lautstärke", html)
        self.assertIn("Lautsprecher-Lautstärke", html)
        self.assertIn('data-channel-handle="hostch"', html)
        self.assertIn("/@hostch/live", html)
        # Mobile Ansicht & Chat-Overlay im Stream
        self.assertIn('data-detail-tab="chat"', html)
        self.assertIn('data-detail-tab="chat_sources"', html)
        self.assertIn("data-chat-sources", html)
        self.assertIn("data-studio-chat-overlay", html)
        self.assertNotIn("data-studio-chat-overlay hidden", html)
        self.assertIn("data-studio-overlay-toggle", html)
        self.assertIn("data-preview-fullscreen", html)

    def test_live_watch_page_renders_mobile_chat_overlay_and_fullscreen(self):
        res = self.client.get("/SALVideos/live/10")
        self.assertEqual(res.status_code, 200)
        html = res.text
        self.assertIn("data-live-video-wrap", html)
        self.assertIn("data-live-overlay", html)
        self.assertNotIn('data-live-overlay data-live-chat data-channel-id="10" hidden', html)
        self.assertIn("data-overlay-toggle", html)
        self.assertIn("data-watch-fullscreen", html)
        self.assertIn("Chat im Stream ausblenden", html)
        self.assertIn("data-live-viewers", html)
        self.assertIn("data-viewer-count", html)
        self.assertIn("data-viewer-list", html)
        # Kanal-Handle Live-Route /@<handle>/live (auch case-insensitive)
        by_handle = self.client.get("/SALVideos/@hostch/live")
        self.assertEqual(by_handle.status_code, 200)
        self.assertIn("data-live-video-wrap", by_handle.text)
        by_handle_ci = self.client.get("/SALVideos/@HOSTCH/live")
        self.assertEqual(by_handle_ci.status_code, 200)
        # Vorschau-Embed (?preview=1) ohne Scrollleisten & ohne Video-Controls
        preview_res = self.client.get("/SALVideos/live/10/embed?preview=1")
        self.assertEqual(preview_res.status_code, 200)
        self.assertIn("overflow:hidden!important", preview_res.text)
        self.assertNotIn('<video id="live-player" controls', preview_res.text)

    def test_anonymous_guest_can_chat_rename_and_be_invited_to_live(self):
        # Nicht angemeldeter Gast öffnet die Live-Seite
        self.client.cookies.clear()
        watch = self.client.get("/SALVideos/live/10")
        self.assertEqual(watch.status_code, 200)
        self.assertIn("data-guest-name-input", watch.text)
        self.assertIn("data-guest-name-save", watch.text)
        self.assertIn("data-live-chat-form", watch.text)
        self.assertIn("sal_live_guest", watch.cookies)
        guest_cookie = watch.cookies["sal_live_guest"]

        # Gast liest Chat und hat einen Gast-XXXX Standardnamen
        chat0 = self.client.get("/SALVideos/api/live/10/chat").json()
        self.assertTrue(chat0["viewer_is_guest"])
        self.assertRegex(chat0["guest_name"], r"^Gast-\d{4}$")

        # Gast sendet eine Chat-Nachricht ohne Account
        send = self.client.post("/SALVideos/api/live/10/chat", data={"body": "Hallo aus dem Gast-Chat!"})
        self.assertEqual(send.status_code, 200)
        chat1 = self.client.get("/SALVideos/api/live/10/chat").json()
        self.assertEqual(len(chat1["messages"]), 1)
        msg = chat1["messages"][0]
        self.assertEqual(msg["body"], "Hallo aus dem Gast-Chat!")
        self.assertTrue(msg["is_guest"])
        self.assertTrue(msg["is_self"])
        msg_id = msg["id"]

        # Gast passt seinen Namen an
        rename = self.client.post("/SALVideos/api/live/10/chat/guest-name", data={"name": "DJ Gast"})
        self.assertEqual(rename.status_code, 200)
        self.assertEqual(rename.json()["guest_name"], "DJ Gast")
        chat2 = self.client.get("/SALVideos/api/live/10/chat").json()
        self.assertEqual(chat2["guest_name"], "DJ Gast")
        self.assertEqual(chat2["messages"][0]["username"], "DJ Gast")

        # Host lädt den unauthentifizierten Gast aus dem Chat ins Live ein
        self._login(1, is_admin=True)
        inv = self.client.post(f"/SALVideos/studio/live/guests/invite/{msg_id}")
        self.assertEqual(inv.status_code, 200)
        invite_url = inv.json()["invite_url"]

        # Ein anderer Gast sieht die Einladung NICHT und darf sie nicht öffnen
        self.client.cookies.clear()
        other_chat = self.client.get("/SALVideos/api/live/10/chat").json()
        self.assertEqual(other_chat["my_invite_url"], "")
        self.assertEqual(self.client.get(invite_url).status_code, 404)

        # Der eingeladene Gast sieht das Banner und kann direkt mit Kamera beitreten
        self.client.cookies.clear()
        self.client.cookies.set("sal_live_guest", guest_cookie, path="/")
        guest_chat = self.client.get("/SALVideos/api/live/10/chat").json()
        self.assertEqual(guest_chat["my_invite_url"], invite_url)
        guest_page = self.client.get(invite_url)
        self.assertEqual(guest_page.status_code, 200)
        self.assertIn("DJ Gast", guest_page.text)
        self.assertIn("/stage", guest_page.text)
        # Standalone-Gastseite wird nicht von Portal-Light-CSS überschrieben & bietet Audio-/Screen-Fallback
        self.assertNotIn("video-global-search", guest_page.text)
        self.assertIn("btn-join-audio", guest_page.text)
        self.assertIn("btn-join-screen", guest_page.text)
        self.assertIn("sel-camera", guest_page.text)
        self.assertNotIn("local-cam", guest_page.text)
        self.assertIn("btn-chat-overlay", guest_page.text)
        self.assertIn("stage-chat-overlay", guest_page.text)
        self.assertIn("btn-chat-panel", guest_page.text)
        self.assertIn("guest-chat-panel", guest_page.text)
        self.assertIn("guest-viewers-box", guest_page.text)
        self.assertIn("guest-viewer-count", guest_page.text)
        self.assertIn("guest-mic-gain", guest_page.text)
        self.assertIn("guest-mic-vu", guest_page.text)
        self.assertIn("guest-stage-vol", guest_page.text)

    def test_multi_guest_up_to_20_and_room_persistence(self):
        # 1. Chat-Einladung erstellen
        with video.database() as db:
            db.execute(
                "INSERT INTO channel_live_chat(id,channel_id,user_id,body) VALUES (301,10,2,'Ich will auch rein!')"
            )
        inv1 = self.client.post("/SALVideos/studio/live/guests/invite/301")
        self.assertEqual(inv1.status_code, 200)
        chat_invite_url = inv1.json()["invite_url"]

        # 2. Multi-Gast-Link erstellen darf bestehende Chat-Einladung NICHT ungültig machen
        room_res = self.client.post("/SALVideos/studio/live/guests")
        self.assertEqual(room_res.status_code, 200)
        self.assertEqual(room_res.json()["max_guests"], 20)
        self._login(2, is_admin=False)
        self.assertEqual(self.client.get(chat_invite_url).status_code, 200)

        # 3. 20 gleichzeitige Gäste treten der Bühne bei, der 21. wird sauber mit 429 abgelehnt
        exp = int(time.time()) + 3600
        for idx in range(1, 21):
            pid = f"guest-multi-{idx:02d}"
            tok = make_stage_token(10, pid, exp)
            r = self.client.post(
                "/SALVideos/api/live/10/stage/join",
                data={"participant_id": pid, "token": tok, "display_name": f"Gast {idx}"},
            )
            self.assertEqual(r.status_code, 200)

        pid21 = "guest-multi-21"
        tok21 = make_stage_token(10, pid21, exp)
        r21 = self.client.post(
            "/SALVideos/api/live/10/stage/join",
            data={"participant_id": pid21, "token": tok21, "display_name": "Gast 21"},
        )
        self.assertEqual(r21.status_code, 429)

        # Host sieht alle 20 aktiven Gäste in den Stage-Signalen
        self._login(1, is_admin=True)
        sigs = self.client.get("/SALVideos/api/live/10/stage/signals?participant_id=host").json()
        self.assertEqual(len(sigs["participants"]), 20)
        self.assertEqual(sigs["max_guests"], 20)

    def test_public_viewer_count_and_viewer_list(self):
        # Studio-Abruf (?studio=1) zählt Host nicht als Zuschauer
        self._login(1, is_admin=True)
        studio_chat = self.client.get("/SALVideos/api/live/10/chat?studio=1").json()
        self.assertEqual(studio_chat["viewer_count"], 0)
        self.assertEqual(studio_chat["viewers"], [])

        # Angemeldeter Zuschauer 2 schaut zu
        self._login(2, is_admin=False)
        v2 = self.client.get("/SALVideos/api/live/10/chat").json()
        self.assertEqual(v2["viewer_count"], 1)
        self.assertEqual(v2["viewers"][0]["name"], "viewer_max")

        # Anonymer Gast schaut ebenfalls zu -> öffentlich 2 Zuschauer einsehbar
        self.client.cookies.clear()
        g_chat = self.client.get("/SALVideos/api/live/10/chat").json()
        self.assertEqual(g_chat["viewer_count"], 2)
        public_viewers = self.client.get("/SALVideos/api/live/10/viewers").json()
        self.assertEqual(public_viewers["viewer_count"], 2)
        names = {v["name"] for v in public_viewers["viewers"]}
        self.assertIn("viewer_max", names)
        self.assertIn(g_chat["guest_name"], names)

        # Gast verlässt Stream -> Zähler sinkt sofort auf 1
        self.assertEqual(self.client.post("/SALVideos/api/live/10/viewers/leave").status_code, 200)
        after_leave = self.client.get("/SALVideos/api/live/10/viewers?passive=1").json()
        self.assertEqual(after_leave["viewer_count"], 1)

    def test_guest_state_signal_updates_brb_and_self_mute(self):
        pid = "guest-brb-01"
        exp = int(time.time()) + 3600
        tok = make_stage_token(10, pid, exp)
        self._login(2, is_admin=False)
        self.assertEqual(
            self.client.post(
                "/SALVideos/api/live/10/stage/join",
                data={"participant_id": pid, "token": tok, "display_name": "Sandra"},
            ).status_code,
            200,
        )
        res = self.client.post(
            "/SALVideos/api/live/10/stage/signal",
            data={
                "participant_id": pid,
                "token": tok,
                "to_id": "host",
                "kind": "state",
                "payload": json.dumps({"video_hidden": True, "self_muted": True}),
            },
        )
        self.assertEqual(res.status_code, 200)
        self._login(1, is_admin=True)
        sigs = self.client.get("/SALVideos/api/live/10/stage/signals?participant_id=host").json()
        p = next(x for x in sigs["participants"] if x["id"] == pid)
        self.assertEqual(p["video_hidden"], 1)
        self.assertEqual(p["self_muted"], 1)

    def test_channel_page_shows_live_preview_and_hides_trailer_while_live(self):
        with video.database() as db:
            db.execute(
                "INSERT INTO videos (id, channel_id, filename, title, description, visibility) VALUES ('trailer01', 10, 't.mp4', 'Mein Kanaltrailer', 'Trailer-Text', 'public')"
            )
            db.execute("UPDATE channels SET trailer_video_id='trailer01' WHERE id=10")

        # Während der Kanal live streamt: Live-Vorschau anzeigen, Kanaltrailer ausblenden
        with patch.object(video, "live_ready_paths", return_value={"video-10"}):
            res_live = self.client.get("/SALVideos/@hostch")
        self.assertEqual(res_live.status_code, 200)
        self.assertIn('class="channel-live-hero"', res_live.text)
        self.assertIn("/SALVideos/live/10/embed?preview=1", res_live.text)
        self.assertIn("/SALVideos/@hostch/live", res_live.text)
        self.assertIn("Abend-Live", res_live.text)
        self.assertIn("Beschreibung", res_live.text)
        self.assertNotIn('class="channel-trailer"', res_live.text)
        self.assertNotIn("Mein Kanaltrailer", res_live.text)

        # Wenn der Kanal NICHT live ist: Kanaltrailer normal anzeigen, keine Live-Vorschau
        with patch.object(video, "live_ready_paths", return_value=set()):
            res_off = self.client.get("/SALVideos/@hostch")
        self.assertEqual(res_off.status_code, 200)
        self.assertIn('class="channel-trailer"', res_off.text)
        self.assertIn("Mein Kanaltrailer", res_off.text)
        self.assertNotIn('class="channel-live-hero"', res_off.text)

    def test_external_chat_bridge_youtube_and_facebook_ingest_and_dedup(self):
        from modules.live_chat_bridge import (
            extract_facebook_video_id,
            extract_youtube_video_id,
            parse_youtube_innertube_actions,
        )

        self.assertEqual(extract_youtube_video_id("https://www.youtube.com/watch?v=dQw4w9WgXcQ"), "dQw4w9WgXcQ")
        self.assertEqual(extract_youtube_video_id("https://youtu.be/dQw4w9WgXcQ?t=5"), "dQw4w9WgXcQ")
        self.assertEqual(extract_youtube_video_id("https://www.youtube.com/live/dQw4w9WgXcQ"), "dQw4w9WgXcQ")
        self.assertEqual(extract_facebook_video_id("https://www.facebook.com/page/videos/123456789012/"), "123456789012")

        yt_msgs, cont, delay = parse_youtube_innertube_actions(
            {
                "continuationContents": {
                    "liveChatContinuation": {
                        "actions": [
                            {
                                "addChatItemAction": {
                                    "item": {
                                        "liveChatTextMessageRenderer": {
                                            "id": "yt-msg-1",
                                            "authorName": {"simpleText": "YT Fan"},
                                            "message": {"runs": [{"text": "Hallo von YouTube!"}]},
                                            "authorPhoto": {"thumbnails": [{"url": "https://yt3.ggpht.com/a.jpg"}]},
                                        }
                                    }
                                }
                            }
                        ],
                        "continuations": [{"timedContinuationData": {"continuation": "tok123", "timeoutMs": 5000}}],
                    }
                }
            }
        )
        self.assertEqual(len(yt_msgs), 1)
        self.assertEqual(yt_msgs[0]["author"], "YT Fan")
        self.assertEqual(cont, "tok123")
        self.assertEqual(delay, 5000)

        # Studio Chat-Quellen abrufen -> erzeugt Bridge-Token & Bookmarklet
        src_res = self.client.get("/SALVideos/studio/live/chat-sources")
        self.assertEqual(src_res.status_code, 200)
        src_data = src_res.json()
        self.assertIn("/api/live/10/chat/bridge/", src_data["bridge_url"])
        self.assertTrue(src_data["bookmarklet"].startswith("javascript:"))
        bridge_path = "/SALVideos" + src_data["bridge_url"].split("/SALVideos", 1)[1]

        # Ungültiger Token wird mit 403 abgelehnt
        bad = self.client.post(
            "/SALVideos/api/live/10/chat/bridge/invalidtoken12345678",
            json={"platform": "facebook", "author": "Hacker", "text": "Nope"},
        )
        self.assertEqual(bad.status_code, 403)

        # Facebook- & YouTube-Nachrichten über Bridge einliefern (+ Deduplizierung prüfen)
        ok1 = self.client.post(
            bridge_path,
            json={
                "platform": "facebook",
                "messages": [
                    {"author": "Lisa FB", "text": "Grüße aus Facebook!", "external_id": "fb-100"},
                    {"author": "Lisa FB", "text": "Grüße aus Facebook!", "external_id": "fb-100"},
                ],
            },
        )
        self.assertEqual(ok1.status_code, 200)
        self.assertEqual(ok1.json()["inserted"], 1)

        ok2 = self.client.post(
            bridge_path,
            json={"platform": "youtube", "author": "Max YT", "text": "Mega Stream!", "external_id": "yt-200"},
        )
        self.assertEqual(ok2.status_code, 200)
        self.assertEqual(ok2.json()["inserted"], 1)

        chat = self.client.get("/SALVideos/api/live/10/chat?studio=1").json()
        by_author = {m["username"]: m for m in chat["messages"]}
        self.assertEqual(by_author["Lisa FB"]["source_platform"], "facebook")
        self.assertEqual(by_author["Max YT"]["source_platform"], "youtube")
        self.assertFalse(by_author["Lisa FB"]["is_guest"])


if __name__ == "__main__":
    unittest.main()
