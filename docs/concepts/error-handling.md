# 错误处理机制

> 本文描述 1.8 默认的新运行时（`LEGACY_ENGINE = False`）。现有引擎的差异见文末。
> 一个请求在各种失败情形下走 callback 还是 errback，以[请求生命周期](request-lifecycle.md#4-callback--errback-路由规则)
> 中的路由表为准，本文讲异常体系、各层的处理职责与排查方法。

---

## 1. 异常体系

框架异常都继承自 `CrawloException`（`crawlo.errors`；`crawlo.core.errors` 为兼容别名）：

```
CrawloException
├── ComponentInitException: MiddlewareInitError / PipelineInitError / ExtensionInitError
├── ConfigException: NotConfigured / NotConfiguredError / ConfigValidationError
├── ScheduleException (crawlo.queue.exceptions): QueueFullError / QueueFullTimeout / QueueEmptyError / QueueClosedError
├── OutputException: OutputError / InvalidOutputError
├── DataException (crawlo.items.exceptions): ItemInitError / ItemAttributeError / ItemValidationError / ItemDiscard
├── RequestException (crawlo.http.exceptions)
│   ├── IgnoreRequestError
│   │   └── HttpError            # 响应状态码被 ResponseFilterMiddleware 过滤；.response 为原响应，.status 为状态码
│   ├── DownloadError / DecodeError / RequestMethodError / RetryError
├── SpiderException (crawlo.spider.exceptions): SpiderTypeError / SpiderCreationError / AmbiguousSpiderError
└── TransformTypeError / ReceiverTypeError / DetailedException
```

属于正常流程控制、不代表故障的异常：

| 异常 | 含义 | 处理 |
|---|---|---|
| `IgnoreRequestError` | 中间件决定放弃该请求（如 offsite） | errback，DEBUG 日志，计 `request_ignore_count` |
| `HttpError` | 状态码不在处理范围内 | 1.8 默认仍交给 callback（`LEGACY_RESPONSE_PASSTHROUGH = True`）；设为 False 后走 errback |
| `ItemDiscard` | 管道丢弃 Item（如去重） | 不进入后续管道，不记错误 |
| `NotConfigured` / `NotConfiguredError` | 组件因缺少配置而不加载 | 扩展在构造时抛 `NotConfigured` → 跳过该扩展；中间件抛 `NotConfiguredError` → 跳过该中间件（两者不是继承关系，不能混用）；管道不支持跳过，构造时抛出的异常会被记录后重新抛出 |

---

## 2. 各层的职责

| 层 | 负责 | 不负责 |
|---|---|---|
| 下载器 | 把客户端库的异常抛给中间件链 | 重试 |
| `RetryMiddleware` | 按状态码与异常类型产出重试副本、计算退避 | 最终失败的处理 |
| `ResponseFilterMiddleware` | 把不在处理范围内的响应变成 `HttpError` | — |
| 引擎（`RequestRunner`） | 把最终失败路由到 errback、写统计与日志、分布式 NACK；关键错误时停止爬取 | 重试 |
| errback | 业务侧的失败处理：记录、补发请求、产出兜底 Item | — |
| Redis Stream | 失败请求的重新投递与死信 | 单机模式 |

重试的条件、退避与 `RETRY_QUEUE_MODE` 见[请求生命周期 · 重试](request-lifecycle.md#5-重试)。分布式下
中间件层重试（`MAX_RETRY_TIMES`）与 Stream 重新投递（`STREAM_DELIVERY_COUNT_LIMIT`）是两层独立机制：
一个持续失败的请求在中间件层重试耗尽后进入 errback，然后被 NACK 重新投递，再经历一轮中间件重试，
直到达到投递上限进入死信（见[队列后端](queues.md#3-stream-的确认重投与回收)）。

---

## 3. 统计与日志

| 失败类别 | 日志 | 统计键 |
|---|---|---|
| 下载异常（重试耗尽或不可重试） | ERROR | `downloader/exception_count`、`downloader/exception_type_count/<类型>`、`downloader/failed_urls_count` |
| 中间件链中出现的异常（含会被重试的） | — | `download_error/<类型>` |
| `IgnoreRequestError` | DEBUG | `request_ignore_count`、`request_ignore_count/reason/<原因>`、`request_ignore_count/domain/<域名>` |
| `HttpError` | DEBUG | `request_ignore_count/status_code/<状态码>`；走 errback 时另计 `response_filtered/<状态码>` |
| callback / 输出处理异常 | ERROR | `spider_exceptions/count`、`spider_exceptions/<类型>` |
| 重试 | DEBUG | `retry_count` |
| 种子入队因队列满被丢弃 | ERROR | `scheduler/enqueue_dropped_count` |
| 请求已通过去重但入队失败（Redis 可达但写入失败，或等待 Redis 恢复期间爬虫停止）；其去重指纹随即撤销 | ERROR | `queue/put_failed` |
| 撤销上述请求的去重指纹失败（本次运行中该请求会被当作重复） | ERROR | `queue/dedup_discard_failed` |
| 分布式 ACK / NACK 写入失败（Redis Stream 的 ACK 重试后仍失败） | WARNING | `scheduler/ack_failure_count` |

单个输出（一个 Item 或一个子请求）处理失败只记 ERROR 日志并继续，不影响同一 callback 的其他输出。

**关键错误**：`MemoryError`、`SystemError`、`RecursionError` 在 errback 之后停止整个爬取，关闭原因为 `error`。

---

## 4. 在 errback 中处理失败

```python
from crawlo import Request, Spider
from crawlo.http.exceptions import HttpError, IgnoreRequestError


class MySpider(Spider):
    name = 'my'

    def start_requests(self):
        yield Request('https://example.com', callback=self.parse, errback=self.on_error)

    async def on_error(self, failure):
        request = failure.request
        if failure.check(HttpError):
            self.logger.warning("HTTP %s: %s", failure.value.status, request.url)
        elif failure.check(IgnoreRequestError):
            return  # 被中间件放弃，通常无需处理
        else:
            # 下载失败：可以产出兜底数据或新请求（errback 的输出与 callback 一样处理）
            yield {'url': request.url, 'error': failure.getErrorMessage()}
```

- 协议下载器（aiohttp / httpx / curl_cffi，含默认的 HybridDownloader）的网络异常统一包装为 `DownloadError`，
  原异常在 `failure.value.original`（也在 `__cause__`）。超时的文案以原异常类型开头（如 `ConnectTimeout`、
  `ReadTimeout`、`SocketTimeoutError`）并带本次超时秒数；只有协议库超时之外的"绝对超时"兜底触发时，文案才是
  `Absolute timeout (...)`，并注明是直连还是经代理；
- 确定性错误（证书校验失败、重定向环 / 超过最大跳数、URL 无主机）不重试，直接进 errback；
- errback 只接收一个 `Failure` 参数，可以是同步或异步函数、普通函数或生成器；
- errback 自身抛出的异常只记 ERROR 日志，不会再次触发 errback；
- 请求经 Redis 队列传递时只能恢复爬虫实例上的方法，见[请求生命周期 · 跨进程传递](request-lifecycle.md#6-跨进程传递)。

需要让某些非 2xx 响应进入 callback（例如自行处理 404），在 Spider 上设置 `handle_httpstatus_list`，
或在请求上设置 `meta['handle_httpstatus_list']` / `meta['handle_httpstatus_all'] = True`；
全局放行用 `ALLOWED_RESPONSE_CODES`，强制拒绝用 `DENIED_RESPONSE_CODES`。

---

## 5. 常见问题

| 现象 | 排查方向 |
|---|---|
| 请求"消失"，callback 与 errback 都没被调用 | 被去重过滤（DEBUG 日志 "Filtered duplicate request"）；中间件返回了新的 Request（原请求静默结束）；`process_exception` 返回了真值 |
| 404 / 403 响应进入了 callback | 1.8 默认 `LEGACY_RESPONSE_PASSTHROUGH = True`（日志中每个状态码一次 WARNING）；需要 errback 语义时设为 False |
| 分布式下同一个失败请求的 errback 被调用多次 | Stream 按 `STREAM_DELIVERY_COUNT_LIMIT` 重新投递，每次投递重新执行整个请求；errback 中的副作用需要幂等 |
| 大量 `downloader/exception_type_count/TimeoutError` | 调大 `DOWNLOAD_TIMEOUT`，或调小 `CONCURRENCY` / 调大 `DOWNLOAD_DELAY` |
| 内存持续上涨 | 子请求不受队列上限约束，回调大量产出时队列会超过 `SCHEDULER_MAX_QUEUE_SIZE`（超过 2 倍有 WARNING）；改用 Redis 队列或调小 `SEED_QUEUE_WATERMARK` |

---

## 现有引擎（仅 `LEGACY_ENGINE = True`）

所有最终失败都按下载异常处理：记 ERROR 日志（含堆栈）并计入 `downloader/exception_*`，
不区分 `IgnoreRequestError`、callback 异常与真正的下载失败。

## 相关文档

- [请求生命周期](request-lifecycle.md)
- [中间件链](middleware-chain.md)
- [队列后端与投递语义](queues.md)
- [通知指南](../guides/notification-guide.md)
