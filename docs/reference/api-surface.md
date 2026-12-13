# Crawlo 公共 API 面（API Surface）

> 本文档是 1.0 稳定化的**唯一权威 API 清单**（Single Source of Truth）。
> 基线日期：2026-08-10。后续 PR 触碰本清单内任何 frozen 符号，
> 必须同步更新本文档，否则 CI 兼容性测试会拦截。

## 1. 状态定义

| 状态 | 含义 | 变更规则 |
|---|---|---|
| `frozen` | 1.0 之前**不可改名、不可删除、不可改签名**| 必须走 Deprecation 周期（见 DEPRECATION.md），至少 2 个 minor |
| `experimental` | 可小幅调整，但需 DeprecationWarning | 调整前更新本文档并记录 |
| `internal` | 下划线开头或仅供框架内部使用 | 不承诺兼容性，用户不应依赖 |
| `optional` | 依赖可选库（Playwright / asyncmy / pymongo 等）才可用 | 缺依赖时导入返回 `None` 或抛 ImportError，行为本身 frozen |

默认规则：**凡出现在本文档的符号，一律视为 `frozen`**，除非显式标注 `experimental`。

## 2. 顶层导出 `crawlo.*`

`from crawlo import ...` 可直接使用的全部符号（PEP 562 延迟导入，行为 frozen）：

| 符号 | 类型 | 状态 | 实际来源 |
|---|---|---|---|
| `Crawler` | 类 | frozen | `crawlo.crawler.Crawler` |
| `CrawlerProcess` | 类 | frozen | `crawlo.crawler.CrawlerProcess` |
| `CrawloFramework` | 类 | frozen | `crawlo.crawler.CrawloFramework` |
| `Spider` | 类 | frozen | `crawlo.spider.Spider` |
| `Item` / `Field` | 类 | frozen | `crawlo.items` |
| `Request` / `Response` | 类 | frozen | `crawlo.http` |
| `DownloaderBase` | 类 | frozen | `crawlo.downloader` |
| `BaseMiddleware` | 类 | frozen | `crawlo.middleware` |
| `Failure` | 类 | frozen | `crawlo.core.errors` |
| `run_spider` / `run_spiders` | 函数 | frozen | `crawlo.crawler` |
| `create_crawler` / `configure_framework` | 函数 | frozen | `crawlo.crawler` |
| `get_framework` / `reset_framework` | 函数 | frozen | `crawlo.crawler` |
| `get_framework_initializer` / `initialize_framework` | 函数 | frozen | `crawlo.core` |
| `cleaners` / `helpers` | 模块别名 | frozen | `crawlo.utils` |
| `TimeUtils` 及 `parse_time` / `format_time` / `time_diff` / `to_timestamp` / `to_datetime` / `now` / `to_timezone` / `to_utc` / `to_local` / `from_timestamp_with_tz` | 类/函数 | frozen | `crawlo.utils.time_utils` |
| `__version__` | 字符串 | frozen | `crawlo.__version__` |

## 3. 核心组件（`crawlo.core`）

### 3.1 Engine 引擎

`crawlo.core.engine.Engine` —— 爬取执行引擎，签名由 `tests/arch/test_public_api_signatures.py` 哈希守护。

- `__init__` / `engine_start` / `start_spider` / `crawl` / `enqueue_request` / `close_spider` / `get_generation_stats`

### 3.1.1 新运行时（`crawlo.core.runtime`，1.8 a2 进行中）

| 符号 | 状态 | 说明 |
|---|---|---|
| `RuntimeEngine` | experimental | `LEGACY_ENGINE=False` 时使用的引擎；继承 `Engine`，公开方法与之相同 |
| `build_engine` / `use_legacy_engine` | experimental | 按 `LEGACY_ENGINE` 构造引擎；Crawler 内部使用 |
| `RuntimeBuilder`（`crawlo.core.runtime.builder`） | internal | 新运行时的单一组合根（BOOT-13）：按依赖顺序构造并打开调度器、下载器（注入唯一 MiddlewareManager）、管道、中间件 |
| `crawlo.core.runtime.lifecycle.LifecycleStack` | internal | 组件打开 / LIFO 关闭栈，每步独立超时与异常隔离（BOOT-13） |
| `crawlo.core.runtime.runner.RequestRunner` | internal | 新运行时的单请求执行，取代 `Engine._crawl` / `_fetch`（CORE-08） |
| `crawlo.core.runtime.limiter`：`Limiter` / `DelayPolicy` / `Slot` / `TokenSource` / `request_domain` | experimental | 新运行时唯一限流点（CORE-04）：全局 + 按域名并发、槽外域名延迟、`meta['_not_before']`、可选令牌来源 |
| `crawlo.core.runtime.dispatch.RuntimeDispatcher` | internal | 新运行时的派发器（每请求一个任务；事件驱动主循环与退出状态机 `RUNNING / DRAINING / STOPPED`，CORE-07） |
| `crawlo.core.runtime.seeds.SeedFeeder` | internal | 新运行时的种子供给（单一水位，CORE-05） |
| `crawlo.core.runtime.outputs`：`OutputHandler` / `iter_outputs` | internal | 新运行时的输出处理（CORE-06）：回调 / errback 输出当场处理；`iter_outputs` 为统一的输出归一化 |
| `crawlo.core.runtime.sink.RuntimeRequestSink` | internal | 新运行时的 RequestSink 实现（CORE-12） |
| `crawlo.utils.request.delay.DelayPolicy` | experimental | 按域名计算抓取间隔（`DOWNLOAD_DELAY` / `DOWNLOAD_DELAY_OVERRIDES` / `RANDOMNESS`），Limiter 与 `DownloadDelayMiddleware` 共用（MW-05） |
| `crawlo.utils.request.sink`：`RequestSink` / `Origin` / `ORIGINS` / `EngineRequestSink` / `request_sink_of` | experimental | 入队端口（CORE-12）：`enqueue(request, *, origin, delay=0)`，origin 为 seed / child / reschedule / retry；现有引擎经 `EngineRequestSink` 原样转调 `engine.enqueue_request` |

### 3.2 ApplicationContext 应用上下文

`crawlo.core.application.ApplicationContext` —— 组合式容器（runtime / spider / resource）。

- `register_spider` / `get_spider` / `unregister_spider` / `add_resource` / `remove_resource` / `cleanup`

`crawlo.core.application.Application`（experimental，1.8 BOOT-03）—— 一次运行的上下文：持有 `settings` 与需统一释放的资源。
`CrawlerProcess` 每实例创建并持有一个（`process.app`），未显式传 settings 时使用全局配置的独立副本（`LEGACY_SHARED_SETTINGS=True` 恢复共享）。

- `Application.default()`：进程默认实例；`get_global_context()` / `initialize_framework()` 是它的兼容视图（frozen，行为不变）
- `Application.for_process(settings=None)` / `settings` / `context` / `is_default` / `closed` / `add_resource` / `remove_resource` / `async close()`

`get_global_context` / `reset_global_context` / `set_global_context` / `register_context_ready_callback`：frozen。
DI 容器 `default_container` / `Container` / `inject` / `Scope` / `create_context`：**deprecated**（1.8 起访问即 DeprecationWarning，框架内部不再使用，2.0 删除）。

### 3.3 Processor 处理器

`crawlo.core.processor.Processor` —— 响应处理流水线。

- `open` / `start` / `stop` / `enqueue` / `process_once` / `idle_async` / `close` / `get_stats`

### 3.4 调度

`crawlo.core.scheduling.Scheduler`（`crawlo.core.scheduling.task_scheduler`）：

- `queue_type` / `create_instance` / `open` / `next_request` / `next_request_blocking` / `enqueue_request` / `async_idle` / `async_size` / `close` / `next_request_with_ack` / `ack_request` / `nack_request`

`crawlo.core.scheduling.TaskManager` —— 引擎内部的异步任务管理器：在途爬取任务登记、全局并发控制（动态信号量）与任务统计；`create_task(coro, timeout=None, *, acquire=True)`，新运行时传 `acquire=False`（只登记、不限流）；不是定时任务调度器（定时任务见 `crawlo schedule`）（experimental，v0.x 演进中）。

`crawlo.core.scheduling` 模块导出（frozen）：`Scheduler` / `TaskManager`。

### 3.5 初始化系统（`crawlo.core.initialization`）

| 符号 | 状态 | 说明 |
|---|---|---|
| `initialize_framework` / `is_framework_ready` / `get_framework_context` | frozen | 框架初始化主入口 |
| `CoreInitializer` | frozen | 初始化器实现 |
| `Initializer` / `BaseInitializer` / `InitializerRegistry` | frozen | 插件初始化扩展点 |
| `register_initializer` / `register_phase_function` / `get_global_registry` | frozen | 注册 API |
| `InitializationPhase` / `PhaseDefinition` / `PhaseResult` / `PHASE_DEFINITIONS` | frozen | 阶段模型 |
| `InitializationContext` / `InitializationTimer` / `create_initialization_result` | frozen | 上下文与工具 |
| `get_phase_definition` / `get_execution_order` / `validate_dependencies` / `detect_circular_dependencies` / `validate_phase_dependencies` | frozen | 阶段工具 |
| `LoggingInitializer` / `SettingsInitializer` / `CoreComponentsInitializer` / `ExtensionsInitializer` / `FrameworkStartupLogger` / `register_built_in_initializers` | internal | 内置初始化器 |

### 3.6 配置（`crawlo.core.config`）

| 符号 | 状态 | 说明 |
|---|---|---|
| `CrawloConfig` | frozen | 配置对象 |
| `RunMode` | frozen | standalone / distributed / auto 枚举 |
| `BASE_CONFIG` / `MODE_CONFIG_MAP` | frozen | 默认配置与模式映射 |
| `ConfigValidator` | frozen | 配置校验 |
| `create_config` / `validate_config` / `standalone_mode` / `distributed_mode` / `auto_mode` / `from_env` | frozen | 便捷工厂 |
| `_make_standalone` / `_make_distributed` / `_make_auto` / `_make_from_env` | internal | 内部实现 |

### 3.7 其他核心公开符号

| 符号 | 状态 | 说明 |
|---|---|---|
| `crawlo.event.CrawlerEvent` | frozen | 事件枚举（SPIDER_OPENED / SPIDER_CLOSED / REQUEST_SCHEDULED / RESPONSE_RECEIVED / ITEM_SUCCESSFUL / ITEM_DISCARD 等） |
| `crawlo.event.Subscriber` / `NotifyResult` / `CRITICAL_EVENTS` | frozen | 发布/订阅 |
| `crawlo.core.errors.Failure` / `ErrorContext` / `DetailedException` | frozen | 异常体系（详见 `docs/reference/api/index.md`） |
| `crawlo.core.component_base` / `component_registry` / `component_utils` / `factories` / `interfaces` | deprecated（1.8，2.0 删除） | 组件注册表已移除，Crawler 直接构造组件；模块仍可导入，导入时 DeprecationWarning |
| `crawlo.core.get_framework_logger(name)` | frozen | 框架日志便捷函数 |

## 4. 爬虫与请求（`crawlo.spider` / `crawlo.http` / `crawlo.items`）

### 4.1 Spider（`crawlo.spider`）

| 符号 | 状态 |
|---|---|
| `Spider` / `SpiderMeta` | frozen |
| `SpiderStatsTracker` / `SpiderDiscoveryState` | frozen |
| `SpiderLoader` / `SpiderResolver` | frozen |
| `create_spider_from_template` | frozen |
| `get_global_spider_registry` / `get_spider_by_name` / `get_all_spider_classes` / `get_spider_names` / `is_spider_registered` / `unregister_spider` / `reset_spider_registry` | frozen |

### 4.2 HTTP 对象（`crawlo.http`）

| 符号 | 状态 | 说明 |
|---|---|---|
| `Request` | frozen | 请求对象（url / method / headers / body / meta / callback / priority / depth / dont_filter 等） |
| `Response` | frozen | 响应对象（css / xpath / json / text / follow / urljoin 等） |
| `RequestPriority` | frozen | 优先级常量 |
| `crawlo.http.curl.CurlParser` | stable（1.8 新路径） | curl 命令解析；`crawlo.utils.parsing.CurlParser` 旧路径继续可用（懒转发到同一对象） |

### 4.3 Item（`crawlo.items`）

| 符号 | 状态 |
|---|---|
| `Item` / `Field` / `ItemMeta` | frozen |
| `ItemInitError` / `ItemAttributeError` | frozen |

## 5. 下载器（`crawlo.downloader`）

### 5.1 基类与注册 API

| 符号 | 状态 | 说明 |
|---|---|---|
| `HttpDownloaderBase`（`crawlo.downloader._http_base`） | experimental | 协议下载器基类（DL-03）：`request_timeout` / `has_request_timeout` / `make_semaphore` / `check_content_length` / `read_limited` / `build_response`；子类的 `download()` 自动把网络库异常包装为 `DownloadError`（`.original` 为原异常） |
| `DownloaderBase` | frozen | 下载器 ABC：`create_instance` / `open` / `fetch` / `download` / `close` / `idle` / `get_stats` / `health_check`；1.8 新增 `aopen()`（experimental，DL-11）。子类的 `close()` 自动包装为只执行一次；`idle()` 不应被子类覆盖 |
| `ActivateRequestManager` | frozen | 活跃请求管理器 |
| `register_downloader(name, cls)` | frozen | 插件注册 API（P3 已落地） |
| `unregister_downloader(name)` | frozen | 注销 API |
| `get_downloader_class(name)` / `DOWNLOADER_MAP` | frozen | 名称→类解析；1.8 起内置下载器按需导入，依赖缺失时访问抛 `ImportError`（此前为 `None`） |
| `available_downloaders()` | stable（1.8 新增） | 依赖已安装的内置下载器：短名称→类名，不导入实现模块 |

### 5.2 插件注册表（`crawlo.plugin`）

| 符号 | 状态 | 说明 |
|---|---|---|
| `register_middleware(name, cls)` / `unregister_middleware(name)` | frozen | 中间件注册 API（`crawlo.middleware` 同步导出） |
| `register_pipeline(name, cls)` / `unregister_pipeline(name)` | frozen | 管道注册 API（`crawlo.pipelines` 同步导出） |
| `register_extension(name, cls)` / `unregister_extension(name)` | frozen | 扩展注册 API（`crawlo.extensions` 同步导出） |
| `resolve_plugin(name)` / `get_registered_names()` | frozen | 注册表查询 |
| `PREFIX_MIDDLEWARE` / `PREFIX_PIPELINE` / `PREFIX_EXTENSION` | frozen | 类型前缀常量 |

实现位于 `crawlo.utils.plugins`（统一注册表，分区：middleware / pipeline / extension / downloader / queue_backend / filter；`register_downloader`、`register_queue_backend` 写入同一张表）。
`load_object` 解析顺序：`kind:name`（kind 为已知种类）查该分区 → 含 `.` 或 `:` 的路径按 import 解析（失败时保留原异常） → 裸名依次查各分区。
插件开发见 `docs/guides/plugin-development.md`，示例见 `examples/plugin_hello_world/`。

### 5.2 内置下载器

| 符号 | 状态 | 依赖 |
|---|---|---|
| `AioHttpDownloader` | frozen | aiohttp |
| `HttpXDownloader` | frozen | httpx |
| `CurlCffiDownloader` | frozen | curl_cffi |
| `HybridDownloader` | frozen | 多下载器组合 |
| `PlaywrightDownloader` | optional | playwright |
| `DrissionPageDownloader` | optional | drissionpage |
| `CloakBrowserDownloader` | optional | cloakbrowser |
| `CamoufoxDownloader` | optional | camoufox |

设置键：`DOWNLOADER`（默认 `crawlo.downloader.HybridDownloader`），短名称见 `DOWNLOADER_MAP`。

## 6. 中间件（`crawlo.middleware`）

### 6.1 基类与注册

- `BaseMiddleware`（frozen）：`process_request` / `process_response` / `process_exception` / `create_instance`
- `MiddlewareManager`（frozen）：`create_instance` / `download`（中间件链入口）
- `MiddlewarePriority` / `MiddlewarePriorityGroup` / `BUILTIN_MIDDLEWARE_PRIORITIES` / `get_default_middleware_priority`（frozen，经 `crawlo.utils` 亦可导入）


### 6.2 内置中间件

| 符号 | 状态 | 职责 |
|---|---|---|
| `RequestIgnoreMiddleware` | frozen | 请求忽略 |
| `DownloadDelayMiddleware` | frozen | 下载延迟/随机化 |
| `DefaultHeaderMiddleware` | frozen | 默认请求头 |
| `DynamicRenderMiddleware` | frozen | 动态渲染分流 |
| `CloudflareBypassMiddleware` | frozen | CF 绕过链 |
| `OffsiteMiddleware` | frozen | 域名白名单 |
| `ProxyMiddleware` | frozen | 静态/动态代理 |
| `RetryMiddleware` | frozen | 重试 |
| `ResponseCodeMiddleware` | frozen | 状态码处理 |
| `ResponseFilterMiddleware` | frozen | 响应过滤 |
| `FileMiddleware` | frozen | 文件下载 |

设置键：`MIDDLEWARES`（有序 dict：类路径 → 优先级）。

## 7. 管道（`crawlo.pipelines`）

### 7.1 基类

- `BasePipeline` / `ResourceManagedPipeline` / `FileBasedPipeline`（frozen）
- `GenericSQLPipeline` / `GenericDocumentPipeline`（frozen）

### 7.2 内置管道

| 符号 | 状态 | 依赖 |
|---|---|---|
| `ConsolePipeline` | frozen | 无 |
| `CsvPipeline` / `CsvDictPipeline` / `JsonLinesPipeline` / `JsonArrayPipeline` / `JsonPipeline`（别名） | frozen | 无 |
| `MemoryDedupPipeline` / `RedisDedupPipeline` | frozen | Redis 版需 redis |
| `MySQLPipeline` / `SQLitePipeline` / `PostgreSQLPipeline` / `ClickHousePipeline` | optional | asyncmy / aiosqlite / asyncpg / clickhouse-connect |
| `MongoPipeline` / `ElasticsearchPipeline` | optional | pymongo / elasticsearch |
| `HBasePipeline` | optional | happybase |
| `BloomDedupPipeline` / `MySQLDedupPipeline` / `DatabaseDedupPipeline` | optional | 依赖对应存储 |

> 延迟加载语义（frozen）：缺依赖时 `from crawlo.pipelines import MySQLPipeline` 抛 ImportError；显式依赖安装后行为不变。

设置键：`PIPELINES`（有序 dict：类路径 → 优先级）。

## 8. 队列（`crawlo.queue`）

### 8.1 管理入口

- `QueueManager`（frozen）：`initialize` / `put` / `get` / `get_blocking` / `size` / `max_size` / `async_empty` / `close` / `get_status` / `get_queue_stats`
- `QueueManager.put(..., *, timeout=None, block=True)`、`Scheduler.enqueue_request(request, *, block=True)`（1.8，CORE-05）：`block=False` 时不受队列上限阻塞、不经满时策略与队列侧背压延迟，直接入队
- `QueueManager.get(*, saturated=None)`、`Scheduler.next_request(*, saturated=None)`（1.8，QUE-16）：可选的域名集合，后端支持按域名出队（内存队列）时跳过这些域名；其他后端忽略
- `QueueManager` 1.8 新增（experimental，QUE-02）：`get_with_receipt` / `ack` / `nack` / `recover_stale` / `pending_count` / `snapshot` / `size_nowait` / `backend`（只读，底层后端对象）。后端不具备相应能力时为安全的空操作（`recover_stale` / `pending_count` 返回 0，`size_nowait` 返回 None）
- `crawlo.queue.protocol`（experimental，QUE-02）：`QueueBackend`（put / get / size / close）与可选能力 `SupportsReceipt` / `SupportsRecovery` / `SupportsPendingInfo` / `SupportsBacklog` / `SupportsBlockingGet` / `SupportsDomainAwareGet`（均为 `runtime_checkable` Protocol，后端无需继承）、`QueueSnapshot`、`Receipt`
- `register_queue_backend(name, backend_cls)` / `unregister_queue_backend(name)`（frozen，P3 落地）
- `QueueConfig` / `QueueType`（frozen）

### 8.2 后端

| 符号 | 状态 | 说明 |
|---|---|---|
| `SpiderPriorityQueue` | frozen | 内存优先级队列 |
| `DiskQueue` | frozen | 磁盘持久化队列 |
| `RedisPriorityQueue` | frozen | Redis ZSET 优先级队列 |
| `RedisStreamQueue` | frozen | Redis Stream 队列（支持 cluster 轮询回退） |

### 8.3 背压（`crawlo.queue.backpressure`）

| 符号 | 状态 |
|---|---|
| `BackpressureController` / `PressureLevel` / `BackpressureMetrics` / `IBackpressureStrategy` / `BackpressureStrategyConfig` | frozen |
| `QueueSizeStrategy` / `AdaptiveStrategy` / `CompositeStrategy` | frozen |
| `BackpressureMetricsCollector` / `QueueMetrics` / `IntelligentBackpressureCalculator` / `BackpressureMonitor` | deprecated（1.8，2.0 删除；包级访问告警） |

### 8.4 任务追踪

- `TaskTracker` / `TaskResult`（frozen，`crawlo.queue.task_tracker`）

## 9. 去重过滤（`crawlo.filters`）

| 符号 | 状态 | 说明 |
|---|---|---|
| `BaseFilter` | frozen | `requested` / `add_fingerprint` / `__contains__` / `get_stats` |
| `MemoryFilter` / `MemoryFileFilter` | frozen | 单机去重 |
| `AioRedisFilter` | optional | Redis 分布式去重 |
| `FILTER_MAP` / `get_filter_class(name)` | frozen | 名称→类解析 |

设置键：`FILTER_CLASS`（默认 `crawlo.filters.MemoryFilter`）。

## 10. 统计（`crawlo.stats`）

| 符号 | 状态 | 说明 |
|---|---|---|
| `StatsCollector` | frozen | 收集器：`inc_value` / `set_value` / `get_stats` 等 |
| `StatsBackend` / `MemoryStatsBackend` / `RedisStatsBackend` / `FileStatsBackend` | frozen | 后端抽象与实现 |
| `StatsBackendFactory` | frozen | 工厂 |
| `PrometheusStatsBackend` | optional | 需 `crawlo[monitoring]` |

设置键：`STATS_BACKEND` / `STATS_DUMP` / `PROMETHEUS_*`。

## 11. 扩展（`crawlo.extensions`）

| 符号 | 状态 | 说明 |
|---|---|---|
| `ExtensionManager` | frozen | 扩展管理器（按 `EXTENSIONS` 设置加载） |
| `LogIntervalExtension` / `LogStats` / `CustomLoggerExtension` / `HealthCheckExtension` / `RequestRecorderExtension` / `EventloopLagProbe` | frozen | 内置扩展 |
| `MemoryMonitorExtension` / `MySQLMonitorExtension` / `RedisMonitorExtension` | frozen | 监控扩展 |

### 11.1 通知系统（`crawlo.extensions.notifications`）

| 符号 | 状态 | 说明 |
|---|---|---|
| `NotificationMessage` / `NotificationResponse` / `ChannelResponse` / `ChannelType` / `NotificationType` | frozen | 数据模型 |
| `NotificationDispatcher` / `get_notifier` | frozen | 分发器 |
| `CrawlerNotificationHandler` / `get_notification_handler` | frozen | 爬虫事件处理器 |
| `send_crawler_status` / `send_crawler_alert` / `send_crawler_progress` / `send_template_notification` / `list_notification_templates` / `add_custom_notification_template` | frozen | 同步便捷函数 |
| `async_send_crawler_status` / `async_send_crawler_alert` / `async_send_template_notification` | frozen | 异步便捷函数 |
| `MessageTemplateManager` / `get_template_manager` / `render_message` / `list_available_templates` / `get_template_parameters` / `COMMON_VARIABLES` | frozen | 模板系统 |
| `TemplateVariable` / `TemplateVar` / `TemplateName` / `Template` | frozen | 模板枚举 |
| `ResourceMonitorTemplateManager` / `get_resource_monitor_manager` / `render_resource_monitor_template` / `list_resource_monitor_templates` | frozen | 资源监控模板管理 |
| `ResourceTemplate` / `ResourceMonitorVariable` / `ResourceMonitorCategory` | frozen | 资源监控模板枚举 |
| `get_mysql_monitor_templates` / `get_redis_monitor_templates` / `get_mongodb_monitor_templates` / `get_resource_leak_monitor_templates` | frozen | 各资源类型模板函数 |
| `get_mysql_resource_templates` / `get_redis_resource_templates` / `get_mongodb_resource_templates` / `get_resource_leak_templates` | frozen | 各资源类型模板函数（别名） |
| `MessageDeduplicator` / `get_deduplicator` / `reset_deduplicator` / `apply_settings_config` / `ensure_config_loaded` | frozen | 去重与配置 |

渠道（`crawlo.extensions.notifications.channels`）：

| 符号 | 状态 |
|---|---|
| `NotificationChannel`（抽象基类） | frozen |
| `DingTalkChannel` / `FeishuChannel` / `WeComChannel` / `EmailChannel` / `SmsChannel` | frozen |
| `get_dingtalk_channel` / `get_feishu_channel` / `get_wecom_channel` / `get_email_channel` / `get_sms_channel` / `ALL_CHANNELS` | frozen |

设置键：`NOTIFICATION_ENABLED` / `NOTIFICATION_CHANNELS` / `DINGTALK_*` / `FEISHU_*` / `WECOM_*`。

## 12. 集群（`crawlo.cluster`）

| 符号 | 状态 | 说明 |
|---|---|---|
| `WorkerRegistry` | frozen | Worker 注册 |
| `HeartbeatDaemon` | frozen | 心跳 |
| `DistributedLock` | frozen | 分布式锁（含 leader fencing） |
| `FailoverManager` | frozen | 故障转移 |
| `ProgressAggregator` | frozen | 进度聚合 |
| `DistributedRateLimiter` | frozen | 分布式限流 |
| `ClusterMonitor` | frozen | 集群监控 |
| `DynamicConfig` | frozen | 动态配置 |
| `ClusterMessenger` | frozen | 消息通道 |
| `ClusterMixin` / `ClusterState` | frozen | `ClusterState`：集群组件状态容器（ClusterNode.state）；`ClusterMixin`：1.8 起为弃用 shim（Engine 不再继承，方法委托 `self._cluster_node` 并发 DeprecationWarning，2.0 删除） |
| `_ack_message` | internal | 内部函数 |
| `crawlo.cluster.coordinator`：`ack_stream_message` / `LEGACY_METHODS` / `LEGACY_ATTRS` | internal | Stream ACK/NACK 原语；1.x 集群下划线名 → ClusterNode 新名的映射（CLU-03） |
| `crawlo.core.cluster_node`：`ClusterNode` / `EngineHooks` / `EngineClusterHooks` | internal | 本 Worker 的集群协调（CLU-03）：Engine 组合持有（`engine._cluster_node`），只经 `EngineHooks` 与引擎交互 |
| `crawlo.core.engine_distributed.DistributedCoordinator` | internal | 已并入 ClusterNode；构造时发 DeprecationWarning，2.0 删除 |

## 13. 检查点（`crawlo.checkpoint`）

- `CheckpointManager`（frozen）：保存/恢复断点，支持 json / sqlite 后端。

设置键：`CHECKPOINT_ENABLED` / `CHECKPOINT_STORAGE` / `CHECKPOINT_DIR` / `CHECKPOINT_SAVE_ON_SIGNAL`。

## 14. 日志（`crawlo.logging`）

| 符号 | 状态 |
|---|---|
| `get_logger(name)` | frozen |
| `configure_logging(settings, **kwargs)` | frozen |
| `is_configured()` | frozen |
| `LogManager` / `LoggerFactory` / `LogConfig` | frozen |

## 15. MCP（`crawlo.mcp`）

| 符号 | 状态 | 说明 |
|---|---|---|
| `mcp` / `main` | frozen | FastMCP 实例与入口（`crawlo-mcp`） |
| `QuickFetcher` / `quick_fetch` / `FetchResult` | frozen | 快速抓取 API |

MCP 工具（`crawlo-mcp` 暴露，frozen）：

| 工具 | 签名摘要 |
|---|---|
| `fetch` | `(url, mode="basic", format="markdown", max_length=0, cookies=None, persist_session=True)` |
| `extract` | `(url, pattern, mode="basic", context_chars=150, cookies=None)` |
| `spider` | `(urls, mode="basic", format="markdown", concurrency=2, delay=0.0, cookies=None)` |
| `evaluate` | `(url, script, mode="stealth")` |
| `screenshot` | `(url, mode="stealth")` |
| `status` | `()` |

## 16. 工具库（`crawlo.utils`）

| 子包 | 符号 | 状态 |
|---|---|---|
| `crawlo.utils`（顶层） | `parse_cookies` / `regex_search` / `regex_findall` / `regex_findone` / `get_header_value` / `FingerprintGenerator` / `RequestSerializer` / `EncodingDetector` / `detect_encoding` / `decode_body` / `BatchProcessor` / `RedisBatchProcessor` / `batch_process` / `process_in_batches` / `MiddlewarePriority` 系列 | frozen |
| `crawlo.utils.text` | `TextCleaner` + 10 个文本清理函数 | frozen |
| `crawlo.utils.text`（完整符号） | `TextCleaner` / `remove_html_tags` / `decode_html_entities` / `remove_extra_whitespace` / `remove_special_chars` / `normalize_unicode` / `clean_text` / `extract_numbers` / `extract_emails` / `extract_urls` / `extract_phones` / `strip_control_chars` / `truncate` | frozen |
| `crawlo.utils.parsing` | `CurlParser` / `SelectorConverter` / `PageActionHandler` / `format_datetime` / `format_duration` / `get_time_until_next` | frozen |
| `crawlo.utils.db` | `MySQLHelper` / `get_mysql_helper` / `check_exists` / `SQLBuilder` / `MySQLConnectionPoolManager` / `get_mysql_pool` / `close_all_mysql_pools` / `is_pool_active` / `get_mysql_pool_stats` / `SQLDialect` / `MySQLDialect` / `PostgreSQLDialect` / `SQLiteDialect` / `ClickHouseDialect` / `BasePoolManager` / `MySQLExistsChecker` | frozen（MySQL 相关 optional） |
| `crawlo.utils.redis` | `RedisConfig` / `generate_redis_url` / `parse_redis_url` / `create_redis_config` / `redis_url_to_config` / `config_to_redis_url` / `RedisConnectionPool` / `get_redis_pool` / `close_all_pools` / `CrawloRedisManager` / `get_isolated_redis_pool` / `get_redis_manager` / `RedisKeyManager` / `RedisKeyValidator` / `validate_redis_key_naming` / `validate_multiple_redis_keys` / `get_redis_key_info` / `print_validation_report` / `create_redis_key_manager` / `get_redis_key_manager_from_settings` | frozen |
| `crawlo.utils.concurrency` | `AsyncRLock` / `AsyncLock` / `AsyncSemaphore` / `AsyncEvent` / `AsyncCondition` / `apply_windows_patches` / `run_with_cleanup` / `ProcessSignalHandler` / `SpiderDiscoveryUtils` / `SettingsUtils` | frozen |
| `crawlo.utils.adaptive_selector` | `ElementFingerprint` / `SimilarityMatcher` / `FingerprintStorage` / `SqliteStorage` / `RedisStorage` | frozen |
| `crawlo.utils.encoding` | `EncodingDetector` / `detect_encoding` / `decode_body` | frozen |
| `crawlo.utils.request` | `set_request` / `request_to_dict` / `request_from_dict` / `FingerprintGenerator` / `parse_cookies` / `regex_search` / `regex_findall` / `regex_findone` / `get_header_value` | frozen |
| `crawlo.utils.errors` | `ErrorHandler` / `handle_exception` / `_get_global_error_handler` / `ErrorContext` / `DetailedException` | frozen（`_get_global_error_handler` 为 internal） |
| `crawlo.utils._compat` | `HAS_SUBINTERPRETERS` / `InterpreterPoolExecutor` / `get_executor` / `get_task_info` / `render_template` | internal（Python 版本兼容层，不承诺） |

`crawlo.settings` 模块（frozen，配置加载）：`default_settings`（默认值字典；1.8 起由 `scripts/gen_default_settings.py` 从 `schema` 生成，模块属性不变）/ `schema`（1.8 起，experimental：配置项唯一来源 `SCHEMA` / `ENTRIES` / `Setting` / `Section` / `UNSET` / `default_of`，字段可能随 SET-07 / SET-09 扩充）/ `setting_manager`（`EnvConfigManager`）/ `validation`（1.7.5 起，配置校验：`validate_settings` / `collect_issues` / `settings_validation_mode` / `format_issues` / `SettingIssue` / `INEFFECTIVE_SETTINGS` / `EXTRA_KNOWN_SETTINGS`）/ `coerce`（1.8 起，stable：配置值转换唯一规则 `parse_bool` / `to_int` / `to_float`，布尔接受 1/0、true/false、yes/no、on/off）/ `loader`（1.8 起，stable：项目定位与 settings 模块解析 `find_project_root` / `read_crawlo_cfg` / `settings_module_from_env`；环境变量 `CRAWLO_SETTINGS_MODULE`、`CRAWLO_LEGACY_PROJECT_ROOT_SEARCH`）。

## 17. 设置项（settings keys）

完整清单见 [`settings.md`](settings.md)（由 `crawlo/settings/schema.py` 生成）与 `crawlo/settings/default_settings.py`（盘点基线：**361 个设置键**，即模块内不以下划线开头的大写名）。

本文档不逐一复制，但以下分组的**命名与语义**属于 frozen：

| 分组 | 前缀/示例 | 说明 |
|---|---|---|
| 爬虫与加载 | `SPIDER_MODULES` / `SPIDER_LOADER_WARN_ONLY` | 爬虫发现 |
| 下载器 | `DOWNLOADER` / `DOWNLOAD_TIMEOUT` / `VERIFY_SSL` / `CONNECTION_POOL_*` / `DOWNLOAD_MAXSIZE` / `DOWNLOAD_STATS` | 下载行为 |
| 调度与并发 | `CONCURRENCY` / `DOWNLOAD_DELAY` / `RANDOMNESS` / `RANDOM_RANGE` / `DEPTH_PRIORITY` / `SCHEDULER_MAX_QUEUE_SIZE` 系列 | 调度 |
| 背压 | `BACKPRESSURE_*` / `MEMORY_BACKPRESSURE_*` / `REDIS_BACKPRESSURE_*` | 背压策略 |
| 队列 | `QUEUE_TYPE` / `QUEUE_MAX_RETRIES` / `QUEUE_TIMEOUT` / `QUEUE_SERIALIZATION_FORMAT` / `STREAM_*` / `ENQUEUE_*` | 队列后端 |
| Redis/分布式 | `REDIS_*` / `REDIS_SENTINEL_*` / `REDIS_CLUSTER_*` / `DISTRIBUTED_*` / `CLUSTER_*` / `PROGRESS_REPORT_INTERVAL` | 分布式 |
| 重试 | `MAX_RETRY_TIMES` / `RETRY_*` / `IGNORE_HTTP_CODES` | 重试语义 |
| 浏览器 | `BROWSER_*` / `PLAYWRIGHT_*` / `DRISSIONPAGE_*` / `CAMOUFOX_*` / `CLOAKBROWSER_*` | 动态渲染 |
| 中间件/管道 | `MIDDLEWARES` / `PIPELINES` / `FILTER_CLASS` / `DEFAULT_DEDUP_PIPELINE` / `PROXY_*` / `ALLOWED_DOMAINS` / `DYNAMIC_RENDER_*` / `CLOUDFLARE_BYPASS_*` | 组件装配 |
| 存储 | `MYSQL_*` / `SQLITE_*` / `PG_*` / `CLICKHOUSE_*` / `MONGO_*` / `ELASTICSEARCH_*` / `HBASE_*` / `CSV_*` / `JSON_*` / `DB_*` / `BLOOM_*` | 管道存储 |
| 扩展/监控 | `EXTENSIONS` / `HEALTH_CHECK_*` / `LOG_*` / `STATS_*` / `PROMETHEUS_*` / `LOG_INTERVAL` / `MEMORY_MONITOR_*` / `MYSQL_MONITOR_*` / `REDIS_MONITOR_*` / `EVENTLOOP_LAG_*` | 运维 |
| 通知 | `NOTIFICATION_*` / `DINGTALK_*` / `FEISHU_*` / `WECOM_*` | 通知 |
| 调度器 | `SCHEDULER_*` | 定时任务 |
| 自适应/检查点 | `ADAPTIVE_*` / `CHECKPOINT_*` | 高级能力 |

> 语义变更注记（详见 [DEPRECATION.md](DEPRECATION.md)）：
> - **1.7.4**：`RETRY_PRIORITY`（重试组）修正为作用于用户优先级标度
>   （负数=降低）；legacy 模式下重试内存递归不重新入队，该值暂不被队列消费，
>   完整生效路径计划于 1.8.0 `RETRY_QUEUE_MODE=requeue`。
> - **1.7.4**：新增 `PROXY_API_TTL`（组件装配组，PROXY_* 前缀族）——
>   动态代理 API 结果缓存秒数，默认 0 关闭；>0 启用缓存 + 并发单飞。

## 18. CLI（`crawlo <command>`）

| 命令 | 模块 | 状态 | 说明 |
|---|---|---|---|
| `crawlo startproject` | `crawlo.commands.startproject` | frozen | 创建项目（模板：default / simple / minimal） |
| `crawlo genspider` | `crawlo.commands.genspider` | frozen | 生成爬虫模板 |
| `crawlo run` | `crawlo.commands.run` | frozen | 运行爬虫（`-s/--set KEY=VALUE` 覆盖配置、`-a KEY=VALUE` 爬虫参数、`-L` 日志级别、`--mode standalone|distributed|auto`、--fresh / --clean-checkpoint；1.8 起这些选项真正生效） |
| `crawlo check` | `crawlo.commands.check` | frozen | 校验项目与依赖 |
| `crawlo list` | `crawlo.commands.list` | frozen | 列出爬虫 |
| `crawlo stats` | `crawlo.commands.stats` | frozen | 统计信息 |
| `crawlo shell` | `crawlo.commands.shell` | frozen | 交互式终端 |
| `crawlo schedule` | `crawlo.commands.schedule` | frozen | 定时任务入口 |
| `crawlo dead-letter` | `crawlo.commands.dead_letter` | frozen | 死信管理（list / retry / stats） |
| `crawlo cluster` | `crawlo.commands.cluster` | frozen | 集群管理（state / reset / pause / resume / shutdown） |
| `crawlo release` | `crawlo.commands.release` | deprecated（1.8，2.0 删除） | 发布就绪检查已迁至仓库脚本 `python scripts/release_check.py [--dry-run]`；本命令仅在源码仓库内转调，wheel 安装下提示"仅源码仓库可用" |
| `crawlo help` / `-h` / `--help` / `-v` / `--version` | `crawlo.cli` | frozen | 帮助与版本 |
| `crawlo-mcp` | `crawlo.mcp.server` | frozen | MCP Server（--host / --port / --transport） |

`crawlo.commands` 模块（frozen，命令注册表）：`get_commands()`（插件可读取）。

## 19. 废弃兼容路径（deprecated shims）

以下路径**当前可用且必须保持可用直到移除计划执行**（见 DEPRECATION.md）：

| 旧路径 | 新路径 | 状态 |
|---|---|---|
| `crawlo.crawler_process` | `crawlo.crawler.CrawlerProcess` | deprecated |
| `crawlo.framework` | `crawlo.crawler.CrawloFramework` | deprecated |
| `crawlo.container` | `crawlo.core.application.ApplicationContext` | deprecated |

> 兼容性保证（2026-08-10 起，由 `tests/arch/test_deprecation_shims.py` 守护）：
> 旧路径导入必须 ① 发出 DeprecationWarning；② 返回的对象与新路径**同一对象**> （`isinstance` / `is` 不失效）。

## 20. 覆盖统计（盘点基线 2026-08-10）

```text
顶层 crawlo.* 31 个符号
crawlo.crawler 14 个符号
核心组件（engine/context/processor/scheduler/init/config） ≈ 60 个符号
下载器 12 个符号（含 8 个实现 + 注册 API）
中间件 13 个符号
管道 13 个符号（直接导出）+ 10 个 optional
队列 + 背压 + 任务追踪 23 个符号
过滤 / 统计 / 日志 16 个符号
扩展 + 通知 58 个符号
集群 12 个符号
检查点 1 个符号
MCP 5 个符号 + 6 个工具
工具库 ≈ 90 个符号
设置键 361 个
CLI 12 个命令入口
```

> 覆盖目标：本文档应覆盖 ≥ 95% 公开符号（以各模块 `__all__` 为准）。
> 验收脚本将遍历所有 `crawlo.*` 公共导出并与本文档比对。

## 21. 变更流程（frozen 符号触碰规则）

1. **改名/删除/签名变更**：先写 DEPRECATION.md 计划 → 发版宣布 → 至少 2 个 minor 后移除；
2. **新增符号**：允许，但必须补进本文档并标注状态；
3. **状态变更**（frozen ↔ experimental）：必须在本文件"变更记录"登记；
4. **任何 PR**：若触碰本文档符号，需同步更新 `tests/arch/test_public_api_signatures.py` 或新增守护测试。

## 22. 变更记录

| 日期 | 变更 | 说明 |
|---|---|---|
| 2026-08-10 | 首次盘点 | 初稿：覆盖全部 `__all__` 导出 + CLI + MCP + settings + deprecated shims |
| 2026-08-10 | A2 收尾 | `filterwarnings = error::DeprecationWarning` 全局生效；内部 40+ 处旧路径迁新路径；修复 bot shim 子模块身份分裂；新增 shim 契约测试 |
| 2026-08-10 | A3 完成 | 签名守护扩展到 57 类 / 471 方法；import-path 兼容矩阵（97 路径 + 34 符号 + shim 迁移等价） |
| 2026-08-10 | A4 完成 | `crawlo release --dry-run` 发布检查 + CHANGELOG + CI 门禁 |
