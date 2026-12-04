# OpenObserve 使用手册（会参谋日志平台）

面向会参谋运维/开发，对应 OpenObserve v1.2.0（界面为英文）。只讲和会参谋日志相关的内容；字段含义见 [LOGGING.md](LOGGING.md) §2。

## 1. 入口与登录

- 部署在 Prod 服务器 `10.112.238.232`，入口：`http://meetingadvisor-admin.nioint.com/logs/`（只能在内网/VPN 访问）。
- 账号：`scripts/prod.env` 里的 `OPENOBSERVE_ROOT_EMAIL` / `OPENOBSERVE_ROOT_PASSWORD`（OpenObserve 自己的账号，不是飞书）。
- 登录后左侧菜单只会用到两项：**Logs**（查日志）和 **Data → Streams**（看存储量/保留期）。其余菜单（Metrics、Traces、Dashboards…）目前没有数据。
- 时间列默认按浏览器时区显示（表头写着 `timestamp (Asia/Shanghai)`）。

## 2. Logs 页面长什么样

```
┌──────────────────────────────────────────────────────────────────────────────────┐
│ Search | Visualize | Drill down | Patterns   [Histogram] [More] [⋯] [Share Link]  │ ① 模式与工具
│ ◀ [Past 15 Minutes ▶]  [Recent searches]  [Run query] [↻ Refresh Cache ▾] [Auto Refresh: Off ▾] │ ② 时间范围与执行
│ ┌────────────────────────────────────────────────────────────────────────────┐   │
│ │ 查询框：service='value' AND match_all('timeout')                           │   │ ③ 查询
│ └────────────────────────────────────────────────────────────────────────────┘   │
│ ┌───────────────┬──────────────────────────────────────────────────────────────┐ │
│ │ [app_logs ▾]  │ 1 to 26 out of 26 events · 66 ms · Scan Size 0.00 MB         │ │ ④ 统计
│ │ 🔍 Search for │ ▁▂▃▅▂▁▁▂▃ 直方图（Histogram 开关）                           │ │
│ │  a field      │ timestamp (Asia/Shanghai) | service | message                │ │ ⑤ 结果表
│ │  _timestamp   │ 2026-12-01 17:23:22.886 ⚠ stt-server  WARN sherpa-onnx …      │ │
│ │  commit       │ 2026-12-01 17:23:16.000 ℹ admin-site  admin login ok …       │ │
│ │  file         │ …                                                                │ │
│ │  level        │                                                                  │ │
│ │  logger       │                                                                  │ │
│ │  message      │                                                   ◀ 1 / 50 ▶    │ │ ⑥ 翻页
│ │  service      │                                                                  │ │
│ │  session_id   │                                                                  │ │
│ └───────────────┴──────────────────────────────────────────────────────────────┘ │
└──────────────────────────────────────────────────────────────────────────────────┘
```

| 编号 | 区域 | 作用 |
|---|---|---|
| ① | 模式 | **Search** 查日志（99% 时间在这）；Visualize 画图；Drill down 按字段统计；Patterns 日志模板（可能提示需企业版）。**Histogram** 开关控制结果上方的柱状图。**More** 菜单：SQL Mode、Histogram、Quick Mode、Function Editor、Saved Views、Syntax Guide。**⋯ More Actions**：History、Downloads（导出）、Schedule、Alerts |
| ② | 时间与执行 | 时间范围按钮（默认 **Past 15 Minutes**）与 ◀▶ 平移；**Run query** 执行；**Refresh Cache & Run Query** 绕过缓存；**Auto Refresh** 自动刷新 |
| ③ | 查询框 | 非 SQL 模式下写筛选条件；SQL 模式下写完整 SQL |
| ④ | 统计 | `1 to 26 out of 26 events`（本页条数 / 总条数）、耗时、扫描量 |
| ⑤ | 结果表 | 默认三列：时间、service、message；行首图标是级别（ℹ info / ⚠ warning / ⛔ error） |
| ⑥ | 翻页 | 默认每页 50 条 |

## 3. 第一次查询：三步

1. 左上 **Select Stream** → 选 `app_logs`（只有一个流）。
2. 点时间范围按钮 → **Relative** 页签 → **Hours → 6**（或 Days → 1）。默认的 15 分钟经常什么都没有。
3. 点 **Run query**。

> 最常见的“没数据”原因就是：时间范围还是 15 分钟，或者改了条件没点 Run query。

## 4. 三种查法

### 4.1 点字段筛（最省事）

左侧字段列表点 `service` → 弹出 **Select Filter**，列出各个值和条数（advisor 13、stt-server 4…）→ 点一个值 → 查询框自动变成 `service = 'advisor'` → **Run query**。再点 `level` 选 `error`，条件会以 AND 追加。字段列表上方的 **Search for a field** 可以快速定位字段。

### 4.2 手写条件（非 SQL 模式）

查询框里写的就是 SQL 的 `WHERE` 部分，直接回车或点 Run query：

```
service = 'advisor' AND level = 'error'
service IN ('stt-server', 'llm-gateway')
str_match(message, 's-4d547f8809224d86b850590ac50ed9ac')
str_match(message, '预算')
level IN ('warning', 'error') AND NOT str_match(message, 'ingest progress')
commit = '77f258e'
```

- `str_match(message, '关键字')` 是子串匹配，中文、会话 id、会议号都能查，**首选它**。
- `match_all('关键字')` 是全文检索（分词），英文关键字更快，中文不保证分词正确。
- 条件不自动执行，改完要点 Run query。

### 4.3 SQL 模式

**More → SQL Mode**，查询框变成完整 SQL（上面的条件会自动转成 `SELECT * FROM "app_logs" WHERE …`）。适合排序、聚合、只看某几列。规则：字段名不能以 `@` 开头（时间用 `_timestamp`）；字符串用单引号。

## 5. 会参谋常用查询（SQL 模式，直接粘贴）

```sql
-- 一场会议的全链路时间线（advisor/stt/gateway/bot 混排）
SELECT _timestamp, service, level, message FROM "app_logs"
WHERE session_id = 's-4d547f8809224d86b850590ac50ed9ac'
ORDER BY _timestamp

-- 迁移前的旧日志/原生输出只能按文本找
SELECT _timestamp, service, message FROM "app_logs"
WHERE str_match(message, '952930521') ORDER BY _timestamp

-- 最近一段时间的全部 warning / error
SELECT _timestamp, service, level, message FROM "app_logs"
WHERE level IN ('warning', 'error') ORDER BY _timestamp DESC

-- 只看某个服务
SELECT _timestamp, message FROM "app_logs" WHERE service = 'stt-server' ORDER BY _timestamp DESC

-- 一次模型任务在 gateway 里的耗时
SELECT _timestamp, message FROM "app_logs"
WHERE request_id = 'rm3f9a1' ORDER BY _timestamp

-- 某次发布之后出了什么错
SELECT _timestamp, service, message FROM "app_logs"
WHERE commit = '77f258e' AND level = 'error' ORDER BY _timestamp

-- 每小时各服务 error 数（配 Visualize 画图）
SELECT histogram(_timestamp, '1 hour') AS t, service, count(*) AS n FROM "app_logs"
WHERE level = 'error' GROUP BY t, service ORDER BY t

-- 哪些会话出过 warning（按会话汇总）
SELECT session_id, count(*) AS n FROM "app_logs"
WHERE level = 'warning' AND session_id IS NOT NULL GROUP BY session_id ORDER BY n DESC
```

非 SQL 模式对应的写法（只能筛不能排）：`session_id = 's-…'`、`level IN ('warning','error')`、`request_id = 'rm…'`。

## 6. 看一条日志的详情

点结果表的任意一行 → 右侧弹出 **Source Details**：

- 顶部 `Log 3 of 13 · Page 1`，**Previous（K）/ Next（J）** 上下翻行。
- 页签 **JSON**（全部字段，含 `session_id`、`request_id`、`exception` 等）/ **Table** / **Info**。
- **Copy link** 复制指向这一条的链接，**Copy to clipboard** 复制整条 JSON——贴到事故报告里。
- **Search Around**：以这条的时间为中心，拉取前后 15 分钟内所有日志（不带你当前的筛选），看“出错那一刻周围还发生了什么”。

`exception` 字段是 traceback，在 JSON 页签里完整展开。

## 7. 时间范围与刷新

| 操作 | 说明 |
|---|---|
| 时间范围按钮 | **Relative**：最近 N 秒/分/小时/天/周/月（Hours→6 即“过去 6 小时”）；**Absolute**：指定起止时间（排查某场会话用它，把会的起止时间填进去）；**Recent**：最近用过的时间范围；**Calendar**：Yesterday / Today / Last week 等快捷项 |
| ◀ ▶ | 时间窗口向前/向后平移一个等长窗口 |
| Auto Refresh ▾ | 自动重复查询：5 sec … 30 min / 1 hr。盯一场正在进行的会议时选 10 sec，看完关掉（Off） |
| Refresh Cache & Run Query | OpenObserve 会缓存查询结果，数据刚写入时可能还显示旧页；觉得“少了最新的”就点它 |

## 8. 保存、分享、导出

- **Share Link**：复制当前页面地址。地址里带着 stream、时间范围、SQL 模式开关和查询语句（base64），别人打开就是同一个视图。把它贴进事故报告，比截图可靠。
- **More → Saved Views**：把当前查询存成视图，下次从同一个菜单点开。
- **Recent searches**：最近执行过的查询。
- **⋯ → Downloads**：Download results（当前结果）或 Download results for custom range（自定义时间段的全部结果）。只是导出原始事件；按会话打包（按服务拆文件 + transcript + timings）请用运维台的「下载日志」按钮。

## 9. Data → Streams：看容量和保留期

左侧 **Data → Streams**（Logs 页签）只有一行 `app_logs`：Last Ingested、Events、Ingested Data（原始大小）、Compressed Size（实际占盘）、Index Size。统计每 10 分钟更新一次。

行末 **Actions** 的图标打开 **Stream Details**：**Configuration** 页签里 **Data Retention (days)** 就是保留天数（当前 60 天，来自 `OPENOBSERVE_RETENTION_DAYS`）；**Schema Settings** 页签可给字段加索引（当前量级不需要）。

## 10. 字段速查（app_logs）

| 字段 | 怎么用 |
|---|---|
| `service` | advisor / bot / auth / stt-server / llm-gateway / admin-site |
| `level` | info / warning / error / debug / critical；原生输出（sherpa-onnx、解释器崩溃）的行**没有**这个字段 |
| `message` | 日志正文，`str_match` 的对象 |
| `session_id` | 会话 id（仅会话相关行有）；值形如 `s-<32 位十六进制>` |
| `request_id` | 一次模型任务的 id（advisor 与 gateway 共用，用它把两边串起来） |
| `source` | loopback / mic（仅 ingest 连接的行有） |
| `commit` / `version` | 产生这条日志的代码版本与部署 commit |
| `exception` | traceback（仅出错行有） |
| `_timestamp` | 事件时间（微秒），SQL 里排序/筛时间都用它 |
| `file` | 来源文件，如 `…/data/prod/logs/advisor.log` |
| `logger` / `thread` / `pid` | Python logger 名 / 线程名 / 进程号 |

## 11. 常见疑问

| 现象 | 原因 / 处理 |
|---|---|
| 选了 stream 还是没有数据 | 时间范围默认 15 分钟；改大后点 Run query |
| 改了条件结果没变 | 没有 Run query；或命中了缓存 → Refresh Cache & Run Query |
| 运维台「下载日志」里的行数比页面多/少 | 下载走的是不缓存的查询，且按会话时间窗取数；页面看的是当前时间范围 |
| 有的行没有 level、没有 session_id | 不是 JSON 的原生输出（sherpa-onnx 的 WARN、解释器 Traceback），按原样入库 |
| 搜索中文关键字没结果 | 用 `str_match(message, '关键字')`，不要用 `match_all` |
| SQL 报 `Field name can not start with @` | 用 `_timestamp`，不要写 `@timestamp` |
| 点 Patterns 提示升级 | Log Patterns 是企业版功能 |
| 想看一场会的完整上下文 | Absolute 时间设成会议起止，先不筛 service；或用运维台「下载日志」带 `?window=1` |

## 12. 和运维台的分工

| 要做的事 | 用哪个 |
|---|---|
| 结束会话、改配置、看会话列表 | `http://meetingadvisor-admin.nioint.com/` |
| 一键拿某个会话的全部日志（按服务分文件 + 文字记录 + 耗时） | 运维台「下载日志」 |
| 自由检索、看时间线、按服务/级别/关键字筛、聚合统计、导出、分享链接 | OpenObserve |
| 实时盯一场会 | OpenObserve：`session_id = '…'` + Auto Refresh 10 sec |
| 告警（飞书通知） | 尚未配置（TODO T21） |
