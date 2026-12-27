FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app
RUN apt-get update && apt-get install -y --no-install-recommends ffmpeg && rm -rf /var/lib/apt/lists/*
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
RUN useradd --create-home --uid 10001 salvideo && install -d -o salvideo -g salvideo /data /app/plugins
COPY app.py admin.py admin-ajax.js module_manager.py youtube_oauth.py interactions.py video_metrics.py watermark.py ads.py ui.js video-bulk.js podcast-popup.js short-interactions.js youtube-import.js search.js music-studio.js music-playlist.js live-studio.js live-crew.js direct-messages.js offline-cache.js site-offline.js site-offline-worker.js mini-player.js watch.js watch.css watermark.js watermark.css CHANGELOG.md ROADMAP.md ./
COPY modules ./modules
COPY --chown=salvideo:salvideo plugins ./plugins
USER salvideo
CMD ["uvicorn", "app:app", "--host", "0.0.0.0", "--port", "8000"]
