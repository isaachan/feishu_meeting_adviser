# release-2026.11.30-1456

- 仓库 tag：`release-2026.11.30-1456`
- 时间：2026-11-30T14:58:52+08:00
- Commit：`6410804`
- 上一仓库 tag：`release-2026.11.28-2309`

## 组件版本

| 模块 | 版本 | 本次是否变更 |
|---|---|---|
| admin-site | 0.1.2 | 否 |
| advisor | 0.1.3 | 是（0.1.2 → 0.1.3） |
| auth | 0.1.3 | 是（0.1.2 → 0.1.3） |
| bot | 0.1.1 | 是（0.1.0 → 0.1.1） |
| gui | 0.1.1 | 否 |
| harness | 0.1.0 | 否 |
| llm-gateway | 0.1.2 | 否 |
| prompt-studio | 0.1.2 | 是（0.1.1 → 0.1.2） |
| recorder | 0.1.0 | 否 |
| stt-server | 0.1.0 | 否 |

## 变更

本 tag 覆盖 `release-2026.11.28-2309..HEAD` 的改动（18 个提交）。

### 新功能

- advisor：支持无日历日程的即时会议入会；解析会议描述中的 wiki 链接并抓取正文。
- auth：为会议描述文档请求 wiki node scope。
- bot：即时会议入会引导流程。

### 修复

- bot：Markdown 格式化后保留 Jira 链接。
- prompt-studio：按页面路径解析 API URL（适配子路径部署）；使用 python3.15 创建服务 venv。
- prod/scripts：prompt-studio 通过 nginx 子路径路由。

### 重构 / 测试 / 文档

- studies：飞书卡片回连长连接探针与多会议卡片按钮验证。
- integrations：修复 GUI 会话 ended 后 args 检查竞态。
- docs：补充即时会议支持说明。

### 其他

- `.github/` CI 配置更新。

## 升级与迁移

- auth 新增 wiki node scope：需在飞书应用侧确认已授权相应权限，否则会议描述中的 wiki 文档会降级。
- prompt-studio 支持子路径部署，nginx 侧需按新配置路由。
- 其余模块无数据库 schema 变更。

## 部署与回滚

- 本 tag 只完成打标，不包含生产部署。
- 部署前需在 server 确认 CI 绿，再按 `docs/DEPLOYMENT.md` §7.2 手动执行。
- 回滚点：上一仓库 tag `release-2026.11.28-2309`。

## 本地验证

- 测试命令：见 `.agents/skills/release-tag/SKILL.md` 第 5 步（各模块 `ruff` + `pyright` + `unittest`，以及 `integrations` 集成测试；`prompt-studio` 纳入同批检查）。
- 结果：见本次打标交接摘要，以实际执行结果为准。
- CI 未作为打 tag 门槛；部署前需在 server 确认 CI 绿。
