# 会参谋

状态：**活跃开发中**。本仓库是服务端（云端 advisor、bot、auth、STT、推理网关等）的开发入口；laptop 端客户端（`gui`、`recorder`、`assets`）在独立仓 [isaachan/meetingadvisor-client](https://github.com/isaachan/meetingadvisor-client) 维护与发布。

---

## 1. 业务价值

会参谋是一场飞书会议的**实时 AI 参谋**：会议进行中听会、判断是否需要补充或回答，并把回答按组织者授权分发给参会者。它把"会中信息差"和"事后追忆"两类损耗，收敛成会中即时、可控的辅助。

- **对组织者（小A）**：开会时像带了一个不出声的参谋——该提醒的提醒、该回答的回答，直接发到飞书私聊。组织者无需分心记录或检索，版本计划、Jira 工单等背景事实由参谋按需查询后融入判断。
- **对参会者（小B）**：**只装飞书、什么都不用部署**。通过与"会参谋 bot"单聊申请订阅，经本场负责人审批后，从下一条回答起同步收到辅助内容，不必追问、不打断会议。
- **对管理者/测试（小C）**：经 admin 白名单授权的 supervisor 可像组织者一样发起会参谋，便于真实会议验证，凭据与回答与组织者相互隔离。
- **隐私与边界**：整场原始音频只在采集设备本地留存、不上传；用户 OAuth 凭据一律保存在云端（按 `open_id` 隔离），laptop 与 IM 消息中不出现 token 明文；参会者拿到的是参谋的**回答**，而非完整字幕或录音。

当下的设计契合成几个特征：

- **云端持有业务状态**：会议会话、字幕、材料、决策与订阅都保存在云端 advisor，集中多用户、按用户隔离，服务常驻不依赖某台机器。
- **bot 是独立的一等节点**：既是 IM 控制面（自然语言 + 卡片），也是通知面，让订阅审批等闭环真正落地。
- **laptop 只负责采集**：安装飞书客户端与会参谋采集客户端，把音频上行后即可，不承载业务状态与凭据。
- **参会者可订阅**：通过飞书 IM 表达诉求、经负责人审批后收到回答，全程无需部署任何东西。

---

## 2. 架构概述

### 2.1 节点拓扑

```
   小A 的 laptop                        云端服务器（单机 · 多个独立部署节点）              飞书云
┌────────────────────┐      ┌──────────────────────────────────────────────┐     ┌─────────────┐
│ 飞书客户端          │      │ bot（IM 控制面 · 通知面）                      │     │             │
│ · 开会 / 与 bot 聊天 │◄─────┼─ 入会结果 · 回答 · 审批请求 IM ────────────────┼────►│  会参谋 bot  │
│ · 浏览器完成 OAuth   │      │ · 自然语言/卡片解析 · outbox 待发 IM 拉取/回写  │     │ (自建应用长连)│
│                    │      │ ──── 内部 API（localhost）────────────────      │     │             │
│ GUI / recorder      │      │ advisor（会话核心）                            │     │  小A、小B   │
│ · 双路采集          │─────►│ · ingest 网关（WS · 流令牌鉴权）               │     │  都在这里聊天│
│ · 隐私门控 / 断线缓冲│ 音频 │ · 会话域：字幕 · 材料 · jobs · outbox · 订阅    │     └─────────────┘
│ · 整场音频本地留存   │      │ · 会话监督器：自动 consume · 排空收尾           │
│ · 仅持流令牌        │      │ ──── 内部 API：取有效用户凭据 ─────────────     │
└────────────────────┘      │ auth（OAuth 鉴权服务，凭据按 open_id 保管）      │◄── 授权回调
   小B：什么都不装，          │ stt-server（内网 WS，流式识别）                 │
   只在飞书里和 bot 说话      │ llm-gateway（内网 HTTP，OpenCode/GLM 沙箱）      │
                            └──────────────────────────────────────────────┘
```

- laptop 对云端只有一种入口：**ingest WS**（流令牌鉴权，每条音频源一条连接，约 32 KB/s）。
- 云内互调全部 localhost：bot→advisor、advisor→auth、advisor→stt-server、advisor→llm-gateway；节点拆机部署时补服务间认证。

### 2.2 核心数据流

```
音频上行 → 字幕(final) → 会话上下文（字幕 + 建会时带出的会议描述/飞书文档材料）
  → 模型任务（advisor → llm-gateway，OpenCode/GLM 沙箱）→ 决策复核
  → outbox：1 行 local（事实来源）+ N 行 im（owner + 已批准订阅者，逐行独立状态机）
  → bot 逐行发送（UUID 幂等）→ sent / uncertain（人工裁决）
```

会话生命周期：`running →（结束指令 / 采集空闲超时）→ draining →（输入/任务/回答落定）→ ended`。订阅状态机：`requested → approved/denied`，`revoked` 为终态；仅前向生效、不回溯历史回答。

### 2.3 模块职责与边界

| 模块 | 部署位置 | 拥有的状态 | 不承担的职责 |
|---|---|---|---|
| `advisor` | 云端独立节点 | 会话、字幕、材料、模型任务、决策 outbox、订阅/审批、组织者/时间窗校验结果 | 不持有用户 OAuth 凭据；不碰 IM；不直接执行模型；不自建 STT |
| `bot` | 云端独立节点 | 对话、任务、卡片快照（私有 SQLite） | 不直接执行听会模型；业务事实与可靠通知由 advisor 管理 |
| `auth` | 云端独立节点 | 用户 OAuth 凭据（按 `open_id` 隔离）、授权会话 | 不做业务校验；不碰 IM |
| `stt-server` | 云端内网 | 识别器实例（短生命周期） | 不鉴权（内网）、不落业务状态 |
| `llm-gateway` | 云端内网 | 远程任务、执行实例、短期结果 | 不感知用户/会议语义 |
| `admin-site` | 云端运维侧 | —（只读展示 advisor 会话与日志） | 不写业务状态 |
| `official-site` | 官网静态站点 | 静态页面与公开累计统计快照 | 不接触会议/用户明细（只展示聚合值） |
| `prompt-studio` | 远端隔离服务器 | 重放任务与运行产物（独立 data-dir） | 不接 bot、不投递 IM、不写生产业务状态 |
| `harness` | 开发侧 | — | 只观察模型判断，不跑全栈、不落业务状态 |

模块独立原则：各自配置、环境、测试与 `pyproject.toml`；进程间只经书面契约（WebSocket / HTTP）交接，不导入彼此源码。唯一例外是 `shared/`（`meeting-shared`）：只放无领域语义的技术横切代码（如日志），各服务依赖它；领域对象仍归属各自服务。

### 2.4 关键架构决策

- **D1 业务状态上云**：云端 advisor 是会议业务状态的事实来源，按用户隔离——支撑 bot 闭环、常在线与多用户。
- **D2 音频经 advisor 单入口中转**：ingest 网关独立线程/进程，与业务循环只经持久化队列交接，音频背压不阻塞模型循环。
- **D3 鉴权 Day 1**：用户 OAuth 凭据由 auth 云端保管并刷新；会话流令牌短期绑定单 session；**用户 token 绝不进入 IM 命令文本，laptop 不保存任何用户凭据**。
- **D4 bot 是独立节点**：兼控制面（自然语言/卡片）与通知面（outbox IM 传输），业务事件随状态原子落盘、重启可恢复。
- **D5 可靠性语义平移不降级**：event_id/sequence 去重、缺口等待、stream_end 确认、request_id 幂等、断线续传等逐条继承；一次 HTTP 断开 ≠ 任务失败。
- **D6 生命周期由指令驱动、监督器执行**：建会即自动 consume，结束/超时转 draining 并做有界排空后置 ended。

---

## 3. 目录结构

```
.
├── advisor/          # 云端会话核心：ingest 网关、会话域、监督器、决策/outbox、订阅、公开统计
├── bot/              # 会参谋 bot 独立节点：IM 控制面（自然语言/卡片）与通知面
├── auth/             # OAuth 鉴权服务：授权回调、凭据保管与刷新、NSDP/Jira 凭据提交通道
├── stt-server/       # 流式 STT 服务（sherpa-onnx：Zipformer / FireRedASR2），纯内网
├── llm-gateway/      # 模型执行网关：调度隔离的 OpenCode(GLM) 实例，返回结构化决策
├── prompt-studio/    # 提示词/模型本地重放与 Web UI（开发工具，不接生产链路）
├── harness/          # 交互式 REPL：模拟 advisor 的模型客户端，手动测"会议文字 → LLM 判断"
├── admin-site/       # 运维台：advisor 会话管理、六节点日志查看、会话日志包下载
├── official-site/        # 会参谋官网（独立静态站点，含公开累计统计）
├── shared/           # 技术共享内核 meeting-shared（jsonlog 等横切基础设施）
├── integrations/     # 跨模块进程级集成测试床（假模型、假飞书、假 OAuth）
├── studies/          # 飞书/ASR/客户端等能力的前置调研与探针脚本
├── scripts/          # 本地与生产起停脚本（local-up/down、prod-*、logs-*、prompt-studio-*）
├── data/             # 运行时数据（local / prod / prompt-studio，不入库）
├── release-notes/    # 逐次发布的发布说明（release-YYYY.MM.DD-HHMM.md）
├── docs/             # 设计、契约与计划文档（见下）
├── TODO.md           # 任务台账（所有工作的唯一出处）
└── AGENTS.md         # 仓库协作规范（任务划分、提交、只读环境约束等）
```

> laptop 端客户端代码不在本仓库。本仓 `docs/contracts/` 是权威开发契约；标准实现在 [meetingadvisor-client](https://github.com/isaachan/meetingadvisor-client)，也支持第三方按契约实现客户端。

### 3.1 `docs/` 文档详解

**核心文档（`docs/*.md`，长期 living）**

| 文档 | 内容 |
|---|---|
| [REQUIREMENTS](docs/REQUIREMENTS.md) | 产品需求：personas（小A/小B/小C）、S1–S6 端到端 scenarios、范围与非目标 |
| [ARCHITECTURE](docs/ARCHITECTURE.md) | 节点拓扑、模块职责与边界、关键决策（D1–D6）、数据流与状态机、契约清单 |
| [DEPLOYMENT](docs/DEPLOYMENT.md) | Prod（`10.112.238.232`）与官网（`10.114.64.190`）的服务、入口与部署步骤 |
| [STATE_MACHINES](docs/STATE_MACHINES.md) | 会话与订阅状态机 v2 冻结规格；advisor 实现与测试的对照基准 |
| [DOMAIN_MODEL_V2](docs/DOMAIN_MODEL_V2.md) | 领域 UML 类图草案 v2（非建表图），配套状态机的领域对象与约束 |
| [SERVICE_STATE_MACHINES_V2](docs/SERVICE_STATE_MACHINES_V2.md) | 服务状态机业务讨论稿（含决策记录与已收口待定项） |
| [LOCAL_TESTING](docs/LOCAL_TESTING.md) | Mac 单机全组件真测指南（真 OAuth/日历/IM + 本地 STT + 假模型） |
| [PROD_MODEL_SWITCH](docs/PROD_MODEL_SWITCH.md) | 生产更换 LLM 模型的 runbook |

**契约（`docs/contracts/`，随实现冻结）**

| 契约 | 两端 |
|---|---|
| [CONTRACT_ADVISOR_API](docs/contracts/CONTRACT_ADVISOR_API.md) | bot ↔ advisor 内部 API（含 GUI 面、公开统计） |
| [CONTRACT_AUTH](docs/contracts/CONTRACT_AUTH.md) | advisor ↔ auth（凭据获取/刷新、NSDP/Jira 提交） |
| [CONTRACT_RECORDER_STREAM](docs/contracts/CONTRACT_RECORDER_STREAM.md) | recorder ↔ advisor ingest（WS + 流令牌） |
| [CONTRACT_STT_STREAM](docs/contracts/CONTRACT_STT_STREAM.md) | advisor ↔ stt-server（流式识别，auth=none） |
| [CONTRACT_REMOTE_INFERENCE](docs/contracts/CONTRACT_REMOTE_INFERENCE.md) | advisor ↔ llm-gateway（远程推理） |
| [CONTRACT_INFERENCE_IDENTITY](docs/contracts/CONTRACT_INFERENCE_IDENTITY.md) | 推理任务组织者身份扩展（网关按身份取凭据） |
| [CONTRACT_RECORDER_INPUT](docs/contracts/CONTRACT_RECORDER_INPUT.md) | 旧本地 spool 交接契约（已废弃，存档） |

**计划与设计（`docs/plans/`）**

- **产品/交互**：[plan.md](docs/plans/plan.md)（阶段任务拆解、依赖与里程碑）、[BOT_DIALOGUE](docs/plans/BOT_DIALOGUE.md)（bot 交互、卡片与可靠通知）、[FEISHU_RICH_TEXT_REPLY](docs/plans/FEISHU_RICH_TEXT_REPLY.md)（reply-md-v1 富文本回答）、[PUBLIC_STATS](docs/plans/PUBLIC_STATS.md)（官网累计统计）、[STATE_MACHINES_PLAN](docs/plans/STATE_MACHINES_PLAN.md)（状态机落地任务）。
- **客户端与升级**：[GUI_SERVER_SPLIT](docs/plans/GUI_SERVER_SPLIT.md)（GUI/Server 分仓）、[GUI_AUTO_UPDATE](docs/plans/GUI_AUTO_UPDATE.md)（自动版本检查与升级）、[WINDOWS_MIC_MUTE_RESEARCH](docs/plans/WINDOWS_MIC_MUTE_RESEARCH.md)（Windows 麦克风静音联动调研）。
- **推理与模型**：[LLM_GATEWAY_PERFORMANCE_MEASUREMENT](docs/plans/LLM_GATEWAY_PERFORMANCE_MEASUREMENT.md)（任务耗时观测）、[NSDP_OWNER_RELEASE_CACHE](docs/plans/NSDP_OWNER_RELEASE_CACHE.md)（NSDP release 查询缓存）、[OPENCODE_MEETING_SESSION](docs/plans/OPENCODE_MEETING_SESSION.md)（同会复用 OpenCode 会话，待验证）、[OPENCODE_SERVE_RESUME_VERIFICATION](docs/plans/OPENCODE_SERVE_RESUME_VERIFICATION.md)（serve 跨进程续接验证）。
- **观测与运维**：[LOGGING](docs/plans/LOGGING.md)（JSON 日志契约 + OpenObserve/Vector 手册）、[OPENOBSERVE_GUIDE](docs/plans/OPENOBSERVE_GUIDE.md)（`/logs/` 页面使用）、[PROMPT_STUDIO](docs/plans/PROMPT_STUDIO.md) / [PROMPT_STUDIO_MANUAL](docs/plans/PROMPT_STUDIO_MANUAL.md) / [PROMPT_STUDIO_REVERSE_PROXY](docs/plans/PROMPT_STUDIO_REVERSE_PROXY.md)（提示词测试平台设计、手册、反代）、[OAUTH_CALLBACK_PUBLIC_EXPOSURE](docs/plans/OAUTH_CALLBACK_PUBLIC_EXPOSURE.md)（历史提案）、[STT_SHUTDOWN_HANDSHAKE](docs/plans/STT_SHUTDOWN_HANDSHAKE.md)（advisor/STT 停机握手修复）。
- **事故复盘**：`INCIDENT_*` 系列（绑定失败率拆解、会话卡死 running、prompt-studio keepalive 超时、advisor 日志轮询噪声）。

### 3.2 每个模块自述

各模块 README 提供安装、运行、配置与测试说明：[bot](bot/README.md)、[stt-server](stt-server/README.md)、[llm-gateway](llm-gateway/README.md)、[prompt-studio](prompt-studio/README.md)、[harness](harness/README.md)、[official-site](official-site/README.md)、[integrations](integrations/README.md)。
