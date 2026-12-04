# 日志平台（OpenObserve + Vector）

状态：**已实现（T20）并在本机 Linux 容器里完成端到端预演（§8），待生产验收**。本文是日志字段契约、离线安装手册与运维手册；部署总览见 [DEPLOYMENT](../DEPLOYMENT.md) §8。

## 1. 目标与拓扑

同机新增两个单二进制进程，与应用发布周期解耦：

```
advisor ─┐
bot ─────┤  JSON 行  data/prod/logs/*.log ──▶ vector (file + remap) ──HTTP/gzip──▶ openobserve 127.0.0.1:5080
auth ────┤               │                        │ checkpoint/落盘缓冲            本地盘 parquet，保留 60 天
stt ─────┤               └── admin-site tail -f   └── 非 JSON 行按原样入库               │
gateway ─┤                                                                          nginx /logs/ → 浏览器
admin ───┘                                              admin-site「下载会话日志」──▶ POST /api/default/_search
```

- **应用不直连日志平台**：平台故障不影响业务；日志文件照常写，Vector 凭 checkpoint 续传。
- **不引入 Docker / Kafka / ES**：全部原生进程 + systemd，与现有部署方式一致。
- **`prod-up.sh` / `prod-down.sh` 不管日志平台**：`scripts/logs-up.sh` / `logs-down.sh` 独立。

## 2. 日志字段契约

六个服务（advisor、bot、auth、stt-server、llm-gateway、admin-site）统一由共享内核 `meeting-shared` 提供 `jsonlog`，把 stdlib logging 渲染为**一行一个 JSON 对象**，追加到 `data/prod/logs/<svc>.log`（`prod-run.sh` 的重定向不变）。各服务在同一仓库、同一 commit 下与 `shared/` 一起安装，`integrations/test_log_platform.py` 守护“无本地拷贝、都依赖 meeting-shared”。

GUI 客户端不在上述服务面内：它只在用户机器上写本地滚动日志（`gui.log`，保留 7 天），用于现场崩溃/故障诊断，不上报日志平台。详见 [gui/README](https://github.com/isaachan/meetingadvisor-client/blob/main/gui/README.md#本地日志)。

| 字段 | 说明 |
|---|---|
| `@timestamp` | RFC3339 UTC（微秒）。OpenObserve 以此为事件时间，离线补传时间仍准确 |
| `level` | `info` / `warning` / `error` / `debug` / `critical`（stdlib 级别名小写） |
| `service` | 六服务之一；非 JSON 行按文件名推断（`stt.log` → `stt-server`，`gateway.log` → `llm-gateway`） |
| `logger` / `thread` / `pid` | stdlib 记录属性 |
| `message` | 沿用原有文本模板（含 `session=%s` 等），便于本地 grep 与旧习惯兼容 |
| `session_id` `source` `request_id` `job_id` | 关联字段，仅在线程/任务入口绑定时出现（见 §3） |
| `exception` | `LOG.exception` 时的 traceback（JSON 转义，仍为一行） |
| `version` / `commit` | 服务版本、部署 commit（`DEPLOY_COMMIT`，由 `prod-run.sh` / `local-up.sh` 导出） |

示例：

```json
{"@timestamp":"2026-12-01T08:31:45.123456Z","level":"info","service":"advisor","logger":"advisor.ingest","message":"ingest start: session=s-4d54… source=loopback resume=false …","session_id":"s-4d54…","source":"loopback","version":"0.1.5","commit":"508e1c3","pid":12345,"thread":"Thread-1 (_serve)"}
```

规则：

1. 现有约 120 处日志语句**一条不改**；关联字段由 `log_context()` / `bind_log_context()` 注入。
2. **线程不继承 contextvar（3.11）**：凡是新线程/新任务里处理某个会话，必须在该入口显式绑定一次（3.14 默认继承，但不要依赖）。
3. **兜底**：没有绑定 `session_id` 时，message 文本里出现的 `s-<32 位十六进制>` 自动识别为 `session_id`——advisor/stt 的大部分行本来就打印了它。
4. 新增日志字段只需在绑定处传入：`with log_context(session_id=sid, job_id=jid): …`；字段名保持下划线小写。

## 3. 会话关联注入点

| 服务 | 入口 | 绑定字段 |
|---|---|---|
| advisor | `supervisor._loop`（每会话一线程） | `session_id` |
| advisor | `RemoteModelBackend.decide`（模型任务线程） | `session_id` `request_id` |
| advisor | `ingest._Connection._start`（每连接一个任务） | `session_id` `source` |
| advisor | HTTP API 线程 | 文本兜底（路径与消息里都带 `s-…`） |
| llm-gateway | `scheduler._execute`（工作线程，每个任务绑定并在 finally 重置） | `session_id` `request_id` |
| llm-gateway | HTTP 处理线程（`/v1/inference-jobs*`、`/v1/context-sessions`） | `request_id` `session_id` |
| stt-server | 连接任务 | 文本兜底（`source_id=<sid>:<source>`） |
| bot | `poll_once` 每条 outbox / notification 行 | `session_id` |

## 4. 安装手册（服务器不能访问 GitHub Release）

### 4.1 前置

- 服务器：≥ 1 GB 空闲内存、≥ 10 GB 空闲磁盘；已装 `logrotate`、`curl`、`nginx`（Ubuntu 默认有 logrotate）。
- 确认架构：`uname -m`（一般为 `x86_64`）。

### 4.2 在有外网的笔记本上下载两个二进制

预演通过的组合：**Vector 0.63.0 + OpenObserve v1.2.0**（二进制已放在本仓库工作机的 `data/prod/dist/`，附 `SHA256SUMS.txt`，可直接 scp）。

| 组件 | 来源 | 取什么 |
|---|---|---|
| Vector | <https://github.com/vectordotdev/vector/releases> | `vector-<版本>-x86_64-unknown-linux-musl.tar.gz`（musl 静态构建，不依赖服务器 glibc），解包取 `vector-x86_64-unknown-linux-musl/bin/vector` |
| OpenObserve | <https://downloads.openobserve.ai/releases/openobserve/v<版本>/openobserve-v<版本>-linux-amd64-musl.tar.gz>（GitHub Release 页已不附二进制；列出的 `openobserve-ee-*` 是企业版） | 同样选 **musl**：`-linux-amd64.tar.gz` 的 glibc 构建要求 glibc ≥ 2.39（Ubuntu 24.04+）。解包得到单个 `openobserve` |

两个文件分别改名为 `vector`、`openobserve`。记下 sha256（`shasum -a 256 <文件>`），与服务器上 `data/prod/log-platform-versions` 对照。

### 4.3 拷到服务器并安装

```bash
# 笔记本（data/prod/dist/ 里已放好两个二进制与 SHA256SUMS.txt）
scp data/prod/dist/vector data/prod/dist/openobserve <server>:~/feishu_meeting_advisor/data/prod/dist/

# 服务器（部署用户）
cd ~/feishu_meeting_adviser
# 1) scripts/prod.env 增加两项（见 prod.env.example）
#    export OPENOBSERVE_ROOT_EMAIL='logs@example.com'
#    export OPENOBSERVE_ROOT_PASSWORD='<8–128 位，含大小写字母、数字、特殊字符>'
#    可选：export OPENOBSERVE_RETENTION_DAYS=60
git pull                                   # 包含日志平台脚本的 commit
scripts/logs-up.sh                         # 幂等：装 unit/logrotate、起服务、健康检查
```

`logs-up.sh` 做的事：把 `data/prod/dist/{openobserve,vector}` 原子替换到 `data/prod/bin/`；安装 `meeting-logs@.service`（模板单元，实例 `openobserve` / `vector`）与 `/etc/logrotate.d/meeting-advisor`；**首次安装会先 `logrotate -f` 归档现有纯文本日志**（避免把历史以入库时间灌进来），然后启动并等待 `127.0.0.1:5080/logs/healthz`、`127.0.0.1:8686/health`；把二进制 sha256 与版本写到 `data/prod/log-platform-versions`。

`logs-run.sh` 每次启动时把 `scripts/logs/vector.toml` 的 `@占位符@` 渲染到 `data/prod/vector/vector.toml`（600，含密码）——Vector 0.63 已不再做 `${ENV}` 配置插值。

此时平台已可用：现有纯文本日志以「RAW」事件（只有 `message`、按文件名推断 `service`）进入 `app_logs` 流，应用**无需重启**即可全文检索。

### 4.4 发布应用（JSON 日志 + nginx `/logs/` + 运维台下载）

按 [DEPLOYMENT](../DEPLOYMENT.md) §7.2 常规流程：`scripts/prod-down.sh [--drain]` → 更新 commit → `scripts/prod-up.sh`。nginx 提供 `location /logs/`（WebSocket 透传），浏览器访问 `http://meetingadvisor-admin.nioint.com/logs/`，用 `OPENOBSERVE_ROOT_EMAIL/PASSWORD` 登录；运维台会话表提供「下载日志」按钮。

### 4.5 验收清单

1. `systemctl status 'meeting-logs@*'` 两个单元 active；`curl -s 127.0.0.1:8686/health` 返回 `{"ok":true}`；`curl -s 127.0.0.1:5080/logs/healthz` 返回 200。
2. OpenObserve → Logs → 选流 `app_logs`：几秒内出现新事件，`service`/`level`/`message` 字段可筛。
3. `tail -1 data/prod/logs/advisor.log` 是单行 JSON；运维台「日志」页六节点均可读（已渲染为 `时:分:秒.毫秒 级别 消息`）。
4. 开一场测试会议后，运维台点「下载日志」：zip 内含 `README.txt`、`meta.json`、`transcript.json`、`timings.json`、各服务 `.log`、`all.jsonl`、`context-window.log`；`advisor.log` 覆盖 ingest → stt → 模型 → 排空全链路，且带 `session_id`。

## 5. 运维手册

| 项目 | 操作 |
|---|---|
| 启停 | `sudo systemctl restart meeting-logs@openobserve` / `@vector`；全部停止 `scripts/logs-down.sh`（保留数据与日志文件） |
| 升级 | 笔记本下载新版二进制 → scp 覆盖 `data/prod/dist/` → `scripts/logs-up.sh`（原子替换并重启）。OpenObserve 建议按季度或按需升级；回退=放回旧二进制再跑一次。升级前先用 `scripts/logs-rehearsal.sh`（§8）预演 |
| checkpoint | **不要删除 `data/prod/vector/`**：里面是每个日志文件的读取位置，删了会把现有文件从头重灌一遍（重复） |
| 保留期 | `ZO_COMPACT_DATA_RETENTION_DAYS`（`prod.env` 的 `OPENOBSERVE_RETENTION_DAYS`，默认 60）；过期与小文件合并全自动，无需手工维护 |
| 本地日志文件 | logrotate：daily / 200MB 触发 / 保留 14 份 / copytruncate + compress（`prod-run.sh` 用 `>>` 不重开文件，必须 copytruncate） |
| 容量 | OpenObserve「Streams」页看 `app_logs` 压缩后大小；按 10 路并发估算 60 天约 5–10 GB |
| 备份 | 不要求（非业务数据；现有备份范围不变） |
| 监控 | 两单元 `Restart=on-failure`；可选告警见 TODO T21 |
| 凭据 | 见下方「账号」；端点仅 127.0.0.1。独立 ingestion token / TLS 列在 T21 |

账号（OpenObserve v1.2.0 开源版实测）：

- `OPENOBSERVE_ROOT_EMAIL/PASSWORD` 有三个用途：① OpenObserve **首次启动**时创建 root 用户（即 `/logs/` 的网页登录）；② Vector 写入日志的 Basic_auth（渲染进 `vector.toml`）；③ admin-site 下载日志包时的查询凭据。
- ①只在首次启动生效：之后改 `prod.env` 里的密码，**OpenObserve 里存的密码不会变**，而 ②③ 会立刻用新值 → 全部 401。轮换 root 密码的正确顺序：先在网页 IAM → Users 里改（或 `PUT /api/default/users/<email>`，body `{"change_password":true,"old_password":"旧","new_password":"新"}`），再把 `prod.env` 改成同一个值，然后 `scripts/logs-up.sh`（重渲染并重启 Vector）和 `sudo systemctl restart meeting-advisor@admin-site`。
- 多人使用：用 root 登录网页 → IAM → Users → 添加用户，角色选 `admin`。开源版只能建 `admin`（`user/editor/viewer` 是企业版 RBAC），`admin` 能看、查、建仪表盘/告警、甚至删流，**不能**增删用户或改别人密码（仅 root 能）。邮箱只是登录名，不需要真实可达、不发验证邮件；删除用户同样在 IAM → Users。脚本化：`POST /api/default/users`，body `{"email":"…","password":"…","role":"admin"}`（Basic auth 用 root）。
- 建议分工：root 当机器账号 + 管理员登录（放进 `prod.env`，知悉范围最小）；其他人各建一个 `admin` 账号。运维台「下载日志」不走 OpenObserve 登录，仍是飞书 OAuth + `ADMIN_USERS`。

故障模式：

- **OpenObserve 挂/升级中**：Vector 落盘缓冲（256 MB），应用无感；恢复后补传（`ZO_INGEST_ALLOWED_UPTO=72` 小时内的都收）。
- **Vector 挂**：文件照写，重启后从 checkpoint 续传；注意本地文件只留 14 天，别让 Vector 停太久。
- **两者都挂**：业务不受影响，只是检索与「下载日志」不可用（路由返回 503/502 并说明原因）。

排查：

| 现象 | 处理 |
|---|---|
| `logs-up.sh` 报 `Missing data/prod/bin/…` | 二进制未放到 `data/prod/dist/`（§4.2–4.3） |
| `openobserve health check failed` | `journalctl -u meeting-logs@openobserve`：多为密码不符合复杂度、端口 5080 被占、`data/prod/openobserve` 权限 |
| `vector health check failed` | `journalctl -u meeting-logs@vector`；`data/prod/bin/vector validate --config-dir <含渲染后 vector.toml 的目录>` |
| 平台停了一段时间后恢复，旧日志没进来 | 超过 `ZO_INGEST_ALLOWED_UPTO=72` 小时的事件被 OpenObserve 拒收（已实测）；本地文件仍在 `data/prod/logs/*.log.N`，需要时手工 grep |
| 下载日志包与页面查询结果不一致 | 下载走 `_search?use_cache=false` 绕过 OpenObserve 结果缓存；页面上同一查询可能命中缓存，点「Refresh Cache & Run Query」 |
| 事件只有 `message` 没有 `level` 等字段 | 该行不是 JSON（sherpa-onnx / 解释器输出），属预期；JSON 行从应用发布后才出现 |
| `/logs/` 页面资源 404 | 子路径模式与该版本 OpenObserve 不匹配：把 nginx 改为 `location /logs/ { proxy_pass http://127.0.0.1:5080/; }`（剥前缀）并把 `logs-run.sh` 的 `ZO_BASE_URI` 去掉，二者成对切换；仍不行则退路为独立 server 块或 `ssh -L 5080:127.0.0.1:5080` |
| 下载日志报 503 | `OPENOBSERVE_ROOT_EMAIL/PASSWORD` 未配置，重启 admin-site 后重试 |

## 6. 查询

页面操作（选流、时间范围、点字段筛、详情、分享、导出）见 [OpenObserve 使用手册](OPENOBSERVE_GUIDE.md)；下面只是查询语句。OpenObserve Logs 页选流 `app_logs`（SQL 模式）：

```sql
-- 某会话全链路时间线
SELECT _timestamp, service, level, message FROM app_logs
WHERE session_id = 's-4d547f8809224d86b850590ac50ed9ac' ORDER BY _timestamp

-- 全文兜底（迁移前的文本行、RAW 行）
SELECT * FROM app_logs WHERE str_match(message, 's-4d547f8809224d86b850590ac50ed9ac')

-- 近 24 小时各服务 warning/error 计数
SELECT service, level, count(*) AS n FROM app_logs
WHERE level IN ('warning', 'error') GROUP BY service, level

-- 某次部署后的事件
SELECT * FROM app_logs WHERE commit = '508e1c3' ORDER BY _timestamp DESC LIMIT 100
```

注意：OpenObserve 要求 SQL 字段名不以 `@` 开头，时间一律用内置 `_timestamp`（微秒）。

### 6.1 会话日志包（运维台「下载日志」）

`GET admin/api/sessions/<id>/logs.zip`（飞书 OAuth + `ADMIN_USERS` 鉴权；`?window=1` 扩大范围）。内容：

| 文件 | 说明 |
|---|---|
| `README.txt` / `meta.json` | 会话信息、时间窗（建会前 10 分钟 ～ 结束后 1 小时）、所用 SQL、各服务行数、`version@commit`、截断标记 |
| `advisor.log` `stt-server.log` `llm-gateway.log` `bot.log` `auth.log` `admin-site.log` | 该会话在各服务的日志，人类可读，服务器本地时间 |
| `all.jsonl` | 上述事件合并、按时间升序的原始记录 |
| `context-window.log` | 时间窗内**不带**该会话 id 的 warning/error 行（`?window=1` 为全部行） |
| `transcript.json` / `timings.json` | 复用 advisor 运维 API（§9.6/§9.7）；不可用时在 `meta.unavailable` 标注 |

上限 5 万条 / 32 MB，超出截断并在 README 与 meta 标注。

## 7. 平台行为备忘（本机预演实测，Vector 0.63 / OpenObserve v1.2.0）

- Vector **不再展开 `${ENV}`**：配置由 `logs-run.sh` 用 `@占位符@` 渲染。
- OpenObserve `_json` 端点只接受**一个 JSON 数组**，拒绝 NDJSON（`trailing characters`）：Vector sink 用 `framing.method = "character_delimited"` + `,` 把批次拼成 `[{...},{...}]`。
- 设置 `ZO_BASE_URI=/logs` 后，`/healthz` 与 `/api/...` **也在前缀之下**（`/logs/healthz`、`/logs/api/...`）；Vector、admin-site、`logs-up.sh` 健康检查都用带前缀的 URL（`OPENOBSERVE_URL`）。不设前缀（`OPENOBSERVE_BASE_URI=` 空值）时全部回到根路径。
- `_search` 响应的 `total` 等于本页条数，不是总匹配数：翻页以「短页」为结束。
- `_search` 默认命中**结果缓存**（`result_cache_ratio=100`），同一 SQL 会返回旧页；下载日志包必须带 `?use_cache=false`。
- `ZO_INGEST_ALLOWED_UPTO=72` 生效：80 小时前的事件被拒收。
- logrotate `copytruncate` 在 Linux（inotify）下 6/6 次**不丢不重**；`fingerprint.strategy = "device_and_inode"` 会丢行，保持默认 `checksum`。macOS 上 Vector 的文件监听本身不稳定，所以 macOS 不作为平台验证环境。
- OpenObserve glibc 构建要求 glibc ≥ 2.39 → 一律用 musl 构建。
- 资源实测：OpenObserve RSS ≈ 160 MB，Vector ≈ 50 MB（空闲）。

## 8. 本地验证

| 层次 | 怎么跑 | 覆盖 |
|---|---|---|
| 单测（无需二进制） | 常规全量测试中的 `integrations/test_log_platform.py`、`shared/tests/test_jsonlog.py`、admin-site `test_logbundle.py`/`test_logs_route.py` | 脚本渲染、占位符一致性、查询与打包逻辑 |
| Linux 预演（Mac 可跑） | `scripts/logs-rehearsal.sh data/prod/dist-linux-arm64`（Apple Silicon；需本机有 Docker 与 `eclipse-temurin:17-jre-jammy` 镜像） | 真 `logs-run.sh` + 真 Vector + 真 OpenObserve：渲染、`vector validate`、`vector test`、入库、RAW 行、年龄限制、SQL、NDJSON 拒收 |
| Linux 集成测试 | `python -m unittest discover -s integrations -p test_log_platform_live.py`（需 Linux + 两个二进制在 PATH） | 同上 + copytruncate 恰好一次 + admin-site 日志包对接真实搜索 API + 缓存绕过 |

预演用 `data/prod/dist-linux-arm64/` 里的 linux-arm64 musl 构建（`openobserve-v1.2.0-linux-arm64-musl.tar.gz`、`vector-0.63.0-aarch64-unknown-linux-musl.tar.gz`），与 prod 的 amd64 构建同版本。

仍需在 prod 首次安装时确认（本机无法模拟）：systemd 单元与 `systemctl enable`、logrotate 的每日定时、`prod-up.sh` 生成 nginx 配置后的 `/logs/` 访问与 WebSocket、真实服务的日志量。

## 9. 本地开发

本地栈（`scripts/local-up.sh`）同样输出 JSON 行到 `data/local/logs/`，不部署日志平台。快速阅读：

```bash
tail -f data/local/logs/advisor.log | jq -r '"\(.["@timestamp"]) \(.level) \(.message)"'
grep '"session_id":"s-…"' data/local/logs/*.log
```

运维台本地「日志」页同样渲染 JSON 行。
