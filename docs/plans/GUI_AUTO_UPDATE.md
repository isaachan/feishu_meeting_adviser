# GUI 自动版本检查与升级：方案

状态：2026-12-04 立项，方案已对齐，**未实施**。对应待办 [TODO.md](../../TODO.md) T25，任务拆解见 §5。上游设计：[gui/DESIGN.md](../../gui/DESIGN.md) §7（运行与分发形态）、[CONTRACT_ADVISOR_API.md](../contracts/CONTRACT_ADVISOR_API.md) §8（GUI 面）。

## 1. 背景与现状

GUI 客户端（PySide6 + PyInstaller）目前靠 GitHub Releases 手动分发：`.github/workflows/gui-release.yml` 在 `gui/pyproject.toml` 的 `project.version` 变化时自动构建并发布 `gui-v<version>`，附 `MeetingAdvisor-windows-x64-v<version>.exe`（onefile，约 66 MB）与 `MeetingAdvisor-macos-arm64-v<version>.zip`（onedir `.app`，约 42 MB）。仓库 public，下载免登录。

现状缺口：

- 客户端没有任何更新机制，`gui/DESIGN.md` §9 记为「v1 手动整包替换升级」。
- 运行时拿不到版本号。`011e837` 曾加 `--copy-metadata gui` 与 `gui.__version__`，`b82ec17` 因未被使用又删除。
- 发布物没有机器可读的清单（版本、校验和、强制策略）。
- 服务端不区分客户端版本，无法阻止低版本客户端继续使用。
- macOS 包不签名。PyInstaller 在 Apple Silicon 上由链接器自动 ad-hoc 签名，身份是每次构建都变的 cdhash。

规模前提：当前仅 2 个用户，未大规模开放。本方案不为旧版兼容、灰度或分批引入复杂度。

## 2. 目标与非目标

目标：

1. 客户端在启动、定时和手动触发时检查新版本；推荐升级由用户选择时机。
2. 强制升级由服务端硬保证：低于 `min_supported` 的客户端不能开始服务新会议，与客户端是否配合无关。
3. 升级后 macOS 的屏幕录制、麦克风授权保留。

非目标：

- 灰度、分批、按用户定向。
- advisor 镜像二进制或下发清单。
- 自动回滚（回滚即发旧包）。
- 客户端版本分布统计。
- v0.1.5 被拒时的友好提示（它不认识 426，只会显示离线）。
- ingest 面版本门（进行中的采集不中断）。
- 后台预下载（可选增强，本期不做）。
- 防篡改客户端（版本头是客户端自报）。

## 3. 已对齐决策

| # | 决策 | 结论 | 理由 |
|---|---|---|---|
| 1 | 强制策略的表达与控制时机 | `gui/pyproject.toml` 增加 `[tool.gui.release] min_supported`，release manager 在 bump 版本时指定，且只在 bump 时变更 | 单一来源，客户端清单与服务端都读它；单独改策略会触发 release-tag skill 的「模块有改动必须 bump」 |
| 2 | 硬保证的来源 | advisor 对全部 `/gui/*` 校验 `X-Client-Version`，低于 `min_supported` 返回 `426 upgrade_required` | 客户端弹窗是配合式的：连不上 GitHub、更新器出错、用户杀进程都挡不住 |
| 3 | 清单与二进制托管 | GitHub 静态文件 `latest.json`，不用 `api.github.com` | 匿名 API 限额 60 次/时/IP，静态直链无限额 |
| 4 | 服务端如何得知 `min_supported` | 启动时读部署 commit 里的 `gui/pyproject.toml` | 服务器不能访问 GitHub Release（见 TODO T20）；prod 是完整 git checkout（`scripts/prod-run.sh` 用 `git rev-parse HEAD`） |
| 5 | 采集中遇到强制升级 | 延后到本次采集结束，期间禁止发起新采集 | 不中断会议 |
| 6 | 无法原地替换 | 下载后打开所在目录，并给出手动替换说明 | 安装目录只读、App Translocation 等场景无法自动完成 |
| 7 | macOS TCC | 构建时用稳定的自签证书 codesign（非 Apple 证书、不公证） | 升级后授权保留；Gatekeeper 行为不变 |
| 8 | 检查时机与「稍后」 | 启动 + 每 4 小时 + 手动；「稍后」= 同一版本下次启动再提醒，强制不受其影响 | — |

版本规则（版本串统一为 `X.Y.Z`）：`当前 < min_supported` → 强制；`min_supported ≤ 当前 < version` → 推荐；`当前 ≥ version` → 无更新。

## 4. 方案

### 4.1 发布侧：清单与策略

`gui/pyproject.toml`（`min_supported` 与 `project.version` 在同一次 commit 中修改）：

```toml
[project]
version = "0.1.6"

[tool.gui.release]
min_supported = "0.1.6"
```

`gui-release.yml` 的 `check` job 读出两个版本并校验：均为 `X.Y.Z` 纯数字格式，且 `min_supported ≤ version`。不满足则 job 失败并写明原因，防止手误把所有人锁死。`release` job 发布时额外上传 `latest.json`，sha256 与 size 在 ubuntu runner 上对下载到的 artifact 用 `sha256sum` / `stat -c %s` 计算：

```json
{
  "version": "0.1.6",
  "min_supported": "0.1.6",
  "notes_url": "https://github.com/isaachan/feishu_meeting_adviser/releases/tag/gui-v0.1.6",
  "published_at": "2026-12-05T03:00:00+08:00",
  "assets": {
    "macos-arm64": {
      "name": "MeetingAdvisor-macos-arm64-v0.1.6.zip",
      "url": "https://github.com/isaachan/feishu_meeting_adviser/releases/download/gui-v0.1.6/MeetingAdvisor-macos-arm64-v0.1.6.zip",
      "sha256": "…",
      "size": 41584830
    },
    "windows-x64": {
      "name": "MeetingAdvisor-windows-x64-v0.1.6.exe",
      "url": "https://github.com/isaachan/feishu_meeting_adviser/releases/download/gui-v0.1.6/MeetingAdvisor-windows-x64-v0.1.6.exe",
      "sha256": "…",
      "size": 66479060
    }
  }
}
```

客户端通过固定地址取清单，它始终指向最新的非预发布 release：`https://github.com/isaachan/feishu_meeting_adviser/releases/latest/download/latest.json`。仓库只发 GUI release。

不做「发版后用 gh 改清单」：服务端只认部署的 commit，绕过 git 的改动会造成客户端强制而服务端不拦，不再是硬保证。

### 4.2 服务端强制（advisor 版本门）

契约 `CONTRACT_ADVISOR_API` §8 升到 v2.14，属 additive：

- 所有 `/gui/*` 请求携带 `X-Client-Version: X.Y.Z`。
- 新增 `426 upgrade_required`，错误体沿用通用格式并附 `min_supported`：

```json
{"error": {"code": "upgrade_required", "message": "client version 0.1.5 is below minimum 0.1.6", "min_supported": "0.1.6"}}
```

- 客户端收到后进入强制升级，不得当作离线或 `bad_token`。

服务端规则：

- `min_supported` 未配置则不校验（本地与 `integrations/` 测试床需要）。
- 无版本头或无法解析按 `0.0.0`。
- 显式传入 policy 路径但文件不存在、或 `min_supported` 格式非法，advisor 启动即报错，避免「以为强制已生效实际没有」。`[tool.gui.release]` 缺失或为空则不校验。
- 作用范围仅 `/gui/*` 四个端点（login/start、login/poll、sessions、logout）。ingest（CONTRACT_RECORDER_STREAM）不设门，device_token 不吊销。

保证的准确边界：强制生效后，低版本客户端不能登录、列表、拿到采集参数，即不能开始服务任何新会议；进行中的采集不中断。

接线：`advisor serve` 增加 `--gui-policy <pyproject 路径>`；`scripts/prod-run.sh` 与 `scripts/local-up.sh` 的 advisor 行指向仓库内 `gui/pyproject.toml`。advisor 只把该文件当数据读取（tomllib），不导入 gui 源码。`/gui/sessions` 在访问日志静默清单中，拒绝时须显式打 warning（含 client_version 与 min_supported）。

### 4.3 客户端：检查、决策与状态机

检查时机：启动后（事件循环起来后触发，不阻塞 `do_boot`）、每 4 小时、托盘手动。开发形态（`python -m gui`，非 frozen）不自动检查。清单请求复用 `gui/src/gui/api.py` 的 `_opener_for`：远程主机走系统代理，loopback 直连（笔记本在公司代理后，见 `f597ddc`）。

决策函数为纯函数，优先级从高到低：

1. 服务端 426 给出的 `min_supported` 高于当前版本 → 强制。这是权威来源，不依赖 GitHub。
2. 清单的 `min_supported` 高于当前版本 → 强制。
3. 清单的 `version` 高于当前版本 → 推荐。
4. 其余 → 无更新。版本串解析失败按无法比较处理：不提示、不强制。

状态机：

```text
idle → available(recommended | forced) → downloading → ready → applying → done
                                                   ↘ failed（回到 available，可重试或手动兜底）
```

- **推荐升级**：非阻塞提示（立即更新 / 稍后 / 查看详情）。采集中不弹，采集结束后再提示。「稍后」记录被推迟的版本号，同一版本下次启动才再提醒；强制不受其影响。
- **强制升级**：模态且不可关闭的对话框，只有「立即更新」「退出」。采集中只置 pending，`do_start_capture` 拒绝新采集并提示，采集结束后进入对话框。强制状态下停掉会话轮询，避免每 5 秒重复 426。GitHub 不可达或下载失败时显示「需升级到 ≥ X」、「打开下载页」（浏览器打开发布页）和联系人，没有「稍后」。
- **下载与缓存**：后台线程下载到 `platforms.update_root()`（与现有 `capture_root()` / `log_root()` 同款分发，三个平台模块都要实现；macOS `~/Library/Application Support/gui/updates/`，Windows `%LOCALAPPDATA%\gui\updates\`）。流式写 `.part`，校验 size 与 sha256 后原子改名，失败删 `.part`；启动时清理残留 `.part` 与旧包。
- **426 的客户端处理**：`do_poll_sessions` 现在把非 `bad_token` 的 `ApiError` 一律当离线，需单独识别 `upgrade_required`，不进离线、不清 token；`_start_login`、`do_login_tick` 同理。Controller 新增状态 `update_required`。
- **应用更新**：「重启以完成更新」复用现有退出路径 `_request_quit()`（采集中先确认停止）→ `installer.apply()` → `_close_and_quit()`；apply 失败回到失败态并走手动兜底。

### 4.4 客户端：替换安装器

公共接口 `platforms.installer()`：`can_apply(archive)` 与 `apply(archive)`（调用后应用退出）。

macOS（onedir `.app` 不能在运行中替换：Qt 插件与 `.so` 懒加载会崩）：

- 由 `sys.executable` 定位当前 `.app`。
- 不能原地的情形：非 frozen；路径落在 App Translocation 的随机目录下，或 bundle 带 quarantine 属性；安装目录不可写。
- `apply` 把 helper 脚本写到临时目录并脱离启动（`start_new_session=True`）：等当前 PID 退出（上限 60 秒）→ 旧 `.app` 改名 `.bak` → `ditto -x -k` 解压到安装目录 → 成功删 `.bak`，失败把 `.bak` 移回 → `open` 新 `.app` 路径。helper 输出追加到 `gui.log`。

Windows（onefile exe 运行中可改名、不可覆盖）：

- `apply`：下载的 exe 复制为同目录 `MeetingAdvisor.new` → 当前 exe 改名 `MeetingAdvisor.old`（已存在则先删）→ `.new` 改为正式名 → `Popen` 启动新 exe → 退出。新进程启动时（`launcher.py`）删除同目录残留 `MeetingAdvisor.old`。
- 目录不可写走手动兜底。

手动兜底：`QDesktopServices` 打开下载目录，提示「用新包替换旧包后重新打开」。

平台模块保持现有约定：平台专属导入放在函数内（CI 在 Linux 上导入该包）。

### 4.5 macOS 自签名（TCC）

TCC（Transparency, Consent, and Control）是 macOS 的隐私权限系统。会参谋用到屏幕录制（SCK 采集）与麦克风（本机 mic）两项授权。TCC 按 app 的代码签名身份记录授权：ad-hoc 签名的身份是 cdhash，每次构建都变，升级后的 app 会被当成另一个 app，需要重新授权。

做法：

- `gui/macos/build.sh` 给 PyInstaller 加 `--osx-bundle-identifier`（固定值，实施时确定并写入 DESIGN）。
- 在 PyInstaller 与 PlistBuddy 修改之后执行 `codesign --force --deep --sign "$MACOS_SIGNING_IDENTITY"`，再 `codesign --verify --deep --strict`。未设置 identity 时跳过，本地无证书也能构建。
- workflow 的 macOS job 从 Secrets 导入 p12 到临时 keychain，构建后清理。
- 新增 `gui/macos/make-signing-cert.sh`：用 openssl 生成自签代码签名证书并导出 p12，产物放仓库外。Secrets 名称：`MACOS_SIGNING_P12_BASE64`、`MACOS_SIGNING_PASSWORD`、`MACOS_SIGNING_IDENTITY`（仓库当前没有任何 Secret）。

代价与边界：自签证书不是 Apple 签发的，不公证，Gatekeeper 行为与现在相同（右键打开）。从 ad-hoc 的 0.1.5 切到自签名版本时身份变一次，需重新授权屏幕录制和麦克风各一次，之后稳定。`codesign --deep` 与 PyInstaller 内嵌框架的兼容性以真机结果为准，有问题改为由内向外逐层签名。

## 5. 任务拆解（每项一个 commit，commit 前跑全量测试）

`gui`、`advisor` 的版本 bump 统一放最后一个 commit：`gui/pyproject.toml` 的版本一变 CI 就会发布，半成品会被当成正式版，而 release 推送后不删不改。

**A · 发布侧**

| # | 任务 | 要点 | 验收 |
|---|---|---|---|
| A1 | `latest.json` 清单 | `release` job 按 §4.1 生成并上传 | `releases/latest/download/latest.json` 匿名可下载，sha256 与资产一致 |
| A2 | 策略与校验 | `gui/pyproject.toml` 加 `[tool.gui.release] min_supported`；`check` job 校验格式与 `min_supported ≤ version`，通过后作为 output 传给 `release` job | `min_supported > version` 时 workflow 失败并写明原因 |
| A3 | 运行时版本 | 恢复 `011e837`：两端构建加 `--copy-metadata gui`，`gui/src/gui/__init__.py` 恢复 `__version__`（开发态直读 `pyproject.toml`，否则 `importlib.metadata.version('gui')`） | 冻结包内能取到正确版本 |
| A4 | macOS 自签名 | 按 §4.5 | 连续两个构建的 `codesign -d -r-` designated requirement 相同 |

**B · 客户端核心**（headless，可单测）

| # | 任务 | 要点 |
|---|---|---|
| B1 | `gui/src/gui/version.py` | `parse()` 只接受 `X.Y.Z` 与比较；解析失败按无法比较处理 |
| B2 | `gui/src/gui/update_client.py` | `fetch_manifest()` 拉清单并校验字段，按 `sys.platform` + `platform.machine()` 选本平台资产（没有则视为无更新）；`download()` 按 §4.3 |
| B3 | `gui/src/gui/update.py` | 状态机与决策函数；缓存目录 `platforms.update_root()`；`config.py` 增加「已推迟的版本号」键 |
| B4 | `gui/src/gui/platforms/` 替换安装器 | 按 §4.4 实现 macos / windows / generic 三个模块 |

**C · 客户端 UI**

| # | 任务 | 要点 |
|---|---|---|
| C1 | `api.py` | 所有 `/gui/*` 请求带 `X-Client-Version`；`ApiError` 增加额外字段（至少 `min_supported`），由 `_http_error` 解析 |
| C2 | `app.py` Controller | 新增状态 `update_required`；sessions、login start、login poll 三处识别 426；采集中延后；强制状态下停会话轮询 |
| C3 | `ui/tray.py` | 菜单项随状态切换（有新版本 / 正在下载更新 / 重启以完成更新），另有「检查更新」「关于」；新增对应信号 |
| C4 | 对话框（`ui/pages.py` 或新建 `ui/update.py`） | 推荐对话框、强制对话框、下载进度条 |
| C5 | 应用更新（`MainWindow`） | 复用 `_request_quit()` → `installer.apply()` → `_close_and_quit()`；失败走手动兜底 |

**D · advisor 版本门**

| # | 任务 | 要点 |
|---|---|---|
| D1 | 契约 `CONTRACT_ADVISOR_API` §8 → v2.14 | 请求头、426 与错误体、规则、来源、作用范围；§8.5 风险表加「版本头为客户端自报，对内部受信客户端有效，不防篡改」；§10 版本记录追加 |
| D2 | `advisor/src/advisor/__main__.py`、`api.py` | `serve` 增加 `--gui-policy`；分发 `/gui/*` 四个端点前统一校验；拒绝时显式打 warning；启动日志打印生效的 `min_supported` |
| D3 | 接线 | `scripts/prod-run.sh`、`scripts/local-up.sh` 的 advisor 行追加 `--gui-policy`；`integrations/test_deploy_scripts.py` 受影响断言同步 |
| D4 | 测试 | `advisor/tests/`：版本比较、无头、非法头、未配置不生效、文件缺失或格式非法时启动报错、四个 `/gui/*` 均返回 426 且错误体含 `min_supported`、非 `/gui/*` 不受影响。`integrations/` 用 `TestBed(extra_advisor_args=[...])` 传一个 `min_supported` 很高的临时 policy 断言 426；现有 `test_gui_e2e.py` 不传 policy，保持通过 |

**E · 文档**

| # | 任务 | 要点 |
|---|---|---|
| E1 | `gui/DESIGN.md` | §2 决策表追加本次决策；§6 增补更新交互；§7 分发形态改为自签名 + `latest.json` + 自更新；§8 任务表追加 G9；§9 风险表把「v1 手动整包替换升级」换成本次风险 |
| E2 | `gui/README.md`、`gui/windows/README.md` | 发版步骤、签名说明、升级说明（自动 / 手动 / 强制的表现与手动兜底） |
| E3 | `docs/DEPLOYMENT.md` | advisor 新参数 `--gui-policy`；强制生效依赖服务端部署，重启 advisor 前需确认无活跃或排空中的会议；反代需透传 `X-Client-Version` 与 426 |

**F · 测试与验收**

| # | 任务 | 要点 |
|---|---|---|
| F1 | 单测 | 清单解析与决策矩阵、sha256 / size 不符、状态迁移、「稍后」、残留清理、请求头与 426 解析 |
| F2 | 替换逻辑 | 临时目录 + 假 `.app` / 假 exe + 注入命令执行器，验证等待、备份、替换、回滚；Windows 改名序列放进 CI 全平台可测的纯函数 |
| F3 | Qt offscreen 冒烟 | 菜单项随状态变化、对话框按钮与信号、强制对话框不可关闭 |
| F4 | 真机验收 | 见 §7.2 |
| F5 | 回归 | `quality.yml` 的 gui / advisor 与 integration 作业全绿；按 release-tag skill 跑本地全量 |

## 6. 上线步骤（一次性）

1. release manager 运行 `gui/macos/make-signing-cert.sh`，把 p12（base64）、密码、证书标识上传为三个 GitHub Secrets。私钥不进仓库。
2. 全部任务合入。最后一个 commit 把 `gui` 升到 0.1.6 并设 `min_supported = "0.1.6"`，同时 bump `advisor`。
3. CI 发布 `gui-v0.1.6`，核对 `latest.json` 的 sha256 与资产一致。
4. 部署服务端，版本门生效。此后 v0.1.5 的连接会被拒，且只显示离线。
5. 两台机器手动安装 0.1.6，重新授权屏幕录制和麦克风各一次。
6. 之后每个版本：bump 版本并设 `min_supported` → CI 自动发布 → 客户端自动升级。要让强制生效必须部署服务端。

## 7. 验收

### 7.1 自动化

- 单测（gui、advisor）：见 F1、D4。
- 替换逻辑：见 F2。
- Qt offscreen 冒烟：见 F3。
- 回归：`quality.yml` 全绿；按 release-tag skill 跑本地全量。

### 7.2 真机（需 release manager 配合，两台机器）

1. 网络：两台笔记本经系统代理能访问 `github.com` 与 release 资源 CDN，能下载 `latest.json`。
2. TCC（选自签名的验证点）：自签名构建连发两版，升级后屏幕录制、麦克风授权保留；Keychain 里的 device_token 保留，不需重新登录。
3. macOS：从「应用程序」安装的 `.app` 自动升级成功且不弹 Gatekeeper；从「下载」直接运行、`/Applications` 不可写时走手动兜底。
4. Windows：自动升级成功、`.old` 被清理、Defender 不误报；目录不可写走手动兜底。
5. 强制：发布 `min_supported` 高于当前版本并部署服务端后，采集中不中断，采集结束后弹强制对话框且无法再连接；断开 GitHub 时显示兜底链接。
6. 异常：断网、坏包、下载中断后重启客户端可重试。

## 8. 风险与注意事项

- 强制生效的前提是服务端部署了含对应 `min_supported` 的 commit。只发客户端不部署服务端，强制只是客户端配合式的。
- 被强制且连不上 GitHub 的笔记本只能手动处理（2 个用户可接受）。
- 版本 bump 必须是最后一个 commit，理由见 §5。
- 反代需透传 `X-Client-Version` 与 426 状态码，部署时顺手验证。
