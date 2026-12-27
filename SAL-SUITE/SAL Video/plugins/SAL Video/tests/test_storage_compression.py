import base64
import gc
import json
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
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
    from modules import storage_compression as sc


class StorageCompressionTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.orig_data = video.DATA
        self.orig_info = video.INFO_DIR
        video.DATA = Path(self.tmp.name)
        video.INFO_DIR = video.DATA / "info"
        (video.DATA / "videos").mkdir(parents=True, exist_ok=True)
        (video.DATA / "images").mkdir(parents=True, exist_ok=True)
        video.init_database()

        self.vid_mp4 = "a" * 32
        self.vid_webm = "b" * 32
        self.vid_cloud = "c" * 32

        # Fake Video-Dateien anlegen (MP4: 4000 Bytes, WebM: 6000 Bytes)
        (video.DATA / "videos" / f"{self.vid_mp4}.mp4").write_bytes(b"\x00\x00\x00\x18ftypisom" + b"X" * 3988)
        (video.DATA / "videos" / f"{self.vid_webm}.webm").write_bytes(b"\x1a\x45\xdf\xa3" + b"Y" * 5996)
        (video.DATA / "images" / "thumb.jpg").write_bytes(b"J" * 1500)

        with video.database() as db:
            db.execute("INSERT INTO users (id, username, password_hash, is_admin) VALUES (1, 'vadmin', 'unused', 1)")
            db.execute("INSERT INTO channels (id, user_id, name, title) VALUES (10, 1, 'studio', 'SAL Studio')")
            db.execute(
                "INSERT INTO videos (id, channel_id, filename, title, visibility) VALUES (?, 10, ?, 'Großes MP4', 'public')",
                (self.vid_mp4, f"{self.vid_mp4}.mp4"),
            )
            db.execute(
                "INSERT INTO videos (id, channel_id, filename, title, visibility) VALUES (?, 10, ?, 'Altes WebM', 'public')",
                (self.vid_webm, f"{self.vid_webm}.webm"),
            )
            db.execute(
                "INSERT INTO videos (id, channel_id, filename, title, visibility, cloud_item_id) VALUES (?, 10, ?, 'Cloud Video', 'public', 77)",
                (self.vid_cloud, f"{self.vid_cloud}.mp4"),
            )

        self.client = TestClient(video.app)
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
        gc.collect()
        try:
            self.tmp.cleanup()
        except PermissionError:
            pass

    def test_storage_admin_page_and_status_api(self):
        page = self.client.get("/admin?section=storage")
        self.assertEqual(page.status_code, 200)
        self.assertIn("Speicherverbrauch &amp; Video-Komprimierung", page.text)
        self.assertIn("SAL Studio", page.text)
        self.assertIn("Großes MP4", page.text)
        self.assertIn("Altes WebM", page.text)

        api = self.client.get("/api/admin/storage/status")
        self.assertEqual(api.status_code, 200)
        data = api.json()
        self.assertTrue(data["ok"])
        self.assertEqual(data["breakdown"]["videos_bytes"], 10000)
        self.assertEqual(data["breakdown"]["images_bytes"], 1500)
        self.assertEqual(data["active_count"], 0)

    def test_compress_webm_to_smaller_mp4_replaces_file_and_updates_db(self):
        with video.database() as db:
            job_id = sc.enqueue_compression(
                db, self.vid_webm, "space_saver", False, video.database, lambda: video.DATA, start_worker=False
            )
        self.assertIsNotNone(job_id)

        def fake_ffmpeg(cmd, **kwargs):
            out_path = Path(cmd[-1])
            out_path.write_bytes(b"\x00\x00\x00\x18ftypisom" + b"Z" * 1988)  # 2000 Bytes statt 6000
            return SimpleNamespace(returncode=0, stdout="", stderr="")

        res = sc.execute_compression_job(job_id, video.database, lambda: video.DATA, run_cmd=fake_ffmpeg)
        self.assertTrue(res["ok"])
        self.assertEqual(res["status"], "done")
        self.assertEqual(res["saved_bytes"], 4000)

        # Alte .webm weg, neue .mp4 da, DB-Dateiname aktualisiert
        self.assertFalse((video.DATA / "videos" / f"{self.vid_webm}.webm").exists())
        self.assertTrue((video.DATA / "videos" / f"{self.vid_webm}.mp4").is_file())
        with video.database() as db:
            row = db.execute("SELECT filename FROM videos WHERE id = ?", (self.vid_webm,)).fetchone()
            self.assertEqual(row["filename"], f"{self.vid_webm}.mp4")

    def test_skip_when_compressed_not_smaller(self):
        with video.database() as db:
            job_id = sc.enqueue_compression(
                db, self.vid_mp4, "balanced", False, video.database, lambda: video.DATA, start_worker=False
            )

        def fake_bigger_ffmpeg(cmd, **kwargs):
            out_path = Path(cmd[-1])
            out_path.write_bytes(b"\x00\x00\x00\x18ftypisom" + b"Z" * 5000)  # Größer als Original (4000)
            return SimpleNamespace(returncode=0, stdout="", stderr="")

        res = sc.execute_compression_job(job_id, video.database, lambda: video.DATA, run_cmd=fake_bigger_ffmpeg)
        self.assertTrue(res["ok"])
        self.assertEqual(res["status"], "skipped")
        # Originalgröße unverändert erhalten
        self.assertEqual((video.DATA / "videos" / f"{self.vid_mp4}.mp4").stat().st_size, 4000)

    def test_cloud_video_cannot_be_compressed_and_module_can_be_disabled(self):
        resp = self.client.post(
            f"/admin/storage/compress/{self.vid_cloud}",
            data={"preset": "balanced"},
            headers=self.headers,
        )
        self.assertEqual(resp.status_code, 409)

        # Modul deaktivieren -> Admin-Seite und API werden mit 503 gesperrt
        off = self.client.post(
            "/api/admin/modules/toggle",
            data={"module_id": "storage_compression", "enable": "false"},
            headers=self.headers,
        )
        self.assertEqual(off.status_code, 200)
        self.assertEqual(self.client.get("/admin?section=storage").status_code, 503)
        self.assertEqual(self.client.get("/api/admin/storage/status").status_code, 503)

    def test_vp9_youtube_compression_to_webm_and_av1_command(self):
        # VP9/Opus -> WebM mit EBML-Header verkleinert MP4-Datei
        with video.database() as db:
            job_id = sc.enqueue_compression(
                db, self.vid_mp4, "vp9_youtube", False, video.database, lambda: video.DATA, start_worker=False
            )
        self.assertIsNotNone(job_id)

        def fake_vp9_ffmpeg(cmd, **kwargs):
            self.assertIn("libvpx-vp9", cmd)
            self.assertIn("libopus", cmd)
            out_path = Path(cmd[-1])
            self.assertEqual(out_path.suffix, ".webm")
            out_path.write_bytes(b"\x1a\x45\xdf\xa3" + b"W" * 1496)  # 1500 Bytes statt 4000
            return SimpleNamespace(returncode=0, stdout="", stderr="")

        res = sc.execute_compression_job(job_id, video.database, lambda: video.DATA, run_cmd=fake_vp9_ffmpeg)
        self.assertTrue(res["ok"])
        self.assertEqual(res["status"], "done")
        self.assertEqual(res["saved_bytes"], 2500)
        self.assertFalse((video.DATA / "videos" / f"{self.vid_mp4}.mp4").exists())
        self.assertTrue((video.DATA / "videos" / f"{self.vid_mp4}.webm").is_file())
        with video.database() as db:
            row = db.execute("SELECT filename FROM videos WHERE id = ?", (self.vid_mp4,)).fetchone()
            self.assertEqual(row["filename"], f"{self.vid_mp4}.webm")

        # AV1-Kommando nutzt libsvtav1 + libopus + faststart
        av1_cmd = sc.build_ffmpeg_command(Path("in.mp4"), Path("out.mp4"), "av1_youtube")
        self.assertIn("libsvtav1", av1_cmd)
        self.assertIn("libopus", av1_cmd)
        self.assertIn("+faststart", av1_cmd)

    def test_youtube_breakdown_channel_batch_cancel_orphans_and_import_settings(self):
        # Ein Video als YouTube-Import markieren & verwaiste Datei anlegen
        with video.database() as db:
            db.execute("UPDATE videos SET youtube_id = 'dQw4w9WgXcQ' WHERE id = ?", (self.vid_mp4,))
        orphan_path = video.DATA / "videos" / "abgebrochener_import.part"
        orphan_path.write_bytes(b"O" * 3333)

        status = self.client.get("/api/admin/storage/status").json()
        self.assertEqual(status["breakdown"]["youtube_video_count"], 1)
        self.assertEqual(status["breakdown"]["youtube_video_bytes"], 4000)
        self.assertEqual(status["breakdown"]["orphan_count"], 1)
        self.assertEqual(status["breakdown"]["orphan_bytes"], 3333)

        # Filter nach YouTube-Importen in Admin-Seite
        yt_page = self.client.get("/admin?section=storage&kind=youtube")
        self.assertEqual(yt_page.status_code, 200)
        self.assertIn("Großes MP4", yt_page.text)
        self.assertNotIn("Altes WebM", yt_page.text)

        # Verwaiste Dateien bereinigen
        cleanup = self.client.post("/admin/storage/cleanup-orphans", headers=self.headers)
        self.assertEqual(cleanup.status_code, 200)
        self.assertEqual(cleanup.json()["deleted"], 1)
        self.assertFalse(orphan_path.exists())

        # Kanal-Komprimierung einreihen (ohne Worker laufen zu lassen) & anschließend abbrechen
        with patch.object(sc, "_ensure_worker"):
            ch_res = self.client.post(
                "/admin/storage/compress-channel/10",
                data={"preset": "vp9_youtube"},
                headers=self.headers,
            )
        self.assertEqual(ch_res.status_code, 200)
        self.assertEqual(ch_res.json()["queued"], 2)

        cancel = self.client.post("/admin/storage/cancel-queued", headers=self.headers)
        self.assertEqual(cancel.status_code, 200)
        self.assertEqual(cancel.json()["cancelled"], 2)

        # Import-Automatik speichern & auslesen
        imp = self.client.post(
            "/admin/storage/import-settings",
            data={"max_height": "1080", "auto_compress_preset": "vp9_youtube"},
            headers=self.headers,
        )
        self.assertEqual(imp.status_code, 200)
        with video.database() as db:
            cfg = sc.get_youtube_import_storage_settings(db)
        self.assertEqual(cfg, {"max_height": 1080, "auto_compress_preset": "vp9_youtube"})

    def test_resume_pending_jobs_cleans_temp_and_requeues_running(self):
        stale_tmp = video.DATA / "videos" / f"{self.vid_mp4}.compressing.deadbeef.mp4"
        stale_tmp.write_bytes(b"partial")
        with video.database() as db:
            db.execute(
                "INSERT INTO video_compression_jobs (id, video_id, preset, status, message) VALUES ('jobrun1', ?, 'balanced', 'running', 'Läuft')",
                (self.vid_mp4,),
            )
            db.execute(
                "INSERT INTO video_compression_jobs (id, video_id, preset, status, message) VALUES ('jobq2', ?, 'balanced', 'queued', 'Wartet')",
                (self.vid_webm,),
            )

        resumed = sc.resume_pending_compression_jobs(video.database, lambda: video.DATA, start_worker=False)
        self.assertEqual(resumed, ["jobrun1", "jobq2"])
        self.assertFalse(stale_tmp.exists())
        with video.database() as db:
            st = db.execute("SELECT status FROM video_compression_jobs WHERE id='jobrun1'").fetchone()["status"]
        self.assertEqual(st, "queued")


if __name__ == "__main__":
    unittest.main()
