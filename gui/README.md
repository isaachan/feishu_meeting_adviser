# gui（会参谋采集客户端）

recorder 的图形分发形态：浏览器链接登录 → 单会话连接监视器。界面以 [图 4](design/monitor-concept.png) 为准；云端契约：CONTRACT_ADVISOR_API §8、CONTRACT_AUTH v1.2。

## 安装（命令行形态）

```sh
cd gui
python3 -m venv .venv
.venv/bin/pip install -e '.[dev]'   # 含 PySide6
# 采集能力（G5+）需要 recorder 包：
.venv/bin/pip install -e ../recorder
```

注意：`recorder` 不在 pyproject 依赖里（模块独立纪律的显式例外，见 DESIGN §3）——`capture.py` 延迟导入，未安装时登录与主页展示不受影响，仅无法连接。

## 运行

```sh
.venv/bin/python -m gui        # 或 .venv/bin/gui
```

首次运行默认连接 `http://meetingadvisor-admin.nioint.com`（免配置）→ 点击链接在浏览器完成飞书登录 → 之后直接进入单会话监视器。已保存旧默认地址的客户端会在启动时自动升级并重新登录；自定义地址仍可在设置中修改。主界面收缩为仅包住状态圆圈的小窗（约 120×120 客户区），无会话选择：灰色为无会话，红色为会话存在但连接断开，绿色“已入会”为连接正常，悬停可看状态文字。飞书静音时图标加斜杠，界面不显示音频采集文案。
网络请求遵循系统 HTTP/HTTPS 代理设置（loopback 地址除外），便于在公司代理环境中直连会参谋服务。
连接／断开也收在托盘菜单里。托盘菜单「设置」会打开独立的设置窗口，可修改服务器地址，并选择“发现会话后自动连接”（默认关闭）。换服务器地址会清除设备凭据并要求重新登录。自动连接每个会话只发起一次；暂停后不会自动重连。若服务返回多个会话，客户端拒绝任选一个连接。
最小化会收进系统托盘（macOS 为菜单栏图标），不占任务栏/程序坞。托盘图标颜色反映状态（灰/绿/红）；Windows 左键单击或双击恢复窗口，macOS 用菜单首项「打开会参谋」恢复，右键菜单提供连接/断开/设置/退出。首次收进托盘会提示一次。关闭窗口与退出仍沿用原语义：采集中 macOS 隐藏、Windows 拒绝关闭；空闲关闭即退出。
本机麦克风随连接固定启用，并跟随飞书会议静音状态；请按系统提示授权麦克风及屏幕录制权限。状态未知时不会打开本机麦克风。

## 打包

平台构建脚本与平台代码分离：`gui/macos/`、`gui/windows/` 只放构建脚本；共用的 PyInstaller 入口是 `gui/launcher.py`；平台差异（采集源、留存目录、关窗策略）集中在 `src/gui/platforms/`。

### 自动发布（GitHub Releases）

GUI 安装包通过 GitHub Releases 分发（仓库 public，下载无需登录）。发布由 `.github/workflows/gui-release.yml` 驱动：

1. 修改 `gui/pyproject.toml` 的 `project.version`，同时按需更新 `[tool.gui.release] min_supported`（不得高于 `version`），一并合入 `main`；
2. workflow 校验两个版本均为 `X.Y.Z` 且 `min_supported ≤ version`；检测到版本号变化（`gui-v<version>` 尚不存在）后，自动构建 Windows x64 与 macOS arm64 包；
3. 发布 `gui-v<version>` Release，附 `MeetingAdvisor-windows-x64-v<version>.exe`、`MeetingAdvisor-macos-arm64-v<version>.zip` 与 `latest.json`（含 sha256/size、`min_supported`、`notes_url`）。

客户端从 `releases/latest/download/latest.json` 检查更新；`min_supported` 同时被 advisor 用作强制升级门槛。

版本号未变则不会重复构建（同一版本已有 Release 会跳过）。也可在 Actions 中手动运行 `GUI release` workflow。下载页：<https://github.com/isaachan/feishu_meeting_adviser/releases>。

### macOS（.app）

在装有 Python 3.11+ 与 Xcode Command Line Tools（swiftc）的 Mac 上，从仓库任意位置运行：

```sh
sh gui/macos/build.sh
```

脚本建立独立虚拟环境、预编译 Swift helper（SCK 采集 + 静音检测）并运行 PyInstaller。结果为 `gui/dist/macos/MeetingAdvisor.app`（onedir，架构跟随构建机），以及可直接分发的 `gui/dist/macos/MeetingAdvisor-macos-<arch>.zip`（ditto 压缩，保留可执行位）。也可在 GitHub Actions 中手动运行 `macOS GUI build` workflow，下载产物。

使用稳定自签身份（默认 `MeetingAdvisor Self-Signed`）签名，保证 TCC 授权在自更新后仍归属同一应用；CI 从 Secrets 导入临时 keychain，缺签名材料时直接失败。本地首次构建可用 `sh gui/macos/make-signing-cert.sh` 生成证书后运行 `sh gui/macos/build.sh --require-signing`。仍不公证：首次运行请**右键打开**绕过 Gatekeeper 引导；TCC 授权（屏幕录制 = SCK 采集、麦克风 = 开 mic 时）一次授权长期有效。打包机无需在目标机安装任何依赖。

### Windows（.exe）

在 Windows x64 安装 Python 3.12 x64 后，从仓库根目录运行：

```powershell
powershell -ExecutionPolicy Bypass -File .\gui\windows\build.ps1
```

结果为 `gui\dist\windows\MeetingAdvisor\MeetingAdvisor-<yyyyMMdd-HHmmss>.exe`（单文件，时间戳默认取构建时刻）。构建、使用与验收细节见 [windows/README.md](windows/README.md)。也可在 GitHub Actions 中手动运行 `Windows GUI build` workflow。

采集中关窗的平台差异：macOS 隐藏窗口继续采集；Windows 拒绝关闭并提示先断开（`src/gui/platforms/`）。

## 升级

- **自动**：打包形态启动后及每 4 小时检查 GitHub `latest.json`；发现新版本会弹出推荐升级（可「稍后」，同一版本下次启动再提醒）。下载并校验完成后，托盘显示「重启以完成更新」，退出时完成替换。
- **强制**：advisor 判定客户端低于 `min_supported` 时返回 426；客户端停止会话/登录轮询并弹出不可关闭的对话框。采集中不会中断会议，采集结束后再弹。
- **手动兜底**：GitHub 不可达、下载校验失败或替换失败时，对话框提供「打开下载页」；也可直接下载对应平台安装包覆盖安装。macOS 替换失败会回滚并重新打开旧版本；Windows 改名失败会回滚，返回 `deferred` 时提示重新打开即可生效。

## 本地日志

GUI 只在本地写诊断日志，不上报远端。默认目录：

| 平台 | 路径 |
|---|---|
| macOS | `~/Library/Application Support/gui/logs/` |
| Windows | `%LOCALAPPDATA%\gui\logs\` |
| Linux/开发 | `~/.local/state/gui/logs/` |

- `gui.log`：启动/退出、登录与网络状态、采集起停及异常；每日滚动，保留 7 天。
- `gui-fatal.log`：原生崩溃（段错误/abort）时的线程栈（`faulthandler`）。
- 未捕获异常（主线程/工作线程）、Qt 警告与 critical 也写入 `gui.log`。
- 可用环境变量 `GUI_LOG_DIR` 覆盖目录，便于现场排障。
- 日志不记录设备凭据、请求头或请求体。

## 本地凭据

- `device_token`（设备凭据，非用户 OAuth token）：macOS Keychain / Windows Credential Manager（经 keyring）；无后端环境自动退化为内存。
- 用户 OAuth token 永不出云端（红线，见 CONTRACT_AUTH §1）。

## 开发

```sh
.venv/bin/python -m unittest discover -s tests   # 核心 headless + Qt offscreen 冒烟
.venv/bin/ruff check src tests
.venv/bin/pyright
```

- `config/api/login/sessions` 为无 Qt 核心逻辑，headless 可测。
- `app.py` + `ui/` 为 Qt 胶水；HTTP 调用在 worker 线程执行。
- 打包（.app / .exe）见 DESIGN §7，G6b 落地。
