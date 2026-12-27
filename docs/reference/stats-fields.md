# 运行统计字段说明

爬虫结束时，`StatsCollector` 会输出一段 `<spider> stats:` 日志，例如 `ofweek_standalone` 的：

```text
2026-12-16 14:54:48,400 - [StatsCollector] - INFO: of_week stats:
{'concurrency_limit': 12, ...}
```

这份文档解释其中每个字段的含义、单位、写入时机，以及如何用它们判断爬虫运行状况。字段名里的 `/` 只是命名空间，不表示目录或父子事件。

!!! note "日志与 `--json` / `final_stats` 的差异"

    `crawlo run --json` 的 `stats` 与 API 返回的 `final_stats` 是原始统计；`<spider> stats:` 日志在输出前会把
    `response_status_code/200`、`response_status_code/201` 等具体状态码**合并**为 `response_status_code/2xx` 等区间，
    因此 `response_status_code/2xx` 只出现在日志里，具体状态码只出现在 `--json` / `final_stats` 里。
    其余字段两边相同（日志中的浮点数保留 2 位小数）。字段只在对应事件发生过时出现，没有发生时不会以 0 出现。

## 先读这几个字段

| 字段 | 一句话含义 | 本次示例值 |
|---|---|---:|
| `reason` | 爬虫关闭原因 | `finished` |
| `elapsed_time` | 从开始到结束的总耗时 | `45.40s` |
| `request_scheduler_count` | 成功调度入队的非重试请求数 | `44` |
| `response_received_count` | 收到的响应数 | `44` |
| `item_successful_count` | 通过全部管道的成功 item 数 | `42` |
| `queue/backlog` | 当前队列积压 | `0` |
| `downloader/p99_response_ms` | 下载响应耗时 P99（仅 `AioHttpDownloader`，见下文） | `1668.33` ms |
| `resource/eventloop_lag_ms_p99` | 事件循环延迟 P99 | `0.27` ms |

正常完成的一次运行通常是：`reason=finished`、`queue/backlog=0`、所有响应都是 2xx，`item_successful_count` 与预期条目数一致。

## 运行标识与生命周期

| 字段 | 含义 | 单位 / 类型 | 写入时机与来源 | 示例值 |
|---|---|---|---|---:|
| `spider_name` | 爬虫名称，取 `Spider.name`，缺失时取类名 | 字符串 | 爬虫关闭时由 `StatsCollector.close_spider()` 写入 | `of_week` |
| `start_time` | 爬虫开始时间 | `YYYY-MM-DD HH:MM:SS` | `LogStatsExtension` 初始化时写入 | `2026-12-16 14:54:03` |
| `end_time` | 爬虫关闭时间 | `YYYY-MM-DD HH:MM:SS` | `StatsCollector.close_spider()` 写入 | `2026-12-16 14:54:48` |
| `elapsed_time` | `end_time - start_time` | 字符串，如 `45.40s` | 关闭时由 `StatsCollector._finalize()` 计算 | `45.40s` |
| `reason` | 关闭原因 | 字符串 | 引擎关闭爬虫时传入；`StatsCollector.close_spider()` 写入 | `finished` |

常见关闭原因：

- `finished`：正常完成；
- `shutdown`：收到停止信号或外部协调关闭；
- `error`：运行或关闭阶段发生错误。使用 `crawlo run` 时，`reason=error` 会以退出码 1 结束。

## 请求、响应与 item

| 字段 | 含义 | 单位 / 类型 | 写入时机与来源 | 示例值 |
|---|---|---|---|---:|
| `request_scheduler_count` | 成功调度入队的请求数；**不含重试副本** | 累计整数 | `Scheduler` 入队成功且 `is_retry=False` 时累加 | `44` |
| `response_received_count` | 下载完成并进入中间件链的响应数，不区分状态码 | 累计整数 | `MiddlewareManager` 收到响应时累加 | `44` |
| `response_status_code/<状态码>` | 每个具体状态码的响应数，如 `response_status_code/200`、`response_status_code/404` | 累计整数 | `MiddlewareManager` 收到响应时累加；**只在 `--json` / `final_stats` 中**，日志里被合并为区间 | `44`（200） |
| `response_status_code/3xx` / `4xx` / `5xx` | 3xx / 4xx / 5xx 响应数 | 累计整数 | `MiddlewareManager` 收到响应时累加（日志与 `--json` 都有） | — |
| `response_status_code/2xx` | 2xx 响应汇总 | 累计整数 | **只在日志中**：输出 `<spider> stats:` 日志时由 `StatsCollector` 把具体状态码聚合为区间；`--json` / `final_stats` 中没有该键，请用 `response_status_code/success_count` | `44` |
| `response_status_code/success_count` | 2xx 响应计数 | 累计整数 | `ResponseCodeMiddleware` 判断 `200 <= status < 300` 时累加 | `44` |
| `response_status_code/error_count` | 4xx + 5xx 响应计数 | 累计整数 | `ResponseCodeMiddleware` 判断为客户端 / 服务端错误时累加 | — |
| `response_total_bytes` | 响应字节数累计 | 累计字节 | `ResponseCodeMiddleware` 累加：响应带 `Content-Length` 头时取头的值（压缩站点为传输字节数）；头缺失或无效时（分块传输等）按响应体长度 `len(response.body)` 计（1.8.1 起，此前计 0） | — |
| `item_successful_count` | 通过全部管道且未被丢弃的 item 数 | 累计整数 | `PipelineManager` 在 item 成功走完管道后累加 | `42` |
| `item_discard_count` | 被管道丢弃（抛出 `ItemDiscard`，包括去重管道判定为重复）的 item 数 | 累计整数 | `PipelineManager` 捕获 `ItemDiscard` 时累加 | — |
| `item_error_count` | 管道抛出 `ItemDiscard` 以外异常的 item 数 | 累计整数 | `PipelineManager` 捕获其他异常时累加 | — |
| `items_per_minute` | 平均每分钟成功 item 数 | 浮点数 | `item_successful_count / elapsed_seconds * 60` | `55.51` |
| `pages_per_minute` | 平均每分钟响应数 | 浮点数 | `response_received_count / elapsed_seconds * 60` | `58.16` |

`response_status_code/2xx` 与 `response_status_code/success_count` 在本次日志中相同，但来源不同：前者是输出日志时对 `response_status_code/200`、`response_status_code/201` 等具体状态码的汇总（只存在于日志文本中），后者是响应进入 `ResponseCodeMiddleware` 时直接累加的成功计数。脚本或监控读取 `--json` / `final_stats` 时请使用 `success_count` 或具体状态码。

`pages_per_minute` 严格来说是“响应/分钟”，并不等于“详情页/分钟”；列表页、详情页、重定向响应都会计入 `response_received_count`。

示例中：

- `42 / 45.40 × 60 ≈ 55.51`，即 `items_per_minute`；
- `44 / 45.40 × 60 ≈ 58.16`，即 `pages_per_minute`。

## 忽略与异常

| 字段 | 含义 | 单位 / 类型 | 写入时机与来源 | 示例值 |
|---|---|---|---|---:|
| `request_ignore_count` | 被忽略的请求总数（中间件抛 `IgnoreRequestError`，包括被 `ResponseFilterMiddleware` 过滤的非 2xx 响应） | 累计整数 | `RequestIgnoreMiddleware` 累加 | — |
| `request_ignore_count/reason/<原因>` | 按忽略原因计数，原因取异常消息 | 累计整数 | 同上 | — |
| `request_ignore_count/status_code/<状态码>` | 按状态码计数（异常带响应时） | 累计整数 | 同上 | — |
| `request_ignore_count/domain/<域名>` | 按域名（含端口）计数；无法解析的 URL 计入 `domain/invalid_url` | 累计整数 | 同上 | — |
| `spider_exceptions/count`、`spider_exceptions/<异常类型>` | 回调（callback）抛出的异常数 | 累计整数 | 新运行时在回调异常时累加；回调异常不会改变关闭原因 | — |
| `download_error/<异常类型>` | 下载阶段异常（如 `DownloadError`） | 累计整数 | `MiddlewareManager` 在下载异常时累加 | — |
| `downloader/exception_count`、`downloader/exception_type_count/<异常类型>`、`downloader/failed_urls_count` | 下载失败（重试耗尽后仍失败）的请求数及类型 | 累计整数 | 引擎在下载失败时累加 | — |

`<过滤器类名>/filtered_count`（如 `MemoryFilter/filtered_count`、`AioRedisFilter/filtered_count`）是请求去重过滤器拦下的重复请求数。

## 去重

| 字段 | 含义 | 单位 / 类型 | 写入时机与来源 | 示例值 |
|---|---|---|---|---:|
| `dedup/new_count` | 去重管道判定为“首次出现”的 item 数 | 累计整数 | `DedupPipeline.process_item()` 写入新指纹时累加 | `42` |
| `dedup/cleanup_count` | 去重管道资源清理次数 | 累计整数 | 去重管道 `_cleanup_resources()` 执行时累加 | `1` |
| `dedup/process_time` | 去重处理累计耗时 | 累计秒数，输出保留 2 位小数 | 每次 `DedupPipeline.process_item()` 的 `finally` 中累加 | `0.0` |
| `filter/duplicate_rps` | 最近一个日志周期内的重复过滤速率 | 次/秒 | `LogIntervalExtension` 每个 tick 计算去重计数增量 | `1.0` |

`dedup/process_time=0.0` 不代表绝对没有耗时，而是原始值可能很小，输出时浮点数统一保留两位小数后显示为 `0.0`。

`filter/duplicate_rps` 取以下计数中的最大值作为当前计数，再除以两次 tick 的间隔：

- `AioRedisFilter/filtered_count`
- `MemoryFilter/filtered_count`
- `dedup/duplicate_count`
- `dedup/new_count`

它是最近一个 `LOG_INTERVAL` 周期的快照，不是全程平均值。

## 队列

| 字段 | 含义 | 单位 / 类型 | 写入时机与来源 | 示例值 |
|---|---|---|---|---:|
| `queue_size` | 当前队列中的待处理请求数 | 瞬时整数 | `LogIntervalExtension` 每个 tick 写入；1.8.1 起引擎关闭时（在途请求结束、调度器关闭之前）再刷新一次，结束统计反映最终积压 | `0` |
| `queue/backlog` | 队列积压大小；与 `queue_size` 取值相同，用于监控侧区分语义 | 瞬时整数 | 同上 | `0` |
| `queue/pending_count` | Redis Stream 中已投递但尚未 ACK 的消息数；非 Stream 队列为 0 | 瞬时整数 | `LogIntervalExtension` 每个 tick 从 QueueManager 读取 | `0` |
| `queue/put_failed` | 请求已通过去重、但入队失败的次数（Redis 可达但写入失败，或等待 Redis 恢复期间爬虫停止）。Redis 不可达时请求不计入这里，而是等待恢复后重试入队；放弃入队后，之后再产出的同一请求仍可入队（Redis 去重在入队成功后才登记指纹；内存去重撤销已登记的指纹） | 累计计数 | 调度器入队失败时累加，只在发生时出现 | `0` |
| `queue/dedup_discard_failed` | 入队失败后撤销去重指纹也失败的次数；这些请求本次运行会被当作重复过滤。内置过滤器不会出现（1.8.1 起 `AioRedisFilter` 入队成功后才登记指纹，无需撤销），只见于自定义的"判重即登记"过滤器 | 累计计数 | 调度器撤销指纹失败时累加，只在发生时出现 | `0` |
| `queue/backend_unavailable` | 队列后端（Redis）不可达或卡住的次数：分布式 worker 出队失败退避、调度器入队时检测到 Redis 不可达而等待恢复时各累加一次 | 累计计数 | 集群节点出队退避与调度器入队等待时累加，只在发生时出现 | `0` |
| `cluster/seed_takeover` | 本 worker 接手生成种子的次数：原种子 worker 在 `start_requests` 执行完之前退出（种子锁失效），本 worker 抢到锁并重新运行 `start_requests` | 累计计数 | 分布式 worker 接手种子生成时累加，只在发生时出现 | `0` |

一次性单机爬虫结束时 `queue_size`、`queue/backlog`、`queue/pending_count` 都为 0，说明没有未处理请求，也没有未确认消息。（1.8.0 中这两个 gauge 在最后一个 tick 之后不再刷新，新运行时种子已入队时第一个 tick 就读到几十上百，运行不足一个 `LOG_INTERVAL` 时结束统计不归零；1.8.1 已修正。）分布式运行时如果 `queue/pending_count` 长时间大于 0 且不下降，通常意味着有 worker 崩溃或 XCLAIM 回收失败。

## 并发与延迟

| 字段 | 含义 | 单位 / 类型 | 写入时机与来源 | 示例值 |
|---|---|---|---|---:|
| `concurrency_limit` | 配置的初始并发上限 | 整数 | 关闭时从 TaskManager 收集 | `12` |
| `max_concurrent_seen` | 运行期间同时下载的峰值请求数 | 整数 | 新运行时：`Limiter` 每次占用下载槽时更新（不超过 `CONCURRENCY`）；现有引擎（`LEGACY_ENGINE=True`）：TaskManager 每次创建任务时更新 | `12` |
| `concurrency_utilization` | `max_concurrent_seen / max(1, concurrency_limit) × 100` | 百分比 | 关闭时计算；新运行时封顶 100%（运行中经 `set_concurrency` 调大上限时峰值可能高于初始上限） | `100.0` |
| `downloader/p99_response_ms` | 下载响应耗时的 P99 | 毫秒 | `LogIntervalExtension` 周期读取下载器的最近样本；**只有 `DOWNLOADER = 'crawlo.downloader.AioHttpDownloader'` 时产出**（默认的 `HybridDownloader` 及其他下载器不提供），且至少经过一个 `LOG_INTERVAL` 周期才写入 | `1668.33` |
| `pipeline/item/p99_latency_ms` | 各管道单 item 处理延迟 P99 的最大值 | 毫秒 | `LogIntervalExtension` 周期读取各管道的 P99 并取最大值 | `4.87` |
| `resource/eventloop_lag_ms_p50` | 事件循环延迟 P50 | 毫秒 | `EventloopLagProbe` 周期写入 | `0.1` |
| `resource/eventloop_lag_ms_p95` | 事件循环延迟 P95 | 毫秒 | 同上 | `0.21` |
| `resource/eventloop_lag_ms_p99` | 事件循环延迟 P99 | 毫秒 | 同上 | `0.27` |

!!! note "1.8.0 中 `concurrency_utilization` 可能超过 100%"

    新运行时由 `Limiter` 控制实际下载并发，TaskManager 只做在途任务登记（含等待下载槽、正在执行回调的任务）。
    1.8.0 的 `max_concurrent_seen` 取 TaskManager 的登记峰值，会出现"峰值 15 / 上限 12 / 利用率 125%"；
    1.8.1 起新运行时改按 `Limiter` 下载槽位统计，`max_concurrent_seen ≤ CONCURRENCY`、利用率 ≤ 100%。现有引擎口径不变。

延迟字段都是**快照值**，不是全程聚合：

- `downloader/p99_response_ms` 来自 `AioHttpDownloader` 最近 1000 条响应耗时（示例 `ofweek_standalone` 显式配置了该下载器）；
- `pipeline/item/p99_latency_ms` 来自管道最近 1000 条 item 处理延迟；
- `resource/eventloop_lag_ms_*` 来自事件循环探针最近约 60 个 1 秒采样点。

示例日志中下载 P99 为 1668 ms，而事件循环 P99 只有 0.27 ms，说明主要等待发生在网络/站点侧，事件循环没有被明显阻塞。

!!! note "`avg_response_time_ms`"

    1.7 的统计中有 `avg_response_time_ms`（平均响应耗时）。1.8 默认的新运行时**不再产出**该字段；
    只有设置 `LEGACY_ENGINE = True` 回到现有引擎时仍会在关闭时写入。新运行时下请改用
    `downloader/p99_response_ms`（需 `AioHttpDownloader`）或 Prometheus 指标观察下载耗时。

## MySQL 管道

以下字段由 `MySQLPipeline`（继承 `GenericSQLPipeline`，前缀 `MYSQL`）写入。其他 SQL 管道写同名字段，前缀换成各自的小写前缀（`sqlite/`、`pg/`、`clickhouse/`）。如果使用其他存储管道，这些字段不会出现。

| 字段 | 含义 | 单位 / 类型 | 写入时机与来源 | 示例值 |
|---|---|---|---|---:|
| `mysql/batch_items` | 批量写入中包含的 item 数累计 | 累计整数 | 每次批量提交成功后累加批次大小 | `42` |
| `mysql/batch_success` | 成功批量提交的次数 | 累计整数 | 每次批量提交成功后累加 | `5` |
| `mysql/batch_time` | 批量写入累计耗时 | 累计秒数，输出保留 2 位小数 | 每次批量提交成功后累加耗时 | `0.11` |
| `mysql/rows` | 数据库驱动报告的影响行数累计 | 累计整数 | 每次批量提交后累加 `rowcount` | `44` |
| `mysql/success` | 逐条写入成功的 item 数 | 累计整数 | 未开启批量时每条写入成功后累加 | `42` |
| `mysql/failed` | 写入失败而被丢弃的 item 数 | 累计整数 | 逐条写入重试后仍失败、批量降级逐条写入失败、或超过降级阈值整批丢弃时按 item 数累加（1.8.1 起批量路径也计数），同时记 ERROR | `0` |
| `mysql/skipped` | 因可跳过错误（重复数据等）未写入的 item 数 | 累计整数 | 逐条写入或降级逐条写入遇到可跳过错误时累加 | `3` |

`mysql/batch_items=42` 但 `mysql/rows=44` 是正常的：后者是数据库驱动报告的 affected rows。在 `REPLACE INTO` / UPSERT 场景下，覆盖一条已有记录可能报告 2 行影响，因此不能把 `mysql/rows` 当作 item 数使用。

## 用这些字段做快速判断

| 现象 | 可能原因 | 优先查看 |
|---|---|---|
| `reason=error` | 运行或关闭阶段出错 | 日志中的 ERROR / Traceback |
| `queue/backlog` 长期不为 0 | 下游管道阻塞、并发不足或派发停止 | `pipeline/item/p99_latency_ms`、`mysql/batch_time` |
| `response_received_count` 高但 `item_successful_count` 低 | 解析选择器未命中、item 被丢弃、回调抛异常 | 爬虫日志、`item_discard_count`、`spider_exceptions/count` |
| `downloader/p99_response_ms` 很高而事件循环 P99 很低 | 目标站点慢、网络抖动或域名延迟限制 | 站点响应时间、`DOWNLOAD_DELAY` |
| `eventloop_lag_ms_p99` 很高 | 同步阻塞代码占用事件循环 | 自定义中间件/管道中的同步耗时操作 |
| `mysql/rows` 与 item 数不一致 | UPSERT/REPLACE 的影响行数口径 | `mysql/batch_items`、`MYSQL_AUTO_UPDATE` |
| `queue/pending_count` 持续大于 0 | Redis Stream 消息未 ACK 或回收失败 | worker 状态、`XCLAIM` 日志 |

## 相关文档

- [并发与限流模型](../concepts/concurrency.md)
- [队列后端与投递语义](../concepts/queues.md)
- [Prometheus + Grafana 集成指南](../guides/prometheus-integration.md)
- [API 入口与 `final_stats` 示例](api/index.md#2-运行)
