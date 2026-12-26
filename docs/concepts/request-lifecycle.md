# 请求生命周期

> 本文描述 1.8 默认的新运行时（`LEGACY_ENGINE = False`，实现位于 `crawlo/core/runtime/`）。
> 只适用于现有引擎（`LEGACY_ENGINE = True`）的行为在文末单独列出。

---

## 全链路

```
start_requests ──SeedFeeder（种子水位）──┐
callback / errback 的输出 ──OutputHandler┤──RequestSink(origin)──► Scheduler：去重 → 容量 → 入队
中间件返回的 Request ────────────────────┘                                │
                                                                          ▼
RuntimeDispatcher：按域名感知出队、预取预算 ──► 每个请求一个任务 run_one：
    Limiter.acquire              （分布式令牌 → 域名间隔 → 全局 / 域名并发槽）
    MiddlewareManager.download   （process_request → 下载器 → process_response / process_exception）
    callback 或 errback          （输出当场交给 OutputHandler：Request 入队，Item 进管道）
    ACK / NACK                   （仅 Redis Stream）
    Limiter.release
```

- 并发、域名间隔与出队顺序见[并发与限流模型](concurrency.md)；
- 队列后端、容量与投递语义见[队列后端与投递语义](queues.md)。

---

## 1. 入队

框架内部的所有入队都经过 `RequestSink`（`crawlo.utils.request.sink`），按来源（origin）决定策略：

| origin | 来源 | 去重 | 容量 |
|---|---|---|---|
| `seed` | `start_requests`；公开的 `engine.enqueue_request()` | 是 | 受种子水位与 `SCHEDULER_MAX_QUEUE_SIZE` / `ENQUEUE_FULL_POLICY` 约束 |
| `child` | callback / errback 产出的 Request | 是 | 不阻塞 |
| `reschedule` | 中间件返回的新 Request（重定向、Cloudflare 绕过等） | 否（强制 `dont_filter=True`） | 不阻塞 |
| `retry` | `RETRY_QUEUE_MODE='requeue'` 的重试副本 | 否（强制 `dont_filter=True`） | 不阻塞 |

入队时 Scheduler 依次：用去重过滤器检查指纹（`dont_filter=True` 跳过）→ 设置 depth 与优先级 → 写入队列。

**depth 与优先级**：

- 种子没有 `meta['depth']` 时入队时设为 1；callback / errback 产出的子请求在 `meta` 中没有 `depth` 时设为
  `父请求 depth + 1`（已设置的不覆盖）。中间件不要提前写入 `depth`，否则传播会被跳过。
- `Request(priority=...)` 使用"数值越大越优先"的用户标度（`RequestPriority.URGENT=200` … `BACKGROUND=-200`），
  内部取反存储。入队时再按深度调整：`内部优先级 = -用户优先级 - depth × DEPTH_PRIORITY`。

| `DEPTH_PRIORITY` | 效果 |
|---|---|
| `1`（默认） | 越深越先出队（详情页优先） |
| `-1` | 越浅越先出队（广度优先） |
| `0` | 只看用户优先级 |

Redis Stream 只区分高优 / 普通两档，深度调整对其出队顺序基本无影响，见[队列后端](queues.md#2-三个后端的语义)。

---

## 2. 中间件链

只有一个 `MiddlewareManager`：由组合根 `RuntimeBuilder` 在下载器之后创建，赋给 `crawler.middleware_manager`，
中间件的 `open()` / `close()` 由引擎在固定时点调用。`MIDDLEWARES` 中的数值越大，请求阶段越先执行：

| 钩子 | 执行顺序 | 返回 None | 返回 Response | 返回 Request | 抛出异常 |
|---|---|---|---|---|---|
| `process_request(request, spider)` | 数值从大到小 | 交给下一个；全部通过后调用下载器 | 跳过其余 `process_request` 与下载，进入 `process_response` 链 | 见下文"中间件返回 Request" | 进入 `process_exception` 链 |
| `process_response(request, response, spider)` | 数值从小到大 | 不允许（`InvalidOutputError`） | 交给下一个 | 见下文 | `IgnoreRequestError` 按第 4 节路由；其他异常直接作为请求失败，**不经过** `process_exception` |
| `process_exception(request, exc, spider)` | 数值从大到小 | 交给下一个；全部返回 None 时原异常继续抛出 | 进入 `process_response` 链 | 见下文 | 新异常作为请求失败 |

`process_exception` 返回 Request / Response 以外的真值，表示中间件已处理该异常：请求**静默结束**，
不调用 callback 与 errback。下载器抛出的异常、`process_request` 抛出的异常都进入 `process_exception` 链。

**中间件返回 Request**：

- `meta['retry_times'] > 0`（`RetryMiddleware` 产出的重试副本）：按 `RETRY_QUEUE_MODE` 重试，见第 5 节；
- 其他：新请求以 `origin='reschedule'`（`dont_filter=True`）入队；**原请求静默结束**，不调用 callback 与 errback。

默认中间件栈的响应阶段顺序为 Retry(600) → ResponseCode(650) → ResponseFilter(700)：可重试的状态码先被
`RetryMiddleware` 截获，重试耗尽后才由 `ResponseFilterMiddleware` 过滤。详见[中间件链](middleware-chain.md)。

---

## 3. callback 与输出处理

拿到响应后调用 `request.callback`（未设置时为 `spider.parse`），参数为 `(response, **request.cb_kwargs)`。

callback（以及 errback）可以返回：生成器、异步生成器、协程、单个 Request 或 Item、dict（自动包装为 Item）、
list / tuple（其中非 Request、非 Item 的元素被忽略）或 None。输出在请求自己的任务里**当场处理**：

- Request → 注入 depth → `origin='child'` 入队；
- Item → 依次经过管道 `process_item`；管道抛 `ItemDiscard` 属于正常丢弃；
- 生成器产出其他类型 → `OutputError`，按 callback 异常处理（直接返回一个无法识别的对象只记 WARNING 并忽略）。

单个输出的入队或管道处理出错只记 ERROR 日志并继续处理下一个输出，不算 callback 失败。
callback 抛出异常之前已经产出的 Request 和 Item 不会撤回。

---

## 4. callback / errback 路由规则

| 情形 | 去向 | 统计与日志 | Redis Stream |
|---|---|---|---|
| 状态码 2xx；或在 `ALLOWED_RESPONSE_CODES`、`Spider.handle_httpstatus_list`、`meta['handle_httpstatus_list']` 中；或 `meta['handle_httpstatus_all']=True`（`DENIED_RESPONSE_CODES` 优先于以上各项） | callback | — | ACK |
| 其他状态码（含重试耗尽的 503、404、410 等），`LEGACY_RESPONSE_PASSTHROUGH = True`（1.8 默认） | **callback**（1.7 行为），每个状态码一次 WARNING 提示 2.0 将改走 errback | `request_ignore_count` 等 | ACK |
| 同上，`LEGACY_RESPONSE_PASSTHROUGH = False`（2.0 默认） | errback(`Failure(HttpError)`)，`failure.value.response` 为原响应 | `response_filtered/<状态码>`，DEBUG | ACK（不重投） |
| 中间件抛 `IgnoreRequestError`（如 `OffsiteMiddleware`） | errback(`Failure(IgnoreRequestError)`) | `request_ignore_count`，DEBUG | ACK（不重投） |
| 下载异常，不可重试或重试耗尽 | errback | `downloader/exception_count`、`downloader/exception_type_count/<类型>`，ERROR | NACK |
| 下载器返回空响应（且不是中间件改派） | errback(`Failure(RuntimeError)`) | 同上 | NACK |
| 中间件返回非重试的 Request | 新请求入队；原请求静默结束 | — | ACK |
| `process_exception` 返回其他真值 | 静默结束 | DEBUG | ACK |
| callback 抛异常（含迭代生成器时抛出、生成器产出非法类型） | errback | `spider_exceptions/count`、`spider_exceptions/<类型>`，ERROR | ACK（不重投） |

- **errback** 以 `Failure` 为唯一参数（`crawlo.errors.Failure`：`value` 原异常、`type`、`request`、
  `getErrorMessage()`），同步或异步函数均可；它的返回值与 callback 一样处理（可以产出新请求或 Item）。
  errback 自身抛出的异常只记 ERROR 日志。请求没有 errback 时只做统计与日志。
- callback 在**迭代输出时**抛出的异常会先发出 `SPIDER_ERROR` 事件；普通函数或协程 callback 直接抛出的异常不发该事件。
- `MemoryError`、`RecursionError`、`SystemError` 等关键错误在 errback 之后停止整个爬取（关闭原因 `error`）。
- 分布式下下载异常的 NACK 会让 Stream 重新投递该请求（至多 `STREAM_DELIVERY_COUNT_LIMIT` 次），每次投递都会重新执行
  callback / errback；被忽略的请求与 callback 异常直接确认、不重投，见[队列后端](queues.md#3-stream-的确认重投与回收)。

```python
from crawlo import Request, Spider
from crawlo.http.exceptions import HttpError


class ProductSpider(Spider):
    name = 'product'
    handle_httpstatus_list = [404]  # 404 交给 callback 自行处理

    def start_requests(self):
        yield Request('https://example.com/p/1', callback=self.parse_item, errback=self.on_error)

    async def parse_item(self, response):
        if response.status == 404:
            return
        yield {'title': response.css('h1::text').get()}

    async def on_error(self, failure):
        if failure.check(HttpError):
            self.logger.info("filtered %s: HTTP %s", failure.request.url, failure.value.status)
```

---

## 5. 重试

`RetryMiddleware` 在以下情况产出重试副本（`meta['retry_times'] + 1`），超过 `MAX_RETRY_TIMES`（默认 3）后放弃：

- 响应状态码在 `RETRY_HTTP_CODES`（默认 500/502/503/504/408/429）且不在 `IGNORE_HTTP_CODES` 中；
- 下载异常属于内置可重试类型（超时、`DownloadError`、aiohttp / httpx 的连接类异常）或 `RETRY_EXCEPTIONS`；
- **确定性错误不重试**（1.8.1）：证书校验失败、重定向环 / 超过最大跳数、URL 无主机或协议不支持，重试也必然失败，
  `DownloadError`（原异常在 `.original`）直接交给 errback，记一条 INFO 日志；
- `meta['dont_retry']=True` 的请求不重试；爬虫正在关闭时不再重试。

退避只在 `RetryMiddleware` 一处计算：第 n 次重试等待 `min(2^(n-1), 30)` 秒；429 / 503 响应带 `Retry-After`
（秒数或 HTTP 日期）时，等待不短于服务端要求的时间，最长 60 秒（1.8.1）。重试方式由 `RETRY_QUEUE_MODE` 决定：

| | `'inline'`（1.8 默认） | `'requeue'`（2.0 默认） |
|---|---|---|
| 在哪里重新下载 | 同一个请求任务内重新走中间件链 | 副本以 `origin='retry'`（`dont_filter=True`）重新入队，任意 worker 可取 |
| 退避期间 | 先释放并发槽，到点后按 `meta['_not_before']` 重新占槽 | `meta['_not_before']` 随请求写入队列，出队后由 Limiter 等到该时刻 |
| `RETRY_PRIORITY`（默认 -100） | 不起作用（不重新入队） | 作用于副本的出队优先级 |
| 原请求 | — | 静默结束（Stream 上 ACK） |

`inline` 模式保留一个递归深度保护：同一请求的重试链超过 `max(5, MAX_RETRY_TIMES + 1)` 次时以 `RuntimeError` 进入 errback，
防止第三方中间件无限产出重试请求。

---

## 6. 跨进程传递

内存队列保存请求对象本身；Redis 队列与检查点经 `Request.to_dict()` 序列化。跨进程时：

- callback / errback 只保留**爬虫实例的方法名**，lambda 与普通函数会丢失（callback 退回 `spider.parse`）；
- `meta`、`cb_kwargs` 必须可序列化；`Request.meta` 在构造与 `copy()` 时深拷贝，子请求修改 `meta` 中的对象不会影响父请求；
- `QUEUE_SERIALIZATION_COMPAT='v1'`（滚动升级用）不保存 errback。

---

## 现有引擎（仅 `LEGACY_ENGINE = True`）

- 回调输出经 Processor 的共享队列处理；子请求经 `engine.enqueue_request()` 入队，受队列上限约束。
- 请求失败一律按下载异常记 ERROR 日志并计入 `downloader/exception_*`（不区分 `IgnoreRequestError` 与 callback 异常）。
- `RETRY_QUEUE_MODE='requeue'` 退回 `'inline'` 并给出一次 WARNING；`inline` 的退避在并发槽内等待。
- `LEGACY_RESPONSE_PASSTHROUGH` 与上表的中间件规则由共享的 `MiddlewareManager` 实现，两种引擎相同。

## 相关文档

- [爬虫生命周期](spider-lifecycle.md)
- [错误处理机制](error-handling.md)
- [中间件链](middleware-chain.md)
- [并发与限流模型](concurrency.md)
- [队列后端与投递语义](queues.md)
