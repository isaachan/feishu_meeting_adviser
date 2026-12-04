# 本地全组件真测指南（Mac 单机）

目标：在本地跑通**真实 OAuth（回调在 127.0.0.1）+ 真实日历校验 + 真实飞书 IM + 本地 STT + 假模型**的完整链路。对应计划 5.1/5.2 的本地部分；真实 GLM（5.3）可选。

## 1. 飞书开放平台（唯一需要云侧操作的部分）

1. **创建企业自建应用**（或复用旧 chatbot 验证过的应用）：<https://open.feishu.cn/app> → 记下 `App ID` / `App Secret`。
2. **添加机器人能力**：应用能力 → 机器人。
3. **权限**（权限管理，沿用旧 docs/APP_PERMISSIONS_EVENTS.md 已验证清单）：
   - `im:message`（接收与发送单聊消息）
   - `im:message:send_as_sb`（以应用身份发消息，如无则用默认发送权限）
   - `calendar:calendar:read`、`calendar:calendar.event:read`（日历读取，OAuth scope）
   - `offline_access`（refresh token）
4. **事件订阅**：订阅方式选 **长连接**（无需公网回调）；订阅事件 `im.message.receive_v1`。
5. **安全设置 → 重定向 URL**：精确添加
   ```
   http://127.0.0.1:8381/oauth/callback
   ```
   （本地回调；飞书接受 127.0.0.1 明文回调。注意：手机上点授权链接无法访问你 Mac 的 127.0.0.1，本地测试请在**电脑浏览器**完成授权。）
6. 发布应用版本并让测试账号可用（企业内可见即可）。

## 2. 素材准备

- **两个飞书账号**：小A（组织者）、小B（参会者），都能与 bot 单聊。
- **一场真实日历会议**：小A 是**组织者**，会议时间覆盖测试时段（时间窗 = 开始前 30 分钟 ～ 结束后 30 分钟），且**通过飞书日历创建的视频会议**（事件需带 vc 会议链接，校验按链接里的 9 位会议号匹配）。记下 9 位会议号。
- **sherpa STT 模型**（约 90MB）：
  ```bash
  mkdir -p ~/models && cd /tmp
  curl -fL --retry 2 -o stt-model.tar.bz2 \
    'https://github.com/k2-fsa/sherpa-onnx/releases/download/asr-models/sherpa-onnx-x-asr-480ms-streaming-zipformer-transducer-zh-en-punct-int8-2026-06-05.tar.bz2'
  echo 'fa5f63d618e5a01526e275a358bb7772e403f84808a4769fba52cffd8160bf74  stt-model.tar.bz2' | shasum -a 256 -c -
  tar xjf stt-model.tar.bz2 -C ~/models
  ```
- （可选，真实 GLM）本机 `opencode` 登录可用，见旧 `docs/REMOTE_SERVER_DEVELOPMENT.md`。

## 3. 配置与启动

```bash
cd /Users/kai.han/code/feishu_meeting_adviser
cp scripts/local.env.example scripts/local.env   # 填入凭据/模型路径
scripts/local-up.sh          # 首次会自动建 venv 并安装六个模块
scripts/local-down.sh        # 停止
```

端口：auth 8381 · advisor API 8380 · ingest 8400 · stt 8392 · gateway 8377。
日志：`data/local/logs/`（每行一个 JSON 对象，字段见 [LOGGING.md](plans/LOGGING.md) §2；`tail -f … | jq -r '.message'` 阅读；本地不部署日志平台，「下载会话日志」返回 503 属预期）；重置全部本地数据：`rm -rf data/local`。

> **升级注意（2026-11-12，GUI/schema v3）**：advisor DB schema 升到 v3（新增 `gui_devices` 表），旧的 `data/local/advisor/` 会被 `advisor serve` 拒绝（"schema unsupported; reinitialize"）。本地重置：`rm -rf data/local/advisor`（丢历史会话，凭据不受影响——auth 数据独立）。

## 3a. GUI 客户端（独立仓 meetingadvisor-client）

客户端已迁到独立仓 <https://github.com/isaachan/meetingadvisor-client>；本仓 `local-up.sh` 不再安装 `gui`。在 client 仓自行安装并启动：

```bash
cd meetingadvisor-client
python3 -m venv .venv
.venv/bin/pip install -e './gui[dev]' -e './recorder'
.venv/bin/gui        # 或 .venv/bin/python -m gui
```

- 首启设置页填服务器地址：`http://127.0.0.1:8380`（本地无反代，直连 advisor API）。
- **登录方式**：登录页显示飞书授权链接，点击后用**电脑浏览器**完成登录/授权（回调注册为 `http://127.0.0.1:8381/oauth/callback`，与 §1 授权链接同限制）。
- 登录成功后顶栏显示身份；飞书里发「入会 <会议号>」→ 列表 ≤10s 出现会话 → 选中「开始采集」→ 监控面板看上行计数 → 「停止采集」干净收尾。首次采集会弹屏幕录制（SCK 内录）TCC 授权。
- `device_token` 存 macOS Keychain；「退出登录」即注销设备。


## 4. 走查清单（S1–S5）

1. **首次授权（S1）**：飞书里小A 对 bot 发 `入会 <9位会议号>` → bot 回授权链接 → **电脑浏览器**打开完成飞书授权 → 回飞书**重发** `入会 <会议号>` → 收到 recorder 启动命令。
2. **采集**：新开终端粘贴执行命令（`--url ws://127.0.0.1:8400/ingest`）→ 开一场真的飞书会议并放声音（或本机播放音频）→ 观察上行统计行。
3. **回答（S2）**：说话数秒～数十秒内，小A 在飞书收到会参谋回答（当前为 fake 模型的"网关合成回答"；opencode 则为真实 GLM）。
4. **订阅（S3）**：小B 对 bot 发 `我想收到会议 <会议号> 的信息` → 小A 收到审批请求 → `同意 #N` → 之后小B 与小A 同时收到回答；`撤销 #N` 止血。
5. **收尾（S5）**：recorder 终端 Ctrl-C（不伪造收尾）→ 小A 发 `结束会议` → 云端排空至 ended；`状态` 查看概况。
6. **异常**：断网重连（recorder 自动重传）、bot/auth 重启不影响进行中会话。

## 5. 已知边界

- 本地假模型（`REMOTE_BACKEND=fake`）不产生真实"参谋"内容；切真实 GLM 用 `REMOTE_BACKEND=opencode`。
- 手机浏览器完成授权需要 auth 可从手机可达（本地栈不满足；正式部署走域名/TLS 反代）。
- 日历校验按事件 `vchat.meeting_url` 中的 9 位号匹配——日历里没有视频会议链接的事件无法通过会议号入会。


## Bot 对话与卡片（2026-11-30）

在 `scripts/local.env` 独立配置 `BOT_LLM_BASE_URL`、`BOT_LLM_MODEL`、`BOT_LLM_API_KEY`；模型需支持 Chat Completions 的 tools/tool_calls。与 REMOTE_BACKEND、OpenCode 模型及凭据无关。local-up 现在检查这些变量，Bot 数据位于 `data/bot/dialogue.sqlite3`。

飞书后台启用卡片回传交互长连接并发布应用。私聊发送一句自然语言，从单张列表卡片点击入会；缺授权时完成页面授权，再点「检查并继续」。检查对应会议 item 更新、入会结果、暂停／恢复和最终停止通知，以及听会 reply 的 Markdown。不要同时开启同应用的 study 探针。

离线集成验收：`.venv-local/bin/python -m unittest discover -s integrations -p test_bot_dialogue.py -v`。该用例调用本地模型 API 桩，不依赖真实模型供应商或飞书账户。
