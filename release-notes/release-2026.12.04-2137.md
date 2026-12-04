# release-2026.12.04-2137

- 仓库 tag：`release-2026.12.04-2137`
- 时间：2026-12-04T21:37:54+08:00
- Commit：`17e5662`
- 上一仓库 tag：`release-2026.12.04-2023`

## 组件版本

| 模块 | 版本 | 本次是否变更 |
|---|---|---|
| admin-site | 0.1.4 | 否 |
| advisor | 0.1.11 | 是（0.1.10 → 0.1.11） |
| auth | 0.1.5 | 否 |
| bot | 0.1.6 | 否 |
| gui | 0.1.7 | 是（0.1.6 → 0.1.7） |
| harness | 0.1.0 | 否 |
| llm-gateway | 0.1.5 | 否 |
| prompt-studio | 0.1.8 | 否 |
| recorder | 0.1.1 | 否 |
| shared（meeting-shared） | 0.1.0 | 否 |
| stt-server | 0.1.2 | 否 |

## 变更

本 tag 覆盖 `release-2026.12.04-2023..HEAD` 的改动（3 个提交）。

### 修复

- advisor：公开聚合统计计入历史音频，修正统计口径。
- gui：使用操作系统信任库校验更新包的 HTTPS 证书。

### 其他

- gui：版本升至 0.1.7，并将 `min_supported` 强制设为 0.1.7（低于该版本将被 advisor 拒绝并引导升级）。
- gui：同步更新 macOS `build.sh` / Windows `build.ps1` 构建脚本。
- docs：更新 `CONTRACT_ADVISOR_API`、`PUBLIC_STATS`；TODO 更新。

## 升级与迁移

- **GUI 最低支持版本提升到 0.1.7**：advisor 版本门（`--gui-policy`）会拒绝低于 0.1.7 的客户端，需同步升级客户端。
- 无数据库 schema 变更（advisor 仍为 v14）。
- 无配置变更。

## 部署与回滚

- 本 tag 只完成打标，不包含生产部署。
- 部署前需在 server 确认 CI 绿，再按 `docs/DEPLOYMENT.md` §7.2 手动执行。
- 回滚点：上一仓库 tag `release-2026.12.04-2023`。

## 本地验证

- 测试命令：见 `.agents/skills/release-tag/SKILL.md` 第 5 步（各模块 `ruff` + `pyright` + `unittest`，以及 `integrations` 集成测试；`shared` 与 `prompt-studio` 纳入同批检查）。
- 结果：见本次打标交接摘要，以实际执行结果为准。
- CI 未作为打 tag 门槛；部署前需在 server 确认 CI 绿。
