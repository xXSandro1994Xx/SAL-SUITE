import csv
import logging
import os
import re
import shutil
import subprocess
import tempfile
import threading
import time
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from urllib.parse import urlsplit
from uuid import uuid4

logger = logging.getLogger(__name__)
RECORDINGS_ROOT = Path("/app/camera_recordings")
MIN_RECORDING_FREE_BYTES = 1024 ** 3
SESSION_NAME = re.compile(r"\d{8}T\d{6}-[0-9a-f]{12}")
CLIP_NAME = re.compile(r"clip-\d{8,}\.mp4")
LIVE_NAME = re.compile(r"(?:live\.m3u8|[0-9a-f]{12}-\d{8,}\.ts)")


def camera_rtsp_url(*urls):
    for value in urls:
        url = (value or "").strip()
        try:
            parsed = urlsplit(url)
            if parsed.scheme.lower() == "rtsp" and parsed.hostname:
                return url
        except ValueError:
            continue
    return ""


def camera_command(url, transport, segment_prefix, archive=None):
    live = (
        "[f=hls:hls_time=2:hls_list_size=6:"
        "hls_flags=delete_segments+independent_segments+temp_file:"
        f"hls_segment_filename={segment_prefix}-%08d.ts]live.m3u8"
    )
    outputs = live
    if archive:
        outputs += (
            "|[onfail=ignore:f=segment:segment_format=mp4:segment_time=60:"
            f"reset_timestamps=1:segment_list={archive}/clips.csv]"
            f"{archive}/clip-%08d.mp4"
        )
    return [
        "ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error",
        "-rtsp_transport", transport, "-timeout", "5000000", "-i", url,
        "-map", "0:v:0", "-map", "0:a:0?",
        "-vf", "fps=12,scale=960:-2:force_original_aspect_ratio=decrease",
        "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
        "-threads:v", "2", "-g", "24", "-sc_threshold", "0",
        "-c:a", "aac", "-ac", "2", "-b:a", "96k", "-flags", "+global_header",
        "-f", "tee", outputs,
    ]


@dataclass
class CameraWorker:
    process: subprocess.Popen
    directory: tempfile.TemporaryDirectory
    started: float
    url: str
    recording: bool
    retry_transport: str

    def close(self):
        if self.process.poll() is None:
            self.process.terminate()
            try:
                self.process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait()
        self.directory.cleanup()


class CameraStreams:
    def __init__(self):
        self.lock = threading.Lock()
        self.workers = {}
        self.last_view = {}
        self.retry = {}

    def touch(self, cam_id):
        with self.lock:
            self.last_view[cam_id] = time.monotonic()

    def sync(self, configurations):
        now = time.monotonic()
        with self.lock:
            recording_space = False
            if any(enabled for _, enabled in configurations.values()):
                try:
                    RECORDINGS_ROOT.mkdir(parents=True, exist_ok=True)
                    recording_space = shutil.disk_usage(RECORDINGS_ROOT).free >= MIN_RECORDING_FREE_BYTES
                except OSError:
                    logger.warning("Camera recording storage is unavailable")
            for cam_id, worker in list(self.workers.items()):
                config = configurations.get(cam_id)
                recent_view = now - self.last_view.get(cam_id, float("-inf")) < 45
                recording = bool(config and config[1] and recording_space)
                # Stop unhealthy streams even if the RTSP peer never cleanly disconnects.
                playlist = Path(worker.directory.name) / "live.m3u8"
                stale = now - worker.started > 30 and (
                    not playlist.exists() or time.time() - playlist.stat().st_mtime > 25
                )
                failed = worker.process.poll() is not None or stale
                if failed or not config or config[0] != worker.url or recording != worker.recording or not (recent_view or recording):
                    worker.close()
                    del self.workers[cam_id]
                    if failed and config and config[0] == worker.url:
                        self.retry[cam_id] = (now + 5, worker.retry_transport)
            for cam_id, (url, enabled) in configurations.items():
                recording = enabled and recording_space
                recent_view = now - self.last_view.get(cam_id, float("-inf")) < 45
                retry_at, transport = self.retry.get(cam_id, (0, "tcp"))
                if cam_id not in self.workers and (recording or recent_view) and now >= retry_at:
                    self.start(cam_id, url, recording, transport, now)
            for cam_id in self.last_view.keys() - configurations.keys():
                self.last_view.pop(cam_id)
            for cam_id in self.retry.keys() - configurations.keys():
                self.retry.pop(cam_id)

    def start(self, cam_id, url, recording, transport, now):
        directory = tempfile.TemporaryDirectory(prefix="sal-camera-")
        prefix = uuid4().hex[:12]
        archive = None
        try:
            if recording:
                session = datetime.now().strftime("%Y%m%dT%H%M%S") + "-" + prefix
                archive_dir = RECORDINGS_ROOT / str(cam_id) / session
                archive_dir.mkdir(parents=True)
                archive = Path(os.path.relpath(archive_dir, directory.name)).as_posix()
            process = subprocess.Popen(
                camera_command(url, transport, prefix, archive), cwd=directory.name,
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            )
        except (OSError, ValueError):
            directory.cleanup()
            self.retry[cam_id] = (now + 10, transport)
            logger.warning("Could not start FFmpeg for camera %s", cam_id)
            return
        self.workers[cam_id] = CameraWorker(
            process, directory, now, url, recording, "udp" if transport == "tcp" else "tcp",
        )

    def live_file(self, cam_id, filename):
        if not LIVE_NAME.fullmatch(filename):
            return None
        with self.lock:
            worker = self.workers.get(cam_id)
            if worker:
                path = Path(worker.directory.name) / filename
                if path.is_file():
                    return path
        return None

    def close(self):
        with self.lock:
            for worker in self.workers.values():
                worker.close()
            self.workers.clear()
            self.last_view.clear()
            self.retry.clear()


def completed_camera_clips(session_dir):
    if not SESSION_NAME.fullmatch(session_dir.name):
        return
    base_time = datetime.strptime(session_dir.name[:15], "%Y%m%dT%H%M%S")
    try:
        with (session_dir / "clips.csv").open(newline="", encoding="utf-8") as file:
            for row in csv.reader(file):
                if len(row) != 3 or not CLIP_NAME.fullmatch(row[0]):
                    continue
                try:
                    started, ended = map(float, row[1:])
                    timestamp = base_time + timedelta(seconds=started)
                    duration = max(0, round(ended - started))
                except (ValueError, OverflowError):
                    continue
                path = session_dir / row[0]
                if path.is_file():
                    yield path, timestamp, duration
    except (FileNotFoundError, NotADirectoryError):
        return


camera_streams = CameraStreams()

