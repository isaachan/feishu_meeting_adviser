#!/usr/bin/env bash
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
ENV_FILE="$ROOT/scripts/prompt-studio.env"
[[ -f "$ENV_FILE" ]] || {
  echo "Copy scripts/prompt-studio.env.example to $ENV_FILE and configure it" >&2
  exit 1
}
source "$ENV_FILE"

: "${OPENCODE_BIN:?}" "${NOAM_BIN:?}" "${JIRA_URL:?}"
[[ "$(uname -s)" == Linux ]] || { echo 'prompt-studio service requires Linux/systemd' >&2; exit 1; }
[[ $EUID -ne 0 ]] || { echo 'Run as the deployment user; the script uses sudo internally' >&2; exit 1; }
[[ "$JIRA_URL" == https://* ]] || { echo 'JIRA_URL must start with https://' >&2; exit 1; }
[[ "$OPENCODE_BIN" == /* && -x "$OPENCODE_BIN" ]] \
  || { echo 'OPENCODE_BIN must be an absolute executable path' >&2; exit 1; }
[[ "$NOAM_BIN" == /* && -x "$NOAM_BIN" ]] \
  || { echo 'NOAM_BIN must be an absolute executable path' >&2; exit 1; }

DATA_DIR="${PROMPT_STUDIO_DATA_DIR:-$ROOT/data/prompt-studio}"
AUTH="${PROMPT_STUDIO_AUTH:-$HOME/.local/share/opencode/auth.json}"
PROVIDER="${PROMPT_STUDIO_PROVIDER_CONFIG:-$DATA_DIR/provider.json}"
HOST="${PROMPT_STUDIO_HOST:-127.0.0.1}"
PORT="${PROMPT_STUDIO_PORT:-8765}"
PYTHON_BIN="${PYTHON_BIN:-python3.15}"
VENV="$ROOT/.venv-prompt-studio"

case "$HOST" in
  127.0.0.1|0.0.0.0) ;;
  *) echo 'PROMPT_STUDIO_HOST must be 127.0.0.1 or 0.0.0.0' >&2; exit 1 ;;
esac
[[ "$PORT" =~ ^[0-9]+$ ]] && ((PORT > 0 && PORT < 65536)) \
  || { echo 'PROMPT_STUDIO_PORT must be 1-65535' >&2; exit 1; }
command -v curl >/dev/null || { echo 'Install curl first' >&2; exit 1; }
command -v systemctl >/dev/null || { echo 'systemd is required' >&2; exit 1; }
command -v "$PYTHON_BIN" >/dev/null \
  || { echo "Missing $PYTHON_BIN; install Python 3.15 and python3.15-venv" >&2; exit 1; }
"$PYTHON_BIN" -m ensurepip --version >/dev/null 2>&1 \
  || { echo "$PYTHON_BIN lacks ensurepip; install python3.15-venv" >&2; exit 1; }

git -C "$ROOT" diff --quiet && git -C "$ROOT" diff --cached --quiet \
  || { echo 'Commit source changes before deploying' >&2; exit 1; }
if systemctl is-active --quiet prompt-studio.service; then
  echo 'prompt-studio.service already running; use prompt-studio-down.sh first' >&2
  exit 1
fi

chmod 600 "$ENV_FILE"
umask 077
mkdir -p "$DATA_DIR/logs"
[[ -f "$PROVIDER" && ! -L "$PROVIDER" ]] \
  || { echo "Missing provider config: $PROVIDER (see docs/plans/PROMPT_STUDIO_MANUAL.md 3.3)" >&2; exit 1; }
[[ -f "$AUTH" && -r "$AUTH" ]] \
  || { echo "OpenCode auth.json not found or unreadable: $AUTH" >&2; exit 1; }
for file in "${PROMPT_STUDIO_NSDP_TOKEN_FILE:-}" "${PROMPT_STUDIO_JIRA_TOKEN_FILE:-}"; do
  [[ -z "$file" || -f "$file" ]] \
    || { echo "Token file not found: $file" >&2; exit 1; }
done
if [[ -d "$VENV" && ! -x "$VENV/bin/python" ]]; then
  echo "Removing incomplete venv: $VENV"
  rm -rf "$VENV"
fi
if [[ -x "$VENV/bin/python" ]]; then
  actual="$("$VENV/bin/python" -c 'import sys; print(f"{sys.version_info.major}.{sys.version_info.minor}")')"
  expected="$("$PYTHON_BIN" -c 'import sys; print(f"{sys.version_info.major}.{sys.version_info.minor}")')"
  if [[ "$actual" != "$expected" ]]; then
    echo "Recreating venv with Python $expected (was $actual): $VENV"
    rm -rf "$VENV"
  fi
fi
if [[ ! -x "$VENV/bin/python" ]]; then
  "$PYTHON_BIN" -m venv "$VENV"
fi
"$VENV/bin/pip" install --upgrade --force-reinstall \
  "$ROOT/shared" "$ROOT/auth" "$ROOT/advisor" "$ROOT/llm-gateway" "$ROOT/prompt-studio"
"$VENV/bin/prompt-studio" init --data-dir "$DATA_DIR" >/dev/null

user="$(id -un)"
home="$HOME"
unit="$(mktemp)"
trap 'rm -f "$unit"' EXIT
cat >"$unit" <<UNIT
[Unit]
Description=Prompt Studio (meeting advisor prompt replay)
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
User=$user
WorkingDirectory=$ROOT
Environment=HOME=$home
ExecStart=/bin/bash $ROOT/scripts/prompt-studio-run.sh
Restart=on-failure
RestartSec=5
TimeoutStopSec=60
KillMode=control-group
UMask=0077

[Install]
WantedBy=multi-user.target
UNIT
sudo install -m 644 "$unit" /etc/systemd/system/prompt-studio.service
sudo systemctl daemon-reload
sudo systemctl enable --now prompt-studio.service

ready=0
for ((i=0; i<120; i++)); do
  if curl --noproxy '*' --max-time 5 -fs "http://127.0.0.1:$PORT/api/health" >/dev/null; then
    ready=1
    break
  fi
  if ! systemctl is-active --quiet prompt-studio.service; then
    echo 'prompt-studio.service exited during startup' >&2
    break
  fi
  sleep 1
done
if [[ "$ready" != 1 ]]; then
  echo "prompt-studio health check failed on port $PORT" >&2
  echo "Inspect: journalctl -u prompt-studio.service -n 100 --no-pager" >&2
  echo "         $DATA_DIR/logs/prompt-studio.log" >&2
  exit 1
fi

git -C "$ROOT" rev-parse HEAD >"$DATA_DIR/deployed-commit"
version="$("$VENV/bin/prompt-studio" --version)"
printf 'prompt-studio: http://127.0.0.1:%s/ (version %s, commit %s)\n' \
  "$PORT" "$version" "$(<"$DATA_DIR/deployed-commit")"
if [[ "$HOST" == 0.0.0.0 ]]; then
  echo 'WARNING: UI is unauthenticated and bound to 0.0.0.0; restrict to a trusted network/firewall.'
fi
