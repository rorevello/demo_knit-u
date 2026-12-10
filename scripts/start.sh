#!/usr/bin/env bash
# Start KNIT Universal (web app + OntoVector API) without Docker.
#   * OntoVector API on :API_PORT (default 8019), started from ./data. If an API is already
#     running on that port it is reused. If there is no ./data and KNIT_API_URL is set, no local
#     API is started: the web app uses the remote one.
#   * Web app on :DEMO_PORT (default 8505). It uses KNIT_API_URL if set, with the local API as
#     fallback while that one does not answer.
# Settings are read from .env (see .env.example).
set -euo pipefail
HERE="$(cd "$(dirname "$0")/.." && pwd)"
cd "$HERE"
[ -f .env ] && set -a && . ./.env && set +a

VENV="$HERE/.venv"
API_PORT="${API_PORT:-8019}"
WEB_PORT="${DEMO_PORT:-8505}"
WEB_HOST="${DEMO_HOST:-127.0.0.1}"
LOCAL_API="http://127.0.0.1:$API_PORT"
mkdir -p logs runs cache/metrics cache/ontologies

if curl -sf "$LOCAL_API/health" >/dev/null; then
  echo "OntoVector API already running on :$API_PORT (reused)"
elif [ ! -d "$HERE/data" ] && [ -n "${KNIT_API_URL:-}" ]; then
  echo "No local index (./data): using the OntoVector API at $KNIT_API_URL"
  curl -sf "${KNIT_API_URL%/}/health" >/dev/null || echo "  warning: it does not answer yet"
  LOCAL_API=""
else
  [ -d "$HERE/data" ] || { echo "No index in ./data and no KNIT_API_URL: see README (Run it yourself)"; exit 1; }
  # bundled model if present (offline), otherwise downloaded once from the Hugging Face Hub
  MODEL="$HERE/models/all-MiniLM-L6-v2"
  if [ -d "$MODEL" ]; then OFFLINE=1; else MODEL="sentence-transformers/all-MiniLM-L6-v2"; OFFLINE=0; fi
  echo "Starting OntoVector API on :$API_PORT (loads every vector of ./data into memory)..."
  ( cd api || exit 1
    ONTOVECTOR_DATA_DIR="$HERE/data" ONTOVECTOR_CACHE_DIR="$HERE/cache/metrics" \
      ONTOVECTOR_MODEL="$MODEL" HF_HUB_OFFLINE="$OFFLINE" \
      nohup "$VENV/bin/uvicorn" search_main:app --host "${API_HOST:-127.0.0.1}" --port "$API_PORT" \
      > "$HERE/logs/api.log" 2>&1 < /dev/null &
    echo $! > "$HERE/logs/api.pid" )
  for _ in $(seq 1 180); do
    curl -sf "$LOCAL_API/health" >/dev/null && break
    sleep 2
  done
  curl -sf "$LOCAL_API/health" >/dev/null || { echo "API did not start, see logs/api.log"; exit 1; }
  echo "API ready."
fi

if curl -sf "http://127.0.0.1:$WEB_PORT/backend/health" >/dev/null; then
  echo "Web app already running on :$WEB_PORT"
else
  echo "Starting the web app on $WEB_HOST:$WEB_PORT ..."
  ( cd server || exit 1
    KNIT_API_URL="${KNIT_API_URL:-$LOCAL_API}" KNIT_API_FALLBACK_URL="$LOCAL_API" \
      KNIT_CACHE_DIR="$HERE/cache" \
      DEMO_RUNS_DIR="$HERE/runs" DEMO_WEB_DIR="$HERE/web" \
      nohup "$VENV/bin/uvicorn" app:app --host "$WEB_HOST" --port "$WEB_PORT" \
      > "$HERE/logs/web.log" 2>&1 < /dev/null &
    echo $! > "$HERE/logs/web.pid" )
  for _ in $(seq 1 60); do
    curl -sf "http://127.0.0.1:$WEB_PORT/backend/health" >/dev/null && break
    sleep 1
  done
  curl -sf "http://127.0.0.1:$WEB_PORT/backend/health" >/dev/null || { echo "Web app did not start, see logs/web.log"; exit 1; }
fi
if [ "$WEB_HOST" = "0.0.0.0" ]; then
  echo "Open http://$(hostname -I | awk '{print $1}'):$WEB_PORT  (or http://localhost:$WEB_PORT on this machine)"
else
  echo "Open http://localhost:$WEB_PORT"
fi
