# release-2026.12.03-1644

- 仓库 tag：`release-2026.12.03-1644`
- 时间：2026-12-03T16:44:17+08:00
- Commit：`c446bf1`
- 上一仓库 tag：`release-2026.12.03-0954`

## 组件版本

| 模块 | 版本 | 本次是否变更 |
|---|---|---|
| admin-site | 0.1.4 | 否 |
| advisor | 0.1.8 | 是（0.1.7 → 0.1.8） |
| auth | 0.1.5 | 否 |
| bot | 0.1.6 | 是（0.1.5 → 0.1.6） |
| gui | 0.1.5 | 是（0.1.4 → 0.1.5） |
| harness | 0.1.0 | 否 |
| llm-gateway | 0.1.5 | 否 |
| prompt-studio | 0.1.8 | 是（0.1.7 → 0.1.8） |
| recorder | 0.1.1 | 否 |
| shared（meeting-shared） | 0.1.0 | 否 |
| stt-server | 0.1.2 | 否 |

> 新增静态站点 `official-site/`（无 pyproject，不计入版本矩阵）。

## 变更

本 tag 覆盖 `release-2026.12.03-0954..HEAD` 的改动（12 个提交）。

### 新功能

- 新增 `official-site` 静态产品官网（`index.html` / `site.js` / `favicon.svg` + README）。
- deploy：admin 站点与官网拆分为独立域名（`scripts/official-site-up.sh`、`prod-up.sh`、`prod.env.example`）。
- bot：会议列表对已入会场次提供「停止会参谋」；来源卡片随入会/停止结果原地重挂按钮。
- prompt-studio：运行中的 replay 支持 pause/resume/stop；传输栏取代开始按钮；记录与决策按 generation 合并。

### 修复

- bot：不再发送「正在入会」回执与「正在停止」通知。

### 重构 / 性能 / 测试 / 文档

- prompt-studio：移除 auto replay 模式，默认间隔 0.5s。
- advisor：`GET /sessions` 每项返回 `instance_key`。
- advisor：payload 容量扫描改为采样；ingest activity 写入合并到 ACK 窗口（降低写放大）。
- docs：更新 `CONTRACT_ADVISOR_API`、`DEPLOYMENT`、`BOT_DIALOGUE`、`LOGGING`、`OPENOBSERVE_GUIDE`、`OAUTH_CALLBACK_PUBLIC_EXPOSURE`、`PROMPT_STUDIO*`。
- 补充 advisor / bot / prompt-studio 相关测试。

## 升级与迁移

- admin 站点与官网拆分为独立域名：需按新的 `prod.env.example` 配置并重新生成 nginx（`prod-up.sh` / `official-site-up.sh`）。
- advisor `GET /sessions` 新增 `instance_key` 字段（向后兼容，附加字段）。
- 无数据库 schema 变更（advisor 仍为 v14）。
- bot 行为变更：取消「正在入会」/「正在停止」通知，客户端脚本若依赖这些文案需调整。

## 部署与回滚

- 本 tag 只完成打标，不包含生产部署。
- 部署前需在 server 确认 CI 绿，再按 `docs/DEPLOYMENT.md` §7.2 手动执行（含新域名与官网部署）。
- 回滚点：上一仓库 tag `release-2026.12.03-0954`。

## 本地验证

- 本次按用户要求**未运行测试**（用户称刚刚跑过）。
- CI 未作为打 tag 门槛；部署前需在 server 确认 CI 绿。
