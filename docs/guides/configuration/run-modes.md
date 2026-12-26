# 三种部署模式详解

Crawlo 提供三种部署模式，覆盖从单机调试到生产级分布式爬取。模式由 `RUN_MODE` 决定，
切换模式无需修改爬虫代码。设计层面的说明见[三种部署模式详解（架构）](../../architecture-overview.md)。

## 模式对比

| 特性 | 单机 | 多进程共享队列 | 分布式 ⭐ |
|------|------|---------------|----------|
| **配置** | `RUN_MODE='standalone'`（默认） | `RUN_MODE='auto'` | `RUN_MODE='distributed'` |
| **队列** | 内存优先级队列 | Redis ZSET（Redis 不可达时退回内存） | Redis Stream + 消费组 |
| **去重** | 进程内 | Redis SET | Redis SET |
| **投递语义** | 进程内 | 至多一次（出队即完成） | 至少一次（ACK / NACK / 回收 / 死信） |
| **协调机制** | 无（单进程） | 竞争消费 | 注册心跳 + 种子锁 + leader（failover、协调退出） |
| **Redis** | ❌ 不需要 | 需要（不可达时退回内存） | ✅ 必需，不可用时启动失败 |
| **退出方式** | 种子耗尽、无在途请求且队列为空 | 每个进程各自判断后退出 | leader 确认全部空闲后协调退出；兜底为空闲超时 |
| **适用场景** | 开发调试、单机抓取 | 多进程分担，可接受崩溃时丢失在途请求 | 生产环境，可靠性要求高 |

> 三种模式的优先级含义一致：`Request(priority=...)` 数值越大越优先。差异在出队顺序细节
> （Stream 只分高优 / 普通两档），见[队列后端与投递语义](../../concepts/queues.md)。

`RUN_MODE` 的预设只填补未显式设置的 `QUEUE_TYPE` / `FILTER_CLASS` / `DEFAULT_DEDUP_PIPELINE`，一般只写 `RUN_MODE` 即可；
settings.py 中显式写出的这三项会保留（`LEGACY_RUN_MODE_OVERRIDES = True` 恢复 1.7 的无条件覆盖）。
命令行可临时覆盖：`crawlo run my_spider --mode distributed`；也可用环境变量 `CRAWLO_MODE`。

---

## 1. 单机模式

### 适用场景

- ✅ 本地开发调试、学习框架
- ✅ 单机抓取
- ✅ 不想安装 Redis

### 配置

```python
# settings.py
RUN_MODE = 'standalone'   # 默认值，可不写
CONCURRENCY = 8
DOWNLOAD_DELAY = 0.5
```

### 运行机制

```
start_requests → SeedFeeder → Scheduler(内存队列 + MemoryFilter)
  → RuntimeDispatcher → Limiter → 中间件 → Downloader → callback → Pipeline
```

- 队列：`SpiderPriorityQueue`（基于 `asyncio.PriorityQueue`），同优先级按入队顺序，支持按域名感知出队；
- 去重：`MemoryFilter`（进程内）；
- 种子耗尽、无在途请求且队列为空时自动退出。

### 注意事项

1. **内存占用**：等待中的请求都在内存中。`SCHEDULER_MAX_QUEUE_SIZE`（默认 50000）与 `SEED_QUEUE_WATERMARK`
   只节流种子；回调产出的子请求不受上限阻塞，"每页产出大量子请求"的爬虫可能超过上限（超过 2 倍时 WARNING），
   见[队列后端 · 容量控制](../../concepts/queues.md#4-容量控制队列上限与种子水位)。
2. **进程崩溃**：未开启检查点时，进程异常退出会丢失队列。需要续爬时设 `CHECKPOINT_ENABLED = True`。
3. **并发**：`CONCURRENCY` 由 Limiter 严格执行；同一域名还受 `CONCURRENCY_PER_DOMAIN` 与 `DOWNLOAD_DELAY` 约束，
   见[并发与限流模型](../../concepts/concurrency.md)。

---

## 2. 多进程共享队列模式

### 适用场景

- ✅ 多个进程（可在多台机器上）分担抓取
- ✅ 已有 Redis
- ✅ 能接受进程崩溃时丢失正在处理的请求

### 配置

```python
# settings.py
RUN_MODE = 'auto'
CONCURRENCY = 16

# Redis 配置
REDIS_HOST = 'localhost'
REDIS_PORT = 6379
```

### 运行机制

```
 ┌──────────────────────────┐
 │ Redis                    │
 │ ZSET 队列 + SET 去重      │
 └──────────────────────────┘
     ▲ 竞争出队    ▲ 共享去重
 ┌───┴──────┐  ┌───┴──────┐
 │ Worker 1 │..│ Worker N │
 └──────────┘  └──────────┘
```

启动时探测 Redis：可达时用 Redis ZSET 队列（`RedisPriorityQueue`）与 `AioRedisFilter`，否则退回内存队列与
`MemoryFilter`。多个进程从同一个 ZSET 竞争出队（Lua 原子弹出），进程之间不通信。

### 退出条件

每个进程独立判断：种子耗尽、无在途请求且队列为空 → 退出。进程之间不协调。

### 局限性

| 缺陷 | 影响 |
|------|------|
| 无 ACK | 进程在处理中崩溃时，已出队的请求丢失（队列中的请求仍在 Redis 中） |
| 无注册 / 心跳 / 故障转移 | 无法感知在线进程，也无人接管崩溃进程的请求 |
| 每个进程都运行 `start_requests` | 种子靠去重过滤避免重复入队 |
| 无集群控制 | 不能统一暂停、限速或停止 |

### 注意事项

1. **任务丢失风险**：请求出队即视为完成。需要"失败或崩溃后重投"时用分布式模式。
2. **各进程独立退出**：先跑完的进程先退出，队尾的请求集中到剩余进程上。建议各进程配置一致。
3. **Redis 故障**：运行中 Redis 不可用时出队报错、入队等待 Redis 恢复后重试；需要高可用时见 [Redis 高可用](../../deployment/redis-ha.md)。
4. **队列大小**：`SCHEDULER_MAX_QUEUE_SIZE` 按 `ZCARD` 节流种子；积压很大时关注 Redis 内存。

---

## 3. 分布式模式

### 适用场景

- ✅ 生产环境，任务可靠性要求高
- ✅ 需要自动故障转移、统一暂停 / 停止
- ✅ 多节点大规模抓取

### 配置

```python
# settings.py
RUN_MODE = 'distributed'   # 预设 QUEUE_TYPE='redis_stream'、AioRedisFilter、RedisDedupPipeline

# Redis 配置
REDIS_HOST = 'localhost'
REDIS_PORT = 6379

# 并发控制（每个 worker 各自生效）
CONCURRENCY = 16
DOWNLOAD_DELAY = 0.5

# 集群配置（以下为默认值，一般无需设置）
CLUSTER_HEARTBEAT_INTERVAL = 15                  # 心跳间隔（秒）
CLUSTER_WORKER_TIMEOUT = 90                      # 心跳超时（秒）
CLUSTER_FAILOVER_CHECK_INTERVAL = 15             # 故障检测间隔（秒）
DISTRIBUTED_COORDINATED_SHUTDOWN_ENABLED = True  # leader 协调退出
DISTRIBUTED_WORKER_IDLE_TIMEOUT = 120            # 连续空闲多久后退出（0 = 不按空闲退出）
```

### 运行机制

```
┌───────────────────────── Redis ─────────────────────────┐
│ Stream + 消费组 | 注册表 / 心跳 | 锁 | 去重 | 控制状态     │
└──────────────────────────────────────────────────────────┘
      ▲                  ▲                   ▲
   Worker 1           Worker 2            Worker N（各持有一个 ClusterNode）
```

#### 任务状态流转

```
XADD → XREADGROUP（进入 PEL）→ 处理
  → 成功：XACK + XDEL
  → 下载失败：NACK，重新入队（retry_count + 1）
  → 达到 STREAM_DELIVERY_COUNT_LIMIT（默认 5）：转入死信 stream:failed
  → worker 崩溃：未确认消息由 failover / 空闲扫描 / 启动孤儿回收重新入队
```

#### 核心能力

| 能力 | 实现方式 |
|------|---------|
| **ACK 确认** | Lua 原子 XACK + XDEL；失败按错误分类 NACK 重投或直接确认 |
| **节点注册** | `registry:workers`（HASH）+ `registry:heartbeats`（ZSET），心跳携带在途请求数 |
| **种子锁** | `seed:generator`：只有一个 worker 运行 `start_requests` |
| **故障转移** | 心跳超时 → suspect → 30 秒后再次确认 → 只回收死亡 worker 的 PEL |
| **leader** | `lock:leader`（SET NX PX + 持有者校验续期）：执行 failover 检测与协调退出 |
| **分布式限流** | `DISTRIBUTED_RATE_LIMIT_ENABLED = True` 时 Lua 令牌桶，跨 worker 共享域名配额 |
| **控制** | `crawlo cluster pause / resume / shutdown`，持久化 `control:state` + Pub/Sub |

### 退出方式

```
leader 每 10 秒检查：
  本 worker 的种子已生成完毕
  + 队列为空、本 worker 无在途请求（2 秒后再确认一次）
  + 其他 worker 的心跳都报告在途请求数为 0
  → 把 control:state 设为 shutdown → 各 worker 读到后优雅退出
```

兜底：每个 worker 连续空闲 `DISTRIBUTED_WORKER_IDLE_TIMEOUT` 秒（默认 120，设为 0 禁用）后自行退出。

### Redis Key 一览

`{ns}` = `crawlo:{PROJECT_NAME}:{爬虫名}`

| Key | 类型 | 用途 |
|-----|------|------|
| `{ns}:stream:tasks` / `{ns}:stream:tasks:high` | Stream | 普通 / 高优任务流 |
| `{ns}:stream:failed` | Stream | 死信流 |
| `{ns}:group:workers` | 消费组 | Consumer Group 名 |
| `{ns}:registry:workers` | HASH | worker 注册表 |
| `{ns}:registry:heartbeats` | ZSET | 心跳 |
| `{ns}:lock:leader` | STRING | leader 锁 |
| `{ns}:seed:generator` | STRING | 种子锁 |
| `{ns}:dedup:request` | SET | 请求去重 |
| `{ns}:dedup:item` | SET | 数据项去重 |
| `{ns}:control:state` | STRING | 控制状态 |

> 完整列表见：[Redis Key 说明](../../concepts/redis-keys.md)

### 5 Worker 测试结果

| Worker | 运行时长 | Item | Pages/min |
|--------|----------|:----:|:---------:|
| Worker 1 | 323s | 814 | 164 |
| Worker 2 | 317s | 800 | 161 |
| Worker 3 | 313s | 780 | 159 |
| Worker 4 | 308s | 790 | 160 |
| Worker 5 | 303s | 810 | 161 |
| **合计**| **~5.3min**| **3,994**| **avg 161**|

跨 5 个 Worker 零重复，leader 自动协调退出。

> 详细测试步骤见：[5 Worker 分布式测试](../distributed-test.md)

### 注意事项

1. **Redis 版本**：需要 Redis 5.0+（Stream 与消费组）。故障回收只用 XPENDING + XCLAIM，各版本行为一致；生产推荐 7.x。
2. **Redis 不可用**：分布式模式严格要求 Redis，启动时不可用会报错退出（不降级到内存）。运行中 Redis 短暂不可用或卡住时
   worker 告警并退避重试，不计入空闲超时；有在途请求时也不算空闲。回调产出的子请求入队失败时暂存在 worker 中，Redis 恢复后再入队，
   父请求在此之后才 ACK（等待期间收到停止信号则放弃，计入 `queue/put_failed`）。生产环境请用 Sentinel / Cluster，见 [Redis 高可用](../../deployment/redis-ha.md)。
3. **至少一次**：同一请求可能被执行多次（ACK 前崩溃、NACK 重投），存储端请做幂等，见
   [分布式可靠性](../../concepts/distributed-reliability.md#3-重复处理与幂等)。
4. **限速按 worker 生效**：`CONCURRENCY`、`DOWNLOAD_DELAY` 在每个 worker 上各自执行，N 个 worker 的总速率约为 N 倍；
   控制集群总速率用分布式全局限速。
5. **Worker 数量**：消费组对消费者数量没有硬限制，但 worker 越多，XPENDING 扫描与心跳检查的开销越大。
6. **时间同步**：故障检测依赖心跳时间戳，各 worker 的系统时间偏差过大可能导致误判。建议所有 worker 使用 NTP 同步时间。
7. **从 1.7 升级**：滚动升级与混跑注意事项见[迁移指南](../../migration/1.7-to-1.8.md)。

---

## 如何选择？

### 决策树

```
你的需求是什么？
│
├─ 本地开发调试、快速验证
│ └─> 单机模式
│
├─ 多进程分担，可接受崩溃时丢失在途请求
│ └─> 多进程共享队列模式
│
└─ 生产环境，任务可靠性要求高
  └─> 分布式模式
```

### 快速选择表

| 你的情况 | 推荐模式 |
|---------|---------|
| 第一次学习 Crawlo | 单机 |
| 本地开发测试 | 单机 |
| 有 Redis，需要多进程分担 | 多进程共享队列 |
| 有 Redis，生产环境 | 分布式 ⭐ |
| 需要 ACK / 故障转移 / 协调退出 | 分布式 ⭐ |
| 需要分布式限流 / 统一暂停与停止 | 分布式 ⭐ |
