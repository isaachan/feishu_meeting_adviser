# GUI / Server 分仓方案

状态：2026-12-05 立项。对应 TODO T32。目标：让 GUI 客户端（`gui` + `recorder` +
`assets`）从 server 仓迁出，独立发布、独立 CI；server 仓保留服务与契约权威。

## 1. 仓库职责

| 仓 | 内容 | 发布节奏 |
|---|---|---|
| `isaachan/meetingadvisor`（server） | advisor/auth/bot/stt-server/llm-gateway/admin-site/prompt-studio/shared；`docs/contracts/` 契约权威 | server release tag |
| `isaachan/meetingadvisor-client`（client） | `gui/`、`recorder/`、`assets/`；GUI 构建与 GitHub Releases | `gui-vX.Y.Z` |

- client 版本从 `0.1.0` 重新开始；不考虑旧客户端迁移（当前仅 2 个测试用户）。
- 两仓目录布局保持不变（`gui/`、`recorder/`、`assets/` 仍在根级），使
  `gui/macos/build.sh`、`gui/windows/build.ps1`、`gui/src/gui/ui/tray.py` 的路径假设零改动。

## 2. 契约归属与第三方 GUI

- 契约唯一源在 server 仓。新增 `docs/contracts/CONTRACT_CLIENT_GUI.md`，聚合：
  - `/gui/*` HTTP 端点（login/start·poll、sessions、logout）与 `device_token` 鉴权；
  - GUI 发现式登录（依赖 `CONTRACT_AUTH`）；
  - 版本协商：`X-Client-Version` + 426 `upgrade_required`；
  - `recorder_command_args` 白名单与 `CONTRACT_RECORDER_STREAM` 的衔接；
  - 错误码、轮询节奏、安全假设、兼容/废弃策略、版本历史。
- 可选（本次实施）产出机器可读契约：`/gui/*` OpenAPI、`recorder_command_args` JSON schema。
- client 仓在 README/`CONTRACT.md` 声明目标契约版本并链接 server 契约；CI 可做版本存在性检查。

## 3. `min_supported` 改造（方案 A）

- **删除** client 侧 `[tool.gui.release] min_supported` 与 `latest.json` 的 `min_supported` 字段。
- client 更新决策：`latest.json.version` 仅用于“有新版可升级”的推荐提示；**强制升级只认
  server 的 426 `upgrade_required`**（server 是唯一权威，避免双源漂移）。
- server：`advisor serve --gui-min-supported X.Y.Z`（或 env `GUI_MIN_SUPPORTED`）；空 = 不校验，
  非法 = 启动失败（保留 fail-fast）。删除 `--gui-policy <path>` 读取客户端文件的路径。
- 发版顺序：先发 client 新版 → 用户升级 → 再在 server 配置升门槛。升门槛要重启 advisor，
  进行中的采集不受 ingest 版本门影响。

## 4. 历史迁移

用 `git filter-repo` 过滤 server 仓历史，仅保留：
`gui/`、`recorder/`、`assets/`、`.github/workflows/gui-release.yml`、
`gui-macos-build.yml`、`gui-windows-build.yml`。

- 新仓已有空 `first commit`，按约定**不强推覆盖**：把过滤后的历史以
  `git merge --allow-unrelated-histories` 接到现有 `main`，保留首提交与完整历史。
- server 的 `release-*` tag 不进新仓；`gui-v*` tag 在新仓从 `gui-v0.1.0` 重新开始。
- 旧仓的 `gui-v0.1.x` GitHub Release 删除，避免与客户端新清单混淆。

## 5. CI 与测试

| 层 | 归属 | 触发 | 内容 |
|---|---|---|---|
| server 契约测试 | server | PR/push 必过 | 纯 HTTP 打 `/gui/*`：版本门、登录、sessions、非 `/gui/*` 不受影响；不 import client 包 |
| client 单元/集成 | client | PR/push 必过 | `gui/tests/*`、`recorder/tests/*`（fake-based） |
| 跨仓全栈 e2e | client | `workflow_dispatch` + `schedule`，非阻塞 | checkout public server 仓 + 本仓，安装服务与 client 包，跑 `e2e/test_gui_e2e.py` |

- 全栈 e2e 的 `test_bed.py` 全 stub（`auth --stub`、`FakeSttServer`、`--remote-backend fake`、
  `--calendar-stub`、`--nsdp stub`、进程内 `ScenarioModel`），不需要 secret / 外网 / 模型文件。
- `test_gui_e2e.py` 从 server `integrations/` 移到 client `e2e/`；靠 `PYTHONPATH=<server>/integrations`
  复用 `test_bed`。定时 job 用变量固定 server ref，避免 `main` 抖动误报。
- server 仓同步：`quality.yml` 移除 `gui`/`recorder`；integration 安装去掉 `-e ./recorder -e ./gui`；
  `test_skeleton.py` 去掉 `import recorder`；`test_gui_version_gate.py` 改用 `--gui-min-supported`。
- `test_m1_*` / `test_sm_states` 用 `bed.recorder_args()`（纯 HTTP），保留。

## 6. 实施步骤

1. 本计划 + TODO。
2. server：`--gui-policy` → `--gui-min-supported`，更新 policy 解析、单测、`test_gui_version_gate`、
   `local-up.sh`/`prod-run.sh`/`*.env.example`、`CONTRACT_ADVISOR_API` §8.5、`DEPLOYMENT`。
3. client：过滤历史并 graft；新增根 README/AGENTS/TODO/.gitignore、client `quality.yml`、
   `e2e-scheduled.yml`、`e2e/test_gui_e2e.py`；版本 `0.1.0`；方案 A；仓库 URL 指新仓。
4. server：删除 `gui/`、`recorder/`、`assets/` 与三个 gui workflow；清理 CI/测试/文档链接。
5. 验证：server 全量测试 + integration；client 单测 + 定时 e2e 本地跑通；构建一次 client。
6. 发布：新仓补 macOS 签名 secrets、确认 public、发 `gui-v0.1.0`；旧仓删除 `gui-v*` release 与 workflow。

## 7. 风险

| 风险 | 缓解 |
|---|---|
| 删 `gui/` 与改配置若不同步，advisor fail-fast 起不来 | 二者同一提交；先本地 `local-up` 验证 |
| 新仓缺 macOS 签名 secret | 迁移前手动导入三个 secret；先用 `workflow_dispatch` 验证构建 |
| 跨仓 e2e 绑死合并节奏 | 定时 job 非阻塞；server 用纯 HTTP 契约测试阻塞 PR |
| 旧仓 release / 硬编码 URL 混淆 | 发布前改 `MANIFEST_URL`/`RELEASES_URL`；旧仓删 release 与 gui workflow |
| 本地开发流程变化 | 文档说明两仓协作；client 单独安装 |
| 契约漂移 | server 单一契约源 + client 声明目标版本 + 426 强制 + 定时 e2e |
