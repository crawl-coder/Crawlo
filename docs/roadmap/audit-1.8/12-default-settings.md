# default_settings.py 逐项审计

> 日期 2026-11-29，基于 `develop`（1.7.5 待发布）。范围：`crawlo/settings/default_settings.py` 全部 361 个配置项。
> 方法：用脚本解析每个配置项的定义，在 `crawlo/`（不含模板）中查找读取点，包括字面量读取、按前缀拼接的读取（如 `f'{prefix}_BATCH_SIZE'`）和浏览器三级回退读取 `get_browser_config(...)`；
> 比对读取点给出的回退默认值与 `default_settings` 中的值；对读取后赋给变量的情况，再检查该变量是否被使用。
> 用法、结论中的计数均为实测；标"读码"的为人工核对。

## 1. 结论

| 问题类别 | 数量 | 处理 |
|---|---|---|
| **真实缺陷**：默认请求头声明 `br` 但未安装 Brotli，默认下载器（aiohttp）遇到 br 响应每个请求都失败 | 1 | **已在 1.7.5 修复**（见第 2 节） |
| 定义了但框架从不读取 | 24 | 22 个已在 `validation.INEFFECTIVE_SETTINGS`（用户设置时告警）；另 2 个见 3.1 |
| 读取了但读到的值从未被使用 | 3 | 3.2 |
| 读取了但所属组件默认不运行，实际不生效 | 4 | 3.3 |
| 代码中的回退默认值与 `default_settings` 不一致 | 30 | 3.4（其中 9 处有实际影响） |
| 功能重复 / 同一件事多个配置项 | 9 组，约 60 个键 | 第 4 节 |
| 命名与归属不合理 | 7 处 | 第 5 节 |
| 默认值不合理 | 6 处 | 第 6 节 |

总体判断：**361 个配置项中约四分之一（约 90 个）属于无效、重复或应当合并的**。核心问题不是个别键写错，而是同一类配置（背压、Redis 连接、队列序列化、监控开关、路由规则）各自长出了多套键，且默认值在 `default_settings`、组件代码、`core/config` 预设、`queue/config.py` 内置表中各写一份。1.8 的配置 schema（SET-04）应以本文为清单一次性收敛（新增工作项 SET-09）。

## 2. 已修复的缺陷：默认声明 Brotli 压缩

- **现象**：`DEFAULT_REQUEST_HEADERS['Accept-Encoding'] = 'gzip, deflate, br'`，但 Brotli 不是依赖（干净安装与开发环境都没有 `brotli` / `brotlicffi`）。站点在客户端声明 `br` 时返回 Brotli 压缩内容（Cloudflare 等 CDN 的常见行为）。
- **实测**（本地服务按 `Accept-Encoding` 返回 br，干净安装的 1.7.5 构建）：
  - 默认下载器 aiohttp：`ClientResponseError: Can not decode content-encoding: brotli (br). Please install Brotli`——**每个请求失败**。1.7.5 把默认协议下载器从 httpx 换成 aiohttp 后，这个问题会出现在默认配置下。
  - httpx：不报错，但把压缩字节当正文交给回调（1.7.4 及更早的默认行为，静默得到乱码）。
- **修复**：只有安装了 Brotli 解码库时才声明 `br`（`gzip, deflate, br` / `gzip, deflate`）。修复后三种协议下载器均正常；需要 Brotli 时 `pip install Brotli` 即自动启用。附回归测试。

## 3. 无效配置

### 3.1 定义了但从不读取（24 个）

已在 `INEFFECTIVE_SETTINGS`（用户设置时校验器告警）的 22 个：

- 定时调度（9）：`SCHEDULER_TASK_CLEANUP_INTERVAL`、`SCHEDULER_STATS_LOGGING_INTERVAL`、`SCHEDULER_GRACEFUL_SHUTDOWN_TIMEOUT`、`SCHEDULER_ERROR_RETRY_DELAY`、`SCHEDULER_ERROR_LOG_RETENTION_DAYS`、`SCHEDULER_STATS_RETENTION_HOURS`、`SCHEDULER_HEARTBEAT_INTERVAL`、`SCHEDULER_RESOURCE_CLEANUP_ON_STOP`、`SCHEDULER_MAX_RESOURCE_AGE`
- MySQL（5）：`MYSQL_BATCH_TIMEOUT`、`MYSQL_CHECK_TABLE_EXISTS`、`MYSQL_HEALTH_CHECK_INTERVAL`、`MYSQL_POOL_REPAIR_ATTEMPTS`、`MYSQL_POOL_SHARED_MODE`
- 其他（8）：`REDIS_POOL_SHARED_MODE`、`DECODE_RESPONSES`、`CLUSTER_AUTO_DEREGISTER`、`CLUSTER_CLEANUP_ON_SHUTDOWN`、`DISTRIBUTED_LOCK_TIMEOUT`（应为 `CLUSTER_FAILOVER_LOCK_TIMEOUT`）、`DOWNLOAD_RETRY_TIMES`（应为 `MAX_RETRY_TIMES`）、`ADAPTIVE_BACKPRESSURE_ENABLED`、`CLOAKBROWSER_BACKEND`

另外 2 个：

- `VERSION`：从包版本计算，框架内无读取点。它不是用户配置，不应放在配置命名空间里（用户设置它不会改变任何东西）。建议 schema 中标为只读信息项或移除（弃用流程）。
- `SETTINGS_VALIDATION`：脚本误报（读取点在被排除的 `validation.py`），实际有效。

### 3.2 读取了但值从未使用（3 个，读码确认）

| 配置项 | 读取位置 | 情况 |
|---|---|---|
| `CLICKHOUSE_UPSERT_MODE` | `pipelines/sql/clickhouse.py:61` | 存为 `self.upsert_mode` 后没有任何代码使用 |
| `CLOUDFLARE_BYPASS_DOWNLOADER` | `middleware/cloudflare_bypass.py:92` | 存为 `self.default_downloader` 后未使用，实际只看 `CLOUDFLARE_BYPASS_DOWNLOADER_CHAIN` |
| `CAMOUFOX_SOLVE_CLOUDFLARE` | `downloader/camoufox_downloader.py:70` | 存为 `self.solve_cloudflare` 后未使用（审计 04 另记 Camoufox 忽略其 13 个配置中的 10 个） |

### 3.3 组件默认不运行，配置实际不生效（审计 08）

`PROGRESS_REPORT_INTERVAL`（`ProgressAggregator.report` 无调用方）、`DISTRIBUTED_RATE_LIMIT_ENABLED` / `_DEFAULT_RATE` / `_CAPACITY`（`DistributedRateLimiter.acquire` 无调用方；1.8 CLU-07 接入后生效）。

### 3.4 回退默认值不一致（30 处）

`settings.get('KEY', <回退值>)` 中的回退值只在配置缺失时生效。通过 `SettingManager` 加载时默认值总在，所以多数不一致平时不显现；但组件被直接构造（测试、用户代码、`CrawloFramework` 旧路径）或配置以普通 dict 传入时就会生效。有实际影响的 9 处：

| 配置项 | default_settings | 代码回退 | 位置 |
|---|---|---|---|
| `DOWNLOAD_DELAY` | 0.5 | 0.0 / 1.0 | `middleware/download_delay.py:77`、`core/config/validator.py:52` |
| `RANDOMNESS` | True | False | `middleware/download_delay.py:78` |
| `SCHEDULER_MAX_QUEUE_SIZE` | 50000 | 10000 / 0 / 2000 | `core/engine.py:166`、`extensions/log_interval.py:308`、`core/config/validator.py:81` |
| `BACKPRESSURE_RATIO` | 0.75 | 0.9（另有 0.8） | `core/engine.py:169`、`queue/queue_backpressure.py:73` |
| `QUEUE_TYPE` | `'auto'` | `'memory'`（4 处） | `project.py:404`、`cluster/coordinator_lifecycle.py:56`、`spider/spider.py:338` 等 |
| `DISTRIBUTED_WORKER_IDLE_TIMEOUT` | 120 | 300 | `core/engine.py:183` |
| `CLUSTER_FAILOVER_CHECK_INTERVAL` | 15 | 30 | `cluster/coordinator_lifecycle.py:144` |
| `MYSQL_POOL_MIN` / `MYSQL_POOL_MAX` | 2 / 30 | 3 / 10、5 | `pipelines/sql/mysql.py:40-41`、`utils/db/mysql_helper.py:70` |
| `HYBRID_DEFAULT_DYNAMIC_DOWNLOADER` | `'cloakbrowser'` | `'playwright'` | `downloader/hybrid_downloader.py:63`（1.8 第 9 节决策 11） |

其余 21 处（`REDIS_HOST` 的 `'127.0.0.1'` 与 `'localhost'`、`MONGO_URI`、`MYSQL_DB`、`LOG_RETENTION_DAYS`、监控间隔 300 与 60、`FILTER_DEBUG`、`CONNECTION_POOL_LIMIT`、`DOWNLOAD_TIMEOUT` 等）属同类问题。组件配置合并用 `{}` 作回退（`PIPELINES`、`MIDDLEWARES`、`EXTENSIONS`）是有意为之，不计入。

**根因**：默认值没有唯一来源。1.8 的处理已在方案中：SET-04（schema 为唯一来源）+ SET-05（删除代码中的回退字面量）+ TEST-10（架构测试禁止回退值与 schema 不一致）。

## 4. 功能重复

| 组 | 涉及的键 | 问题 | 1.8 建议 |
|---|---|---|---|
| **背压** | 20 个：`BACKPRESSURE_*`（7）、`MEMORY_BACKPRESSURE_*`（5）、`REDIS_BACKPRESSURE_*`（5）、`MEMORY_/REDIS_SCHEDULER_MAX_QUEUE_SIZE`、`ADAPTIVE_BACKPRESSURE_ENABLED` | 每个后端一套比例、延迟、告警阈值，再叠一层通用值和硬编码回退（`queue_backpressure.py:66-93` 中回退值与 `default_settings` 又不同）；`queue/config.py:100-120` 还有一份内置表。审计 03 结论：智能背压三件套在框架内不生效 | 1.8 只保留 `SCHEDULER_MAX_QUEUE_SIZE` 与种子水位比例（3.2、QUE-04），其余 18 个弃用 |
| **Redis 连接** | `REDIS_HOST/PORT/USER/PASSWORD/DB` 与 `REDIS_URL`（被读取 7 处但没有默认值）、`REDIS_SENTINEL_*`、`REDIS_CLUSTER_*` | 两种写法并存，优先级在 `queue/config.py:81` 与 `core/config/factories.py:74` 各自实现 | `REDIS_URL` 为主（schema 中给默认值 `None`），未设置时由分项拼出；优先级只在一处定义 |
| **去重数据库** | `DB_HOST/PORT/USER/PASSWORD/NAME`、`DB_DEDUP_TABLE` | 与 `MYSQL_*` 是同一个 MySQL 的连接信息，却要配两遍；命名过泛（`DB_` 不说明是哪种库、做什么用） | 默认复用 `MYSQL_*`，`DB_*` 作为别名弃用 |
| **队列序列化** | `QUEUE_SERIALIZATION_FORMAT='msgpack'`、`STREAM_SERIALIZATION_FORMAT='json'` | 两个 Redis 后端默认格式不同、键也不同 | 合并为 `QUEUE_SERIALIZATION_FORMAT`（方案 3.9 已定） |
| **动态渲染路由** | `HYBRID_*`（7）与 `DYNAMIC_RENDER_*`（7） | 两套域名 / URL 规则做同一件事，且互相影响 | 合并（MW-06 已定） |
| **重试次数** | `MAX_RETRY_TIMES`、`DOWNLOAD_RETRY_TIMES`、`QUEUE_MAX_RETRIES`、`STREAM_DELIVERY_COUNT_LIMIT`、`CLOUDFLARE_BYPASS_MAX_RETRIES` | 前两个是同一含义（后者无效）；后三个分属不同层但命名看不出层级 | 删 `DOWNLOAD_RETRY_TIMES`；文档说明各层含义 |
| **日志保留** | `LOG_RETENTION_DAYS=7`、`LOG_FILE_BACKUP_COUNT=7` | 两种机制都在删旧日志文件（引擎关闭时按天清理 + 轮转处理器按份数保留） | 只保留 `LOG_FILE_BACKUP_COUNT`；`LOG_RETENTION_DAYS` 弃用 |
| **监控开关** | `MEMORY_MONITOR_ENABLED`、`MYSQL_MONITOR_ENABLED`、`REDIS_MONITOR_ENABLED`、`HEALTH_CHECK_ENABLED`、`EVENTLOOP_LAG_PROBE_ENABLED` 与 `EXTENSIONS` 列表 | 同一扩展要"列入 EXTENSIONS"且"开关为 True"才运行，两处都得改；默认列表列了 8 个扩展，其中 4 个靠开关关掉 | 是否启用只由 `EXTENSIONS` 决定；`*_ENABLED` 弃用。默认列表只列真正默认运行的扩展 |
| **请求生成** | `REQUEST_GENERATION_BATCH_SIZE`、`REQUEST_GENERATION_INTERVAL`、`ENABLE_CONTROLLED_REQUEST_GENERATION`、`BACKPRESSURE_STRATEGY` | 受控生成与普通生成两套机制 | 由种子水位取代，弃用（方案 3.2 已定） |

## 5. 命名与归属

1. **`SCHEDULER_` 前缀指代两个不同的东西**：请求调度器（`SCHEDULER_MAX_QUEUE_SIZE`）与定时任务调度器（`SCHEDULER_ENABLED`、`SCHEDULER_JOBS`、`SCHEDULER_MAX_CONCURRENT` 等 9 个有效键 + 9 个无效键）。用户无法从名字判断。建议定时任务改用 `CRON_` 前缀（旧名为别名）。
2. **`INTERVAL`**：只被 `LogIntervalExtension` 读取，名字过于通用，极易与用户自定义配置冲突。建议 `LOG_INTERVAL`。
3. **`FILTER_DEBUG`**：放在 Redis 小节，实际作用于内存与 Redis 两种去重过滤器；默认 True，每个新指纹都构造一条调试日志字符串（f-string 先求值，即使日志级别是 INFO）。建议默认 False，并归到去重小节。
4. **`CLOAKBROWSER_PROXY`**：放在"浏览器通用配置"小节，却是 CloakBrowser 专属键；而三级回退会读取的 `BROWSER_PROXY` 又在文档守护测试的"幻影键"黑名单里（`tests/arch/test_settings_doc_consistency.py`）。代理在浏览器下载器中的配置方式需要统一说明。
5. **`DEFAULT_DEDUP_PIPELINE` 与 `FILTER_CLASS`**：放在"去重管道"小节，但 `FILTER_CLASS` 是请求去重（调度器），不是管道。
6. **`USER_AGENT` 与 `DEFAULT_REQUEST_HEADERS`**：UA 单独一个键，其余请求头在字典里；curl_cffi 模拟浏览器时 UA 应与 `CURL_BROWSER_TYPE` 一致（固定的 Chrome 136 / Windows UA 与模拟的指纹可能不符）。建议文档说明并在 curl_cffi 模拟时默认不覆盖其自带 UA。
7. **类型与计算**：只有开头 5 个键有类型标注；`PROJECT_NAME`、`RUN_MODE`、`CONCURRENCY`、`MAX_RUNNING_SPIDERS` 在导入时从环境变量计算（`_cfg`），这让"默认值"随进程环境变化，且 `CRAWLO_MODE` 环境变量映射到 `RUN_MODE`、名字不对应。1.8 由 schema 的 `env` 字段在 `SettingManager` 初始化时应用（SET-01 已做导入顺序修复）。

## 6. 默认值

| 配置项 | 现默认 | 问题 | 建议 |
|---|---|---|---|
| `SCHEDULER_JOBS` | 含一个 `enabled: True` 的示例任务（爬虫名 `spider_name`，每 2 分钟） | 开启 `SCHEDULER_ENABLED` 而忘记改这项时，会定时去跑一个不存在的爬虫 | 默认 `[]`，示例放进模板注释（SET-07 已列） |
| `PIPELINES` | 启用 `ConsolePipeline` | 每个 item 以 INFO 级别打印到日志，生产环境会刷屏 | 默认不启用，模板中按需开启 |
| `MIDDLEWARES` 中的 `CloudflareBypassMiddleware` | 默认启用，降级链 `['cloakbrowser']` | CloakBrowser 属 `stealth` 可选依赖，默认安装下不可用；遇到 Cloudflare 挑战时降级必然失败 | 默认不启用，或启动时检测降级链中的下载器是否可用并给出提示 |
| `HYBRID_DEFAULT_DYNAMIC_DOWNLOADER` | `'cloakbrowser'` | 同上；且与代码回退 `'playwright'` 不一致 | 统一为 `'playwright'`（决策 11） |
| `FILTER_DEBUG` | True | 见 5.3 | False |
| `DEFAULT_REQUEST_HEADERS['Accept-Encoding']` | 含 `br` | 见第 2 节 | 已修复 |

## 7. 落到 1.8 的工作

- 现有工作项覆盖：SET-04（schema 唯一来源）、SET-05（删回退字面量）、SET-07（`SCHEDULER_JOBS` 默认值、去重管道注入）、SET-08（补齐无默认值的键）、TEST-10、MW-06（路由键合并）、QUE-04（背压收敛）、3.9（序列化键合并）。
- 新增 **SET-09**（见方案第 4.2 节）：按第 3–6 节收敛配置命名空间——无效键与"读了没用"的键进入弃用、9 组重复配置合并（旧键作为 schema 中的 `replaced_by` 别名）、`SCHEDULER_`/`CRON_` 拆分、`INTERVAL` 改名、监控开关并入 `EXTENSIONS`、默认值调整（`ConsolePipeline`、`CloudflareBypassMiddleware`、`FILTER_DEBUG`）。所有改名都是"新名生效、旧名继续生效并告警"，2.0 删除旧名。
- 目标：1.8.0 的 schema 中有效配置项约 270 个（现 361），每个都有类型、默认值、说明与唯一读取方。
