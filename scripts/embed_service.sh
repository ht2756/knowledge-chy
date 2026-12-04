#!/usr/bin/env bash
# Start/stop the local native MPS BGE-M3 embedding service (M2.2).
#
#   ./scripts/embed_service.sh start|stop|status|health
#
# Runtime files live under .run/ (git-ignored):
#   .run/embed_service.pid
#   .run/embed_service.log
#   .run/model_fingerprint.json
#
# Override with EMBED_HOST / EMBED_PORT (default 127.0.0.1:8081, matching
# TEI_BASE_URL in .env.example). Model loading can take a while on first run;
# EMBED_START_TIMEOUT defaults to 300 seconds.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
RUN="$ROOT/.run"
PID_FILE="$RUN/embed_service.pid"
LOG_FILE="$RUN/embed_service.log"
PYTHON="$ROOT/.venv_embed/bin/python"
HOST="${EMBED_HOST:-127.0.0.1}"
PORT="${EMBED_PORT:-8081}"
BASE_URL="http://${HOST}:${PORT}"
START_TIMEOUT="${EMBED_START_TIMEOUT:-300}"

mkdir -p "$RUN"

pid_alive() {
    [[ -f "$PID_FILE" ]] || return 1
    local pid
    pid="$(cat "$PID_FILE" 2>/dev/null || true)"
    [[ -n "$pid" ]] || return 1
    kill -0 "$pid" 2>/dev/null || return 1
    # Guard against a stale PID file after reboot pointing at another process.
    ps -p "$pid" -o command= 2>/dev/null | grep -q "local_bge_server.py"
}

port_in_use() {
    lsof -nP -iTCP:"$PORT" -sTCP:LISTEN >/dev/null 2>&1
}

health_body() {
    curl --noproxy '*' -fsS --max-time 3 "$BASE_URL/health"
}

cmd_start() {
    if pid_alive; then
        echo "embed service already running (pid $(cat "$PID_FILE")) on $BASE_URL"
        return 0
    fi
    rm -f "$PID_FILE"
    if port_in_use; then
        echo "error: port $PORT is already in use by another process" >&2
        lsof -nP -iTCP:"$PORT" -sTCP:LISTEN >&2 || true
        return 1
    fi
    if [[ ! -x "$PYTHON" ]]; then
        echo "error: $PYTHON not found; create .venv_embed first" >&2
        return 1
    fi

    echo "starting embed service on $BASE_URL (log: $LOG_FILE)"
    # cd first so the background job's PID is the Python process itself, not
    # a subshell wrapper; stop then signals the server directly.
    cd "$ROOT"
    nohup "$PYTHON" "$ROOT/scripts/local_bge_server.py" \
        --host "$HOST" --port "$PORT" >>"$LOG_FILE" 2>&1 &
    echo $! >"$PID_FILE"
    local pid
    pid="$(cat "$PID_FILE")"

    local deadline=$((SECONDS + START_TIMEOUT))
    while (( SECONDS < deadline )); do
        if ! kill -0 "$pid" 2>/dev/null; then
            echo "error: service exited during startup; last log lines:" >&2
            tail -n 30 "$LOG_FILE" >&2 || true
            rm -f "$PID_FILE"
            return 1
        fi
        if health_body >/dev/null 2>&1; then
            echo "embed service ready (pid $pid)"
            health_body | "$PYTHON" -c 'import json,sys; d=json.load(sys.stdin); print(json.dumps({k: d[k] for k in ("status","model","device","dtype","dim","model_sha256","load_seconds")}, ensure_ascii=False))'
            return 0
        fi
        sleep 1
    done
    echo "error: /health not ready after ${START_TIMEOUT}s; see $LOG_FILE" >&2
    return 1
}

cmd_stop() {
    if ! pid_alive; then
        echo "embed service is not running"
        rm -f "$PID_FILE"
        return 0
    fi
    local pid
    pid="$(cat "$PID_FILE")"
    echo "stopping embed service (pid $pid)"
    kill -TERM "$pid" 2>/dev/null || true
    for _ in $(seq 1 60); do
        if ! kill -0 "$pid" 2>/dev/null; then
            rm -f "$PID_FILE"
            echo "stopped"
            return 0
        fi
        sleep 0.5
    done
    echo "graceful stop timed out; sending SIGKILL"
    kill -KILL "$pid" 2>/dev/null || true
    rm -f "$PID_FILE"
}

cmd_status() {
    if pid_alive; then
        local pid rss
        pid="$(cat "$PID_FILE")"
        rss="$(ps -o rss= -p "$pid" 2>/dev/null | tr -d ' ' || true)"
        echo "running: pid $pid, rss $(( ${rss:-0} / 1024 )) MB, $BASE_URL"
        health_body || echo "warning: health check failed (see $LOG_FILE)"
    else
        echo "stopped"
        return 1
    fi
}

cmd_health() {
    health_body
}

case "${1:-}" in
    start)  cmd_start ;;
    stop)   cmd_stop ;;
    status) cmd_status ;;
    health) cmd_health ;;
    *)
        echo "usage: $0 {start|stop|status|health}" >&2
        exit 2
        ;;
esac
