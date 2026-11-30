# 飞书卡片按钮回调 · 长连接验证（已验证）

状态：已验证（2026-11-30）。结论：当前 `lark-oapi 1.5.5` 的 `lark.ws.Client` 可以正常
接收并派发卡片按钮回调，可以按回调按钮实现「入会」。

## 结论（2026-11-30）

实测链路（独立测试应用 `cli_a814...`）：

1. `--wait-message` 收到私聊消息 → 回复 interactive 卡片；
2. 点击按钮后，飞书以 **EVENT 帧**投递回调，`header.event_type = card.action.trigger`，
   `event.action.value` 原样带回 `{"probe":"card-callback","nonce":"ee6e75df"}`；
3. `register_p2_card_action_trigger` 的 handler 被调用，`nonce_match=true`，返回 toast 正常；
4. 全程没有出现 `ws_frame type=card`。

因此此前担心的 SDK `CARD` 帧丢弃缺陷（issue #126 / PR #177）在“回调配置 → 卡片回传交互
→ 长连接”这条路径上**不触发**：回调走的是 EVENT 帧，和普通事件同一派发路径。

对实现的含义：

- 可以放心用回调按钮，不需要公网 webhook、不需要给 SDK 打补丁；
- handler 必须在 3 秒内返回，慢操作（入会）仍沿用现有 `_spawn_slow` 后台执行；
- `operator.open_id` 是**按应用隔离**的，按钮身份只信这个字段，不要信按钮 `value`。

## 目标

确认「会议列表」里的「入会」按钮能否走**卡片回传交互回调 + 长连接**。需要同时验证三件事：

1. 点击回调是否投递到当前这条 `lark.ws.Client` 长连接；
2. `lark-oapi` 的 ws 客户端是否把回调交给 `register_p2_card_action_trigger` 注册的函数；
3. 返回的 toast 能否在飞书 3 秒超时内被接受（终端没有 `200340`）。

背景：当前依赖的 `lark-oapi` 在 ws 客户端里对 `card` 帧直接 `return`
（`.venv-local/.../lark_oapi/ws/client.py`，1.5.5 / 1.8.0 均存在）。上游
[issue #126](https://github.com/larksuite/oapi-sdk-python/issues/126) 报告了该问题，
修复 [PR #177](https://github.com/larksuite/oapi-sdk-python/pull/177) 仍未合并。
实测确认回调走 EVENT 帧，不经过上面的 `CARD` 分支（见上节）。

## 方案 A：用独立测试 bot（推荐，不影响 prod）

### 1. 后台配置

新建一个企业自建应用，只用于本次验证：

1. 添加「机器人」能力；
2. 权限：
   - `im:message`：接收单聊消息事件；
   - `im:message:send_as_bot`：以机器人身份发消息/卡片。
3. **事件订阅**：订阅方式选「长连接」，添加 `im.message.receive_v1`
   （`--wait-message` 模式靠它自动回卡片；只用 `--open-id` 时可不配）；
4. **回调配置**：卡片回传交互，订阅方式选「长连接」（无需公网 URL）；
5. 可用范围加上自己，然后**创建版本并发布**；权限和回调配置改完后必须发布新版本；
6. 记下 App ID / App Secret。

注意：`open_id` 是**按应用隔离**的，prod 的 `ou_...` 在新 bot 下不通用。所以推荐
`--wait-message` 模式，不需要事先拿 open_id。

### 2. 运行

```bash
export BOT_APP_ID='cli_测试应用'
export BOT_APP_SECRET='测试应用 secret'
.venv-local/bin/python studies/feishu-card-callback/probe.py --wait-message
```

看到 `phase=waiting_message` 后，在飞书里给这个测试 bot 发一条私聊消息；探针会把
验证卡片回复给你，然后点击卡片上的「点我验证」。默认等待 300 秒，可用
`--timeout` 调整。首次启动加载 `lark-oapi` 约 15 秒；探针会自动把 `feishu.cn`
加入 `no_proxy`，避免 macOS 系统代理导致长连接握手超时。

也可以显式指定目标（该目标必须属于**这个测试应用**）：

```bash
# 单聊
.venv-local/bin/python studies/feishu-card-callback/probe.py --open-id ou_xxx
# 群聊：先把测试 bot 拉进群
.venv-local/bin/python studies/feishu-card-callback/probe.py --chat-id oc_xxx
```

### 3. 多会议列表 + 每行「入会」按钮

```bash
.venv-local/bin/python studies/feishu-card-callback/probe.py \
  --wait-message --demo-meetings --clicks 3
```

`--demo-meetings` 发送 3 条演示会议，每行右侧一个「入会」按钮。按钮 `value` 为
`{"action":"join","meeting_no":"...","nonce":"..."}`；点击后终端打印带
`action=join` 和 `meeting_no` 的 `card_action`，并给点击者回一条 DM。
`--clicks` 控制点击几次后自动结束，`0` 表示一直等到 `--timeout`。

可选：点击后真实调用 advisor（默认用点击者的 `open_id` 作为 owner）：

```bash
.venv-local/bin/python studies/feishu-card-callback/probe.py \
  --wait-message --demo-meetings --clicks 3 \
  --advisor-url http://127.0.0.1:8380 --owner-open-id ou_xxx
```

不加 `--advisor-url` 时只验证卡片布局和回调路由，不产生 advisor 副作用。正式实现时，
把 `DEMO_MEETINGS` 换成 advisor `GET /meetings` 的返回即可，卡片结构和按钮回调不变。

只看卡片 JSON、不发消息：

```bash
.venv-local/bin/python studies/feishu-card-callback/probe.py --wait-message --dry-run
```

## 方案 B：复用 prod bot（会导致回调不确定性）

同一个应用同时有多条长连接时，飞书的卡片回调可能投递到任意一条；prod bot 目前没有
注册卡片回调 handler，回调被它收走时探针会得到假阴性。因此必须：

```bash
sudo systemctl stop meeting-advisor@bot     # 生产
# 本地：scripts/local-down.sh
source scripts/local.env
.venv-local/bin/python studies/feishu-card-callback/probe.py --open-id ou_xxx
# 验证完成后
sudo systemctl start meeting-advisor@bot
```

停 bot 不影响进行中的会议和 advisor，outbox 会积压后补发，但审批/通知会延迟。

## 判读

终端每行是一条 JSON，最后一条 `phase=verdict` 给出结论，退出码 0 表示成功验证。

| 现象 | 含义 | 下一步 |
|---|---|---|
| `card_action` + `nonce_match: true` | 长连接回调可用，handler 被调用，toast 正常 | 可以按回调按钮实现「入会」 |
| `ws_frame type=card` 但没有 `card_action` | 飞书投递了 CARD 帧，被 SDK 丢弃 | 命中 issue #126；需升级/打补丁，或改 webhook 回调地址 |
| 既无 `card_action` 也无 `ws_frame` | 回调没到这条连接 | 检查回调配置的订阅方式、应用发布状态、bot 是否已停、是否点的是本次卡片 |
| `card_action` + `nonce_match: false` | 收到其它卡片/旧点击的回调 | 只点本次发送的卡片重试 |
| `phase=waiting_message` 后超时 | 没收到私聊消息事件 | 检查 `im.message.receive_v1` 是否订阅为长连接、应用是否已发布、可用范围是否包含你 |
| `send_error` | 卡片没发出去 | 看错误码：`230002` 通常是 bot 不在群；`receive_id` 无效通常是 open_id 属于另一个应用 |

探针会临时包裹 `lark_oapi.ws.client.Client._handle_data_frame`，只用于打印原始
CARD 帧；不改动 SDK 文件，进程退出即失效。回调内容中的 `token` / `secret` 字段
在输出前会被替换为 `***`。

## 单测

纯函数（卡片构造、脱敏、模式选择、判读）不依赖 `lark-oapi`：

```bash
python3 -m unittest discover -s studies/feishu-card-callback -p 'test_*.py'
```

## 实测记录

- 2026-11-30，Python 3.14.7，`lark-oapi 1.5.5`，独立测试应用，`--wait-message` 模式。
- `preflight`：`sdk_card_branch=drop`（SDK 源码仍含丢弃 CARD 帧的分支）。
- 收到 `ws_frame type=event`，payload 为 `event_type=card.action.trigger`；随后
  `card_action nonce_match=true`，`phase=verdict ok=true`。
- 结论：卡片回调经 EVENT 帧派发，**不触发** CARD 帧丢弃缺陷；长连接回调方案可用。
