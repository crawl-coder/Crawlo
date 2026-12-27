# Crawlo 分布式架构设计文档

> 本文是分布式模式的总览，描述 1.8 的实现（新运行时 `crawlo/core/runtime/` + `ClusterNode`）。
> 各部分的详细规则见：
>
> - [分布式 Worker 生命周期](concepts/distributed-worker-lifecycle.md)：ClusterNode、启动、leader 与协调退出、关闭
> - [分布式可靠性与故障恢复](concepts/distributed-reliability.md)：至少一次投递、failover、回收路径、网络分区
> - [队列后端与投递语义](concepts/queues.md)：Stream 的确认、重投、死信与容量控制
> - [并发与限流模型](concepts/concurrency.md)：每 worker 的限流与分布式全局限速
> - [Redis Key 说明](concepts/redis-keys.md)：全部键名与类型

---

## 目录

- [1. 架构概览](#1-架构概览)
- [2. 任务生命周期](#2-任务生命周期)
- [3. 协调退出](#3-协调退出)
- [4. 控制与动态配置](#4-控制与动态配置)
- [5. 配置参考](#5-配置参考)

---

## 1. 架构概览

### 设计原则

Crawlo 分布式采用 **对等 worker + Redis 集中存储**：

- 所有 worker 对等，从同一个 Redis Stream 消费组竞争任务；worker 之间不直接通信；
- 队列、去重、注册表、心跳、锁、控制状态全部在 Redis 中；
- 唯一的特殊角色是 **leader**（持有 `lock:leader` 的 worker），负责 failover 检测与协调退出，
  锁过期后由其他 worker 自动接任；另有一个 **种子锁**持有者负责运行 `start_requests`。

### 激活条件

```python
RUN_MODE = 'distributed'
```

`RUN_MODE='distributed'` 的预设会把未显式设置的 `QUEUE_TYPE` 设为 `'redis_stream'`、`FILTER_CLASS` 设为
`AioRedisFilter`、`DEFAULT_DEDUP_PIPELINE` 设为 `RedisDedupPipeline`；显式写 `QUEUE_TYPE='redis'` 时自动升级为 Stream。
只有 `RUN_MODE='distributed'` 且队列为 Redis 时才启用集群组件（`ClusterNode`）——`RUN_MODE='auto'` 加
`QUEUE_TYPE='redis_stream'` **不会**启用注册、ACK 与故障回收。Redis 不可用时启动失败，不会降级为内存队列。

### 组成

```
┌──────────────────────────────────── Redis ────────────────────────────────────┐
│ stream:tasks / stream:tasks:high（消费组 group:workers）   stream:failed（死信） │
│ dedup:request / dedup:item                                                     │
│ registry:workers / registry:heartbeats   lock:leader   seed:generator           │
│ control:state + Pub/Sub control / config   config:*   rate:{domain}（令牌桶）   │
└────────────────────────────────────────────────────────────────────────────────┘
        ▲ XREADGROUP / XACK / NACK            ▲ 心跳 / 锁 / 控制
        │                                     │
┌───────┴───────────────── 每个 worker 进程 ───┴────────────────────────────────┐
│ 新运行时：SeedFeeder → RequestSink → Scheduler(RedisStreamQueue + AioRedisFilter) │
│          RuntimeDispatcher → Limiter → MiddlewareManager → Downloader             │
│          → callback / errback → OutputHandler（子请求入队、Item 进管道）→ ACK      │
│ ClusterNode（engine._cluster_node）：                                             │
│          WorkerRegistry、HeartbeatDaemon、FailoverManager、DistributedLock、       │
│          ClusterMessenger、DynamicConfig、DistributedRateLimiter（可选）           │
└──────────────────────────────────────────────────────────────────────────────────┘
```

`ClusterNode`（`crawlo/core/cluster_node.py`）承担 worker 的全部集群职责，引擎以组合方式持有、只经
`EngineHooks` 交互。1.7 的 `ClusterMixin`（4 个子 Mixin）与 `DistributedCoordinator` 已并入 ClusterNode，
旧名只作弃用转发保留到 2.0，见[迁移指南](migration/1.7-to-1.8.md)。

### 核心特性

| 特性 | 说明 |
|---|---|
| 至少一次投递 | Stream + 消费组：成功 XACK + XDEL，失败按错误分类 NACK（重投或进死信） |
| 双流优先级 | 用户优先级 ≥ `STREAM_HIGH_PRIORITY_THRESHOLD`（默认 100）进 `stream:tasks:high`，其余进 `stream:tasks`；先读高优流 |
| 单一种子生成者 | 种子锁 `seed:generator`：只有一个 worker 运行 `start_requests`，其余只消费；可随时加入新 worker；种子 worker 生成完之前退出时，其他 worker 在锁失效后接手（已抓过的种子由去重过滤） |
| 两阶段故障检测 | 心跳超时 → suspect → 30 秒后再次确认 → 只回收死亡 worker 自己 consumer 的 PEL |
| 三条回收路径 | 启动孤儿回收、failover、空闲主动扫描，共用 `RedisStreamQueue.recover_pending`（每条消息一个 Lua：XCLAIM + XACK/XDEL + XADD） |
| 协调退出 | leader 确认种子耗尽、队列为空、所有 worker 无在途请求后把 `control:state` 设为 `shutdown` |
| 持久化控制状态 | `control:state` 为准，Pub/Sub 用于即时通知；兜底轮询间隔 `CLUSTER_CONTROL_POLL_INTERVAL` |
| 全局限速（可选） | `DISTRIBUTED_RATE_LIMIT_ENABLED=True` 时按域名的 Redis 令牌桶在所有 worker 间限速 |

### Redis 版本要求

| 需求 | 版本 | 说明 |
|---|---|---|
| 最低版本 | Redis 5.0+ | Stream 与消费组（XADD / XREADGROUP / XACK / XCLAIM / XPENDING） |
| 推荐版本 | Redis 7+ | 生产环境用当前稳定版（如 `redis:7-alpine`） |

故障回收不依赖 `XAUTOCLAIM`：它跨所有 consumer 回收，无法只回收死亡 worker 的消息。三条回收路径都用
XPENDING（扩展形式）列出候选、在 Python 侧按 idle 过滤，再逐条 XCLAIM，因此 5.0 与 7.x 的行为相同。
生产环境的高可用见 [Redis 高可用](deployment/redis-ha.md)（`REDIS_SENTINEL_URLS` / `REDIS_CLUSTER_ENABLED`）。

---

## 2. 任务生命周期

```
抢到种子锁的 worker：start_requests ──SeedFeeder（种子水位）──┐
任意 worker：callback / errback 产出的子请求 ─────────────────┤
                                                              ▼
                RequestSink → Scheduler：AioRedisFilter（SADD dedup:request）→ 已存在则丢弃
                                                              │ 新请求
                                                              ▼
                RedisStreamQueue.put：用户优先级 ≥ 阈值 → XADD stream:tasks:high
                                      否则             → XADD stream:tasks
                                                              │
                ┌─────────────────────────────────────────────┴───────────┐
                ▼                                                         ▼
     worker A：XREADGROUP 批量读取（先高优流后普通流）           worker B：同左
     消息进入本 consumer 的 PEL，回执为 "<流名>|<消息 ID>"
                │
                ▼
     RuntimeDispatcher → run_one：Limiter → 中间件 → 下载 → callback / errback
                │
                ▼
     ClusterNode.ack：
       成功 / 有意放弃（IgnoreRequestError、callback 异常等） → Lua：XACK + XDEL
       下载失败（可重试）                                  → Lua：XACK + XDEL + XADD（retry_count + 1）
       达到 STREAM_DELIVERY_COUNT_LIMIT                    → 转入 stream:failed
```

要点：

- **批量读取、PEL 有上限**（PERF-04，1.8.2）：一次 `XREADGROUP` 读取的条数按就绪窗口空位计算，单个 worker 的 PEL
  不超过 `2 × CONCURRENCY`（在途 + 本地等待 + 本地缓冲）；下载槽全占用时等窗口空出一半并发再读，队列读空后
  转入阻塞读取等待新消息，不再空轮询。本地缓冲中已读到、尚未处理的消息在 worker 退出时不确认，留在 PEL 由回收机制重新投递。
- **去重在入队时**：同一指纹只入队一次；它不能防止同一条消息被重新投递后重复执行，幂等建议见
  [分布式可靠性 · 重复处理与幂等](concepts/distributed-reliability.md#3-重复处理与幂等)。
- **容量只约束种子**：`SCHEDULER_MAX_QUEUE_SIZE`（默认 50000）与 `SEED_QUEUE_WATERMARK` 按全局 Stream 积压控制种子生成，
  子请求不阻塞，见[队列后端 · 容量控制](concepts/queues.md#4-容量控制队列上限与种子水位)。
- **主流不裁剪**：主流里只剩未投递或未确认的消息，默认不按 `STREAM_MAX_LENGTH` 裁剪（`LEGACY_STREAM_TRIM_UNACKED=True` 恢复 1.7 的裁剪）。
- **每次重新投递都会重新执行整个请求**；请求结果与 ACK / NACK 的完整对应关系见
  [队列后端 · Stream 的确认、重投与回收](concepts/queues.md#3-stream-的确认重投与回收)。
- **崩溃 worker 的消息**：由 leader 的 failover、其他 worker 的空闲扫描或下次启动的孤儿回收重新入队，
  见[分布式可靠性 · 故障检测与任务回收](concepts/distributed-reliability.md#2-故障检测与任务回收)。

---

## 3. 协调退出

每个 worker 都运行维护循环，只有持有 `lock:leader`（TTL = 2 × `CLUSTER_HEARTBEAT_INTERVAL`）的 worker 执行维护。
`DISTRIBUTED_COORDINATED_SHUTDOWN_ENABLED=True`（默认）时，leader 每 10 秒检查一次：

1. 本 worker 的种子已生成完毕，且集群种子已全部生成（种子完成标记 `seed:done` 已写入）；
2. 队列为空、本 worker 无在途请求，2 秒后再确认一次队列为空；
3. 注册表中其他活跃 worker 的心跳都报告在途请求数为 0。

条件满足且仍持有 leader 锁时，leader 把 `control:state` 设为 `shutdown` 并退出；其他 worker 经 Pub/Sub（启用
`DYNAMIC_CONFIG_ENABLED` 时）或兜底轮询读到后退出。兜底：每个 worker 连续空闲 `DISTRIBUTED_WORKER_IDLE_TIMEOUT`
秒（默认 120，0 = 不按空闲退出）后自行退出。

worker 关闭时先把注册表状态标为 `stopping`（failover 不回收它），停止心跳与消息监听，释放 leader 锁与种子锁，
等待在途请求至多 `CLUSTER_GRACEFUL_SHUTDOWN_TIMEOUT` 秒，最后注销。未确认的消息留在 PEL 中，由其他 worker 回收。

完整流程见[分布式 Worker 生命周期](concepts/distributed-worker-lifecycle.md#4-维护循环leaderfailover-与协调退出)。

---

## 4. 控制与动态配置

### 控制命令

| 命令行 | API（`crawlo.cluster.DynamicConfig`） | Redis 操作 | 效果 |
|---|---|---|---|
| `crawlo cluster pause <project> <spider>` | `pause_spider()` | `SET control:state paused` | 所有 worker 停止出队，在途请求继续完成 |
| `crawlo cluster resume ...` | `resume_spider()` | `SET control:state running` | 恢复出队 |
| `crawlo cluster shutdown ...` | `shutdown_cluster()` | `SET control:state shutdown`（默认另删 `lock:leader`） | 所有 worker 优雅退出，关闭原因为 `shutdown` |
| `crawlo cluster state ...` | `get_control_state()` | `GET control:state` | 查看状态与注册表摘要 |
| `crawlo cluster reset ...` | — | 重置 `control:state` 并删除 `lock:leader` | 清除上一轮残留状态 |

`DynamicConfig` 以 `enabled=True` 构造并带 `ClusterMessenger` 时，还会在 `control` 频道发布对应消息，
worker 收到后即时生效；命令行 `pause` / `resume` / `shutdown` 都这样构造，在线 worker 即时生效，
错过消息的 worker 在下一次兜底轮询时生效（`CLUSTER_CONTROL_POLL_INTERVAL`，默认 5 秒）。

> `crawlo cluster shutdown` 默认附带清理，只删除 leader 锁；`--no-cleanup` 连 leader 锁也保留。两种情况下
> `control:state` 都保持 `shutdown`，dedup / registry / stream 数据都保留。worker 全部退出后，下次启动时由
> `CLUSTER_AUTO_CLEAR_SHUTDOWN_ON_START`（默认 True，注册表中没有其他活跃 worker 时）自动重置为 `running`，
> 也可以执行 `crawlo cluster reset` 手动重置。

### 运行时配置

| 配置 | API | 持久化 Key | 生效方式 |
|---|---|---|---|
| 域名限速 | `set_rate_limit(domain, rate, capacity)` | `config:rate_limits`（HASH） | `config` 频道 `rate_limit` 消息，需要启用分布式全局限速 |
| 追加种子 URL | `add_seed_urls(urls)` | `config:seed_urls`（LIST） | `config` 频道 `seed_urls` 消息，收到的 worker 取出并入队 |
| 并发度 | `set_concurrency(worker_id, n)` | `config:concurrency`（HASH） | 只写入，框架不读取 |

运行时配置依赖 Pub/Sub 消息，只在发布方的 `DynamicConfig` 启用（`DYNAMIC_CONFIG_ENABLED=True` 或手动 `enabled=True`）时生效。

---

## 5. 配置参考

完整列表与说明见[配置参考](reference/settings.md)。

### 5.1 核心配置

| 配置项 | 默认值 | 说明 |
|---|---|---|
| `RUN_MODE` | `'standalone'` | 设为 `'distributed'` 启用分布式（也可用环境变量 `CRAWLO_MODE`） |
| `QUEUE_TYPE` | `'auto'` | 分布式预设为 `'redis_stream'`，一般无需设置 |
| `CONCURRENCY` | `8` | 每个 worker 的并发请求数 |
| `DOWNLOAD_DELAY` | `0.5` | 同域名请求间隔（秒），每个 worker 各自生效 |
| `REDIS_URL` / `REDIS_HOST` / `REDIS_PORT` / `REDIS_USER` / `REDIS_PASSWORD` / `REDIS_DB` | — | Redis 连接；`REDIS_URL` 优先 |

### 5.2 集群

| 配置项 | 默认值 | 说明 |
|---|---|---|
| `CLUSTER_HEARTBEAT_INTERVAL` | `15` | 心跳间隔（秒）；leader 锁 TTL 为其 2 倍 |
| `CLUSTER_WORKER_TIMEOUT` | `90` | 心跳超过该时长视为疑似死亡 |
| `CLUSTER_FAILOVER_CHECK_INTERVAL` | `15` | failover 检测间隔（秒） |
| `CLUSTER_GRACEFUL_SHUTDOWN_TIMEOUT` | `30` | 关闭时等待在途请求的上限（秒） |
| `CLUSTER_CONTROL_POLL_INTERVAL` | `5.0` | `control:state` 兜底轮询间隔（秒）；0 = 每轮主循环都读 |
| `CLUSTER_AUTO_CLEAR_SHUTDOWN_ON_START` | `True` | 启动时注册表为空则清除上一轮残留的 `shutdown` |
| `DISTRIBUTED_COORDINATED_SHUTDOWN_ENABLED` | `True` | leader 协调整个集群退出 |
| `DISTRIBUTED_WORKER_IDLE_TIMEOUT` | `120` | 本 worker 连续空闲多久后退出；0 = 不按空闲退出 |
| `DISTRIBUTED_IDLE_XCLAIM_SCAN_INTERVAL` / `_MIN_IDLE` / `_BATCH` | `15` / `120` / `200` | 空闲主动回收的周期、最小 idle 秒数与每轮条数 |
| `DYNAMIC_CONFIG_ENABLED` | `False` | 本 worker 的 `DynamicConfig` 是否发布 Pub/Sub 消息 |
| `CLUSTER_CLEANUP_ON_SHUTDOWN` | `True` | **不生效**（框架不读取） |

### 5.3 Stream 队列

| 配置项 | 默认值 | 说明 |
|---|---|---|
| `STREAM_DELIVERY_COUNT_LIMIT` | `5` | 一条消息的最大投递次数，超过进死信 |
| `STREAM_HIGH_PRIORITY_THRESHOLD` | `100` | 用户优先级 ≥ 该值的请求进高优流 |
| `STREAM_PRIORITY_ENABLED` | `True` | False 时只用一个流 |
| `STREAM_MAX_LENGTH` | `100000` | 死信流按其 1/10 裁剪；主流默认不裁剪（见 `LEGACY_STREAM_TRIM_UNACKED`） |
| `STREAM_BLOCK_TIMEOUT` | `5000` | XREADGROUP 阻塞超时（毫秒） |
| `STREAM_SERIALIZATION_FORMAT` | `'json'` | Stream 消息序列化格式 |
| `STREAM_COMPACT` | `True` | 省略默认值字段，节省内存 |
| `SCHEDULER_MAX_QUEUE_SIZE` | `50000` | 队列硬上限（1.7 的 `REDIS_SCHEDULER_MAX_QUEUE_SIZE`，默认 100000） |
| `QUEUE_SERIALIZATION_COMPAT` | `'v2'` | 与 1.7 worker 混跑的滚动升级期间设为 `'v1'` |

### 5.4 分布式全局限速

| 配置项 | 默认值 | 说明 |
|---|---|---|
| `DISTRIBUTED_RATE_LIMIT_ENABLED` | `False` | 启用 Redis 令牌桶（`rate:{domain}`），所有 worker 共享域名配额 |
| `DISTRIBUTED_RATE_LIMIT_DEFAULT_RATE` | `0` | 每个域名的速率（req/s），0 = 不限 |
| `DISTRIBUTED_RATE_LIMIT_CAPACITY` | `10` | 令牌桶容量（允许的突发） |

> `PROGRESS_REPORT_INTERVAL` 不生效：`ProgressAggregator` 1.8 起不再默认创建。
