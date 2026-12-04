# 会参谋 Bot

飞书里的会议控制与通知入口：自然语言由独立 LLM API 理解；会议列表、入会、审批、状态和授权等需要点击的流程使用 schema 2.0 交互卡片，其余状态更新与结果通知以纯文本消息发送。Bot 只处理原有会议控制与订阅业务，不提供通用聊天、会议内容问答、Jira 或版本计划查询。

## 用户使用

首次私聊 Bot 后，点击「会议列表」「当前状态」「我的订阅」进入。

- 会议列表在**一张卡片**中展示多个会议 item，各有「入会」和「申请订阅」按钮；每页 5 项，可翻页／刷新。已入会的场次改显「停止会参谋」（确认后停止，订阅者不再收到回答；时间窗内可重新入会），正在停止的场次只展示状态、不带按钮。
- 入会建立会参谋会话。卡片区分会话已建立与客户端是否采集，用户仍需开启会参谋客户端。
- 授权卡片提供授权链接和「检查并继续」，完成授权后无需重输会议号。
- 负责人收到订阅申请卡片，点击同意／拒绝。申请人批准后从下一条回答起接收，不补发历史。
- 在当前状态或我的订阅中，点击停止、撤销、撤回申请或取消订阅。停止会参谋不结束飞书会议。
- 暂停／恢复、已停止、入会结果和订阅结果以纯文本主动通知；听会模型的 reply 继续按受限 Markdown 以卡片展示。帮助／解释等回复仍为带导航按钮的卡片。

也可自然表达「下午有哪些会」「加入第二个」「现在工作了吗」。没有旧规则指令分支；模型不可用时，已展示的卡片和通知仍然工作。context 保留最近两小时，候选会议顺序单独保存十分钟；过期目标通过刷新重新选择。

## 运行配置

```bash
pip install -e '.[dev]'
export BOT_APP_ID='cli_...'
export BOT_APP_SECRET='...'
# 使用支持 tools/tool_calls 的 Chat Completions 供应商，独立于 llm-gateway/OpenCode：
export BOT_LLM_BASE_URL='https://your-provider.example/v1'
export BOT_LLM_MODEL='your-tool-calling-model'
export BOT_LLM_API_KEY='...'
bot serve --advisor-url http://127.0.0.1:8380 --database ../data/bot/dialogue.sqlite3
```

`BOT_LLM_BASE_URL` 是 API 根路径，客户端追加 `/chat/completions`。生产使用 HTTPS；本地桩允许 loopback HTTP。模型凭据不会从 OpenCode auth.json 继承。

可选：`BOT_DATABASE`、`BOT_PROMPT_FILE`；CLI 可调整 `--llm-timeout`（默认 15 秒）和 `--context-seconds`（默认 7200，最大 7200）。数据库父目录需 700、文件 600，单个数据库只运行一个 Bot 进程。正常停止会等待 worker 退出，重启恢复未完成的任务。

`BOT_RICH_TEXT`／`--rich-text` 默认开启，控制普通听会 reply 的 Markdown 渲染；交互控制卡片始终保留按钮。仍支持 `JIRA_URL`、`JIRA_PROJECT_KEYS` 的白名单工单链接渲染。

飞书自建应用需启用机器人、IM 发送权限、`im.message.receive_v1` 长连接事件，以及**回调配置 → 卡片回传交互 → 长连接**。配置后发布新版本。技术依据见 [卡片回调 study](../studies/feishu-card-callback/README.md)。同一应用避免同时运行验证探针和生产 Bot。

## 可靠性与测试

业务状态、可恢复操作和关键事件通知由 advisor 持久化；Bot 独立保存对话与卡片状态。通知不参与会议排空，暂停／停止不会误取消关键通知。明确拒收可重试，网络结果未知记为 `uncertain`，保留审计，不盲目重发。

```bash
ruff check src tests
pyright
python -m unittest discover -s tests -v
# 仓库根目录：
python -m unittest discover -s integrations -v
```

完整职责、状态、数据保留与验收说明见 [Bot 对话设计](../docs/plans/BOT_DIALOGUE.md)。
