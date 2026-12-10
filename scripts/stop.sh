#!/usr/bin/env bash
# Stop what start.sh started:   scripts/stop.sh [web|api]   (default: both)
# The API is only stopped if this folder started it (logs/api.pid): an API reused from
# another demonstrator keeps running.
HERE="$(cd "$(dirname "$0")/.." && pwd)"
[ -f "$HERE/.env" ] && set -a && . "$HERE/.env" && set +a
declare -A PORT=([web]="${DEMO_PORT:-8505}" [api]="${API_PORT:-8019}")
for svc in ${@:-web api}; do
  pids=""
  [ -f "$HERE/logs/$svc.pid" ] && pids="$(cat "$HERE/logs/$svc.pid")"
  if [ "$svc" = "web" ]; then
    # fallback: whatever listens on the web port
    pids="$pids $(ss -ltnp 2>/dev/null | grep ":${PORT[$svc]} " | grep -o 'pid=[0-9]*' | cut -d= -f2)"
  elif [ -z "$pids" ]; then
    echo "api: not started by this folder, left running"
    continue
  fi
  for pid in $pids; do kill "$pid" 2>/dev/null; done
  for _ in $(seq 1 20); do
    ss -ltn 2>/dev/null | grep -q ":${PORT[$svc]} " || break
    sleep 0.5
  done
  rm -f "$HERE/logs/$svc.pid"
  echo "stopped $svc"
done
