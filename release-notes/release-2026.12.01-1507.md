# release-2026.12.01-1507

- 仓库 tag：`release-2026.12.01-1507`
- 时间：2026-12-01T15:08:30+08:00
- Commit：`77f258e`
- 上一仓库 tag：`release-2026.12.01-0941`

## 组件版本

| 模块 | 版本 | 本次是否变更 |
|---|---|---|
| admin-site | 0.1.3 | 是（0.1.2 → 0.1.3） |
| advisor | 0.1.5 | 是（0.1.4 → 0.1.5） |
| auth | 0.1.4 | 是（0.1.3 → 0.1.4） |
| bot | 0.1.3 | 是（0.1.2 → 0.1.3） |
| gui | 0.1.1 | 否 |
| harness | 0.1.0 | 否 |
| llm-gateway | 0.1.3 | 是（0.1.2 → 0.1.3） |
| prompt-studio | 0.1.4 | 是（0.1.3 → 0.1.4） |
| recorder | 0.1.0 | 否 |
| stt-server | 0.1.1 | 是（0.1.0 → 0.1.1） |

## 变更

本 tag 覆盖 `release-2026.12.01-0941..HEAD` 的改动（8 个提交）。

### 新功能

- 日志平台：六个服务改为 JSON 行日志（`jsonlog`，每模块一份零依赖拷贝）；在各线程入口注入会话关联字段（`session_id` 绑定到 supervisor / ingest / model_backend / gateway / bot，message 文本兜底识别）。
- 日志平台：新增部署资产 `meeting-logs@openobserve` / `meeting-logs@vector` systemd 单元、Vector 配置、logrotate、nginx `/logs/` 路由。
- admin-site：会话日志包下载（OpenObserve 搜索客户端、按服务打包 zip、日志页 JSON 渲染）。
- admin-site：admin 登录会话有效期默认延长至 48 小时（172800 秒，可用 `--session-ttl-s` 覆盖）。

### 修复

- 日志平台：本机真实 Vector / OpenObserve 预演修正——Vector 配置改为启动时渲染、数组分帧、base URI 路径、绕过结果缓存、分页止于短页；新增 Linux 预演脚本与 vector 单测。

### 重构 / 测试 / 文档

- docs：新增日志平台手册 `docs/plans/LOGGING.md`（字段契约、离线安装、运维、会话日志包），更新 `DEPLOYMENT` §8、README、TODO 进度与任务拆分。

## 升级与迁移

- 六服务日志输出改为 JSON 行（`jsonlog`）：若存在外部日志解析/采集依赖旧文本格式，需同步调整。
- 新增日志平台（OpenObserve + Vector）与 nginx `/logs/` 路由：需按 `docs/plans/LOGGING.md` 完成安装与配置。
- admin-site 登录会话 TTL 默认改为 48h；如需保持原值用 `--session-ttl-s` 显式指定。
- 无数据库 schema 变更（advisor 仍为 v14）。

## 部署与回滚

- 本 tag 只完成打标，不包含生产部署。
- 部署前需在 server 确认 CI 绿，再按 `docs/DEPLOYMENT.md` §7.2 手动执行。
- 回滚点：上一仓库 tag `release-2026.12.01-0941`。

## 本地验证

- 测试命令：见 `.agents/skills/release-tag/SKILL.md` 第 5 步（各模块 `ruff` + `pyright` + `unittest`，以及 `integrations` 集成测试；`prompt-studio` 纳入同批检查）。
- 结果：见本次打标交接摘要，以实际执行结果为准。
- CI 未作为打 tag 门槛；部署前需在 server 确认 CI 绿。
