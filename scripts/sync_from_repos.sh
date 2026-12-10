#!/usr/bin/env bash
# Copy the current pipeline and API code from the repositories into this demo.
set -euo pipefail
HERE="$(cd "$(dirname "$0")/.." && pwd)"
ROOT="$(cd "$HERE/.." && pwd)"
cp "$ROOT/knit_universal/knit_core.py" "$HERE/server/"
cp "$ROOT/OntoVector-Search-API/API/"{search_main.py,requirements.txt,Dockerfile,.dockerignore} "$HERE/api/"
echo "Code synchronised from $ROOT into $HERE/{server,api}"
