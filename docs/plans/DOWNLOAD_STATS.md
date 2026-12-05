# 官网客户端累计下载数（T23）

## 目标

官网「累计下载」显示桌面客户端 GitHub Release 安装包的累计下载次数，只展示总数。

## 数据来源

客户端仓：`isaachan/meetingadvisor-client`。GitHub REST API：

```text
GET https://api.github.com/repos/isaachan/meetingadvisor-client/releases?per_page=100
```

从每个 release 的 `assets[].download_count` 汇总。只统计：

- `draft=false`、`prerelease=false` 的稳定 release；
- 文件名以 `MeetingAdvisor-` 开头、以 `.zip` 或 `.exe` 结尾的安装包；
- 排除 `latest.json`、源码归档和其他附件。

输出 `/var/www/meetingadvisor/stats/downloads.json`：

```json
{"schema":1,"generated_at":"2026-12-05T10:40:00Z","downloads":7}
```

## 口径边界

- 这是 GitHub Release 资产的下载次数，不是独立用户数。
- 重复点击、重试、自动更新、CI/自动化下载都会计入。
- 旧仓已删除的 release 无法恢复，累计从 `gui-v0.1.0` 开始。
- GitHub 的计数可能有分钟级延迟，不适合当作实时指标。
- 资产被重新上传或替换会重置该资产的计数；发布流程应保持 release 不可变。

## 鉴权

使用 fine-grained PAT，只授权 `meetingadvisor-client` 仓：

- Repository permissions：`Contents: Read-only`、`Metadata: Read-only`；
- 其他权限全部 No access；
- 建议 90 天过期并设置轮换提醒。

在官网服务器保存：

```bash
sudo install -d -m 755 /etc/meetingadvisor
read -rsp 'GitHub token: ' GH_TOKEN; echo
printf '%s\n' "$GH_TOKEN" | sudo tee /etc/meetingadvisor/github-token >/dev/null
unset GH_TOKEN
sudo chown root:www-data /etc/meetingadvisor/github-token
sudo chmod 640 /etc/meetingadvisor/github-token
```

systemd 通过 `LoadCredential=github-token:/etc/meetingadvisor/github-token` 注入，脚本从 `$CREDENTIALS_DIRECTORY/github-token` 读取，不把 token 放进命令行或日志。

需要经企业代理访问 GitHub 时，在 `/etc/meetingadvisor/download-stats.env` 写：

```bash
HTTPS_PROXY=http://<proxy>:<port>
```

脚本使用 Python `urllib`，会读取该环境变量。

## 部署

`scripts/official-site-up.sh` 会安装：

- `/usr/local/lib/meetingadvisor/fetch_download_stats.py`
- `meetingadvisor-download-stats.service`
- `meetingadvisor-download-stats.timer`（每 30 分钟）

首次部署会立即执行一次；token 缺失、403、限流或网络失败只保留上一份 `downloads.json`，页面继续显示上一份数据或「—」。

## 验收

```bash
sudo systemctl status meetingadvisor-download-stats.timer
sudo systemctl start meetingadvisor-download-stats.service
cat /var/www/meetingadvisor/stats/downloads.json
curl -sS http://meetingadvisor.nioint.com/stats/downloads.json
```

对照 GitHub API 的资产下载数和官网数字；确认 `latest.json` 未计入。再模拟删除 token 或设置错误 token，确认服务失败且原文件不变。

## 回滚

- 停止 `meetingadvisor-download-stats.timer`，页面保留最后一份文件。
- 删除 `downloads.json` 后页面回到「—」。
- 彻底回滚可移除 `/etc/systemd/system/meetingadvisor-download-stats.*` 并 `systemctl daemon-reload`。
