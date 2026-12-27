import base64
import gc
import hashlib
import json
import os
import re
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from cryptography.fernet import Fernet
from fastapi.testclient import TestClient
from itsdangerous import TimestampSigner

os.environ["SAL_VIDEO_SESSION_SECRET"] = "test-video-session-secret"
os.environ["SAL_MUSIC_API_KEY"] = "test-platform-key"
original_mkdir = Path.mkdir


def safe_mkdir(path, *args, **kwargs):
    if path == Path("/data"):
        return None
    return original_mkdir(path, *args, **kwargs)


with patch.object(Path, "mkdir", safe_mkdir):
    import app as video
    from modules import subscriptions as subs


class SubscriptionSystemTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.orig_data = video.DATA
        self.orig_info = video.INFO_DIR
        video.DATA = Path(self.tmp.name)
        video.INFO_DIR = video.DATA / "info"
        (video.DATA / "videos").mkdir(parents=True, exist_ok=True)
        video.init_database()

        self.vid_normal = "a" * 32
        self.vid_movie = "b" * 32
        (video.DATA / "videos" / "normal.mp4").write_bytes(b"\x00\x00\x00\x18ftypisom" + b"X" * 200)
        (video.DATA / "videos" / "movie.mp4").write_bytes(b"\x00\x00\x00\x18ftypisom" + b"Y" * 200)

        with video.database() as db:
            db.execute("INSERT INTO users (id, username, password_hash, is_admin) VALUES (1, 'admin', 'u', 1)")
            db.execute("INSERT INTO users (id, username, password_hash, is_vip) VALUES (2, 'vipowner', 'u', 1)")
            db.execute("INSERT INTO users (id, username, password_hash, is_premium) VALUES (3, 'premuser', 'u', 1)")
            db.execute("INSERT INTO users (id, username, password_hash) VALUES (4, 'freeuser', 'u')")
            for i in range(5, 16):
                db.execute("INSERT INTO users (id, username, password_hash) VALUES (?, ?, 'u')", (i, f"friend{i}"))

            db.execute("INSERT INTO channels (id, user_id, name, title) VALUES (10, 2, 'creator', 'Creator Kanal')")
            db.execute(
                "INSERT INTO videos (id, channel_id, filename, title, visibility, is_movie) VALUES (?, 10, 'normal.mp4', 'Normales Video', 'public', 0)",
                (self.vid_normal,),
            )
            db.execute(
                "INSERT INTO videos (id, channel_id, filename, title, visibility, is_movie, movie_genre, movie_year) VALUES (?, 10, 'movie.mp4', 'SAL Blockbuster', 'public', 1, 'Sci-Fi', '2026')",
                (self.vid_movie,),
            )
            # Bankdaten hinterlegen für Vorkasse-Tests
            for k, v in [("bank_recipient", "SAL GmbH"), ("bank_iban", "DE001234"), ("bank_bic", "TESTDEFF"), ("bank_name", "Testbank")]:
                db.execute("INSERT OR REPLACE INTO video_settings(key, value) VALUES (?, ?)", (k, v))

        self.headers = {"origin": "http://testserver"}

    def tearDown(self):
        video.DATA = self.orig_data
        video.INFO_DIR = self.orig_info
        gc.collect()
        try:
            self.tmp.cleanup()
        except PermissionError:
            pass

    def _client_for(self, uid: int, channel_id: int | None = None) -> TestClient:
        client = TestClient(video.app, follow_redirects=False)
        payload = {"uid": uid}
        if channel_id:
            payload["channel_id"] = channel_id
        session = base64.b64encode(json.dumps(payload).encode())
        client.cookies.set(
            "sal_video_session",
            TimestampSigner(video.SECRET).sign(session).decode(),
            path="/",
        )
        return client

    def test_premium_ad_free_except_premium_ads_and_badges(self):
        with video.database() as db:
            db.execute(
                "INSERT INTO ad_campaigns(title, filename, position, play_before, is_premium_ad, active) VALUES ('Standard Spot', 's.mp4', 'before', 1, 0, 1)"
            )

        free = self._client_for(4)
        prem = self._client_for(3)

        # Free-Nutzer sieht Standard-Werbung
        free_watch = free.get(f"/watch/{self.vid_normal}").text
        self.assertIn("Standard Spot", free_watch)

        # Premium-Nutzer sieht KEINE Standard-Werbung, aber sein Premium-Badge im Header
        prem_watch = prem.get(f"/watch/{self.vid_normal}").text
        self.assertNotIn("Standard Spot", prem_watch)
        self.assertIn('<span class="membership-badge">Premium</span>', prem_watch)

        # Jetzt Premium-Werbung hinzufügen -> wird auch Premium-Nutzern gezeigt!
        with video.database() as db:
            db.execute(
                "INSERT INTO ad_campaigns(title, filename, position, play_before, is_premium_ad, active) VALUES ('Exklusiv Premium Spot', 'p.mp4', 'before', 1, 1, 1)"
            )
        prem_watch2 = prem.get(f"/watch/{self.vid_normal}").text
        self.assertIn("Exklusiv Premium Spot", prem_watch2)
        self.assertNotIn("Standard Spot", prem_watch2)

    def test_sal_movies_sidebar_and_vip_only_access(self):
        free = self._client_for(4)
        vip = self._client_for(2)

        # Linke Sidebar enthält SAL Movies direkt unter SAL Music
        home = free.get("/").text
        self.assertIn("Zu SAL Music", home)
        self.assertIn("SAL Movies", home)
        self.assertLess(home.index("Zu SAL Music"), home.index("SAL Movies"))

        # Katalog zeigt Schloss für Free, Play-Button für VIP
        self.assertIn("VIP freischalten", free.get("/movies").text)
        self.assertIn("Film abspielen", vip.get("/movies").text)

        # Direkter Film-Aufruf & Media-Stream blockiert für Free (403), erlaubt für VIP (200)
        self.assertEqual(free.get(f"/watch/{self.vid_movie}").status_code, 403)
        self.assertEqual(free.get(f"/media/{self.vid_movie}").status_code, 403)
        self.assertEqual(vip.get(f"/watch/{self.vid_movie}").status_code, 200)

    def test_vip_group_max_10_split_billing_and_owner_assumes_share_on_leave(self):
        owner = self._client_for(2)
        friend5 = self._client_for(5)

        # VIP-Gruppe mit geteilter Zahlung erstellen
        r = owner.post("/vip-group/create", data={"name": "Familie SAL", "billing_mode": "split"}, headers=self.headers)
        self.assertEqual(r.status_code, 303)

        # 3 Freunde aufnehmen -> insgesamt 4 Personen (3 × 5,00 € + Owner 4,99 € = 19,99 €)
        for uid in (5, 6, 7):
            res = owner.post("/vip-group/members/add", data={"username": f"friend{uid}"}, headers=self.headers)
            self.assertEqual(res.status_code, 303)

        with video.database() as db:
            shares = {
                r["user_id"]: r["share_cents"]
                for r in db.execute("SELECT user_id, share_cents FROM vip_group_members").fetchall()
            }
        self.assertEqual(sum(shares.values()), 1999)
        self.assertEqual(shares[5], 500)
        self.assertEqual(shares[2], 499)

        # Freund 5 hat jetzt automatisch VIP-Zugang zu SAL Movies & VIP-Badge!
        self.assertEqual(friend5.get(f"/watch/{self.vid_movie}").status_code, 200)
        self.assertIn('<span class="membership-badge">VIP</span>', friend5.get("/movies").text)

        # Freund 5 verlässt die Gruppe -> Anteil (5,00 €) geht automatisch an den Gruppen-Inhaber!
        leave = friend5.post("/vip-group/leave", headers=self.headers)
        self.assertEqual(leave.status_code, 303)
        # Freund 5 verliert VIP-Zugang zu SAL Movies sofort
        self.assertEqual(friend5.get(f"/watch/{self.vid_movie}").status_code, 403)

        with video.database() as db:
            grp = db.execute("SELECT owner_assumed_cents FROM vip_groups WHERE owner_user_id=2").fetchone()
            rem_shares = {
                r["user_id"]: r["share_cents"]
                for r in db.execute("SELECT user_id, share_cents FROM vip_group_members").fetchall()
            }
        self.assertEqual(grp["owner_assumed_cents"], 500)
        self.assertEqual(sum(rem_shares.values()), 1999)

        # Gruppe bis 10 auffüllen -> 11. Person wird mit 409 abgewiesen!
        for uid in (5, 8, 9, 10, 11, 12, 13):
            res = owner.post("/vip-group/members/add", data={"username": f"friend{uid}"}, headers=self.headers)
            self.assertEqual(res.status_code, 303)
        full = owner.post("/vip-group/members/add", data={"username": "friend14"}, headers=self.headers)
        self.assertEqual(full.status_code, 409)

    def test_channel_memberships_require_admin_unlock_and_grant_badge(self):
        admin = self._client_for(1)
        creator = self._client_for(2, channel_id=10)
        fan = self._client_for(4)

        # Ohne Admin-Freischaltung darf Kanal keine Stufen anlegen (403)
        blocked = creator.post(
            "/studio/memberships/tiers",
            data={"title": "Supporter", "price_eur": "4,99", "badge_label": "Supporter"},
            headers=self.headers,
        )
        self.assertEqual(blocked.status_code, 403)

        # Admin schaltet Kanal 10 frei
        unlock = admin.post("/admin/channels/10/memberships-toggle", data={"enable": "1"}, headers=self.headers)
        self.assertEqual(unlock.status_code, 200)
        self.assertTrue(unlock.json()["memberships_enabled"])

        # Kanal legt Stufe an
        ok = creator.post(
            "/studio/memberships/tiers",
            data={"title": "Supporter", "price_eur": "4,99", "badge_label": "Gold-Fan", "description": "Danke!"},
            headers=self.headers,
        )
        self.assertEqual(ok.status_code, 303)

        # Kanal-Seite zeigt jetzt "Mitglied werden"
        ch_page = fan.get("/@creator").text
        self.assertIn("Mitglied werden", ch_page)

        # Fan bucht per Vorkasse & Admin bestätigt Überweisung
        with video.database() as db:
            tid = db.execute("SELECT id FROM channel_membership_tiers WHERE channel_id=10").fetchone()["id"]
        order_page = fan.post("/channels/10/membership/bank", data={"tier_id": str(tid)}, headers=self.headers)
        self.assertEqual(order_page.status_code, 200)
        m = re.search(r"CHM-[A-F0-9]+", order_page.text)
        self.assertIsNotNone(m)
        order_id = m.group(0)

        approve = admin.post(f"/admin/bank-orders/{order_id}/approve", headers=self.headers)
        self.assertEqual(approve.status_code, 303)

        # Fan bekommt zusätzlich Premium -> Kanal-Mitgliedschafts-Badge muss als ERSTES vor Premium stehen!
        with video.database() as db:
            db.execute("UPDATE users SET is_premium=1 WHERE id=4")
            db.execute("INSERT INTO channels (id, user_id, name, title, memberships_enabled) VALUES (20, 3, 'otherch', 'Anderer Kanal', 1)")

        # Fan sieht jetzt aktives Mitglied-Badge auf dem Kanal & in Kommentaren VOR Premium
        self.assertIn("Mitglied: Gold-Fan", fan.get("/@creator").text)
        fan.post(f"/watch/{self.vid_normal}/comments", data={"body": "Tolles Video!"}, headers=self.headers)
        watch_html = fan.get(f"/watch/{self.vid_normal}").text
        self.assertIn("★ Gold-Fan", watch_html)
        comment_slice = watch_html[watch_html.index('id="comment-list"'):]
        self.assertLess(comment_slice.index("★ Gold-Fan"), comment_slice.index(">Premium<"))

        # Anderer Kanal darf denselben Mitgliedschaftsnamen oder dasselbe Badge nicht verwenden (409)
        other_creator = self._client_for(3, channel_id=20)
        dup_title = other_creator.post(
            "/studio/memberships/tiers",
            data={"title": "supporter", "price_eur": "5,99", "badge_label": "EigenesBadge"},
            headers=self.headers,
        )
        self.assertEqual(dup_title.status_code, 409)
        dup_badge = other_creator.post(
            "/studio/memberships/tiers",
            data={"title": "Eigene Stufe", "price_eur": "5,99", "badge_label": "gold-fan"},
            headers=self.headers,
        )
        self.assertEqual(dup_badge.status_code, 409)

    def test_paypal_checkout_and_verified_return_activates_vip(self):
        # PayPal-Credentials speichern
        cipher = Fernet(
            base64.urlsafe_b64encode(
                hashlib.sha256(("sal-video-paypal:" + os.environ["SAL_VIDEO_SESSION_SECRET"]).encode()).digest()
            )
        )
        enc_secret = cipher.encrypt(b"dummy-secret").decode()
        with video.database() as db:
            db.execute("INSERT OR REPLACE INTO video_settings(key,value) VALUES ('paypal_client_id','cid-123')")
            db.execute("INSERT OR REPLACE INTO video_settings(key,value) VALUES ('paypal_client_secret',?)", (enc_secret,))
            db.execute("INSERT OR REPLACE INTO video_settings(key,value) VALUES ('paypal_environment','sandbox')")

        free = self._client_for(4)

        mock_client = MagicMock()
        mock_client.__enter__.return_value = mock_client
        # 1. Token + 2. Create Order + 3. Token + 4. Capture Order
        tok_resp = MagicMock(json=lambda: {"access_token": "tok-1"})
        order_resp = MagicMock(
            json=lambda: {
                "id": "ORDER-999",
                "links": [{"rel": "approve", "href": "https://www.sandbox.paypal.com/checkoutnow?token=ORDER-999"}],
            }
        )
        cap_resp = MagicMock(json=lambda: {"id": "ORDER-999", "status": "COMPLETED"})
        mock_client.post.side_effect = [tok_resp, order_resp, tok_resp, cap_resp]

        with patch.object(subs.httpx, "Client", return_value=mock_client):
            start = free.post("/paypal/checkout", data={"kind": "vip"}, headers=self.headers)
            self.assertEqual(start.status_code, 303)
            self.assertIn("sandbox.paypal.com", start.headers["location"])

            with video.database() as db:
                chk_id = db.execute("SELECT id FROM paypal_checkouts WHERE user_id=4").fetchone()["id"]

            ret = free.get(f"/paypal/return?checkout={chk_id}&token=ORDER-999")
            self.assertEqual(ret.status_code, 200)
            self.assertIn("VIP-Mitgliedschaft wurde erfolgreich aktiviert", ret.text)

        # Benutzer 4 hat jetzt VIP & Zugang zu SAL Movies!
        self.assertEqual(free.get(f"/watch/{self.vid_movie}").status_code, 200)


if __name__ == "__main__":
    unittest.main()
