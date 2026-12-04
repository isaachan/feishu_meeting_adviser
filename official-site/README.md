# 会参谋官网

独立静态站点。无构建步骤或运行时依赖，直接把本目录作为静态站点的发布目录即可；资源使用相对路径，也可发布在子路径下。

内网部署：在官网服务器 `10.114.64.190` 执行 `scripts/official-site-up.sh`，入口为 `http://meetingadvisor.nioint.com/`；同域 `/prompt-studio/` 反代到本机 Studio。详见[部署说明](../docs/DEPLOYMENT.md#74-官网与-prompt-studio)。

从仓库根目录本地预览：

```sh
python3 -m http.server 18744 --bind 127.0.0.1 --directory official-site
```

在浏览器打开 <http://127.0.0.1:18744/>。`index.html` 包含页面和样式，`site.js` 负责两组分步演示、导航高亮和累计统计加载。

下载区当前只提供平台和安装说明；下载次数仍为静态占位。参与会议场次、累计辅助时长与建议条数由部署脚本安装的定时任务拉取到 `stats/stats.json` 后展示；拉取失败时保留上一份，从未成功时显示「—」。口径、部署与回滚见[公开统计方案](../docs/plans/PUBLIC_STATS.md)。演示暂用站内分步示例，拿到正式录屏后可替换对应演示区的内容。

本地预览时可直接创建 `official-site/stats/stats.json` 验证动态数字，例如：

```sh
mkdir -p official-site/stats
printf '%s\n' '{"schema":1,"generated_at":"2026-12-04T10:00:00Z","meetings":128,"minutes":6420,"suggestions":386}' \
  > official-site/stats/stats.json
```
