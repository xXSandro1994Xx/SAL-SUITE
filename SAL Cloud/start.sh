#!/bin/sh
set -e
mkdir -p /app/cloud_files /calendar-data
python -m radicale --config /etc/radicale/config &
exec uvicorn main:app --host 0.0.0.0 --port 8000
