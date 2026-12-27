FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    HF_HOME=/data/whisper-cache \
    OMP_NUM_THREADS=2
WORKDIR /app

RUN apt-get update && apt-get install -y --no-install-recommends ffmpeg \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

RUN mkdir -p /data/audio /data/artists /data/tmp /data/whisper-cache \
    && useradd --create-home --uid 10001 salmusic \
    && chown -R salmusic:salmusic /app /data

COPY --chown=salmusic:salmusic app ./app
COPY --chown=salmusic:salmusic CHANGELOG.md ROADMAP.md ./
USER salmusic

EXPOSE 8000
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
