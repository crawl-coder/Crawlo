# 下载器选择与使用指南

Crawlo 提供了多种下载器，覆盖从简单静态页面到高强度反爬站点的全场景需求。本文帮你快速选型并上手。

---

## 下载器总览

各下载器声明的能力（HTTP/2、TLS 指纹、JavaScript）与安装方式见由源码生成的[下载器能力表](../reference/downloaders.md)。

| 下载器 | 类型 | 反检测能力 | 速度 | 内存占用 | 适用场景 |
|--------|------|-----------|------|---------|---------|
| **AioHttpDownloader**| 协议 | 无 | 最快 | 极低 | 静态页面、API 接口 |
| **HttpXDownloader**| 协议 | HTTP/2 支持 | 最快 | 极低 | 需要 HTTP/2 的 API |
| **CurlCffiDownloader**| 协议 | TLS 指纹模拟 | 快 | 低 | Cloudflare 5 秒盾、TLS 检测 |
| **PlaywrightDownloader**| 浏览器 | JS 注入（基础） | 中 | 中 | 需要 JS 渲染的 SPA 页面 |
| **CamoufoxDownloader**| 浏览器 | 浏览器指纹伪装（Firefox） | 中慢 | 中高 | 浏览器指纹检测、Akamai |
| **CloakBrowserDownloader**| 浏览器 | C++ 补丁（Chromium） | 中慢 | 高 | 高强度反爬、Cloudflare |
| **DrissionPageDownloader**| 浏览器 | JS 注入（基础） | 中 | 中 | 国产环境、简单动态页面 |
| **HybridDownloader**| 混合 | 协议+动态自动切换 | 动态 | 低→动态 | 复杂场景，推荐默认使用 |

---

## 如何选择下载器

**首选：HybridDownloader（框架默认）**。它会根据请求类型自动在协议层和动态层间切换，大部分场景不用手动选下载器。

需要手动指定时的决策路径：

```
目标页面需要 JS 渲染吗？
├── 否 → 使用协议下载器
│ ├── 普通 API → AioHttpDownloader
│ ├── 需要 HTTP/2 → HttpXDownloader
│ └── Cloudflare / TLS 检测 → CurlCffiDownloader
│
└── 是 → 站点有反爬检测吗？
 ├── 无 → PlaywrightDownloader（最轻量）
 ├── 中文生态 → DrissionPageDownloader
 ├── 浏览器指纹检测 → CamoufoxDownloader（Firefox）
 └── 高强度反爬 → CloakBrowserDownloader（Chromium）

也可以直接用 HybridDownloader，让它按规则自动选择。
```

---

## 混合下载器 (HybridDownloader)

**推荐方式**：使用 HybridDownloader 自动在协议和浏览器下载器间智能切换，无需手动判断。

```python
# settings.py
DOWNLOADER = 'hybrid' # 短名称（推荐），或 'crawlo.downloader.HybridDownloader'
```

**框架默认使用的就是 HybridDownloader**，不配置 DOWNLOADER 即可。

### 工作原理

HybridDownloader 维护两类下载器：
- **协议下载器**：默认 aiohttp，处理普通 HTTP 请求（快）
- **动态下载器**：默认 playwright，处理需要 JS 渲染的请求（稳）

动态下载器**懒加载**——首次匹配动态请求时才初始化浏览器，不浪费内存。

### 自动路由规则

按以下顺序判定，先命中者生效：

1. **请求标记**：`meta={'use_dynamic_loader': True}` → 动态下载器；`meta={'use_protocol_loader': True}` → 协议下载器
2. **URL 模式**：`DYNAMIC_RENDER_URL_PATTERNS` 命中 → 动态层；`DYNAMIC_RENDER_STATIC_PATTERNS` 命中 → 协议层
3. **域名匹配**：`DYNAMIC_RENDER_DOMAINS` 命中 → 动态层；`DYNAMIC_RENDER_STATIC_DOMAINS` 命中 → 协议层
4. **文件扩展名**：`.js` / `.css` / `.jpg` / `.png` / `.pdf` / `.zip` 等静态资源 → 协议层
5. **默认**：其余走协议下载器

> **与 DynamicRenderMiddleware 的分工**：请求标记之所以优先级最高，
> 是因为它代表"用户显式指定"。1.8 起 HybridDownloader 与
> DynamicRenderMiddleware 共用同一套路由规则（`DYNAMIC_RENDER_URL_PATTERNS /
> STATIC_PATTERNS / DOMAINS / STATIC_DOMAINS`），只需配置 `DYNAMIC_RENDER_*`
> 一处。旧的 `HYBRID_DYNAMIC_*` / `HYBRID_PROTOCOL_*` 路由键仍作为弃用别名与新键合并生效
> （设置时发出 DeprecationWarning，计划 2.0 删除），见 [弃用清单](../reference/DEPRECATION.md)。

### 配置示例

```python
# settings.py
# 默认协议下载器（默认 aiohttp；需要 HTTP/2 时用 'httpx'）
HYBRID_DEFAULT_PROTOCOL_DOWNLOADER = 'aiohttp'

# 默认动态下载器
HYBRID_DEFAULT_DYNAMIC_DOWNLOADER = 'playwright' # 或 'camoufox' / 'cloakbrowser'

# 特定域名自动走浏览器
DYNAMIC_RENDER_DOMAINS = ['www.cloudflare-site.com', 'spa.example.com']

# URL 正则匹配
DYNAMIC_RENDER_URL_PATTERNS = [r'.*/captcha.*', r'.*/dashboard.*']
```

### 请求级控制

```python
from crawlo import Request

# 强制使用浏览器
yield Request(
    url='https://example.com/spa-page',
    meta={'use_dynamic_loader': True}
)

# 强制使用特定动态下载器（仅 HybridDownloader 读取；不可用时回退到默认动态下载器）
yield Request(
    url='https://high-protection-site.com',
    meta={
        'use_dynamic_loader': True,
        'dynamic_downloader_type': 'cloakbrowser',  # 指定下载器
    }
)
```

---

## 路由验证矩阵

上述路由行为由四场景端到端测试覆盖
（`tests/integration/test_hybrid_static_dynamic_matrix.py`），
每种"列表页/详情页动静组合"都实跑验证：

| 场景 | 列表页 | 详情页 | 实际路由 | 验证点 |
|------|--------|--------|----------|--------|
| 1 | 静态 | 动态 | httpx → Playwright | 最常见组合：列表直出链接，详情需 JS 渲染 |
| 2 | 动态 | 静态 | Playwright → httpx | SPA 列表 + 接口化详情，反向组合 |
| 3 | 动态 | 动态 | Playwright → Playwright | 懒加载动态下载器复用，全浏览器链路 |
| 4 | 静态 | 静态 | 纯协议（不触发浏览器） | 确认无动态规则时不初始化浏览器 |

> 表中协议层显示为 httpx，是因为该测试显式设置了 `HYBRID_DEFAULT_PROTOCOL_DOWNLOADER = "httpx"`；
> 框架默认的协议下载器是 aiohttp。

**测试的真实性保证**：mock 站点的动态页内容由页面内同步 JavaScript 注入
（`<script>` 写入 title），协议下载器抓到的只有空壳——断言 title 前缀
（`DYN-n` / `STATIC-n`）能真实区分请求走了哪条通道，而非仅"跑通"。

**运行方式**：测试标记为 `browser`（CI 自动跳过），本地需真实浏览器：

```bash
# 复用系统 Chrome（无需 playwright install）
PLAYWRIGHT_REAL_CHROME=True python -m pytest \
    tests/integration/test_hybrid_static_dynamic_matrix.py -k scenario -v

# 单独跑某个场景
python -m pytest \
    "tests/integration/test_hybrid_static_dynamic_matrix.py::test_scenario_1_static_list_dynamic_detail" -v
```

**队列正交性**：四场景另以 `test_hybrid_matrix_on_queue` 在内存队列与
Redis 队列下各跑一遍（4 场景 × 2 队列 = 8 组），全部通过且耗时一致
（差异由浏览器渲染主导，队列后端不构成可观测影响）——下载层路由决策
与调度层队列后端完全解耦：

| 场景 | 内存队列 | Redis 队列 |
|------|---------|-----------|
| s1 静列动详 | ✅ 1.90s | ✅ 1.95s |
| s2 动列静详 | ✅ 1.96s | ✅ 1.38s |
| s3 全动     | ✅ 5.08s | ✅ 5.09s |
| s4 全静     | ✅ 0.07s | ✅ 0.07s |

> 通过 `CrawlerProcess().crawl(spider, settings={...})` 显式指定的
> `QUEUE_TYPE` 等框架启动键同样生效（以最高优先级参与框架初始化）。

> 场景间通过唯一 spider name 隔离去重指纹：AioRedisFilter 的指纹 key
> 含 spider name 且持久于 Redis，同 spider 重爬同 URL 会被去重拦截——
> 这是分布式去重的正确语义，测试与生产同构。

---

## 下载器能力表与 HTTP/2

每个下载器以类属性 `capabilities` 声明能力（1.8 起），框架据此路由：

| 下载器 | `capabilities` | HTTP/2 | 代理类型 | TLS 指纹 | 流式体积上限（`DOWNLOAD_MAXSIZE`） |
|--------|----------------|--------|---------|---------|------|
| AioHttpDownloader | — | 否（HTTP/1.1） | HTTP | 否 | 是 |
| HttpXDownloader | `http2`（安装 h2 时） | 是（Crawlo 依赖 `httpx[http2]`，默认已包含 h2） | HTTP（SOCKS 需 `httpx[socks]`） | 否 | 是 |
| CurlCffiDownloader | `http2`、`tls_fingerprint` | 是（ALPN 协商） | HTTP / SOCKS | 是 | 是 |
| Playwright / Camoufox / CloakBrowser / DrissionPage | `http2`、`javascript` | 由浏览器协商 | 浏览器上下文代理 | 真实浏览器 | 否 |

开启 HTTP/2 不需要记下载器名：

```python
# settings.py —— 全部协议请求走 HTTP/2
DOWNLOAD_HTTP2 = True
# 依次尝试的 HTTP/2 下载器（默认 httpx，其次 curl_cffi）
HYBRID_HTTP2_DOWNLOADERS = ['httpx', 'curl_cffi']

# 或只对单个请求开启 / 关闭
yield Request(url, meta={'http2': True})
```

- 默认的 `HybridDownloader` 把这些请求从 aiohttp 路由到第一个可用且支持 HTTP/2 的下载器；
  `DOWNLOAD_HTTP2=True` 但没有可用实现时启动即报错并给出安装命令；只设了 `meta['http2']` 时
  记录一次警告并按 HTTP/1.1 下载。
- 直接指定了不支持 HTTP/2 的下载器（如 `DOWNLOADER='crawlo.downloader.AioHttpDownloader'`）
  同时 `DOWNLOAD_HTTP2=True` 时启动报错。

---

## 协议下载器

### AioHttpDownloader（Hybrid 的默认协议下载器）

最轻量的下载器，适合绝大多数静态页面。默认的 HybridDownloader 已用它处理协议请求，无需额外配置；
只有想完全不经过 Hybrid 路由（所有请求都走 aiohttp）时才单独指定：

```python
# settings.py — 单独使用（会关闭 Hybrid 的动态路由）
DOWNLOADER = 'crawlo.downloader.AioHttpDownloader'
```

### HttpXDownloader

与 aiohttp 类似，额外支持 HTTP/2。

```python
DOWNLOADER = 'crawlo.downloader.HttpXDownloader'
```

### CurlCffiDownloader

模拟浏览器 TLS 指纹，绕过基于 TLS 的检测。

`curl-cffi` 是 Crawlo 的基础依赖，随 crawlo 一并安装，无需额外安装。

```python
DOWNLOADER = 'crawlo.downloader.CurlCffiDownloader'
```

### 协议下载器的共同行为

**超时**：`DOWNLOAD_TIMEOUT`（默认 15，可为小数）与 `Request(timeout=)` / `meta['download_timeout']`（优先）
是单次尝试的超时。三个协议下载器含义一致：等待响应（读取）最长为完整超时，aiohttp 另以它作为单次请求的总时长上限；
建立连接的超时更短（aiohttp 为 33%、上限 10 秒，httpx 为 17%、上限 5 秒），连不上时尽快失败。
1.8.1 起超时按浮点数读取（此前按整数截断，`0.5` 变成 `0`），aiohttp / httpx 的读取超时由 50% 改为完整超时。
重试请求与经代理的请求在 httpx / curl_cffi 上仍使用更严格的超时（沿用 1.8.0）。

协议库自身超时之外还有一层"绝对超时"兜底（`DOWNLOAD_TIMEOUT` × 2，重试 / 经代理时 × 2.67），只在协议库没能按时结束
时触发。超时失败时 errback 收到 `DownloadError`，原异常在 `failure.value.original`（也在 `__cause__`），
文案说明是哪一阶段超时、超时多少秒；绝对超时兜底的文案会注明直连还是经代理。

**重定向**：重定向由协议库在下载器内部跟随（`allow_redirects=False` 时返回 3xx 本身）。启用 `allowed_domains`
（`OffsiteMiddleware`）时，下载器在跟随每一跳之前检查目标，跳到域外时停止并交给 errback（`IgnoreRequestError`，
计入 `offsite_request_count`），目标站不会被请求。重定向环 / 超过最大跳数是确定性错误，不重试。

**连接池**：`CONNECTION_POOL_LIMIT` 限制同时在用的连接数。aiohttp 下载器（及默认的 HybridDownloader）还限制空闲
keep-alive 连接总数：超过进程文件描述符软上限的一半减去在用连接数时（FD 上限 1024、连接池 100 时约 400 个），
关闭最久未用的空闲连接，访问上万个不同域名时 FD 数保持有界。单域名或少量域名时不会触发，连接复用不受影响。

---

## 浏览器下载器

### PlaywrightDownloader

基础浏览器渲染下载器，适合需要 JS 渲染但无强反爬的站点。

```bash
pip install "crawlo[render]"
playwright install chromium
```

```python
# settings.py
DOWNLOADER = 'crawlo.downloader.playwright_downloader.PlaywrightDownloader'

# 浏览器通用配置（对所有浏览器下载器生效）；
# 仅需单独覆盖 Playwright 时再用 PLAYWRIGHT_HEADLESS 等前缀键
BROWSER_HEADLESS = True
BROWSER_BLOCK_RESOURCES = ['image', 'font', 'media'] # 加速加载
BROWSER_STEALTH_LEVEL = 'basic' # 基础反检测
```

**请求级控制**：

```python
yield Request(
    url='https://spa-site.com/page',
    meta={
        'use_dynamic_loader': True,
        'playwright_wait_strategy': 'networkidle',
        'dynamic_actions': [
            {'type': 'click', 'params': {'selector': '#load-more'}},
            {'type': 'scroll_to_bottom', 'params': {'max_no_content': 3}},
        ]
    }
)
```

### CamoufoxDownloader

基于 Firefox C++ 补丁的反检测浏览器，适合中度反爬站点。

```bash
pip install "crawlo[render]"
python -m camoufox fetch   # 首次使用需下载 Camoufox 浏览器
```

```python
DOWNLOADER = 'crawlo.downloader.camoufox_downloader.CamoufoxDownloader'
```

### CloakBrowserDownloader

基于 Chromium C++ 补丁的反检测浏览器。适合 Cloudflare、reCAPTCHA v3 等高强度反爬站点。

详见 → [CloakBrowser 使用指南](cloakbrowser-guide.md)

---

## 通用请求级操作

以下请求级 `meta` 配置的支持情况因下载器而异：

- **等待策略、资源屏蔽**：Playwright（`playwright_*` 前缀）与 CloakBrowser（`cloakbrowser_*` 前缀）支持。
- **`dynamic_actions` / `pagination_actions`**：Playwright、CloakBrowser、DrissionPage 支持。
- CamoufoxDownloader 不读取上述请求级配置。

### 等待策略

| 值 | 说明 |
|----|------|
| `auto` | 自动判断（默认） |
| `networkidle` | 等待网络空闲 |
| `domcontentloaded` | DOM 加载完成即返回 |
| `element` | 等待指定元素出现（选择器见 `*_wait_element` meta） |

```python
meta={'cloakbrowser_wait_strategy': 'networkidle'} # CloakBrowser
meta={'playwright_wait_strategy': 'networkidle'} # Playwright
```

### 资源屏蔽

屏蔽不需要的资源可以显著加速页面加载：

```python
meta={'cloakbrowser_block_resources': ['image', 'font', 'media', 'stylesheet']}
```

### 页面操作 (dynamic_actions)

所有浏览器下载器共享统一的页面操作接口：

```python
meta={
    'dynamic_actions': [
        # 等待
        {'type': 'wait', 'params': {'timeout': 3000}},
        # 点击（选择器一律放在 params 中，写在动作顶层会被忽略）
        {'type': 'click', 'params': {'selector': '#accept-cookies'}},
        # 点击后等待网络空闲
        {'type': 'click_and_wait', 'params': {'selector': '#load-more', 'wait_for': 'networkidle'}},
        # 填写表单
        {'type': 'fill', 'params': {'selector': '#search-input', 'value': '关键词'}},
        # 滚动到底部
        {'type': 'scroll_to_bottom', 'params': {'scroll_delay': 500, 'max_no_content': 3}},
        # 滚动到指定位置
        {'type': 'scroll', 'params': {'position': 'bottom'}},
        # 执行 JavaScript
        {'type': 'evaluate', 'params': {'script': 'window.scrollTo(0, document.body.scrollHeight)'}},
    ]
}
```

### 翻页操作 (pagination_actions)

```python
meta={
    'pagination_actions': [
        {'type': 'scroll', 'params': {'count': 3, 'distance': 500, 'delay': 1000}},
        {'type': 'click', 'params': {'selector': '.next-page', 'count': 2, 'delay': 2000}},
        {'type': 'evaluate', 'params': {'script': 'loadNextPage()'}},
    ]
}
```

---

## 常见问题

### Q: 协议下载器和浏览器下载器可以混用吗？

**可以**。使用 HybridDownloader 即可自动路由，也可以在请求中通过 `meta['use_dynamic_loader']` 手动控制。

### Q: 浏览器下载器占用内存太大怎么办？

1. 减小 `BROWSER_MAX_PAGES` 限制标签页数量
2. 启用 `BROWSER_BLOCK_RESOURCES` 屏蔽图片/字体等
3. 仅对需要 JS 渲染的 URL 使用浏览器下载器

### Q: Playwright 被检测了怎么办？

逐步升级：Playwright → Camoufox → CloakBrowser。详见 [CloakBrowser 使用指南](cloakbrowser-guide.md)。

---

## 相关文档

- [CloakBrowser 使用指南](cloakbrowser-guide.md) — 高强度反爬专用下载器
- [配置指南](configuration/index.md) — 全局配置详解
- [核心组件](../concepts/core-components.md) — 框架组件概述
