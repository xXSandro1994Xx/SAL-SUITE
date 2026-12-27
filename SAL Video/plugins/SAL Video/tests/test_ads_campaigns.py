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


class AdsCampaignTests(unittest.TestCase):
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
            db.execute("INSERT INTO users (id, username, password_hash, is_admin) VALUES (1, 'vadmin', 'unused', 1)")
            db.execute("INSERT INTO channels (id, user_id, name, title) VALUES (10, 1, 'studio', 'SAL Studio')")
            db.execute(
                "INSERT INTO videos (id, channel_id, filename, title, visibility) VALUES (?, 10, 'demo.mp4', 'Demo Video', 'public')",
                (self.vid,),
            )

        self.client = TestClient(video.app, follow_redirects=False)
        session = base64.b64encode(json.dumps({"uid": 1}).encode())
        self.client.cookies.set(
            "sal_video_session",
            TimestampSigner(video.SECRET).sign(session).decode(),
            path="/",
        )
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

    def test_admin_ads_table_popup_crud_and_settings(self):
        # /admin/ads leitet ins integrierte Admin-CP weiter
        redir = self.client.get("/admin/ads")
        self.assertEqual(redir.status_code, 303)
        self.assertEqual(redir.headers["location"], "/SALVideos/admin?section=ads")

        page = self.client.get("/admin?section=ads")
        self.assertEqual(page.status_code, 200)
        self.assertIn('id="ads-table"', page.text)
        self.assertIn('id="ad-create-dialog"', page.text)
        self.assertIn("Ausspielungsregeln", page.text)

        # 2 Kampagnen hochladen (mit unterschiedlichen Prioritäten & Mehrfach-Platzierung)
        r1 = self.client.post(
            "/admin/ads",
            data={
                "title": "VIP Spot",
                "play_before": "1",
                "play_during": "1",
                "play_after": "1",
                "priority": "80",
                "skip_after": "5",
                "click_url": "https://example.org/vip",
            },
            files={"clip": ("vip.mp4", b"\x00\x00\x00\x18ftypisom" + b"A" * 200, "video/mp4")},
            headers=self.headers,
        )
        self.assertEqual(r1.status_code, 303)

        r2 = self.client.post(
            "/admin/ads",
            data={
                "title": "Standard Spot",
                "play_before": "1",
                "play_during": "1",
                "priority": "20",
                "skip_after": "0",
            },
            files={"clip": ("std.webm", b"\x1a\x45\xdf\xa3" + b"B" * 200, "video/webm")},
            headers=self.headers,
        )
        self.assertEqual(r2.status_code, 303)

        # Inline-Update in der Tabelle testen
        with video.database() as db:
            cid = db.execute("SELECT id FROM ad_campaigns WHERE title='Standard Spot'").fetchone()["id"]
        upd = self.client.post(
            f"/admin/ads/{cid}/update",
            data={
                "title": "Standard Spot Neu",
                "play_before": "1",
                "play_during": "1",
                "play_after": "1",
                "priority": "25",
                "skip_after": "3",
                "click_url": "https://example.org/std",
            },
            headers=self.headers,
        )
        self.assertEqual(upd.status_code, 200)

        # Globale Regeln speichern (2 Clips vor Video, Mid-Roll in % alle 25 %, 2 Clips pro Pause, gewichtet)
        cfg_res = self.client.post(
            "/admin/ads/settings",
            data={
                "ads_selection_mode": "weighted",
                "ads_before_count": "2",
                "ads_after_count": "2",
                "ads_midroll_mode": "percent",
                "ads_midroll_interval_sec": "180",
                "ads_midroll_percent": "25",
                "ads_midroll_breaks": "3",
                "ads_midroll_clips_per_break": "2",
            },
            headers=self.headers,
        )
        self.assertEqual(cfg_res.status_code, 200)

        # Watch-Seite prüft eingebetteten JSON-Plan
        watch_html = self.client.get(f"/watch/{self.vid}").text
        m = re.search(r'<script type="application/json" id="watch-ad-plan">(.*?)</script>', watch_html)
        self.assertIsNotNone(m)
        plan = json.loads(m.group(1))
        self.assertEqual(len(plan["before_clips"]), 2)
        self.assertEqual(len(plan["after_clips"]), 2)
        self.assertEqual(len(plan["during_pool"]), 2)
        self.assertEqual(plan["midroll"]["mode"], "percent")
        self.assertEqual(plan["midroll"]["percent"], 25)
        self.assertEqual(plan["midroll"]["clips_per_break"], 2)
        self.assertEqual(plan["midroll"]["selection_mode"], "weighted")

        # Tabelle zeigt beide Kampagnen + Prioritäts-Chance
        table_html = self.client.get("/admin?section=ads").text
        self.assertIn("VIP Spot", table_html)
        self.assertIn("Standard Spot Neu", table_html)
        self.assertIn("Vor:", table_html)

    def test_weighted_and_priority_ad_selection(self):
        rows = [
            {"id": 1, "title": "High", "priority": 90},
            {"id": 2, "title": "Low", "priority": 10},
        ]
        # Strenge Priorität wählt immer High zuerst
        strict = ads_mod.pick_ad_clips(rows, 2, mode="priority")
        self.assertEqual([r["title"] for r in strict], ["High", "Low"])

        # Gewichtete Zufallswiedergabe zieht High deutlich häufiger als Low
        high_wins = 0
        for _ in range(300):
            if ads_mod.pick_ad_clips(rows, 1, mode="weighted")[0]["title"] == "High":
                high_wins += 1
        self.assertGreater(high_wins, 210)


if __name__ == "__main__":
    unittest.main()
