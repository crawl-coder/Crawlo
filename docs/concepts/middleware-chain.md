# 中间件链

中间件是 Crawlo 的核心扩展机制，作用于下载前后。本文按 1.8 默认的新运行时（`LEGACY_ENGINE = False`）描述；
钩子返回值与 callback / errback 路由的完整规则见[请求生命周期](request-lifecycle.md#2-中间件链)，
各内置中间件的配置见[中间件参考](middleware-reference.md)。

---

## 中间件架构

```
（优先级：Middleware 1 > Middleware 2 > Middleware 3，数值大者在外层）

Request → [Middleware 1] → [Middleware 2] → [Middleware 3] → Downloader
             process_request（数值从大到小）

Response ← [Middleware 1] ← [Middleware 2] ← [Middleware 3] ← Downloader
             process_response（数值从小到大）
```

整个爬虫只有一个 `MiddlewareManager`：由组合根 `RuntimeBuilder` 在下载器之后创建（`crawler.middleware_manager`），
每个请求在自己的任务里经过 `Limiter` 拿到并发槽后调用 `MiddlewareManager.download()`。
中间件可以实现 `open()` / `close()`（同步或异步），在爬虫启动时按顺序、关闭时按逆序调用。

---

## 中间件接口

Crawlo 只有一类中间件（作用于下载前后，类似 Scrapy 的下载器中间件），**没有 Spider 中间件**。
自定义中间件需继承 `crawlo.middleware.BaseMiddleware`（或自行提供 `create_instance(crawler)` 类方法），
否则加载时报 `MiddlewareInitError`。只有子类覆盖了的钩子才会被调用；钩子可以是同步或异步函数。

```python
from crawlo.middleware import BaseMiddleware


class MyMiddleware(BaseMiddleware):
    @classmethod
    def create_instance(cls, crawler):
        # 可在这里读取配置；抛出 crawlo.errors.NotConfiguredError 表示不启用本中间件
        return cls()

    def process_request(self, request, spider):
        """下载前调用。返回：
        None     —— 交给下一个中间件，全部通过后下载
        Response —— 跳过其余 process_request 与下载，直接进入 process_response 链
        Request  —— 不再下载原请求，改为处理返回的请求（见"中间件返回 Request"）
        """
        request.headers['User-Agent'] = 'Mozilla/5.0'
        return None

    def process_response(self, request, response, spider):
        """下载后调用。必须返回 Response 或 Request（返回 None 报 InvalidOutputError）"""
        if response.status == 403:
            new_request = request.copy()
            new_request.meta['use_proxy'] = True
            return new_request  # 返回 Request：原请求结束，新请求重新入队
        return response

    def process_exception(self, request, exception, spider):
        """下载或 process_request 抛出异常时调用。返回：
        None             —— 交给下一个中间件；全部返回 None 时异常继续抛出，按失败交给 errback
        Response         —— 视为下载成功，进入 process_response 链
        Request          —— 同 process_request 返回 Request
        其他真值（如 True）—— 视为已处理，请求静默结束，不调用 callback 与 errback
        """
        return None
```

### 中间件返回 Request

| 情形 | 处理 |
|---|---|
| `meta['retry_times'] > 0`（`RetryMiddleware` 产出的重试副本） | 按 `RETRY_QUEUE_MODE` 重试：`'inline'`（默认）在原任务内退避后重新下载（退避期间释放并发槽）；`'requeue'` 带退避时间以 `dont_filter=True` 重新入队 |
| 其他 | 新请求以 `dont_filter=True` 入队（不经过去重）；**原请求静默结束**，不调用 callback 与 errback |

### 抛出异常

| 钩子 | 异常的去向 |
|---|---|
| `process_request` | 进入 `process_exception` 链 |
| `process_response` 抛 `IgnoreRequestError` | 请求交给 errback（`ResponseFilterMiddleware` 的状态码过滤由 `LEGACY_RESPONSE_PASSTHROUGH` 控制，1.8 默认仍交给 callback） |
| `process_response` 抛其他异常 | 直接作为请求失败，**不经过** `process_exception` |
| `process_exception` | 新异常作为请求失败 |

要丢弃一个请求，在 `process_request` 中抛出 `crawlo.http.exceptions.IgnoreRequestError`（返回 None 只会继续执行）。

---

## 内置中间件

### 默认启用的中间件

| 中间件 | 优先级 | 功能 |
|--------|--------|------|
| **RequestIgnoreMiddleware** | 100 | 处理被忽略的请求 |
| **DownloadDelayMiddleware** | 200 | 下载延迟 |
| **DefaultHeaderMiddleware** | 300 | 默认请求头 / User-Agent |
| **DynamicRenderMiddleware** | 350 | 动态渲染路由 |
| **OffsiteMiddleware** | 400 | 站外过滤 |
| **RetryMiddleware** | 600 | 重试处理 |
| **ResponseCodeMiddleware** | 650 | 状态码统计 |
| **ResponseFilterMiddleware** | 700 | 响应状态码过滤 |

另有 `ProxyMiddleware`（建议 250）、`CloudflareBypassMiddleware`（355，1.8 起默认不启用）、`FileMiddleware`（建议 550）需手动启用。

> 新运行时下 `CONCURRENCY`、`CONCURRENCY_PER_DOMAIN` 与 `DOWNLOAD_DELAY` 的同域名间隔由 `Limiter` 统一执行，
> 见[并发与限流模型](concurrency.md)。

### 配置中间件

```python
# settings.py —— 与默认 MIDDLEWARES 合并，值为 0/None 表示禁用
MIDDLEWARES = {
    'crawlo.middleware.ProxyMiddleware': 250,
    'myproject.middlewares.MyMiddleware': 500,
}
```

**优先级规则**（实际执行序，由 `tests/arch/test_middleware_order_contract.py` 锁定）：
- 数字越大，越靠外层
- `process_request` 按优先级**降序**执行（数字大者先处理请求）
- `process_response` 按优先级**升序**执行（数字小者先处理响应）
- `process_exception` 按优先级**降序**执行

**插入位置对照表**（自定义中间件选值参考）：

| 想插在哪一层 | 推荐数值 | 说明 |
|---|---|---|
| 请求端最早介入（统一改写 URL / 签名认证） | ≥ 650 | 最外层，先于一切内置请求逻辑 |
| 站外过滤之前（先于 Offsite 的请求改写） | 401~599 | 请求阶段先于 `OffsiteMiddleware`(400) 执行，此时 URL **尚未**经过 Offsite 检查 |
| 默认自定义档（`MiddlewarePriority.CUSTOM`） | 500 | 位于 Retry 簇与 Offsite / 反爬簇之间（框架默认档位），同样先于 Offsite |
| 站外过滤之后、浏览器渲染之前 | 356~399 | 可假定 URL 已通过 Offsite 检查，且先于 CloudflareBypass(355，需手动启用) / DynamicRender(350) |
| 紧贴下载器前最后修改（末刻 header / 代理） | 100~199 | 之后仅剩下载器；取 201~250 时后面还有 `DownloadDelayMiddleware`(200) 的 `process_request`（新运行时下它直接放行，延迟由 Limiter 负责） |

> ⚠ **响应端警告**：响应阶段数值小者先执行。若自定义中间件取值小于 600，
> 它会先于 `RetryMiddleware` 看到错误状态码——请勿在此丢弃可重试状态码
> （502/503 等），否则重试机制失效。同理，CloudflareBypass(355) 需要在
> 响应端看到挑战页原始响应，请勿在 355 之前按状态码丢响应。

---

## 自定义中间件

### 示例 1: 请求日志中间件

```python
import logging

from crawlo.middleware import BaseMiddleware


class RequestLogMiddleware(BaseMiddleware):
    def __init__(self):
        self.logger = logging.getLogger(__name__)
        self.request_count = 0

    def process_request(self, request, spider):
        self.request_count += 1
        self.logger.info(f"[{self.request_count}] 请求: {request.url}")
        return None

    def process_response(self, request, response, spider):
        self.logger.info(f"响应: {response.status} - {response.url}")
        return response
```

### 示例 2: 随机延迟中间件

```python
import asyncio
import random

from crawlo.middleware import BaseMiddleware


class RandomDelayMiddleware(BaseMiddleware):
    def __init__(self, min_delay=0.5, max_delay=2.0):
        self.min_delay = min_delay
        self.max_delay = max_delay

    async def process_request(self, request, spider):
        await asyncio.sleep(random.uniform(self.min_delay, self.max_delay))
        return None
```

> 中间件中的 `sleep` 发生在请求已经拿到并发槽之后，会占用槽位。只需要固定的同域名间隔时，
> 用 `DOWNLOAD_DELAY`（由 Limiter 在槽外排队，不占并发）。

### 示例 3: 请求过滤中间件

```python
from urllib.parse import urlparse

from crawlo.http.exceptions import IgnoreRequestError
from crawlo.middleware import BaseMiddleware


class URLFilterMiddleware(BaseMiddleware):
    blocked_domains = {'ads.example.com', 'tracker.example.com'}

    def process_request(self, request, spider):
        if urlparse(request.url).netloc in self.blocked_domains:
            # 丢弃请求：交给 errback(Failure(IgnoreRequestError))，计入 request_ignore_count
            raise IgnoreRequestError(f"blocked: {request.url}")
        return None
```

---

## 中间件执行顺序

### 请求处理流程

```python
# 伪代码（MiddlewareManager.download）
async def download(request):
    try:
        # 1. 按优先级降序执行 process_request
        for mw in request_chain:                       # 数值从大到小
            result = await mw.process_request(request, spider)
            if result is not None:                     # Response 或 Request
                break
        else:
            result = await downloader.fetch(request)   # 2. 全部通过后下载
    except Exception as exc:
        # 3. 下载或 process_request 抛异常：按优先级降序执行 process_exception
        result = await process_exception_chain(request, exc)  # 全部返回 None 时重新抛出
        if result is HANDLED:                          # 返回了其他真值
            return None                                # 静默结束

    # 4. 拿到 Response：按优先级升序执行 process_response
    if isinstance(result, Response):
        for mw in response_chain:                      # 数值从小到大
            result = await mw.process_response(request, result, spider)
            if isinstance(result, Request):
                break

    # 5. 中间件返回 Request
    if isinstance(result, Request):
        if result.meta.get('retry_times', 0) > 0:      # 重试副本
            return await retry(result)                 # inline：退避后重新 download；requeue：重新入队
        result.dont_filter = True
        await enqueue(result)                          # 原请求静默结束
        return None
    return result                                      # 交给 callback / errback 路由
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

**执行顺序**（用户写的 `MIDDLEWARES` 会与默认值合并，实际链上还有 `OffsiteMiddleware`(400)、`DynamicRenderMiddleware`(350)、
`DownloadDelayMiddleware`(200)、`ResponseCodeMiddleware`(650)、`ResponseFilterMiddleware`(700) 等；下面只画出示例中列出的三个）：

```
Request
 ↓  RetryMiddleware(600) 没有 process_request，请求阶段不参与
DefaultHeaderMiddleware.process_request()   # 300：添加默认请求头 / UA
 ↓
ProxyMiddleware.process_request()           # 250：添加代理
 ↓
Downloader                                  # 下载
 ↓
ProxyMiddleware.process_response()          # 250：响应端最先
 ↓  DefaultHeaderMiddleware(300) 没有 process_response，响应阶段不参与
RetryMiddleware.process_response()          # 600：检查状态码，可重试时返回重试副本
 ↓
Spider.parse()
```

---

## 最佳实践

### 1. 中间件职责单一

```python
from crawlo.middleware import BaseMiddleware


# 不好：一个中间件做太多事（代理、UA、重试、日志……）

# 好：每个中间件一个职责
class ProxyHeaderMiddleware(BaseMiddleware):
    def process_request(self, request, spider):
        # 只处理代理相关的请求头
        return None


class UserAgentMiddleware(BaseMiddleware):
    def process_request(self, request, spider):
        # 只处理 UA
        return None
```

### 2. 异步中间件

```python
from crawlo.middleware import BaseMiddleware


class TokenMiddleware(BaseMiddleware):
    async def open(self):
        # 爬虫启动时调用一次：建立连接、加载令牌等
        self.token = await fetch_token()

    async def process_request(self, request, spider):
        request.headers['Authorization'] = f'Bearer {self.token}'
        return None

    async def close(self):
        # 爬虫关闭时调用
        ...
```

### 3. 错误处理

`process_request` 抛出的异常会进入 `process_exception` 链，最终按下载失败交给 errback（可能触发重试）。
只想记录、不想影响请求时，在中间件内部捕获：

```python
from crawlo.middleware import BaseMiddleware


class SafeMiddleware(BaseMiddleware):
    def process_request(self, request, spider):
        try:
            ...  # 正常逻辑
        except Exception as e:
            spider.logger.error(f"中间件错误: {e}")
        return None  # 出错时继续执行
```

---

## 常见问题

### Q1: 中间件不生效？

**原因**：
- 未在 settings.py 的 `MIDDLEWARES` 中启用；
- 没有继承 `BaseMiddleware`（加载时报 `MiddlewareInitError`）；
- `create_instance` 抛出了 `NotConfiguredError`（该中间件被跳过）；
- 优先级设置导致被其他中间件提前截断。

```python
# settings.py
MIDDLEWARES = {
    'myproject.middlewares.MyMiddleware': 500,  # 确保启用
}
```

### Q2: 如何跳过某个中间件？

框架没有通用的"跳过某中间件"的 meta 开关，需在自定义中间件中自行检查：

```python
def process_request(self, request, spider):
    if request.meta.get('skip_middleware'):
        return None  # 跳过
```

### Q3: 中间件顺序混乱？

**解决**：检查优先级数字

```python
# 优先级数字越大越先处理请求（外层）；响应阶段相反
MIDDLEWARES = {
    'myproject.middlewares.MiddlewareA': 100,  # 请求阶段后执行，响应阶段先执行
    'myproject.middlewares.MiddlewareB': 200,  # 请求阶段先执行，响应阶段后执行
}
```

---

## 现有引擎（仅 `LEGACY_ENGINE = True`）

中间件钩子的语义相同；差异在于：`RETRY_QUEUE_MODE='requeue'` 不生效（告警后按 inline 重试），
inline 重试的退避在原任务内 sleep（占用并发），并发由现有引擎的动态信号量控制。

---

## 相关文档

- [请求生命周期](request-lifecycle.md)
- [中间件参考](middleware-reference.md)
- [并发与限流模型](concurrency.md)
- [错误处理机制](error-handling.md)
- [使用指南](../guides/index.md)

---

**需要更多帮助？** 查看 [常见问题](../faq/index.md) 或提交 [GitHub Issue](https://github.com/crawl-coder/Crawlo/issues)。
