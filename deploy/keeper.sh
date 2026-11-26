#!/usr/bin/env bash
# Keeper launcher (WSL). The ONLY way Keeper starts (ADR-010): the boot task, the watchdog and
# people all call this script. Keeper web supervises the worker (and later the MCP server).
#
#   keeper.sh up        start if not already healthy (idempotent)
#   keeper.sh down      stop web and its children
#   keeper.sh restart   down + up (use after deploying code)
#   keeper.sh status    health, pids
#   keeper.sh logs      follow web + worker logs
#   keeper.sh watchdog  restart only if the health check fails (for a periodic task)
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=deploy/env.sh
source "$HERE/env.sh"

STATE_DIR="${DK_STATE_DIR:-$HOME/.local/share/doc-keeper}"
LOG_DIR="$STATE_DIR/logs"
PIDFILE="$STATE_DIR/web.pid"
PORT="${DK_PORT:-8021}"
ROOT_PATH="${DK_ROOT_PATH:-/docs}"
PY="$UV_PROJECT_ENVIRONMENT/bin/python"

healthy() { curl -fsS -m 3 "http://127.0.0.1:$PORT/healthz" >/dev/null 2>&1; }
web_pid() { [ -f "$PIDFILE" ] && cat "$PIDFILE"; }
web_alive() { local p; p="$(web_pid)" && [ -n "$p" ] && kill -0 "$p" 2>/dev/null; }
# A worker left behind by a hard kill of the web process; the job queue is safe with two
# workers, but the GPU is not, so make sure only one ever runs.
kill_strays() {
  pkill -f "[d]oc_keeper.worker" 2>/dev/null || true
  pkill -f "[d]oc_keeper.agent.mcp_server" 2>/dev/null || true  # would hold port 8766
}

cmd_up() {
  if healthy; then echo "keeper already up (pid $(web_pid))"; return 0; fi
  if web_alive; then cmd_down; fi
  kill_strays
  mkdir -p "$LOG_DIR"
  cd "$DK_REPO"
  "$PY" -m doc_keeper.cli migrate >>"$LOG_DIR/web.log" 2>&1
  setsid "$UV_PROJECT_ENVIRONMENT/bin/uvicorn" doc_keeper.web.app:create_app --factory \
    --host 127.0.0.1 --port "$PORT" --root-path "$ROOT_PATH" \
    --proxy-headers --forwarded-allow-ips 127.0.0.1 --log-level warning \
    >>"$LOG_DIR/web.log" 2>&1 </dev/null &
  echo $! >"$PIDFILE"
  for _ in $(seq 1 60); do
    if healthy; then echo "keeper up (pid $(web_pid)) on 127.0.0.1:$PORT$ROOT_PATH"; return 0; fi
    sleep 0.5
  done
  echo "keeper did not become healthy; last log lines:" >&2
  tail -n 30 "$LOG_DIR/web.log" >&2
  return 1
}

cmd_down() {
  if web_alive; then
    local pid; pid="$(web_pid)"
    kill "$pid" 2>/dev/null || true
    for _ in $(seq 1 40); do kill -0 "$pid" 2>/dev/null || break; sleep 0.5; done
    kill -9 "$pid" 2>/dev/null || true
  fi
  rm -f "$PIDFILE"
  kill_strays
  echo "keeper down"
}

cmd_status() {
  if healthy; then echo "web: up (pid $(web_pid))"; else echo "web: DOWN"; fi
  echo "worker pids: $(pgrep -f '[d]oc_keeper.worker' | tr '\n' ' ')"
  echo "assistant tools pids: $(pgrep -f '[d]oc_keeper.agent.mcp_server' | tr '\n' ' ')"
}

cmd_watchdog() {
  healthy && return 0
  mkdir -p "$LOG_DIR"
  echo "$(date -Is) health check failed; restarting" >>"$LOG_DIR/watchdog.log"
  cmd_up >>"$LOG_DIR/watchdog.log" 2>&1
}

case "${1:-}" in
  up) cmd_up ;;
  down) cmd_down ;;
  restart) cmd_down; cmd_up ;;
  status) cmd_status ;;
  logs) tail -n 50 -F "$LOG_DIR"/web.log "$LOG_DIR"/worker.log ;;
  watchdog) cmd_watchdog ;;
  *) sed -n '2,11p' "$0"; exit 2 ;;
esac
