# Crawlo 弃用记录（Deprecation）

> **弃用政策（2026-11-28 起生效，适用于公开符号与配置项）**
>
> 1. **先弃用**：旧接口继续可用，调用时发出 `DeprecationWarning`（`stacklevel` 指向用户代码），
>    并在本文档登记替代方案与计划删除版本。弃用的配置项照常生效，设置时给出警告。
> 2. **只在主版本删除**：次版本（1.x.0）与补丁版本（1.x.y）**永不**删除公开符号或配置项；
>    删除只发生在下一个主版本（2.0、3.0……），且距宣布弃用至少隔一个次版本发布。
> 3. **测试中无未预期的 DeprecationWarning**（`pyproject.toml` 全局 `error::DeprecationWarning`）。
>
> 例外：安全问题可以在次版本或补丁版本中改变默认行为（如 1.7.4 起 Redis 队列不再读取 pickle），
> 但必须提供迁移路径，并在 CHANGELOG 与发布说明中单列。
>
> 当前版本：已发布 **v1.8.0rc3**（Git tag），即将发布 **1.8.0** 正式版（公开 API 自 1.8.0b1 冻结）。权威符号清单见 [api-surface.md](api-surface.md)；
> 升级步骤与 `LEGACY_*` 开关的完整说明见[迁移指南](../migration/1.7-to-1.8.md)。

**守护**：`tests/arch/test_deprecation_registry.py` 扫描 `crawlo/` 中每个 `warnings.warn(..., DeprecationWarning)`
所在的源文件，要求其在本文档登记；本文档"守护测试"列引用的测试文件必须存在；schema 中每个
`LEGACY_*` 开关必须列在第 3 节。新增弃用时同时更新本文档与该测试的 `REGISTERED` 表。

下表"弃用版本"为首次发出警告的版本；"计划删除"均为主版本。

## 1. 弃用中的符号与路径（按模块）

### 1.1 顶层、启动与注册

| 弃用项 | 弃用版本 | 替代 | 计划删除 | 现状 / 守护测试 |
|---|---|---|---|---|
| `crawlo.crawler_process` | 1.7.x | `crawlo.crawler.CrawlerProcess` | 2.0 | `sys.modules` 重定向，导入时警告，返回同一对象；`tests/arch/test_deprecation_shims.py` |
| `crawlo.framework` | 1.7.x | `crawlo.crawler.CrawloFramework` | 2.0 | 同上；`tests/arch/test_deprecation_shims.py` |
| `crawlo.container` | 1.7.x | `crawlo.core.application`（`Application` / `get_global_context()`） | 2.0 | 同上；`tests/arch/test_deprecation_shims.py` |
| `crawlo.core.application` 的 DI 容器：`default_container` / `Container` / `inject` / `Scope` / `create_context` | 1.8.0 | `Application.default()`（`.settings` / `.context`）或 `get_global_context()` | 2.0 | 访问时警告；框架内部不再使用（BOOT-03）。访问 `default_container` 时仍把默认上下文同步进去；`tests/unit/test_boot03_application.py`、`tests/arch/test_boot03_no_di_container.py` |
| `crawlo.core.factories` / `component_registry` / `component_utils` / `component_base` / `interfaces` | 1.8.0 | 无需替代（Crawler 直接构造组件） | 2.0 | 从框架外导入时警告；`tests/arch/test_boot04_component_registry_deprecated.py` |
| `crawlo.project.load_class` | 1.8.0 | `crawlo.utils.misc.load_object` | 2.0 | 调用时警告；`tests/unit/test_boot10_relocations.py` |
| `crawlo.project.merge_settings` | 1.8.0 | 无需调用（CrawlerProcess 自动合并 `Spider.custom_settings`） | 2.0 | 调用时警告；`tests/unit/test_boot10_relocations.py` |
| `crawlo.commands.registry.get_job_registry()` | 1.8.0 | `default_job_registry()` | 2.0 | 调用时警告；`tests/unit/test_phase8_step83_registry_group_migration.py` |
| `crawlo.core.resource_scope`（`ResourceScope` / `WeakBound` / `ObjectCounter` / `shared_resource_scope` / `get_scheduler_resource_scope` 等） | 1.8.0 | 连接池由 `Application.close()` 统一释放；周期检查用 `crawlo.extensions.base.PeriodicExtension`；资源登记用 crawler 持有的 `ResourceManager` | 2.0 | 访问任一公开名时警告，返回同一对象；实现移到私有 `crawlo.core._resource_scope`（框架内部使用，不告警）；`tests/unit/test_b1_deprecation_backfill.py` |
| `RegistryContext.job_registry` 字段 | 1.8.0 | `crawlo.commands.registry.default_job_registry()` | 2.0 | 读取、或写入非 None 值时警告（框架不再读写该字段；构造签名、`repr` / `==` 不受影响）；`tests/unit/test_b1_deprecation_backfill.py` |
| `crawlo dead-letter <action>` 省略 `<project> <spider>` | 1.8.0 | 写明 `<project> <spider>` | 2.0 起必填 | 仍按 `default` 处理，stderr 打印提示（命令行提示，不是 Python 警告）；`tests/unit/test_b1_deprecation_backfill.py` |
| `crawlo release` 命令 | 1.8.0 | `python scripts/release_check.py [--dry-run]`（源码仓库） | 2.0 | 命令行弃用桩：源码仓库内转调并提示，wheel 安装下退出 1（打印提示，不是 Python 警告）；`tests/unit/test_cli07_release_stub.py` |

改了位置但旧路径继续可用、**不告警**（不计划删除）：`crawlo.project.common_call` → `crawlo.utils.aio.common_call`；
`crawlo.core.singleton` → `crawlo.utils.singleton`；`crawlo.utils.parsing.CurlParser` → `crawlo.http.curl.CurlParser`。

### 1.2 引擎、集群与事件

| 弃用项 | 弃用版本 | 替代 | 计划删除 | 现状 / 守护测试 |
|---|---|---|---|---|
| `crawlo.cluster.ClusterMixin`（及 seed / lifecycle / leader / messaging 子 Mixin 的方法） | 1.8.0 | `engine._cluster_node`（`crawlo.core.cluster_node.ClusterNode`） | 2.0 | 仍可导入；方法委托 `self._cluster_node` 并警告；Engine 不再继承（CLU-03）；`tests/unit/test_coordinator_phase5_coverage.py`、`tests/unit/test_cluster_node.py` |
| Engine 上的 1.x 集群下划线名：`_init_cluster` / `_shutdown_cluster` / `_check_control_state` / `_handle_distributed_idle` / `_cluster_state` / `_seed_lock_key` / `_idle_since` / `_distributed` 等（完整映射见 `crawlo.cluster.coordinator.LEGACY_METHODS` / `LEGACY_ATTRS`） | 1.8.0 | `ClusterNode` 的 `start()` / `stop()` / `on_idle()` / `state` 等 | 2.0 | `Engine.__getattr__` 转发到 ClusterNode 并警告；只读（赋值不再影响集群行为）；`tests/unit/test_cluster_node.py` |
| `crawlo.core.engine_distributed.DistributedCoordinator` / `ENGINE_DISTRIBUTED_CLASS` / `Engine(distributed=...)` | 1.8.0 | `ClusterNode` | 2.0 | 构造 `DistributedCoordinator` 时警告；注入的协调器若实现了旧方法，ClusterNode 仍优先调用；`tests/unit/test_engine_composition.py` |
| `crawlo.core.engine.RequestGenerationMixin` / `RequestDispatcher` / `DistributedCoordinator` / `EngineBackpressureAdapter` / `GenerationStats` / `safe_queue_size` / `has_pending_enqueues`（从 `crawlo.core.engine` 访问） | 1.8.0 | 无需替代：均为现有引擎（`LEGACY_ENGINE=True`）的内部组件，新运行时对应 `crawlo.core.runtime`（`seeds` / `dispatch`）与 `ClusterNode` | 2.0（随 `LEGACY_ENGINE`） | 经 `crawlo.core.engine` 模块 `__getattr__` 访问时警告，返回同一对象，不再列入 `__all__`；现有引擎从各自子模块（`engine_generation` / `engine_dispatch` / `engine_helpers` / `engine_distributed`）导入，不告警；`tests/unit/test_b1_deprecation_backfill.py` |
| `Engine(dispatcher=...)` / `Engine(distributed=...)` 参数 | 1.8.0 | 派发器用 `ENGINE_DISPATCHER_CLASS` 或 `dispatcher_cls=`；分布式协调由 `ClusterNode` 承担 | 2.0（签名变更） | 传入非 None 时警告，参数**照常生效**（方案原写"忽略"，b1 核对改为行为不变）；`tests/unit/test_b1_deprecation_backfill.py`、`tests/unit/test_engine_composition.py` |
| `Subscriber(max_concurrency=...)` | 1.8.0 | 删除该参数（从未生效） | 2.0 | 构造时警告；`tests/unit/test_core03_event_overhead.py` |

### 1.3 HTTP、爬虫、中间件与下载器

| 弃用项 | 弃用版本 | 替代 | 计划删除 | 现状 / 守护测试 |
|---|---|---|---|---|
| `Response.xpath()` / `css()` 的 `timeout` 参数 | 1.8.0 | 删除该参数（查询直接执行，不再有超时） | 2.0 | 传入非默认值时警告，参数被忽略；`tests/unit/test_network_p3_fixes.py` |
| `Spider.create_instance()` / `Spider.apply_pending_settings()` | 1.8.0 | 直接构造 `Spider()`；`custom_settings` 由 CrawlerProcess 自动合并 | 2.0 | 调用时警告，行为不变（框架不调用）；`tests/unit/test_b1_deprecation_backfill.py` |
| `crawlo.spider.SpiderStatsTracker` | 1.8.0 | `crawler.stats`（StatsCollector） | 2.0 | 构造时警告（框架从不使用）；`tests/unit/test_b1_deprecation_backfill.py` |
| `crawlo.middleware.interfaces`（`IMiddleware`） | 1.8.0 | 继承 `crawlo.middleware.BaseMiddleware` | 2.0 | 导入时警告（方案原写 1.8 删除；按弃用政策改为警告 shim，与 `crawlo.utils.decorators` 一致）；`tests/unit/test_b1_deprecation_backfill.py` |
| 用户下载器子类覆盖 `DownloaderBase.idle()` | 1.8.0 | 不覆盖：基类按整个 `fetch()`（含中间件阶段）统计在途请求 | 2.0 起忽略子类实现 | 定义子类时警告（框架内置下载器除外）；1.8 仍使用子类实现；`tests/unit/test_dl11_downloader_lifecycle.py` |

### 1.4 队列与去重

| 弃用项 | 弃用版本 | 替代 | 计划删除 | 现状 / 守护测试 |
|---|---|---|---|---|
| `crawlo.queue.interfaces.IQueue` / `BackpressureableQueueMixin` / `IRequestQueue` | 1.8.0 | QueueManager / `crawlo.queue.register_queue_backend` 的后端约定（`crawlo.queue.protocol.QueueBackend`）；背压用 `BackpressureController` | 2.0 | 访问时警告，返回原类（isinstance 不受影响）；`tests/unit/test_que12_deprecations.py` |
| `crawlo.queue.queue_types.QueuePriority` | 1.8.0 | `crawlo.http.request.RequestPriority` | 2.0 | 访问时警告；`tests/unit/test_que12_deprecations.py` |
| `crawlo.queue.backends.memory.MemoryQueue` / `DomainAwareQueue` | 1.8.0 | QueueManager（单机为 `SpiderPriorityQueue`） | 2.0 | 访问时警告；`tests/unit/test_que12_deprecations.py` |
| `crawlo.queue.queue_helper`（`QueueHelper` / `QueuePresets` / `apply_queue_config`） | 1.8.0 | 直接配置 `QUEUE_TYPE` / `REDIS_URL` / `SCHEDULER_MAX_QUEUE_SIZE` | 2.0 | 访问时警告；`tests/unit/test_que12_deprecations.py` |
| `crawlo.queue.backpressure.BackpressureMetricsCollector` / `QueueMetrics` / `IntelligentBackpressureCalculator` / `BackpressureMonitor` | 1.8.0 | `BackpressureController` + `QueueSizeStrategy` / `AdaptiveStrategy` | 2.0 | 包级访问时警告（框架内从未生效）；`tests/unit/test_que12_deprecations.py` |
| `crawlo.filters.interfaces.IFilter` | 1.8.0 | 继承 `crawlo.filters.BaseFilter` | 2.0 | 访问时警告；`tests/unit/test_que12_deprecations.py` |
| `MemoryFilter.requested()` / `MemoryFilter.add_fingerprint()` / `MemoryFileFilter.add_fingerprint()`（同步方法） | 1.7.x | `requested_async()` / `add_fingerprint_async()` | 2.0 | 调用时警告（`BaseFilter` 上的同名方法不警告，见方案 5.3）；`tests/unit/test_b1_deprecation_gaps.py` |

### 1.5 管道、统计与扩展

| 弃用项 | 弃用版本 | 替代 | 计划删除 | 现状 / 守护测试 |
|---|---|---|---|---|
| `ResourceManagedPipeline._on_spider_closed()` | 1.8.0 | 无需调用：`PipelineManager.close()` 统一关闭 | 2.0 | 调用时警告，行为不变；`tests/unit/test_pipe03_pipeline_lifecycle.py` |
| `crawlo.pipelines.interfaces.IPipeline` | 1.8.0 | 继承 `crawlo.pipelines.BasePipeline`（`from_crawler` / `process_item(item, spider)`） | 2.0 | 访问时警告，返回原 Protocol；不再列入 `__all__`；`tests/unit/test_b1_deprecation_backfill.py` |
| `BasePipeline.create_instance()` | 1.8.0 | `from_crawler(crawler)`（PipelineManager 只调用它） | 2.0 | 调用时警告，仍转调 `from_crawler`；`tests/unit/test_b1_deprecation_backfill.py` |
| `ResourceManagedPipeline.process_item_batched()` | 1.8.0 | 继承 `GenericSQLPipeline` / `GenericDocumentPipeline`（内置缓冲与刷新），或在 `process_item` 中自行缓冲 | 2.0 | 调用时警告，行为不变；`tests/unit/test_b1_deprecation_backfill.py`、`tests/integration/test_pipeline_singleton.py` |
| `crawlo.pipelines.manager.get_dedup_pipeline_classes` | 1.8.0 | `get_all_dedup_pipeline_classes()` | 2.0 | 访问时警告，返回同一函数；`tests/unit/test_b1_deprecation_backfill.py` |
| `crawlo.stats.interfaces.IStatsCollector` | 1.8.0 | `crawlo.stats.backends.StatsBackend` | 2.0 | 访问时警告；`tests/unit/test_stat04_finalize.py` |
| `crawlo.extensions.monitor.monitor_manager.MonitorManager` / `get_monitor_manager()` | 1.8.0 | 无需替代：监控扩展每个 crawler 一个实例（`crawlo.extensions.base.PeriodicExtension`） | 2.0 | `get_monitor_manager()` 调用时警告；框架不再使用；`tests/integration/test_application_context_migration.py` |
| `RedisMonitorExtension` | 1.8.0 | 无（它读取的 `redis/connections_used` / `redis/pool_size` 统计键框架从不写入，监控从未生效）；从 `EXTENSIONS` 移除 | 2.0 | 构造时警告（列入 `EXTENSIONS` 或设 `REDIS_MONITOR_ENABLED=True` 时）；`tests/unit/test_b1_deprecation_backfill.py` |
| `crawlo.extensions.monitor.performance_monitor.PerformanceMonitor` | 1.8.0 | `MemoryMonitorExtension`（列入 `EXTENSIONS` 即启用） | 2.0 | 构造时警告（`monitor_performance()` / `get_current_metrics()` 首次调用时经它告警）；`tests/unit/test_b1_deprecation_backfill.py` |
| `SmsChannel`（发送）/ `get_sms_channel()` | 1.8.0 | `dingtalk` / `feishu` / `wecom` / `email` 渠道 | 2.0 | 从未集成短信服务商、发送总是失败：`send()` 与 `get_sms_channel()` 调用时警告；通知器注册与配置加载走内部 `_sms_channel()`，不告警；`tests/unit/test_b1_deprecation_backfill.py` |

### 1.6 工具库

| 弃用项 | 弃用版本 | 替代 | 计划删除 | 现状 / 守护测试 |
|---|---|---|---|---|
| `crawlo.utils.batch.*` 与 `crawlo.utils` 顶层 `BatchProcessor` / `RedisBatchProcessor` / `batch_process` / `process_in_batches` | 1.8.0 | `asyncio.gather` + `asyncio.Semaphore`；Redis 批量用 redis-py `pipeline()` | 2.0 | 使用时警告（`import crawlo.utils` 本身不警告）；`tests/unit/test_util05_batch_deprecation.py` |
| `crawlo.utils.errors.ErrorHandler` / `crawlo.utils.errors._get_global_error_handler`（包级访问） | 1.8.0 | 直接 try/except + logger，错误类型见 `crawlo.errors` | 2.0 | 从 `crawlo.utils.errors` 访问时警告，返回同一对象；框架内部从实现子模块 `crawlo.utils.errors.error_handler` 导入，不告警；`tests/unit/test_b1_deprecation_backfill.py` |
| `crawlo.utils.errors.handle_exception` | 1.8.0 | 直接 try/except + logger | 2.0 | 调用时警告；`tests/unit/test_b1_deprecation_gaps.py` |
| `crawlo.utils.db.get_mysql_helper()` | 1.7.x | `MySQLHelper.get_instance(settings)` | 2.0 | 调用时警告；`tests/unit/test_mysql_helper_settings_closure.py` |
| `crawlo.utils.db.check_exists()` | 1.7.x | `MySQLHelper` 实例的 `exists()` | 2.0 | 调用时警告；`tests/unit/test_b1_deprecation_gaps.py` |
| `crawlo.utils.request.request.request_fingerprint()` | 1.7.x | `FingerprintGenerator.request_fingerprint()` | 2.0 | 调用时警告；`tests/unit/test_b1_deprecation_gaps.py` |
| `crawlo.utils.concurrency.AsyncLock` / `AsyncSemaphore` / `AsyncEvent` / `AsyncCondition` | 1.8.0 | `asyncio.Lock` / `asyncio.Semaphore` / `asyncio.Event` / `asyncio.Condition` | 2.0 | 构造时警告（`AsyncRLock` / `PerLoopLock` 不受影响）；`tests/unit/test_b1_deprecation_backfill.py`、`tests/integration/test_async_lock.py` |
| `crawlo.utils.redis.CrawloRedisManager` / `get_isolated_redis_pool()` / `get_redis_manager()`、`RedisConnectionPool.connection_context()` | 1.8.0 | `get_redis_pool(url)`（独立连接池传 `shared=False`，用完 `await pool.close()`）；`await pool.get_connection()` | 2.0 | 构造 / 调用时警告，行为不变；`tests/unit/test_b1_deprecation_backfill.py` |
| `crawlo.utils.redis.RedisKeyValidator` / `validate_redis_key_naming()` / `validate_multiple_redis_keys()` / `print_validation_report()` | 1.8.0 | `ClusterKeys` / `RedisKeyManager` 生成键（生成即合规） | 2.0 | 构造 / 调用时警告；`RedisKeyManager` 内部校验与 `get_redis_key_info()` 不告警；`tests/unit/test_b1_deprecation_backfill.py` |
| `RedisConfig.get_instance()` / `create_redis_config()` / `redis_url_to_config()` | 1.8.0 | `RedisConfig(...)` / `RedisConfig.from_url(url)` | 2.0 | 调用时警告；仍返回进程级缓存实例（方案原写"不再缓存"，b1 核对改为行为不变）；`tests/unit/test_b1_deprecation_backfill.py` |
| `crawlo.utils.redis.stream_utils` | 1.8.0 | 无公开替代（Redis Stream 队列后端内部工具；队列操作经 QueueManager） | 2.0 | 实现移到私有 `crawlo.utils.redis._stream`；从旧模块访问任一名字时警告，返回同一对象；`tests/unit/test_b1_deprecation_backfill.py` |
| `crawlo.utils.db.BasePoolManager` | 1.8.0 | 无（框架内没有子类；内置 MySQL / Mongo 连接池管理器各自实现） | 2.0 | 定义子类时警告；`tests/unit/test_b1_deprecation_backfill.py` |
| `crawlo.utils.db.database_connection_pool` | 1.8.0 | `crawlo.utils.db` 的 `close_all_mysql_pools` / `get_mysql_pool_stats` 与 `mongo_connection_pool` 的 `close_all_mongo_clients` / `get_mongo_pool_stats` | 2.0 | 导入时警告（方案原写 1.8 删除；按弃用政策改为警告 shim）；`tests/unit/test_b1_deprecation_backfill.py` |
| `crawlo.utils.misc.ConfigUtils` | 1.8.0 | `SettingManager.get` / `get_int` / `get_bool` 等 | 2.0 | 访问时警告，返回同一类；框架内部用私有 `_ConfigUtils`；`tests/unit/test_b1_deprecation_backfill.py` |
| `crawlo.utils.misc.walk_modules()` / `crawlo.utils.misc.iter_spider_classes` | 1.8.0 | `pkgutil.walk_packages` + `importlib`；`crawlo.spider.loader.iter_spider_classes` | 2.0 | 调用 / 访问时警告（方案原写 1.8 删除；按弃用政策改为警告）；`tests/unit/test_b1_deprecation_backfill.py`、`tests/unit/test_boot06_plugins.py` |
| `crawlo.utils.func_tools.transform` | 1.8.0 | 无需替代（新运行时用 `crawlo.core.runtime.outputs.iter_outputs`；用户代码直接迭代回调结果） | 2.0 | 调用时警告；现有引擎内部用私有 `_transform`，不告警；`tests/unit/test_b1_deprecation_backfill.py` |
| `crawlo.utils.resource_manager.get_resource_manager()` / `cleanup_all_managers()` | 1.8.0 | crawler 持有的 `ResourceManager`（关闭时 LIFO 释放），或自行构造 `ResourceManager(name)` | 2.0 | 调用时警告，状态仍存于 RuntimeContext；`tests/unit/test_b1_deprecation_backfill.py` |
| `crawlo.utils.redis_cli` | 1.8.0 | `crawlo.commands._redis_url`（CLI 内部使用） | 2.0 | 导入时警告；`tests/unit/test_redis_cli_url.py` |
| `crawlo.utils.decorators` | 1.8.0 | 无（框架内未使用） | 2.0 | 导入时警告；`tests/unit/test_redis_cli_url.py` |
| `crawlo.utils._compat` | 1.8.0 | 无（内部模块） | 2.0 | 导入时警告；`tests/unit/test_redis_cli_url.py` |
| `crawlo.utils.db.pipeline_utils.ErrorClassifier` | 1.8.0 | `MySQLErrorClassifier` | 2.0 评估 | 改名避免与 `crawlo.core.errors.ErrorClassifier` 混淆；旧名为别名，**不告警** |

## 2. 弃用与不生效的配置项

配置项的完整状态（有效 / 已弃用 / 不生效）以 [settings.md](settings.md) 为准（由 `crawlo/settings/schema.py` 生成）。
弃用配置设置时由 SettingManager 发 `DeprecationWarning` 并在日志中提示一次（SET-09，`tests/unit/test_set09_settings_namespace.py`）；
不生效配置设置时由配置校验提示"不生效"（`tests/arch/test_settings_schema.py::test_ineffective_keys_have_no_readers`）。

| 配置项 | 弃用版本 | 替代 | 计划删除 | 现状 |
|---|---|---|---|---|
| 改名：`INTERVAL` | 1.8.0 | `LOG_INTERVAL` | 2.0 | 旧名为别名：值转交给新名，设置时警告 |
| 改名：`SCHEDULER_ENABLED` / `SCHEDULER_JOBS` / `SCHEDULER_CHECK_INTERVAL` / `SCHEDULER_MAX_CONCURRENT` / `SCHEDULER_JOB_TIMEOUT` / `SCHEDULER_RESOURCE_MONITOR_ENABLED` / `SCHEDULER_RESOURCE_CHECK_INTERVAL` / `SCHEDULER_RESOURCE_LEAK_THRESHOLD` | 1.8.0 | 对应的 `CRON_*` | 2.0 | 同上（定时任务与请求调度器的 `SCHEDULER_*` 区分） |
| 改名：`MEMORY_SCHEDULER_MAX_QUEUE_SIZE` / `REDIS_SCHEDULER_MAX_QUEUE_SIZE` | 1.8.0 | `SCHEDULER_MAX_QUEUE_SIZE` | 2.0 | 同上；Redis 队列默认上限由 100000 变为 50000 |
| 改名：`DB_DEDUP_TABLE` / `REDIS_USERNAME` | 1.8.0 | `MYSQL_DEDUP_TABLE` / `REDIS_USER` | 2.0 | 同上 |
| `DB_HOST` / `DB_PORT` / `DB_USER` / `DB_PASSWORD` / `DB_NAME` | 1.8.0 | `MYSQL_HOST` / `MYSQL_PORT` / `MYSQL_USER` / `MYSQL_PASSWORD` / `MYSQL_DB` | 2.0 | MySQLDedupPipeline 默认复用 `MYSQL_*`；显式设置的 `DB_*` 仍优先，设置时警告 |
| `MEMORY_MONITOR_ENABLED` / `MYSQL_MONITOR_ENABLED` / `REDIS_MONITOR_ENABLED` / `HEALTH_CHECK_ENABLED` / `EVENTLOOP_LAG_PROBE_ENABLED` | 1.8.0 | `EXTENSIONS`（列入即启用） | 2.0 | 显式设置时仍生效（True 加入扩展、False 移除），设置时警告 |
| `LOG_RETENTION_DAYS` | 1.8.0 | `LOG_FILE_BACKUP_COUNT` | 2.0 | 只在显式设置时于关闭时按天清理日志，设置时警告 |
| `BACKPRESSURE_ENABLED` / `BACKPRESSURE_CHECK_INTERVAL` / `BACKPRESSURE_RATIO` / `BACKPRESSURE_DELAY_BASE` / `BACKPRESSURE_DELAY_MAX` / `BACKPRESSURE_WARNING_THRESHOLD` / `BACKPRESSURE_CRITICAL_THRESHOLD` 及 `MEMORY_BACKPRESSURE_*` / `REDIS_BACKPRESSURE_*` | 1.8.0 | `SCHEDULER_MAX_QUEUE_SIZE` + `SEED_QUEUE_WATERMARK` | 2.0 | 只在现有引擎或 `LEGACY_QUEUE_BACKPRESSURE=True` 时读取；设置时警告 |
| `BACKPRESSURE_STRATEGY` / `ENABLE_CONTROLLED_REQUEST_GENERATION` / `REQUEST_GENERATION_BATCH_SIZE` / `REQUEST_GENERATION_INTERVAL` | 1.8.0 | `SEED_QUEUE_WATERMARK`（种子单一水位） | 2.0 | 现有引擎照常生效；新运行时下不生效，设了非默认值时启动警告（`tests/integration/test_core05_seed_feeder.py`）；设置时 SettingManager 警告 |
| `HYBRID_DYNAMIC_URL_PATTERNS` / `HYBRID_PROTOCOL_URL_PATTERNS` / `HYBRID_DYNAMIC_DOMAINS` / `HYBRID_PROTOCOL_DOMAINS` | 1.8.0 | `DYNAMIC_RENDER_URL_PATTERNS` / `DYNAMIC_RENDER_STATIC_PATTERNS` / `DYNAMIC_RENDER_DOMAINS` / `DYNAMIC_RENDER_STATIC_DOMAINS` | 2.0 | 作为别名合并生效，设置时警告；`tests/unit/test_mw06_route_rules.py` |
| `VERSION` | 1.8.0 | `crawlo.__version__` | 2.0 | 不再生成到 `default_settings.py`；`settings.get('VERSION')` 仍返回版本号 |
| 不生效：`CLICKHOUSE_UPSERT_MODE` / `CLOUDFLARE_BYPASS_DOWNLOADER` / `CAMOUFOX_SOLVE_CLOUDFLARE` / `DYNAMIC_RENDER_CACHE_ENABLED`（1.8.0）、`PROGRESS_REPORT_INTERVAL`（1.8.0b1）、`STREAM_CONSUMER_IDLE_TIMEOUT` / `QUEUE_MAX_RETRIES`（1.8.0rc1），及此前已登记的 22 个（`MYSQL_BATCH_TIMEOUT`、`CLOAKBROWSER_BACKEND`、`DOWNLOAD_RETRY_TIMES` 等，见 settings.md），共 29 个 | — | `CLOUDFLARE_BYPASS_DOWNLOADER` → `CLOUDFLARE_BYPASS_DOWNLOADER_CHAIN`；`STREAM_CONSUMER_IDLE_TIMEOUT` → `DISTRIBUTED_IDLE_XCLAIM_MIN_IDLE`；其余无替代 | 2.0 | 框架从不读取；设置时配置校验提示"不生效"；不生成到 `default_settings.py` |

## 3. `LEGACY_*` 开关（True = 旧行为）

开关本身就是过渡手段：全部计划在 2.0 删除（`LEGACY_RESPONSE_PASSTHROUGH` / `LEGACY_ITEM_FINGERPRINT` 2.0 改默认、3.0 删除）。
每个开关两种取值的行为用例在 `tests/legacy/test_<开关名小写>.py`（`tests/arch/test_switch_matrix.py` 校验）；
旧行为的详细说明见[迁移指南](../migration/1.7-to-1.8.md)"`LEGACY_*` 开关"一节。

| 开关 | 引入版本 | 1.8 默认 | 2.0 计划 | 打开后的旧行为（摘要） |
|---|---|---|---|---|
| `LEGACY_ENGINE` | 1.8.0a2 | False（a2 为 True） | 删除（连同现有引擎） | 运行 1.7 起的现有引擎（多层限流、自适应并发、子请求阻塞入队、队列侧背压） |
| `LEGACY_RESPONSE_PASSTHROUGH` | 1.8.0a2 | **True** | 默认改 False，3.0 删除 | 被 ResponseFilterMiddleware 过滤的非 2xx 响应仍交给 callback |
| `LEGACY_ITEM_FINGERPRINT` | 1.8.0a1 | **True** | 默认改 False，3.0 删除 | 数据项去重指纹受嵌套 dict 键顺序影响 |
| `LEGACY_STATS_PREFIXED_KEYS` | 1.7.5 | False | 删除 | `get_stats()` 返回带 `crawlo:` 前缀的 key |
| `LEGACY_STREAM_TRIM_UNACKED` | 1.8.0a2 | False | 删除 | Redis Stream 主队列按 `STREAM_MAX_LENGTH` 近似裁剪（会丢未确认任务） |
| `LEGACY_REDIS_PRIORITY_MEMBER_HASH` | 1.8.0a2 | False | 删除 | ZSET member 为 `namespace:url:hash(url)`（同 URL 合并） |
| `LEGACY_QUEUE_BACKPRESSURE` | 1.8.0a2 | False | 删除 | 入队路径上的内存 Semaphore 与背压延迟 |
| `LEGACY_QUEUE_PRIORITY_CALCULATOR` | 1.8.0a1 | False | 删除 | 入队时用 PriorityCalculator 改写优先级 |
| `LEGACY_ENCODING_GB18030_VALVE` | 1.8.0a2 | False | 删除 | GB18030 安全阀作用于 chardet 的任何结果 |
| `LEGACY_MEMORY_FILTER_EVICT` | 1.8.0a1 | False | 删除 | MemoryFilter 达容量上限后随机删除指纹 |
| `LEGACY_EVENT_COUNTERS` | 1.8.0a1 | False | 删除 | item / 调度计数经事件由 LogStats、HealthCheck 订阅累加 |
| `LEGACY_SHARED_SETTINGS` | 1.8.0b1 | False | 删除 | 无参 `CrawlerProcess()` 共享同一个全局 SettingManager |
| `LEGACY_RUN_MODE_OVERRIDES` | 1.8.0b1 | False | 删除 | `RUN_MODE` 预设无条件覆盖显式写出的 `QUEUE_TYPE` / `FILTER_CLASS` / `DEFAULT_DEDUP_PIPELINE` |
| `LEGACY_SQL_MISSING_AS_EMPTY` | 1.8.0b1 | False | 删除 | SQLite / ClickHouse 批量写入以首行列为准、缺失列写 `''` |
| `CRAWLO_LEGACY_PROJECT_ROOT_SEARCH`（环境变量） | 1.8.0a1 | 未设置 | 删除 | 先 `os.walk` 遍历当前目录下整棵子树查找 `crawlo.cfg` |

## 4. 语义修正（不涉及删除）

| 项 | 版本 | 说明 |
|---|---|---|
| `RETRY_PRIORITY` | 1.7.4 / 1.8.0 | 历史实现对已取反的内部优先级做加法（默认 -100 实际把重试升级为等效 HIGH）。1.7.4 改为作用于**用户优先级标度**（负数 = 降低）；1.8.0 起 `RETRY_QUEUE_MODE='requeue'` 时被队列真实消费，默认 `'inline'`（内存递归重试、不重新入队）时不产生队列效果；2.0 默认改为 `'requeue'` |

## 5. 方案计划但 1.8.0 不发警告的条目

`docs/roadmap/v1.8.md` 第 5 节的条目经 b1 退出核对（2026-12-13，见路线图 8.5 节"b1 退出核对"第 4 条）
逐行处理：能补的警告已补并登记在第 1 节；以下条目 1.8.0 **不发** DeprecationWarning，照常可用，
仍按 [api-surface.md](api-surface.md) 的状态承诺兼容。

**随 `LEGACY_ENGINE` 在 2.0 删除**（框架内部仍在使用，单独告警会让现有引擎自己触发警告）：

- `crawlo.core.scheduling.task_manager.DynamicSemaphore`：`TaskManager` 内部构造（新运行时 `acquire=False` 时只做在途登记），
  2.0 删除现有引擎时一并删除；新运行时的限流见 `crawlo.core.runtime.limiter.Limiter`。

**推迟到 1.8.x**（替代接口届时才提供，见路线图 8.0 可延后集）：

- 浏览器 meta 键 `playwright_*` / `cloakbrowser_*` / `drissionpage_*` 的 `browser_*` 别名（随 DL-05）；
- `DrissionPageDownloader.new_tab` / `close_tab`（随 DL-07 标签页池）；
- `playwright_pool` / `playwright_context` / `playwright_actions` / `wait_strategies` mixin 兼容层（随 DL-05 `_browser_base`）。

**移到 1.9（随 EXT-06）**：新增符号 `configure_notifications(settings)`；`NotificationContext` 改为只读视图。

**1.8 不弃用（方案修订，2.0 再评估）**：

- `engine.running`：`RunState` 未引入，`running` 仍是普通属性，框架内部读写；
- `ApplicationContext()` 直接构造：迁移指南推荐的隔离写法 `set_global_context(ApplicationContext())` 没有替代
  （`Application` 独立实例的 `context` 指向默认上下文），不告警；
- MCP `RuntimeContext.quick_fetcher` / `mcp_fetcher` / `mcp_fetcher_lock`：MCP 仍以它们为实例存储，"模块内单例"替代未实现；
- `MiddlewareManager.MAX_RETRY_DEPTH`：内部常量（不在 api-surface），[05 B3] 已以 `max(MAX_RETRY_DEPTH, MAX_RETRY_TIMES + 1)` 修复，保留为下限；
- `LogStats`：仍记录 `start_time` / `end_time` / `cost_time(s)` / `reason`，不是空壳；事件计数部分已由 `LEGACY_EVENT_COUNTERS` 处理；
- `CustomLoggerExtension`：仍在默认 `EXTENSIONS`，构造即告警会波及所有用户，从默认列表移除属行为变化；
- `crawlo.utils.misc.safe_get_config` / `safe_get_*` / `get_browser_config*`：框架内 20 余处仍在使用，替代 `get_layered` 未实现（`ConfigUtils` 已弃用，见第 1 节）；
- `ProcessSignalHandler` / `SpiderDiscoveryUtils` / `SettingsUtils`、`crawlo.utils.adaptive_selector.*`：方案本就"原路径转发、不警告"，实现迁移推迟，无用户可见差异。

## 6. 历史删除记录

| 符号 | 删除版本 | 替代方案 | 备注 |
|---|---|---|---|
| `crawlo.utils.batch.batch_processor` | **1.8.0** | `crawlo.utils.batch` | 弃用转发副本，非公开、无引用（`tests/unit/test_util05_batch_deprecation.py`） |
| `crawlo/crawler.py` 扁平模块 | **1.8.0（提前）** | `crawlo.crawler` 子包（导入写法不变） | 文件被同名包遮蔽、从未能被导入，删除无可观察变化 |
| `crawlo.bot`（含 channels/core/monitoring/templates/utils 子包） | **1.7.4（提前）** | `crawlo.extensions.notifications.*` | 项目决策：直接移除。属刻意 breaking change，旧路径导入抛 ModuleNotFoundError |
| `crawlo.scheduling.daemon.executor`、`crawlo.core.scheduler`、`crawlo.core` 的 `async_initialize_framework` / `bootstrap_framework` / `get_bootstrap_manager`、`helpers` / `network` / `db` / `shell` / `backpressure` 顶层兼容包、`core/` 与 `queue/` 下的扁平兼容存根等 | 1.7.x | 见 `tests/arch/test_v2_deletion_checklist.py` 各条 | 1.7 重构期内部兼容层，已物理删除，测试逐条断言不可导入 |

## 7. 规则

- `pyproject.toml` 设 `filterwarnings = ["error::DeprecationWarning"]`：框架内部与测试不得触发未预期的弃用警告；
- 旧路径 shim 必须返回与新路径**同一对象**（`tests/arch/test_deprecation_shims.py`、`tests/arch/test_import_path_compat.py`）；
- 每个发警告的位置都在本文档登记（`tests/arch/test_deprecation_registry.py`）；
- 本文档不允许出现"过期条目"：主版本发布时，"计划删除"为该版本的条目必须已删除并移入第 6 节。
