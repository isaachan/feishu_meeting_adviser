# release-2026.12.01-0941

- 仓库 tag：`release-2026.12.01-0941`
- 时间：2026-12-01T09:41:36+08:00
- Commit：`508e1c3`
- 上一仓库 tag：`release-2026.11.30-1829`

## 组件版本

| 模块 | 版本 | 本次是否变更 |
|---|---|---|
| admin-site | 0.1.2 | 否 |
| advisor | 0.1.4 | 否 |
| auth | 0.1.3 | 否 |
| bot | 0.1.2 | 否 |
| gui | 0.1.1 | 否 |
| harness | 0.1.0 | 否 |
| llm-gateway | 0.1.2 | 否 |
| prompt-studio | 0.1.3 | 是（0.1.2 → 0.1.3） |
| recorder | 0.1.0 | 否 |
| stt-server | 0.1.0 | 否 |

## 变更

本 tag 覆盖 `release-2026.11.30-1829..HEAD` 的改动（3 个提交）。

### 修复

- prompt-studio：等待期间消费 ingest ack，避免 WebSocket keepalive 1011 超时。
- prompt-studio：原子返回 opening 快照，并兜底停止 runner。

### 重构 / 测试 / 文档

- prompt-studio：补充 ingest/replay/web 测试。
- docs：记录 prompt-studio keepalive 1011 修复结论。

## 升级与迁移

- 无数据库 schema 变更。
- prompt-studio 仅内部行为修复，无配置变更。

## 部署与回滚

- 本 tag 只完成打标，不包含生产部署。
- 部署前需在 server 确认 CI 绿，再按 `docs/DEPLOYMENT.md` §7.2 手动执行。
- 回滚点：上一仓库 tag `release-2026.11.30-1829`。

## 本地验证

- 测试命令：见 `.agents/skills/release-tag/SKILL.md` 第 5 步（各模块 `ruff` + `pyright` + `unittest`，以及 `integrations` 集成测试；`prompt-studio` 纳入同批检查）。
- 结果：见本次打标交接摘要，以实际执行结果为准。
- CI 未作为打 tag 门槛；部署前需在 server 确认 CI 绿。
