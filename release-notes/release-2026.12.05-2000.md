# release-2026.12.05-2000

- 仓库 tag：`release-2026.12.05-2000`
- 时间：2026-12-05T20:00:18+08:00
- Commit：`b1bffbf`
- 上一仓库 tag：`release-2026.12.05-1909`

## 组件版本

| 模块 | 版本 | 本次是否变更 |
|---|---|---|
| admin-site | 0.1.4 | 否 |
| advisor | 0.1.13 | 否 |
| auth | 0.1.5 | 否 |
| bot | 0.1.6 | 否 |
| harness | 0.1.0 | 否 |
| llm-gateway | 0.1.5 | 否 |
| prompt-studio | 0.1.8 | 否 |
| shared（meeting-shared） | 0.1.0 | 否 |
| stt-server | 0.1.2 | 否 |

> 本次仅 `official-site` 与 `scripts`、文档变更，无 Python 模块版本变更。

## 变更

本 tag 覆盖 `release-2026.12.05-1909..HEAD` 的改动（1 个提交）。

### 新功能

- official-site：链接最新客户端 release。官网下载区指向最新客户端发布页，`scripts/fetch_download_stats.py` 与 `scripts/official-site-up.sh` 同步拉取/刷新最新 release 信息。

### 文档

- 更新 `docs/plans/DOWNLOAD_STATS.md`、`docs/DEPLOYMENT.md`、`official-site/README.md`；TODO 更新。

## 升级与迁移

- 无数据库 schema 变更（advisor 仍为 v15）。
- 无配置变更。
- 官网下载统计脚本行为更新；部署时按 `docs/DEPLOYMENT.md` 刷新官网数据。

## 部署与回滚

- 本 tag 只完成打标，不包含生产部署。
- 部署前需在 server 确认 CI 绿，再按 `docs/DEPLOYMENT.md` §7.2 手动执行（含官网更新）。
- 回滚点：上一仓库 tag `release-2026.12.05-1909`。

## 本地验证

- 测试命令：见 `.agents/skills/release-tag/SKILL.md` 第 5 步（各模块 `ruff` + `pyright` + `unittest`，以及 `integrations` 集成测试与 `scripts` 单测；`gui`、`recorder` 已移出本仓）。
- 结果：见本次打标交接摘要，以实际执行结果为准。
- CI 未作为打 tag 门槛；部署前需在 server 确认 CI 绿。
