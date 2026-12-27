import datetime as dt
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

os.environ.setdefault("SAL_VIDEO_SESSION_SECRET", "test-secret-packages-1234567890")
os.environ.setdefault("SAL_MEDIA_AUTH_KEY", "internal-packages-test-key")

_orig_mkdir = Path.mkdir


def _safe_mkdir(path, *args, **kwargs):
    if path == Path("/data") or str(path).startswith("\\data"):
        return None
    return _orig_mkdir(path, *args, **kwargs)


with patch.object(Path, "mkdir", _safe_mkdir):
    import app as video
from modules.packages import (
    effective_user_entitlements,
    get_livestream_quota_status,
    is_within_time_window,
    record_livestream_heartbeat,
)


class CreatorPackagesAndQuotaTest(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.old_data = video.DATA
        self.old_info = video.INFO_DIR
        video.DATA = Path(self.tmpdir.name)
        video.INFO_DIR = video.DATA / "info"
        video.init_database()
        with video.database() as db:
            db.execute("INSERT INTO users (id, username, password_hash, is_admin) VALUES (1, 'admin', 'h', 1)")
            db.execute("INSERT INTO users (id, username, password_hash, is_admin) VALUES (2, 'musiker', 'h', 0)")
            db.execute("INSERT INTO channels (id, user_id, name, title) VALUES (20, 2, 'musikerch', 'Musiker Kanal')")
            db.execute(
                "INSERT INTO videos (id, channel_id, filename, title, visibility) VALUES ('v1', 20, 'v1.mp4', 'Song 1', 'public')"
            )
            db.execute(
                "INSERT INTO videos (id, channel_id, filename, title, visibility) VALUES ('v2', 20, 'v2.mp4', 'Song 2', 'public')"
            )
        from fastapi import FastAPI
        wrapper = FastAPI()
        wrapper.mount("/SALVideos", video.app)
        self.client = TestClient(wrapper, base_url="https://testserver")
        self.client.headers.update({"origin": "https://testserver", "host": "testserver"})

    def tearDown(self):
        video.DATA = self.old_data
        video.INFO_DIR = self.old_info
        self.tmpdir.cleanup()

    def test_combinable_entitlements_and_time_window_quota(self):
        with video.database() as db:
            # Free user: 5 GB, 150 Videos, 1 Kanal, kein Livestream, keine bezahlte Werbung
            ent0 = effective_user_entitlements(db, 2)
            self.assertEqual(ent0["storage_gb"], 5)
            self.assertEqual(ent0["video_limit"], 150)
            self.assertEqual(ent0["channel_limit"], 1)
            self.assertFalse(ent0["allow_paid_ads"])
            self.assertFalse(ent0["livestream_enabled"])

            # Free + Creator-Zusatzpaket: 15 GB, 500 Videos, 3 Kanäle, Bezahlte Werbung, 60 Min/Woche (10:00–22:00)
            db.execute("UPDATE users SET creator_addon_slug='creator' WHERE id=2")
            ent1 = effective_user_entitlements(db, 2)
            self.assertEqual(ent1["storage_gb"], 15)
            self.assertEqual(ent1["video_limit"], 500)
            self.assertEqual(ent1["channel_limit"], 3)
            self.assertTrue(ent1["allow_paid_ads"])
            self.assertTrue(ent1["livestream_enabled"])
            self.assertEqual(ent1["livestream_weekly_minutes"], 60)

            # Zeitfenster-Prüfung: 15:00 erlaubt, 23:00 abgelehnt
            q_day = get_livestream_quota_status(db, 2, now_dt=dt.datetime(2026, 12, 7, 15, 0))
            self.assertTrue(q_day["allowed"])
            self.assertEqual(q_day["remaining_seconds"], 3600)

            q_night = get_livestream_quota_status(db, 2, now_dt=dt.datetime(2026, 12, 7, 23, 0))
            self.assertFalse(q_night["allowed"])
            self.assertIn("Zeitfenster", q_night["reason"])

            # Kontingent aufbrauchen -> abgelehnt
            db.execute(
                "INSERT INTO livestream_usage_sessions (user_id, channel_id, week_key, started_at, last_ping_at, ended_at, duration_seconds) "
                "VALUES (2, 20, ?, 1000, 4600, 4600, 3600)",
                (q_day["week_key"],),
            )
            q_empty = get_livestream_quota_status(db, 2, now_dt=dt.datetime(2026, 12, 7, 15, 0))
            self.assertFalse(q_empty["allowed"])
            self.assertIn("aufgebraucht", q_empty["reason"])

    def test_time_window_helpers(self):
        self.assertTrue(is_within_time_window("08:00", "18:00", dt.datetime(2026, 12, 7, 12, 0)))
        self.assertFalse(is_within_time_window("08:00", "18:00", dt.datetime(2026, 12, 7, 19, 0)))
        # Abend-/Nachtfenster über Mitternacht (20:00–02:00)
        self.assertTrue(is_within_time_window("20:00", "02:00", dt.datetime(2026, 12, 7, 22, 30)))
        self.assertTrue(is_within_time_window("20:00", "02:00", dt.datetime(2026, 12, 8, 1, 15)))
        self.assertFalse(is_within_time_window("20:00", "02:00", dt.datetime(2026, 12, 7, 14, 0)))


if __name__ == "__main__":
    unittest.main()
