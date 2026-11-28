# release-2026.11.28-2309

- 仓库 tag：`release-2026.11.28-2309`
- 时间：2026-11-28T23:10:07+08:00
- Commit：`f6ac45d`
- 上一仓库 tag：`release-2026.11.28-2222`

## 组件版本

| 模块 | 版本 | 本次是否变更 |
|---|---|---|
| admin-site | 0.1.2 | 否 |
| advisor | 0.1.2 | 是（0.1.1 → 0.1.2） |
| auth | 0.1.2 | 是（0.1.1 → 0.1.2） |
| bot | 0.1.0 | 否 |
| gui | 0.1.1 | 否 |
| harness | 0.1.0 | 否 |
| llm-gateway | 0.1.2 | 否 |
| prompt-studio | 0.1.1 | 是（0.1.0 → 0.1.1） |
| recorder | 0.1.0 | 否 |
| stt-server | 0.1.0 | 否 |

## 变更

本 tag 覆盖 `release-2026.11.28-2222..HEAD` 的改动（3 个提交）。

### 新功能

- advisor：只从会议描述中抓取 docx 链接，避免误抓非描述来源的文档链接。

### 修复

- auth：停止请求不支持的 wiki scope，修正 OAuth 授权范围。

### 重构 / 测试 / 文档

- prompt-studio：新增 systemd 启停脚本（`scripts/prompt-studio-up.sh` / `-down.sh` / `-run.sh` 及 `prompt-studio.env.example`），补充 README 与使用手册。
- docs：同步更新 `ARCHITECTURE`、`CONTRACT_AUTH`、`DEPLOYMENT`、`PROMPT_STUDIO_MANUAL`、`REQUIREMENTS`。
- advisor：补充 docx 链接抓取相关测试。

### 其他

- `.gitignore` 更新。

## 升级与迁移

- auth OAuth scope 变更：不再请求 wiki scope，需确认飞书应用侧 scope 配置与已授权用户是否需要重新授权。
- 其余模块无数据库 schema 变更。

## 部署与回滚

- 本 tag 只完成打标，不包含生产部署。
- 部署前需在 server 确认 CI 绿，再按 `docs/DEPLOYMENT.md` §7.2 手动执行。
- 回滚点：上一仓库 tag `release-2026.11.28-2222`。

## 本地验证

- 测试命令：见 `.agents/skills/release-tag/SKILL.md` 第 5 步（各模块 `ruff` + `pyright` + `unittest`，以及 `integrations` 集成测试；`prompt-studio` 纳入同批检查）。
- 结果：见本次打标交接摘要，以实际执行结果为准。
- CI 未作为打 tag 门槛；部署前需在 server 确认 CI 绿。
