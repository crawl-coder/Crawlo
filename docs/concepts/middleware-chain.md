# 中间件链

中间件是 Crawlo 框架的核心扩展机制，用于处理请求和响应。

---

## 中间件架构

```
（优先级：Middleware 1 > Middleware 2 > Middleware 3，数值大者在外层）

Request → [Middleware 1] → [Middleware 2] → [Middleware 3] → Downloader
 ↓ ↓ ↓
 process_request process_request process_request

Response ← [Middleware 1] ← [Middleware 2] ← [Middleware 3] ← Downloader
 ↓ ↓ ↓
 process_response process_response process_response
```

---

## 中间件接口

Crawlo 只有一类中间件（作用于下载前后，类似 Scrapy 的下载器中间件），**没有 Spider 中间件**。
自定义中间件需继承 `crawlo.middleware.BaseMiddleware`（或自行提供 `create_instance(crawler)` 类方法），否则加载时报 `MiddlewareInitError`：

```python
from crawlo.middleware import BaseMiddleware

class MyMiddleware(BaseMiddleware):
 def process_request(self, request, spider):
 """处理请求（下载前）"""
 # 可以修改请求
 request.headers['User-Agent'] = 'Mozilla/5.0'
 
 # 可以返回三种类型：
 # 1. None - 继续处理下一个中间件
 # 2. Response - 跳过下载，直接返回响应
 # 3. Request - 中止后续中间件，改为处理返回的新请求（见下方“执行顺序”）
 
 return None
 
 def process_response(self, request, response, spider):
 """处理响应（下载后）"""
 # 可以修改响应
 if response.status == 403:
 # 返回 Request 会重新下载
 request.meta['use_proxy'] = True
 return request
 
 # 正常响应
 return response
 
 def process_exception(self, request, exception, spider):
 """处理下载异常"""
 # 返回 Request/Response 会接管异常（后续中间件不再调用）
 # 返回 None 会传递给下一个中间件；全部返回 None 时异常继续抛出
 return None
```

---

## 内置中间件

### 默认启用的中间件

| 中间件 | 优先级 | 功能 |
|--------|--------|------|
| **RequestIgnoreMiddleware**| 100 | 处理被忽略的请求 |
| **DownloadDelayMiddleware**| 200 | 下载延迟 |
| **DefaultHeaderMiddleware**| 300 | 默认请求头 / User-Agent |
| **DynamicRenderMiddleware**| 350 | 动态渲染路由 |
| **CloudflareBypassMiddleware**| 355 | Cloudflare 绕过 |
| **OffsiteMiddleware**| 400 | 站外过滤 |
| **RetryMiddleware**| 600 | 重试处理 |
| **ResponseCodeMiddleware**| 650 | 状态码统计 |
| **ResponseFilterMiddleware**| 700 | 响应状态码过滤 |

另有 `ProxyMiddleware`（建议 250）、`FileMiddleware`（建议 550）需手动启用。

### 配置中间件

```python
# settings.py —— 与默认 MIDDLEWARES 合并，值为 0/None 表示禁用
MIDDLEWARES = {
 'crawlo.middleware.ProxyMiddleware': 250,
 'myproject.middlewares.MyMiddleware': 500,
}
```

**优先级规则**（实际执行序，由 arch 守护测试锁定）：
- 数字越大，越靠外层
- `process_request` 按优先级**降序**执行（数字大者先处理请求）
- `process_response` 按优先级**升序**执行（数字小者先处理响应）

**插入位置对照表**（自定义中间件选值参考）：

| 想插在哪一层 | 推荐数值 | 说明 |
|---|---|---|
| 请求端最早介入（统一改写 URL / 签名认证） | ≥ 650 | 最外层，先于一切内置请求逻辑 |
| 反爬簇之前、站外过滤之后 | 401~450 | 可假定 URL 已通过 Offsite 检查，且先于浏览器渲染 |
| 默认自定义档（`MiddlewarePriority.CUSTOM`） | 500 | 位于 Retry 簇与反爬簇之间（框架默认档位） |
| 紧贴下载器前最后修改（末刻 header/代理） | 100~250 | 之后仅剩下载器 |

> ⚠ **响应端警告**：响应阶段数值小者先执行。若自定义中间件取值小于 600，
> 它会先于 `RetryMiddleware` 看到错误状态码——请勿在此丢弃可重试状态码
> （502/503 等），否则重试机制失效。同理，CloudflareBypass(355) 需要在
> 响应端看到挑战页原始响应，请勿在 355 之前按状态码丢响应。

---

## 自定义中间件

### 示例 1: 请求日志中间件

```python
import logging

class RequestLogMiddleware:
 def __init__(self):
 self.logger = logging.getLogger(__name__)
 self.request_count = 0
 
 def process_request(self, request, spider):
 self.request_count += 1
 self.logger.info(
 f"[{self.request_count}] 请求: {request.url}"
 )
 return None
 
 def process_response(self, request, response, spider):
 self.logger.info(
 f"响应: {response.status} - {response.url}"
 )
 return response
```

### 示例 2: 随机延迟中间件

```python
import asyncio
import random

class RandomDelayMiddleware:
 def __init__(self, min_delay=0.5, max_delay=2.0):
 self.min_delay = min_delay
 self.max_delay = max_delay
 
 async def process_request(self, request, spider):
 # 随机延迟
 delay = random.uniform(self.min_delay, self.max_delay)
 await asyncio.sleep(delay)
 return None
```

### 示例 3: 请求过滤中间件

```python
from crawlo.http.exceptions import IgnoreRequestError

class URLFilterMiddleware:
 def __init__(self):
 self.blocked_domains = ['ads.example.com', 'tracker.example.com']
 
 def process_request(self, request, spider):
 # 过滤广告域名
 from urllib.parse import urlparse
 domain = urlparse(request.url).netloc
 
 if domain in self.blocked_domains:
 spider.logger.info(f"拦截广告: {request.url}")
 raise IgnoreRequestError(f"blocked: {request.url}") # 丢弃请求（返回 None 只会继续执行）
 
 return None
```

---

## 中间件执行顺序

### 请求处理流程

```python
# 伪代码
async def download_with_middleware(request):
 # 1. 按优先级降序处理请求（数值大者先执行）
 for mw in sorted(middlewares, key=lambda x: x.priority, reverse=True):
 result = await mw.process_request(request, spider)
 
 if result is not None:
 # 返回 Response：跳过下载
 if isinstance(result, Response):
 return result
 
 # 返回 Request：交给 handle_request_result（见下）
 if isinstance(result, Request):
 return await handle_request_result(result)
 
 # 2. 下载请求
 response = await downloader.fetch(request)
 
 # 3. 按优先级升序处理响应（数值小者先执行）
 for mw in sorted(middlewares, key=lambda x: x.priority):
 response = await mw.process_response(request, response, spider)
 
 if isinstance(response, Request):
 return await handle_request_result(response)
 
 return response

async def handle_request_result(request):
 # meta['retry_times'] > 0：指数退避后直接重新下载（递归，受最大重试深度限制）
 if request.meta.get('retry_times', 0) > 0:
 await asyncio.sleep(backoff)
 return await download_with_middleware(request)
 # 否则：设置 dont_filter=True 后重新入队调度
 request.dont_filter = True
 await schedule(request)
```

### 实际示例

```python
# settings.py
MIDDLEWARES = {
 'crawlo.middleware.ProxyMiddleware': 250,
 'crawlo.middleware.DefaultHeaderMiddleware': 300,
 'crawlo.middleware.RetryMiddleware': 600,
}
```

**执行顺序**：

```
Request
 ↓ # RetryMiddleware(600) 没有 process_request，请求阶段不参与
DefaultHeaderMiddleware.process_request() # 300：添加默认请求头 / UA
 ↓
ProxyMiddleware.process_request() # 250：添加代理
 ↓
Downloader # 下载
 ↓
ProxyMiddleware.process_response() # 250：响应端最先
 ↓
DefaultHeaderMiddleware.process_response() # 300：（通常不处理）
 ↓
RetryMiddleware.process_response() # 600：检查状态码
 ↓
Spider.parse()
```

---

## 最佳实践

### 1. 中间件职责单一

```python
# 不好：一个中间件做太多事
class BadMiddleware:
 def process_request(self, request, spider):
 # 设置代理
 # 设置 UA
 # 检查重试
 # 记录日志
 # ... 太多职责
 pass

# 好：每个中间件一个职责
class ProxyMiddleware:
 def process_request(self, request, spider):
 # 只处理代理
 pass

class UserAgentMiddleware:
 def process_request(self, request, spider):
 # 只处理 UA
 pass
```

### 2. 异步中间件

```python
# 如果需要 IO 操作，使用异步
class DatabaseMiddleware:
 async def process_request(self, request, spider):
 # 查询数据库
 result = await db.query('SELECT ...')
 request.meta['data'] = result
 return None
```

### 3. 错误处理

```python
class SafeMiddleware:
 def process_request(self, request, spider):
 try:
 # 正常逻辑
 pass
 except Exception as e:
 spider.logger.error(f"中间件错误: {e}")
 return None # 出错时继续执行
```

---

## 常见问题

### Q1: 中间件不生效？

**原因**：
- 未在 settings.py 中启用
- 优先级设置错误

**解决方案**：

```python
# settings.py
MIDDLEWARES = {
 'myproject.middleware.MyMiddleware': 500, # 确保启用
}
```

### Q2: 如何跳过某个中间件？

框架没有通用的“跳过某中间件”的 meta 开关，需在自定义中间件中自行检查：

```python
def process_request(self, request, spider):
 if request.meta.get('skip_middleware'):
 return None # 跳过
```

### Q3: 中间件顺序混乱？

**解决**：检查优先级数字

```python
# 优先级数字越大越先处理请求（外层）；响应阶段相反
MIDDLEWARES = {
 'MiddlewareA': 100, # 请求阶段后执行，响应阶段先执行
 'MiddlewareB': 200, # 请求阶段先执行，响应阶段后执行
}
```

---

## 相关文档

- [请求生命周期](request-lifecycle.md)
- [爬虫生命周期](spider-lifecycle.md)
- [错误处理机制](error-handling.md)
- [使用指南](../guides/)

---

**需要更多帮助？**查看 [常见问题](../faq/) 或提交 [GitHub Issue](https://github.com/crawl-coder/Crawlo/issues)。
