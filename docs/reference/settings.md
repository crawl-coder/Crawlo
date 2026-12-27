# 配置参考

<!-- 本文件由 scripts/gen_settings_doc.py 根据 crawlo/settings/schema.py 生成，请勿手工编辑 -->

共 467 个配置项：322 个有效配置（即 `crawlo/settings/default_settings.py` 中的模块属性），78 个已弃用或不生效（只保留在 schema 中，计划 2.0 删除），67 个只登记名字（框架会读取，但没有默认值）。

- **类型**：配置校验（`SETTINGS_VALIDATION`）期望的类型；默认值为 `None` 的配置不做类型校验。
  与框架读取方式一致的写法视为合法，例如整数写成 `"8"`、列表写成逗号分隔字符串、布尔写成 `"true"`。
- **约束**：取值范围（1.8 起校验）；不满足时按 `SETTINGS_VALIDATION` 告警或报错。
- **引入版本**：1.7.4 及以前已有的配置不标注。
- 浏览器下载器另外接受 `{PLAYWRIGHT|CAMOUFOX|CLOAKBROWSER|DRISSIONPAGE}_{KEY}` 形式的覆盖（`KEY` 为 `BROWSER_*` 去掉前缀后的部分），未设置时回退到对应的 `BROWSER_*`。

## 1. 框架基础配置

| 配置项 | 默认值 | 类型 | 约束 | 说明 | 引入版本 |
|---|---|---|---|---|---|
| `PROJECT_NAME` | `'crawlo'`（环境变量 `CRAWLO_PROJECT_NAME` 可覆盖） | str |  | 项目名称 |  |
| `VERSION` | `crawlo.__version__` | str |  | **已弃用**（1.8，计划 2.0 删除；无替代）。 框架版本号（只读信息，不是配置；请用 crawlo.__version__） |  |
| `RUN_MODE` | `'standalone'`（环境变量 `CRAWLO_MODE` 可覆盖） | str | `standalone` \| `distributed` \| `auto` | 运行模式：standalone \| distributed \| auto |  |
| `CONCURRENCY` | `8`（环境变量 `CRAWLO_CONCURRENCY` 可覆盖） | int | ≥ 1 | 并发请求数 |  |
| `MAX_RUNNING_SPIDERS` | `3` | int |  | 最多同时运行的爬虫数 |  |

### 爬虫模块

| 配置项 | 默认值 | 类型 | 约束 | 说明 | 引入版本 |
|---|---|---|---|---|---|
| `SPIDER_MODULES` | `[]` | list |  | 爬虫模块列表 |  |
| `SPIDER_LOADER_WARN_ONLY` | `False` | bool |  | 爬虫加载器是否只警告不报错 |  |

### 默认下载器

| 配置项 | 默认值 | 类型 | 约束 | 说明 | 引入版本 |
|---|---|---|---|---|---|
| `DOWNLOADER` | `'crawlo.downloader.HybridDownloader'` | str |  | 默认使用混合下载器 |  |

## 2. 调度器与队列配置

### 下载延迟

| 配置项 | 默认值 | 类型 | 约束 | 说明 | 引入版本 |
|---|---|---|---|---|---|
| `DOWNLOAD_DELAY` | `0.5` | float | ≥ 0 | 请求延迟（秒） |  |
| `RANDOMNESS` | `True` | bool |  | 是否启用随机延迟 |  |
| `RANDOM_RANGE` | `[0.5, 1.5]` | list |  | 随机延迟范围因子 |  |

### 深度优先级

| 配置项 | 默认值 | 类型 | 约束 | 说明 | 引入版本 |
|---|---|---|---|---|---|
| `DEPTH_PRIORITY` | `1` | int |  | 深度优先级调整系数 正数: 深度越深优先级越小 → 深度优先（详情页优先出队） 负数: 深度越深优先级越大 → 广度优先（列表页优先出队） 0:    不按深度调整优先级 |  |

### 2.1 队列大小

| 配置项 | 默认值 | 类型 | 约束 | 说明 | 引入版本 |
|---|---|---|---|---|---|
| `SCHEDULER_MAX_QUEUE_SIZE` | `50000` | int |  | 请求队列最大长度（内存 / Redis 队列共用；种子水位按它计算） |  |
| `MEMORY_SCHEDULER_MAX_QUEUE_SIZE` | — | — |  | **已弃用**（1.8，计划 2.0 删除；旧名，值转交给 `SCHEDULER_MAX_QUEUE_SIZE`）。 旧名：内存队列最大长度 |  |
| `REDIS_SCHEDULER_MAX_QUEUE_SIZE` | — | — |  | **已弃用**（1.8，计划 2.0 删除；旧名，值转交给 `SCHEDULER_MAX_QUEUE_SIZE`）。 旧名：Redis 队列最大长度（此前默认 100000） |  |

### 2.2 背压控制

| 配置项 | 默认值 | 类型 | 约束 | 说明 | 引入版本 |
|---|---|---|---|---|---|
| `BACKPRESSURE_STRATEGY` | `'queue_size'` | str |  | **已弃用**（1.8，计划 2.0 删除；请改用 `SEED_QUEUE_WATERMARK`）。 背压策略：queue_size \| adaptive（实验性）\| composite SET-09：本小节的背压键均已弃用（计划 2.0 删除），容量只由 SCHEDULER_MAX_QUEUE_SIZE 与 SEED_QUEUE_WATERMARK 决定；以下键只在旧引擎（LEGACY_ENGINE=True）或 LEGACY_QUEUE_BACKPRESSURE=True 时读取 |  |
| `BACKPRESSURE_ENABLED` | `True` | bool |  | **已弃用**（1.8，计划 2.0 删除；无替代）。 背压总开关（False = 简化模式，跳过智能计算器与策略延迟） |  |
| `BACKPRESSURE_CHECK_INTERVAL` | `0.1` | float |  | **已弃用**（1.8，计划 2.0 删除；无替代）。 背压检查间隔（秒） |  |
| `ADAPTIVE_BACKPRESSURE_ENABLED` | `False` | bool |  | **不生效**（框架不读取）。 自适应背压（实验性） |  |
| `MEMORY_BACKPRESSURE_RATIO` | `0.5` | float |  | **已弃用**（1.8，计划 2.0 删除；无替代）。 内存队列背压触发阈值 |  |
| `MEMORY_BACKPRESSURE_DELAY_BASE` | `0.5` | float |  | **已弃用**（1.8，计划 2.0 删除；无替代）。 基础延迟（秒） |  |
| `MEMORY_BACKPRESSURE_DELAY_MAX` | `5.0` | float |  | **已弃用**（1.8，计划 2.0 删除；无替代）。 最大延迟（秒） |  |
| `MEMORY_BACKPRESSURE_WARNING_THRESHOLD` | `0.4` | float |  | **已弃用**（1.8，计划 2.0 删除；无替代）。 警告阈值 |  |
| `MEMORY_BACKPRESSURE_CRITICAL_THRESHOLD` | `0.7` | float |  | **已弃用**（1.8，计划 2.0 删除；无替代）。 危险阈值 |  |
| `REDIS_BACKPRESSURE_RATIO` | `0.6` | float |  | **已弃用**（1.8，计划 2.0 删除；无替代）。 Redis 队列背压触发阈值 |  |
| `REDIS_BACKPRESSURE_DELAY_BASE` | `0.5` | float |  | **已弃用**（1.8，计划 2.0 删除；无替代）。 基础延迟（秒） |  |
| `REDIS_BACKPRESSURE_DELAY_MAX` | `5.0` | float |  | **已弃用**（1.8，计划 2.0 删除；无替代）。 最大延迟（秒） |  |
| `REDIS_BACKPRESSURE_WARNING_THRESHOLD` | `0.5` | float |  | **已弃用**（1.8，计划 2.0 删除；无替代）。 警告阈值 |  |
| `REDIS_BACKPRESSURE_CRITICAL_THRESHOLD` | `0.8` | float |  | **已弃用**（1.8，计划 2.0 删除；无替代）。 危险阈值 |  |
| `BACKPRESSURE_RATIO` | `0.75` | float |  | **已弃用**（1.8，计划 2.0 删除；无替代）。 通用背压触发阈值（未设置 MEMORY_/REDIS_ 前缀键时使用） |  |
| `BACKPRESSURE_DELAY_BASE` | `0.2` | float |  | **已弃用**（1.8，计划 2.0 删除；无替代）。 |  |
| `BACKPRESSURE_DELAY_MAX` | `3.0` | float |  | **已弃用**（1.8，计划 2.0 删除；无替代）。 |  |
| `BACKPRESSURE_WARNING_THRESHOLD` | `0.7` | float |  | **已弃用**（1.8，计划 2.0 删除；无替代）。 |  |
| `BACKPRESSURE_CRITICAL_THRESHOLD` | `0.9` | float |  | **已弃用**（1.8，计划 2.0 删除；无替代）。 |  |

### 2.2.1 入队阻塞策略（背压双层合并）

```text
  QueueManager.put 队列满时阻塞等待，超时抛 QueueFullTimeout。
  Scheduler.enqueue_request 按 ENQUEUE_FULL_POLICY 决策：
    - block            : 无限等待直到有空位（受 ENQUEUE_BLOCK_TIMEOUT 上限约束）
    - drop_with_counter: 超时丢弃并递增 scheduler/enqueue_dropped_count（默认，与旧行为一致）
    - raise            : 超时抛 QueueFullTimeout 给上层
```

| 配置项 | 默认值 | 类型 | 约束 | 说明 | 引入版本 |
|---|---|---|---|---|---|
| `ENQUEUE_FULL_POLICY` | `'drop_with_counter'` | str | `block` \| `drop_with_counter` \| `raise` | 入队满策略 |  |
| `ENQUEUE_BLOCK_TIMEOUT` | `None` | — |  | 阻塞等待上限（秒），None=无限（仅 block 策略读取） |  |
| `ENQUEUE_DROP_TIMEOUT` | `50.0` | float |  | drop_with_counter/raise 策略的等待超时（秒，默认 50s 匹配旧行为 100×0.5s） |  |
| `ENQUEUE_BLOCK_STALL_ALERT_SECONDS` | `120` | int |  | block 模式下既无入队也无出队的停滞告警阈值（秒） |  |
| `REQUEST_GENERATION_BATCH_SIZE` | `10` | int |  | **已弃用**（1.8，计划 2.0 删除；请改用 `SEED_QUEUE_WATERMARK`）。 受控请求生成的批处理大小（由种子水位取代） |  |
| `REQUEST_GENERATION_INTERVAL` | `0.01` | float |  | **已弃用**（1.8，计划 2.0 删除；无替代）。 请求生成间隔（秒） |  |
| `ENABLE_CONTROLLED_REQUEST_GENERATION` | `False` | bool |  | **已弃用**（1.8，计划 2.0 删除；无替代）。 是否启用受控请求生成 |  |

### 2.3 队列类型

| 配置项 | 默认值 | 类型 | 约束 | 说明 | 引入版本 |
|---|---|---|---|---|---|
| `QUEUE_TYPE` | `'auto'` | str |  | 队列类型：memory \| redis \| redis_stream \| auto |  |
| `QUEUE_MAX_RETRIES` | `3` | int |  | **不生效**（框架不读取）。 Redis ZSET 队列 fail() 的重新入队次数；框架从不调用 fail()（下载重试由 MAX_RETRY_TIMES、Stream 重新投递由 STREAM_DELIVERY_COUNT_LIMIT 控制），设置无效 |  |
| `QUEUE_TIMEOUT` | `300` | int |  | 队列操作超时时间（秒） |  |
| `QUEUE_SERIALIZATION_FORMAT` | `'msgpack'` | str |  | 序列化格式：msgpack（默认）\| json 安全修复：Redis 队列不再支持 pickle 反序列化，避免共享 Redis 被写入恶意数据时 RCE 可选格式为 msgpack（默认）与 json；显式设置 pickle 会被归一化为 msgpack |  |
| `QUEUE_SERIALIZATION_COMPAT` | `'v2'` | str | `v1` \| `v2`；不区分大小写 | 请求 dict 格式（HTTP-04）：'v2'（默认：二进制 body、errback 可恢复）\| 'v1'（1.7 格式）。 从 1.7 滚动升级分布式集群时先设为 'v1'，全部 worker 升级后再改回 'v2'；读取两种格式都支持 | 1.8.0 |
| `STREAM_MAX_LENGTH` | `100000` | int |  | Stream 最大长度（近似修剪） Stream 配置（仅 QUEUE_TYPE='redis_stream' 时生效） |  |
| `STREAM_CONSUMER_IDLE_TIMEOUT` | `90000` | int |  | **不生效**（框架不读取，请改用 `DISTRIBUTED_IDLE_XCLAIM_MIN_IDLE`）。 ms，原"未 ACK 超时可回收"阈值；框架回收 pending 消息不读取它（空闲回收阈值为 DISTRIBUTED_IDLE_XCLAIM_MIN_IDLE，故障 Worker 的消息由 failover 立即回收） |  |
| `STREAM_DELIVERY_COUNT_LIMIT` | `5` | int |  | 队列层：同一消息被投递（未 ACK 后重新认领）的最大次数，超过进死信；与请求重试 MAX_RETRY_TIMES 无关 |  |
| `STREAM_BLOCK_TIMEOUT` | `5000` | int |  | ms，XREADGROUP 阻塞超时 |  |
| `STREAM_COMPACT` | `True` | bool |  | 精简序列化（仅存储非空字段，节省内存） |  |
| `STREAM_SERIALIZATION_FORMAT` | `'json'` | str |  | Stream 序列化格式（默认 json，使 redis-cli 可读） |  |
| `STREAM_PRIORITY_ENABLED` | `True` | bool |  | 双 Stream 优先级支持（True: 独立高优 Stream, False: 单 Stream FIFO） |  |
| `REDIS_SENTINEL_URLS` | `[]` | list |  | Sentinel 地址列表，如 ["redis://10.0.0.1:26379", "redis://10.0.0.2:26379"] Sentinel 高可用配置 优先级：REDIS_SENTINEL_URLS 非空 → 走 Sentinel 模式，忽略 REDIS_HOST/REDIS_PORT REDIS_SENTINEL_URLS 为空 → 走直连模式，使用 REDIS_HOST/REDIS_PORT |  |
| `REDIS_SENTINEL_SERVICE` | `'mymaster'` | str |  | Sentinel 监控的 Master 名称 |  |
| `REDIS_CLUSTER_ENABLED` | `False` | bool |  | 是否使用 Redis Cluster（Stream 读取走轮询回退） |  |
| `REDIS_CLUSTER_NODES` | `[]` | list |  | Cluster 节点列表，如 ["10.0.0.1:7000", "10.0.0.2:7001"] |  |
| `DISTRIBUTED_WORKER_IDLE_TIMEOUT` | `120` | int |  | 连续空闲 N 秒后退出（0 = 永不退出） 分布式 Worker 配置 |  |
| `DISTRIBUTED_COORDINATED_SHUTDOWN_ENABLED` | `True` | bool |  | 是否启用 Leader 协调退出（在所有 Worker 空闲时自动广播 shutdown） |  |
| `CLUSTER_CLEANUP_ON_SHUTDOWN` | `True` | bool |  | **不生效**（框架不读取）。 任务完成后是否清理 Redis 运行数据（control:state、leader、无 pending 的 stream；dedup、registry 保留） |  |
| `CLUSTER_CONTROL_POLL_INTERVAL` | `5.0` | float | ≥ 0 | 分布式主循环查询 control:state 的兜底间隔（秒）：crawlo cluster pause / resume / shutdown 同时写 control:state 并发布 Pub/Sub，在线 Worker 即时生效；本轮询只兜底漏收消息的 Worker（如 Pub/Sub 断连）。0 = 每轮主循环都查询（1.7 行为） | 1.8.0 |
| `CLUSTER_AUTO_CLEAR_SHUTDOWN_ON_START` | `True` | bool |  | 启动时若检测到 control:state = shutdown 且 registry 为空（集群已停止），自动重置为 running，避免上次异常退出导致 Worker 启动即退出 |  |
| `DISTRIBUTED_IDLE_XCLAIM_SCAN_INTERVAL` | `15` | int |  | 累计 idle 多少秒后触发一次扫描（秒） 分布式 idle 主动 XCLAIM 扫描配置（双层回收的主动层） 被动层：FailoverManager 心跳检测崩溃 Worker → 批量回收（30s+ 延迟） 主动层：idle Worker 累计 idle 时间达到阈值后扫描 stale pending → 重新入队 |  |
| `DISTRIBUTED_IDLE_XCLAIM_MIN_IDLE` | `120` | int |  | pending 消息 idle 超过多少秒视为 stale（秒） |  |
| `DISTRIBUTED_IDLE_XCLAIM_BATCH` | `200` | int |  | 每次扫描每个 Stream 最多回收的消息数 |  |
| `CLUSTER_HEARTBEAT_INTERVAL` | `15` | int |  | 心跳间隔（秒） 集群配置 |  |
| `CLUSTER_WORKER_TIMEOUT` | `90` | int |  | Worker 超时（秒） |  |
| `CLUSTER_AUTO_DEREGISTER` | `True` | bool |  | **不生效**（框架不读取）。 崩溃后自动注销 |  |
| `CLUSTER_FAILOVER_CHECK_INTERVAL` | `15` | int |  | 故障检测间隔（秒），更短间隔使死 Worker 更快被发现 |  |
| `CLUSTER_FAILOVER_LOCK_TIMEOUT` | `30` | int |  | 故障检测锁超时（秒） |  |
| `CLUSTER_GRACEFUL_SHUTDOWN_TIMEOUT` | `30` | int |  | 优雅关闭等待在途任务 drain 超时（秒） |  |
| `DISTRIBUTED_LOCK_TIMEOUT` | `30` | int |  | **不生效**（框架不读取，请改用 `CLUSTER_FAILOVER_LOCK_TIMEOUT`）。 分布式锁默认超时（秒） 分布式锁配置 |  |
| `DISTRIBUTED_LOCK_RETRY_COUNT` | `3` | int |  | 获取锁失败重试次数 |  |
| `DISTRIBUTED_LOCK_RETRY_DELAY` | `0.5` | float |  | 获取锁重试间隔（秒） |  |
| `PROGRESS_REPORT_INTERVAL` | `10` | int |  | **不生效**（框架不读取）。 进度上报间隔（秒）；ProgressAggregator.report 无调用者，从未生效 进度聚合 |  |
| `DISTRIBUTED_RATE_LIMIT_ENABLED` | `False` | bool |  | 是否启用分布式全局限速（Redis 令牌桶，所有 worker 共享域名配额；需新运行时，CLU-07） 分布式限流 |  |
| `DISTRIBUTED_RATE_LIMIT_DEFAULT_RATE` | `0` | int |  | 默认速率（0=不限，单位：req/s） |  |
| `DISTRIBUTED_RATE_LIMIT_CAPACITY` | `10` | int |  | 令牌桶容量（允许突发） |  |
| `DYNAMIC_CONFIG_ENABLED` | `False` | bool |  | 是否启用动态配置 动态配置 |  |

## 3. 下载器配置

### 3.1 协议下载器通用配置

| 配置项 | 默认值 | 类型 | 约束 | 说明 | 引入版本 |
|---|---|---|---|---|---|
| `DOWNLOAD_TIMEOUT` | `15` | float |  | 下载超时时间（秒，可为小数） |  |
| `DOWNLOAD_HTTP2` | `False` | bool |  | HTTP/2（DL-12）：True 时 HybridDownloader 把协议请求路由到支持 HTTP/2 的下载器 （HYBRID_HTTP2_DOWNLOADERS 中第一个可用的：httpx 需 pip install 'httpx[http2]'，其次 curl_cffi）， 没有可用实现时启动报错；单个请求可用 meta['http2']=True / False 覆盖。默认 aiohttp 只支持 HTTP/1.1 | 1.8.0 |
| `HYBRID_HTTP2_DOWNLOADERS` | `['httpx', 'curl_cffi']` | list |  |  | 1.8.0 |
| `VERIFY_SSL` | `True` | bool |  | 是否验证 SSL 证书 |  |
| `CONNECTION_POOL_LIMIT` | `100` | int |  | 连接池大小限制 |  |
| `CONNECTION_POOL_LIMIT_PER_HOST` | `20` | int |  | 每个主机的连接池大小限制 |  |
| `DOWNLOAD_MAXSIZE` | `10485760` | int |  | 最大下载大小（字节） |  |
| `DOWNLOAD_STATS` | `True` | bool |  | 是否启用下载统计 |  |
| `DOWNLOAD_RETRY_TIMES` | `3` | int |  | **不生效**（框架不读取，请改用 `MAX_RETRY_TIMES`）。 下载重试次数 |  |

### 3.2 重试配置

```text
重试分层（SET-09）：
  请求层   MAX_RETRY_TIMES              RetryMiddleware 对一个请求的下载重试次数
  反爬层   CLOUDFLARE_BYPASS_MAX_RETRIES  检测到 Cloudflare 挑战后换隐身浏览器重新请求的次数
  队列层   STREAM_DELIVERY_COUNT_LIMIT  Redis Stream 消息最大投递次数（超过进死信）
  存储层   {MYSQL|PG|...}_EXECUTE_MAX_RETRIES  管道执行 SQL / 写入失败的重试次数
```

| 配置项 | 默认值 | 类型 | 约束 | 说明 | 引入版本 |
|---|---|---|---|---|---|
| `MAX_RETRY_TIMES` | `3` | int | ≥ 0 | 请求层：一个请求下载失败后的最大重试次数（RetryMiddleware） |  |
| `RETRY_QUEUE_MODE` | `'inline'` | str | `inline` \| `requeue`；不区分大小写 | 重试方式（MW-04）：'inline'（1.8 默认）在原任务内退避后重新下载；'requeue' 写入 _not_before 后 以 dont_filter=True 重新入队，RETRY_PRIORITY 生效、退避期间不占并发槽（需新运行时 LEGACY_ENGINE=False； 现有引擎下告警并按 inline 执行）。2.0 默认 'requeue' | 1.8.0 |
| `RETRY_PRIORITY` | `-100` | int |  | 重试优先级调整（作用于用户优先级：负数=降低）；只在 RETRY_QUEUE_MODE='requeue' 时被队列消费 |  |
| `RETRY_HTTP_CODES` | `[500, 502, 503, 504, 408, 429]` | list |  | 需要重试的 HTTP 状态码 |  |
| `IGNORE_HTTP_CODES` | `[400, 401, 403, 404, 410]` | list |  | 不需要重试的 HTTP 状态码 |  |
| `RETRY_EXCEPTIONS` | `[]` | list |  | 额外的自定义重试异常类型列表 |  |

### 3.3 协议下载器特有配置

| 配置项 | 默认值 | 类型 | 约束 | 说明 | 引入版本 |
|---|---|---|---|---|---|
| `AIOHTTP_AUTO_DECOMPRESS` | `True` | bool |  | 是否自动解压响应 AioHttp 下载器 |  |
| `CURL_BROWSER_TYPE` | `'chrome'` | str |  | chrome \| edge \| safari \| firefox Curl-Cffi 下载器（TLS 指纹模拟，可绕过部分 Cloudflare 检测） |  |
| `CURL_BROWSER_VERSION_MAP` | `{…}`（4 项，见 default_settings.py） | dict |  |  |  |

### 3.4 混合下载器（HybridDownloader）

| 配置项 | 默认值 | 类型 | 约束 | 说明 | 引入版本 |
|---|---|---|---|---|---|
| `HYBRID_DEFAULT_PROTOCOL_DOWNLOADER` | `'aiohttp'` | str |  | 默认协议下载器（1.7.5 起 aiohttp；可设 "httpx" 切回，httpx 支持 HTTP/2） 检测优先级：请求标记 > URL 模式 > 域名配置 > 文件扩展名 > 默认 |  |
| `HYBRID_DEFAULT_DYNAMIC_DOWNLOADER` | `'playwright'` | str |  | 默认动态下载器（1.8 起为 playwright，属 render extra；此前为 cloakbrowser） |  |
| `HYBRID_VERBOSE_LOGGING` | `False` | bool |  | 是否启用详细日志 |  |
| `HYBRID_DYNAMIC_URL_PATTERNS` | `[]` | list |  | **已弃用**（1.8，计划 2.0 删除；请改用 `DYNAMIC_RENDER_URL_PATTERNS`）。 旧路由键：与新键的列表合并生效（MW-06，crawlo.http.routing） 以下 4 个路由键已弃用（MW-06）：作为 DYNAMIC_RENDER_URL_PATTERNS / DYNAMIC_RENDER_STATIC_PATTERNS / DYNAMIC_RENDER_DOMAINS / DYNAMIC_RENDER_STATIC_DOMAINS 的别名合并，设置时警告；计划 2.0 删除 |  |
| `HYBRID_PROTOCOL_URL_PATTERNS` | `[]` | list |  | **已弃用**（1.8，计划 2.0 删除；请改用 `DYNAMIC_RENDER_STATIC_PATTERNS`）。 |  |
| `HYBRID_DYNAMIC_DOMAINS` | `[]` | list |  | **已弃用**（1.8，计划 2.0 删除；请改用 `DYNAMIC_RENDER_DOMAINS`）。 |  |
| `HYBRID_PROTOCOL_DOMAINS` | `[]` | list |  | **已弃用**（1.8，计划 2.0 删除；请改用 `DYNAMIC_RENDER_STATIC_DOMAINS`）。 |  |

### 3.4.1 浏览器下载器通用配置

```text
适用于 Playwright / Camoufox / CloakBrowser / DrissionPage
读取优先级：{PREFIX}_{KEY} > BROWSER_{KEY} > 硬编码默认值
各下载器可通过自身前缀参数覆盖通用配置（如 CLOAKBROWSER_HEADLESS 覆盖 BROWSER_HEADLESS）
```

| 配置项 | 默认值 | 类型 | 约束 | 说明 | 引入版本 |
|---|---|---|---|---|---|
| `BROWSER_HEADLESS` | `True` | bool |  | 无头模式 |  |
| `BROWSER_TIMEOUT` | `30000` | int |  | 超时时间（毫秒） |  |
| `BROWSER_LOAD_TIMEOUT` | `10000` | int |  | 页面加载超时（毫秒） |  |
| `BROWSER_VIEWPORT_WIDTH` | `1280` | int |  | 视口宽度 |  |
| `BROWSER_VIEWPORT_HEIGHT` | `720` | int |  | 视口高度 |  |
| `BROWSER_MAX_PAGES` | `10` | int |  | 单浏览器最大页面数 |  |
| `CLOAKBROWSER_PROXY` | `None` | — |  | CloakBrowser 下载器代理（未设置时回退 BROWSER_PROXY）；只作用于 CloakBrowser。Camoufox 用 CAMOUFOX_PROXY、DrissionPage 用 DRISSIONPAGE_PROXY（同样回退 BROWSER_PROXY），Playwright 只读 PLAYWRIGHT_PROXY（不回退 BROWSER_PROXY） |  |
| `BROWSER_BLOCK_RESOURCES` | `['image', 'font', 'media']` | list |  | 屏蔽的资源类型 |  |
| `BROWSER_AUTO_SCROLL` | `False` | bool |  | 是否自动滚动加载更多内容 |  |
| `BROWSER_SCROLL_DELAY` | `500` | int |  | 滚动延迟（毫秒） |  |
| `BROWSER_WAIT_STRATEGY` | `'auto'` | str |  | 等待策略：auto \| networkidle \| domcontentloaded \| element |  |
| `BROWSER_WAIT_TIMEOUT` | `10000` | int |  | 智能等待超时时间（毫秒） |  |
| `BROWSER_WAIT_FOR_ELEMENT` | `None` | — |  | 等待特定元素选择器 |  |
| `BROWSER_STEALTH_LEVEL` | `'basic'` | str |  | 反检测级别：none \| basic \| advanced |  |
| `BROWSER_HUMANIZE` | `False` | bool |  | 是否启用拟人化行为模拟 |  |

### 3.5 Playwright 下载器

```text
通用参数由 BROWSER_* 统一提供，以下仅保留 Playwright 特有参数
```

| 配置项 | 默认值 | 类型 | 约束 | 说明 | 引入版本 |
|---|---|---|---|---|---|
| `PLAYWRIGHT_BROWSER_TYPE` | `'chromium'` | str |  | 浏览器类型：chromium \| firefox \| webkit |  |
| `PLAYWRIGHT_SINGLE_BROWSER_MODE` | `True` | bool |  | 单浏览器多标签页模式 |  |
| `PLAYWRIGHT_BLOCK_ADS` | `True` | bool |  | 是否屏蔽广告 |  |
| `PLAYWRIGHT_SCROLL_COUNT` | `3` | int |  | 滚动次数 |  |
| `PLAYWRIGHT_BLOCK_WEBRTC` | `False` | bool |  | 是否阻止 WebRTC 泄露本地 IP 高级反检测 |  |
| `PLAYWRIGHT_HIDE_CANVAS` | `False` | bool |  | 是否为 Canvas 添加随机噪声 |  |
| `PLAYWRIGHT_ALLOW_WEBGL` | `True` | bool |  | 是否启用 WebGL |  |
| `PLAYWRIGHT_REAL_CHROME` | `False` | bool |  | 是否使用本地 Chrome 浏览器 |  |
| `PLAYWRIGHT_GOOGLE_REFERER` | `True` | bool |  | 是否自动添加 Google Referer |  |
| `PLAYWRIGHT_IGNORE_HTTPS_ERRORS` | `True` | bool |  | 是否忽略 HTTPS 错误 |  |

### 3.6 DrissionPage 下载器

```text
通用参数由 BROWSER_* 统一提供，框架自动完成毫秒→秒转换
```

| 配置项 | 默认值 | 类型 | 约束 | 说明 | 引入版本 |
|---|---|---|---|---|---|
| `DRISSIONPAGE_BROWSER_PATH` | `None` | — |  | 浏览器路径 |  |
| `DRISSIONPAGE_USER_DATA_PATH` | `None` | — |  | 用户数据目录 |  |
| `DRISSIONPAGE_LOAD_IMAGES` | `True` | bool |  | 是否加载图片 |  |

### 3.7 Camoufox 隐身浏览器

```text
基于 Firefox，内置 Cloudflare 绕过能力
安装：pip install camoufox
通用参数由 BROWSER_* 统一提供
```

| 配置项 | 默认值 | 类型 | 约束 | 说明 | 引入版本 |
|---|---|---|---|---|---|
| `CAMOUFOX_SOLVE_CLOUDFLARE` | `True` | bool |  | **不生效**（框架不读取）。 自动解决 Cloudflare Turnstile（Camoufox 下载器从未使用该值） |  |
| `CAMOUFOX_HUMANIZE` | `True` | bool |  | 默认开启拟人化（覆盖 BROWSER_HUMANIZE=False） |  |

### 3.8 CloakBrowser 隐身浏览器

```text
源码级修补的 Chromium（57 项 C++ 补丁），内置全链路指纹伪造
安装：pip install cloakbrowser[geoip]
通用参数由 BROWSER_* 统一提供
```

| 配置项 | 默认值 | 类型 | 约束 | 说明 | 引入版本 |
|---|---|---|---|---|---|
| `CLOAKBROWSER_HUMAN_PRESET` | `'default'` | str |  | humanize 预设：default \| fast \| slow 特有配置 |  |
| `CLOAKBROWSER_HUMAN_CONFIG` | `None` | — |  | humanize 自定义配置（dict，覆盖 preset） |  |
| `CLOAKBROWSER_GEOIP` | `False` | bool |  | 是否启用 GeoIP 自动时区匹配 |  |
| `CLOAKBROWSER_TIMEZONE` | `None` | — |  | 手动设置时区（如 "Asia/Shanghai"） |  |
| `CLOAKBROWSER_LOCALE` | `None` | — |  | 手动设置语言环境（如 "zh-CN"） |  |
| `CLOAKBROWSER_BACKEND` | `'playwright'` | str |  | **不生效**（框架不读取）。 后端引擎 |  |
| `CLOAKBROWSER_STEALTH_ARGS` | `True` | bool |  | 是否启用隐身启动参数 |  |
| `CLOAKBROWSER_FINGERPRINT` | `None` | — |  | 指纹种子（整数，相同种子生成相同指纹） |  |
| `CLOAKBROWSER_FINGERPRINT_PLATFORM` | `None` | — |  | 指纹平台：windows \| mac \| linux |  |
| `CLOAKBROWSER_ARGS` | `[]` | list |  | 额外浏览器启动参数 |  |
| `CLOAKBROWSER_PERSISTENT_CONTEXT` | `False` | bool |  | 是否使用持久化上下文模式 持久化配置 |  |
| `CLOAKBROWSER_USER_DATA_DIR` | `None` | — |  | 持久化上下文的用户数据目录 |  |

## 4. 中间件配置

| 配置项 | 默认值 | 类型 | 约束 | 说明 | 引入版本 |
|---|---|---|---|---|---|
| `MIDDLEWARES` | `{…}`（8 项，见 default_settings.py） | dict/list |  | 下载中间件 {路径: 优先级}（也可写成路径列表） 优先级规则（实际执行序，与洋葱层次一致）：数值越大，请求阶段越先执行；数值越小，响应阶段越先执行 1.8 起默认不启用 CloudflareBypassMiddleware（降级用的隐身浏览器属可选依赖），需要时加入： MIDDLEWARES = {'crawlo.middleware.CloudflareBypassMiddleware': 355} |  |

## 5. 管道配置

| 配置项 | 默认值 | 类型 | 约束 | 说明 | 引入版本 |
|---|---|---|---|---|---|
| `PIPELINES` | `{}` | dict/list |  | 数据管道 {路径: 优先级}（也可写成路径列表） 1.8 起默认不启用 ConsolePipeline（每个数据项以 INFO 打印，生产环境刷屏），需要时加入： PIPELINES = {'crawlo.pipelines.ConsolePipeline': 100} |  |

## 6. 数据存储配置

### 6.1 Redis

```text
键命名规范（crawlo.utils.redis.keys.ClusterKeys；{NS} = {PROJECT_NAME}[:{爬虫名}]）：
  crawlo:{NS}:dedup:request     — 请求去重
  crawlo:{NS}:dedup:item        — 数据项去重
  crawlo:{NS}:queue:requests    — 请求队列（Redis ZSET 队列）
  crawlo:{NS}:stream:tasks      — 请求队列（Redis Stream 队列；高优流 stream:tasks:high）
  crawlo:{NS}:stream:failed     — 死信 Stream
```

| 配置项 | 默认值 | 类型 | 约束 | 说明 | 引入版本 |
|---|---|---|---|---|---|
| `REDIS_URL` | `None` | str |  | Redis 连接 URL（主配置）；未设置时由 REDIS_HOST / PORT / USER / PASSWORD / DB 拼出 连接优先级（SET-09，只在 crawlo.utils.redis.redis_url_from_settings 一处定义）： REDIS_URL 非空 → 直接使用；否则由下面的分项拼出 URL | 1.8.0 |
| `REDIS_HOST` | `'127.0.0.1'` | str |  | Redis 主机地址 |  |
| `REDIS_PORT` | `6379` | int | 1 – 65535 | Redis 端口 |  |
| `REDIS_PASSWORD` | `''` | str |  | Redis 密码 |  |
| `REDIS_USER` | `''` | str |  | Redis 用户名（Redis 6.0+ ACL） |  |
| `REDIS_DB` | `0` | int |  | Redis 数据库编号 |  |
| `REDIS_TTL` | `0` | int |  | 指纹过期时间（0 = 永不过期） |  |
| `REDIS_POOL_SHARED_MODE` | `False` | bool |  | **不生效**（框架不读取）。 连接池共享模式（True=共享单例） |  |
| `DECODE_RESPONSES` | `True` | bool |  | **不生效**（框架不读取）。 Redis 返回是否解码为字符串 |  |

### 6.2 MySQL

| 配置项 | 默认值 | 类型 | 约束 | 说明 | 引入版本 |
|---|---|---|---|---|---|
| `MYSQL_HOST` | `'localhost'` | str |  | MySQL 主机地址 |  |
| `MYSQL_PORT` | `3306` | int |  | MySQL 端口 |  |
| `MYSQL_USER` | `'root'` | str |  | MySQL 用户名 |  |
| `MYSQL_PASSWORD` | `''` | str |  | MySQL 密码 |  |
| `MYSQL_DB` | `'crawlo_db'` | str |  | 数据库名 |  |
| `MYSQL_TABLE` | `None` | — |  | 表名（默认 {spider_name}_items） |  |
| `MYSQL_BATCH_SIZE` | `500` | int |  | 批量插入大小 批量操作 |  |
| `MYSQL_USE_BATCH` | `True` | bool |  | 是否启用批量插入 |  |
| `MYSQL_BATCH_TIMEOUT` | `90` | int |  | **不生效**（框架不读取）。 批量操作超时时间（秒） |  |
| `MYSQL_UPDATE_COLUMNS` | `()` | list |  | ON DUPLICATE KEY UPDATE 冲突处理策略（三者互斥，按优先级生效） |  |
| `MYSQL_AUTO_UPDATE` | `False` | bool |  | REPLACE INTO（完全覆盖） |  |
| `MYSQL_INSERT_IGNORE` | `True` | bool |  | INSERT IGNORE（忽略重复，最安全的默认行为） |  |
| `MYSQL_UPSERT_ALIAS` | `True` | bool |  | MYSQL_UPDATE_COLUMNS 生成的 UPSERT 写法（UTIL-03）：True = VALUES (...) AS `excluded` ON DUPLICATE KEY UPDATE col=`excluded`.col（需 MySQL 8.0.19+）； False = ON DUPLICATE KEY UPDATE col=VALUES(col)（MySQL 5.7 / MariaDB 用这个） | 1.8.0 |
| `MYSQL_POOL_MIN` | `2` | int |  | 最小连接数 连接池 |  |
| `MYSQL_POOL_MAX` | `30` | int |  | 最大连接数 |  |
| `MYSQL_POOL_SHARED_MODE` | `False` | bool |  | **不生效**（框架不读取）。 连接池共享模式 |  |
| `MYSQL_HEALTH_CHECK_INTERVAL` | `300.0` | float |  | **不生效**（框架不读取）。 连接池健康检查间隔（秒） |  |
| `MYSQL_POOL_REPAIR_ATTEMPTS` | `3` | int |  | **不生效**（框架不读取）。 连接池修复尝试次数 |  |
| `MYSQL_EXECUTE_MAX_RETRIES` | `4` | int |  | SQL 执行最大重试次数 执行重试 |  |
| `MYSQL_EXECUTE_RETRY_DELAY` | `0.8` | float |  | 重试延迟系数 |  |
| `MYSQL_CHECK_TABLE_EXISTS` | `True` | bool |  | **不生效**（框架不读取）。 初始化时检查表存在性 表检查 |  |

### 6.3 SQLite

| 配置项 | 默认值 | 类型 | 约束 | 说明 | 引入版本 |
|---|---|---|---|---|---|
| `SQLITE_PATH` | `'data'` | str |  | 数据库文件目录 |  |
| `SQLITE_DB` | `'crawlo'` | str |  | 数据库文件名（不含 .db） |  |
| `SQLITE_AUTO_UPDATE` | `False` | bool |  | INSERT OR REPLACE（默认 INSERT OR IGNORE） |  |
| `SQLITE_USE_TRANSACTION` | `False` | bool |  | 默认关闭事务（SQLite 单写锁） |  |
| `SQLITE_TABLE` | `None` | — |  | 表名（默认 {spider_name}_items） |  |
| `SQLITE_USE_BATCH` | `False` | bool |  | 默认不启用批量 通用配置（所有 SQL Pipeline 共享） |  |
| `SQLITE_BATCH_SIZE` | `100` | int |  | 批量大小 |  |
| `SQLITE_UPDATE_COLUMNS` | `()` | list |  | 指定更新字段 |  |
| `SQLITE_INSERT_IGNORE` | `True` | bool |  | INSERT OR IGNORE |  |
| `SQLITE_EXECUTE_MAX_RETRIES` | `3` | int |  | 重试次数 |  |
| `SQLITE_EXECUTE_RETRY_DELAY` | `0.5` | float |  | 重试延迟 |  |
| `LEGACY_SQL_MISSING_AS_EMPTY` | `False` | bool |  | SQL 管道批量写入（SQLite / ClickHouse，PIPE-06）：默认取整批列的并集、缺失列写 NULL； True 恢复 1.7 的只取首行列（其余行多出的列被静默丢弃）+ 缺失列写 ''（计划 2.0 删除） | 1.8.0 |

### 6.4 PostgreSQL

| 配置项 | 默认值 | 类型 | 约束 | 说明 | 引入版本 |
|---|---|---|---|---|---|
| `PG_HOST` | `'127.0.0.1'` | str |  | PostgreSQL 主机地址 |  |
| `PG_PORT` | `5432` | int |  | PostgreSQL 端口 |  |
| `PG_USER` | `'postgres'` | str |  | PostgreSQL 用户名 |  |
| `PG_PASSWORD` | `''` | str |  | PostgreSQL 密码 |  |
| `PG_DB` | `'crawlo'` | str |  | 数据库名 |  |
| `PG_TABLE` | `None` | — |  | 表名（默认 {spider_name}_items） |  |
| `PG_CONFLICT_COLUMNS` | `()` | list |  | ON CONFLICT 冲突列（必需） |  |
| `PG_USE_BATCH` | `False` | bool |  | 默认不启用批量 |  |
| `PG_BATCH_SIZE` | `100` | int |  | 批量大小 |  |
| `PG_UPDATE_COLUMNS` | `()` | list |  | DO UPDATE SET 指定字段 |  |
| `PG_INSERT_IGNORE` | `False` | bool |  | ON CONFLICT DO NOTHING |  |
| `PG_AUTO_UPDATE` | `False` | bool |  | 覆盖整行 |  |
| `PG_EXECUTE_MAX_RETRIES` | `3` | int |  | 重试次数 |  |
| `PG_EXECUTE_RETRY_DELAY` | `0.5` | float |  | 重试延迟 |  |
| `PG_USE_TRANSACTION` | `True` | bool |  | 默认开启事务 |  |
| `PG_POOL_MIN` | `2` | int |  | 最小连接数 |  |
| `PG_POOL_MAX` | `10` | int |  | 最大连接数 |  |

### 6.5 ClickHouse

| 配置项 | 默认值 | 类型 | 约束 | 说明 | 引入版本 |
|---|---|---|---|---|---|
| `CLICKHOUSE_HOST` | `'127.0.0.1'` | str |  | ClickHouse 地址 |  |
| `CLICKHOUSE_PORT` | `8123` | int |  | HTTP 端口 |  |
| `CLICKHOUSE_USER` | `'default'` | str |  | 用户名 |  |
| `CLICKHOUSE_PASSWORD` | `''` | str |  | 密码 |  |
| `CLICKHOUSE_DB` | `'crawlo'` | str |  | 数据库名 |  |
| `CLICKHOUSE_TABLE` | `None` | — |  | 表名（默认 {spider_name}_items） |  |
| `CLICKHOUSE_USE_BATCH` | `True` | bool |  | 默认启用批量 |  |
| `CLICKHOUSE_BATCH_SIZE` | `10000` | int |  | 批量大小 |  |
| `CLICKHOUSE_EXECUTE_MAX_RETRIES` | `3` | int |  | 重试次数 |  |
| `CLICKHOUSE_EXECUTE_RETRY_DELAY` | `0.5` | float |  | 重试延迟 |  |
| `CLICKHOUSE_UPSERT_MODE` | `'replacing'` | str |  | **不生效**（框架不读取）。 'replacing' \| 'collapsing' \| 'insert_only'（ClickHousePipeline 从未使用该值） |  |
| `CLICKHOUSE_FALLBACK_THRESHOLD` | `10` | int |  | 降级阈值 |  |

### 6.6 MongoDB

| 配置项 | 默认值 | 类型 | 约束 | 说明 | 引入版本 |
|---|---|---|---|---|---|
| `MONGO_URI` | `'mongodb://127.0.0.1:27017'` | str |  | MongoDB 连接字符串 |  |
| `MONGO_DB` | `'crawlo_db'` | str |  | 数据库名 |  |
| `MONGO_COLLECTION` | `None` | — |  | 集合名（默认 {spider_name}） |  |
| `MONGO_MAX_POOL_SIZE` | `100` | int |  | 最大连接池大小 |  |
| `MONGO_MIN_POOL_SIZE` | `10` | int |  | 最小连接池大小 |  |
| `MONGO_CONNECT_TIMEOUT_MS` | `5000` | int |  | 连接超时（毫秒） |  |
| `MONGO_SOCKET_TIMEOUT_MS` | `30000` | int |  | Socket 超时（毫秒） |  |
| `MONGO_USE_BATCH` | `False` | bool |  | 默认不启用批量 |  |
| `MONGO_BATCH_SIZE` | `100` | int |  | 批量大小 |  |
| `MONGO_EXECUTE_MAX_RETRIES` | `3` | int |  | 重试次数 |  |
| `MONGO_EXECUTE_RETRY_DELAY` | `0.5` | float |  | 重试延迟 |  |
| `MONGO_DEDUPLICATE_MODE` | `'upsert'` | str |  | 'upsert'(覆盖) \| 'insert'(跳过) |  |
| `MONGO_FALLBACK_THRESHOLD` | `10` | int |  | 降级阈值 |  |

### 6.7 Elasticsearch

| 配置项 | 默认值 | 类型 | 约束 | 说明 | 引入版本 |
|---|---|---|---|---|---|
| `ELASTICSEARCH_HOSTS` | `['http://127.0.0.1:9200']` | list |  | ES 节点列表 |  |
| `ELASTICSEARCH_INDEX` | `None` | — |  | 索引名（默认 {spider_name}） |  |
| `ELASTICSEARCH_TIMEOUT` | `30` | int |  | 请求超时（秒） |  |
| `ELASTICSEARCH_MAX_RETRIES` | `3` | int |  | 最大重试次数 |  |
| `ELASTICSEARCH_USE_BATCH` | `True` | bool |  | 默认启用批量 |  |
| `ELASTICSEARCH_BATCH_SIZE` | `500` | int |  | 批量大小 |  |
| `ELASTICSEARCH_EXECUTE_MAX_RETRIES` | `3` | int |  | 重试次数 |  |
| `ELASTICSEARCH_EXECUTE_RETRY_DELAY` | `0.5` | float |  | 重试延迟 |  |
| `ELASTICSEARCH_FALLBACK_THRESHOLD` | `10` | int |  | 降级阈值 |  |

### 6.8 HBase

| 配置项 | 默认值 | 类型 | 约束 | 说明 | 引入版本 |
|---|---|---|---|---|---|
| `HBASE_HOST` | `'127.0.0.1'` | str |  | Thrift 服务地址 |  |
| `HBASE_PORT` | `9090` | int |  | Thrift 端口 |  |
| `HBASE_TABLE` | `None` | — |  | 表名（默认 {spider_name}_data） |  |
| `HBASE_COLUMN_FAMILY` | `'cf'` | str |  | 列族名 |  |
| `HBASE_TIMEOUT` | `30000` | int |  | 连接超时（毫秒） |  |
| `HBASE_USE_BATCH` | `True` | bool |  | 默认启用批量 |  |
| `HBASE_BATCH_SIZE` | `100` | int |  | 批量大小 |  |

### 6.9 CSV

| 配置项 | 默认值 | 类型 | 约束 | 说明 | 引入版本 |
|---|---|---|---|---|---|
| `CSV_DELIMITER` | `','` | str |  | 分隔符 |  |
| `CSV_QUOTECHAR` | `'"'` | str |  | 引号字符 |  |
| `CSV_INCLUDE_HEADERS` | `True` | bool |  | 是否写入表头 |  |
| `CSV_USE_BUFFER` | `False` | bool |  | 兼容保留：1.8.1 起每行在 process_item 返回前写入、并发行自动合并写入，不再攒批 |  |
| `CSV_BATCH_SIZE` | `100` | int |  | 兼容保留：1.8.1 起不再推迟写入（见 CSV_USE_BUFFER） |  |

### 6.10 JSON

| 配置项 | 默认值 | 类型 | 约束 | 说明 | 引入版本 |
|---|---|---|---|---|---|
| `JSON_FILE` | `None` | — |  | JSON Lines 输出文件路径 |  |
| `JSON_ADD_METADATA` | `False` | bool |  | 是否添加爬取元数据 |  |
| `JSON_ARRAY_FILE` | `None` | — |  | JSON Array 输出文件路径 |  |
| `JSON_ARRAY_MAX_ITEMS` | `100000` | int |  | 内存限流阈值 |  |

### 6.11 去重管道全局配置

| 配置项 | 默认值 | 类型 | 约束 | 说明 | 引入版本 |
|---|---|---|---|---|---|
| `DEFAULT_DEDUP_PIPELINE` | `'crawlo.pipelines.MemoryDedupPipeline'` | str |  |  |  |
| `FILTER_CLASS` | `'crawlo.filters.MemoryFilter'` | str |  | 请求去重过滤器（调度器使用；与上面的数据项去重管道不同） |  |
| `FILTER_DEBUG` | `False` | bool |  | 是否输出请求去重调试日志（内存 / Redis 过滤器；1.8 起默认 False） |  |
| `DUPEFILTER_INCLUDE_HEADERS` | `[]` | list |  | 纳入请求去重指纹的 header 列表（默认空=不参与，与 Scrapy 一致） |  |
| `DUPEFILTER_INCLUDE_META` | `[]` | list |  | 纳入请求去重指纹的 meta key 列表（默认空=不参与） |  |
| `FILTER_FSYNC` | `'interval'` | str | `interval` \| `always` \| `close`；不区分大小写 | MemoryFileFilter 落盘策略（QUE-09）：'interval'（默认，最多每 1 秒 flush+fsync 一次）\| 'always'（每条指纹 fsync，1.7 行为）\| 'close'（只在关闭时 fsync） | 1.8.0 |
| `LEGACY_MEMORY_FILTER_EVICT` | `False` | bool |  | MemoryFilter 达到 MEMORY_FILTER_MAX_CAPACITY 时：默认只告警、不删除指纹（避免重复抓取）； True 恢复 1.7 的随机淘汰（QUE-09，计划 2.0 删除） | 1.8.0 |
| `BLOOM_FILTER_CAPACITY` | `1000000` | int |  | Bloom 过滤器容量 |  |
| `BLOOM_FILTER_ERROR_RATE` | `0.001` | float |  | Bloom 过滤器错误率 |  |
| `REDIS_DEDUP_CLEANUP` | `False` | bool |  | 关闭时是否清理 Redis 指纹 MySQLDedupPipeline |  |
| `MYSQL_DEDUP_TABLE` | `'item_fingerprints'` | str |  | MySQLDedupPipeline 的指纹表名（连接信息复用 MYSQL_*） | 1.8.0 |
| `DB_DEDUP_TABLE` | — | — |  | **已弃用**（1.8，计划 2.0 删除；旧名，值转交给 `MYSQL_DEDUP_TABLE`）。 旧名：去重表名 |  |
| `DB_HOST` | `'localhost'` | str |  | **已弃用**（1.8，计划 2.0 删除；请改用 `MYSQL_HOST`）。 旧去重库地址（设置时 MySQLDedupPipeline 仍优先使用） 以下 DB_* 已弃用（SET-09）：MySQLDedupPipeline 默认复用 MYSQL_* 连接信息 |  |
| `DB_PORT` | `3306` | int |  | **已弃用**（1.8，计划 2.0 删除；请改用 `MYSQL_PORT`）。 旧去重库端口 |  |
| `DB_USER` | `'root'` | str |  | **已弃用**（1.8，计划 2.0 删除；请改用 `MYSQL_USER`）。 旧去重库用户 |  |
| `DB_PASSWORD` | `''` | str |  | **已弃用**（1.8，计划 2.0 删除；请改用 `MYSQL_PASSWORD`）。 旧去重库密码 |  |
| `DB_NAME` | `'crawlo'` | str |  | **已弃用**（1.8，计划 2.0 删除；请改用 `MYSQL_DB`）。 旧去重库名 |  |

## 7. 网络配置

### 7.1 请求头

```text
只有安装了 Brotli 解码库时才声明 br：否则站点返回 br 压缩内容时，aiohttp（默认协议下载器）
每个请求都报 "Can not decode content-encoding: br"，httpx 则把压缩字节当正文返回。
需要 br 时安装 Brotli（pip install Brotli）即可自动启用。
```

| 配置项 | 默认值 | 类型 | 约束 | 说明 | 引入版本 |
|---|---|---|---|---|---|
| `DEFAULT_REQUEST_HEADERS` | Accept / Accept-Language / Accept-Encoding（装了 Brotli 时含 `br`） | dict |  | 默认请求头 |  |
| `USER_AGENT` | `'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537…'` | str |  | 默认 User-Agent |  |

### 7.2 代理

| 配置项 | 默认值 | 类型 | 约束 | 说明 | 引入版本 |
|---|---|---|---|---|---|
| `PROXY_LIST` | `[]` | list |  | 静态代理列表 |  |
| `PROXY_API_URL` | `''` | str |  | 动态代理 API |  |
| `PROXY_EXTRACTOR` | `'proxy'` | str |  | 代理提取方式：JSON 响应的顶层字段名（不支持 jsonpath/自定义函数） |  |
| `PROXY_MAX_FAILED_ATTEMPTS` | `3` | int |  | 代理最大失败尝试次数 |  |
| `PROXY_FAILED_TTL` | `300` | int |  | 拉黑代理的恢复时间（秒） |  |
| `PROXY_API_TTL` | `0` | int |  | 动态代理 API 结果缓存秒数（0=每次请求实时拉取；>0 启用缓存+并发单飞） |  |

### 7.3 域名过滤

| 配置项 | 默认值 | 类型 | 约束 | 说明 | 引入版本 |
|---|---|---|---|---|---|
| `ALLOWED_DOMAINS` | `[]` | list |  | 允许的域名列表 |  |

## 8. 反反爬虫配置

### 8.1 动态渲染中间件

| 配置项 | 默认值 | 类型 | 约束 | 说明 | 引入版本 |
|---|---|---|---|---|---|
| `DYNAMIC_RENDER_ENABLED` | `True` | bool |  | 是否启用动态渲染中间件 与 HybridDownloader 分层协作：中间件设置请求标记，下载器读取标记选择下载方式 |  |
| `DYNAMIC_RENDER_DEFAULT_DYNAMIC` | `False` | bool |  | 默认是否使用动态下载器 |  |
| `DYNAMIC_RENDER_CACHE_ENABLED` | `True` | bool |  | **不生效**（框架不读取）。 已无作用（MW-06：不再按域名缓存 URL 模式命中结果） |  |
| `DYNAMIC_RENDER_DOMAINS` | `[]` | list |  | 需要动态渲染的域名列表 |  |
| `DYNAMIC_RENDER_STATIC_DOMAINS` | `[]` | list |  | 静态内容域名列表 |  |
| `DYNAMIC_RENDER_URL_PATTERNS` | `[]` | list |  | 动态内容 URL 模式 |  |
| `DYNAMIC_RENDER_STATIC_PATTERNS` | `[]` | list |  | 静态内容 URL 模式 |  |

### 8.2 Cloudflare 绕过

| 配置项 | 默认值 | 类型 | 约束 | 说明 | 引入版本 |
|---|---|---|---|---|---|
| `CLOUDFLARE_BYPASS_MAX_RETRIES` | `2` | int |  | 反爬层：检测到 Cloudflare 挑战后换隐身浏览器重新请求的最大次数 当检测到 Cloudflare 挑战页面时，自动使用隐身浏览器重新请求 1.8 起 CloudflareBypassMiddleware 默认不启用，需加入 MIDDLEWARES（见第 4 节） |  |
| `CLOUDFLARE_BYPASS_DOWNLOADER` | `'cloakbrowser'` | str |  | **不生效**（框架不读取，请改用 `CLOUDFLARE_BYPASS_DOWNLOADER_CHAIN`）。 绕过时使用的下载器（单一下载器模式；中间件只读取下载器链） |  |
| `CLOUDFLARE_BYPASS_DOWNLOADER_CHAIN` | `['cloakbrowser']` | list |  | 渐进式升级链：当前下载器失败后自动尝试下一个 |  |
| `CLOUDFLARE_BYPASS_COOKIE_CACHE_ENABLED` | `True` | bool |  | 成功绕过后将 cf_clearance cookie 缓存复用 |  |

## 9. 监控与日志配置

### 9.1 健康检查

| 配置项 | 默认值 | 类型 | 约束 | 说明 | 引入版本 |
|---|---|---|---|---|---|
| `HEALTH_CHECK_ENABLED` | `True` | bool |  | **已弃用**（1.8，计划 2.0 删除；请改用 `EXTENSIONS`）。 旧开关：设为 False 时不运行 HealthCheckExtension（请改为从 EXTENSIONS 中移除） |  |
| `HEALTH_CHECK_INTERVAL` | `60` | int |  | 健康检查间隔（秒） |  |

### 9.2 日志

| 配置项 | 默认值 | 类型 | 约束 | 说明 | 引入版本 |
|---|---|---|---|---|---|
| `SETTINGS_VALIDATION` | `'warn'` | str | `warn` \| `strict` \| `off`；不区分大小写 | 配置校验（1.7.5 起）：按默认值推断类型校验、提示疑似拼写错误与无效配置项 warn（默认，只记录警告）\| strict（发现问题即报错，建议 CI 中使用）\| off | 1.7.5 |
| `LOG_LEVEL` | `'INFO'` | str | `DEBUG` \| `INFO` \| `WARNING` \| `ERROR` \| `CRITICAL`；不区分大小写 | 日志级别：DEBUG \| INFO \| WARNING \| ERROR |  |
| `LOG_FILE` | `None` | — |  | 日志文件路径 |  |
| `LOG_FILE_WHEN` | `'midnight'` | str | `S` \| `M` \| `H` \| `D` \| `MIDNIGHT` \| `W0` \| `W1` \| `W2` \| `W3` \| `W4` \| `W5` \| `W6`；不区分大小写 | 日志轮转周期：midnight/S/M/H/D/W0-W6（TimedRotatingFileHandler） |  |
| `LOG_FILE_BACKUP_COUNT` | `7` | int |  | 保留的轮转日志文件数（0=不限制） |  |
| `LOG_FILE_UTF8_BACKUP` | `True` | bool |  | 日志文件与轮转备份统一 UTF-8（中文日志不乱码；False 时跟随 LOG_ENCODING） |  |
| `LOG_FILE_WORKER_ID` | `True` | bool |  | 分布式：日志文件名自动追加 worker_id（仅分布式进集群时生效，单机无副作用）。 切换 CrawloConfig.distributed() 即自动开启，无需手动设置；显式设 False 可关闭。 |  |
| `LOG_FORMAT` | `'%(asctime)s - [%(name)s] - %(levelname)s: %(message)s'` | str |  |  |  |
| `LOG_ENCODING` | `'utf-8'` | str |  |  |  |
| `STATS_DUMP` | `True` | bool |  | 是否周期性输出统计信息 |  |
| `STATS_BACKEND` | `'memory'` | str |  | 统计后端：memory（默认）\| redis \| file \| prometheus |  |
| `STATS_RECORD_DIR` | `None` | — |  | 爬取结束时把最终统计写入该目录（crawlo run 默认为项目 logs/stats，供 crawlo stats 查看） | 1.7.5 |
| `LEGACY_STATS_PREFIXED_KEYS` | `False` | bool |  | 1.7.5 起统计输出（结束时的统计、crawlo stats 记录、检查点）的键名不再带 STATS_PREFIX 前缀； 依赖旧键名（如 'crawlo:item_successful_count'）的监控脚本可设为 True 恢复，计划 2.0 删除 | 1.7.5 |
| `LEGACY_EVENT_COUNTERS` | `False` | bool |  | 1.8 起 item / 调度计数在 PipelineManager / Scheduler 中直接累加，LogStats、HealthCheck 不再订阅 逐请求事件（每请求少建任务）。设为 True 恢复旧的"经事件计数"方式，计划 2.0 删除（PIPE-10、EXT-04） | 1.8.0 |
| `LEGACY_QUEUE_PRIORITY_CALCULATOR` | `False` | bool |  | 1.8 起默认不再用 PriorityCalculator 改写请求优先级（它会把用户优先级再加一遍并按域名访问次数调整， 使"降低优先级"实为提高、同优先级不按入队顺序）。设为 True 恢复，计划 2.0 删除（QUE-03） | 1.8.0 |
| `LEGACY_QUEUE_BACKPRESSURE` | `False` | bool |  | 队列 put 路径（QUE-04）：默认只保留硬上限（SCHEDULER_MAX_QUEUE_SIZE）与种子水位； True 时恢复内存队列 Semaphore 与"队列超过 BACKPRESSURE_RATIO 后每次入队 sleep"的背压延迟 | 1.8.0 |
| `LEGACY_ENCODING_GB18030_VALVE` | `False` | bool |  | 编码检测（HTTP-02）：True 时恢复 1.7 的判定——GB18030 安全阀作用于 chardet 的任何结果、置信度低时 逐个尝试东亚编码，无声明的繁中 / 日 / 韩 / 德 / 西语页面会被判成 gb18030（[09 B5]） | 1.8.0 |
| `LEGACY_ITEM_FINGERPRINT` | `True` | bool |  | 数据项去重指纹：True（1.8 默认）沿用旧算法，嵌套 dict 的键顺序会影响指纹； False 时嵌套结构递归排序，指纹稳定（2.0 起为默认，3.0 删除开关）。 改为 False 后含嵌套字段的数据项指纹会变化，已持久化的去重记录不再命中（UTIL-07） | 1.8.0 |
| `LEGACY_RESPONSE_PASSTHROUGH` | `True` | bool |  | 被 ResponseFilterMiddleware 过滤的响应（非 2xx、且不在 ALLOWED_RESPONSE_CODES / handle_httpstatus_list 中）： True（1.8 默认）仍交给 callback（1.7 行为，每个状态码 WARNING 一次）；False（2.0 默认）交给 errback(Failure(HttpError))，计 response_filtered/<状态码>。需要在 callback 中处理某状态码时， 在 Spider 上设置 handle_httpstatus_list，或 meta['handle_httpstatus_list'] / meta['handle_httpstatus_all']（MW-03） | 1.8.0 |
| `LEGACY_STREAM_TRIM_UNACKED` | `False` | bool |  | Redis Stream 主队列：1.8 起默认不再按 STREAM_MAX_LENGTH 裁剪（主 Stream 中只剩未投递 / 未确认的任务， 裁剪即静默丢任务，[03 B20]）。设为 True 恢复旧的 XADD MAXLEN ~ 裁剪；队列长度由 SCHEDULER_MAX_QUEUE_SIZE 与种子水位 SEED_QUEUE_WATERMARK 控制（QUE-06），计划 2.0 删除 | 1.8.0 |
| `STREAM_HIGH_PRIORITY_THRESHOLD` | `100` | int |  | Redis Stream 双流：用户优先级 >= 本值的请求进高优流（默认 100 = RequestPriority.HIGH，QUE-05）。 此前只要内部优先级 < 0 就进高优流，默认 DEPTH_PRIORITY=1 会使所有请求都进高优流 | 1.8.0 |
| `LEGACY_REDIS_PRIORITY_MEMBER_HASH` | `False` | bool |  | Redis ZSET 队列 member：默认 = 请求指纹 + 唯一后缀（QUE-07）；True 时新写入仍用旧的 hash(url) & 0x7FFFFFFF（同 URL 不同 method/body 合并、31 位碰撞，[03 B3]）。读取两种都兼容 | 1.8.0 |
| `LEGACY_ENGINE` | `False` | bool |  | 引擎选择（CORE-13，方案 3.15）：False 运行 1.8 新运行时（crawlo.core.runtime，1.8.0b1 起默认）； True 运行现有引擎（1.7 起的实现）。对外接口相同、无需修改用户代码；2.0 删除旧引擎与本开关 | 1.8.0 |
| `LEGACY_SHARED_SETTINGS` | `False` | bool |  | 配置隔离（BOOT-03）：False 时每个未显式传 settings 的 CrawlerProcess() 持有框架全局配置的独立副本， 互不影响；True 恢复 1.7 行为——所有无参 CrawlerProcess() 共享并可互相改写同一 SettingManager 对象 （[02 BUG-12]）。在项目 settings.py 中设置，计划 2.0 删除 | 1.8.0 |
| `LEGACY_RUN_MODE_OVERRIDES` | `False` | bool |  | RUN_MODE 预设（BOOT-B8）：False（1.8 默认）时 standalone / distributed 预设只填补未显式设置的 QUEUE_TYPE / FILTER_CLASS / DEFAULT_DEDUP_PIPELINE，settings.py 或运行时配置中写出的值保留； True 恢复 1.7 行为——预设无条件覆盖这三项。计划 2.0 删除 | 1.8.0 |
| `CONCURRENCY_PER_DOMAIN` | `0` | int |  | 新运行时（LEGACY_ENGINE=False）的限流（CORE-04）：每个域名同时在途的请求数上限， 0 / None = 与 CONCURRENCY 相同（不额外限制）；现有引擎不读取本项 | 1.8.0 |
| `LIMITER_MAX_WAITING` | `1000` | int |  | 新运行时：已出队、尚未开始下载的请求数上限（防止把整个队列拉进内存） | 1.8.0 |
| `SEED_QUEUE_WATERMARK` | `0.5` | float |  | 新运行时的种子水位（CORE-05）：队列长度 < 队列上限 × 本值时才从 start_requests 拉取下一个种子。 回调产出的子请求不受队列上限阻塞（超过 2 倍上限时 WARNING 一次） | 1.8.0 |
| `DOWNLOADER_CLOSE_TIMEOUT` | `30.0` | float |  | 关闭下载器的超时（秒，DL-11）：浏览器类下载器关闭较慢，此前写死 5 秒，超时会留下孤儿浏览器进程。 超时只记录、不影响其他组件关闭 | 1.8.0 |
| `STATS_PREFIX` | `'crawlo'` | str |  | 统计键前缀 |  |
| `PROMETHEUS_METRICS_PORT` | `9100` | int |  | 指标暴露端口，设为 0 则自动分配可用端口 ---- Prometheus 监控（STATS_BACKEND='prometheus' 时生效） ---- |  |
| `PROMETHEUS_LABELS` | `{}` | dict |  | 额外标签，如 {'env': 'production'} |  |
| `LOG_INTERVAL` | `60` | int |  | LogIntervalExtension 输出统计的间隔（秒） | 1.8.0 |
| `INTERVAL` | — | — |  | **已弃用**（1.8，计划 2.0 删除；旧名，值转交给 `LOG_INTERVAL`）。 旧名：日志输出间隔（秒） |  |
| `LOG_RETENTION_DAYS` | `7` | int |  | **已弃用**（1.8，计划 2.0 删除；请改用 `LOG_FILE_BACKUP_COUNT`）。 旧机制：设置时爬虫关闭时按天数清理日志文件；未设置时不清理（日志保留只由轮转份数决定） |  |

### 9.3 内存监控

| 配置项 | 默认值 | 类型 | 约束 | 说明 | 引入版本 |
|---|---|---|---|---|---|
| `MEMORY_MONITOR_ENABLED` | `False` | bool |  | **已弃用**（1.8，计划 2.0 删除；请改用 `EXTENSIONS`）。 旧开关：设为 True 时把 MemoryMonitorExtension 加入扩展（请改为写进 EXTENSIONS） |  |
| `MEMORY_MONITOR_INTERVAL` | `60` | int |  | 内存监控检查间隔（秒） |  |
| `MEMORY_WARNING_THRESHOLD` | `80.0` | float |  | 内存使用率警告阈值（百分比） |  |
| `MEMORY_CRITICAL_THRESHOLD` | `90.0` | float |  | 内存使用率严重阈值（百分比） |  |

### 9.4 MySQL 监控

| 配置项 | 默认值 | 类型 | 约束 | 说明 | 引入版本 |
|---|---|---|---|---|---|
| `MYSQL_MONITOR_ENABLED` | `False` | bool |  | **已弃用**（1.8，计划 2.0 删除；请改用 `EXTENSIONS`）。 旧开关：设为 True 时把 MySQLMonitorExtension 加入扩展（请改为写进 EXTENSIONS） |  |
| `MYSQL_MONITOR_INTERVAL` | `300` | int |  | MySQL 监控检查间隔（秒） |  |

### 9.5 Redis 监控

| 配置项 | 默认值 | 类型 | 约束 | 说明 | 引入版本 |
|---|---|---|---|---|---|
| `REDIS_MONITOR_ENABLED` | `False` | bool |  | **已弃用**（1.8，计划 2.0 删除；请改用 `EXTENSIONS`）。 旧开关：设为 True 时把 RedisMonitorExtension 加入扩展（请改为写进 EXTENSIONS） |  |
| `REDIS_MONITOR_INTERVAL` | `300` | int |  | Redis 监控检查间隔（秒） |  |

### 9.6 Eventloop Lag 探针

| 配置项 | 默认值 | 类型 | 约束 | 说明 | 引入版本 |
|---|---|---|---|---|---|
| `EVENTLOOP_LAG_PROBE_ENABLED` | `True` | bool |  | **已弃用**（1.8，计划 2.0 删除；请改用 `EXTENSIONS`）。 旧开关：设为 False 时不运行 EventloopLagProbe（请改为从 EXTENSIONS 中移除） |  |
| `EVENTLOOP_LAG_SAMPLE_INTERVAL` | `1.0` | float |  | 采样间隔（秒） |  |
| `EVENTLOOP_LAG_PUBLISH_INTERVAL` | `5.0` | float |  | 指标发布/告警检查间隔（秒） |  |
| `EVENTLOOP_LAG_WARN_THRESHOLD_MS` | `200` | int |  | P99 Lag >= 此值（毫秒）时开始计数 |  |
| `EVENTLOOP_LAG_WARN_CONSECUTIVE` | `3` | int |  | 连续 N 个发布周期都超阈值则打 WARN |  |

## 10. 扩展配置

| 配置项 | 默认值 | 类型 | 约束 | 说明 | 引入版本 |
|---|---|---|---|---|---|
| `EXTENSIONS` | `[…]`（5 项，见 default_settings.py） | dict/list |  | 扩展列表（也可写成 {路径: 优先级} 字典）；列入即启用 是否启用扩展只由本列表决定（SET-09）：监控类扩展不再另设 *_ENABLED 开关，需要时加入，例如 EXTENSIONS = ['crawlo.extensions.MemoryMonitorExtension']  # 与默认列表合并 可选：MemoryMonitorExtension / MySQLMonitorExtension / RedisMonitorExtension |  |

## 11. 通知系统配置

| 配置项 | 默认值 | 类型 | 约束 | 说明 | 引入版本 |
|---|---|---|---|---|---|
| `NOTIFICATION_ENABLED` | `False` | bool |  | 是否启用通知系统 |  |
| `NOTIFICATION_CHANNELS` | `[]` | list |  | 启用的通知渠道列表 |  |
| `NOTIFICATION_ALERT_CHANNELS` | `['dingtalk']` | list |  | 框架内置告警（Worker 心跳丢失、队列积压、事件循环延迟）发送的渠道列表（dingtalk / feishu / wecom / email / sms；EXT-08，此前固定为钉钉） |  |

### 钉钉

| 配置项 | 默认值 | 类型 | 约束 | 说明 | 引入版本 |
|---|---|---|---|---|---|
| `DINGTALK_WEBHOOK` | `''` | str |  | 钉钉机器人 Webhook 地址 |  |
| `DINGTALK_SECRET` | `''` | str |  | 钉钉机器人密钥（加签验证） |  |
| `DINGTALK_KEYWORDS` | `[]` | list |  | 钉钉机器人关键词列表 |  |
| `DINGTALK_AT_MOBILES` | `[]` | list |  | 需要 @ 的手机号列表 |  |
| `DINGTALK_AT_USERIDS` | `[]` | list |  | 需要 @ 的用户 ID 列表 |  |
| `DINGTALK_IS_AT_ALL` | `False` | bool |  | 是否 @ 所有人 |  |

### 飞书

| 配置项 | 默认值 | 类型 | 约束 | 说明 | 引入版本 |
|---|---|---|---|---|---|
| `FEISHU_WEBHOOK` | `''` | str |  | 飞书机器人 Webhook 地址 |  |
| `FEISHU_SECRET` | `''` | str |  | 飞书机器人密钥（验证） |  |
| `FEISHU_AT_USERS` | `[]` | list |  | 需要 @ 的用户 ID 列表 |  |
| `FEISHU_AT_MOBILE` | `[]` | list |  | 需要 @ 的手机号列表 |  |
| `FEISHU_IS_AT_ALL` | `False` | bool |  | 是否 @ 所有人 |  |

### 企业微信

| 配置项 | 默认值 | 类型 | 约束 | 说明 | 引入版本 |
|---|---|---|---|---|---|
| `WECOM_WEBHOOK` | `''` | str |  | 企业微信机器人 Webhook 地址 |  |
| `WECOM_SECRET` | `''` | str |  | 企业微信机器人密钥（验证） |  |
| `WECOM_AGENT_ID` | `''` | str |  | 企业微信应用 AgentId |  |
| `WECOM_AT_USERS` | `[]` | list |  | 需要 @ 的用户 ID 列表 |  |
| `WECOM_AT_MOBILE` | `[]` | list |  | 需要 @ 的手机号列表 |  |
| `WECOM_IS_AT_ALL` | `False` | bool |  | 是否 @ 所有人 |  |

## 12. 定时任务配置

```text
1.8 起定时任务配置改用 CRON_ 前缀（SET-09），与请求调度器的 SCHEDULER_* 区分；
旧名 SCHEDULER_ENABLED / SCHEDULER_JOBS 等作为别名继续生效并告警，计划 2.0 删除
```

### 基础配置

| 配置项 | 默认值 | 类型 | 约束 | 说明 | 引入版本 |
|---|---|---|---|---|---|
| `CRON_ENABLED` | `False` | bool |  | 是否启用定时任务 | 1.8.0 |
| `CRON_JOBS` | `[…]`（1 项，见 default_settings.py） | list |  | 定时任务配置列表 每个任务的字段： spider      爬虫名称（对应 spider 的 name 属性） cron        Cron 表达式（示例 '*/2 * * * *' 为每 2 分钟执行一次） enabled     任务启用状态 priority    任务优先级 max_retries 最大重试次数 retry_delay 重试延迟（秒） timeout     单次运行超时（秒，可选；未设置时用 CRON_JOB_TIMEOUT） args        本次运行的 settings 覆盖（dict，键为配置名，如 {'CONCURRENCY': 4}），作为 process.crawl(settings=...) 传入； 不是爬虫参数；不读取 kwargs 字段 | 1.8.0 |
| `CRON_CHECK_INTERVAL` | `1` | int |  | 定时任务检查间隔（秒） | 1.8.0 |
| `CRON_MAX_CONCURRENT` | `3` | int |  | 爬虫实例最大并发数（同时运行的不同爬虫数量，非单个爬虫内部并发） | 1.8.0 |
| `CRON_JOB_TIMEOUT` | `7200` | int |  | 单个任务超时时间（秒），长任务请调大 首次运行与每次重试各自计时；超时后爬虫以 shutdown 结束（取消在途请求）， 超时计为一次失败，按 max_retries 重试 | 1.8.0 |
| `SCHEDULER_GRACEFUL_SHUTDOWN_TIMEOUT` | `60` | int |  | 定时任务守护进程停止时等待运行中任务完成的时长（秒） 守护进程（crawlo schedule）收到 SIGINT / SIGTERM 后不再调度新任务； 运行中的任务超过这个时长仍未完成时，爬虫以 shutdown 结束（取消在途请求； 启用检查点且 CHECKPOINT_SAVE_ON_SIGNAL = True 时保存检查点），随后清理连接池并退出； 再次发送信号立即强制退出（退出码 1）。 集群 Worker 的优雅关闭见 CLUSTER_GRACEFUL_SHUTDOWN_TIMEOUT |  |

### 资源监控

| 配置项 | 默认值 | 类型 | 约束 | 说明 | 引入版本 |
|---|---|---|---|---|---|
| `CRON_RESOURCE_MONITOR_ENABLED` | `True` | bool |  | 是否启用资源监控 | 1.8.0 |
| `CRON_RESOURCE_CHECK_INTERVAL` | `300` | int |  | 资源检查间隔（秒） | 1.8.0 |
| `CRON_RESOURCE_LEAK_THRESHOLD` | `3600` | int |  | 资源泄露检测阈值（秒） | 1.8.0 |

### 旧名（别名）

| 配置项 | 默认值 | 类型 | 约束 | 说明 | 引入版本 |
|---|---|---|---|---|---|
| `SCHEDULER_ENABLED` | — | — |  | **已弃用**（1.8，计划 2.0 删除；旧名，值转交给 `CRON_ENABLED`）。 旧名 |  |
| `SCHEDULER_JOBS` | — | — |  | **已弃用**（1.8，计划 2.0 删除；旧名，值转交给 `CRON_JOBS`）。 旧名 |  |
| `SCHEDULER_CHECK_INTERVAL` | — | — |  | **已弃用**（1.8，计划 2.0 删除；旧名，值转交给 `CRON_CHECK_INTERVAL`）。 旧名 |  |
| `SCHEDULER_MAX_CONCURRENT` | — | — |  | **已弃用**（1.8，计划 2.0 删除；旧名，值转交给 `CRON_MAX_CONCURRENT`）。 旧名 |  |
| `SCHEDULER_JOB_TIMEOUT` | — | — |  | **已弃用**（1.8，计划 2.0 删除；旧名，值转交给 `CRON_JOB_TIMEOUT`）。 旧名 |  |
| `SCHEDULER_RESOURCE_MONITOR_ENABLED` | — | — |  | **已弃用**（1.8，计划 2.0 删除；旧名，值转交给 `CRON_RESOURCE_MONITOR_ENABLED`）。 旧名 |  |
| `SCHEDULER_RESOURCE_CHECK_INTERVAL` | — | — |  | **已弃用**（1.8，计划 2.0 删除；旧名，值转交给 `CRON_RESOURCE_CHECK_INTERVAL`）。 旧名 |  |
| `SCHEDULER_RESOURCE_LEAK_THRESHOLD` | — | — |  | **已弃用**（1.8，计划 2.0 删除；旧名，值转交给 `CRON_RESOURCE_LEAK_THRESHOLD`）。 旧名 |  |

### 高级配置

| 配置项 | 默认值 | 类型 | 约束 | 说明 | 引入版本 |
|---|---|---|---|---|---|
| `SCHEDULER_TASK_CLEANUP_INTERVAL` | `60` | int |  | **不生效**（框架不读取）。 任务清理间隔（秒） |  |
| `SCHEDULER_STATS_LOGGING_INTERVAL` | `300` | int |  | **不生效**（框架不读取）。 统计信息记录间隔（秒） |  |
| `SCHEDULER_ERROR_RETRY_DELAY` | `30` | int |  | **不生效**（框架不读取）。 错误重试延迟（秒） |  |
| `SCHEDULER_ERROR_LOG_RETENTION_DAYS` | `30` | int |  | **不生效**（框架不读取）。 错误日志保留天数 |  |
| `SCHEDULER_STATS_RETENTION_HOURS` | `24` | int |  | **不生效**（框架不读取）。 统计信息保留小时数 |  |
| `SCHEDULER_HEARTBEAT_INTERVAL` | `10` | int |  | **不生效**（框架不读取，请改用 `CLUSTER_HEARTBEAT_INTERVAL`）。 心跳间隔（秒） |  |
| `SCHEDULER_RESOURCE_CLEANUP_ON_STOP` | `True` | bool |  | **不生效**（框架不读取）。 停止时是否清理资源 |  |
| `SCHEDULER_MAX_RESOURCE_AGE` | `7200` | int |  | **不生效**（框架不读取）。 资源最大存活时间（秒） |  |

## 13. 自适应选择器配置

```text
当网站改版导致选择器失效时自动重新定位元素（选择器自愈）
使用方式：items = response.css('.product', adaptive=True)
```

| 配置项 | 默认值 | 类型 | 约束 | 说明 | 引入版本 |
|---|---|---|---|---|---|
| `ADAPTIVE_STORAGE_BACKEND` | `'sqlite'` | str |  | 存储后端：sqlite（单机）\| redis（分布式） |  |
| `ADAPTIVE_SQLITE_PATH` | `''` | str |  | SQLite 数据库路径；留空时为 ~/.crawlo/adaptive/<PROJECT_NAME>.db（当前目录已有 1.8 之前的 adaptive_fingerprints.db 时继续使用它） |  |
| `ADAPTIVE_SIMILARITY_THRESHOLD` | `30.0` | float | 0 – 100 | 最低相似度阈值（0-100），低于此值的匹配将被丢弃 |  |
| `ADAPTIVE_MAX_FINGERPRINT_ELEMENTS` | `10` | int |  | 每个选择器最多保存的元素指纹数 |  |

## 14. 检查点持久化配置

```text
收到 SIGINT（Ctrl+C）或 SIGTERM 优雅关闭时保存检查点，下次运行从断点续爬
保存内容：待处理请求 + 去重指纹（内存过滤器）+ 统计信息；进程崩溃时不会保存
检查点默认关闭，两项都需在 settings.py 显式开启：
  CHECKPOINT_ENABLED = True              # 启用检查点（启动时自动恢复）
  CHECKPOINT_SAVE_ON_SIGNAL = True       # 收到 SIGINT / SIGTERM 时保存
命令行控制：
  crawlo run myspider                    # 若 CHECKPOINT_ENABLED=True，自动恢复检查点
  crawlo run myspider --fresh            # 删除检查点后从头开始（--no-resume 同义）
  crawlo run myspider --clean-checkpoint # 删除检查点并提示，从头开始
```

| 配置项 | 默认值 | 类型 | 约束 | 说明 | 引入版本 |
|---|---|---|---|---|---|
| `CHECKPOINT_ENABLED` | `False` | bool |  | 是否启用检查点功能（默认关闭） |  |
| `CHECKPOINT_STORAGE` | `'json'` | str | `json` \| `sqlite` | 存储后端：json \| sqlite |  |
| `CHECKPOINT_DIR` | `None` | — |  | 存储根目录（默认为当前工作目录下的 .checkpoints）；检查点文件为 {CHECKPOINT_DIR}/{PROJECT_NAME}/{spider}.json（sqlite 为 .db） |  |
| `CHECKPOINT_SAVE_ON_SIGNAL` | `False` | bool |  | 收到 SIGINT（Ctrl+C）或 SIGTERM 时是否保存检查点（默认 False；需与 CHECKPOINT_ENABLED = True 同时设置，否则关闭时不保存） |  |
| `CHECKPOINT_RESTORE_STATS` | `False` | bool |  | 断点续爬时把检查点中的计数类统计累加回本次统计（CKPT-02；默认关闭，统计只反映本次运行） | 1.8.0 |

## 附录：无默认值的配置

```text
以下配置框架会读取，但没有默认值（读取处各自回退），不生成到 default_settings.py；
登记在此是为了让配置校验把它们视为已知配置（不误报拼写错误）。
```

| 配置项 | 默认值 | 类型 | 约束 | 说明 | 引入版本 |
|---|---|---|---|---|---|
| `ALLOWED_RESPONSE_CODES` | — | — |  | ResponseFilterMiddleware 额外放行的状态码列表 |  |
| `DENIED_RESPONSE_CODES` | — | — |  | ResponseFilterMiddleware 额外拒绝的状态码列表 |  |
| `ATTACHMENT_DOWNLOAD_DIR` | — | — |  | 附件下载目录（未设置时为 './attachments'） |  |
| `ATTACHMENT_ALLOWED_EXTENSIONS` | — | — |  | 允许下载的附件扩展名列表 |  |
| `ATTACHMENT_CREATE_DIRS` | — | — |  | 是否自动创建附件目录（未设置时为 True） |  |
| `ATTACHMENT_MAX_FILE_SIZE` | — | — |  | 附件最大字节数（未设置时为 50 MB） |  |
| `ATTACHMENT_RENAME_DUPLICATES` | — | — |  | 重名附件是否自动重命名（未设置时为 True） |  |
| `ATTACHMENT_VERIFY_CONTENT_TYPE` | — | — |  | 是否校验附件 Content-Type（未设置时为 True） |  |
| `CRAWLO_MODE` | — | — |  | 仅作为环境变量生效（覆盖 RUN_MODE 默认值）；写在 settings 中无效 |  |
| `CRAWLO_REDIS_URL` | — | — |  | 仅作为环境变量生效（crawlo 命令行的 Redis 地址） |  |
| `CSV_EXTRASACTION` | — | — |  | CsvPipeline 遇到表头外字段时的处理（未设置时为 'ignore'） |  |
| `CSV_FIELDNAMES` | — | — |  | CsvPipeline 表头字段顺序（未设置时取第一条数据项的字段） |  |
| `DEDUP_DEBUG` | — | — |  | 去重管道调试日志（未设置时为 False） |  |
| `DOWNLOADER_TYPE` | — | — |  | 下载器类型简写（如 'httpx'），优先于 DOWNLOADER |  |
| `DOWNLOAD_DELAY_OVERRIDES` | — | — |  | 按域名覆盖下载延迟：{域名: 秒} |  |
| `EMAIL_HOST` | — | — |  | 邮件通知：SMTP 服务器 |  |
| `EMAIL_PORT` | — | — |  | 邮件通知：SMTP 端口（未设置时为 587） |  |
| `EMAIL_USERNAME` | — | — |  | 邮件通知：SMTP 用户名 |  |
| `EMAIL_PASSWORD` | — | — |  | 邮件通知：SMTP 密码 |  |
| `EMAIL_FROM` | — | — |  | 邮件通知：发件人（未设置时为 EMAIL_USERNAME） |  |
| `EMAIL_TO` | — | — |  | 邮件通知：收件人列表 |  |
| `EMAIL_USE_TLS` | — | — |  | 邮件通知：是否使用 TLS（未设置时为 True） |  |
| `ENGINE_DISPATCHER_CLASS` | — | — |  | 新运行时的分发器类路径（测试 / 扩展用） |  |
| `EXTENSIONS_STRICT` | — | — |  | 扩展路径无法解析时是否报错（未设置时为 False，只告警） |  |
| `HOST` | — | — |  | 集群节点注册的主机名（未设置时为 'localhost'） |  |
| `LOG_DIR` | — | — |  | LOG_FILE 未设置时的日志目录（未设置时为 'logs'） |  |
| `LOG_ENABLE_CUSTOM` | — | — |  | 是否启用 CustomLoggerExtension 的自定义日志 |  |
| `LOG_LEVEL_NUM` | — | — |  | Redis 去重过滤器的日志级别数值（未设置时为 20 = INFO） |  |
| `LOG_LEVELS` | — | — |  | 按模块设置日志级别：{'模块名': 'DEBUG'} |  |
| `LOG_CONSOLE_ENABLED` | — | — |  | 是否输出到控制台（未设置时为 True） |  |
| `LOG_FILE_ENABLED` | — | — |  | 是否写日志文件（未设置时为 True） |  |
| `LOG_CONSOLE_LEVEL` | — | — |  | 控制台单独的日志级别（未设置时同 LOG_LEVEL） |  |
| `LOG_FILE_LEVEL` | — | — |  | 日志文件单独的日志级别（未设置时同 LOG_LEVEL） |  |
| `LOG_INCLUDE_THREAD_ID` | — | — |  | 日志中是否包含线程 ID |  |
| `LOG_INCLUDE_PROCESS_ID` | — | — |  | 日志中是否包含进程 ID |  |
| `LOG_INCLUDE_MODULE_PATH` | — | — |  | 日志中是否包含模块路径 |  |
| `MEMORY_FILTER_MAX_CAPACITY` | — | — |  | MemoryFilter 指纹容量上限（未设置时为 1000000） |  |
| `MEMORY_FILTER_CLEANUP_THRESHOLD` | — | — |  | MemoryFilter 清理阈值比例（未设置时为 0.8） |  |
| `MEMORY_LEAK_THRESHOLD_MB` | — | — |  | 内存监控：判定疑似泄漏的增长阈值（MB） |  |
| `MEMORY_MIN_TREND_POINTS` | — | — |  | 内存监控：趋势判断所需的最少采样点 |  |
| `MEMORY_STABLE_THRESHOLD_PCT` | — | — |  | 内存监控：判定稳定的波动百分比 |  |
| `MONGO_DATABASE` | — | — |  | MONGO_DB 的旧名（MONGO_DB 未设置时读取） |  |
| `PIPELINE_BATCH_SIZE` | — | — |  | 通用批量管道的批量大小（未设置时为 100） |  |
| `PIPELINE_USE_BATCH` | — | — |  | 通用批量管道是否启用批量（未设置时为 False） |  |
| `PLAYWRIGHT_PROXY` | — | — |  | Playwright 下载器代理（Context 级；不回退 BROWSER_PROXY，请求的 request.proxy 变化时重建 Context） |  |
| `PROCESSOR_BATCH_SIZE` | — | — |  | Processor 批处理大小（未设置时为 10） |  |
| `PROCESSOR_TIMEOUT` | — | — |  | Processor 批处理等待超时（秒，未设置时为 1.0） |  |
| `REDIS_USERNAME` | — | — |  | **已弃用**（1.8，计划 2.0 删除；旧名，值转交给 `REDIS_USER`）。 REDIS_USER 的旧别名 |  |
| `REQUEST_DIR` | — | — |  | MemoryFileFilter 指纹文件目录 |  |
| `REQUEST_RECORDER_ENABLED` | — | — |  | 是否启用请求记录扩展（未设置时为 False） |  |
| `REQUEST_RECORDER_OUTPUT_DIR` | — | — |  | 请求记录输出目录（未设置时为 'requests_log'） |  |
| `REQUEST_RECORDER_MAX_FILE_SIZE` | — | — |  | 请求记录单文件最大字节数（未设置时为 10 MB） |  |
| `SCHEDULER_QUEUE_NAME` | — | — |  | 请求队列名（未设置时为 crawlo:{PROJECT_NAME}:queue:requests） |  |
| `SMS_PROVIDER` | — | — |  | 短信通知：服务商 |  |
| `SMS_ACCESS_KEY_ID` | — | — |  | 短信通知：AccessKey ID |  |
| `SMS_ACCESS_KEY_SECRET` | — | — |  | 短信通知：AccessKey Secret |  |
| `SMS_SIGN_NAME` | — | — |  | 短信通知：签名 |  |
| `SMS_TEMPLATE_CODE` | — | — |  | 短信通知：模板编号 |  |
| `SMS_PHONE_NUMBERS` | — | — |  | 短信通知：接收号码列表 |  |
| `SPIDER_BATCH_SIZE` | — | — |  | start_requests 每批产出的请求数（未设置时为 0 = 不分批） |  |
| `SPIDER_NAME` | — | — |  | 当前爬虫名（框架运行时写入） |  |
| `STATS_FILE` | — | — |  | STATS_BACKEND='file' 时的统计文件路径（未设置时为 'stats.json'） |  |
| `STATS_REDIS_KEY` | — | — |  | STATS_BACKEND='redis' 时的统计键（未设置时为 'crawlo:stats'） |  |
| `STATS_REDIS_EXPIRE` | — | — |  | STATS_BACKEND='redis' 时统计键的过期秒数（未设置时为 0 = 不过期） |  |
| `STATS_REDIS_FLUSH_INTERVAL` | — | — |  | STATS_BACKEND='redis' 时本地累计的计数写入 Redis 的最长间隔秒数（未设置时为 5.0；0 = 只在关闭时写入） | 1.8.0 |
| `USER_AGENT_ROTATION` | — | — |  | 是否轮换 User-Agent（未设置时为 False） |  |
| `USER_AGENT_TYPE` | — | — |  | 轮换 User-Agent 的设备类型：desktop \| mobile \| all（未设置时为 'desktop'） |  |
| `WORKER_ID` | — | — |  | Worker 标识（分布式，框架运行时写入） |  |
