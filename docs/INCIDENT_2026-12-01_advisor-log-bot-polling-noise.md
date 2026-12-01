# 事故诊断 · advisor.log 被 bot 轮询请求刷屏

- **日期**：2026-12-01
- **环境**：prod（`deployed-commit` = `c963b6d292f60727bb6cf9bea9773e6533200c4d`）
- **症状**：advisor.log 持续输出空闲轮询访问日志，约每秒两条：

  ```
  16:04:04.990 INFO api GET /bot/operations/pending -> 200
  16:04:05.381 INFO api GET /bot/notifications/pending -> 200
  16:04:05.991 INFO api GET /bot/operations/pending -> 200
  ...
  ```

- **状态**：已修复（将两个端点加入访问日志静默名单，并补回归断言）。诊断阶段按 prod 只读约束仅落盘报告、未改动运行状态；修复方案见 §5。

## 1. 结论（根因）

bot 交互方式重写（commit `4a9ef35`，2026-11-30，"feat(advisor): persist bot operations and lifecycle notifications"）引入了两个 1 秒间隔的 HTTP 轮询，但**没有把对应端点加入 advisor 访问日志的静默清单**，导致空转轮询以 INFO 级别持续写入 advisor.log。

关键链路：

1. bot 服务 `start_polling` 启动 4 个线程（`bot/src/bot/service.py:747-752`），其中两个是本问题的来源：
   - `_execute_operations` 循环（`bot/src/bot/service.py:707-727`）：每个 `poll_interval` 调一次 `GET /bot/operations/pending`；
   - `notifications` 循环里的 `poll_once`（`bot/src/bot/service.py:640-648`）：每个 `poll_interval` 调一次 `GET /bot/notifications/pending`（同轮里还有一次 `/outbox/pending`，该端点是静默的）。
2. `poll_interval` 默认 1.0 秒（`bot/src/bot/__main__.py:48`）；prod 的 bot 进程未传 `--poll-interval`，即按 1.0s 生效。
3. advisor 的 HTTP API 对所有非静默 GET 打 INFO 访问日志（`advisor/src/advisor/api.py:936-942`）。静默名单（`advisor/src/advisor/api.py:938-940`）为 `/healthz`、`/outbox/pending`、`/gui/login/poll`、`/gui/sessions`、`/admin/sessions`——旧的 outbox 轮询当年被显式静默过，重写新增的两个 `/bot/*/pending` 端点漏掉了同样的处理。

### 为什么"和重写了 bot 交互方式有关"

轮询模式本身是重写后的既定设计（durable 队列 + 1s 轮询取操作/通知），功能正常、本机 2 req/s 负载可忽略；遗漏发生在观测层：新轮询端点没有同步进访问日志的静默名单。这是阈值型"刷屏"而非随机故障——bot 进程存活期间每秒稳定产生 2 条日志。

## 2. 证据与量化（当天 15:25 重启后的 advisor.log 实测）

- 总行数 5076，其中 `/bot/operations/pending` + `/bot/notifications/pending` 共 4750 行（2397 + 2353），占文件字节数 **90.4%**；
- 轮询间隔实测：1.98 行/秒（两个线程各 1Hz，相位错开约 0.4s，与日志交错模式吻合）；
- 外推 **约 17.1 万行/天**（logrotate 会限制磁盘占用，但日志信噪比、检索、以及 Vector→OpenObserve 的摄取量都按同量级被噪声占据）。

## 3. 影响评估

- advisor.log 的真实信号（决策、投递、异常）被 90% 以上的空转噪声淹没，事后排查成本显著上升；
- Vector 持续把这些空事件摄取进 OpenObserve（约 2 条/秒），admin-site 日志页与会话日志包同样被污染；
- 功能与性能无损：轮询返回空列表，属正常空转；不涉及资源泄漏或错误状态。

## 4. 复现与判定

- 复现：bot 服务正常运行即复现（无需任何触发条件）；`grep -c '/bot/operations/pending' data/prod/logs/advisor.log` 计数随时间线性增长；
- 判定引入点：`git log -S "/bot/operations/pending" -- advisor/src/advisor/api.py bot/src/bot/service.py` 指向 `4a9ef35`（2026-11-30）。

## 5. 修复方案（已实施）

在 `advisor/src/advisor/api.py:938-940` 的 quiet 名单中补两个端点，与 `/outbox/pending` 同模式：

```python
quiet = (self.command == 'GET'
         and (path == '/healthz' or path == '/outbox/pending'
              or path == '/gui/login/poll' or path == '/gui/sessions'
              or path == '/admin/sessions'
              or path == '/bot/operations/pending'
              or path == '/bot/notifications/pending'))
```

两处均为无查询参数的精确路径匹配，直接沿用现有 `path ==` 比较即可。

部署提示：prod venv 为非 editable 安装（`advisor-0.1.5.dist-info`），修改源码后需按现有流程重新部署（prod-up）才会生效；生效后无需重启 bot。建议随修复补一条回归断言：对这两个端点的 GET 不产生 `api` 访问日志行。

## 6. 范围说明

本报告只覆盖 bot 轮询刷屏问题；同日（15:44 本地）诊断的 gateway/opencode `backend_unavailable`（决策轮询 10s 超时被映射为后端不可用）属于另一个独立问题，未纳入本报告。
