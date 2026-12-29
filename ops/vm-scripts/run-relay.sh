#!/bin/sh
# 냥손 릴레이 런처 — install.py가 생성하는 규격 파일. 직접 고치지 마세요.
# 고칠 일이 있으면 환경변수로 덮어쓰세요(아래 기본값은 환경이 우선).
set -eu
cd "$(dirname "$0")"
export RELAY_PORT="${RELAY_PORT:-8787}"
export RELAY_HOST="${RELAY_HOST:-127.0.0.1}"
export RELAY_DATA="${RELAY_DATA:-$PWD/relay_data.json}"
export RELAY_ADMIN_TOKEN_FILE="${RELAY_ADMIN_TOKEN_FILE:-$HOME/.config/nyangson/admin-token}"
export RELAY_PROXY_FILE="${RELAY_PROXY_FILE:-$HOME/.config/nyangson/proxy.env}"
export RELAY_STATE_FILE="${RELAY_STATE_FILE:-$HOME/.config/nyangson/relay-state.json}"
export PYTHONUNBUFFERED="${PYTHONUNBUFFERED:-1}"
exec python3 "$PWD/relay.py"
