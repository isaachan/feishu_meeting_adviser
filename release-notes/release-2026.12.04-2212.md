# release-2026.12.04-2212

- 仓库 tag：`release-2026.12.04-2212`
- 时间：2026-12-04T22:12:45+08:00
- Commit：`09dae65`
- 上一仓库 tag：`release-2026.12.04-2137`

## 组件版本

| 模块 | 版本 | 本次是否变更 |
|---|---|---|
| admin-site | 0.1.4 | 否 |
| advisor | 0.1.12 | 是（0.1.11 → 0.1.12） |
| auth | 0.1.5 | 否 |
| bot | 0.1.6 | 否 |
| gui | 0.1.7 | 否 |
| harness | 0.1.0 | 否 |
| llm-gateway | 0.1.5 | 否 |
| prompt-studio | 0.1.8 | 否 |
| recorder | 0.1.1 | 否 |
| shared（meeting-shared） | 0.1.0 | 否 |
| stt-server | 0.1.2 | 否 |

## 变更

本 tag 覆盖 `release-2026.12.04-2137..HEAD` 的改动（1 个提交）。

### 修复

- advisor：公开聚合统计纳入 supervisor 会议，修正统计口径。

### 文档

- 更新 `CONTRACT_ADVISOR_API`、`PUBLIC_STATS`；TODO 更新。

## 升级与迁移

- 无数据库 schema 变更（advisor 仍为 v14）。
- 无配置变更。

## 部署与回滚

- 本 tag 只完成打标，不包含生产部署。
- 部署前需在 server 确认 CI 绿，再按 `docs/DEPLOYMENT.md` §7.2 手动执行。
- 回滚点：上一仓库 tag `release-2026.12.04-2137`。

## 本地验证

- 测试命令：见 `.agents/skills/release-tag/SKILL.md` 第 5 步（各模块 `ruff` + `pyright` + `unittest`，以及 `integrations` 集成测试；`shared` 与 `prompt-studio` 纳入同批检查）。
- 结果：见本次打标交接摘要，以实际执行结果为准。
- CI 未作为打 tag 门槛；部署前需在 server 确认 CI 绿。
