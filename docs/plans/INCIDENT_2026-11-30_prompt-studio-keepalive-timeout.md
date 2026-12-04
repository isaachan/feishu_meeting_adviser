# 事故诊断 · prompt-studio 页面报 1011 keepalive ping timeout

- **日期**：2026-11-30
- **环境**：prod（`prompt-studio.service`，`deployed-commit` = `f3e1ab6b7b0c7610ce346ac7b2f5b3aec3543451`，websockets 17.4）
- **症状**：访问 prompt-studio 页面显示
  `ConnectionClosedError: sent 1011 (internal error) keepalive ping timeout; no close frame received`。
  部署后过一段时间出现，长回放时稳定复现（当天已多次）。
- **状态**：已修复（方案 1）。诊断阶段未修改任何代码、配置或运行状态；修复另起提交 `597631e`。

## 1. 结论（根因）

prompt-studio 的 ingest 客户端在回放期间**从不消费服务端发来的 `ack` 消息**，导致 websockets 同步客户端的接收缓冲区被填满，流控把接收线程暂停；接收线程停摆后 keepalive 的 pong 不再被处理，`ping_timeout` 到期后用 1011 主动断开，异常最终显示在页面上。

关键链路：

1. `prompt-studio/src/prompt_studio/ingest.py:37` 使用 `websockets.sync.client.connect(...)`，只传了 `open_timeout/close_timeout/max_size/proxy/legacy`，**没有传 `max_queue`**，因此采用库默认接收高水位 `max_queue=16`（低水位 4）、`ping_interval=20`、`ping_timeout=20`。
2. advisor 每收到一帧就会回一条 `ack`：`advisor/src/advisor/ingest.py:376-379`（`ack_interval_s=1.0`，paced 回放每帧间隔大于 1s，所以几乎每帧一条 ack）。
3. replay 在发送完各轮之后进入 `_wait_captions`（`prompt-studio/src/prompt_studio/replay.py:256`），它只轮询 advisor 的 sqlite 读字幕是否落库，**期间没有调用 `ws.recv()`**；`IngestSession._recv`（`ingest.py:92`）只在 `start()` 读 greeting 和 `end()` 等 `stopped` 时使用。
4. 服务端 `ack` 在客户端 `recv_messages` 队列中不断堆积。队列超过 16 条后，`recv_events` 线程在流控锁上被 pause，不再读 socket，pong 也无法被处理（`websockets/sync/connection.py` 的 `recv_flow_control`）。
5. `keepalive` 线程每 20s 发一次 ping 并等待 `ping_timeout=20s`；由于接收线程已 pause，pong 超时，客户端以 `1011 internal error / keepalive ping timeout` 关闭。
6. 该异常冒泡到 `Runner._worker`（`prompt-studio/src/prompt_studio/web.py:99`），写入 `_error`，轮询 `/api/run` 的页面即显示 `ConnectionClosedError: ...`。

### 为什么“过一段时间”才出现

这是阈值型触发，不是随机故障：需要回放累计超过约 16 条服务端消息（约 17 帧、50s 以上）才会触发流控 pause，随后再过约 20s 触发 ping 超时。短回放不会命中；paced 长回放（本项目常见 27 轮、约 78s）必然命中。

## 2. 时间线（18:57 重新部署后的三次长回放）

三次运行均为 27 条 caption、约 3s/轮的 paced 回放，且都在最后一条 caption 后约 7s 观察到 ingest 连接被关闭：

| run | advisor 启动 | 最后一条 caption | 连接关闭（advisor 观测） |
|---|---|---|---|
| `20261130-205345-008c46` | 20:53:45 | 20:55:03 | 20:55:10 |
| `20261130-211517-3e4503` | 21:15:17 | 21:16:36 | 21:16:43 |
| `20261130-212237-41f396` | 21:22:37 | 21:23:55 | 21:24:02 |

时间差与“累计 >16 条消息后 pause，再等 20s ping 超时”的模型吻合。

## 3. 证据

1. `data/prompt-studio/logs/prompt-studio.log`：共 7 次
   `keepalive ping failed` + `ConnectionClosedError: sent 1011 (internal error) keepalive ping timeout; no close frame received`，均在 websockets 的 `sync/connection.py::keepalive` 中抛出。
2. 上述三个 run 的 `advisor.log`：各 27 条 `caption stored`，随后出现 `connection closed` / `ingest connection lost`；服务端侧并无 `stream_end` 正常收尾。
3. 依赖版本实测：`.venv-prompt-studio` 中 websockets 为 **17.4**，`sync/client.py` 与 `sync/connection.py` 的 `max_queue` 默认值为 **16**（高水位 16、低水位 4），`ping_interval`/`ping_timeout` 默认 **20s/20s**。
4. 代码路径确认：`IngestSession` 除 `start()`/`end()` 外没有读取循环，`_wait_captions` 只读 DB 不读 WS。

## 4. 影响评估

- prompt-studio 的长回放（约超过 16 轮 / 50s）会稳定以 1011 结束，页面表现为该错误；短回放不受影响，因此容易被误判为“偶发”。
- advisor 侧表现为客户端异常断开（`ingest connection lost`），并非服务端崩溃；单次运行的数据与日志仍落盘，可事后读取。
- 该问题与回放时长/轮数相关，与部署本身无直接关系；部署后出现是因为执行了较长的 paced 回放。

## 5. 修复方向（本次未实施）

按风险从低到高：

1. **客户端在等待期间持续读消息**：在 `_wait_captions`/paced 等待循环里非阻塞消费 `ack`（或加独立读线程），保证 `recv_messages` 队列不越过高水位。这是针对根因的最小修复。
2. **调整连接参数**：`sync_client.connect(..., max_queue=None)`（关闭流控）或显著调大高水位，并显式设置 `ping_interval/ping_timeout`。能绕开 pause，但会把消息积压在内存。
3. **降低服务端 ack 频率**：调大 advisor 的 `ack_interval_s`/`ack_every_frames`，减少客户端未读消息量；只是缓解，不能消除根因。

建议优先方案 1，并补一条“长 paced 回放不触发 1011”的回归用例。

### 已实施

- `prompt-studio/src/prompt_studio/ingest.py`：新增 `IngestSession.poll()`，用非阻塞 `recv(timeout=0)` 排空已到达的服务端消息（如 `ack`）；连接已关闭时抛 `IngestError`。
- `prompt-studio/src/prompt_studio/replay.py`：`_wait_paced`、`_wait_captions`、`wait_settled` 每轮调用 `_pump_ingest()`，保证等待期间接收队列不越过高水位；连接丢失时转为明确的 `ReplayError`。
- 回归用例：`tests/test_ingest.py` 覆盖空队列非阻塞与 50 条 ack 积压排空；`tests/test_replay.py` 校验三个等待循环确实驱动 poll。全部 86 个测试（含 integration）通过。

## 6. 范围说明

本报告只覆盖上述 1011 keepalive 问题；同一时段观测到的 gateway/opencode `backend_unavailable`（所有 model job 在 `decision_wait` 失败）属于另一个独立问题，未纳入本报告。
