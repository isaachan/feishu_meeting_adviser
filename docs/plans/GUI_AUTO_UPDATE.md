# GUI 自动版本检查与升级：方案

状态：2026-12-04 立项，方案已对齐，**未实施**；2026-12-04 按评审意见修订（§3 #9–#10、§4.2–§4.4、§5、§6、§7.2、§8），同日二次评审修订（契约版本号、Windows 交接失败回滚、CI 强制签名），三次评审修订（`commit()` 三态语义、macOS 手动构建签名接线、若干验收项）。对应待办 [TODO.md](../../TODO.md) T25，任务拆解见 §5。上游设计：[gui/DESIGN.md](../../gui/DESIGN.md) §7（运行与分发形态）、[CONTRACT_ADVISOR_API.md](../contracts/CONTRACT_ADVISOR_API.md) §8（GUI 面）。

> **2026-12-05 起随 [GUI_SERVER_SPLIT](GUI_SERVER_SPLIT.md) 调整**：GUI/recorder 已迁至独立仓 [meetingadvisor-client](https://github.com/isaachan/meetingadvisor-client)，`min_supported` 不再来自客户端 `gui/pyproject.toml`，改由服务端 `--gui-min-supported`/`GUI_MIN_SUPPORTED` 配置；`latest.json` 不再承载 `min_supported`，强制升级只认服务端 426。下文历史表述与 `gui/...` 路径保留作决策记录。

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
| 5 | 采集中遇到强制升级 | 延后到本次采集结束，期间禁止发起新采集；首次收到 426 即停会话轮询，采集继续 | 不中断会议，也不再重复请求 |
| 6 | 无法原地替换 | 下载后打开所在目录，并给出手动替换说明 | 安装目录只读、App Translocation 等场景无法自动完成 |
| 7 | macOS TCC | 构建时用稳定的自签证书 codesign（非 Apple 证书、不公证） | 升级后授权保留；Gatekeeper 行为不变 |
| 8 | 检查时机与「稍后」 | 启动 + 每 4 小时 + 手动；「稍后」= 同一版本下次启动再提醒，强制不受其影响 | — |
| 9 | 更新交接与退出 | 安装器只负责交接，不负责退出；`commit()` 只在应用唯一的 `app.quit()` 调用点 `_close_and_quit()` 执行；任一步失败先回滚到交接前的文件状态 | `_request_quit()` 在采集中返回 `False` 并异步停采集，紧跟交接会在采集未停时启动新实例；Windows 两步改名之间失败会让运行路径上没有 exe |
| 10 | 426 的服务端日志 | 版本门内自行回复，不经通用错误日志；按 `client_version` 去重，首次 WARNING、之后 DEBUG | 通用 `ApiError` 路径对每个错误打 WARNING；v0.1.5 收到 426 后仍每 5–10 秒轮询且无法自停 |
| 11 | CI 签名 | CI 构建带 `--require-signing`，缺 Secret 直接失败；本地无 identity 可跳过 | 漏配一次 Secret 就发出 cdhash 签名的版本，升级后 TCC 全丢且没有报错 |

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

契约 `CONTRACT_ADVISOR_API` §8 升一个次版本号，属 additive。版本号取实现时的下一个可用号，不在方案里写死：落笔时契约已是 v2.14（§12 官网公开统计），所以届时至少是 v2.15。变更内容：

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

接线：`advisor serve` 增加 `--gui-policy <pyproject 路径>`；`scripts/prod-run.sh` 与 `scripts/local-up.sh` 的 advisor 行指向仓库内 `gui/pyproject.toml`。advisor 只把该文件当数据读取（tomllib），不导入 gui 源码。

426 的日志：版本门自行回复并记录，不进入通用的 `ApiError` 处理路径。现状是该路径对每个错误都打一条 WARNING（`advisor/src/advisor/api.py:937`），而访问日志静默清单（`api.py:927-934`）只管成功的请求。v0.1.5 收到 426 后仍按原节奏轮询（采集中 5 秒、空闲 10 秒、登录页 2.5 秒）且无法自停，逐条打 WARNING 会重演 [2026-12-01 的日志刷屏事故](INCIDENT_2026-12-01_advisor-log-bot-polling-noise.md)。规则：按 `client_version` 去重，每个进程内每个 `client_version` 首次拒绝打一条 WARNING（含路径、client_version、min_supported），之后降为 DEBUG。

### 4.3 客户端：检查、决策与状态机

检查时机：启动后（事件循环起来后触发，不阻塞 `do_boot`）、每 4 小时、托盘手动。开发形态（`python -m gui`，非 frozen）不自动检查。清单请求复用 `gui/src/gui/api.py` 的 `_opener_for`：远程主机走系统代理，loopback 直连（笔记本在公司代理后，见 `f597ddc`）。

决策函数为纯函数，优先级从高到低：

1. 服务端 426 给出的 `min_supported` 高于当前版本 → 强制。这是权威来源，不依赖 GitHub。
2. 清单的 `min_supported` 高于当前版本 → 强制。
3. 清单的 `version` 高于当前版本 → 推荐。
4. 其余 → 无更新。版本串解析失败按无法比较处理：不提示、不强制。

状态：`idle` → `available(recommended | forced)` → `downloading` → `ready`（已下载、校验且 `prepare()` 成功，等待用户重启）。任一步失败进入 `failed`，回到 `available` 可重试；不能原地替换则转手动兜底。交接（`commit()`）发生在进程退出前，不是状态机里的状态。

- **线程模型**：清单检查、下载、校验、`prepare()` 全部在更新器专属线程执行，不经 `Controller.run_async`（`app.py:294`，用单把 `_worker_lock` 串行所有后台任务，长下载会阻塞会话轮询和登录轮询）。更新器线程不直接改 Controller 状态，结果经 queued 信号回到 UI 线程，与现有 worker 的做法一致。
- **推荐升级**：非阻塞提示（立即更新 / 稍后 / 查看详情）。采集中不弹，采集结束后再提示。「稍后」记录被推迟的版本号，同一版本下次启动才再提醒；强制不受其影响。
- **强制升级**：模态且不可关闭的对话框，只有「立即更新」「退出」。首次收到 426 立即停掉会话和登录轮询，采集继续；采集中只置 pending，采集结束后进入对话框。无论是否正在采集，`do_start_capture` 在强制 pending 或 `state == 'update_required'` 时一律拒绝新采集并提示，防止托盘「连接」绕过。停轮询期间，会话联动（会话 paused 或 ended 时停采集）由 ingest 下发的 `session_paused` / `session_ended` 兜底。GitHub 不可达或下载失败时显示「需升级到 ≥ X」、「打开下载页」（浏览器打开发布页）和联系人，没有「稍后」。
- **采集结束的收尾**：`poll_capture_stats` 现在在采集结束时只要持有 token 就进 `listing`（`app.py:273`），会吞掉采集期间挂起的强制态。改为先消费 pending：有强制 pending 则进 `update_required` 并弹强制对话框，有推荐 pending 则提示推荐升级，否则才进 `listing`。`_on_page_changed('update_required')` 停掉会话与登录定时器；`_on_capture_finished` 末尾的 `_poll_sessions()`（`app.py:563`）在强制态不再调用。
- **下载与缓存**：更新器线程下载到 `platforms.update_root()`（与现有 `capture_root()` / `log_root()` 同款分发，三个平台模块都要实现；macOS `~/Library/Application Support/gui/updates/`，Windows `%LOCALAPPDATA%\gui\updates\`）。流式写 `.part`，校验 size 与 sha256 后原子改名，失败删 `.part`；启动时清理残留 `.part` 与旧包。
- **426 的客户端处理**：识别点共三处，缺一不可。Controller 新增状态 `update_required`。
  1. `do_poll_sessions()`，对应 `/gui/sessions`。现在把非 `bad_token` 的 `ApiError` 一律当离线，需单独识别 `upgrade_required`：不进离线、不清 token，进入强制态。
  2. `LoginFlow.tick()`，对应 `/gui/login/poll`。现在对未知 `ApiError` 直接 `raise`（`login.py:45`），异常在 `run_async` 里被吞，登录页停在最后一条状态并每 2.5 秒重复请求。改为把 `upgrade_required` 映射成终态事件 `{'state': 'upgrade_required', 'min_supported': …}` 并清空 `_device_code`；`do_login_tick` 收到该事件进入强制态。清空后 `in_progress` 为假，后续 tick 自动空转。
  3. `_start_login()`，对应 `/gui/login/start`。先于「离线」分支识别 `upgrade_required`。boot、换地址、刷新登录链接、登出、`bad_token` 五条路径都经过它，改这一处即可。

  `/gui/logout` 的 426 可忽略，`do_logout` 本来就吞掉所有 `ApiError`。
- **应用更新**：安装器不负责退出，退出只由应用负责。
  - `prepare(archive)` 在下载校验通过后、进入 `ready` 之前执行：可原地性检查、暂存文件、生成 helper。失败当场转手动兜底，应用照常运行。
  - 「重启以完成更新」按钮置 `_apply_pending` 标志后调用 `_request_quit()`。返回 `True`（未采集中）时直接调用 `_close_and_quit()`。采集中它会弹确认框：用户同意则返回 `False` 并异步停采集，由 `_poll_quit` 走到 `_close_and_quit()`；用户拒绝同样返回 `False`。所以返回 `False` 后要看 `_quit_pending`：为真表示已确认、等待采集停完，标志保留；为假表示用户取消，清掉标志。
  - `_close_and_quit()`（`app.py:474`，唯一的 `app.quit()` 调用点）只在 `_apply_pending` 为真时于 `quit` 之前执行 `commit()`；普通退出不碰安装器。`commit()` 的三种结果分开处理：`applied`（交接完成）清标志并 `app.quit()`；`deferred`（Windows ③ 拉起新进程失败，但磁盘已是新版本）清标志、不退出、提示「更新已就绪，重新打开后生效」；抛错（①② 失败，已回滚到交接前状态，见 §4.4）清标志、不退出、转手动兜底。`_poll_quit` 的 6 秒上限到时会照常进入 `_close_and_quit()`，交接照常进行。
  - 空闲时关窗不带标志，不会触发更新。

### 4.4 客户端：替换安装器

公共接口 `platforms.installer()`：`prepare(archive)` 与 `commit()`。安装器只负责交接，不负责退出，退出由应用的 `_close_and_quit()` 完成（见 §4.3）。两个平台共用一条规则：新版本落到当前运行文件的路径和名字，与下载资产名无关；资产名只用于下载缓存。另一条共用规则：安装器必须保证失败后原路径上仍有可启动的版本。macOS 由 helper 在应用退出后执行替换，失败时回滚并重新打开旧 `.app`（此时 `commit()` 早已返回 `applied`，错误不回到 GUI）；Windows 在 `commit()` 内同步改名，①② 失败先回滚再抛错，③ 失败返回 `deferred`。

macOS（onedir `.app` 不能在运行中替换：Qt 插件与 `.so` 懒加载会崩）：

- 由 `sys.executable` 定位当前 `.app`。
- 不能原地的情形：非 frozen；路径落在 App Translocation 的随机目录下，或 bundle 带 quarantine 属性；安装目录不可写。
- `prepare()` 生成 helper 脚本并写到临时目录。`commit()` 以脱离方式启动它（`start_new_session=True`）：等当前 PID 退出（上限 60 秒）→ 旧 `.app` 改名 `<目录名>.bak` → `ditto -x -k` 解压到安装目录，并把解出的 bundle 改成当前的目录名 → 成功删 `.bak` 并 `open` 新 `.app` 路径。任一步失败则回滚：先删掉解出的半成品 bundle，再把 `.bak` 移回原目录名，然后 `open` 恢复后的 `.app`。helper 输出追加到 `gui.log`。

Windows（onefile exe 运行中可改名、不可覆盖）：

- 命名：当前运行文件即 `sys.executable`（onefile 下是外层 exe，不是解压目录里的副本）。用户可能保留资产名 `MeetingAdvisor-windows-x64-v0.1.5.exe`，也可能改过名。暂存文件由它派生：`<当前文件名>.new`、`<当前文件名>.old`，同目录。
- `prepare()`：把下载的 exe 复制为 `<当前文件名>.new`。
- `commit()` 分三步：① 当前 exe 改名 `.old`（已存在则先删）；② `.new` 改回当前文件名；③ `Popen` 启动新 exe。三步都成功后返回，由应用退出。
- 失败处理按步分开，保证失败后原路径上仍有可启动的 exe：
  - ① 失败：什么都没变。删掉 `.new`，报错并转手动兜底，应用照常运行。
  - ② 失败：此时运行路径上没有 exe，必须回滚。把 `.old` 改回当前文件名，`.new` 保留供排查，报错并转手动兜底，应用照常运行。若回滚本身也失败，不退出，弹模态错误框给出两个确切路径让用户手动改回；此时进程仍从改名后的 `.old` 运行，用户还有机会修复。
  - ③ 失败：磁盘状态已经正确，当前路径就是新版本，不回滚。`commit()` 不抛错而返回 `deferred`，由调用方提示「更新已就绪，重新打开后生效」；`.old` 留到下次启动清理。调用方此时必须清掉 `_apply_pending`，避免下次退出重复交接（第二次 ② 会因 `.new` 不在了而失败）。

  ② 并不罕见：Defender 若在 `prepare()` 之后隔离了 `.new`，改名就会失败。
- 清理（`launcher.py`，仅 frozen + Windows 生效）：启动时若存在 `.new` 一律删除，那是上次中途失败的残留；若存在 `.old` 则删除并最多重试 15 秒，因为 onefile 的外层 bootloader 在子进程退出后还要清理临时目录，期间 `.old` 仍被占用。
- 目录不可写走手动兜底。

手动兜底：`QDesktopServices` 打开下载目录，提示「用新包替换旧包后重新打开」。

平台模块保持现有约定：平台专属导入放在函数内（CI 在 Linux 上导入该包）。

### 4.5 macOS 自签名（TCC）

TCC（Transparency, Consent, and Control）是 macOS 的隐私权限系统。会参谋用到屏幕录制（SCK 采集）与麦克风（本机 mic）两项授权。TCC 按 app 的代码签名身份记录授权：ad-hoc 签名的身份是 cdhash，每次构建都变，升级后的 app 会被当成另一个 app，需要重新授权。

做法：

- `gui/macos/build.sh` 给 PyInstaller 加 `--osx-bundle-identifier`（固定值，实施时确定并写入 DESIGN）。
- 在 PyInstaller 与 PlistBuddy 修改之后执行 `codesign --force --deep --sign "$MACOS_SIGNING_IDENTITY"`，再 `codesign --verify --deep --strict`。
- `build.sh` 增加显式参数 `--require-signing`。不带该参数且未设置 identity 时跳过签名并打一行醒目日志，本地无证书也能构建；带该参数时未设置 identity 直接构建失败。带该参数时签名后多做一步断言：`codesign -dvv` 的输出必须含 `Authority=`。ad-hoc 签名没有这一行，即使 identity 被误配成 `-` 也过不了。
- `gui-release.yml` 的 macOS job 从 Secrets 导入 p12 到临时 keychain，构建后清理，并传 `--require-signing`：漏配 Secret 时发版直接失败，不会悄悄发出 cdhash 签名的版本。`gui-macos-build.yml`（手动触发的构建）也**同样导入 p12、构建后清理**并传该参数：它的产物会被装到真机上验收，用 ad-hoc 包覆盖自签名包会触发一次重新授权，干扰 TCC 的验收结论。两个 workflow 共用同一套「导入 p12 → 构建 → 清理」步骤。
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
| A4 | macOS 自签名 | 按 §4.5；`build.sh` 增加 `--require-signing`，`gui-release.yml` 与 `gui-macos-build.yml` 都导入 p12（构建后清理）并传该参数 | 连续两个构建的 `codesign -d -r-` designated requirement 相同；发布物 `codesign -dvv` 含 `Authority=`；CI 缺 Secret 时构建失败 |

**B · 客户端核心**（headless，可单测）

| # | 任务 | 要点 |
|---|---|---|
| B1 | `gui/src/gui/version.py` | `parse()` 只接受 `X.Y.Z` 与比较；解析失败按无法比较处理 |
| B2 | `gui/src/gui/update_client.py` | `fetch_manifest()` 拉清单并校验字段，按 `sys.platform` + `platform.machine()` 选本平台资产（没有则视为无更新）；`download()` 按 §4.3 |
| B3 | `gui/src/gui/update.py` | 状态机与决策函数；缓存目录 `platforms.update_root()`；`config.py` 增加「已推迟的版本号」键；更新器专属线程，不经 `run_async`，结果经 queued 信号回 UI 线程 |
| B4 | `gui/src/gui/platforms/` 替换安装器 | 按 §4.4 实现 macos / windows / generic 三个模块的 `prepare()` / `commit()`（含失败回滚），含 `launcher.py` 的启动清理 |

**C · 客户端 UI**

| # | 任务 | 要点 |
|---|---|---|
| C1 | `api.py` | 所有 `/gui/*` 请求带 `X-Client-Version`；`ApiError` 增加额外字段（至少 `min_supported`），由 `_http_error` 解析 |
| C2 | `app.py` Controller、`login.py` | 新增状态 `update_required`；三个识别点：`do_poll_sessions`、`LoginFlow.tick()`、`_start_login`；首次 426 即停会话与登录轮询；采集结束时先消费 pending 再决定是否进 `listing`；`do_start_capture` 在强制 pending 或 `update_required` 时拒绝；`_on_capture_finished` 在强制态不再 poll |
| C3 | `ui/tray.py` | 菜单项随状态切换（有新版本 / 正在下载更新 / 重启以完成更新），另有「检查更新」「关于」；新增对应信号 |
| C4 | 对话框（`ui/pages.py` 或新建 `ui/update.py`） | 推荐对话框、强制对话框、下载进度条 |
| C5 | 应用更新（`MainWindow`） | 「重启以完成更新」：置 `_apply_pending` 后调 `_request_quit()`，返回 `False` 时按 `_quit_pending` 区分等待与取消；`_close_and_quit()` 里仅在 `_apply_pending` 时执行 `installer.commit()`，按 `applied`（退出）/ `deferred`（提示重新打开、不退出）/ 抛错（转手动兜底、不退出）分别处理 |

**D · advisor 版本门**

| # | 任务 | 要点 |
|---|---|---|
| D1 | 契约 `CONTRACT_ADVISOR_API` §8 升一个次版本号 | 请求头、426 与错误体、规则、来源、作用范围；§8.5 风险表加「版本头为客户端自报，对内部受信客户端有效，不防篡改」；文件头的版本说明与 §10 版本记录都按实现时的最新号递增（落笔时为 v2.14，至少取 v2.15） |
| D2 | `advisor/src/advisor/__main__.py`、`api.py` | `serve` 增加 `--gui-policy`；分发 `/gui/*` 四个端点前统一校验，426 在版本门内回复并按 `client_version` 去重记录（§4.2）；启动日志打印生效的 `min_supported` |
| D3 | 接线 | `scripts/prod-run.sh`、`scripts/local-up.sh` 的 advisor 行追加 `--gui-policy`（`test_deploy_scripts.py` 只渲染 nginx heredoc，不受影响，无需改） |
| D4 | 测试 | `advisor/tests/`：版本比较、无头、非法头、未配置不生效、文件缺失或格式非法时启动报错、四个 `/gui/*` 均返回 426 且错误体含 `min_supported`、非 `/gui/*` 不受影响、同一 `client_version` 连续 426 只产生一条 WARNING。`integrations/` 用 `TestBed(extra_advisor_args=[...])` 传一个 `min_supported` 很高的临时 policy 断言 426；现有 `test_gui_e2e.py` 不传 policy，保持通过 |

**E · 文档**

| # | 任务 | 要点 |
|---|---|---|
| E1 | `gui/DESIGN.md` | §2 决策表追加本次决策；§6 增补更新交互；§7 分发形态改为自签名 + `latest.json` + 自更新；§8 任务表追加 G9；§9 风险表把「v1 手动整包替换升级」换成本次风险 |
| E2 | `gui/README.md`、`gui/windows/README.md` | 发版步骤、签名说明、升级说明（自动 / 手动 / 强制的表现与手动兜底） |
| E3 | `docs/DEPLOYMENT.md` | advisor 新参数 `--gui-policy`；显式传入但文件缺失/格式非法会让 advisor 启动即失败（fail-fast），部署时确认路径与顺序；强制生效依赖服务端部署，重启 advisor 前需确认无活跃或排空中的会议；反代需透传 `X-Client-Version` 与 426 |

**F · 测试与验收**

| # | 任务 | 要点 |
|---|---|---|
| F1 | 单测 | 清单解析与决策矩阵、sha256 / size 不符、状态迁移、「稍后」、残留清理、请求头与 426 解析、`LoginFlow` 对 `upgrade_required` 的终态映射、采集结束时 pending 强制态的消费、强制态下 `do_start_capture` 拒绝新采集 |
| F2 | 替换逻辑 | 临时目录 + 假 `.app` / 假 exe + 注入命令执行器，验证等待、备份、替换、回滚；Windows：改名后的运行文件升级后名字不变、`.new` / `.old` 由当前文件名派生、残留 `.new` 与 `.old` 的启动清理、三步各注入一次失败并断言失败后原路径上仍有可启动的 exe（含回滚本身失败的分支）；macOS 回滚前清掉半成品 bundle；改名序列放进 CI 全平台可测的纯函数 |
| F3 | Qt offscreen 冒烟 | 菜单项随状态变化、对话框按钮与信号、强制对话框不可关闭 |
| F4 | 真机验收 | 见 §7.2 |
| F5 | 回归 | `quality.yml` 的 gui / advisor 与 integration 作业全绿；按 release-tag skill 跑本地全量 |

## 6. 上线步骤（一次性）

1. release manager 运行 `gui/macos/make-signing-cert.sh`，把 p12（base64）、密码、证书标识上传为三个 GitHub Secrets。私钥不进仓库。
2. 全部任务合入。最后一个 commit 把 `gui` 升到 0.1.6 并设 `min_supported = "0.1.6"`，同时 bump `advisor`。
3. CI 发布 `gui-v0.1.6`，核对 `latest.json` 的 sha256 与资产一致。
4. 两台机器手动安装 0.1.6，重新授权屏幕录制和麦克风各一次。
5. 部署服务端，版本门生效。先装客户端再部署，是因为 v0.1.5 收到 426 后无法自停轮询。若此时仍有 v0.1.5 在线，它的连接会被拒且只显示离线，服务端对每个 `client_version` 只记一条 WARNING。
6. 之后每个版本：bump 版本并设 `min_supported` → CI 自动发布 → 客户端自动升级。要让强制生效必须部署服务端。

## 7. 验收

### 7.1 自动化

- 单测（gui、advisor）：见 F1、D4。
- 替换逻辑：见 F2。
- Qt offscreen 冒烟：见 F3。
- 回归：`quality.yml` 全绿；按 release-tag skill 跑本地全量。

### 7.2 真机（需 release manager 配合，两台机器）

1. 网络：两台笔记本经系统代理能访问 `github.com` 与 release 资源 CDN，能下载 `latest.json`；发版后立即用新客户端确认拿到的是新清单（CDN 未命中旧缓存），而非上一版。
2. TCC（选自签名的验证点）：自签名构建连发两版，升级后屏幕录制、麦克风授权保留；Keychain 里的 device_token 保留，不需重新登录。
3. macOS：从「应用程序」安装的 `.app` 自动升级成功且不弹 Gatekeeper；从「下载」直接运行、`/Applications` 不可写时走手动兜底。
4. Windows：自动升级成功、改名后的运行文件升级后名字不变、`.old` 被清理、Defender 不误报；目录不可写走手动兜底；模拟 `.new` 被隔离后第二次改名失败，原路径上的 exe 仍可启动。
5. 强制：发布 `min_supported` 高于当前版本并部署服务端后，采集中不中断且不再发会话轮询，采集结束后直接进入强制对话框，不闪现 `listing`，无法再连接；断开 GitHub 时显示兜底链接。若此时仍有 v0.1.5 在线，advisor.log 中 426 的 WARNING 每个 `client_version` 至多一条。
6. 登录期强制：客户端停在登录页时服务端开启强制，应进入强制对话框，`gui.log` 不出现重复的 `background task failed`。
7. 异常：断网、坏包、下载中断后重启客户端可重试。

## 8. 风险与注意事项

- 强制生效的前提是服务端部署了含对应 `min_supported` 的 commit。只发客户端不部署服务端，强制只是客户端配合式的。
- 被强制且连不上 GitHub 的笔记本只能手动处理（2 个用户可接受）。
- 版本 bump 必须是最后一个 commit，理由见 §5。
- 反代需透传 `X-Client-Version` 与 426 状态码，部署时顺手验证。
- Windows 的 `.old` 在新进程启动 15 秒内仍被占用时会残留，留到下次启动再清理。
- 契约版本号在实现时取当时的下一个可用号，不要照抄方案里的数字。
