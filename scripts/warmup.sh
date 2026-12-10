#!/usr/bin/env bash
# Pre-download and pre-index the ontologies of the demo scenarios (run once before the demo,
# with the API running). Afterwards every scenario and criterion runs in seconds.
set -uo pipefail
HERE="$(cd "$(dirname "$0")/.." && pwd)"
cd "$HERE/server"
[ -f "$HERE/.env" ] && set -a && . "$HERE/.env" && set +a
export KNIT_CACHE_DIR="$HERE/cache" KNIT_API_URL="http://127.0.0.1:${API_PORT:-8019}"
run() { echo "== $*"; "$HERE/.venv/bin/python" knit_core.py --out "$HERE/logs/warmup_out" "$@" | tail -3; }
for s in FOO TNC SCD SCO; do
  run --keywords "$HERE/examples/rare_diseases.txt" --sources obo_fundry --strategy $s
  run --keywords "$HERE/examples/rare_diseases.txt" --strategy $s
  run --keywords "$HERE/examples/robotics_keywords.txt" --sources w3id --strategy $s
  if [ -n "${BIOPORTAL_API_KEY:-}" ]; then
    run --keywords "$HERE/examples/pregonto_keywords.txt" --sources bioportal --strategy $s \
        --exclude https://data.bioontology.org/ontologies/PREGONTO
  fi
done
[ -z "${BIOPORTAL_API_KEY:-}" ] && echo "NOTE: BIOPORTAL_API_KEY not set in .env -> BioPortal scenario skipped"
