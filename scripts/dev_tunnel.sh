#!/usr/bin/env bash
set -euo pipefail

LOCAL_PORT="${LOCAL_DB_PORT:-15432}"
REMOTE_HOST="${SSH_HOST:-md}"

if lsof -iTCP:"${LOCAL_PORT}" -sTCP:LISTEN -Pn >/dev/null 2>&1; then
  echo "SSH DB tunnel already listening on 127.0.0.1:${LOCAL_PORT} -> ${REMOTE_HOST}:127.0.0.1:5432"
  exit 0
fi

ssh -fNT \
  -o ExitOnForwardFailure=yes \
  -o ServerAliveInterval=30 \
  -o ServerAliveCountMax=3 \
  -L "127.0.0.1:${LOCAL_PORT}:127.0.0.1:5432" \
  "${REMOTE_HOST}"

echo "Started SSH DB tunnel: 127.0.0.1:${LOCAL_PORT} -> ${REMOTE_HOST}:127.0.0.1:5432"
