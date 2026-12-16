# Cloudflare 绕过指南

> 自动检测 Cloudflare 挑战 → 切换到隐身浏览器 → 透明绕过，无需手动干预。

## 概述

Crawlo 通过 `CloudflareBypassMiddleware` 自动检测 Cloudflare 的 JS Challenge / Turnstile / CAPTCHA 页面，并切换到隐身浏览器（CloakBrowser / Camoufox / Playwright）完成绕过。整个过程对爬虫代码透明。

## 快速开启

1.8 起 `CloudflareBypassMiddleware` 默认不启用（降级链默认使用的 CloakBrowser 属 `stealth` 可选依赖，
默认安装下不可用）。需要时在 `MIDDLEWARES` 中加入（优先级 355），并安装对应的隐身浏览器：

```python
# settings.py
MIDDLEWARES = {
    'crawlo.middleware.CloudflareBypassMiddleware': 355,
}
CLOUDFLARE_BYPASS_DOWNLOADER_CHAIN = ['cloakbrowser'] # 默认；依次尝试，可加 camoufox / playwright
```

```bash
pip install "crawlo[stealth] @ git+https://github.com/crawl-coder/Crawlo.git@v1.8.0rc1"   # CloakBrowser
```

## 原理

```
普通请求 → AioHttp/HttpX 下载器
 ↓
Cloudflare 挑战页面被检测到
 ↓
CloudflareBypassMiddleware 拦截
 ↓
切换请求到隐身浏览器（CloakBrowser/Camoufox/Playwright）
 ↓
浏览器完成 JS Challenge / Turnstile 验证
 ↓
缓存 cf_clearance 等 cookies；该域名被记为 Cloudflare 域名，后续请求直接走隐身浏览器并注入缓存的 cookies
```

### 检测标识

中间件按两步识别 Cloudflare 挑战页面：
1. **必要条件**：HTTP 状态码为 403 / 503 / 520–524（其他状态码直接放行）
2. **满足以下任一即判定为挑战**：
   - 响应头含 `cf-ray` 或 `cf-cache-status`
   - 页面含 "Just a moment" / "Checking your browser" 等文案，或 HTML 包含 `cf_chl_opt` / `challenge-platform` 等特征串

## 配置

```python
# settings.py
CLOUDFLARE_BYPASS_MAX_RETRIES = 2 # 单 URL 最多绕过尝试次数
CLOUDFLARE_BYPASS_DOWNLOADER_CHAIN = ['camoufox', 'cloakbrowser'] # 渐进式升级链：前一个失败自动换下一个
CLOUDFLARE_BYPASS_COOKIE_CACHE_ENABLED = True # 缓存并复用 cf_clearance 等 cookies
```

浏览器侧的等待时间由各下载器的超时配置控制（如 `BROWSER_TIMEOUT`、`BROWSER_LOAD_TIMEOUT`，单位毫秒）。

## 支持的隐身浏览器

| 下载器 | 特点 | 推荐场景 |
|--------|------|---------|
| **CloakBrowser**| 57 项 C++ 补丁，深度反检测 | 强对抗 Cloudflare reCAPTCHA/Turnstile |
| **Camoufox**| Firefox 内核，指纹随机化 | JS Challenge、中等防护 |
| **Playwright**| Chromium 内核，stealth 模式 | 轻量防护、快速绕过 |

## 使用示例

### 全站自动绕过

按上文"快速开启"启用中间件后即生效：任意请求命中挑战页都会触发绕过，无需按域名配置。

### 已知受保护域名直接用浏览器

已知某些站点必定有 Cloudflare 防护时，可以跳过"先用普通下载器被拦截"这一步，直接让这些请求走动态下载器：

```python
# settings.py
DYNAMIC_RENDER_DOMAINS = ['cloudflare-protected-site.com']
```

或在单个请求上指定：

```python
# spider.py
yield Request(
    url='https://protected-site.com',
    meta={'use_dynamic_loader': True},
    callback=self.parse,
)
```

走动态通道的请求由 `HYBRID_DEFAULT_DYNAMIC_DOWNLOADER` 指定的浏览器下载器处理。

## 与 HybridDownloader 协同

降级链依赖 HybridDownloader：中间件通过 `meta['dynamic_downloader_type']` 指定要切换的浏览器，而这个键只有 HybridDownloader 读取。因此 **HybridDownloader 是绕过生效的前提**（框架默认即是它）；若把 `DOWNLOADER` 设为单一下载器，降级链不会切换浏览器。

```python
DOWNLOADER = 'crawlo.downloader.HybridDownloader'
CLOUDFLARE_BYPASS_DOWNLOADER_CHAIN = ['cloakbrowser']

# 流程：
# 1. HybridDownloader 先用 AioHttp 发送请求
# 2. 检测到 Cloudflare → 中间件拦截
# 3. 自动切换到 CloakBrowser 完成验证
# 4. 该域名的后续请求直接走 CloakBrowser，并携带缓存的 cookies
```

## 性能建议

- CloakBrowser/Camoufox 启动有开销（1-3 秒），建议复用浏览器实例
- 验证通过获取的 cookies 有效期内可跳过后续绕过
- 静态资源（image/font/css 等扩展名）默认由 HybridDownloader 路由到协议下载器，不会主动启动浏览器；中间件本身没有按请求关闭绕过的开关

```python
BROWSER_MAX_PAGES = 10 # 浏览器最大页面数，复用实例
CLOUDFLARE_BYPASS_MAX_RETRIES = 2 # 减少无效等待
```

## 故障排查

| 现象 | 可能原因 | 解决 |
|------|---------|------|
| 一直绕不过 | 下载器不可用或不兼容 | 安装 CloakBrowser 或 Camoufox |
| 绕过超时 | 网络慢或验证复杂 | 调大 `BROWSER_TIMEOUT` / `BROWSER_LOAD_TIMEOUT` |
| 绕过失败返回 403 | IP 被标记 | 配合代理使用，切换 IP |
| 浏览器内存溢出 | 实例过多 | 调小 `BROWSER_MAX_PAGES` |
