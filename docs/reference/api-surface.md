# Crawlo 公共 API 面（API Surface）

> 本文档是 1.0 稳定化的**唯一权威 API 清单**（Single Source of Truth）。
> 基线日期：2026-08-10。后续 PR 触碰本清单内任何 frozen 符号，
> 必须同步更新本文档，否则 CI 兼容性测试会拦截。
>
> 当前状态：已发布 v1.8.0rc3（Git tag，公开 API 自 1.8.0b1 冻结），即将发布 1.8.0 正式版（首个上 PyPI 的 1.8 版本）。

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

### 3.1.1 新运行时（`crawlo.core.runtime`，1.8.0b1 起为默认引擎）

1.8.0a2 引入、`LEGACY_ENGINE=True` 时才启用；**1.8.0b1 起 `LEGACY_ENGINE` 默认 False，新运行时是默认引擎**。
对外接口（`Engine` 的公开方法、Crawler / CrawlerProcess 用法）不变；设 `LEGACY_ENGINE = True` 回到现有引擎（2.0 删除）。
下表中的 experimental 符号在 1.8 内可能小幅调整（调整前在本文档登记）。

| 符号 | 状态 | 说明 |
|---|---|---|
| `RuntimeEngine` | experimental | 默认引擎（`LEGACY_ENGINE=False`）；继承 `Engine`，公开方法与之相同 |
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

`crawlo.core.application.ApplicationContext` —— 进程级运行状态（frozen）：1.8（BOOT-05）起继承 `crawlo.utils.app_state.AppState`，
由 `RegistryContext`（爬虫注册表、任务注册表）/ `NotificationContext`（通知系统）/ `RuntimeContext`（Redis / MySQL / Mongo 池、MCP 抓取器等）
三个子上下文组成；字段名与构造签名不变，三个子上下文类仍可从 `crawlo.core.application` 导入。

- `register_spider` / `get_spider` / `unregister_spider` / `add_resource` / `remove_resource` / `cleanup`

`crawlo.core.application.Application`（experimental，1.8 BOOT-03）—— 一次运行的上下文：持有 `settings` 与需统一释放的资源。
`CrawlerProcess` 每实例创建并持有一个（`process.app`），未显式传 settings 时使用全局配置的独立副本（`LEGACY_SHARED_SETTINGS=True` 恢复共享）；
同一解释器中的多个 `CrawlerProcess` 配置互不影响（`tests/unit/test_boot03_application.py`）。

- `Application.default(create_if_missing=True)`：进程默认实例，持有默认 `ApplicationContext`；`get_global_context()` / `initialize_framework()` 是它的兼容视图（frozen，行为不变）
- `Application.for_process(settings=None)` / `settings` / `context` / `is_default` / `closed` / `add_resource` / `remove_resource` / `async close()`（默认实例的 `close()` 另外清理默认上下文并关闭 MySQL / Redis / Mongo 共享池）

`get_global_context` / `reset_global_context` / `set_global_context` / `register_context_ready_callback`：frozen。
DI 容器 `default_container` / `Container` / `inject` / `Scope` / `create_context`：**deprecated**（1.8 起访问即 DeprecationWarning，框架内部不再使用，2.0 删除）。

`crawlo.utils.app_state`（experimental，1.8 BOOT-05）—— 子上下文的定义与取用入口，供扩展 / 通知 / 监控 / MCP / Redis 池 / 爬虫注册表等下层模块使用（不再反向依赖 `crawlo.core.application`）：

| 符号 | 状态 | 说明 |
|---|---|---|
| `AppState` / `RegistryContext` / `NotificationContext` / `RuntimeContext` | experimental | 子上下文数据类（`ApplicationContext` 的基类与组成部分） |
| `registry_state()` / `notification_state()` / `runtime_state()` | experimental | 取默认 Application 的对应子状态 |
| `framework_settings()` | experimental | 框架全局配置（`crawlo.project.get_settings()` 经此转发到 `initialize_framework()`） |
| `current_state` / `peek_state` / `bind_state_provider` / `bind_settings_provider` / `merge_pending_spiders` | internal | 由 `crawlo.core.application` 在导入时绑定；用户代码不应调用 |

### 3.3 Processor 处理器

`crawlo.core.processor.Processor` —— 响应处理流水线。

- `open` / `start` / `stop` / `enqueue` / `process_once` / `idle_async` / `close` / `get_stats`

### 3.4 调度

`crawlo.core.scheduling.Scheduler`（`crawlo.core.scheduling.task_scheduler`）：

- `queue_type` / `create_instance` / `open` / `next_request` / `next_request_blocking` / `enqueue_request` / `async_idle` / `async_size` / `close` / `next_request_with_ack` / `ack_request` / `nack_request`

`crawlo.core.scheduling.TaskManager`（experimental）—— 引擎内部的**在途请求任务登记表**，不是定时任务调度器（定时任务见 `crawlo schedule` / `CRON_*`；1.7 及以前本文档误写为"定时任务调度器"）。

- `create_task(coro, timeout=None, *, acquire=True)` / `create_task_nowait(coro, timeout=None)`：创建并登记请求任务；`current_task` 为在途任务集合，另有任务统计。
- 新运行时（默认，`LEGACY_ENGINE=False`）：派发器以 `acquire=False` 调用，TaskManager **只做在途登记与统计**（关闭时等待在途任务、集群 drain 判断在途数），不限流；并发只由 `crawlo.core.runtime.limiter.Limiter` 控制（`CONCURRENCY` / `CONCURRENCY_PER_DOMAIN` 严格生效）。
- 现有引擎（`LEGACY_ENGINE=True`）：仍以 `acquire=True` 经内部动态信号量（`DynamicSemaphore`，按任务耗时把并发调到 1/3–3 倍 `CONCURRENCY`）限流；该行为随 `LEGACY_ENGINE` 在 2.0 删除。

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
| `SpiderStatsTracker` / `SpiderDiscoveryState` | frozen（`SpiderStatsTracker` 1.8 起 deprecated，见 DEPRECATION.md） |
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
| `crawlo.http.adaptive_service`：`AdaptiveSelectorService` / `current_adaptive_service` / `resolve_sqlite_path` | internal（1.8 HTTP-06） | 自适应选择器的每 crawler 服务（存储、匹配器、配置），经 ContextVar 绑定；此前为 `Response` 的类属性（进程级全局） |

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
- `MiddlewarePriority` / `MiddlewarePriorityGroup` / `BUILTIN_MIDDLEWARE_PRIORITIES` / `get_default_middleware_priority`（frozen，定义在 `crawlo.middleware.priority`，经 `crawlo.utils` 亦可导入；`crawlo.middleware` 包本身不导出）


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
- `crawlo.queue.exceptions`（frozen）：`QueueFullError` / `QueueFullTimeout` / `QueueEmptyError` / `QueueClosedError`；1.8 新增 `QueueBackendUnavailable`（UTILA-B19）：后端暂时不可用（连接断开等）时出队抛出，与"队列为空"（返回 None）区分；`RedisStreamQueue.get()` / `get_blocking()` / `get_with_receipt()` 抛出，分布式 worker 退避重试且不计入空闲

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
| `MemoryMonitorExtension` / `MySQLMonitorExtension` / `RedisMonitorExtension` | frozen（`RedisMonitorExtension` 1.8 起 deprecated，见 DEPRECATION.md：从未生效） | 监控扩展 |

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

告警出口（`crawlo.utils.alerting`，experimental，1.8 EXT-08）：框架内置告警（Worker 心跳丢失、队列积压、事件循环延迟）只依赖此协议，不直接导入通知系统。

| 符号 | 状态 | 说明 |
|---|---|---|
| `AlertSink` | experimental | 告警出口协议：`async send(title, content, *, channel)` |
| `send_alert(title, content, settings=None)`（async） | experimental | 经当前出口向各告警渠道发送，返回成功提交的渠道数（出口不可用时为 0，从不抛错） |
| `register_alert_sink(sink)` / `get_alert_sink()` | experimental | 替换 / 查询告警出口（用户可接入自己的告警系统）；未注册时首次查询自动加载通知系统的实现 |
| `alert_channels(settings)` / `DEFAULT_ALERT_CHANNELS` | experimental | 告警渠道，由配置 `NOTIFICATION_ALERT_CHANNELS` 决定（默认 `['dingtalk']`） |

渠道（`crawlo.extensions.notifications.channels`）：

| 符号 | 状态 |
|---|---|
| `NotificationChannel`（抽象基类） | frozen |
| `DingTalkChannel` / `FeishuChannel` / `WeComChannel` / `EmailChannel` / `SmsChannel` | frozen（`SmsChannel.send()` 1.8 起 deprecated，见 DEPRECATION.md：短信从未实现） |
| `get_dingtalk_channel` / `get_feishu_channel` / `get_wecom_channel` / `get_email_channel` / `get_sms_channel` / `ALL_CHANNELS` | frozen（`get_sms_channel` 1.8 起 deprecated，见 DEPRECATION.md） |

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
| `crawlo.cluster.rate_limiter.DistributedTokenSource` | experimental（1.8 CLU-07） | 把 `DistributedRateLimiter` 接入新运行时 Limiter 的令牌来源（`DISTRIBUTED_RATE_LIMIT_ENABLED=True` 时由框架创建） |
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
| `crawlo.utils.db` | `MySQLHelper` / `get_mysql_helper` / `check_exists` / `SQLBuilder` / `MySQLConnectionPoolManager` / `get_mysql_pool` / `close_all_mysql_pools` / `is_pool_active` / `get_mysql_pool_stats` / `SQLDialect` / `MySQLDialect` / `PostgreSQLDialect` / `SQLiteDialect` / `ClickHouseDialect` / `BasePoolManager` / `MySQLExistsChecker` | frozen（MySQL 相关 optional；`get_mysql_helper` / `check_exists` 1.7.x 起 deprecated，`BasePoolManager`（定义子类时）1.8 起 deprecated，见 DEPRECATION.md） |
| `crawlo.utils.db.pipeline_utils` | `MySQLErrorClassifier`（1.8；旧名 `ErrorClassifier` 为别名，不告警） | experimental |
| `crawlo.commands.registry` | `default_job_registry()`（1.8，取代已弃用的 `get_job_registry()`） | experimental |
| `crawlo.utils.redis` | `RedisConfig` / `generate_redis_url` / `parse_redis_url` / `create_redis_config` / `redis_url_to_config` / `config_to_redis_url` / `RedisConnectionPool` / `get_redis_pool` / `close_all_pools` / `CrawloRedisManager` / `get_isolated_redis_pool` / `get_redis_manager` / `RedisKeyManager` / `RedisKeyValidator` / `validate_redis_key_naming` / `validate_multiple_redis_keys` / `get_redis_key_info` / `print_validation_report` / `create_redis_key_manager` / `get_redis_key_manager_from_settings` | frozen（`create_redis_config` / `redis_url_to_config` / `RedisConfig.get_instance`、`CrawloRedisManager` / `get_isolated_redis_pool` / `get_redis_manager` / `RedisConnectionPool.connection_context`、`RedisKeyValidator` / `validate_redis_key_naming` / `validate_multiple_redis_keys` / `print_validation_report` 1.8 起 deprecated，见 DEPRECATION.md） |
| `crawlo.utils.concurrency` | `AsyncRLock` / `AsyncLock` / `AsyncSemaphore` / `AsyncEvent` / `AsyncCondition` / `apply_windows_patches` / `run_with_cleanup` / `ProcessSignalHandler` / `SpiderDiscoveryUtils` / `SettingsUtils` | frozen（`AsyncLock` / `AsyncSemaphore` / `AsyncEvent` / `AsyncCondition` 1.8 起 deprecated，见 DEPRECATION.md，改用 `asyncio.*`） |
| `crawlo.utils.adaptive_selector` | `ElementFingerprint` / `SimilarityMatcher` / `FingerprintStorage` / `SqliteStorage` / `RedisStorage` | frozen |
| `crawlo.utils.encoding` | `EncodingDetector` / `detect_encoding` / `decode_body` | frozen |
| `crawlo.utils.request` | `set_request` / `request_to_dict` / `request_from_dict` / `FingerprintGenerator` / `parse_cookies` / `regex_search` / `regex_findall` / `regex_findone` / `get_header_value` | frozen |
| `crawlo.utils.errors` | `ErrorHandler` / `handle_exception` / `_get_global_error_handler` / `ErrorContext` / `DetailedException` | frozen（`_get_global_error_handler` 为 internal；`ErrorHandler` / `_get_global_error_handler`（包级访问）/ `handle_exception` 1.8 起 deprecated，见 DEPRECATION.md） |
| `crawlo.utils._compat` | `HAS_SUBINTERPRETERS` / `InterpreterPoolExecutor` / `get_executor` / `get_task_info` / `render_template` | internal（Python 版本兼容层，不承诺） |

`crawlo.settings` 模块（frozen，配置加载）：`default_settings`（默认值字典；1.8 起由 `scripts/gen_default_settings.py` 从 `schema` 生成，模块属性不变）/ `schema`（1.8 起，experimental：配置项唯一来源 `SCHEMA` / `ENTRIES` / `Setting` / `Section` / `UNSET` / `default_of`，字段可能随 SET-07 / SET-09 扩充）/ `setting_manager`（`EnvConfigManager`）/ `validation`（1.7.5 起，配置校验：`validate_settings` / `collect_issues` / `settings_validation_mode` / `format_issues` / `SettingIssue` / `INEFFECTIVE_SETTINGS` / `EXTRA_KNOWN_SETTINGS`）/ `coerce`（1.8 起，stable：配置值转换唯一规则 `parse_bool` / `to_int` / `to_float`，布尔接受 1/0、true/false、yes/no、on/off）/ `loader`（1.8 起，stable：项目定位与 settings 模块解析 `find_project_root` / `read_crawlo_cfg` / `settings_module_from_env`；环境变量 `CRAWLO_SETTINGS_MODULE`、`CRAWLO_LEGACY_PROJECT_ROOT_SEARCH`）。

## 17. 设置项（settings keys）

完整清单见 [`settings.md`](settings.md)（由 `crawlo/settings/schema.py` 生成）与 `crawlo/settings/default_settings.py`。

**有效设置键：322 个**（1.8.1）。计算方式：`crawlo.settings.schema.SCHEMA` 中不以下划线开头的键共 467 个，
减去已弃用或不生效的 78 个（不生效 28 个、其余已弃用 50 个），再减去只登记名字、没有默认值的 67 个（框架会读取，
但不生成到 `default_settings.py`，如 `MYSQL_TABLE`、`PIPELINE_USE_BATCH`）：467 − 78 − 67 = 322，
等于 `default_settings.py` 中不以下划线开头的大写模块属性数。可用下式复核：

```python
from crawlo.settings import default_settings as d
len([k for k in dir(d) if k.isupper() and not k.startswith('_')])  # 322
```

1.7 盘点基线为 361 个（`default_settings.py` 模块属性）；SET-09 把弃用与不生效的键移出生成文件（385 → 321），之后 b1 新增
`LEGACY_SHARED_SETTINGS` / `LEGACY_RUN_MODE_OVERRIDES` / `LEGACY_SQL_MISSING_AS_EMPTY` / `MYSQL_UPSERT_ALIAS` /
`NOTIFICATION_ALERT_CHANNELS` 等，并把 `PROGRESS_REPORT_INTERVAL` 标为不生效（b1 时为 323 个）；rc1 又把
`STREAM_CONSUMER_IDLE_TIMEOUT` / `QUEUE_MAX_RETRIES` 标为不生效（323 → 321）；1.8.1 定时任务守护进程开始读取
`SCHEDULER_GRACEFUL_SHUTDOWN_TIMEOUT`（此前标为不生效，CRON-06），321 → 322。`tests/arch/test_settings_schema.py` 守护
"读取的键都已登记"与"登记的有效键都有读取点"（未定义 / 未使用键均为 0）。

本文档不逐一复制，但以下分组的**命名与语义**属于 frozen：

| 分组 | 前缀/示例 | 说明 |
|---|---|---|
| 爬虫与加载 | `SPIDER_MODULES` / `SPIDER_LOADER_WARN_ONLY` | 爬虫发现 |
| 下载器 | `DOWNLOADER` / `DOWNLOAD_TIMEOUT` / `VERIFY_SSL` / `CONNECTION_POOL_*` / `DOWNLOAD_MAXSIZE` / `DOWNLOAD_STATS` | 下载行为 |
| 调度与并发 | `CONCURRENCY` / `DOWNLOAD_DELAY` / `RANDOMNESS` / `RANDOM_RANGE` / `DEPTH_PRIORITY` / `SCHEDULER_MAX_QUEUE_SIZE` 系列 | 调度 |
| 背压 | `SEED_QUEUE_WATERMARK`；`BACKPRESSURE_*` / `MEMORY_BACKPRESSURE_*` / `REDIS_BACKPRESSURE_*`（1.8 弃用，见 DEPRECATION.md） | 背压策略 |
| 队列 | `QUEUE_TYPE` / `QUEUE_TIMEOUT` / `QUEUE_SERIALIZATION_FORMAT` / `STREAM_*` / `ENQUEUE_*` | 队列后端 |
| Redis/分布式 | `REDIS_*` / `REDIS_SENTINEL_*` / `REDIS_CLUSTER_*` / `DISTRIBUTED_*` / `CLUSTER_*` / `QUEUE_SERIALIZATION_COMPAT` | 分布式（`PROGRESS_REPORT_INTERVAL` 1.8.0b1 起标为不生效） |
| 重试 | `MAX_RETRY_TIMES` / `RETRY_*` / `IGNORE_HTTP_CODES` | 重试语义 |
| 浏览器 | `BROWSER_*` / `PLAYWRIGHT_*` / `DRISSIONPAGE_*` / `CAMOUFOX_*` / `CLOAKBROWSER_*` | 动态渲染 |
| 中间件/管道 | `MIDDLEWARES` / `PIPELINES` / `FILTER_CLASS` / `DEFAULT_DEDUP_PIPELINE` / `PROXY_*` / `ALLOWED_DOMAINS` / `DYNAMIC_RENDER_*` / `CLOUDFLARE_BYPASS_*` | 组件装配 |
| 存储 | `MYSQL_*` / `SQLITE_*` / `PG_*` / `CLICKHOUSE_*` / `MONGO_*` / `ELASTICSEARCH_*` / `HBASE_*` / `CSV_*` / `JSON_*` / `DB_*` / `BLOOM_*` | 管道存储 |
| 扩展/监控 | `EXTENSIONS` / `HEALTH_CHECK_*` / `LOG_*` / `STATS_*` / `PROMETHEUS_*` / `LOG_INTERVAL` / `MEMORY_MONITOR_*` / `MYSQL_MONITOR_*` / `REDIS_MONITOR_*` / `EVENTLOOP_LAG_*` | 运维 |
| 通知 | `NOTIFICATION_*`（含 1.8 `NOTIFICATION_ALERT_CHANNELS`） / `DINGTALK_*` / `FEISHU_*` / `WECOM_*` | 通知 |
| 定时任务 | `CRON_*`（1.8 起；旧名 `SCHEDULER_ENABLED` / `SCHEDULER_JOBS` 等为弃用别名） | 定时任务 |
| 自适应/检查点 | `ADAPTIVE_*` / `CHECKPOINT_*` | 高级能力 |
| 旧行为开关 | `LEGACY_*`（14 个，全部计划 2.0 删除或改默认，见 DEPRECATION.md 第 3 节） | 兼容 |

> 语义变更注记（详见 [DEPRECATION.md](DEPRECATION.md)）：
> - **1.7.4**：`RETRY_PRIORITY`（重试组）修正为作用于用户优先级标度
>   （负数=降低）；legacy 模式下重试内存递归不重新入队，该值暂不被队列消费，
>   完整生效路径计划于 1.8.0 `RETRY_QUEUE_MODE=requeue`。
> - **1.7.4**：新增 `PROXY_API_TTL`（组件装配组，PROXY_* 前缀族）——
>   动态代理 API 结果缓存秒数，默认 0 关闭；>0 启用缓存 + 并发单飞。

## 18. CLI（`crawlo <command>`）

命令注册表 `crawlo.commands.get_commands()` 共 13 个命令（1.8.0rc1）；除弃用桩 `release` 外都列在 `crawlo --help` 的"可用命令"表中
（`tests/unit/test_cli_help_listing.py` 守护本节与帮助输出都覆盖全部注册命令）。各命令完整参数以 `crawlo <command> -h` 为准，下表与其一致。

| 命令 | 模块 | 状态 | 用法与选项 |
|---|---|---|---|
| `crawlo startproject` | `crawlo.commands.startproject` | frozen | `startproject [name] [template] [--modules M1,M2]`；模板 default / simple / minimal / distributed / high-performance / gentle（后 4 个为配置 profile） |
| `crawlo genspider` | `crawlo.commands.genspider` | frozen | `genspider [name] [domain]` |
| `crawlo run` | `crawlo.commands.run` | frozen | `run <spider>\|all\|schedule [--json] [--no-stats] [-L/--log-level LEVEL] [--concurrency NUM] [-s/--set KEY=VALUE ...] [-a KEY=VALUE ...] [--mode standalone\|distributed\|auto] [--fresh] [--no-resume] [--clean-checkpoint]`；1.8 起 `-s` / `-a` / `-L` / `--mode` 真正生效；`--config` 接受但提示已忽略；1.8.0rc1 起关闭原因为 `error` 时退出码 1，`--json` 含 `success` / `reason` / `stats`（`run all` 含 `results`）；1.8.1 起关闭原因为 `shutdown` 时 `success` 为 false（退出码仍 0），关闭时检查点保存失败以 1 退出并输出 `checkpoint_saved`，见 [CLI 参考](cli-reference.md#crawlo-run) |
| `crawlo check` | `crawlo.commands.check` | frozen | `check [spider] [-f/--fix] [--ci] [--json] [--watch]` |
| `crawlo list` | `crawlo.commands.list` | frozen | `list [--json]` |
| `crawlo stats` | `crawlo.commands.stats` | frozen | `stats [spider] [-a/--all]` |
| `crawlo shell` | `crawlo.commands.shell` | frozen | `shell [url] [--curl CMD]` |
| `crawlo schedule` | `crawlo.commands.schedule` | frozen | 定时任务守护进程（需 `CRON_ENABLED = True`；等价于 `crawlo run schedule`） |
| `crawlo dead-letter` | `crawlo.commands.dead_letter` | frozen | `dead-letter list\|retry\|replay\|stats [project] [spider] [--redis-url URL]`（`list --limit N`、`retry --count N`、`replay --max-per-round N --interval S --rounds N`）；省略 project / spider 时取 `default`（1.8 弃用，2.0 起必填） |
| `crawlo cluster` | `crawlo.commands.cluster` | frozen | `cluster state\|reset\|pause\|resume\|shutdown [project] [spider] [--redis-url URL]`（`shutdown --no-cleanup`：不删除 leader 锁） |
| `crawlo migrate-queue` | `crawlo.commands.migrate_queue` | frozen（1.7.4） | `migrate-queue [project] [spider] [--dry-run] [--format msgpack\|json] [--redis-url URL]`：把旧版 pickle 队列数据迁移为新格式 |
| `crawlo release` | `crawlo.commands.release` | deprecated（1.8，2.0 删除） | `release [--dry-run]`：发布就绪检查已迁至仓库脚本 `python scripts/release_check.py [--dry-run]`；本命令仅在源码仓库内转调，wheel 安装下提示"仅源码仓库可用"；不在 `--help` 中列出 |
| `crawlo help` / `-h` / `--help` / `-v` / `--version` | `crawlo.cli` / `crawlo.commands.help` | frozen | 帮助与版本；`crawlo help <command>` 等价于 `crawlo <command> -h` |
| `crawlo-mcp` | `crawlo.mcp.server` | frozen | MCP Server（`--transport stdio\|sse\|streamable-http`，默认 stdio；`--host`（默认 127.0.0.1）/ `--port`（默认 8000）） |

未知选项 1.8 打印警告后忽略（此前静默忽略或误当位置参数），2.0 改为报错。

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

## 20. 覆盖统计（1.8.0rc1 之后的 develop，2026-12-16）

按 `tests/arch/test_api_surface_coverage.py` 的口径（各包 `__init__` 的 `__all__`，缺省取非下划线名；
弃用 shim 包与 internal 模块除外）统计，**461 个公开符号全部在本文档记录（100%）**：

```text
crawlo（顶层）                30      crawlo.items          5
crawlo.crawler               14      crawlo.logging        6
crawlo.core                  48      crawlo.mcp            5 + 6 个 MCP 工具
crawlo.spider                14      crawlo.middleware    15
crawlo.http                   3      crawlo.pipelines     30
crawlo.downloader            11      crawlo.queue         23
crawlo.filters                4      crawlo.stats          6
crawlo.extensions           123      crawlo.cluster       11
crawlo.checkpoint             1      crawlo.settings       4
crawlo.commands               1      crawlo.utils        107
有效设置键 321 个（§17）       CLI 13 个注册命令 + crawlo-mcp（§18）
```

子模块中的公开符号（如 `crawlo.utils.alerting`、`crawlo.utils.app_state`、`crawlo.core.runtime.*`）不在上述口径内，按需在对应章节登记。
1.7 盘点基线（2026-08-10）：顶层 31、核心 ≈ 60、工具库 ≈ 90、设置键 361、CLI 12。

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
| 2026-12-13 | 1.8.0b1 收尾（API 冻结） | §3.1.1 新运行时改为"b1 起默认引擎"；§3.2 补 `Application` 与 BOOT-05 子上下文（`crawlo.utils.app_state`）；§3.4 重写 `TaskManager` 在新运行时下的角色（只做在途登记，限流归 Limiter）；新增 `QueueBackendUnavailable`、告警出口 `AlertSink` / `send_alert` / `register_alert_sink`、`DistributedTokenSource`、`AdaptiveSelectorService`、`MySQLErrorClassifier`、`default_job_registry`；§17 有效设置键 361 → 323（给出计算方式）；§18 按 `crawlo <command> -h` 重写并补 `migrate-queue`；§20 覆盖统计按当前口径重算 |
| 2026-12-16 | rc1 后文档核对 | §17 有效设置键 323 → 321（rc1 把 `STREAM_CONSUMER_IDLE_TIMEOUT` / `QUEUE_MAX_RETRIES` 标为不生效）；§6.1 注明 `MiddlewarePriority` 等定义在 `crawlo.middleware.priority`；§18 补 `run` 退出码与 `--json` 字段、`dead-letter replay --rounds`、`cluster shutdown --no-cleanup`、`crawlo-mcp` 取值；§20 按当前口径重算（461，`crawlo.utils` 107）。符号状态无变化 |
