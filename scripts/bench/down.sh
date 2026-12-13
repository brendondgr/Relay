#!/usr/bin/env bash
for port in 4199 9199 4299 4399; do for p in $(ss -ltnp | grep ":$port " | grep -o 'pid=[0-9]*' | cut -d= -f2 | sort -u); do kill -TERM $p 2>/dev/null; done; done; sleep 1.5; true
