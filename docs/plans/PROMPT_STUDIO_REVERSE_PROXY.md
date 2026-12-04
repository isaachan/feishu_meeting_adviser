# Prompt Studio 内网反代

官网与 Prompt Studio 部署在官网服务器 `10.114.64.190`，共用 `meetingadvisor.nioint.com` 的内网 HTTP nginx 站点。根路径由 nginx 直接托管官网静态文件，`/prompt-studio/` 反代到同机 `127.0.0.1:8765`。Prod 管理域名不代理 Studio。

## 部署

1. 在官网服务器配置 `scripts/prompt-studio.env`，设 `PROMPT_STUDIO_HOST=127.0.0.1`。已有 Studio 进程先用 `scripts/prompt-studio-down.sh` 停止，再运行 `scripts/prompt-studio-up.sh`。完整配置见[使用手册](PROMPT_STUDIO_MANUAL.md#11-ubuntu-systemd-服务)。
2. 运行 `scripts/official-site-up.sh` 发布官网和同域 nginx 配置。如果 Studio 使用非默认端口，执行时传入相同的 `PROMPT_STUDIO_PORT`。

nginx 将 `/prompt-studio` 重定向到带尾斜杠的 `/prompt-studio/`。前端根据页面目录生成 API URL；`proxy_pass` 保留尾斜杠，将 `/prompt-studio/api/health` 映射为上游 `/api/health`。反代请求体上限为 `3m`，以容纳 Studio 支持的约 2 MB 重放内容。

## 验收

- 打开 `http://meetingadvisor.nioint.com/`，确认官网和静态资源正常。
- 打开 `http://meetingadvisor.nioint.com/prompt-studio`，确认跳转后页面正常，且 `/prompt-studio/api/health` 和重放请求成功。
- 独立走查管理域名的运维台、GUI 和 OAuth 入口，见[生产部署说明](../DEPLOYMENT.md)。
