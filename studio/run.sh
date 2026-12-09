#!/usr/bin/env bash
# Narrator Studio — bare-metal launcher.  ./studio/run.sh [--dev] [server args e.g. --batch-size 4]
set -euo pipefail
cd "$(dirname "$0")/.."
PY=.venv/bin/python
# settings + secrets (DEEPSEEK_API_KEY, STUDIO_BATCH_SIZE, ...) from studio/.env
if [ -f studio/.env ]; then set -a; . studio/.env; set +a; fi
[ -x "$PY" ] || { echo "No .venv found. See studio/README.md (Install). In short: python3 -m venv .venv, install PyTorch for your CUDA, then .venv/bin/pip install -e . -r studio/requirements.txt"; exit 1; }
if [ ! -d studio/web/node_modules ]; then (cd studio/web && npm ci); fi
if [ "${1:-}" = "--dev" ]; then
  shift
  $PY -m studio.server "$@" & BACK=$!
  trap 'kill $BACK' EXIT
  cd studio/web && npm run dev            # http://localhost:5173 (hot reload, proxies /api)
else
  if [ ! -f studio/web/dist/index.html ] || [ -n "$(find studio/web/src -newer studio/web/dist/index.html -print -quit)" ]; then
    (cd studio/web && npm run build)
  fi
  exec $PY -m studio.server "$@"          # http://127.0.0.1:8010
fi
