#!/usr/bin/env bash
# Linux rehearsal of the log platform in Docker, with the real launcher, Vector
# config and OpenObserve: start both, ingest JSON + plain-text lines, run
# vector validate/test, exercise the base-URI routes and the search queries the
# admin-site bundle relies on. Nothing touches prod or the host: the repo is
# mounted read-only, all data lives in the container.
#
# Usage: scripts/logs-rehearsal.sh [BIN_DIR] [IMAGE]
#   BIN_DIR  directory with Linux `openobserve` and `vector` binaries built for the
#            container architecture (default data/prod/dist). On Apple Silicon that
#            is the linux-arm64 musl builds; see docs/plans/LOGGING.md §4.2.
#   IMAGE    a local Ubuntu 22.04/24.04 image with curl (default eclipse-temurin:17-jre-jammy).
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
BIN_DIR="${1:-$ROOT/data/prod/dist}"
IMAGE="${2:-eclipse-temurin:17-jre-jammy}"
for binary in openobserve vector; do
  [[ -x "$BIN_DIR/$binary" ]] || { echo "Missing $BIN_DIR/$binary (Linux build for the container architecture)" >&2; exit 1; }
done
command -v docker >/dev/null || { echo 'Install Docker first' >&2; exit 1; }
docker image inspect "$IMAGE" >/dev/null 2>&1 || { echo "Docker image $IMAGE is not available locally" >&2; exit 1; }
docker run --rm -i -v "$BIN_DIR:/opt/bin:ro" -v "$ROOT:/repo:ro" "$IMAGE" bash -s <<'REMOTE'
set -u
export LOG_PLATFORM_DATA_DIR=/work LOG_PLATFORM_ENV_FILE=/work/platform.env LOG_PLATFORM_BIN_DIR=/opt/bin
export ZO_HTTP_PORT=5080 ZO_GRPC_PORT=5081 OPENOBSERVE_URL=http://127.0.0.1:5080/logs VECTOR_API_ADDR=127.0.0.1:8686
AUTH='rehearsal@example.com:Rehearsal1!'
SID="s-$(printf 'a%.0s' {1..32})"
fail=0
check() { # description expected actual
  if [[ "$2" == "$3" ]]; then echo "ok   $1"; else echo "FAIL $1: expected [$2] got [$3]"; fail=1; fi
}
trap 'pkill -f "/opt/bin/(openobserve|vector)" 2>/dev/null; sleep 1' EXIT
mkdir -p /work/logs
printf "export OPENOBSERVE_ROOT_EMAIL='rehearsal@example.com'\nexport OPENOBSERVE_ROOT_PASSWORD='Rehearsal1!'\nexport PUBLIC_BASE_URL='http://rehearsal.invalid'\n" > /work/platform.env
cd /repo
bash scripts/logs-run.sh openobserve > /work/openobserve.out 2>&1 &
for i in $(seq 1 120); do curl -fs http://127.0.0.1:5080/logs/healthz >/dev/null 2>&1 && break; sleep 1; done
check "openobserve healthy under the base path (root user created from prod.env credentials)" 0 $?
NOW=$(date -u +%Y-%m-%dT%H:%M:%S)
w() { printf '{"@timestamp": "%s.%06dZ", "level": "%s", "service": "%s", "message": "%s"%s}\n' "$NOW" "$1" "$2" "$3" "$4" "$5" >> "/work/logs/$6"; }
w 100000 info advisor "ingest start: session=$SID source=loopback" ", \"session_id\": \"$SID\", \"source\": \"loopback\"" advisor.log
w 200000 info advisor "gateway submit: request_id=rm_rehearsal backend=opencode" ", \"session_id\": \"$SID\", \"request_id\": \"rm_rehearsal\"" advisor.log
w 300000 warning advisor "admin config: idle_timeout_s=900" "" advisor.log
w 400000 info stt-server "stt final: source_id=$SID:loopback finals=1" "" stt.log
printf 'WARN sherpa-onnx: native warning\n' >> /work/logs/stt.log
printf '{"@timestamp": "%s.000000Z", "level": "info", "service": "advisor", "message": "too old line", "session_id": "%s"}\n' \
  "$(date -u -d '80 hours ago' +%Y-%m-%dT%H:%M:%S)" "$SID" >> /work/logs/advisor.log
bash scripts/logs-run.sh vector > /work/vector.out 2>&1 &
for i in $(seq 1 30); do curl -fs http://127.0.0.1:8686/health >/dev/null 2>&1 && break; sleep 1; done
check "vector healthy" 0 $?
check "rendered config is mode 600" 600 "$(stat -c %a /work/vector/vector.toml)"
check "no placeholder left in the rendered config" 0 "$(grep -vE '^#' /work/vector/vector.toml | grep -c '@[A-Z_]*@' || true)"
d=$(mktemp -d); cp /work/vector/vector.toml "$d/"
/opt/bin/vector validate --config-dir "$d" > /work/validate.out 2>&1
check "vector validate" 0 $?
check "vector unit tests" "3 passed" "$(/opt/bin/vector test /work/vector/vector.toml scripts/logs/vector.test.toml 2>&1 | grep -c '\.\.\. passed') passed"
NOWUS=$(( $(date +%s) * 1000000 ))
q() { curl -s -u "$AUTH" -H 'Content-Type: application/json' -d "{\"query\":{\"sql\":\"$1\",\"start_time\":$((NOWUS-86400000000)),\"end_time\":$((NOWUS+3600000000)),\"from\":0,\"size\":100},\"search_type\":\"download\"}" 'http://127.0.0.1:5080/logs/api/default/_search?use_cache=false'; }
for i in $(seq 1 30); do [[ "$(q 'SELECT count(*) AS n FROM app_logs' | grep -o '"n":[0-9]*')" == '"n":5' ]] && break; sleep 1; done
check "all 5 fresh lines ingested, the 80h-old one rejected" '"n":5' "$(q 'SELECT count(*) AS n FROM app_logs' | grep -o '"n":[0-9]*')"
check "services split (plain-text line mapped from the file name)" '"service":"advisor","n":3"service":"stt-server","n":2' \
  "$(q 'SELECT service, count(*) AS n FROM app_logs GROUP BY service ORDER BY service' | grep -o '"service":"[^"]*","n":[0-9]*' | tr -d '\n')"
check "session field query" '"n":2' "$(q "SELECT count(*) AS n FROM app_logs WHERE session_id = '$SID'" | grep -o '"n":[0-9]*')"
check "context query (warning/error lines of other sessions)" '"n":1' "$(q "SELECT count(*) AS n FROM app_logs WHERE level IN ('warning', 'error') AND (session_id IS NULL OR session_id != '$SID')" | grep -o '"n":[0-9]*')"
check "newline-delimited batch rejected by _json (hence the array framing)" 400 "$(printf '{"level":"info","message":"a"}\n{"level":"info","message":"b"}\n' | curl -s -o /dev/null -w '%{http_code}' -u "$AUTH" -H 'Content-Type: application/json' --data-binary @- http://127.0.0.1:5080/logs/api/default/app_logs/_json)"
check "no vector warnings or errors" 0 "$(grep -ciE 'warn|error' /work/vector.out)"
if [[ "$fail" == 0 ]]; then echo "REHEARSAL PASSED"; else echo "REHEARSAL FAILED"; fi
exit $fail
REMOTE
