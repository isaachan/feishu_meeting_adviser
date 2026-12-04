#!/usr/bin/env bash
# Install / upgrade the log platform (OpenObserve + Vector) as systemd units
# meeting-logs@openobserve|vector. Independent of prod-up.sh: application deploys
# neither restart nor reconfigure it, so logs keep flowing during a deploy.
# Nothing is downloaded here: the server has no GitHub access, so copy the two
# binaries into data/prod/dist/ first (docs/plans/LOGGING.md, 安装手册).
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
ENV_FILE="$ROOT/scripts/prod.env"
[[ -f "$ENV_FILE" ]] || { echo "Copy scripts/prod.env.example to $ENV_FILE and configure it" >&2; exit 1; }
source "$ENV_FILE"
: "${OPENOBSERVE_ROOT_EMAIL:?}" "${OPENOBSERVE_ROOT_PASSWORD:?}" "${PUBLIC_BASE_URL:?}"
[[ "$(uname -s)" == Linux ]] || { echo 'The log platform requires Linux/systemd' >&2; exit 1; }
for tool in logrotate curl sha256sum; do
  command -v "$tool" >/dev/null || { echo "Install $tool first" >&2; exit 1; }
done
DATA="$ROOT/data/prod"
DIST="$DATA/dist"
BIN="$DATA/bin"
umask 077
mkdir -p "$DATA"/{logs,openobserve,vector,bin} "$DIST"
for binary in openobserve vector; do
  if [[ -f "$DIST/$binary" ]]; then
    install -m 700 "$DIST/$binary" "$BIN/$binary.new"
    mv -f "$BIN/$binary.new" "$BIN/$binary"
  fi
  [[ -x "$BIN/$binary" ]] || { echo "Missing $BIN/$binary: copy it to $DIST/ first (docs/plans/LOGGING.md)" >&2; exit 1; }
done
user="$(id -un)"
group="$(id -gn)"
home="$HOME"
unit="$(mktemp)"
rotate="$(mktemp)"
trap 'rm -f "$unit" "$rotate"' EXIT
cat >"$unit" <<EOF
[Unit]
Description=Meeting advisor log platform %i
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
User=$user
WorkingDirectory=$ROOT
Environment=HOME=$home
ExecStart=/bin/bash $ROOT/scripts/logs-run.sh %i
Restart=on-failure
RestartSec=5
TimeoutStopSec=60
UMask=0077

[Install]
WantedBy=multi-user.target
EOF
cat >"$rotate" <<EOF
$ROOT/data/prod/logs/*.log {
    su $user $group
    daily
    maxsize 200M
    rotate 14
    missingok
    notifempty
    compress
    delaycompress
    copytruncate
}
EOF
first_install=0
if [[ -z "$(systemctl list-unit-files 'meeting-logs@.service' --no-legend 2>/dev/null)" ]]; then first_install=1; fi
sudo install -m 644 "$unit" /etc/systemd/system/meeting-logs@.service
sudo install -m 644 "$rotate" /etc/logrotate.d/meeting-advisor
if [[ "$first_install" == 1 ]]; then
  # Archive the pre-platform text logs so Vector starts from fresh files instead of
  # ingesting old history with ingestion-time timestamps.
  sudo logrotate -f /etc/logrotate.d/meeting-advisor
fi
sudo systemctl daemon-reload
start() { # component port path
  local component=$1 port=$2 path=$3 ready=0
  printf 'Starting %s ...\n' "$component"
  sudo systemctl enable "meeting-logs@$component.service" >/dev/null 2>&1
  sudo systemctl restart "meeting-logs@$component.service"
  for ((i=0; i<120; i++)); do
    if curl --noproxy '*' -fs "http://127.0.0.1:$port$path" >/dev/null 2>&1; then ready=1; break; fi
    sleep 1
  done
  [[ "$ready" == 1 ]] || { echo "$component health check failed on port $port" >&2; exit 1; }
  echo "$component: healthy on port $port"
}
start openobserve 5080 "${OPENOBSERVE_BASE_URI-/logs}/healthz"
start vector 8686 /health
{
  echo "installed_at: $(date -Is)"
  for binary in openobserve vector; do
    printf '%s sha256: %s\n' "$binary" "$(sha256sum "$BIN/$binary" | cut -d' ' -f1)"
  done
  for binary in openobserve vector; do
    printf '%s version: %s\n' "$binary" "$("$BIN/$binary" --version 2>&1 | head -1)"
  done
} > "$DATA/log-platform-versions"
echo "Log platform started; UI at ${PUBLIC_BASE_URL%/}${OPENOBSERVE_BASE_URI-/logs}/web/ (versions in data/prod/log-platform-versions)"
