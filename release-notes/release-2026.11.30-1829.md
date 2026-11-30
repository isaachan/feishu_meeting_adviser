# release-2026.11.30-1829

- 仓库 tag：`release-2026.11.30-1829`
- 时间：2026-11-30T18:34:34+08:00
- Commit：`826c10c`
- 上一仓库 tag：`release-2026.11.30-1456`

## 组件版本

| 模块 | 版本 | 本次是否变更 |
|---|---|---|
| admin-site | 0.1.2 | 否 |
| advisor | 0.1.4 | 是（0.1.3 → 0.1.4） |
| auth | 0.1.3 | 否 |
| bot | 0.1.2 | 是（0.1.1 → 0.1.2） |
| gui | 0.1.1 | 否 |
| harness | 0.1.0 | 否 |
| llm-gateway | 0.1.2 | 否 |
| prompt-studio | 0.1.2 | 否 |
| recorder | 0.1.0 | 否 |
| stt-server | 0.1.0 | 否 |

## 变更

本 tag 覆盖 `release-2026.11.30-1456..HEAD` 的改动（7 个提交）。

### 新功能

- advisor：持久化 bot 操作与生命周期通知，新增 `bot_operations` / `bot_notifications` 表（schema v12 → v14）。
- bot：新增范围化 LLM 对话（scoped LLM dialogue）与交互式会议控制。

### 修复

- prod/scripts：nginx 变量在生成的配置中保持字面量（`prod-up.sh` heredoc 转义修复）。

### 重构 / 测试 / 文档

- bot：新增一次性 LLM 配置探针；验证对话恢复并记录独立模型配置。
- docs：明确 prod server 只读操作约束。
- integrations：适配新增控制面与生命周期通知。

### 其他

- 少量 nginx/部署脚本调整。

## 升级与迁移

- **advisor 数据库 schema v12 → v14**（启动时自动迁移）：
  - v12 → v13：新增 `bot_operations`、`bot_notifications` 表。
  - v13 → v14：将 legacy `subscription_notice` 类型的 outbox 行迁移到 `bot_notifications`，并将原 outbox 行置为 `cancelled`。
  - 升级前请备份 advisor 数据库。
- bot 需要配置独立 LLM 模型（见 bot README / 文档）。
- nginx 配置需按新 `prod-up.sh` 重新生成。

## 部署与回滚

- 本 tag 只完成打标，不包含生产部署。
- 部署前需在 server 确认 CI 绿，再按 `docs/DEPLOYMENT.md` §7.2 手动执行。
- 回滚点：上一仓库 tag `release-2026.11.30-1456`。注意 schema 迁移不回滚，回滚代码前需评估 DB 兼容性。

## 本地验证

- 测试命令：见 `.agents/skills/release-tag/SKILL.md` 第 5 步（各模块 `ruff` + `pyright` + `unittest`，以及 `integrations` 集成测试；`prompt-studio` 纳入同批检查）。
- 结果：见本次打标交接摘要，以实际执行结果为准。
- CI 未作为打 tag 门槛；部署前需在 server 确认 CI 绿。
