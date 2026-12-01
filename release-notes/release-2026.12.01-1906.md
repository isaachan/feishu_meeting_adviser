# release-2026.12.01-1906

- 仓库 tag：`release-2026.12.01-1906`
- 时间：2026-12-01T19:07:08+08:00
- Commit：`bdde635`
- 上一仓库 tag：`release-2026.12.01-1615`

## 组件版本

| 模块 | 版本 | 本次是否变更 |
|---|---|---|
| admin-site | 0.1.3 | 否 |
| advisor | 0.1.6 | 否 |
| auth | 0.1.4 | 否 |
| bot | 0.1.4 | 是（0.1.3 → 0.1.4） |
| gui | 0.1.1 | 否 |
| harness | 0.1.0 | 否 |
| llm-gateway | 0.1.3 | 否 |
| prompt-studio | 0.1.5 | 是（0.1.4 → 0.1.5） |
| recorder | 0.1.0 | 否 |
| stt-server | 0.1.1 | 否 |

## 变更

本 tag 覆盖 `release-2026.12.01-1615..HEAD` 的改动（6 个提交）。

### 新功能

- bot：状态通知改为纯文本发送（reply 侧状态与信息改为纯文本，交互场景仍用卡片）；新增纯文本消息发送 seam。
- prompt-studio：结果面板实时展示运行进度，并在新一轮开始时清空旧结果。

### 修复

- bot：状态更新一律用纯文本，避免不必要的卡片消息。

### 重构 / 测试 / 文档

- docs：新增 `OPENOBSERVE_GUIDE.md`（按 v1.2.0 实际界面核对：三种查询写法、时间范围、详情、分享导出、会参谋常用 SQL）；同步 `ARCHITECTURE`、`BOT_DIALOGUE`、`DEPLOYMENT`、`LOGGING`、`REQUIREMENTS` 与 README。
- integrations：适配纯文本状态通知（`test_bed` / `test_bot_dialogue` / `test_m2_s3`）。
- bot / prompt-studio：补充对应单测。

## 升级与迁移

- 无数据库 schema 变更（advisor 仍为 v14）。
- bot 状态通知外观变更（纯文本），无配置变更。

## 部署与回滚

- 本 tag 只完成打标，不包含生产部署。
- 部署前需在 server 确认 CI 绿，再按 `docs/DEPLOYMENT.md` §7.2 手动执行。
- 回滚点：上一仓库 tag `release-2026.12.01-1615`。

## 本地验证

- 测试命令：见 `.agents/skills/release-tag/SKILL.md` 第 5 步（各模块 `ruff` + `pyright` + `unittest`，以及 `integrations` 集成测试；`prompt-studio` 纳入同批检查）。
- 结果：见本次打标交接摘要，以实际执行结果为准。
- CI 未作为打 tag 门槛；部署前需在 server 确认 CI 绿。
