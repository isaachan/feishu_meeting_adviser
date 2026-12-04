#!/bin/zsh
# Local all-on-Mac bring-up: auth + stt-server + llm-gateway + advisor + bot.
# Usage: ./local-up.sh   (env from scripts/local.env, see local.env.example)
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
ENV_FILE="${1:-$ROOT/scripts/local.env}"
[ -f "$ENV_FILE" ] || { echo "缺少 $ENV_FILE（复制 local.env.example 并填写）"; exit 1; }
source "$ENV_FILE"
export DEPLOY_COMMIT="$(git -C "$ROOT" rev-parse --short HEAD 2>/dev/null || true)"

: "${AUTH_FEISHU_APP_ID:?}" "${AUTH_FEISHU_APP_SECRET:?}"
: "${BOT_APP_ID:?}" "${BOT_APP_SECRET:?}"
: "${BOT_LLM_BASE_URL:?}" "${BOT_LLM_MODEL:?}" "${BOT_LLM_API_KEY:?}"
: "${ADMIN_USERS:?请设置 ADMIN_USERS（逗号分隔的飞书 user_id）}"
: "${STT_MODEL_DIR:?请设置 STT_MODEL_DIR（模型下载见 docs/LOCAL_TESTING.md）}"
[ -d "$STT_MODEL_DIR" ] || { echo "STT_MODEL_DIR 不存在: $STT_MODEL_DIR"; exit 1; }
REMOTE_BACKEND="${REMOTE_BACKEND:-fake}"
AUTH_BASE_URL="${AUTH_BASE_URL:-http://127.0.0.1:8381}"
NOAM_BIN="${NOAM_BIN:-$HOME/.local/bin/noam}"   # NSDP 查询（gateway --noam-bin）
DECISION_OUTPUT="${DECISION_OUTPUT:-decision-v2}" # decision-v1 | decision-v2（v2 reply 为受限 Markdown）
BOT_RICH_TEXT="${BOT_RICH_TEXT:-1}"              # 听会 reply 的 Markdown；控制卡片始终可交互

# 对外可达地址：默认自动探测本机 IP（en0 -> en1），可用 HOST_IP 覆盖。
# 服务全部绑定 0.0.0.0，录制器/调试可从局域网其它机器通过 ws://$HOST_IP:8400/ingest 连入。
HOST_IP="${HOST_IP:-$(ipconfig getifaddr en0 2>/dev/null || ipconfig getifaddr en1 2>/dev/null || echo 127.0.0.1)}"
INGEST_URL="${INGEST_URL:-ws://$HOST_IP:8400/ingest}"

VENV="$ROOT/.venv-local"
if [ ! -x "$VENV/bin/python" ]; then
  echo "[setup] 创建虚拟环境（首次运行约 2-5 分钟，取决于网络）"
  python3 -m venv "$VENV"
  "$VENV/bin/pip" install --quiet --timeout 60 --retries 2 --upgrade pip
fi
if ! ls "$VENV/lib/"*"/site-packages/__editable__.meeting_shared"*-*.pth >/dev/null 2>&1; then
  echo "[setup] 安装模块 meeting-shared …"
  "$VENV/bin/pip" install --timeout 60 --retries 2 -e "$ROOT/shared"
fi
for m in auth stt-server llm-gateway advisor bot recorder admin-site; do
  marker="$VENV/lib/"*"/site-packages/__editable__.${m//-/_}"*-*.pth
  if ! ls $~marker >/dev/null 2>&1; then
    echo "[setup] 安装模块 $m …"
    "$VENV/bin/pip" install --timeout 60 --retries 2 -e "$ROOT/$m"
  fi
done
# 已有 editable 安装不会自动同步 bot 新增的 SOCKS 代理依赖。
if ! "$VENV/bin/python" -c "from python_socks.async_.asyncio import Proxy" >/dev/null 2>&1; then
  echo "[setup] 更新 bot 代理依赖 …"
  "$VENV/bin/pip" install --timeout 60 --retries 2 -e "$ROOT/bot"
fi
# GUI 客户端（含 PySide6，体积较大，首次安装慢）。
# 注意：仅检查 editable marker 不够——若曾为跑单测装过不带 [ui] 的 gui，
# marker 已存在但缺 PySide6，需一并检测。
if ! ls "$VENV/lib/"*"/site-packages/__editable__.gui"*-*.pth >/dev/null 2>&1 \
   || ! "$VENV/bin/python" -c "import PySide6" >/dev/null 2>&1; then
  echo "[setup] 安装模块 gui[ui] …"
  "$VENV/bin/pip" install --timeout 60 --retries 2 -e "$ROOT/gui[ui]"
fi
echo "[setup] 依赖就绪"

DATA="$ROOT/data/local"
mkdir -p "$DATA"/{auth,advisor,logs}
chmod 700 "$DATA" "$DATA/auth" "$DATA/advisor"   # advisor/auth 数据目录安全基线(700)
PIDS="$DATA/pids"
: > "$PIDS"

healthz() { curl --noproxy '*' -sf "http://127.0.0.1:$1/healthz" >/dev/null; }
wait_up() { for _ in {1..60}; do healthz "$1" && return 0; sleep 0.5; done; return 1; }

start() { # name port cmd...
  local name=$1 port=$2; shift 2
  ( "$@" >"$DATA/logs/$name.log" 2>&1 & echo $! >> "$PIDS" )
  if [ "$port" != "-" ]; then
    wait_up "$port" || { echo "$name 未就绪（见 $DATA/logs/$name.log）"; exit 1; }
  else
    sleep 1.5
    kill -0 $(tail -1 "$PIDS") 2>/dev/null || { echo "$name 启动失败（见日志）"; exit 1; }
  fi
  echo "✓ $name"
}

start auth    8381 env AUTH_FEISHU_APP_ID="$AUTH_FEISHU_APP_ID" \
                     AUTH_FEISHU_APP_SECRET="$AUTH_FEISHU_APP_SECRET" \
  "$VENV/bin/auth" serve --data-dir "$DATA/auth" --host 0.0.0.0 --port 8381 \
    --base-url "$AUTH_BASE_URL" \
    --admin-callback-url "http://127.0.0.1:8390/oauth/callback"

start stt     8393 "$VENV/bin/stt-server" serve --host 0.0.0.0 --port 8392 \
  --health-port 8393 --auth none --model-dir "$STT_MODEL_DIR"

start gateway 8377 "$VENV/bin/llm-gateway" serve --host 127.0.0.1 --port 8377 \
  --database "$DATA/gateway.sqlite3" --noam-bin "$NOAM_BIN"

start advisor 8380 "$VENV/bin/advisor" serve --data-dir "$DATA/advisor" \
  --api-host 0.0.0.0 --api-port 8380 --ingest-port 8400 \
  --ingest-url "$INGEST_URL" \
  --stt-url ws://127.0.0.1:8392 --gateway-url http://127.0.0.1:8377 \
  --auth-url http://127.0.0.1:8381 --model remote --remote-backend "$REMOTE_BACKEND" \
  --decision-output "$DECISION_OUTPUT" \
  --calendar feishu --nsdp noam --gui-min-supported "${GUI_MIN_SUPPORTED:-}"

# 飞书长连接直连，避免 macOS 系统 SOCKS 代理导致 WebSocket 握手超时。
BOT_NO_PROXY="${no_proxy:-},${NO_PROXY:-},feishu.cn,.feishu.cn"
start bot     -    env BOT_APP_ID="$BOT_APP_ID" BOT_APP_SECRET="$BOT_APP_SECRET" \
                     BOT_RICH_TEXT="$BOT_RICH_TEXT" \
                     BOT_LLM_BASE_URL="$BOT_LLM_BASE_URL" BOT_LLM_MODEL="$BOT_LLM_MODEL" \
                     BOT_LLM_API_KEY="$BOT_LLM_API_KEY" \
                     no_proxy="$BOT_NO_PROXY" NO_PROXY="$BOT_NO_PROXY" \
  "$VENV/bin/bot" serve --advisor-url http://127.0.0.1:8380 --database "$DATA/bot/dialogue.sqlite3"

start admin-site 8390 "$VENV/bin/admin-site" serve --advisor-url http://127.0.0.1:8380 \
  --logs-dir "$DATA/logs" --host 127.0.0.1 --port 8390

echo
echo "全部就绪（本机 IP: $HOST_IP）"
echo "  auth:    http://$HOST_IP:8381  (回调基址 $AUTH_BASE_URL)"
echo "  stt:     ws://$HOST_IP:8392   health http://$HOST_IP:8393"
echo "  gateway: http://$HOST_IP:8377"
echo "  advisor: http://$HOST_IP:8380  ingest $INGEST_URL"
echo "  bot: 飞书长连接（无监听端口）"
echo "  admin:  http://127.0.0.1:8390  （运维台：会话列表/手工停止/会话日志包 + 六节点日志流）"
echo "  GUI:    $VENV/bin/gui   （服务器地址填 http://127.0.0.1:8380）"
echo "日志：$DATA/logs/   停止：scripts/local-down.sh"
