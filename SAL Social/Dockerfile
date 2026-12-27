FROM python:3.12-slim

WORKDIR /app

# System-Pakete für PostgreSQL und lokalen Mail-Versand (sendmail)
RUN apt-get update && apt-get install -y --no-install-recommends \
    libpq-dev gcc sendmail-bin \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY app.py v5_features.py v5_1_mobile_live.py v5_2_pro_live.py module_manager.py sal_seo_suite.py social_seo.py ./
COPY plugins ./plugins
COPY ROADMAP.md CHANGELOG.md ./

RUN mkdir -p /app/data /app/static/uploads /app/plugins

EXPOSE 5000

CMD ["gunicorn", "-w", "2", "-b", "0.0.0.0:5000", "app:app"]
