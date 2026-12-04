# 会参谋官网

独立静态站点。无构建步骤或运行时依赖，直接把本目录作为静态站点的发布目录即可；资源使用相对路径，也可发布在子路径下。

内网部署：在官网服务器 `10.114.64.190` 执行 `scripts/official-site-up.sh`，入口为 `http://meetingadvisor.nioint.com/`；同域 `/prompt-studio/` 反代到本机 Studio。详见[部署说明](../docs/DEPLOYMENT.md#74-官网与-prompt-studio)。

从仓库根目录本地预览：

```sh
python3 -m http.server 18744 --bind 127.0.0.1 --directory official-site
```

在浏览器打开 <http://127.0.0.1:18744/>。`index.html` 包含页面和样式，`site.js` 负责两组分步演示和导航高亮。

下载区当前只提供平台和安装说明；下载次数、参与会议场次、会议总时长与建议条数为静态占位。后续接入见[根目录 TODO](../TODO.md)。演示暂用站内分步示例，拿到正式录屏后可替换对应演示区的内容。
