#!/usr/bin/env bash
# Narrator Studio service control. Never deletes anything.
#
#   ./studio/studio.sh start     start in the background (survives closing the terminal)
#   ./studio/studio.sh stop      stop it and free the GPU
#   ./studio/studio.sh restart   stop + start
#   ./studio/studio.sh status    running? url, pid, GPU memory
#   ./studio/studio.sh logs      follow the log (Ctrl+C to leave; the server keeps running)
set -uo pipefail
cd "$(dirname "$0")/.."
ROOT=$(pwd)
DATA="$ROOT/studio/data"
PIDFILE="$DATA/studio.pid"
LOG="$DATA/logs/server.log"
PORT=$( (grep -E '^STUDIO_PORT=' studio/.env 2>/dev/null | tail -1 | cut -d= -f2) || true)
PORT=${PORT:-8010}
URL="http://127.0.0.1:$PORT"

pids() {  # every Narrator Studio server process of this checkout
  pgrep -f "$ROOT/.venv/bin/python -m studio.server|^\.venv/bin/python -m studio.server" 2>/dev/null || true
}

running() { [ -n "$(pids)" ]; }

start() {
  if running; then echo "Already running ($URL, pid $(pids | tr '\n' ' '))"; return 0; fi
  mkdir -p "$DATA/logs"
  [ -f "$LOG" ] && [ "$(stat -c%s "$LOG")" -gt 20000000 ] && mv -f "$LOG" "$LOG.1"   # keep logs small
  echo "Starting Narrator Studio…"
  nohup "$ROOT/studio/run.sh" >>"$LOG" 2>&1 < /dev/null &
  echo $! > "$PIDFILE"
  for i in $(seq 90); do   # wait up to ~3 min (first start may build the web app)
    if curl -s "$URL/api/status" 2>/dev/null | grep -q '"engine":"ready"'; then
      echo "Ready: $URL"; return 0
    fi
    if ! running && [ "$i" -gt 5 ]; then
      echo "It stopped during startup. Last log lines:"; tail -20 "$LOG"; return 1
    fi
    sleep 2
  done
  echo "Still loading; check with: $0 status   (log: $LOG)"
}

stop() {
  if ! running; then echo "Not running."; rm -f "$PIDFILE"; return 0; fi
  echo "Stopping (generation in progress is kept and resumes on next start)…"
  kill $(pids) 2>/dev/null
  for i in $(seq 15); do running || break; sleep 1; done
  if running; then echo "Forcing stop…"; kill -9 $(pids) 2>/dev/null; sleep 1; fi
  # ffmpeg jobs started by the server (render, master) must not outlive it
  pkill -f "ffmpeg.*$DATA" 2>/dev/null
  rm -f "$PIDFILE"
  running && { echo "Could not stop pid(s): $(pids)"; return 1; }
  echo "Stopped. GPU memory now: $(nvidia-smi --query-gpu=memory.used --format=csv,noheader 2>/dev/null || echo n/a)"
}

read -r -d '' STATUS_PY <<'EOF'
import json, sys
try:
    d = json.load(sys.stdin)
except Exception:
    print("  (API not answering yet, still starting)"); sys.exit()
g = d.get("gpu") or {}
cur = d.get("current")
c = d.get("counts", {})
mode = f"continuous stream, {d['batch_size']} slots" if d.get('stream') else f"batch {d['batch_size']}"
print(f"  model: {d['engine']}, {mode}, GPU {g.get('used_gb', '?')}/{g.get('total_gb', '?')} GB")
print(f"  now: generating {cur['title']} ({cur['seg_done']}/{cur['seg_total']})" if cur else "  now: idle")
print(f"  chapters: {c.get('queued', 0)} queued, {c.get('done', 0)} done" + (" (queue paused)" if d.get("queue_paused") else ""))
EOF

status() {
  if running; then
    echo "Running: $URL  (pid $(pids | tr '\n' ' '))"
    curl -s "$URL/api/status" 2>/dev/null | python3 -c "$STATUS_PY"
  else
    echo "Not running.  Start with: $0 start"
  fi
}

case "${1:-}" in
  start) start ;;
  stop) stop ;;
  restart) stop; start ;;
  status) status ;;
  logs) mkdir -p "$DATA/logs"; touch "$LOG"; tail -n 50 -f "$LOG" ;;
  *) echo "Usage: $0 {start|stop|restart|status|logs}"; exit 1 ;;
esac
