#!/usr/bin/env bash
# start stub (4 workers) on 9199 and a throwaway relay on 4199; scratch paths only
set -e
H="$(cd "$(dirname "$0")" && pwd)"; W=$H/work; rm -rf $W; mkdir -p $W/logs
cd $H && setsid taskset -c 8-15 /home/bdgr/Agents/GAIFA/services/relay/web/backend/.venv/bin/uvicorn stub:app --port 9199 --workers ${STUBW:-4} --log-level warning > $W/stub.log 2>&1 &
echo $! > $W/stub.pid
cd /home/bdgr/Agents/GAIFA/services/relay/web/backend && setsid env -u GAIFA_URL RELAY_PORT=4199 RELAY_HOST=127.0.0.1 RELAY_DB_PATH=$W/relay.db RELAY_LOG_DIR=$W/logs   RELAY_PROBE_INTERVAL=5 OPENCODE_ENABLED=false RELAY_MAX_CONCURRENCY=${MAXC:-256} RELAY_QUEUE_LIMIT=4096   taskset -c ${RCPU:-2} .venv/bin/uvicorn app.main:app --host 127.0.0.1 --port 4199 --log-level warning --backlog 16384 --no-access-log > $W/relay.out 2>&1 &
echo $! > $W/relay.pid
for i in $(seq 50); do curl -fsS -o /dev/null http://127.0.0.1:4199/health 2>/dev/null && curl -fsS -o /dev/null http://127.0.0.1:9199/v1/models 2>/dev/null && break; sleep 0.2; done
curl -fsS -X POST http://127.0.0.1:4199/admin/endpoints -H 'content-type: application/json' -d '{"name":"stub","alias":"stub","base_url":"http://127.0.0.1:9199/v1"}' >/dev/null
sleep 2; echo up
