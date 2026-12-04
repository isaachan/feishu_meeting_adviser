# 官网公开累计统计（T24）

## 目标

官网展示三项聚合值：参与会议场次、累计辅助时长（分钟）、提出建议条数。只发布汇总数字，不暴露会议、用户或内容。

## 数据链路

1. Prod advisor 新增只读 `GET /public-stats`，查询本机 SQLite，返回：

   ```json
   {"schema":1,"generated_at":"2026-12-04T10:00:00Z","meetings":128,"minutes":6420,"suggestions":386}
   ```

2. Prod nginx 仅允许官网服务器 `10.114.64.190` 访问 `/public-stats`，其他来源返回 403；不使用 token。
3. 官网服务器由 `meetingadvisor-public-stats.timer` 每 30 分钟运行一次 `fetch_public_stats.py`，把结果原子写入 `/var/www/meetingadvisor/stats/stats.json`。
4. 官网 `site.js` 读取 `./stats/stats.json` 并替换占位符。拉取或校验失败时保留上一份文件；从未成功时页面继续显示 `—` 与「暂未公开」。

## 口径

- 会议场次：`phase='ended'`、`ended_ns IS NOT NULL`，并有实际音频证据：`last_audio_at > started_at`，或历史迁移前无可信音频时钟时 `sources.acked_sequence > 0`。按 `meeting_instance_key` 去重；同场重开的多个会话只算一场；连接过但未确认音频的静默会话不算。
- 累计辅助时长：每个合格会话 `ended_ns/1e9 - started_at` 之和，单场上限 12 小时，最后向下取整为分钟。
- 提出建议：合格会话中 `outbox.kind='reply' AND outbox.channel='local'` 的 `COUNT(DISTINCT answer_uuid)`；按建议生成计数，不按收件人 IM 投递计数。
- 排除已启用 `supervisor_grants` 的账号。用 `NOT EXISTS`，避免 `open_id` 可空时 `NOT IN` 的语义问题。
- 历史数据迁移把旧会话的 `last_audio_at` 回填为 `started_at`，所以旧会话改看 `sources.acked_sequence > 0`：有音频 ACK 的历史会议仍计入；从未连接采集源或从未确认音频的旧会话不计入。

## 部署与验收

- `scripts/prod-up.sh` 生成 `/public-stats` 的 allowlist 反代。
- `scripts/official-site-up.sh` 创建 `stats/` 目录、安装拉取脚本和 systemd service/timer，并立即执行一次拉取（失败只告警）。
- 官网服务器验收：

  ```sh
  curl -sS http://meetingadvisor-admin.nioint.com/public-stats
  sudo systemctl status meetingadvisor-public-stats.timer
  sudo systemctl start meetingadvisor-public-stats.service
  cat /var/www/meetingadvisor/stats/stats.json
  ```

- 非官网服务器访问 `/public-stats` 应返回 403。

## 回滚与隐私

- 回滚官网展示：停止 `meetingadvisor-public-stats.timer`，页面保留最后一份快照；需要立即隐藏时删除 `stats.json`，页面回到 `—`。
- 回滚接口：从生产 nginx 配置移除 `/public-stats` location 并 reload。
- 接口只返回四个聚合值和时间戳；不返回 owner、会议号、标题、建议内容或原始音频信息。
