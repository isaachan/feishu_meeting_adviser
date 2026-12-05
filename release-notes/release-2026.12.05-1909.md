# release-2026.12.05-1909

- 仓库 tag：`release-2026.12.05-1909`
- 时间：2026-12-05T19:09:51+08:00
- Commit：`48649ea`
- 上一仓库 tag：`release-2026.12.04-2212`

## 组件版本

| 模块 | 版本 | 本次是否变更 |
|---|---|---|
| admin-site | 0.1.4 | 否 |
| advisor | 0.1.13 | 是（0.1.12 → 0.1.13） |
| auth | 0.1.5 | 否 |
| bot | 0.1.6 | 否 |
| harness | 0.1.0 | 否 |
| llm-gateway | 0.1.5 | 否 |
| prompt-studio | 0.1.8 | 否 |
| shared（meeting-shared） | 0.1.0 | 否 |
| stt-server | 0.1.2 | 否 |

> `gui`、`recorder`、`assets` 已迁出到独立仓 `isaachan/meetingadvisor-client`（client 版本从 0.1.0 起），本仓不再包含这两个模块。

## 变更

本 tag 覆盖 `release-2026.12.04-2212..HEAD` 的改动（10 个提交）。

### 新功能 / 修复

- advisor：幂等键绑定请求指纹。`ApiAdvisor.with_idempotency` 改为按 `digest([scope, request])` 校验，同一 `X-Idempotency-Key` 被不同请求复用时返回 409 `operation_conflict`；`idempotency` 表新增 `fingerprint` 列（schema v15，历史行 NULL 时兼容重放）。
- advisor：GUI 最低版本改为服务端配置 `--gui-min-supported`（环境变量 `GUI_MIN_SUPPORTED`，`X.Y.Z` 或留空），不再读取 `gui/pyproject.toml`；格式非法时启动 fail-fast；低于最低版本的客户端在 `/gui/*` 收到 426 `upgrade_required`。
- official-site：展示 GitHub 客户端下载量。新增 `scripts/fetch_download_stats.py` 拉取 GitHub Releases 下载统计，`scripts/official-site-up.sh` 定时刷新站点数据；`official-site` 页面渲染下载计数。

### 重构

- 将 `gui`、`recorder`、`assets` 迁到独立仓 `isaachan/meetingadvisor-client`（保留 git 历史）；删除本仓 GUI 构建/发布工作流；GUI 全栈 e2e 移到 client 仓。契约仍由本仓 `docs/contracts/` 权威维护，支持第三方 GUI。
- `scripts/local-up.sh`、`scripts/prod-run.sh` 改为传 `--gui-min-supported "${GUI_MIN_SUPPORTED:-}"`；env 示例同步。

### 文档

- 重写 `README.md`（业务价值 / 架构概述 / 目录结构）。
- 新增 `docs/plans/GUI_SERVER_SPLIT.md`、`docs/plans/DOWNLOAD_STATS.md`；`docs/DEPLOYMENT.md`、`docs/LOCAL_TESTING.md` 及各契约更新；`TODO_STATEM_MACHINES.md`、`plan.md` 移入 `docs/plans/`。

## 升级与迁移

- **数据库 schema v14 → v15**：新增 `idempotency.fingerprint` 列，启动时自动迁移；历史行为 NULL 时按旧语义兼容重放。
- **GUI/Server 分仓**：本仓不再包含 `gui`、`recorder`；客户端改由 `isaachan/meetingadvisor-client` 发布。部署只需本仓的 server 模块。
- **启动参数变更**：移除 `--gui-policy`，改用 `--gui-min-supported`（env `GUI_MIN_SUPPORTED`，留空=不校验）。部署脚本已更新；如手工启动 advisor 需同步替换参数。
- **强制升级由 server 判定**：`latest.json` 不再承载 `min_supported`；需在部署环境设置 `GUI_MIN_SUPPORTED=0.1.0`（或实际最低版本）以启用 426 强制升级。
- **官网下载统计**：`official-site-up.sh` 需能访问 GitHub API；新增强制刷新下载统计的脚本。

## 部署与回滚

- 本 tag 只完成打标，不包含生产部署。
- 部署前需在 server 确认 CI 绿，再按 `docs/DEPLOYMENT.md` §7.2 手动执行（注意 schema v15 迁移、`GUI_MIN_SUPPORTED` 配置与官网下载统计脚本）。
- 回滚点：上一仓库 tag `release-2026.12.04-2212`。

## 本地验证

- 测试命令：见 `.agents/skills/release-tag/SKILL.md` 第 5 步（各模块 `ruff` + `pyright` + `unittest`，以及 `integrations` 集成测试与 `scripts` 单测；`shared` 与 `prompt-studio` 纳入同批检查）。注意 `gui`、`recorder` 已移出本仓，不再纳入。
- 结果：见本次打标交接摘要，以实际执行结果为准。
- CI 未作为打 tag 门槛；部署前需在 server 确认 CI 绿。
