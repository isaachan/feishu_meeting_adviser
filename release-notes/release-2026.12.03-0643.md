# release-2026.12.03-0643

- 仓库 tag：`release-2026.12.03-0643`
- 时间：2026-12-03T06:44:53+08:00
- Commit：`5335f43`
- 上一仓库 tag：`release-2026.12.02-0923`

## 组件版本

| 模块 | 版本 | 本次是否变更 |
|---|---|---|
| admin-site | 0.1.4 | 是（0.1.3 → 0.1.4） |
| advisor | 0.1.7 | 是（0.1.6 → 0.1.7） |
| auth | 0.1.5 | 是（0.1.4 → 0.1.5） |
| bot | 0.1.5 | 是（0.1.4 → 0.1.5） |
| gui | 0.1.3 | 是（0.1.2 → 0.1.3） |
| harness | 0.1.0 | 否 |
| llm-gateway | 0.1.5 | 是（0.1.4 → 0.1.5） |
| prompt-studio | 0.1.7 | 是（0.1.6 → 0.1.7） |
| recorder | 0.1.1 | 是（0.1.0 → 0.1.1） |
| shared（meeting-shared） | 0.1.0 | 新增模块 |
| stt-server | 0.1.2 | 是（0.1.1 → 0.1.2） |

## 变更

本 tag 覆盖 `release-2026.12.02-0923..HEAD` 的改动（32 个提交）。

### 新功能

- 新增 `shared`（包名 `meeting-shared`）共享内核，先纳入 `jsonlog`；六个服务改用 `meeting-shared`，移除各自本地 `jsonlog` 拷贝。
- gui：监视器收缩为仅包住状态圆圈的小窗；托盘设置改为独立窗口；设置入口统一收进托盘菜单。
- prompt-studio：会议描述改为多行文本框。

### 修复

- advisor：幂等请求按 key 串行化，消除并发双执行；outbox 回调改为单事务原子确认，消除 check-then-act 竞态；补齐 store 未加锁读路径，supervisor grant 收进 UoW。
- advisor：STT 关机握手改由 reader 独占接收并等待尾句；ingest 先完成 STT 收尾再标记源 drained；STT 收尾失败时不推进持久游标。
- gui：麦克风状态未确认时不再误判为连接中断。
- recorder：静音去抖只按读数判断，避免来源切换重置确认。
- advisor：对齐 http handler 覆写签名并为 pyright 指定 venv。

### 重构 / 测试 / 文档

- advisor：读写/ingest/control/idempotency 的 SQL 下沉到 Repository，门面零内联 SQL；抽离 `IdentityStore`；schema 迁移改为表驱动，期望表集合从 DDL 推导；supervisor loop 拆为 phase steps；backend 生命周期显式化并释放失败租约；抽离有界循环日程展开。
- llm-gateway：拆出 OpenCode runtime 组件（runtime/seed/transport/measure）。
- test：新增 advisor v3→v14 全量 schema 迁移矩阵；jsonlog/log context 测试。
- ci：集成任务先安装共享内核再装各模块。
- docs：记录共享内核边界与安装方式、STT 停机握手修复；新增 `review-by-uncle-bob` skill。
- gui/assets：调整应用图标在切换器中的留白与显示比例。

## 升级与迁移

- **新增 `meeting-shared` 依赖**：部署时需先安装 `shared`（`pip install -e shared`）再安装各服务；CI 已调整为先进共享内核。缺少时六服务启动会 ImportError。
- advisor 数据库 schema 仍为 v14（迁移实现改为表驱动，无版本号变化）；升级前仍建议备份 DB。
- 其余无配置/schema 变更。

## 部署与回滚

- 本 tag 只完成打标，不包含生产部署。
- 部署前需在 server 确认 CI 绿，再按 `docs/DEPLOYMENT.md` §7.2 手动执行（注意先安装 `shared`）。
- 回滚点：上一仓库 tag `release-2026.12.02-0923`。

## 本地验证

- 测试命令：见 `.agents/skills/release-tag/SKILL.md` 第 5 步（各模块 `ruff` + `pyright` + `unittest`，以及 `integrations` 集成测试；`shared` 与 `prompt-studio` 纳入同批检查）。
- 结果：见本次打标交接摘要，以实际执行结果为准。
- CI 未作为打 tag 门槛；部署前需在 server 确认 CI 绿。
