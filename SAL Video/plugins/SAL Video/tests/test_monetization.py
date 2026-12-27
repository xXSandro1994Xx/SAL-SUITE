import base64
import gc
import json
import os
import re
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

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
    import ads as ads_mod
    from modules import monetization as mon


class MonetizationAndSalCoinsTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.orig_data = video.DATA
        self.orig_info = video.INFO_DIR
        self.orig_ad_dir = ads_mod.AD_DIR
        video.DATA = Path(self.tmp.name)
        video.INFO_DIR = video.DATA / "info"
        ads_mod.AD_DIR = video.DATA / "ads"
        (video.DATA / "videos").mkdir(parents=True, exist_ok=True)
        video.init_database()

        self.vid = "a" * 32
        with video.database() as db:
            db.execute("INSERT INTO users (id, username, password_hash, is_admin) VALUES (1, 'admin', 'u', 1)")
            db.execute("INSERT INTO users (id, username, password_hash) VALUES (2, 'creator', 'u'), (3, 'fan', 'u')")
            db.execute("INSERT INTO channels (id, user_id, name, title, memberships_enabled) VALUES (10, 2, 'creator', 'Creator Kanal', 1)")
            db.execute(
                "INSERT INTO videos (id, channel_id, filename, title, visibility) VALUES (?, 10, 'clip.mp4', 'Monetarisierungs-Video', 'public')",
                (self.vid,),
            )
            for k, v in [("bank_recipient", "SAL GmbH"), ("bank_iban", "DE001234"), ("bank_bic", "TESTDEFF"), ("bank_name", "Testbank")]:
                db.execute("INSERT OR REPLACE INTO video_settings(key, value) VALUES (?, ?)", (k, v))

        self.headers = {"origin": "http://testserver"}

    def tearDown(self):
        video.DATA = self.orig_data
        video.INFO_DIR = self.orig_info
        ads_mod.AD_DIR = self.orig_ad_dir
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

    def test_channel_membership_70_30_split_sal_coins_and_payout(self):
        # 15,00 € -> exakt 10,50 SAL Coins (70 %) für Kanal-Inhaber & 4,50 € (30 %) für Plattform
        self.assertEqual(mon.split_channel_membership_amount(1500), (1050, 450))
        self.assertEqual(mon.format_sal_coins(1050), "10,50 SAL Coins")

        admin = self._client_for(1)
        creator = self._client_for(2, channel_id=10)
        fan = self._client_for(3)

        # Stufe für 15,00 € anlegen
        r = creator.post(
            "/studio/memberships/tiers",
            data={"title": "VIP Supporter", "price_eur": "15,00", "badge_label": "VIP-Fan"},
            headers=self.headers,
        )
        self.assertEqual(r.status_code, 303)
        with video.database() as db:
            tid = db.execute("SELECT id FROM channel_membership_tiers WHERE channel_id=10").fetchone()["id"]

        # Fan zahlt per Vorkasse an den Plattform-Admin, Admin bestätigt Zahlung
        ord_res = fan.post("/channels/10/membership/bank", data={"tier_id": str(tid)}, headers=self.headers)
        self.assertEqual(ord_res.status_code, 200)
        order_id = re.search(r"CHM-[A-F0-9]+", ord_res.text).group(0)
        self.assertEqual(admin.post(f"/admin/bank-orders/{order_id}/approve", headers=self.headers).status_code, 303)

        # Studio zeigt 10,50 SAL Coins Guthaben; Admin CP zeigt 4,50 € Plattform-Anteil
        studio_html = creator.get("/studio/monetization").text
        self.assertIn("10,50 SAL Coins", studio_html)
        admin_html = admin.get("/admin?section=monetization").text
        self.assertIn("4,50 €", admin_html)
        self.assertIn("10,50 SAL Coins", admin_html)

        # Auszahlung über mehr als Guthaben wird blockiert (409), 5,50 SAL Coins klappt -> Rest 5,00 SAL Coins
        self.assertEqual(
            admin.post("/admin/monetization/payout/10", data={"amount_eur": "20,00"}, headers=self.headers).status_code,
            409,
        )
        self.assertEqual(
            admin.post("/admin/monetization/payout/10", data={"amount_eur": "5,50"}, headers=self.headers).status_code,
            200,
        )
        with video.database() as db:
            self.assertEqual(mon.channel_coin_summary(db, 10)["balance_cents"], 500)

    def test_paid_ads_loss_protection_channel_unlock_impression_tracking_and_csv(self):
        admin = self._client_for(1)
        fan = self._client_for(3)

        # 1. Verlustschutz: Kanal-Vergütung (25,00) > Auftraggeber-Preis (20,00) -> 422!
        loss_attempt = admin.post(
            "/admin/ads",
            data={
                "title": "Verlust-Spot",
                "play_before": "1",
                "is_paid_ad": "1",
                "advertiser_name": "Sponsor AG",
                "advertiser_cpm_eur": "20,00",
                "creator_cpm_coins": "25,00",
                "priority": "10",
                "skip_after": "0",
            },
            files={"clip": ("spot.mp4", b"\x00\x00\x00\x18ftypisom" + b"A" * 200, "video/mp4")},
            headers=self.headers,
        )
        self.assertEqual(loss_attempt.status_code, 422)
        self.assertIn("Verlustschutz", loss_attempt.text)

        # 2. Gültige bezahlte Kampagne (20,00 € Auftraggeber / 12,00 SAL Coins Kanal / max 1 Auslieferung)
        ok_ad = admin.post(
            "/admin/ads",
            data={
                "title": "Bezahlter Partner-Spot",
                "play_before": "1",
                "is_paid_ad": "1",
                "advertiser_name": "Partner GmbH",
                "advertiser_cpm_eur": "20,00",
                "creator_cpm_coins": "12,00",
                "max_impressions": "1",
                "priority": "20",
                "skip_after": "5",
            },
            files={"clip": ("paid.mp4", b"\x00\x00\x00\x18ftypisom" + b"B" * 200, "video/mp4")},
            headers=self.headers,
        )
        self.assertEqual(ok_ad.status_code, 303)

        # 3. Kanal 10 ist noch NICHT für bezahlte Werbung freigeschaltet -> Spot wird NICHT ausgeliefert!
        w_before = fan.get(f"/watch/{self.vid}").text
        self.assertNotIn("Bezahlter Partner-Spot", w_before)

        # 4. Admin schaltet bezahlte Werbung für Kanal 10 frei -> Spot erscheint mit signiertem Token!
        toggle = admin.post("/admin/channels/10/paid-ads-toggle", data={"enable": "1"}, headers=self.headers)
        self.assertEqual(toggle.status_code, 200)
        self.assertTrue(toggle.json()["paid_ads_enabled"])

        w_after = fan.get(f"/watch/{self.vid}").text
        m = re.search(r'<script type="application/json" id="watch-ad-plan">(.*?)</script>', w_after)
        self.assertIsNotNone(m)
        plan = json.loads(m.group(1))
        self.assertEqual(len(plan["before_clips"]), 1)
        self.assertEqual(plan["before_clips"][0]["title"], "Bezahlter Partner-Spot")
        token = plan["before_clips"][0]["impression_token"]
        self.assertTrue(token)

        # 5. Auslieferung dokumentieren -> 1. Mal gebucht, 2. Mal abgelehnt (Duplikat-Schutz)
        imp1 = fan.post("/api/ads/impression", data={"token": token}, headers=self.headers)
        self.assertEqual(imp1.status_code, 200)
        d1 = imp1.json()
        self.assertTrue(d1["recorded"])
        self.assertTrue(d1["is_paid_ad"])
        self.assertEqual(d1["advertiser_revenue_micro"], 2000)
        self.assertEqual(d1["creator_payout_micro"], 1200)
        self.assertEqual(d1["platform_margin_micro"], 800)
        self.assertEqual(d1["credited_coins_cents"], 1)

        imp_dup = fan.post("/api/ads/impression", data={"token": token}, headers=self.headers)
        self.assertFalse(imp_dup.json()["recorded"])

        # 6. Budget (max_impressions=1) ist jetzt erreicht -> Spot wird nicht mehr eingeplant!
        w_exhausted = fan.get(f"/watch/{self.vid}").text
        self.assertNotIn("Bezahlter Partner-Spot", w_exhausted)

        # 7. CSV-Nachweis für Auftraggeber prüfen
        csv_res = admin.get("/admin/ads/impressions.csv")
        self.assertEqual(csv_res.status_code, 200)
        self.assertIn("text/csv", csv_res.headers["content-type"])
        self.assertIn("Partner GmbH", csv_res.text)
        self.assertIn("Bezahlter Partner-Spot", csv_res.text)


if __name__ == "__main__":
    unittest.main()
