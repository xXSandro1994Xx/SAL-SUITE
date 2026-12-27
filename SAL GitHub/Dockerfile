# ==============================================================================
# SAL GitHub – Eigenständiger Git-Server & GitHub-Mirror der SAL Suite
# ==============================================================================
# Zweck: Baut den Docker-Container für SAL GitHub (Port 8000) mit echtem
# Git Smart-HTTP-Server (git clone/pull/push), PostgreSQL-Datenbank,
# GitHub.com-Spiegelung (Push/Pull Mirror), SAL SSO und Admin-Oberfläche.
# ==============================================================================

FROM python:3.12-slim

WORKDIR /app

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

RUN apt-get update && apt-get install -y --no-install-recommends \
    git \
    ca-certificates \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt /app/requirements.txt
RUN pip install --no-cache-dir -r /app/requirements.txt

COPY main.py /app/main.py

EXPOSE 8000

CMD ["uvicorn", "main:app", "--host", "0.0.0.0", "--port", "8000"]
