#!/bin/sh
set -e

# MediaMTX (RTMP / WebRTC / HLS) integriert in SAL Videos
if [ -x /usr/local/bin/mediamtx ] && [ -f /mediamtx.yml ]; then
  GOMAXPROCS="${SAL_MEDIA_GOMAXPROCS:-2}" /usr/local/bin/mediamtx /mediamtx.yml &
fi

# Restreamer (datarhei core) integriert in SAL Videos
if [ -x /core/bin/core ]; then
  if [ ! -w /core/config ]; then
    export CORE_STORAGE_DISK_DIR="/tmp/restreamer-data"
    mkdir -p /tmp/restreamer-config /tmp/restreamer-data
    GOMAXPROCS="${SAL_MEDIA_GOMAXPROCS:-2}" /core/bin/core -config /tmp/restreamer-config/v1.json -dbdir /tmp/restreamer-config &
  else
    GOMAXPROCS="${SAL_MEDIA_GOMAXPROCS:-2}" /core/bin/core -config /core/config/v1.json -dbdir /core/config &
  fi
fi

exec uvicorn app:app --host 0.0.0.0 --port 8000
