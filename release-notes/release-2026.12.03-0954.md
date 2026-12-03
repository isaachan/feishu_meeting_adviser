# release-2026.12.03-0954

- 仓库 tag：`release-2026.12.03-0954`
- 时间：2026-12-03T09:54:45+08:00
- Commit：`d682195`
- 上一仓库 tag：`release-2026.12.03-0643`

## 组件版本

| 模块 | 版本 | 本次是否变更 |
|---|---|---|
| admin-site | 0.1.4 | 否 |
| advisor | 0.1.7 | 否 |
| auth | 0.1.5 | 否 |
| bot | 0.1.5 | 否 |
| gui | 0.1.4 | 是（0.1.3 → 0.1.4） |
| harness | 0.1.0 | 否 |
| llm-gateway | 0.1.5 | 否 |
| prompt-studio | 0.1.7 | 否 |
| recorder | 0.1.1 | 否 |
| shared（meeting-shared） | 0.1.0 | 否 |
| stt-server | 0.1.2 | 否 |

## 变更

本 tag 覆盖 `release-2026.12.03-0643..HEAD` 的改动（4 个提交）。

### 新功能

- gui：新增本地诊断日志与崩溃钩子；启动即写本地日志，记录关键生命周期与异常；日志按平台写入本地日志目录并保留 7 天。

### 修复

- prompt-studio：部署脚本（`scripts/prompt-studio-up.sh`）一并安装 `meeting-shared`，避免启动时 ImportError。

### 重构 / 测试 / 文档

- gui：新增 `test_logging_setup`，更新 `test_platforms`；同步 `DESIGN.md`、`README.md`。
- docs：更新 `LOGGING.md`（本地日志目录与 7 天保留策略）与 `PROMPT_STUDIO_MANUAL.md`。

## 升级与迁移

- 无数据库 schema 变更（advisor 仍为 v14）。
- gui 会新增本地日志文件（默认保留 7 天），无配置变更。
- prompt-studio 部署脚本变更，重新执行 `scripts/prompt-studio-up.sh` 即会安装 `meeting-shared`。

## 部署与回滚

- 本 tag 只完成打标，不包含生产部署。
- 部署前需在 server 确认 CI 绿，再按 `docs/DEPLOYMENT.md` §7.2 手动执行。
- 回滚点：上一仓库 tag `release-2026.12.03-0643`。

## 本地验证

- 测试命令：见 `.agents/skills/release-tag/SKILL.md` 第 5 步（各模块 `ruff` + `pyright` + `unittest`，以及 `integrations` 集成测试；`shared` 与 `prompt-studio` 纳入同批检查）。
- 结果：见本次打标交接摘要，以实际执行结果为准。
- CI 未作为打 tag 门槛；部署前需在 server 确认 CI 绿。
