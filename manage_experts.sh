#!/usr/bin/env bash
# Start, stop or check Open WebUI and the expert MCP servers.   ./manage_experts.sh start|stop|status
# Settings: .env next to this script (copy .env.example). Logs and pid files: data/run/.
set -u
cd "$(dirname "$0")"
[ -f .env ] && { set -a; . ./.env; set +a; }
RUN=data/run; mkdir -p "$RUN"
PY=${CNMS_PYTHON:-python}
SERVICES="dft instrument openwebui"

port() { case $1 in dft) echo "${DFT_MCP_PORT:-8765}";; instrument) echo "${INSTRUMENT_MCP_PORT:-8766}";;
                    openwebui) echo "${OPENWEBUI_PORT:-3000}";; esac; }
cmd() { case $1 in dft) echo "$PY -m agent_core.mcp_server --http";;
                   instrument) echo "$PY -m agent_core.instrument_server";;
                   openwebui) echo "${OPENWEBUI_BIN:-open-webui} serve --host 127.0.0.1 --port $(port openwebui)";; esac; }
up() { (exec 3<>"/dev/tcp/127.0.0.1/$(port "$1")") 2>/dev/null; }
alive() { [ -f "$RUN/$1.pid" ] && kill -0 "$(cat "$RUN/$1.pid")" 2>/dev/null; }

status() {
  bad=0
  for s in $SERVICES; do
    if up "$s"; then st=healthy; elif alive "$s"; then st=starting; bad=1; else st=down; bad=1; fi
    printf '%-11s port %-5s %-8s %s\n' "$s" "$(port "$s")" "$st" "$(alive "$s" && echo "pid $(cat "$RUN/$s.pid")")"
  done
  return $bad
}

pg_on() { [ -n "${PGDATA:-}" ] && [ -x "${PG_BIN:-}/pg_ctl" ]; }   # the VM runs its own Postgres; the Mac uses Homebrew's

case "${1:-status}" in
  start)
    if pg_on && ! "$PG_BIN/pg_ctl" -D "$PGDATA" status >/dev/null; then
      "$PG_BIN/pg_ctl" -D "$PGDATA" -l "$PGDATA/server.log" -w start >/dev/null && echo "postgres: started"
    fi
    for s in $SERVICES; do
      if alive "$s"; then echo "$s: already running"; continue; fi
      if up "$s"; then echo "$s: port $(port "$s") is used by another program, not starting"; continue; fi
      nohup $(cmd "$s") >> "$RUN/$s.log" 2>&1 & echo $! > "$RUN/$s.pid"
      echo "$s: started (log $RUN/$s.log)"
    done
    for _ in $(seq 1 60); do status >/dev/null && break; sleep 2; done   # Open WebUI takes up to ~2 min the first time
    status ;;
  stop)
    for s in $SERVICES; do
      if alive "$s"; then kill "$(cat "$RUN/$s.pid")" && echo "$s: stopped"; else echo "$s: not running"; fi
      rm -f "$RUN/$s.pid"
    done
    if pg_on; then "$PG_BIN/pg_ctl" -D "$PGDATA" -m fast stop >/dev/null && echo "postgres: stopped"; fi ;;
  status) status ;;
  *) echo "usage: $0 start|stop|status"; exit 2 ;;
esac
