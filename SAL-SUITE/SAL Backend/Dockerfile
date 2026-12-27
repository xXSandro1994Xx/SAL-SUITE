# ==============================================================================
# SAL Backend – Eigenständige Administrator-Zentrale für die SAL Suite
# ==============================================================================
# Zweck: Baut den Docker-Container für das zentrale SAL Backend (Port 8000).
# Installiert Docker-CLI & Docker-Compose, damit Plattformen bei gemountetem
# /var/run/docker.sock direkt aus der Weboberfläche gestartet, gestoppt,
# neu gestartet, einzeln neu gebaut oder aktualisiert werden können.
# ==============================================================================

FROM python:3.12-slim

WORKDIR /app

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

RUN apt-get update && apt-get install -y --no-install-recommends \
    curl \
    git \
    ca-certificates \
    docker.io \
    docker-compose \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt /app/requirements.txt
RUN pip install --no-cache-dir -r /app/requirements.txt

COPY main.py /app/main.py

EXPOSE 8000

CMD ["uvicorn", "main:app", "--host", "0.0.0.0", "--port", "8000", "--workers", "2"]
