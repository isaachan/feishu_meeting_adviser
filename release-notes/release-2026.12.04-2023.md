# release-2026.12.04-2023

- 仓库 tag：`release-2026.12.04-2023`
- 时间：2026-12-04T20:23:09+08:00
- Commit：`76ff332`
- 上一仓库 tag：`release-2026.12.03-1644`

## 组件版本

| 模块 | 版本 | 本次是否变更 |
|---|---|---|
| admin-site | 0.1.4 | 否（仅文档注释路径更新） |
| advisor | 0.1.10 | 是（0.1.8 → 0.1.10） |
| auth | 0.1.5 | 否（仅测试文档注释更新） |
| bot | 0.1.6 | 否（仅 README 更新） |
| gui | 0.1.6 | 是（0.1.5 → 0.1.6） |
| harness | 0.1.0 | 否 |
| llm-gateway | 0.1.5 | 否（仅文档注释路径更新） |
| prompt-studio | 0.1.8 | 否（仅文档注释路径更新） |
| recorder | 0.1.1 | 否 |
| shared（meeting-shared） | 0.1.0 | 否（仅文档注释路径更新） |
| stt-server | 0.1.2 | 否（仅 README 更新） |

> `official-site` 静态官网有功能更新（无 pyproject，不计入版本矩阵）。

## 变更

本 tag 覆盖 `release-2026.12.03-1644..HEAD` 的改动（41 个提交）。

### 新功能

- gui 自动更新：拉取更新清单并下载产物、严格版本解析与比较、更新决策状态机与 worker、平台安装器与清理、推荐/强制/下载对话框、托盘菜单更新入口、登录与会话路径处理 `426 upgrade_required`、主窗口接入与更新后 handoff、手动检查更新。
- advisor：新增 `--gui-policy` 门控 `/gui` 端点（API v2.15，426 body 携带升级信息）；发布 `official-site` 聚合统计。
- gui：登录方式由扫码改为浏览器链接。
- official-site：官网更新（聚合统计展示等）。

### 修复

- gui：强制更新的下载页保持可达；手动检查更新后正确报告「已是最新」；遵循系统代理；启动时不再复活 legacy 配置；版本改为从 `pyproject.toml` 派生。
- ci：仅上传 release 文件（不传嵌套产物目录）；版本 bump 时发布 Windows/macOS 包到 GitHub Releases；发布 `latest.json` 清单；发布时校验 `min_supported` 策略。
- scripts：向 advisor 传递 GUI 版本策略。

### 重构 / 测试 / 文档

- docs：目录重组为 `docs/contracts/` 与 `docs/plans/`；移除各模块扫码登录引用（改为链接登录）；补充 GUI 自动更新设计/签名/升级、部署环境与只读规则、advisor `--gui-policy` 文档。
- build(gui)：macOS bundle 使用稳定签名身份。
- 移除未使用的 runtime version 属性。
- integration：新增 GUI 版本门端到端测试。

## 升级与迁移

- **GUI 版本门**：advisor 需以 `--gui-policy` 启用；`min_supported = 0.1.6`，低于该版本的 gui 客户端会被拒绝（426）并引导升级。部署脚本已传递该参数。
- **GUI 自动更新**：依赖 GitHub Releases 的 `latest.json` 清单与已签名产物；macOS 需稳定签名身份。
- **文档目录重组**：`docs/` 下部分文档迁移到 `docs/contracts/`、`docs/plans/`，外部引用需同步更新。
- 无数据库 schema 变更（advisor 仍为 v14）。

## 部署与回滚

- 本 tag 只完成打标，不包含生产部署。
- 部署前需在 server 确认 CI 绿，再按 `docs/DEPLOYMENT.md` §7.2 手动执行（含 advisor `--gui-policy` 与官网更新）。
- 回滚点：上一仓库 tag `release-2026.12.03-1644`。

## 本地验证

- 测试命令：见 `.agents/skills/release-tag/SKILL.md` 第 5 步（各模块 `ruff` + `pyright` + `unittest`，以及 `integrations` 集成测试；`shared` 与 `prompt-studio` 纳入同批检查）。
- 结果：见本次打标交接摘要，以实际执行结果为准。
- CI 未作为打 tag 门槛；部署前需在 server 确认 CI 绿。
