# Prompt Studio 内网子路径接入方案

状态：代码已实现；nginx 与服务器配置待部署。

## 目标与现状

将运行在 `10.114.64.190:8765` 的 Prompt Studio 接入现有内网域名：

```text
http://meeting-advisor.nioint.com/prompt-studio/
    └─ DNS → 10.112.238.232:80 (nginx)
                └─ HTTP → 10.114.64.190:8765/
```

`meeting-advisor.nioint.com` 已解析到 `10.112.238.232`，不需要新增或修改 DNS 记录。两台服务器之间的网络连通由部署环境确认。现有 nginx 只转发 `/oauth/callback`、`/nsdp/submit`、`/jira/submit`、`/gui/` 和 `/admin/`，其余路径返回 404；规则由 `scripts/prod-up.sh` 生成，每次执行都会覆盖 `/etc/nginx/sites-available/meeting-advisor`。

Prompt Studio 的 HTTP 服务在根路径提供页面和 `/api/*`。当前前端以绝对路径请求 `/api/*`，因此单独增加 nginx 反代后，页面虽然能打开，API 请求仍会发往 `meeting-advisor.nioint.com/api/*`，落入现有的 404 规则。

## 改动清单

### 1. nginx：增加子路径反代

在 `scripts/prod-up.sh` 生成的现有 `server` 块中、`location / { return 404; }` 之前加入：

```nginx
location = /prompt-studio {
    return 301 /prompt-studio/;
}

location ^~ /prompt-studio/ {
    proxy_pass http://10.114.64.190:8765/;
    client_max_body_size 3m;
    proxy_set_header Host $host;
    proxy_set_header X-Forwarded-Host $host;
    proxy_set_header X-Forwarded-Proto $scheme;
    proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
}
```

`location` 和 `proxy_pass` 末尾的 `/` 是有意配置：`/prompt-studio/` 对上游变成 `/`，`/prompt-studio/api/health` 对上游变成 `/api/health`。现有路径和兜底 404 规则保持原样。

`client_max_body_size 3m` 是必需的：Prompt Studio 接受约 2 MB 的 transcript/scene，nginx 默认 1 MB 会在到达应用前返回 413。

### 2. 前端：API 请求跟随页面所在目录

修改 `prompt-studio/src/prompt_studio/static/index.html`，新增 `apiUrl(path)`，让 `api(path, options)` 基于页面目录解析 API 地址：

```javascript
function apiUrl(path) {
  return new URL(path.replace(/^\/+/, ''), document.baseURI);
}

async function api(path, options) {
  const response = await fetch(apiUrl(path), options);
  // ...
}
```

页面从 `/prompt-studio/` 打开时，`/api/config` 会请求 `/prompt-studio/api/config`；从 `http://10.114.64.190:8765/` 直接打开时，仍请求 `/api/config`。后端 `web_http.py` 的根路径和 API 路由无需改变。`/prompt-studio` 必须重定向到带尾部 `/` 的地址，才能保证相对 URL 的基准目录正确。

自动化测试在 `prompt-studio/tests/test_frontend.py`，覆盖根路径和 `/prompt-studio/` 两种 `document.baseURI`。

### 3. 文档与部署

- 在 Prompt Studio 使用手册中补充域名访问地址及其与 `:8765` 直连的关系。
- 将 nginx 规则写进 `scripts/prod-up.sh`，避免下次生产部署覆盖手工配置。
- 在 `10.114.64.190` 更新 Prompt Studio 代码并重新部署服务，确保安装目录中的 `static/index.html` 已更新；确认服务监听 `10.114.64.190:8765` 可达。
- 在 `10.112.238.232` 更新 nginx 配置后运行 `nginx -t`，检查通过再 reload nginx。若通过完整 `prod-up.sh` 部署，需遵守现有脚本的停服务与 Git 工作区检查流程。

## 验收

1. 从 nginx 主机访问 `http://10.114.64.190:8765/api/health`，确认上游可达。
2. 打开 `http://meeting-advisor.nioint.com/prompt-studio/`，确认页面加载，配置和提示词数据正常显示。
3. 请求 `http://meeting-advisor.nioint.com/prompt-studio/api/health`，确认与上游健康接口一致；检查解析、开始/暂停/继续/停止重放、读取运行状态、保存提示词（以及使用时的切换模型）的 API 请求均带 `/prompt-studio/` 前缀。
4. 访问不带尾部 `/` 的 `/prompt-studio`，确认跳转到 `/prompt-studio/`。
5. 通过反代保存接近 2 MB 的 transcript/scene，确认不出现 nginx 413。
6. 回归 `/gui/`、`/admin/`、`/oauth/callback` 等现有入口，并确认无关路径仍返回 404。

此方案只涉及内网域名的 HTTP 反代；公网 DNS 与此前单独规划的 OAuth 回调入口不在本次改动范围内。
