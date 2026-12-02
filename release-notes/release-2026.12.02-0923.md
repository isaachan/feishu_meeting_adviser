# release-2026.12.02-0923

- 仓库 tag：`release-2026.12.02-0923`
- 时间：2026-12-02T09:23:26+08:00
- Commit：`a19b472`
- 上一仓库 tag：`release-2026.12.01-1906`

## 组件版本

| 模块 | 版本 | 本次是否变更 |
|---|---|---|
| admin-site | 0.1.3 | 否 |
| advisor | 0.1.6 | 否 |
| auth | 0.1.4 | 否 |
| bot | 0.1.4 | 否 |
| gui | 0.1.2 | 是（0.1.1 → 0.1.2） |
| harness | 0.1.0 | 否 |
| llm-gateway | 0.1.4 | 是（0.1.3 → 0.1.4） |
| prompt-studio | 0.1.6 | 是（0.1.5 → 0.1.6） |
| recorder | 0.1.0 | 否 |
| stt-server | 0.1.1 | 否 |

## 变更

本 tag 覆盖 `release-2026.12.01-1906..HEAD` 的改动（5 个提交）。

### 新功能

- gui：macOS 应用打包圆角图标（由共享透明 PNG 派生多尺寸 .icns）并设置显示名「会参谋」。
- prompt-studio：记录中的每条发言标注对应 generation。
- assets：重绘透明圆角应用图标（SVG + PNG）。

### 修复

- llm-gateway：预置 OpenCode 外部产物种子，消除决策路径的公网依赖。
- llm-gateway：为 `_decide_once` 补返回类型注解，修复 pyright `reportReturnType` 报错。

### 重构 / 测试 / 文档

- llm-gateway：补充 `test_opencode` 覆盖。
- prompt-studio：补充 `test_results` 覆盖。
- docs：更新 `PROD_MODEL_SWITCH.md`。

## 升级与迁移

- 无数据库 schema 变更（advisor 仍为 v14）。
- 无配置变更；gui 需重新构建 macOS 产物以应用新图标与显示名。

## 部署与回滚

- 本 tag 只完成打标，不包含生产部署。
- 部署前需在 server 确认 CI 绿，再按 `docs/DEPLOYMENT.md` §7.2 手动执行。
- 回滚点：上一仓库 tag `release-2026.12.01-1906`。

## 本地验证

- 测试命令：见 `.agents/skills/release-tag/SKILL.md` 第 5 步（各模块 `ruff` + `pyright` + `unittest`，以及 `integrations` 集成测试；`prompt-studio` 纳入同批检查）。
- 结果：见本次打标交接摘要，以实际执行结果为准。
- CI 未作为打 tag 门槛；部署前需在 server 确认 CI 绿。
