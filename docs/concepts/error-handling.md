# 错误处理机制

完善的错误处理是爬虫稳定运行的关键。

---

## 错误分类

Crawlo 中的错误主要分为三类：

```
错误类型
├── 网络错误（Network Errors）
│ ├── 连接超时
│ ├── DNS 解析失败
│ ├── 连接被拒绝
│ └── SSL 证书错误
│
├── HTTP 错误（HTTP Errors）
│ ├── 4xx 客户端错误
│ │ ├── 400 Bad Request
│ │ ├── 403 Forbidden
│ │ ├── 404 Not Found
│ │ └── 429 Too Many Requests
│ └── 5xx 服务器错误
│ ├── 500 Internal Server Error
│ ├── 502 Bad Gateway
│ ├── 503 Service Unavailable
│ └── 504 Gateway Timeout
│
└── 解析错误（Parse Errors）
 ├── 选择器未匹配
 ├── 数据格式错误
 └── 编码问题
```

---

## 框架异常体系（类层次）

所有框架异常继承自 `CrawloException`（`crawlo.core.errors`），可按基类统一捕获。

```
CrawloException (crawlo.core.errors)
├── ComponentInitException
│ ├── MiddlewareInitError # 中间件初始化失败
│ ├── PipelineInitError # Pipeline 初始化失败
│ └── ExtensionInitError # 扩展初始化失败
├── ConfigException # 配置类异常
│ ├── NotConfigured # 组件未配置（跳过）
│ ├── NotConfiguredError # 组件配置缺失（硬失败）
│ └── ConfigValidationError # 配置校验失败
├── ScheduleException # 调度/队列类异常
│ ├── QueueFullError # 队列已满
│ ├── QueueFullTimeout # 入队阻塞超时
│ ├── QueueEmptyError # 队列为空
│ └── QueueClosedError # 队列已关闭
├── OutputException
│ ├── OutputError
│ └── InvalidOutputError # 中间件/管道返回值非法
├── DataException (crawlo.items.exceptions) # 数据项类异常
│ ├── ItemInitError
│ ├── ItemAttributeError
│ ├── ItemValidationError
│ └── ItemDiscard # 数据项被丢弃（去重等，正常流程控制）
├── RequestException (crawlo.http.exceptions) # 请求/响应类异常
│ ├── RequestMethodError
│ ├── IgnoreRequestError # 请求被忽略（正常流程控制）
│ ├── DecodeError
│ ├── DownloadError
│ └── RetryError
├── SpiderException (crawlo.spider.exceptions)
│ ├── SpiderTypeError
│ ├── SpiderCreationError
│ └── AmbiguousSpiderError # 爬虫重名
├── TransformTypeError / ReceiverTypeError # 类型不匹配
└── DetailedException # 带上下文的详细错误
```

**流程控制异常**（不应视为故障，通常由框架内部捕获）：

- `IgnoreRequestError`：请求被中间件忽略（如 offsite 过滤），直接终止该请求的处理链。
- `ItemDiscard`：数据项被去重管道丢弃，不会进入后续存储管道。
- `NotConfigured`：可选组件未配置时跳过加载（如未配置 UA 的中间件）。

**捕获建议**：业务代码一般捕获具体子类；框架层统一捕获 `CrawloException` 可覆盖所有框架错误，`Exception` 兜底网络/第三方错误。

---

## 1 重试机制

### 1.1 配置重试

```python
# settings.py
MAX_RETRY_TIMES = 3 # 最大重试次数（默认 3）
RETRY_HTTP_CODES = [500, 502, 503, 504, 408, 429] # 触发重试的状态码（默认值）
```

重试由默认启用的 `RetryMiddleware` 完成。单个请求不重试用 `meta={'dont_retry': True}`；全局关闭重试则在 `MIDDLEWARES` 中把 `'crawlo.middleware.RetryMiddleware'` 设为 `None`。

### 1.2 重试中间件

```python
# 内置 RetryMiddleware 工作流程
def process_response(self, request, response, spider):
 # 检查状态码
 if response.status in RETRY_HTTP_CODES:
 retry_times = request.meta.get('retry_times', 0)
 
 if retry_times < MAX_RETRY_TIMES:
 # 创建重试请求
 retry_request = request.copy()
 retry_request.meta['retry_times'] = retry_times + 1
 
 # 指数退避
 delay = 2 **retry_times
 retry_request.meta['download_delay'] = delay
 
 spider.logger.info(
 f"重试 {retry_request.url} "
 f"(第 {retry_times + 1}/{MAX_RETRY_TIMES} 次)"
 )
 
 return retry_request
 
 return response
```

### 1.3 自定义重试逻辑

```python
class CustomRetryMiddleware:
 async def process_response(self, request, response, spider):
 # 自定义重试条件
 if response.status == 403:
 # 403 错误，切换代理后重试
 request.meta['change_proxy'] = True
 return request
 
 if '验证码' in response.text:
 # 检测到验证码，使用浏览器渲染
 request.meta['use_dynamic_loader'] = True
 return request
 
 return response
```

---

## 2 异常处理

### 2.1 下载异常

```python
class MySpider(Spider):
 async def parse(self, response):
 try:
 # 正常解析
 data = response.css('div.data::text').get()
 yield {'data': data}
 
 except Exception as e:
 # 捕获异常
 self.logger.error(f"解析失败: {e}")
 
 # 记录错误 URL
 self.logger.error(f"错误 URL: {response.url}")
 
 # 可以选择不 yield 任何数据
 # 或者 yield 一个错误标记
 yield {
 'error': str(e),
 'url': response.url,
 }
```

### 2.2 中间件异常

```python
class MyMiddleware:
 def process_exception(self, request, exception, spider):
 """处理下载异常"""
 
 spider.logger.error(f"下载异常: {exception}")
 spider.logger.error(f"请求 URL: {request.url}")
 
 # 选择处理方式：
 
 # 1. 返回 Request - 重试
 if 'timeout' in str(exception).lower():
 return request.copy()
 
 # 2. 返回 None - 传递给下一个中间件
 return None
 
 # 3. 返回 Response - 模拟响应
 # return Response(url=request.url, status=500)
```

---

## 3 降级策略

### 3.1 下载器降级

```python
class MySpider(Spider):
 async def parse(self, response):
 # 如果静态请求失败，降级到浏览器渲染
 if response.status == 403:
 yield Request(
 url=response.url,
 callback=self.parse,
 meta={'use_dynamic_loader': True} # 使用浏览器
 )
 return
```

### 3.2 数据提取降级

```python
async def parse(self, response):
 # 方式1: CSS 选择器
 title = response.css('h1.title::text').get()
 
 # 方式1 失败，使用 XPath
 if not title:
 title = response.xpath('//h1[@class="title"]/text()').get()
 
 # 方式2 失败，使用正则
 if not title:
 import re
 match = re.search(r'<h1 class="title">(.*?)</h1>', response.text)
 if match:
 title = match.group(1)
 
 yield {'title': title or '未找到标题'}
```

---

## 4 错误监控

### 4.1 统计错误

```python
# settings.py
INTERVAL = 60 # LogIntervalExtension 每 60 秒输出一次进度（默认 60）
STATS_DUMP = True # 爬虫结束时输出完整统计（默认 True）
```

日志输出：
```
INFO: 统计信息:
  - 总请求数: 1234
  - 成功数: 1200
  - 失败数: 34
  - 错误率: 2.76%
  - 重试次数: 50
```

### 4.2 错误告警

通知系统不会按错误率自动告警，需要在代码中判断后主动发送：

```python
# settings.py
NOTIFICATION_ENABLED = True
NOTIFICATION_CHANNELS = ['feishu', 'email']
```

```python
# spider.py
from crawlo.extensions.notifications import ChannelType, async_send_crawler_alert

async def errback(self, failure):
    self.failed = getattr(self, "failed", 0) + 1  # 在 Request(errback=self.errback) 中指定
    if self.failed == 100:
        await async_send_crawler_alert(
            title=f"{self.name} 失败请求过多",
            content=f"已失败 {self.failed} 个请求",
            channel=ChannelType.FEISHU,
        )
```

渠道配置见 [通知指南](../guides/notification-guide.md)。

### 4.3 自定义错误处理

```python
class ErrorTrackingMiddleware:
 def __init__(self):
 self.errors = []
 
 def process_exception(self, request, exception, spider):
 # 记录错误
 self.errors.append({
 'url': request.url,
 'error': str(exception),
 'timestamp': datetime.now().isoformat(),
 })
 
 # 错误数过多时告警
 if len(self.errors) > 100:
 spider.logger.warning(f"错误数过多: {len(self.errors)}")
 # 发送告警
 # await send_alert(self.errors)
 
 return None
```

---

## 最佳实践

### 1. 区分可重试和不可重试错误

```python
# settings.py
RETRY_HTTP_CODES = [500, 502, 503, 504, 408, 429] # 需要重试的状态码
IGNORE_HTTP_CODES = [400, 401, 403, 404, 410] # 不重试的状态码
RETRY_EXCEPTIONS = ['httpx.ReadTimeout'] # 额外需要重试的异常类型（类路径或异常类）
```

### 2. 使用指数退避

```python
# 重试延迟逐渐增加
retry_delay = min(2 **retry_times, 60) # 最大 60 秒
```

### 3. 记录详细错误信息

```python
self.logger.error(
 f"请求失败:\n"
 f" URL: {request.url}\n"
 f" 状态码: {response.status}\n"
 f" 错误: {exception}\n"
 f" 重试次数: {request.meta.get('retry_times', 0)}"
)
```

### 4. 优雅降级

```python
async def parse(self, response):
 try:
 # 尝试完整解析
 data = self.extract_full_data(response)
 except Exception as e:
 self.logger.warning(f"完整解析失败，使用简化解析: {e}")
 try:
 # 降级到简化解析
 data = self.extract_simple_data(response)
 except Exception as e2:
 self.logger.error(f"简化解析也失败: {e2}")
 data = {'error': '解析失败'}
 
 yield data
```

---

## 常见错误和解决方案

### 错误 1: 连接超时

**现象**：
```
TimeoutError: Connection timed out
```

**解决方案**：
```python
# 增加超时时间
DOWNLOAD_TIMEOUT = 60

# 启用代理：注册中间件 + 配置代理池
MIDDLEWARES = {
    'crawlo.middleware.ProxyMiddleware': 500,
}
PROXY_LIST = ['http://proxy1:8080', 'http://proxy2:8080']

# 降低并发
CONCURRENCY = 4
```

### 错误 2: 403 Forbidden

**现象**：
```
HTTP 403 Forbidden
```

**解决方案**：
```python
# 使用浏览器渲染
yield Request(url, meta={'use_dynamic_loader': True})

# 使用代理
yield Request(url, meta={'proxy': 'http://proxy:8080'})

# Cloudflare 绕过中间件默认启用，可调整绕过使用的浏览器链
CLOUDFLARE_BYPASS_DOWNLOADER_CHAIN = ['camoufox', 'cloakbrowser']
```

### 错误 3: 选择器未匹配

**现象**：
```
WARNING: 未找到数据
```

**解决方案**：
```python
# 使用自适应选择器
title = response.css('h1.title::text', adaptive=True).get()

# 打印 HTML 调试
self.logger.debug(response.text[:1000])
```

### 错误 4: 内存溢出

**现象**：
```
MemoryError
```

**解决方案**：
```python
# 限制队列大小
MEMORY_SCHEDULER_MAX_QUEUE_SIZE = 5000

# start_requests 分批产出（每批 1000 个，默认 0 = 不分批）
SPIDER_BATCH_SIZE = 1000
```

---

## 相关文档

- [请求生命周期](request-lifecycle.md)
- [爬虫生命周期](spider-lifecycle.md)
- [中间件链](middleware-chain.md)
- [背压系统](../guides/scheduling/backpressure.md)

---

**需要更多帮助？**查看 [故障排查](../faq/troubleshooting.md) 或提交 [GitHub Issue](https://github.com/crawl-coder/Crawlo/issues)。
