#!/usr/bin/env bash
# run.sh <label> <port> [N...]: streaming load at each N against the proxy on <port>
cd "$(dirname "$0")"; PY=/home/bdgr/Agents/GAIFA/services/relay/web/backend/.venv/bin/python
L=$1; P=$2; shift 2
for N in "${@:-64 256 512}"; do echo -n "$L "; $PY cpu.py $P -- http://127.0.0.1:$P $N 8 64 http://127.0.0.1:$P/health; sleep 1; done
