#!/usr/bin/env bash
# Launched by systemd (meeting-logs@<component>), one instance per log-platform component.
# Binaries live in data/prod/bin (see scripts/logs-up.sh); credentials come from prod.env.
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
source "$ROOT/scripts/prod.env"
DATA="$ROOT/data/prod"
BIN="$DATA/bin"
export no_proxy="${no_proxy:-},127.0.0.1,localhost"
export NO_PROXY="$no_proxy"
case "$1" in
  openobserve)
    : "${OPENOBSERVE_ROOT_EMAIL:?}" "${OPENOBSERVE_ROOT_PASSWORD:?}"
    export ZO_DATA_DIR="$DATA/openobserve" ZO_HTTP_ADDR=127.0.0.1 ZO_GRPC_ADDR=127.0.0.1
    export ZO_BASE_URI=/logs ZO_WEB_URL="${PUBLIC_BASE_URL%/}/logs"
    export ZO_COMPACT_DATA_RETENTION_DAYS="${OPENOBSERVE_RETENTION_DAYS:-60}"
    export ZO_INGEST_ALLOWED_UPTO=72 ZO_TELEMETRY=false
    exec "$BIN/openobserve" ;;
  vector)
    : "${OPENOBSERVE_ROOT_EMAIL:?}" "${OPENOBSERVE_ROOT_PASSWORD:?}"
    export LOGS_DIR="$DATA/logs" VECTOR_DATA_DIR="$DATA/vector"
    export VECTOR_ENDPOINT=http://127.0.0.1:5080 OPENOBSERVE_ORG="${OPENOBSERVE_ORG:-default}"
    export OPENOBSERVE_STREAM=app_logs
    exec "$BIN/vector" --config "$ROOT/scripts/logs/vector.toml" ;;
  *) exit 2 ;;
esac
