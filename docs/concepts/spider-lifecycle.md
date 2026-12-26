# 爬虫生命周期

> 本文描述 1.8 默认的新运行时（`LEGACY_ENGINE = False`）。现有引擎的差异见文末。
> 爬虫的写法（类属性、回调、errback、钩子示例）见 [Spider 编写指南](../guides/spider-guide.md)。

---

## 1. 爬虫上的钩子

| 成员 | 调用时机 | 说明 |
|---|---|---|
| `custom_settings`（类属性 dict） | 创建爬虫时合并进本次运行的配置 | 优先级高于 settings.py |
| `__init__(self, name=None, **kwargs)` | Crawler 创建爬虫实例时 | 覆盖时先调用 `super().__init__(name, **kwargs)` |
| `start_requests()` | 组件全部打开之后，由 SeedFeeder 按需逐个拉取 | 同步或异步生成器；默认按 `start_urls` 生成 `Request(url, callback=self.parse)`，并跳过不在 `allowed_domains` 中的 URL |
| `spider_opened()` | 组件打开、种子准备好之后，进入主循环之前 | 同步或异步；抛出的异常只记 WARNING，不阻止爬取 |
| `parse(response)` | 请求没有指定 callback 时的默认回调 | 规则见[请求生命周期](request-lifecycle.md#3-callback-与输出处理) |
| `spider_closed()` | 在途请求结束之后、组件关闭之前 | 同步或异步，**无参数**；抛出的异常只记 WARNING |

需要关闭原因（`reason`）时订阅 `SPIDER_CLOSED` 事件，它以关键字参数 `reason=` 通知：

```python
from crawlo import Spider
from crawlo.event import CrawlerEvent


class MySpider(Spider):
    name = 'my'
    start_urls = ['https://example.com']

    async def spider_opened(self):
        self.db = await connect_db()
        self.crawler.subscriber.subscribe(self.on_closed, event=CrawlerEvent.SPIDER_CLOSED)

    async def spider_closed(self):
        await self.db.close()

    async def on_closed(self, reason):
        self.logger.info("closed: %s", reason)
```

管道与扩展有各自的 `open_spider` / `close_spider` 与 `spider_opened` / `spider_closed` 钩子，
分别见管道与[扩展开发](../guides/extension-guide.md)文档。

---

## 2. 启动顺序

```
Crawler 初始化
  创建 Spider（合并 custom_settings）→ build_engine（按 LEGACY_ENGINE 选择引擎）→ StatsCollector、扩展
Engine.start_spider
  ① RuntimeBuilder 按依赖顺序打开组件，并把关闭函数登记到 LifecycleStack：
       Scheduler（队列 + 去重）→ 下载器（注入唯一的 MiddlewareManager）→ 管道（open_spider）→ 中间件 open()
  ② ClusterNode.start()          分布式模式：注册 worker、创建心跳 / failover / 消息组件（见分布式文档）
  ③ 接入分布式全局限速           仅 DISTRIBUTED_RATE_LIMIT_ENABLED=True
  ④ 准备种子                     检查点续爬（CHECKPOINT_ENABLED）→ 分布式种子锁 → 解析 start_requests
  ⑤ SPIDER_OPENED 事件 + spider.spider_opened()
Engine.crawl
  启动 SeedFeeder 任务、集群后台任务（心跳、维护循环、消息订阅），进入主循环
```

- 续爬成功时不再调用 `start_requests`；分布式下没抢到种子锁的 worker 也不调用，只消费队列。
- `start_requests` 解析失败（调用本身抛异常）时启动失败；迭代过程中抛异常则停止生成种子，已入队的请求照常处理，
  关闭原因记为 `error`。

---

## 3. 运行与退出条件

主循环的状态：`RUNNING → DRAINING → STOPPED`。它没有请求可取时等待唤醒事件（入队成功、请求结束、
种子耗尽、`request_stop()`），不轮询。

| 模式 | 结束条件 |
|---|---|
| 单机 | 种子已耗尽（进入 DRAINING）**且** 在途请求为 0 **且** 调度器为空 |
| 分布式 | 由 ClusterNode 判断：连续空闲 `DISTRIBUTED_WORKER_IDLE_TIMEOUT` 秒后本 worker 退出，或 leader 协调整个集群退出，或收到 `control:state = shutdown`（见[分布式 Worker 生命周期](distributed-worker-lifecycle.md)） |

此外，关键错误（`MemoryError` 等）、信号（Ctrl+C / SIGTERM）都会请求停止。

---

## 4. 关闭顺序

`close_spider(reason)` 的固定顺序：

1. 停止派发新请求；
2. 等待在途请求任务结束；
3. 检查点（仅 `CHECKPOINT_ENABLED = True`）：`reason == 'shutdown'` 且 `CHECKPOINT_SAVE_ON_SIGNAL = True`（默认 False）时保存，`'finished'` 时清除，`'error'` 时既不保存也不清除；
4. 调用 `spider.spider_closed()`；
5. 按打开的逆序关闭组件：中间件 `close()` → 管道（`close_spider`）→ 下载器 → 集群节点（分布式）→ 调度器。
   每一步有独立超时（下载器为 `DOWNLOADER_CLOSE_TIMEOUT`，默认 30 秒；调度器 5 秒；其余步骤 30 秒），一步失败或超时只记录，不影响其余步骤；
6. Crawler 收尾：输出统计、发送 `SPIDER_CLOSED(reason=...)` 事件、关闭扩展。

| `reason` | 含义 |
|---|---|
| `finished` | 正常结束 |
| `shutdown` | 收到停止信号，或分布式下读到持久化的 `shutdown` 控制状态 |
| `error` | 关键错误、`start_requests` 迭代中抛异常、爬取流程异常 |

`shutdown` 的优先级最高，不会被随后的其他原因覆盖。

---

## 现有引擎（仅 `LEGACY_ENGINE = True`）

- 组件在引擎各处分别构造（下载器自建 MiddlewareManager），关闭顺序在 `close_spider` 中手写；
- 主循环靠"多个组件同时空闲 + 二次确认 + 轮询"判断结束；
- 种子由传统 / 受控生成模式产出（`ENABLE_CONTROLLED_REQUEST_GENERATION` 等已弃用的键只在此时读取）。

## 相关文档

- [请求生命周期](request-lifecycle.md)
- [错误处理机制](error-handling.md)
- [检查点系统](checkpoint-guide.md)
- [分布式 Worker 生命周期](distributed-worker-lifecycle.md)
