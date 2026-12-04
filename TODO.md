# 待办

- [ ] **T25 · GUI 自动版本检查与升级（推荐 + 强制，强制由服务端硬保证）**（2026-12-04 立项，方案已对齐，未实施）：GUI 客户端检查 GitHub Releases 上的新版本并自更新；推荐升级由用户选时机，强制升级由 advisor 拒绝低版本客户端保证。现状基线：`.github/workflows/gui-release.yml` 已在 `gui/pyproject.toml` 版本变化时自动发布 `gui-v<version>`（当前仅 `gui-v0.1.5`；仓库 public、下载免登录；资产名 `MeetingAdvisor-windows-x64-v<version>.exe` / `MeetingAdvisor-macos-arm64-v<version>.zip`）；客户端没有更新机制，运行时拿不到版本号（`011e837` 加过 `--copy-metadata gui` + `__version__`，`b82ec17` 因未使用又删掉）；`gui/DESIGN.md` §9 仍写「v1 手动整包替换升级」。
  - **已对齐决策（实施时以本节为准）**
    1. **强制策略**：`gui/pyproject.toml` 新增 `[tool.gui.release] min_supported`，release manager 在 bump 版本时指定，且只在 bump 时变更。规则：`当前 < min_supported` → 强制；`min_supported ≤ 当前 < version` → 推荐。不做「发版后改清单」：服务端只认部署的 commit，绕过 git 的改动不是硬保证；单独改策略还会触发 release-tag skill 的「模块有改动必须 bump」。
    2. **硬保证**：advisor 对全部 `/gui/*` 校验请求头 `X-Client-Version`，低于 `min_supported` 返回 `426 upgrade_required`。无版本头或无法解析按 `0.0.0`；`min_supported` 未配置则不校验（本地与测试床需要）。保证的边界：低版本客户端不能登录、列表、拿采集参数，即不能开始服务新会议；进行中的采集不中断（ingest 面不设门）；device_token 不吊销，升级后无需重新登录。
    3. **清单与二进制**：GitHub 静态文件 `latest.json`（`https://github.com/isaachan/feishu_meeting_adviser/releases/latest/download/latest.json`），不用 `api.github.com`（匿名限额 60 次/时/IP）。服务端不访问 GitHub（服务器不能访问 GitHub Release，见 T20），只读部署 commit 里的 `gui/pyproject.toml`。仓库只发 GUI release，`releases/latest` 始终指向最新 GUI 版本。
    4. **采集中遇到强制**：延后到本次采集结束，期间禁止发起新采集。
    5. **无法原地替换**（安装目录只读、macOS App Translocation、无本平台包）：下载后打开所在目录，并给出手动替换说明。
    6. **macOS TCC**：构建时用稳定的自签证书 codesign（非 Apple 证书、不公证，Gatekeeper 行为不变，仍右键打开）。原因：不签名或 ad-hoc 签名的 app 身份是每次构建都变的 cdhash，升级后屏幕录制、麦克风要重新授权。代价：从 ad-hoc 的 0.1.5 切到自签名版本时需重新授权一次，之后稳定。
    7. **检查时机**：启动（事件循环起来后触发，不阻塞 boot）+ 每 4 小时 + 托盘手动。「稍后」= 同一版本下次启动再提醒，强制不受其影响。开发形态（`python -m gui`，非 frozen）不自动检查。
    8. **规模前提**：当前仅 2 个用户，不为旧版兼容加复杂度——不做灰度或分批、不做 advisor 镜像二进制、不做版本分布统计、不做自动回滚（回滚 = 发旧包）、不处理 v0.1.5 被拒时的提示（它不认识 426，只显示离线）。首个带更新器的版本（0.1.6）直接设 `min_supported = "0.1.6"`。唯一可选增强是「后台预下载」，本期不做。
  - **任务拆解**（每项一个 commit，commit 前跑全量测试。`gui`、`advisor` 的版本 bump 统一放最后一个 commit：`gui/pyproject.toml` 的版本一变 CI 就会发布，半成品会被当成正式版，而 release 推送后不删不改）
    - **A · 发布侧**
      - [ ] **A1 清单**：`gui-release.yml` 的 `release` job 发布时额外上传 `latest.json`，字段：`version`、`min_supported`、`notes_url`、`published_at`、`assets`（`macos-arm64`、`windows-x64` 各含 `name` / `url` / `sha256` / `size`）。sha256 与 size 在 release job（ubuntu）里对下载到的 artifact 用 `sha256sum` / `stat -c %s` 计算。验收：`releases/latest/download/latest.json` 匿名可下载，sha256 与资产一致。
      - [ ] **A2 策略与校验**：`gui/pyproject.toml` 增加 `[tool.gui.release] min_supported`；workflow 的 `check` job 读出并校验——`version` 与 `min_supported` 均为 `X.Y.Z` 纯数字格式、`min_supported ≤ version`，不满足则 job 失败并写明原因（防止手误把所有人锁死）；通过后作为 output 传给 `release` job 写入清单。
      - [ ] **A3 运行时版本**：恢复 `011e837` 的做法——`gui/macos/build.sh`、`gui/windows/build.ps1` 加 `--copy-metadata gui`，`gui/src/gui/__init__.py` 恢复 `__version__`（开发态直读 `pyproject.toml`，否则 `importlib.metadata.version('gui')`）。验收：冻结包内能取到正确版本。
      - [ ] **A4 macOS 自签名**：`build.sh` 给 PyInstaller 加 `--osx-bundle-identifier`（固定值，实施时确定并写入 DESIGN）；在 PyInstaller 与 PlistBuddy 修改之后执行 `codesign --force --deep --sign "$MACOS_SIGNING_IDENTITY"`，再 `codesign --verify --deep --strict`；未设置 identity 时跳过，本地无证书也能构建。workflow 的 macOS job 从 Secrets 导入 p12 到临时 keychain，构建后清理。新增 `gui/macos/make-signing-cert.sh`：用 openssl 生成自签代码签名证书并导出 p12，产物放仓库外。Secrets 名称建议 `MACOS_SIGNING_P12_BASE64`、`MACOS_SIGNING_PASSWORD`、`MACOS_SIGNING_IDENTITY`（仓库当前没有任何 Secret）。验收：连续两个构建的 `codesign -d -r-` designated requirement 相同。
    - **B · 客户端核心**（headless，可单测）
      - [ ] **B1 `gui/src/gui/version.py`**：`parse()` 只接受 `X.Y.Z`，提供比较；解析失败按「无法比较」处理——不提示、不强制。
      - [ ] **B2 `gui/src/gui/update_client.py`**：`fetch_manifest()` 拉清单，opener 复用 `api._opener_for`（远程主机走系统代理，loopback 直连）；校验字段并按 `sys.platform` + `platform.machine()` 选本平台资产，没有则视为无更新。`download()` 流式写 `.part`，校验 size 与 sha256 后原子改名，失败删 `.part`。
      - [ ] **B3 `gui/src/gui/update.py`**：状态机 `idle → available(recommended|forced) → downloading → ready → applying → done|failed`。决策函数为纯函数，优先级：服务端 426 给出的 `min_supported`（权威，不依赖 GitHub）> 清单的 `min_supported` > 比较 `version` 得推荐。缓存目录为 `platforms.update_root()`（与现有 `capture_root()` / `log_root()` 同款分发，三个平台模块都要实现；macOS `~/Library/Application Support/gui/updates/`，Windows `%LOCALAPPDATA%\gui\updates\`），启动时清理残留 `.part` 与旧包。`config.py` 增加「已推迟的版本号」键。检查时机与「稍后」见决策 7。
      - [ ] **B4 `gui/src/gui/platforms/` 替换安装器**：公共接口 `can_apply(archive)` / `apply(archive)`（调用后应用退出）。
        - macOS：由 `sys.executable` 定位当前 `.app`。不能原地：非 frozen；路径落在 App Translocation 的随机目录下或 bundle 带 quarantine 属性；安装目录不可写。apply 时把 helper 脚本写到临时目录并脱离启动（`start_new_session=True`）：等当前 PID 退出（上限 60 秒）→ 旧 `.app` 改名 `.bak` → `ditto -x -k` 解压到安装目录 → 成功删 `.bak`，失败把 `.bak` 移回 → `open` 新 `.app` 路径。helper 输出追加到 `gui.log`。
        - Windows：运行中的 exe 可改名不可覆盖。apply：下载的 exe 复制为同目录 `MeetingAdvisor.new` → 当前 exe 改名 `MeetingAdvisor.old`（已存在则先删）→ `.new` 改为正式名 → `Popen` 启动新 exe → 退出；新进程启动时（`launcher.py`）删除同目录残留 `MeetingAdvisor.old`。目录不可写走手动兜底。
        - 手动兜底：`QDesktopServices` 打开下载目录，并提示「用新包替换旧包后重新打开」。
        - 平台模块保持现有约定：平台专属导入放在函数内（CI 在 Linux 上导入该包）。
    - **C · 客户端 UI**
      - [ ] **C1 `api.py`**：所有 `/gui/*` 请求带 `X-Client-Version`；`ApiError` 增加额外字段（至少 `min_supported`），由 `_http_error` 解析。
      - [ ] **C2 `app.py` Controller**：新增状态 `update_required`。`do_poll_sessions` 现在把非 `bad_token` 的 `ApiError` 一律当离线（`app.py:160-171`），要单独识别 `upgrade_required`：不进离线、不清 token；`_start_login` 与 `do_login_tick` 同样处理。强制且采集中：只记 pending，`do_start_capture` 拒绝新采集并提示，采集结束后进入强制对话框。强制状态下停掉会话轮询。推荐提示采集中不弹，采集结束后再提示。
      - [ ] **C3 `ui/tray.py`**：菜单项随状态切换——「有新版本 vX.Y.Z」/「正在下载更新…」/「重启以完成更新」，另有「检查更新」「关于」（显示当前版本）；新增对应信号。
      - [ ] **C4 对话框**（`ui/pages.py` 或新建 `ui/update.py`）：推荐对话框为「立即更新 / 稍后 / 查看详情」（浏览器打开 `notes_url`）；强制对话框模态且不可关闭，只有「立即更新」「退出」，下载失败时显示「需升级到 ≥ X」+「打开下载页」+ 联系人，没有「稍后」；下载进度条，就绪后按钮变「重启以完成更新」。
      - [ ] **C5 应用更新**（`MainWindow`）：「重启以完成更新」复用 `_request_quit()`（采集中先确认停止）→ `installer.apply()` → `_close_and_quit()`；apply 失败回到失败态并走手动兜底。
    - **D · advisor 版本门**
      - [ ] **D1 契约**：`docs/CONTRACT_ADVISOR_API.md` §8 bump 到 v2.14（additive）。内容：`/gui/*` 请求头 `X-Client-Version`；`426 upgrade_required` 及错误体（附 `min_supported`），客户端不得当作离线或 `bad_token`；无头按 `0.0.0`、未配置不校验；`min_supported` 取自部署 commit 的 `gui/pyproject.toml`（只读数据文件，不导入 gui 源码）；仅作用于 `/gui/*`，ingest 不设门。§8.5 风险表加一行「版本头为客户端自报，对内部受信客户端有效，不防篡改」；§10 版本记录追加。
      - [ ] **D2 实现**：`advisor/src/advisor/__main__.py` 的 `serve` 增加 `--gui-policy <pyproject 路径>`，启动时读 `min_supported`。显式传了路径但文件不存在、或 `min_supported` 格式非法 → 启动即报错（避免以为强制已生效实际没有）；`[tool.gui.release]` 缺失或为空 → 不校验。`advisor/src/advisor/api.py` 在分发 `/gui/*` 的四个端点前统一校验，拒绝时打 warning（含 client_version 与 min_supported；`/gui/sessions` 在访问日志静默清单里，必须显式打）。启动日志打印生效的 `min_supported`。
      - [ ] **D3 接线**：`scripts/prod-run.sh`（advisor 行）与 `scripts/local-up.sh`（advisor 启动行）追加 `--gui-policy` 指向仓库内 `gui/pyproject.toml`；`integrations/test_deploy_scripts.py` 受影响断言同步。
      - [ ] **D4 测试**：`advisor/tests/` 覆盖版本比较、无头、非法头、未配置不生效、文件缺失或格式非法时启动报错、四个 `/gui/*` 均返回 426 且错误体含 `min_supported`、非 `/gui/*` 不受影响。`integrations/` 用 `TestBed(extra_advisor_args=[...])` 传一个 `min_supported` 很高的临时 policy，断言 `/gui/*` 返回 426；现有 `test_gui_e2e.py` 不传 policy，保持通过。
    - **E · 文档**
      - [ ] **E1 `gui/DESIGN.md`**：§2 决策表追加本次决策；§6 增补更新交互；§7 分发形态改为自签名 + `latest.json` + 自更新；§8 任务表追加 G9；§9 风险表把「v1 手动整包替换升级」换成本次风险。
      - [ ] **E2 `gui/README.md`、`gui/windows/README.md`**：发版步骤（bump 版本 → 设 `min_supported` → 等 CI 发布并核对 `latest.json` → 部署服务端，强制才会生效）；签名说明（自签证书、不公证、右键打开不变）；升级说明（自动 / 手动 / 强制的表现，手动兜底怎么做）。
      - [ ] **E3 `docs/DEPLOYMENT.md`**：advisor 新参数 `--gui-policy`；强制生效依赖服务端部署，重启 advisor 前需确认无活跃或排空中的会议（既有约束）；反代需透传 `X-Client-Version` 与 426。
    - **F · 测试与验收**
      - [ ] **F1 单测**：清单解析与决策矩阵、sha256 / size 不符、状态迁移、「稍后」、残留清理、请求头与 426 解析。
      - [ ] **F2 替换逻辑**：临时目录 + 假 `.app` / 假 exe + 注入命令执行器，验证等待、备份、替换、回滚；Windows 改名序列放进 CI 全平台可测的纯函数。
      - [ ] **F3 Qt offscreen 冒烟**：菜单项随状态变化、对话框按钮与信号、强制对话框不可关闭。
      - [ ] **F4 真机验收**（需 release manager 配合，两台机器）：
        1. 网络：两台笔记本经系统代理能访问 `github.com` 与 release 资源 CDN，能下载 `latest.json`（笔记本在公司代理后，见 `f597ddc`）。
        2. TCC（选自签名的验证点）：自签名构建连发两版，升级后屏幕录制、麦克风授权保留；Keychain 里的 device_token 保留，不需重新登录。
        3. macOS：从「应用程序」安装的 `.app` 自动升级成功且不弹 Gatekeeper；从「下载」直接运行、`/Applications` 不可写时走手动兜底。
        4. Windows：自动升级成功、`.old` 被清理、Defender 不误报；目录不可写走手动兜底。
        5. 强制：发布 `min_supported` 高于当前版本并部署服务端后，采集中不中断，采集结束后弹强制对话框且无法再连接；断开 GitHub 时显示兜底链接。
        6. 异常：断网、坏包、下载中断后重启客户端可重试。
      - [ ] **F5 回归**：`quality.yml` 的 gui / advisor 与 integration 作业全绿；按 release-tag skill 跑本地全量。
  - **上线步骤（一次性）**
    1. release manager 运行 `gui/macos/make-signing-cert.sh`，把 p12（base64）、密码、证书标识上传为三个 GitHub Secrets；私钥不进仓库。
    2. 全部任务合入；最后一个 commit 把 `gui` 升到 0.1.6 并设 `min_supported = "0.1.6"`，同时 bump `advisor`。
    3. CI 发布 `gui-v0.1.6`，核对 `latest.json` 的 sha256 与资产一致。
    4. 部署服务端，版本门生效（此后 v0.1.5 的连接会被拒）。
    5. 两台机器手动安装 0.1.6，重新授权屏幕录制和麦克风各一次。
    6. 之后每个版本：bump 版本 + 设 `min_supported` → CI 自动发布 → 客户端自动升级；要让强制生效必须部署服务端。
  - **注意事项**
    - `gui/pyproject.toml` 的版本 bump 必须是最后一个 commit（理由见任务拆解开头）。
    - 强制生效的前提是服务端部署了含对应 `min_supported` 的 commit；只发客户端不部署服务端，强制只是客户端配合式的。
    - 被强制且连不上 GitHub 的笔记本只能手动处理（2 个用户可接受）。
    - macOS 的 `codesign --deep` 与 PyInstaller 内嵌框架的兼容性以 F4 真机结果为准，有问题改为由内向外逐层签名。

- [ ] **T22 · 官网接入桌面客户端下载**：为 macOS ZIP、Windows x64 EXE 接入正式发布产物，展示版本和平台要求，验证平台链接可用；目前官网仅展示平台及安装说明。
- [ ] **T23 · 官网接入客户端累计下载次数**：确定下载计数来源和统计口径（如重试、自动化流量及跨平台汇总），上线公开汇总值；目前显示「—」。
- [ ] **T24 · 官网接入会参谋累计运行数据**：明确累计参与会议、会议总时长、建议条数的口径（包括同场重开、异常结束及订阅分发），从服务侧汇总并发布允许公开的统计快照；目前三项均显示「—」。

- [x] **T20 · 日志平台（OpenObserve + Vector）（2026-12-01 立项并实现；已在本机 Linux 容器用真实 Vector 0.63 / OpenObserve v1.2 预演通过（`scripts/logs-rehearsal.sh`，修正了 5 个只会在 prod 暴露的问题）；手册见 [LOGGING.md](docs/LOGGING.md)；待生产验收：离线安装 + §4.5 走查）**：同机新增两个单二进制 systemd 单元 `meeting-logs@openobserve|vector`（脚本 `scripts/logs-up.sh` / `logs-down.sh` / `logs-run.sh`，独立于 `prod-up/down` 的应用发布周期）：Vector 采集 `data/prod/logs/*.log`，OpenObserve 单机本地盘、保留 **60 天**、经 nginx `/logs/`（`ZO_BASE_URI`）访问；logrotate（daily / 14 天 / copytruncate）。六个服务日志改为 **JSON 行**（字段 `@timestamp level service logger message session_id … exception version commit`），用 contextvar 在线程/任务入口注入 `session_id`，约 120 处现有日志语句不改。运维台新增「**下载会话日志**」：按 `session_id`（兜底 `str_match(message)`）拉取该会话在全部服务的日志 + transcript/timings + **时间窗内 warning/error 级别的其他日志**（`?window=1` 附带时间窗全部日志）打成 zip。已确认：服务器资源够用；子路径访问若有问题退路为独立 server 块或 SSH 转发；**服务器不能访问 GitHub Release**——二进制在笔记本下载后 scp 到 `data/prod/dist/`，下载/安装流程写入手册 `docs/LOGGING.md`。子任务已全部落地（commit 8ba6363 / 3ad1d54 / 7d6121b / 2e6c839）：T1 六模块 `jsonlog.py` + parity 测试；T2 会话关联注入点（supervisor/ingest/model_backend/gateway/bot 线程入口绑定，message 文本 `s-<32hex>` 兜底）；T3 `scripts/logs-up.sh`/`logs-down.sh`/`logs-run.sh`、`meeting-logs@` 单元、`scripts/logs/vector.toml`、logrotate、nginx `/logs/`；T4 admin-site `openobserve.py`+`logbundle.py`+`/api/sessions/<id>/logs.zip`+按钮+日志页 JSON 渲染（新增 admin-site 节点页签）；T5 文档。模块版本：advisor 0.1.5、bot 0.1.3、auth 0.1.4、stt-server 0.1.1、llm-gateway 0.1.3、admin-site 0.1.3。可选项见 T21。

- [ ] **T21 · 日志平台可选项（2026-12-01 立项，本期不做）**：OpenObserve 告警 → 飞书群机器人 webhook（ERROR 突增、`model job failed`、工作时段 10 分钟无日志入库）；仪表盘与保存视图；运维台「附带时间窗全部日志」勾选框；独立 ingestion token、TLS；nginx/journald 日志采集；recorder/gui/prompt-studio 日志接入；`session_id` secondary index。

- [ ] **T19 · `bind_vc_meeting` 的实例口径与 domain concept 不一致**（2026-11-25 立项，现实几乎遇不到）：domain 的会议实例定义为 `meeting_no + 权威日历 occurrence`（[STATE_MACHINES §0](docs/STATE_MACHINES.md)），但 [store.py](advisor/src/advisor/store.py) `bind_vc_meeting()` 的「同会其他人」判断与 [meeting_observer.py](advisor/src/advisor/meeting_observer.py) `_resolve()` 的候选消解都只按 `meeting_no`（时间窗内），未按 `meeting_instance_key`/occurrence 隔离。因此当同一 9 位会议号在时间窗内存在多个不同 occurrence 的非 ended 会话时，VC id 绑定与观察者会被错误地判为冲突/歧义。属既有问题，T20（误结束可重开）实现不处理；待需要时把 bind/observer 的判定收敛到 instance key。

- [x] **T18 · CI 收尾：plan-C 质量门禁转绿**（2026-11-25 立项并完成，run 45547864447 全绿）：plan-C 的 `module quality` 自引入起长期红，本轮修复：CI 环境（[quality.yml](.github/workflows/quality.yml) gui 装 libEGL 等系统库、integration 装 `./gui`）、recorder 跨平台 pyright + dev 补 numpy、advisor/stt-server 类型错误、gui smoke 缺系统库时跳过、stt-server 测试 WS 服务任务强引用（[test_service.py](stt-server/tests/test_service.py) 的 `loop.create_task(main())` 未保存返回值，慢机被 GC 回收 → server.close() → 503 flaky）。17 个 job 全绿（含 integration 3.11/3.14、recorder 3.11/3.14、stt-server 3.14）。**遗留可选项**：recorder 的 `audio/windows_{loopback,mic,mute}.py` 已从 pyright 排除（仅由 Windows 构建流程覆盖），如需类型保障可新增 `windows-latest` 的 pyright 作业。

- [x] **T17 · NSDP release 查询按组织者共享缓存**（2026-11-23 立项并完成，方案与验收见 [NSDP_OWNER_RELEASE_CACHE.md](docs/NSDP_OWNER_RELEASE_CACHE.md)）：gateway 的 `meeting_nsdp_lookup_release` 以组织者为隔离桶、以规范化 release 查询词索引成功结果，跨 advisor session 复用，固定 TTL 60 分钟；命中前复核凭据，凭据变更/删除或 401 使旧结果失效，同键成功查询只执行一次 noam。已补齐 auth/noam/MCP 分段探针；本地 gateway 默认单测运行 83 项（5 项真实模型用例按默认配置跳过），另打开真实模型开关运行集成测试 7 项全部通过。**待生产验收**：新 timings 的命中率、端到端时长及首次约 220 秒工具卡顿归因。

- [x] **T16 · LLM 回答改飞书富文本（reply-md-v1）**（2026-11-22 立项并完成，方案见 [FEISHU_RICH_TEXT_REPLY.md](docs/FEISHU_RICH_TEXT_REPLY.md)）：gateway 接受 `decision-v1|v2`（v2 仅重定义 `reply` 为受限 Markdown）；advisor `--decision-output` 选择版本，outbox `payload.format` 标记 `reply`；bot `bot/src/bot/render.py` 将 Markdown 渲染为飞书 interactive 卡片，`--rich-text`/`BOT_RICH_TEXT` 开关，危险语法清洗、超限/空内容自动回退纯文本；幂等键纳入输出方言。测试：gateway 67、advisor 266、bot 51、集成床 `test_rich_text` 通过。**待真实飞书客户端走查**：卡片观感（是否改 `post`）、链接域名白名单、是否允许多行代码块；当前灰度顺序见 DEPLOYMENT §5。

- [ ] **T15 · OpenCode token usage 可得性验证**（2026-11-19 立项，自性能观测方案移出）：验证 OpenCode HTTP API 的 message/session 是否暴露可验证的 token 计数（半小时级小任务，fake peer + 一次真实会话抽查）。可得则在 gateway `timings` 增记每轮输入/输出/上下文 token，支撑成本与长会话分析；不可得标注 `unavailable`，禁止字符数估算。背景见 [LLM_GATEWAY_PERFORMANCE_MEASUREMENT.md](docs/LLM_GATEWAY_PERFORMANCE_MEASUREMENT.md)。

- [x] **T14 · DEPLOYMENT 服务器 IP 同步**（2026-11-19 立项）：[部署文档](docs/DEPLOYMENT.md) 已同步 Prod `10.112.238.232` 和官网 `10.114.64.190` 的环境信息。

- [ ] **T13 · stt-server FireRedASR2 无标点输出**（2026-11-18 立项）：stt-server 已支持 `sherpa-onnx-fire-red-asr2-zh_en-int8-2026-02-26`（AED 非流式 + silero VAD 切段，仅 `final`，见 [stt-server/README.md](stt-server/README.md)），但该模型输出**无标点**，下游（advisor 会议记录/LLM 决策上下文、字幕展示）断句与阅读体验受损。候选方案：① sherpa-onnx 离线标点模型（CT-Transformer）在 stt-server 内对 final 后处理；② 标点补全挪到 advisor 侧（或随 LLM 决策顺带完成）。需评审选型（精度/CPU 增量）与部署位置；注意 VAD 切段与标点句可能不对齐。

- [x] **T12 · 优先验证飞书会议当前状态查询能力**（2026-11-16 由 [studies/meeting-events](studies/meeting-events/README.md) 完成调研，2026-11-17 SM-08 落地接入）：核实 advisor 能否主动查询指定会议的当前状态（未开始/进行中/已结束）及组织者或小C是否在会，而非依赖可能错过的会议事件；验证 advisor 晚于会议启动、重启后仍可查询，以及所需 API、权限/OAuth scopes、身份与会议实例标识。记录不可查询、查询延迟或会议结束后不可查询时的边界和兜底方案，供后续 session `running ↔ paused` 自动迁移设计使用。结论回链：普通会议无推送事件；采用 [poll_user.py](studies/meeting-events/poll_user.py) 用户身份链路（`list_by_no` 被拒回退 `user_active_meeting`），已实现于 [meeting_observer.py](advisor/src/advisor/meeting_observer.py)——查询失败/人员缺席一律 unknown 不伪造离会（[test_meeting_observer.py](advisor/tests/test_meeting_observer.py)）；剩余现场项（owner 离会后用户身份详情可查性、真实日程会议走查）见 TODO_STATEM_MACHINES SM-08 标注。

- [x] **T11 · advisor/STT 停机握手竞态**（2026-12-02 修复）：`RemoteSttSession` 改为 reader 独占接收，`close()` 发送 `stop` 后等待 reader 按序处理完尾部 `final` 并收到 `stopped`，超时/断连/发送失败返回明确 `StopResult`；ingest 仅在 STT 收尾成功后才 `mark_source_drained` 并回 `stopped`，失败回 `internal` 且不标 drained。方案与验收见 [docs/STT_SHUTDOWN_HANDSHAKE.md](docs/STT_SHUTDOWN_HANDSHAKE.md)、[test_stt_client.py](advisor/tests/test_stt_client.py)、[test_ingest.py](advisor/tests/test_ingest.py)。

- [ ] **T10 · 同一会议复用长期 OpenCode session（待技术验证）**：会议内多次判断复用同一 OpenCode session；先验证多轮上下文与工具结果、并发/取消/重试、重启恢复和长会话压缩，再确定进程隔离与契约迁移。讨论、职责边界和验收要点见 [docs/OPENCODE_MEETING_SESSION.md](docs/OPENCODE_MEETING_SESSION.md)。

- [ ] **T9 · 订阅者实名补全（bot 通讯录回写）（2026-11-13 立项，未实施）**：admin-site 订阅者列当前依赖 advisor 身份目录（CONTRACT_ADVISOR_API v1.4 §9.1），仅授权过/GUI 登录过的用户有实名，纯 IM 小B 显示 open_id。补全路径：bot 收到小B 消息/订阅指令时用 tenant_access_token 调飞书 contact API（`contact/v3/users/{open_id}`）解析 name/email，经 advisor 新内部端点回写身份目录（bot 仍无业务持久状态）。前置：自建应用后台开通 contact 读权限（现 docs/APP_PERMISSIONS_EVENTS.md 已验证清单内没有，需开通并真实验证）；注意 contact 权限的最小化选择与用户可见范围（通讯录可见性范围）限制。

- [x] **T8 · 移除 NSDP `off` 开关及遗留取数路径（2026-11-13 立项，2026-11-25 完成）**：noam 为 advisor 唯一生产取数形态，`off` 档不再提供。落地：advisor `--nsdp` choices 仅留 `noam|stub`；`scripts/local-up.sh` 删 `NSDP_MODE` 开关（固定 `--nsdp noam`）；`integrations/test_bed.py` 默认 `nsdp='stub'`。后续深挖把仅存于单测的 legacy 路径一并删除：`nsdp` 改为必填（无 `None` 判空），移除组织者面 NSDP 硬门、建会预取、`nsdp_hold` 挂起/补取/周期 DM（supervisor `_nsdp_maintenance` 系列）、`NsdpClient`/`StubNsdpClient`/`extract_clues` 及 `store.update_nsdp_material`/`set_nsdp_hold`/`create_session(nsdp_text)`；advisor 的 `NsdpService` 仅保留 NSDP/Jira 重新授权 DM。api 不再接收 `nsdp`；单测用 `tests/fakes.py::MockNsdp` 注入 supervisor。`nsdp_hold` 列/状态字段保留为兼容恒 `false`。注：`--nsdp noam|stub` 行为等价（gateway 受控工具负责实际取数），保留区分仅为部署意图与测试床标识。

- [x] **T7 · NSDP 取数稳定性与策略复核（2026-11-12 立项，2026-11-13 完成 f672e41）**：`noam nsdp info` 全量目录实测 33.7s～>60s（NSDP 后端/VPN 不稳时更糟），无线索会议的入会必走该回退并被 T4 的 fail-closed 拒绝（`nsdp_unavailable`）。已做缓解（0676a44 有线索只跑定向 releases、超时 60s 可配；52f69ef local-up `NSDP_MODE=off` 绕过）。决策与落地（2026-11-13）：① 采纳降级——nsdp_unavailable 不再拒绝入会，无材料建会 + supervisor 首个维护周期自动补取，token 验活移至首次取数（401→hold），契约 v1.2a 修订；② NsdpClient 成功结果 per-(token,clues) TTL 缓存 10 分钟（失败不缓存），有线索只跑定向 releases；③ 入会不再撞 nsdp_unavailable，话术问题随降级自然消失。测试 115→118 + bot 33→35 + e2e 适配。

- [x] **T6 · bot 慢指令改「立即回执 + 异步处理」（2026-11-12 立项，2026-11-13 完成 12fea26）**：入会含 NSDP 取数可近 40s+，bot 顺序 worker 期间阻塞后续消息（审批/其他指令排队），且长沉默诱发用户重发。改法：慢指令（入会先行）立即回「正在处理…」，advisor 调用挪后台线程，完成后主动发结果消息（发消息能力已有，outbox 同款）。协议面无约束（长连接接入无回复时限），属自身架构/UX 改进。范围集中在 `bot/service.py` 指令分发；注意幂等键（message_id 派生）与乱序回复（异步结果 vs 用户后续指令）的交互。

- [ ] **T6 · ASR 模型效率对比 benchmark（2026-11-12 立项，未实施）**：对已下载的多个 ASR 模型建统一效率评测 scaffold，两轮执行——R1 本机（macOS laptop）、R2 远程 Ubuntu server。指标：RTF、流式首字/尾字时延、模型加载时长、峰值内存、CPU 占用（server 侧含 GPU 如有）、并发退化、长会话稳定性；固定音频集与同一 harness 两轮一致，产出跨机对比报告。选址倾向 `asr-bench/` 独立模块（自带 venv/pyproject），与 `stt-server/` 只共享模型文件不共享代码；测试方案文字稿已对齐，随实施落盘为该模块 README/DESIGN。

- [ ] **T5 · gui 客户端（2026-11-12 立项，设计评审稿见 [gui/DESIGN.md](gui/DESIGN.md)）**：recorder 的图形分发形态——零参数采集上行 + 自动发现活跃会话。用户流程：飞书发「入会」→ 打开 GUI（首次：输服务器地址 + 链接登录）→ 单会话主页连接 → 状态监视 → 干净断开。已对齐决策：advisor 新增 `/gui/*` HTTPS 端点（第三对外入口，经现有反代）；链接登录走云端 device-flow，GUI 只持 device_token（设备凭据，user token 不出云，红线不破；登录兼完成日历授权托管）；PySide6 + 同进程 import recorder（TCC 权限归 GUI 一次授权，SCK helper 子进程不变）；主窗口为单会话连接监视器；意外返回多个会话时拒绝任意选择；采集中关窗=隐藏继续（无托盘）；非目标：GUI 入会/结束会议（仍走 bot）。**进展（2026-11-12）：G1–G5 完成**——契约回写（ADVISOR_API v1.2 §8 / AUTH v1.2 发现式登录 + `/authorize/status` / DEPLOYMENT v0.5 第三入口）；auth 实现（discovery 采纳 user_info 落 state，单测 39→48）；advisor GUI 面（`gui_devices` 表 schema v3 哈希存储、login/start·poll 一次性 device_code、sessions 含 recorder_command_args、draining 置 null、logout 幂等，单测 99→111）；gui 模块（无 Qt 核心 config/api/login/sessions + PySide6 壳设置/登录/单会话主页 + capture.py 复用 recorder 库 + 关窗隐藏继续 + 会话消失自动停，26+6 测试）；集成床 GUI e2e（真 advisor/auth 进程：登录→发现→推流→drained→排空→登出 401，integrations 16→17）。本地栈：local-up.sh 装 gui、LOCAL_TESTING.md §3a + schema v3 重置提示。**待办：G6a 命令行形态真实环境验收（用户登录/真会议）、G6b 打包 .app、G7 Windows。**

- [x] **T4 · NSDP 组织者 token 通道（2026-11-11 立项并完成）**：场景（已对齐）——NSDP token 仅属于组织者（小A）、仅用于 advisor 听会决策取数，与小A/小B 对话问答无关，小B 全程无感；组织者面全部指令前置硬门（无 token → 409 `authorization_required` NSDP 变体 + 一次性提交链接，每条指令都回新链接）；建会时 advisor 经 noam 子进程按材料线索（版本号/平台码）取版本计划入材料（兼作 token 隐式验活，NSDP 不可达 fail-closed 拒绝入会）；会中 401 → 删凭据 + `nsdp_hold` 挂起该会话全部模型决策 + outbox 周期 DM 小A（默认 5 分钟一条），重新提交后自动恢复。实现：auth v1.1（CONTRACT_AUTH §8：`/token-submissions/start`、HTTPS 表单 `/nsdp/submit`、`?provider=nsdp` 读、invalidate；state 一次性 10min、提交不验活、token 不进 IM/不回显）；advisor（`nsdp.py`、api 门 + prefetch、supervisor hold/nag/resume、schema v2 `sessions.nsdp_hold`）；bot（provider 话术）；test_bed `nsdp='stub'` 模式 + e2e `test_m1_s6_nsdp.py`。单测 auth 39 / advisor 99 / bot 33、integrations 16 全绿。

- [ ] **T3 · Jira OAuth 接入（2026-11-11 立项）**：jira.nioint.com 实测为 Jira DC 9.12.13（≥9.11，原生 OAuth 2.0 授权码 + PKCE，无需 oauth2-proxy/OAuth 1.0a）。前置：Jira 平台管理员注册 OAuth client（⚙️ 管理 → 应用 → OAuth 2.0；redirect URI 精确指向 auth 节点 HTTPS 回调；scopes 只读）。范围：auth 凭据记录加 jira provider（DC OAuth 无 refresh_token，不复用单飞刷新语义，过期 → 重发授权链接）；advisor/bot 复用 NSDP token 方案的凭据管道与授权提示（NSDP 先行，方案对齐中）；使用点以 `JIRA_URL`/`JIRA_TOKEN` 注入。

- [ ] **T2 · 闲聊/自由问答（待需求评审）**：与 v1 非目标（消息不进模型上下文）冲突；若要做需 REQUIREMENTS 变更评审（谁可聊、上下文边界、成本）。

- [x] **T1 · `会议列表` 指令（2026-11-11 立项并完成）**：小A 对 bot 发「会议列表」，bot 经 advisor 用其已授权的日历 token 列出近期会议（含 9 位会议号、时间、是否组织者、是否进行中），供直接复制入会。规则式实现，不进 LLM，不进入会议模型上下文。范围：advisor 新增 `GET /meetings`（复用 FeishuCalendarValidator 读日历），bot 新增指令解析与格式化回复。
