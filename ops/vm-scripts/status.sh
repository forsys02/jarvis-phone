#!/usr/bin/env bash
set -uo pipefail
DIR="$(cd "$(dirname "$0")" && pwd)"
echo "relay service: $(systemctl is-active nyangson-relay.service 2>/dev/null || echo unknown)"
SUP_PID_FILE="$HOME/.config/nyangson/supervisor-state/tunnel.pid"
if [ -s "$SUP_PID_FILE" ] && kill -0 "$(cat "$SUP_PID_FILE")" 2>/dev/null; then
  echo "tunnel process: running (pid $(cat "$SUP_PID_FILE"))"
else
  echo "tunnel process: not running"
fi
echo -n "local health: "
curl -fsS --max-time 5 http://127.0.0.1:8787/health || echo FAIL
echo
URL="$(python3 -c "import json,pathlib; print(json.load(open(pathlib.Path.home()/'.config/nyangson/relay-state.json'))['public_url'])" 2>/dev/null || true)"
if [ -n "$URL" ]; then
  echo "tunnel URL: $URL"
  echo -n "public health: "
  curl -fsS --max-time 15 "$URL/health" || echo FAIL
  echo
else
  echo "tunnel URL: (not captured yet)"
fi
