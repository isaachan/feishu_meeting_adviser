# release-2026.12.01-1615

- 仓库 tag：`release-2026.12.01-1615`
- 时间：2026-12-01T16:18:58+08:00
- Commit：`4715171`
- 上一仓库 tag：`release-2026.12.01-1507`

## 组件版本

| 模块 | 版本 | 本次是否变更 |
|---|---|---|
| admin-site | 0.1.3 | 否 |
| advisor | 0.1.6 | 是（0.1.5 → 0.1.6） |
| auth | 0.1.4 | 否 |
| bot | 0.1.3 | 否 |
| gui | 0.1.1 | 否 |
| harness | 0.1.0 | 否 |
| llm-gateway | 0.1.3 | 否 |
| prompt-studio | 0.1.4 | 否 |
| recorder | 0.1.0 | 否 |
| stt-server | 0.1.1 | 否 |

## 变更

本 tag 覆盖 `release-2026.12.01-1507..HEAD` 的改动（2 个提交）。

### 修复

- advisor：静默 bot 轮询端点的访问日志，消除 `advisor.log` 刷屏。

### 重构 / 测试 / 文档

- docs：新增事故复盘 `INCIDENT_2026-12-01_advisor-log-bot-polling-noise.md`。
- docs：`LOGGING.md` 补充 OpenObserve 账号说明（root 凭据三重用途、密码轮换顺序、开源版多用户仅 admin 角色）。
- advisor：补充 `api` 测试。

## 升级与迁移

- 无数据库 schema 变更（advisor 仍为 v14）。
- 无配置变更。

## 部署与回滚

- 本 tag 只完成打标，不包含生产部署。
- 部署前需在 server 确认 CI 绿，再按 `docs/DEPLOYMENT.md` §7.2 手动执行。
- 回滚点：上一仓库 tag `release-2026.12.01-1507`。

## 本地验证

- 本次按用户要求**未跑全量测试**，仅对改动模块 advisor 执行 `ruff` + `pyright` + `unittest`：303 项通过。
- CI 未作为打 tag 门槛；部署前需在 server 确认 CI 绿。
