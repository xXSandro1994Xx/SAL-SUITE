FROM python:3.12-slim

WORKDIR /app

RUN apt-get update && apt-get install -y --no-install-recommends \
    libpq5 \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt /app/requirements.txt
RUN pip install --no-cache-dir -r /app/requirements.txt

COPY main.py /app/main.py
COPY sal_seo_suite.py /app/sal_seo_suite.py
COPY static /app/static
COPY radicale.conf /etc/radicale/config
COPY start.sh /app/start.sh

EXPOSE 8000 5232

CMD ["sh", "/app/start.sh"]
