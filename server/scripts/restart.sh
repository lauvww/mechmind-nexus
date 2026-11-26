#!/usr/bin/env bash
# 开发用：重启后端（读/写 .run/server.pid，避免 pkill -f 误杀自己的 shell）
set -euo pipefail
cd "$(dirname "$0")/.."
mkdir -p .run
PIDFILE=.run/server.pid
if [ -f "$PIDFILE" ]; then
  OLD=$(cat "$PIDFILE" || true)
  if [ -n "${OLD:-}" ] && kill -0 "$OLD" 2>/dev/null; then
    kill "$OLD" 2>/dev/null || true
    for _ in $(seq 1 20); do sleep 0.2; kill -0 "$OLD" 2>/dev/null || break; done
  fi
fi
setsid nohup .venv/bin/uvicorn app.main:app --host 127.0.0.1 --port 8000 \
  >> .run/server.log 2>&1 < /dev/null &
echo $! > "$PIDFILE"
sleep 1
echo "started pid $(cat "$PIDFILE"), log: server/.run/server.log"
