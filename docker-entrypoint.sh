#!/bin/sh
set -e

PUID="${PUID:-0}"
PGID="${PGID:-0}"
PORT="${MS_PORT:-8765}"

mkdir -p /data

if [ "$PUID" != "0" ] && [ "$PGID" != "0" ]; then
    if ! getent group "$PGID" >/dev/null 2>&1; then
        groupadd -g "$PGID" mediascraper
    fi
    if ! id -u "$PUID" >/dev/null 2>&1; then
        useradd -u "$PUID" -g "$PGID" -M -s /sbin/nologin mediascraper
    fi
    chown -R "$PUID:$PGID" /data
    exec gosu "$PUID:$PGID" uvicorn backend.api.app:create_app --factory --host 0.0.0.0 --port "$PORT"
fi

exec uvicorn backend.api.app:create_app --factory --host 0.0.0.0 --port "$PORT"
