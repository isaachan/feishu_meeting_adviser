#!/usr/bin/env bash
# Launched by prompt-studio.service.
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
ENV_FILE="$ROOT/scripts/prompt-studio.env"
[[ -f "$ENV_FILE" ]] || { echo "Missing $ENV_FILE" >&2; exit 1; }
source "$ENV_FILE"

DATA_DIR="${PROMPT_STUDIO_DATA_DIR:-$ROOT/data/prompt-studio}"
AUTH="${PROMPT_STUDIO_AUTH:-$HOME/.local/share/opencode/auth.json}"
PROVIDER="${PROMPT_STUDIO_PROVIDER_CONFIG:-$DATA_DIR/provider.json}"
HOST="${PROMPT_STUDIO_HOST:-127.0.0.1}"
PORT="${PROMPT_STUDIO_PORT:-8765}"
MODEL="${PROMPT_STUDIO_MODEL:-nio/DeepSeek-V4.1-Flash}"

: "${OPENCODE_BIN:?}" "${NOAM_BIN:?}" "${JIRA_URL:?}"
case "$HOST" in
  127.0.0.1|0.0.0.0) ;;
  *) echo "PROMPT_STUDIO_HOST must be 127.0.0.1 or 0.0.0.0" >&2; exit 1 ;;
esac
[[ "$PORT" =~ ^[0-9]+$ ]] && ((PORT > 0 && PORT < 65536)) \
  || { echo "PROMPT_STUDIO_PORT must be 1-65535" >&2; exit 1; }

export PYTHONUNBUFFERED=1
export PATH="$(dirname "$OPENCODE_BIN"):$(dirname "$NOAM_BIN"):$PATH"
mkdir -p "$DATA_DIR/logs"

args=(serve --host "$HOST" --port "$PORT" --data-dir "$DATA_DIR"
      --model "$MODEL" --opencode-auth "$AUTH"
      --opencode-provider-config "$PROVIDER" --jira-url "$JIRA_URL")
[[ -z "${PROMPT_STUDIO_PROMPT_DIR:-}" ]] || args+=(--prompt-dir "$PROMPT_STUDIO_PROMPT_DIR")
[[ -z "${PROMPT_STUDIO_NSDP_TOKEN_FILE:-}" ]] || args+=(--nsdp-token-file "$PROMPT_STUDIO_NSDP_TOKEN_FILE")
[[ -z "${PROMPT_STUDIO_JIRA_TOKEN_FILE:-}" ]] || args+=(--jira-token-file "$PROMPT_STUDIO_JIRA_TOKEN_FILE")
[[ -z "${PROMPT_STUDIO_OWNER:-}" ]] || args+=(--owner "$PROMPT_STUDIO_OWNER")

exec >>"$DATA_DIR/logs/prompt-studio.log" 2>&1
exec "$ROOT/.venv-prompt-studio/bin/prompt-studio" "${args[@]}"
