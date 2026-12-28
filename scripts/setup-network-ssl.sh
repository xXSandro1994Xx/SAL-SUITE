#!/usr/bin/env bash
# ==============================================================================
# SAL AI Studio V2 – NetBIOS (SAL-AI-Studio / SAL-AI / SALAI), mDNS,
# Lokale Root-CA + Multi-Domain SAN TLS-Zertifikate & Nginx HTTPS Proxy
#
# Domains & Namen im Zertifikat & Nginx:
#   - NetBIOS (max. 15 Zeichen): SAL-AI-Studio (13 Zeichen) + Aliase SAL-AI, SALAI
#   - mDNS (.local): sal-ai-studio.local, sal-ai.local, salai.local
#   - Subdomains: ai.sal-sys.de, aistudio.sal-sys.de (und aistudio.sal-sys-de)
#   - LAN IPv4 des Containers
# ==============================================================================
set -euo pipefail

export LANG=C.UTF-8
export LC_ALL=C.UTF-8
export DEBIAN_FRONTEND=noninteractive

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
# shellcheck disable=SC1091
source "$ROOT/scripts/common.sh"

CERTS_DIR="$DATA/certs"
CA_KEY="$CERTS_DIR/SAL-AI-Local-CA.key"
CA_CRT="$CERTS_DIR/SAL-AI-Local-CA.crt"
SRV_KEY="$CERTS_DIR/sal-ai-studio.key"
SRV_CSR="$CERTS_DIR/sal-ai-studio.csr"
SRV_CRT="$CERTS_DIR/sal-ai-studio.crt"
EXT_CFG="$CERTS_DIR/san.ext"

GREEN="\033[0;32m"
YELLOW="\033[0;33m"
CYAN="\033[0;36m"
BOLD="\033[1m"
RESET="\033[0m"

echo -e "\n${BOLD}==============================================================${RESET}"
echo -e "${BOLD}  NetBIOS (SAL-AI-Studio), mDNS, Lokales SSL & Nginx Proxy${RESET}"
echo -e "${BOLD}==============================================================${RESET}"

apt-get update -y
apt-get install -y openssl ca-certificates nginx avahi-daemon samba-common-bin samba || true
# Windows 10/11 WS-Discovery (modernes NetBIOS-Browsing)
apt-get install -y wsdd 2>/dev/null || apt-get install -y wsdd2 2>/dev/null || true

# 1) Hostname & /etc/hosts setzen (SAL-AI-Studio = 13 Zeichen -> passt exakt in 15-Zeichen NetBIOS!)
if command -v hostnamectl >/dev/null 2>&1 && [ -d /run/systemd/system ]; then
  hostnamectl set-hostname SAL-AI-Studio 2>/dev/null || true
else
  echo "SAL-AI-Studio" >/etc/hostname
  hostname SAL-AI-Studio 2>/dev/null || true
fi

LAN_IP="$(hostname -I 2>/dev/null | awk '{print $1}' || true)"
if ! grep -q "SAL-AI-Studio" /etc/hosts 2>/dev/null; then
  echo "127.0.1.1 SAL-AI-Studio sal-ai-studio SAL-AI sal-ai SALAI salai ai.sal-sys.de aistudio.sal-sys.de" >>/etc/hosts
fi
echo -e "${GREEN}✓ Hostname: SAL-AI-Studio (LAN-IP: ${LAN_IP:-127.0.0.1})${RESET}"

# 2) NetBIOS (nmbd) + WS-Discovery + mDNS konfigurieren (OHNE offene Dateifreigaben!)
mkdir -p /etc/samba
cat >/etc/samba/smb.conf <<'EOF'
[global]
   workgroup = WORKGROUP
   netbios name = SAL-AI-Studio
   netbios aliases = SAL-AI SALAI
   server string = SAL AI Studio V2
   security = user
   map to guest = Bad User
   load printers = no
   disable spoolss = yes
EOF

if command -v systemctl >/dev/null 2>&1 && [ -d /run/systemd/system ]; then
  systemctl disable --now smbd 2>/dev/null || true
  systemctl enable --now nmbd 2>/dev/null || true
  systemctl restart nmbd 2>/dev/null || true
  systemctl enable --now avahi-daemon 2>/dev/null || true
  systemctl restart avahi-daemon 2>/dev/null || true
  systemctl enable --now wsdd 2>/dev/null || systemctl enable --now wsdd2 2>/dev/null || true
fi
echo -e "${GREEN}✓ NetBIOS (SAL-AI-Studio, Aliase: SAL-AI, SALAI) + mDNS (sal-ai-studio.local) aktiv${RESET}"

# 3) Lokale Root-CA + Multi-Domain SAN TLS-Zertifikat erzeugen
mkdir -p "$CERTS_DIR"
chmod 700 "$CERTS_DIR"

if [ ! -f "$CA_KEY" ] || [ ! -f "$CA_CRT" ]; then
  echo "  Erzeuge lokale Root-CA (SAL-AI-Local-CA.crt) …"
  openssl genrsa -out "$CA_KEY" 4096 2>/dev/null
  openssl req -x509 -new -nodes -key "$CA_KEY" -sha256 -days 3650 \
    -subj "/CN=SAL AI Studio Local Root CA/O=SAL Unternehmensgruppe/C=DE" \
    -addext "basicConstraints=critical,CA:TRUE" \
    -addext "keyUsage=critical,keyCertSign,cRLSign" \
    -out "$CA_CRT" 2>/dev/null
  chmod 600 "$CA_KEY"
  chmod 644 "$CA_CRT"
  cp -f "$CA_CRT" /usr/local/share/ca-certificates/sal-ai-local-ca.crt
  update-ca-certificates >/dev/null 2>&1 || true
fi

cat >"$EXT_CFG" <<EOF
authorityKeyIdentifier=keyid,issuer
basicConstraints=CA:FALSE
keyUsage=digitalSignature,nonRepudiation,keyEncipherment,dataEncipherment
extendedKeyUsage=serverAuth
subjectAltName=@alt_names

[alt_names]
DNS.1 = ai.sal-sys.de
DNS.2 = aistudio.sal-sys.de
DNS.3 = aistudio.sal-sys-de
DNS.4 = SAL-AI-Studio
DNS.5 = sal-ai-studio
DNS.6 = sal-ai-studio.local
DNS.7 = SAL-AI
DNS.8 = sal-ai
DNS.9 = sal-ai.local
DNS.10 = SALAI
DNS.11 = salai
DNS.12 = salai.local
DNS.13 = localhost
IP.1 = 127.0.0.1
EOF
if [ -n "$LAN_IP" ]; then
  echo "IP.2 = ${LAN_IP}" >>"$EXT_CFG"
fi

echo "  Erzeuge Server-Zertifikat (825 Tage, SAN für alle Domains & NetBIOS-Namen) …"
openssl genrsa -out "$SRV_KEY" 2048 2>/dev/null
openssl req -new -key "$SRV_KEY" \
  -subj "/CN=ai.sal-sys.de/O=SAL AI Studio/C=DE" \
  -out "$SRV_CSR" 2>/dev/null
openssl x509 -req -in "$SRV_CSR" -CA "$CA_CRT" -CAkey "$CA_KEY" -CAcreateserial \
  -out "$SRV_CRT" -days 825 -sha256 -extfile "$EXT_CFG" 2>/dev/null
rm -f "$SRV_CSR" "$EXT_CFG"
chmod 600 "$SRV_KEY"
chmod 644 "$SRV_CRT"
echo -e "${GREEN}✓ Lokale TLS-Zertifikate erstellt in ${CERTS_DIR}${RESET}"

# 4) Nginx HTTPS Reverse Proxy (Port 80 -> 443 + SSE/WebSocket Streaming)
NGINX_SITE="/etc/nginx/sites-available/sal-ai-studio.conf"
cat >"$NGINX_SITE" <<EOF
server {
    listen 80 default_server;
    listen [::]:80 default_server;
    server_name ai.sal-sys.de aistudio.sal-sys.de aistudio.sal-sys-de sal-ai-studio sal-ai-studio.local sal-ai sal-ai.local salai salai.local _;

    # Root-CA direkt per HTTP ladbar (zum 1-Klick-Vertrauen auf Windows/Mac/Handy)
    location = /ca.crt {
        alias ${CA_CRT};
        default_type application/x-x509-ca-cert;
        add_header Content-Disposition 'attachment; filename="SAL-AI-Local-CA.crt"';
    }

    location / {
        return 301 https://\$host\$request_uri;
    }
}

server {
    listen 443 ssl http2 default_server;
    listen [::]:443 ssl http2 default_server;
    server_name ai.sal-sys.de aistudio.sal-sys.de aistudio.sal-sys-de sal-ai-studio sal-ai-studio.local sal-ai sal-ai.local salai salai.local _;

    ssl_certificate     ${SRV_CRT};
    ssl_certificate_key ${SRV_KEY};
    ssl_protocols       TLSv1.2 TLSv1.3;
    ssl_ciphers         HIGH:!aNULL:!MD5;

    client_max_body_size 512M;

    location / {
        proxy_pass http://127.0.0.1:${PORT};
        proxy_http_version 1.1;
        proxy_set_header Host \$http_host;
        proxy_set_header X-Real-IP \$remote_addr;
        proxy_set_header X-Forwarded-For \$proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto \$scheme;
        proxy_set_header Upgrade \$http_upgrade;
        proxy_set_header Connection "upgrade";
        proxy_buffering off;
        proxy_read_timeout 3600s;
        proxy_send_timeout 3600s;
    }
}
EOF

rm -f /etc/nginx/sites-enabled/default
ln -sf "$NGINX_SITE" /etc/nginx/sites-enabled/sal-ai-studio.conf

if nginx -t >/dev/null 2>&1; then
  if command -v systemctl >/dev/null 2>&1 && [ -d /run/systemd/system ]; then
    systemctl enable --now nginx >/dev/null 2>&1 || true
    systemctl reload nginx >/dev/null 2>&1 || systemctl restart nginx >/dev/null 2>&1 || true
  else
    service nginx restart >/dev/null 2>&1 || true
  fi
  echo -e "${GREEN}✓ Nginx HTTPS Reverse Proxy aktiv (Port 80 -> 443 -> 127.0.0.1:${PORT})${RESET}"
else
  echo -e "${YELLOW}⚠ Nginx-Konfiguration oder Port 80/443 belegt – prüfe mit 'nginx -t'.${RESET}"
fi

echo -e "${CYAN}  Erreichbar unter:${RESET}"
echo "    https://sal-ai-studio          (NetBIOS · 13 Zeichen)"
echo "    https://sal-ai / https://salai (NetBIOS-Aliase)"
echo "    https://sal-ai-studio.local    (mDNS)"
echo "    https://ai.sal-sys.de          (Subdomain)"
echo "    https://aistudio.sal-sys.de    (Subdomain)"
echo "    http://${LAN_IP:-<LXC-IP>}/ca.crt   (Root-CA Zertifikat zum Installieren)"
