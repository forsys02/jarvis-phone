#!/usr/bin/env bash
# Start (or verify) the HTTPS tunnel and record its current URL.
# Run from a Muse agent/cron process so the egress proxy env is present.
set -uo pipefail
DIR="$(cd "$(dirname "$0")" && pwd)"
mkdir -p "$DIR/logs"

latest_url_from_log() {
  # localhost.run rotates the free domain; the newest one in the log wins.
  grep -aoE 'https://[a-z0-9]+\.app\.lhr\.life' "$DIR/logs/tunnel.log" 2>/dev/null | tail -1
}

public_health() {
  local url
  url="$(latest_url_from_log)"
  [ -n "$url" ] || url="$(cat "$DIR/tunnel-url.txt" 2>/dev/null || true)"
  [ -n "$url" ] || return 1
  if curl -fsS --max-time 15 "$url/health" >/dev/null 2>&1; then
    printf '%s\n' "$url" > "$DIR/tunnel-url.txt"
    return 0
  fi
  return 1
}

if [ -s "$DIR/tunnel.pid" ] && kill -0 "$(cat "$DIR/tunnel.pid")" 2>/dev/null && public_health; then
  echo "tunnel already up: $(cat "$DIR/tunnel-url.txt")"
  exit 0
fi

# Relay must be up first (systemd unit; reinstall after VM replacement).
if ! curl -fsS --max-time 5 http://127.0.0.1:8787/health >/dev/null 2>&1; then
  "$DIR/install-services.sh" >/dev/null 2>&1 || true
fi

if [ -s "$DIR/tunnel.pid" ]; then
  kill "$(cat "$DIR/tunnel.pid")" 2>/dev/null || true
  sleep 1
fi
rm -f "$DIR/tunnel-url.txt"
nohup "$DIR/run-tunnel.sh" > "$DIR/logs/tunnel.log" 2>&1 &
echo $! > "$DIR/tunnel.pid"

for _ in $(seq 1 30); do
  url="$(latest_url_from_log || true)"
  if [ -n "$url" ]; then
    printf '%s\n' "$url" > "$DIR/tunnel-url.txt"
    if public_health; then
      echo "tunnel up: $url"
      exit 0
    fi
  fi
  sleep 2
done
echo "tunnel failed to become healthy; see $DIR/logs/tunnel.log" >&2
exit 1
