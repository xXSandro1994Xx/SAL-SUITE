FROM node:22-alpine AS client
WORKDIR /build
RUN npm install --ignore-scripts jssip@3.10.1 esbuild@0.25.12 && ./node_modules/.bin/esbuild node_modules/jssip/lib-es5/JsSIP.js --bundle --platform=browser --global-name=JsSIP --outfile=phone.js
FROM python:3.12-slim
COPY --from=denoland/deno:bin-2.9.9 /deno /usr/local/bin/deno
COPY --from=bluenviron/mediamtx:1.21.4 /mediamtx /usr/local/bin/mediamtx
COPY --from=datarhei/restreamer:2.12.0 /core /core
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app
RUN apt-get update && apt-get install -y --no-install-recommends ffmpeg && rm -rf /var/lib/apt/lists/*
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
ARG KARAOKE_AI=1
# diffq compiles a native extension on Python 3.12.
RUN if [ "$KARAOKE_AI" = "1" ]; then \
    apt-get update && apt-get install -y --no-install-recommends build-essential && \
    pip install --no-cache-dir --index-url https://download.pytorch.org/whl/cpu torch torchaudio torchvision && \
    pip install --no-cache-dir 'audioread>=3,<4' 'audio-separator[cpu]==0.49.1' 'faster-whisper>=1,<2' && \
    apt-get purge -y --auto-remove build-essential && rm -rf /var/lib/apt/lists/* && \
    python -c "import diffq, audioread, faster_whisper; from audio_separator.separator import Separator"; \
    fi
ENV HF_HOME=/data/karaoke-hf OMP_NUM_THREADS=2 MALLOC_ARENA_MAX=2
RUN useradd --create-home --uid 10001 salvideo && install -d -o salvideo -g salvideo /data /app/plugins
COPY app.py admin.py admin-ajax.js module_manager.py youtube_oauth.py interactions.py video_metrics.py watermark.py ads.py ui.js video-bulk.js podcast-popup.js short-interactions.js youtube-import.js search.js music-studio.js music-playlist.js live-studio.js live-crew.js direct-messages.js offline-cache.js site-offline.js site-offline-worker.js spa-nav.js mini-player.js watch.js watch.css watermark.js watermark.css CHANGELOG.md ROADMAP.md ./
COPY --from=client /build/phone.js ./studio-sip.js
COPY modules ./modules
COPY scripts ./scripts
COPY --chown=salvideo:salvideo plugins ./plugins
COPY start.sh ./start.sh
USER salvideo
EXPOSE 8000 1935 8080 8888 8889 9997
CMD ["sh", "/app/start.sh"]
