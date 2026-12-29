#!/usr/bin/env bash
# HTTPS tunnel to the local relay via localhost.run (SSH remote forward).
# Must be launched from a Muse agent/cron process: it needs the runtime
# egress proxy in its environment (connect-proxy.py reads it, never stores it).
# A plain systemd service has no egress in this VM, so the tunnel is not a
# systemd unit; the relay itself is.
set -uo pipefail
DIR="$(cd "$(dirname "$0")" && pwd)"
exec ssh -T -i "$HOME/.ssh/id_ed25519" -o IdentitiesOnly=yes \
  -o StrictHostKeyChecking=yes \
  -o UserKnownHostsFile="$DIR/known_hosts" \
  -o ServerAliveInterval=15 -o ServerAliveCountMax=4 \
  -o ExitOnForwardFailure=yes \
  -o ProxyCommand="$DIR/connect-proxy.py %h %p" \
  -R 80:localhost:8787 localhost.run
