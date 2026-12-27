FROM python:3.11-slim

# Systempakete und imapsync-Abhängigkeiten
RUN apt-get update && apt-get install -y \
    nginx \
    openssl \
    gcc \
    ffmpeg \
    postgresql-client \
    git \
    ca-certificates \
    make \
    perl \
    cpanminus \
    libauthen-ntlm-perl \
    libcrypt-openssl-rsa-perl \
    libdata-uniqid-perl \
    libfile-copy-recursive-perl \
    libio-socket-ssl-perl \
    libio-tee-perl \
    libio-socket-inet6-perl \
    libmail-imapclient-perl \
    libnet-ssleay-perl \
    libparse-recdescent-perl \
    libterm-readkey-perl \
    libunicode-string-perl \
    liburi-perl \
    libwww-perl \
    libjson-perl \
    libfile-tail-perl \
    libencode-imaputf7-perl \
    libregexp-common-perl \
    libsys-meminfo-perl \
    libtest-mockobject-perl \
    libtest-pod-perl \
    libreadonly-perl \
    && rm -rf /var/lib/apt/lists/*

# imapsync installieren
RUN git clone --depth 1 \
    https://github.com/imapsync/imapsync.git \
    /opt/imapsync \
    && install -m 755 \
    /opt/imapsync/imapsync \
    /usr/local/bin/imapsync \
    && imapsync --version

WORKDIR /app

# Python-Abhängigkeiten
RUN pip install --no-cache-dir \
    fastapi \
    uvicorn \
    websockets \
    sqlalchemy \
    psycopg2-binary \
    bcrypt \
    python-multipart \
    paramiko \
    cryptography \
    python-docx \
    openpyxl \
    python-pptx \
    pyjwt \
    reportlab \
    Pillow \
    httpx \
    dnspython

COPY . /app/
COPY --chmod=0755 entrypoint.sh /app/entrypoint.sh

EXPOSE 80 443

ENTRYPOINT ["/app/entrypoint.sh"]
