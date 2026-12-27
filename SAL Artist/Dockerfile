# ==============================================================================
# SAL Artist – Eigenständiges Künstler- & Label-Portal der SAL Suite
# ==============================================================================
# Zweck: Baut den eigenständigen Docker-Container für das Künstler- & Label-Portal
# (Port 8000) inkl. aller eigenen Artist-Module unter /app/modules/ und direkter
# PostgreSQL-Datenbankanbindung (DATABASE_URL).
# ==============================================================================

FROM python:3.12-slim

WORKDIR /app

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

COPY requirements.txt /app/requirements.txt
RUN pip install --no-cache-dir -r /app/requirements.txt

COPY modules /app/modules
COPY artist_engine.py /app/artist_engine.py
COPY main.py /app/main.py

EXPOSE 8000

CMD ["uvicorn", "main:app", "--host", "0.0.0.0", "--port", "8000"]
