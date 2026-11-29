# 飞书卡片按钮回调 · 长连接可行性验证（待实测）

目标：确认「会议列表」里的「入会」按钮能否走**卡片回传交互回调 + 长连接**。需要同时验证三件事：

1. 点击回调是否投递到当前这条 `lark.ws.Client` 长连接；
2. `lark-oapi` 的 ws 客户端是否把回调交给 `register_p2_card_action_trigger` 注册的函数；
3. 返回的 toast 能否在飞书 3 秒超时内被接受（终端没有 `200340`）。

第 2 点是主要未知项：当前依赖的 `lark-oapi` 在 ws 客户端里对 `card` 帧直接 `return`
（`.venv-local/.../lark_oapi/ws/client.py`，1.5.5 / 1.8.0 均存在）。上游
[issue #126](https://github.com/larksuite/oapi-sdk-python/issues/126) 报告了该问题，
修复 [PR #177](https://github.com/larksuite/oapi-sdk-python/pull/177) 仍未合并；
但 issue 最后有人表示重新发布应用配置后恢复正常，所以必须实际点一次按钮判定。

## 需要提供的信息

- 应用凭据：`BOT_APP_ID` / `BOT_APP_SECRET`。本地可直接
  `source scripts/local.env`。
- **一个接收测试卡片的目标**，二选一：
  - 你自己的 `open_id`（`ou_...`，私聊发送）；或
  - 一个测试群的 `chat_id`（`oc_...`）。
- 找 `open_id`：先给 bot 发一条消息，然后
  `grep -o 'from ou_[A-Za-z0-9_-]*' data/local/logs/bot.log | tail -1`。

飞书后台已配置：「回调配置 → 卡片回传交互」订阅方式选**长连接**。

## 运行

先停掉会参谋 bot，避免回调被另一条长连接收走（单聊/通知会短暂中断）：

```bash
scripts/local-down.sh                       # 本地
# 生产：sudo systemctl stop meeting-advisor@bot
```

然后运行探针（`.venv-local` 里已有 `lark-oapi`）：

```bash
source scripts/local.env
.venv-local/bin/python studies/feishu-card-callback/probe.py --open-id ou_xxx
# 或 --chat-id oc_xxx
```

终端会先打印 `preflight` / `ws_connected` / `card_sent`，然后请在飞书里点击
卡片上的「点我验证」。默认等待 300 秒，可用 `--timeout` 调整。

只看卡片 JSON、不发消息：

```bash
.venv-local/bin/python studies/feishu-card-callback/probe.py --open-id ou_xxx --dry-run
```

验证完成后重新启动 bot。

## 判读

终端每行是一条 JSON，最后一条 `phase=verdict` 给出结论，退出码 0 表示成功验证。

| 现象 | 含义 | 下一步 |
|---|---|---|
| `card_action` + `nonce_match: true` | 长连接回调可用，handler 被调用，toast 正常 | 可以按回调按钮实现「入会」 |
| `ws_frame type=card` 但没有 `card_action` | 飞书投递了 CARD 帧，被 SDK 丢弃 | 命中 issue #126；需升级/打补丁，或改 webhook 回调地址 |
| 既无 `card_action` 也无 `ws_frame` | 回调没到这条连接 | 检查回调配置的订阅方式、应用发布状态、bot 是否已停、是否点的是本次卡片 |
| `card_action` + `nonce_match: false` | 收到其它卡片/旧点击的回调 | 只点本次发送的卡片重试 |

探针会临时包裹 `lark_oapi.ws.client.Client._handle_data_frame`，只用于打印原始
CARD 帧；不改动 SDK 文件，进程退出即失效。回调内容中的 `token` / `secret` 字段
在输出前会被替换为 `***`。

## 单测

纯函数（卡片构造、脱敏、判读）不依赖 `lark-oapi`：

```bash
python3 -m unittest discover -s studies/feishu-card-callback -p 'test_*.py'
```

## 实测记录

（待补：日期、`lark-oapi` 版本、现象、结论）
