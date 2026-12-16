# 中间件参考 (Middleware Reference)

> Crawlo 内置 11 个中间件，覆盖重试、代理、Header、限速、跨域、反爬等场景。

## 中间件链模型

Crawlo 使用洋葱模型：请求从外向内经过 `process_request`，响应从内向外经过 `process_response`。

```
Request → Offsite(400) → [CloudflareBypass(355)，需手动启用] → DynamicRender(350) → DefaultHeader(300) → DownloadDelay(200) → Downloader
Response ← Retry(600) ← ResponseCode(650) ← ResponseFilter(700) …（响应阶段数值小者先执行，Retry 最先）
```

优先级数值越大，越靠外层（越先处理请求、越后处理响应）。

## 内置中间件

### 1. RetryMiddleware — 自动重试

遇到网络错误或指定 HTTP 状态码时自动重试，支持指数退避和代理切换。

```python
# settings.py
MAX_RETRY_TIMES = 3 # 最大重试次数
RETRY_HTTP_CODES = [500, 502, 503] # 触发热重试的状态码
IGNORE_HTTP_CODES = [404] # 跳过不重试的状态码
RETRY_PRIORITY = -100 # 重试优先级调整（作用于用户优先级：负数=降低）；只在 RETRY_QUEUE_MODE='requeue' 时生效
RETRY_QUEUE_MODE = 'inline' # 默认 inline：在原任务内退避后重新下载；'requeue'：重新入队，退避期间不占并发槽
RETRY_EXCEPTIONS = [] # 自定义异常类型
```

重试退避：第 1 次等 1s，第 2 次等 2s，第 3 次等 4s（`min(2^(n-1), 30)`，单次最多 30 秒）。

开启代理时：网络错误 → 切换代理重试；HTTP 错误 → 继续使用当前代理。

### 2. ProxyMiddleware — 代理处理

自动为请求分配代理，支持静态列表和动态 API。**不在默认装配中**，
需手动注册后代理配置才生效。

```python
MIDDLEWARES = {
    'crawlo.middleware.ProxyMiddleware': 250,   # 内置建议优先级（BUILTIN_MIDDLEWARE_PRIORITIES）
}
PROXY_LIST = ["http://proxy1:8080", "http://proxy2:8080"]
PROXY_API_URL = "http://proxy-api.com/get-proxy"
```

详见 [代理配置指南](../guides/proxy-guide.md)。

### 3. DefaultHeaderMiddleware — 默认请求头 / User-Agent

为所有请求自动添加默认 Header，并设置 User-Agent（没有独立的 UserAgentMiddleware）：

```python
DEFAULT_REQUEST_HEADERS = {
 'Accept': 'text/html,application/xhtml+xml',
 'Accept-Language': 'zh-CN,zh;q=0.9',
}
USER_AGENT = 'Mozilla/5.0 ...' # 固定 UA（优先级最高）
USER_AGENT_TYPE = 'desktop' # desktop / mobile / all 等
```

随机轮换内置 UA 列表时，必须同时清空固定 UA：`USER_AGENT` 有非空默认值，只要它存在就不会轮换。

```python
USER_AGENT = None
USER_AGENT_ROTATION = True
USER_AGENT_TYPE = 'desktop'
```

### 4. DownloadDelayMiddleware — 下载延迟

控制请求之间的最小间隔：

```python
DOWNLOAD_DELAY = 1.0 # 请求间隔（秒）
RANDOMNESS = True # 是否加随机抖动
RANDOM_RANGE = [0.5, 1.5] # 抖动因子范围（延迟 × 因子）
```

### 5. DynamicRenderMiddleware — 动态渲染

按显式配置判定请求是否需要浏览器渲染（SPA、动态加载内容），
命中时给请求打 `use_dynamic_loader` / `use_protocol_loader` 标记，
由 HybridDownloader 据此切换下载器。**仅在配置显式命中时打标**：
未配置任何 DYNAMIC_RENDER_* 规则时不干预请求，HYBRID_* 路由规则
照常生效（详见 downloader-guide 的路由优先级说明）。

```python
DYNAMIC_RENDER_ENABLED = True
DYNAMIC_RENDER_DOMAINS = ['spa.example.com']        # 动态域名
DYNAMIC_RENDER_STATIC_DOMAINS = []                  # 强制静态域名
DYNAMIC_RENDER_URL_PATTERNS = [r'/app/', r'/#/']    # 动态 URL 模式
DYNAMIC_RENDER_STATIC_PATTERNS = [r'\.json$']       # 强制静态 URL 模式
DYNAMIC_RENDER_DEFAULT_DYNAMIC = False              # 默认回退视为动态
```

### 6. CloudflareBypassMiddleware — Cloudflare 绕过

检测 Cloudflare 挑战页面，自动切换到隐身浏览器绕过。1.8 起默认不启用（降级链中的 CloakBrowser
属 `stealth` 可选依赖），需要时加入 `MIDDLEWARES`：

```python
MIDDLEWARES = {'crawlo.middleware.CloudflareBypassMiddleware': 355}
CLOUDFLARE_BYPASS_MAX_RETRIES = 2
CLOUDFLARE_BYPASS_DOWNLOADER_CHAIN = ['cloakbrowser'] # 依次尝试，可加 camoufox / playwright
```

详见 [Cloudflare 绕过指南](../guides/cloudflare-bypass.md)。

### 7. OffsiteMiddleware — 跨域过滤

自动过滤 `allowed_domains` 之外的请求：

```python
# spider.py
allowed_domains = ['example.com']

# 自动生效，无需额外配置
```

> 注：框架没有 PriorityMiddleware。深度优先级由调度器按 `DEPTH_PRIORITY` 处理，不经过中间件。

### 8. RequestIgnoreMiddleware — 请求忽略统计

订阅 `IGNORE_REQUEST` 事件，记录被忽略请求（`IgnoreRequestError`）的数量、原因和域名分布，
无配置项；要忽略某类请求，
需在自定义中间件中 `raise IgnoreRequestError(...)`。

### 9. ResponseCodeMiddleware — 状态码统计

按状态码及其分类（2xx/3xx/4xx/5xx）记录统计信息和日志，不修改、不丢弃响应。无配置项。

### 10. ResponseFilterMiddleware — 响应过滤

按 HTTP 状态码过滤响应（默认只放行 2xx），不放行时抛出 `HttpError`（`IgnoreRequestError` 的子类，
`.status` 为状态码、`.response` 为原响应）。被过滤的响应如何处理由 `LEGACY_RESPONSE_PASSTHROUGH` 决定：

- `True`（1.8 默认）：响应仍交给 callback（1.7 行为），每个状态码 WARNING 一次；
- `False`（2.0 默认）：交给 errback（`failure.value` 为 `HttpError`），计 `response_filtered/<状态码>`。

以下情况放行（交给 callback）：状态码在 `ALLOWED_RESPONSE_CODES` 中、在 `Spider.handle_httpstatus_list` 中、
在 `meta['handle_httpstatus_list']` 中，或设置了 `meta['handle_httpstatus_all'] = True`；`DENIED_RESPONSE_CODES` 优先于放行列表。
其他中间件在 `process_response` 中抛 `IgnoreRequestError` 时一律交给 errback。路由细节见[请求生命周期](request-lifecycle.md)。

```python
ALLOWED_RESPONSE_CODES = [404] # 额外放行的状态码
DENIED_RESPONSE_CODES = [] # 强制拒绝的状态码
```

### 11. FileMiddleware — 附件下载

**不在默认装配中**。对 `request.meta['download_attachment']` 为真（或为配置 dict）的请求，
将响应内容保存为附件文件：

```python
ATTACHMENT_DOWNLOAD_DIR = './attachments' # 文件存储目录
ATTACHMENT_MAX_FILE_SIZE = 50 * 1024 * 1024 # 最大文件大小
```

---

## 优先级参考

数值来自默认 `MIDDLEWARES` 与 `BUILTIN_MIDDLEWARE_PRIORITIES`。请求阶段数值大者先执行，响应阶段数值小者先执行。

| 中间件 | 默认优先级 | 说明 |
|--------|----------|------|
| RequestIgnoreMiddleware | 100 | 默认启用 |
| DownloadDelayMiddleware | 200 | 默认启用 |
| ProxyMiddleware | 250 | 需手动启用（建议值） |
| DefaultHeaderMiddleware | 300 | 默认启用 |
| DynamicRenderMiddleware | 350 | 默认启用 |
| CloudflareBypassMiddleware | 355 | 需手动启用（1.8 起默认不启用） |
| OffsiteMiddleware | 400 | 默认启用 |
| FileMiddleware | 550 | 需手动启用（建议值） |
| RetryMiddleware | 600 | 默认启用；响应阶段先于 ResponseCode/ResponseFilter |
| ResponseCodeMiddleware | 650 | 默认启用 |
| ResponseFilterMiddleware | 700 | 默认启用 |

## 自定义中间件

```python
# middlewares.py
from crawlo.middleware import BaseMiddleware

class CustomMiddleware(BaseMiddleware):
    def process_request(self, request, spider):
        # 修改请求
        request.headers['X-Custom'] = 'value'
        return None  # 返回 None 继续执行；返回 Request 会中止当前请求并改为调度该请求

    def process_response(self, request, response, spider):
        # 修改响应
        return response

    def process_exception(self, request, exception, spider):
        # 处理异常
        return None  # 继续抛给下一个中间件
```

```python
# settings.py
MIDDLEWARES = {
 'myproject.middlewares.CustomMiddleware': 500,
}
```
