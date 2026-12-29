#!/usr/bin/env bash
# Install/restart the relay after VM replacement.
# Canonical files live in this home directory; the /etc unit is a copy.
# The HTTPS tunnel is started separately by start-tunnel.sh from a Muse
# agent/cron process (systemd services have no egress proxy in this VM).
set -euo pipefail
DIR="$(cd "$(dirname "$0")" && pwd)"
chmod +x "$DIR"/*.sh "$DIR/connect-proxy.py"
cp "$DIR/nyangson-relay.service" /etc/systemd/system/nyangson-relay.service
systemctl daemon-reload
systemctl enable --now nyangson-relay.service
# Retire the earlier cloudflared unit if present: quick tunnels cannot
# reach Cloudflare from this VM's egress.
systemctl disable --now nyangson-tunnel.service 2>/dev/null || true
systemctl --no-pager --full status nyangson-relay.service || true
