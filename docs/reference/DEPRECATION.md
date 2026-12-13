# Crawlo Deprecation 周期记录

> **弃用政策（2026-11-28 起生效，适用于公开符号与配置项）**
>
> 1. **先弃用**：旧接口继续可用，调用时发出 `DeprecationWarning`（`stacklevel` 指向用户代码），
>    并在本文档登记替代方案与计划移除版本。弃用的配置项照常生效，设置时给出警告。
> 2. **只在主版本移除**：次版本（1.x.0）与补丁版本（1.x.y）**永不**移除公开符号或配置项；
>    移除只发生在下一个主版本（2.0、3.0……），且距宣布弃用至少隔一个次版本发布。
> 3. **测试中无未预期的 DeprecationWarning**（`pyproject.toml` 全局 `error::DeprecationWarning`）。
>
> 例外：安全问题可以在次版本或补丁版本中改变默认行为（如 1.7.4 起 Redis 队列不再读取 pickle），
> 但必须提供迁移路径，并在 CHANGELOG 与发布说明中单列。
>
> 此前文档中"宣布后满 2 个 minor 版本即可移除"的规则同时作废；下表"计划移除版本"已按新规则调整。
>
> 当前版本：**1.7.4**。权威符号清单见 [api-surface.md](api-surface.md)。

## 进行中的 deprecation（移除日期未到）

| 旧路径/符号 | 新路径/符号 | 宣布版本 | 计划移除版本 | 现状 |
|---|---|---|---|---|
| `crawlo.crawler_process` | `crawlo.crawler.CrawlerProcess` | 1.7.x | ≥ 2.0 | sys.modules 重定向 |
| `crawlo.framework` | `crawlo.crawler.CrawloFramework` | 1.7.x | ≥ 2.0 | sys.modules 重定向 |
| `crawlo.container` | `crawlo.core.application.ApplicationContext` | 1.7.x | ≥ 2.0 | sys.modules 重定向 |
| `crawlo.project.load_class` | `crawlo.utils.misc.load_object` | 1.8.0 | 2.0 | 调用时 DeprecationWarning |
| `crawlo.core.factories` / `component_registry` / `component_utils` / `component_base` / `interfaces` | 无需替代（Crawler 直接构造组件） | 1.8.0 | 2.0 | 从框架外导入时 DeprecationWarning |
| `Response.xpath()` / `css()` 的 `timeout` 参数 | 删除该参数（查询直接执行，已不再有超时） | 1.8.0 | 2.0 | 传入非默认值时 DeprecationWarning，参数被忽略 |
| `crawlo.utils.batch.*` 与 `crawlo.utils` 顶层 batch 四个符号 | `asyncio.gather` + `asyncio.Semaphore`；Redis 批量用 redis-py `pipeline()` | 1.8.0 | 2.0 | 使用时 DeprecationWarning |
| `crawlo release` 命令 | `python scripts/release_check.py [--dry-run]`（源码仓库） | 1.8.0 | 2.0 | 源码仓库内转调并提示，wheel 安装下退出 1 |
| `crawlo.commands.registry.get_job_registry()` | `default_job_registry()` | 1.8.0 | 2.0 | 调用时 DeprecationWarning |
| `crawlo.utils.errors.handle_exception` | 直接 try/except + logger | 1.8.0 | 2.0 | 使用时 DeprecationWarning |
| `crawlo.utils.db.pipeline_utils.ErrorClassifier` | `MySQLErrorClassifier`（旧名为别名，不告警） | 1.8.0 | — | 改名避免与 `crawlo.core.errors.ErrorClassifier` 混淆 |
| `crawlo.utils.redis_cli` | `crawlo.commands._redis_url`（CLI 内部使用） | 1.8.0 | 2.0 | 导入时 DeprecationWarning |
| `crawlo.utils.decorators` | 无（框架内未使用） | 1.8.0 | 2.0 | 导入时 DeprecationWarning |
| `crawlo.utils._compat` | 无（内部模块） | 1.8.0 | 2.0 | 导入时 DeprecationWarning |
| `crawlo.stats.interfaces.IStatsCollector` | `crawlo.stats.backends.StatsBackend` | 1.8.0 | 2.0 | 访问时 DeprecationWarning |
| `Subscriber(max_concurrency=...)` | 删除该参数（从未生效） | 1.8.0 | 2.0 | 构造时 DeprecationWarning |
| `crawlo.project.merge_settings` | 无需调用（CrawlerProcess 自动合并 `Spider.custom_settings`） | 1.8.0 | 2.0 | 调用时 DeprecationWarning |
| `crawlo.queue.interfaces.IQueue` / `BackpressureableQueueMixin` / `IRequestQueue` | QueueManager / `crawlo.queue.register_queue_backend` 的后端约定；背压用 `BackpressureController` | 1.8.0 | 2.0 | 访问时 DeprecationWarning（返回原类，isinstance 不受影响） |
| `crawlo.queue.queue_types.QueuePriority` | `crawlo.http.request.RequestPriority` | 1.8.0 | 2.0 | 访问时 DeprecationWarning |
| `crawlo.queue.backends.memory.MemoryQueue` / `DomainAwareQueue` | QueueManager（单机为 `SpiderPriorityQueue`） | 1.8.0 | 2.0 | 访问时 DeprecationWarning |
| `crawlo.queue.queue_helper`（`QueueHelper` / `QueuePresets` / `apply_queue_config`） | 直接配置 `QUEUE_TYPE` / `REDIS_URL` / `SCHEDULER_MAX_QUEUE_SIZE` | 1.8.0 | 2.0 | 访问时 DeprecationWarning |
| `crawlo.queue.backpressure.BackpressureMetricsCollector` / `QueueMetrics` / `IntelligentBackpressureCalculator` / `BackpressureMonitor` | `BackpressureController` + `QueueSizeStrategy` / `AdaptiveStrategy` | 1.8.0 | 2.0 | 包级访问时 DeprecationWarning |
| `crawlo.filters.interfaces.IFilter` | 继承 `crawlo.filters.BaseFilter` | 1.8.0 | 2.0 | 访问时 DeprecationWarning |
| `BACKPRESSURE_STRATEGY` / `ENABLE_CONTROLLED_REQUEST_GENERATION` / `REQUEST_GENERATION_BATCH_SIZE` / `REQUEST_GENERATION_INTERVAL` | `SEED_QUEUE_WATERMARK`（种子单一水位） | 1.8.0 | 2.0 | 现有引擎照常生效；新运行时（`LEGACY_ENGINE=False`）下不生效，设置了非默认值时 DeprecationWarning；SET-09 起不再生成到 `default_settings.py`，设置时 SettingManager 告警 |
| `crawlo.extensions.monitor.monitor_manager.MonitorManager` / `get_monitor_manager()` | 无需替代：监控扩展每个 crawler 一个实例（`crawlo.extensions.base.PeriodicExtension`） | 1.8.0 | 2.0 | `get_monitor_manager()` 调用时 DeprecationWarning；框架不再使用 |
| `ResourceManagedPipeline._on_spider_closed()` | 无需调用：`PipelineManager.close()` 统一关闭（内部调用 `_close_pipeline()`） | 1.8.0 | 2.0 | 调用时 DeprecationWarning，行为不变 |
| `HYBRID_DYNAMIC_URL_PATTERNS` / `HYBRID_PROTOCOL_URL_PATTERNS` / `HYBRID_DYNAMIC_DOMAINS` / `HYBRID_PROTOCOL_DOMAINS` | `DYNAMIC_RENDER_URL_PATTERNS` / `DYNAMIC_RENDER_STATIC_PATTERNS` / `DYNAMIC_RENDER_DOMAINS` / `DYNAMIC_RENDER_STATIC_DOMAINS` | 1.8.0 | 2.0 | 作为别名合并生效，设置时 DeprecationWarning |
| 配置项改名（SET-09）：`INTERVAL` | `LOG_INTERVAL` | 1.8.0 | 2.0 | 旧名为别名：值转交给新名，设置时 DeprecationWarning |
| 配置项改名（SET-09）：`SCHEDULER_ENABLED` / `SCHEDULER_JOBS` / `SCHEDULER_CHECK_INTERVAL` / `SCHEDULER_MAX_CONCURRENT` / `SCHEDULER_JOB_TIMEOUT` / `SCHEDULER_RESOURCE_MONITOR_ENABLED` / `SCHEDULER_RESOURCE_CHECK_INTERVAL` / `SCHEDULER_RESOURCE_LEAK_THRESHOLD` | `CRON_ENABLED` / `CRON_JOBS` / `CRON_CHECK_INTERVAL` / `CRON_MAX_CONCURRENT` / `CRON_JOB_TIMEOUT` / `CRON_RESOURCE_MONITOR_ENABLED` / `CRON_RESOURCE_CHECK_INTERVAL` / `CRON_RESOURCE_LEAK_THRESHOLD` | 1.8.0 | 2.0 | 同上（定时任务与请求调度器的 `SCHEDULER_*` 区分） |
| 配置项改名（SET-09）：`MEMORY_SCHEDULER_MAX_QUEUE_SIZE` / `REDIS_SCHEDULER_MAX_QUEUE_SIZE` | `SCHEDULER_MAX_QUEUE_SIZE` | 1.8.0 | 2.0 | 同上；Redis 队列默认上限由 100000 变为 50000 |
| 配置项改名（SET-09）：`DB_DEDUP_TABLE` / `REDIS_USERNAME` | `MYSQL_DEDUP_TABLE` / `REDIS_USER` | 1.8.0 | 2.0 | 同上 |
| `DB_HOST` / `DB_PORT` / `DB_USER` / `DB_PASSWORD` / `DB_NAME`（SET-09） | `MYSQL_HOST` / `MYSQL_PORT` / `MYSQL_USER` / `MYSQL_PASSWORD` / `MYSQL_DB` | 1.8.0 | 2.0 | MySQLDedupPipeline 默认复用 `MYSQL_*`；显式设置的 `DB_*` 仍优先使用，设置时 DeprecationWarning |
| `MEMORY_MONITOR_ENABLED` / `MYSQL_MONITOR_ENABLED` / `REDIS_MONITOR_ENABLED` / `HEALTH_CHECK_ENABLED` / `EVENTLOOP_LAG_PROBE_ENABLED`（SET-09） | `EXTENSIONS`（列入即启用） | 1.8.0 | 2.0 | 显式设置时仍生效：True 把扩展加入、False 从列表移除；设置时 DeprecationWarning |
| `LOG_RETENTION_DAYS`（SET-09） | `LOG_FILE_BACKUP_COUNT` | 1.8.0 | 2.0 | 只在显式设置时于关闭时按天清理日志（默认不再清理）；设置时 DeprecationWarning |
| `BACKPRESSURE_ENABLED` / `BACKPRESSURE_CHECK_INTERVAL` / `BACKPRESSURE_RATIO` / `BACKPRESSURE_DELAY_BASE` / `BACKPRESSURE_DELAY_MAX` / `BACKPRESSURE_WARNING_THRESHOLD` / `BACKPRESSURE_CRITICAL_THRESHOLD` 及 `MEMORY_BACKPRESSURE_*` / `REDIS_BACKPRESSURE_*`（SET-09） | `SCHEDULER_MAX_QUEUE_SIZE` + `SEED_QUEUE_WATERMARK` | 1.8.0 | 2.0 | 只在现有引擎或 `LEGACY_QUEUE_BACKPRESSURE=True` 时读取（未设置时取原默认值）；设置时 DeprecationWarning |
| `VERSION` 配置项（SET-09） | `crawlo.__version__` | 1.8.0 | 2.0 | 不再生成到 `default_settings.py`；`settings.get('VERSION')` 仍返回版本号 |
| 无效配置（SET-09）：`CLICKHOUSE_UPSERT_MODE` / `CLOUDFLARE_BYPASS_DOWNLOADER` / `CAMOUFOX_SOLVE_CLOUDFLARE` / `DYNAMIC_RENDER_CACHE_ENABLED` | `CLOUDFLARE_BYPASS_DOWNLOADER` → `CLOUDFLARE_BYPASS_DOWNLOADER_CHAIN`；其余无替代 | 1.8.0 | 2.0 | 读取后从未使用，现标为无效配置（设置时配置校验提示"不生效"）；与原有 22 个无效配置一起不再生成到 `default_settings.py` |
| `RETRY_PRIORITY` 配置语义（对内部值加法） | 1.7.4 起作用于**用户优先级标度**；1.8.0 引入 `RETRY_QUEUE_MODE=requeue` 后该值被队列真实消费 | 1.7.4 | —（语义修正非移除） | 已修符号 + 注释如实声明"重试默认内存递归不重新入队"，见 `docs/reference/DEPRECATION.md` 本行与 `crawlo/middleware/retry.py` |

> **2026-08-24 RETRY_PRIORITY 说明**：历史实现对已取反的内部优先级做加法，
> 默认 -100 实际把 NORMAL 重试升级为等效 HIGH（方向与注释相反）——1.7.4
> 复查发现，1.7.4 修正为作用于用户标度（负数=降低）。因重试请求当前由
> MiddlewareManager 内存递归重新下载、不重新入队，该配置在 legacy 模式下
> 不产生队列效果；其完整生效路径（真正重新排队）计划于 **1.8.0**
> `RETRY_QUEUE_MODE=requeue` 提供。此为语义修正 + 能力补全，不涉及符号移除，
> 故无"计划移除版本"。

### 2026-08-10 修复：bot shim 子模块身份一致性

> **2026-08-10 后续**：`crawlo.bot` 已在 1.7.4 提前移除（项目决策），本节历史留档。

当时发现并修复旧路径子模块导入产生重复类对象的问题：

- **问题**：`from crawlo.bot.utils.deduplicator import MessageDeduplicator` 与
 `from crawlo.extensions.notifications.utils.deduplicator import MessageDeduplicator`
 不是同一个类（`isinstance` 静默失效）。
- **根因**：父包 `sys.modules` alias 后，子模块导入走父包 `__path__` 路径查找，
 重新执行源文件产生第二份类对象。
- **修复**：`crawlo/bot/__init__.py` 保持真实包身份，walk 新包全部子模块并
 预注册到旧路径 `sys.modules`；子包/符号经 `__getattr__` 转发。
- **守护**：`tests/arch/test_deprecation_shims.py::test_bot_submodule_identity`。

## 历史移除记录

| 符号 | 移除版本 | 替代方案 | 备注 |
|---|---|---|---|
| `crawlo.utils.batch.batch_processor` | **1.8.0** | `crawlo.utils.batch` | 弃用转发副本，非公开、无引用 |
| `crawlo/crawler.py` 扁平模块 | **1.8.0（提前）** | `crawlo.crawler` 子包（导入写法不变） | 文件被同名包遮蔽、从未能被导入，删除无可观察变化 |
| `crawlo.bot`（含 channels/core/monitoring/templates/utils 子包） | **1.7.4（提前）**| `crawlo.extensions.notifications.*` | 项目决策：不再等待 v2.0，直接移除。属刻意 breaking change，所有旧路径导入将抛 ModuleNotFoundError |

## 评审待办（1.0 前）

以下符号在 api-surface.md 中标注 `experimental` 或 `internal`，1.0 前需逐项决定：转 frozen / 转 internal / 走 deprecation：

- `crawlo.core.component_base` / `component_registry` / `factories` / `interfaces`（组件基类层）
- `crawlo.core.scheduling.TaskManager`（定时任务，v0.x 演进中）
- `crawlo.utils._compat.*`（Python 版本兼容层）
- `crawlo.downloader.stealth_scripts.*`（内部脚本资源）

## 强制规则（P0-A2 验收）

- [x] `pyproject.toml` 增加 `filterwarnings = ["error::DeprecationWarning"]`（全量生效）；
- [x] 上述"进行中"条目全部有测试守护（`tests/arch/test_deprecation_shims.py`：警告 + 对象身份）；
- [x] 框架内部 40+ 处旧路径引用迁移到新路径（container→core.application、crawler_process→crawler）；
- [x] 全量测试（2491 passed）在全局 DeprecationWarning=error 下通过；
- [x] 顺带修复：redis-py 5.x `close()`→`aclose()` 废弃迁移（stream/priority/filter/pool/cluster/pipeline 共 6 处）；
- [ ] 本文件不允许出现"过期条目"（移除版本已过但仍未移除）。
