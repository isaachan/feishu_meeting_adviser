# 官网客户端下载与最新版链接（T22 / T23）

## 目标

官网下载区同时提供：

- GitHub Release 安装包的累计下载次数；
- macOS arm64 与 Windows x64 最新稳定版的真实下载链接；
- 当前展示的版本号。

只展示总数，不按平台拆分下载次数。

## 数据来源

客户端仓：`isaachan/meetingadvisor-client`。GitHub REST API：

```text
GET https://api.github.com/repos/isaachan/meetingadvisor-client/releases?per_page=100
```

同一份 releases 响应同时用于：

1. 汇总每个稳定 release 的安装包 `assets[].download_count`；
2. 选出最新稳定 release，取其 `browser_download_url` 作为平台下载链接。

不额外请求 client 的 `latest.json`。这样下载数和最新版信息来自同一时刻的快照，也避免浏览器直连 GitHub 时的 CORS 与 API 限流问题。

## 统计与选版口径

只统计：

- `draft=false`、`prerelease=false` 的稳定 release；
- 文件名以 `MeetingAdvisor-` 开头、以 `.zip` 或 `.exe` 结尾的安装包；
- 排除 `latest.json`、源码归档和其他附件。

最新版选择：

- 在稳定 release 中按 GitHub 的 `created_at`（缺失时用 `published_at`）取最新；
- `tag_name` 必须是 `gui-vX.Y.Z`；
- macOS 资产匹配 `MeetingAdvisor-macos-arm64-*.zip`；
- Windows 资产匹配 `MeetingAdvisor-windows-x64-*.exe`；
- 下载 URL 必须以 `https://github.com/isaachan/meetingadvisor-client/releases/download/` 开头；
- 某个平台资产缺失时该平台回退到 release 页面，不猜测文件名拼 URL。

输出 `/var/www/meetingadvisor/stats/downloads.json`：

```json
{
  "schema": 1,
  "generated_at": "2026-12-05T11:40:00Z",
  "downloads": 3,
  "release": {
    "version": "0.1.0",
    "tag": "gui-v0.1.0",
    "published_at": "2026-12-05T01:20:11Z",
    "notes_url": "https://github.com/isaachan/meetingadvisor-client/releases/tag/gui-v0.1.0",
    "assets": {
      "macos-arm64": {
        "name": "MeetingAdvisor-macos-arm64-v0.1.0.zip",
        "url": "https://github.com/isaachan/meetingadvisor-client/releases/download/gui-v0.1.0/MeetingAdvisor-macos-arm64-v0.1.0.zip"
      },
      "windows-x64": {
        "name": "MeetingAdvisor-windows-x64-v0.1.0.exe",
        "url": "https://github.com/isaachan/meetingadvisor-client/releases/download/gui-v0.1.0/MeetingAdvisor-windows-x64-v0.1.0.exe"
      }
    }
  }
}
```

`release` 是可选字段：没有稳定 release 或信息非法时不写入，页面保留 release 页面兜底链接。字段保持 schema `1`，旧前端只读 `downloads` 不受影响。

## 官网页面

- 下载按钮默认指向：
  `https://github.com/isaachan/meetingadvisor-client/releases/latest`
- 页面加载时读取同源 `./stats/downloads.json`（`cache: no-store`）：
  - 更新累计下载数；
  - 把 macOS / Windows 按钮换成对应资产的直链；
  - 在按钮下显示 `最新版 vX.Y.Z`。
- 某个平台缺失或 manifest 拉取失败时，按钮保留 release 页面兜底，不展示错误版本。
- 二进制直接走 GitHub Release；官网不代理 40–70 MB 安装包。

## 刷新频率

`meetingadvisor-download-stats.timer` 每 **5 分钟**执行一次。client 发布稳定版后，最多 5 分钟官网即可拿到新链接；统计数也同步刷新。每 5 分钟调用一次 GitHub releases API 在 PAT 限额内可忽略。

## 口径边界

- 这是 GitHub Release 资产的下载次数，不是独立用户数。
- 重复点击、重试、自动更新、CI/自动化下载都会计入。
- 旧仓已删除的 release 无法恢复，累计从 `gui-v0.1.0` 开始。
- GitHub 的计数可能有分钟级延迟，不适合当作实时指标。
- 资产被重新上传或替换会重置该资产的计数；发布流程应保持 release 不可变。
- 用户浏览器仍需能访问 GitHub 才能下载二进制；这与客户端自动更新的网络前提一致。若后续内网无法访问 GitHub，再评估官网镜像或对象存储。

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
- `meetingadvisor-download-stats.timer`（每 5 分钟）

首次部署会立即执行一次；token 缺失、403、限流、网络失败、JSON 非法或 URL 非法只保留上一份 `downloads.json`，页面继续显示上一份数据或「—」。`downloads.json` 使用原子替换，带 `Cache-Control: no-cache`。

## 验收

```bash
sudo systemctl status meetingadvisor-download-stats.timer
sudo systemctl start meetingadvisor-download-stats.service
cat /var/www/meetingadvisor/stats/downloads.json
curl -sS http://meetingadvisor.nioint.com/stats/downloads.json
```

检查：

1. 下载数与 GitHub API 稳定 release 安装包之和一致，`latest.json`、源码包、prerelease 未计入。
2. macOS / Windows 按钮指向 `releases/download/gui-vX.Y.Z/...` 对应资产，状态显示最新版本。
3. 发布一个 prerelease 或 draft：官网版本不变化。
4. 发布新的稳定版：5 分钟内 `downloads.json` 的 `release.version` 与两个平台 URL 更新；页面刷新后按钮跟随。
5. 删除 token 或设置错误 token：服务失败，旧文件不变，页面继续用上一份数据或 release 页面兜底。

## 回滚

- 停止 `meetingadvisor-download-stats.timer`，页面保留最后一份文件。
- 删除 `downloads.json` 后页面回到「—」和 release 页面兜底。
- 彻底回滚可移除 `/etc/systemd/system/meetingadvisor-download-stats.*` 并 `systemctl daemon-reload`。
