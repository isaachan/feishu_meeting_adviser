#!/usr/bin/env bash
# Launched by systemd (meeting-logs@<component>), one instance per log-platform component.
# Binaries live in data/prod/bin (see scripts/logs-up.sh); credentials come from prod.env.
set -euo pipefail
shopt -u patsub_replacement 2>/dev/null || true
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
DATA="${LOG_PLATFORM_DATA_DIR:-$ROOT/data/prod}"
ENV_FILE="${LOG_PLATFORM_ENV_FILE:-$ROOT/scripts/prod.env}"
source "$ENV_FILE"
export OPENOBSERVE_BASE_URI="${OPENOBSERVE_BASE_URI-/logs}"
export OPENOBSERVE_URL="${OPENOBSERVE_URL:-http://127.0.0.1:5080${OPENOBSERVE_BASE_URI}}"
BIN="${LOG_PLATFORM_BIN_DIR:-$DATA/bin}"
export no_proxy="${no_proxy:-},127.0.0.1,localhost"
export NO_PROXY="$no_proxy"
case "$1" in
  openobserve)
    : "${OPENOBSERVE_ROOT_EMAIL:?}" "${OPENOBSERVE_ROOT_PASSWORD:?}"
    export ZO_ROOT_USER_EMAIL="$OPENOBSERVE_ROOT_EMAIL" ZO_ROOT_USER_PASSWORD="$OPENOBSERVE_ROOT_PASSWORD"
    export ZO_DATA_DIR="$DATA/openobserve" ZO_HTTP_ADDR=127.0.0.1 ZO_GRPC_ADDR=127.0.0.1
    if [[ -n "$OPENOBSERVE_BASE_URI" ]]; then
      export ZO_BASE_URI="$OPENOBSERVE_BASE_URI"
    fi
    export ZO_WEB_URL="${PUBLIC_BASE_URL%/}${OPENOBSERVE_BASE_URI:-}"
    export ZO_COMPACT_DATA_RETENTION_DAYS="${OPENOBSERVE_RETENTION_DAYS:-60}"
    export ZO_INGEST_ALLOWED_UPTO=72 ZO_TELEMETRY=false
    exec "$BIN/openobserve" ;;
  vector)
    : "${OPENOBSERVE_ROOT_EMAIL:?}" "${OPENOBSERVE_ROOT_PASSWORD:?}"
    LOGS_DIR="$DATA/logs" VECTOR_DATA_DIR="$DATA/vector"
    VECTOR_API_ADDR="${VECTOR_API_ADDR:-127.0.0.1:8686}"
    OPENOBSERVE_ORG="${OPENOBSERVE_ORG:-default}" OPENOBSERVE_STREAM=app_logs
    mkdir -p "$VECTOR_DATA_DIR"
    text="$(cat "$ROOT/scripts/logs/vector.toml")"
    for name in LOGS_DIR VECTOR_DATA_DIR VECTOR_API_ADDR OPENOBSERVE_URL OPENOBSERVE_ORG \
                OPENOBSERVE_STREAM OPENOBSERVE_ROOT_EMAIL OPENOBSERVE_ROOT_PASSWORD; do
      text="${text//@${name}@/${!name}}"
    done
    printf '%s\n' "$text" >"$VECTOR_DATA_DIR/vector.toml"
    chmod 600 "$VECTOR_DATA_DIR/vector.toml"
    exec "$BIN/vector" --config "$VECTOR_DATA_DIR/vector.toml" ;;
  *) exit 2 ;;
esac
