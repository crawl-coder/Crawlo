# 分布式 Worker 生命周期与集群组件

> 适用于 `RUN_MODE = 'distributed'`（队列为 Redis Stream）。消息确认、故障回收与网络分区见
> [分布式可靠性与故障恢复](distributed-reliability.md)；队列语义见[队列后端与投递语义](queues.md)。

---

## 1. ClusterNode：每个 worker 的集群角色

分布式协调由 `ClusterNode`（`crawlo.core.cluster_node`）承担，引擎以组合方式持有（`engine._cluster_node`），
双方只经 `EngineHooks` 交互。非分布式模式下它的所有方法都是空操作。

| 职责 | 方法 / 组件 |
|---|---|
| 注册与心跳 | `WorkerRegistry`、`HeartbeatDaemon`（心跳携带真实在途请求数与暂停状态） |
| 种子角色 | `acquire_seed_role()`：抢种子锁，只有一个 worker 运行 `start_requests` |
| 维护循环 | leader 锁持有者执行 failover 检测与协调退出（`FailoverManager`） |
| 控制与配置 | `ClusterMessenger`（Pub/Sub）+ `DynamicConfig`（持久化的 `control:state` 等） |
| 主循环钩子 | `check_control_state()`（暂停 / 停止）、`on_idle()`（空闲阻塞出队、空闲超时、主动回收） |
| 消息确认 | `ack(request, success, error)`：成功 XACK，失败按错误分类 NACK |
| 全局限速 | `DISTRIBUTED_RATE_LIMIT_ENABLED = True` 时创建 `DistributedRateLimiter`，由引擎接入 Limiter |

1.7 的 `ClusterMixin`（seed / lifecycle / leader / messaging 4 个子 Mixin）、`DistributedCoordinator`
与引擎内联的种子锁代码已合并进 `ClusterNode`。旧名（`engine._init_cluster()`、`engine._cluster_state` 等）
经转发仍可访问并给出 DeprecationWarning，计划 2.0 删除；映射见 `crawlo.cluster.coordinator.LEGACY_METHODS` / `LEGACY_ATTRS`。

---

## 2. 启动

```
Engine.start_spider
  组件打开（Scheduler 创建 RedisStreamQueue 并连接；连接时执行启动孤儿回收）
  ClusterNode.start()
    复用调度器的 RedisStreamQueue（拿不到时单独创建一个）
    leader 锁 lock:leader（TTL = 2 × CLUSTER_HEARTBEAT_INTERVAL）
    WorkerRegistry.register   worker_id = "{host}-{pid}-{uuid8}"，登记 host / pid / concurrency / Stream consumer 名
    HeartbeatDaemon           间隔 CLUSTER_HEARTBEAT_INTERVAL，±20% 抖动
    FailoverManager           检测间隔 CLUSTER_FAILOVER_CHECK_INTERVAL
    DistributedRateLimiter    仅 DISTRIBUTED_RATE_LIMIT_ENABLED=True
    ClusterMessenger + DynamicConfig
  准备种子：抢种子锁 → 抢到的 worker 解析 start_requests
Engine.crawl
  启动心跳、订阅 control / config 频道、启动维护循环 → 主循环
```

**种子锁**（`seed:generator`）：Lua 原子获取，TTL 120 秒，持有者每 60 秒续期，关闭时释放。锁的持有者不在
活跃 worker 列表中（上一轮崩溃遗留）时会被清除重抢。启动时抢到锁的 worker 在同一脚本内清除上一轮留下的种子完成标记
（`seed:done`），跑完 `start_requests`（耗尽或抛错）后写入该标记；被停止中断的生成不写。没抢到的 worker 不运行
`start_requests`，只消费队列；运行中新加入的 worker 同样如此，可以随时扩容。

**种子接手**（1.8.1，STAB-15）：没抢到锁的 worker 在读到 `seed:done` 之前每 `CLUSTER_HEARTBEAT_INTERVAL` 秒检查一次
种子锁。持有者心跳超过 `CLUSTER_WORKER_TIMEOUT`（kill -9 / 崩溃）或锁已释放 / 过期时，第一个抢到锁的 worker 接手：
续期种子锁并重新运行 `start_requests`，已入队 / 已抓过的种子由请求去重过滤（`dont_filter=True` 的种子会再处理一次）。
持有者健在时（心跳正常，锁按时续期）即使生成很慢也不会被接手。暂停期间不接手。

`ProgressAggregator` / `ClusterMonitor` 不再默认创建（框架不读取其结果），需要时由命令行或用户代码创建。

---

## 3. 运行

主循环在分布式模式下的额外步骤：

| 步骤 | 行为 |
|---|---|
| 控制状态 | 启动时读一次 `control:state`，之后由 Pub/Sub 推送即时更新暂停 / 恢复 / 停止；另按 `CLUSTER_CONTROL_POLL_INTERVAL`（默认 5 秒，0 = 每轮都读）兜底读取 |
| 暂停 | 不再出队，每 0.5 秒复查；在途请求继续完成 |
| 出队 | 与单机相同（预取预算、Limiter），见[并发与限流模型](concurrency.md) |
| 空闲 | 取不到请求且本 worker 种子已生成完毕时进入 `on_idle`（集群种子尚未全部生成、即未读到 `seed:done` 时不计入空闲，见上文种子接手）：阻塞出队（每次至多 30 秒，且不超过 `CLUSTER_CONTROL_POLL_INTERVAL`；收到停止信号时立即中断）；累计空闲达 `DISTRIBUTED_IDLE_XCLAIM_SCAN_INTERVAL` 秒时主动回收 stale 消息；连续空闲 `DISTRIBUTED_WORKER_IDLE_TIMEOUT` 秒（默认 120，0 = 不按空闲退出）后本 worker 退出。"空闲"指取不到请求且本 worker 无在途请求；主循环取到请求即结束空闲期，读队列失败或卡住（Redis 不可用 / 冻结 / `CLIENT PAUSE`）期间不计入空闲 |
| 请求结束 | `ClusterNode.ack`：成功 XACK，失败 NACK（见[队列后端](queues.md#3-stream-的确认重投与回收)） |

### 每个 worker 各自限速

`CONCURRENCY`、`CONCURRENCY_PER_DOMAIN`、`DOWNLOAD_DELAY` 由每个 worker 的本地 Limiter 执行，
**不是全局值**：N 个 worker 对同一域名的总速率约为单个 worker 的 N 倍。需要控制集群总速率时启用分布式全局限速
（`DISTRIBUTED_RATE_LIMIT_ENABLED` + `DISTRIBUTED_RATE_LIMIT_DEFAULT_RATE`），见
[并发与限流模型 · 分布式](concurrency.md#5-分布式每-worker-生效的间隔与全局限速)。

---

## 4. 维护循环：leader、failover 与协调退出

每个 worker 都运行维护循环，但只有持有 leader 锁（`lock:leader`，SET NX PX + 持有者校验续期）的 worker 执行维护：

- 每 `CLUSTER_FAILOVER_CHECK_INTERVAL` 秒执行一轮 failover 检测（见[分布式可靠性](distributed-reliability.md#2-故障检测与任务回收)）；
- `DISTRIBUTED_COORDINATED_SHUTDOWN_ENABLED = True`（默认）时，每 10 秒检查一次协调退出条件：

  1. 本 worker 的种子已生成完毕；本 worker 不是种子 worker 时，另须已写入种子完成标记 `seed:done`；
  2. 队列为空，本 worker 无在途请求；2 秒后再确认一次队列为空；
  3. 注册表中其他活跃 worker 的心跳都报告在途请求数为 0。

  条件满足且仍持有 leader 锁时，把 `control:state` 设为 `shutdown` 并停止本 worker；
  其他 worker 收到 Pub/Sub 停止消息时立即打断空闲阻塞出队并退出；未启用 `DYNAMIC_CONFIG_ENABLED` 时
  leader 不发布 Pub/Sub 消息，其他 worker 靠兜底轮询读到——空闲阻塞出队每次不超过
  `CLUSTER_CONTROL_POLL_INTERVAL`，因此最长约 2 个轮询间隔（默认约 10 秒）后退出。

非持锁者按锁 TTL 的 1/3 与各检查周期中较小者定期尝试抢锁；leader 退出或崩溃后锁过期，由其他 worker 接任。

---

## 5. 控制与配置

| 通道 | 内容 |
|---|---|
| `control:state`（持久化 STRING） | `running` / `paused` / `shutdown` |
| Pub/Sub `control` 频道 | `pause`、`resume`、`shutdown`（leader 协调退出时带 `reason: finished`，收到的 worker 按 `finished` 关闭） |
| Pub/Sub `config` 频道 | `rate_limit` / `rate_limit_remove`（调整 / 撤销某域名的分布式限速，含桶容量 `capacity`）、`concurrency`（调整 `worker_id` 匹配的那个 worker 的并发）、`seed_urls`（从 `config:seed_urls` 取出 URL 入队） |
| `config:rate_limits`（持久化 HASH） | 域名级速率；worker 加入集群时加载 |

`DynamicConfig.set_concurrency(worker_id, n)` 在新运行时调整该 worker 的 Limiter 全局并发（未设置
`CONCURRENCY_PER_DOMAIN` 时按域名并发随之变化）与就绪窗口：调大立即生效，调小时已在下载的请求不中断、
随其结束收敛。现有引擎（`LEGACY_ENGINE = True`）不支持运行中调整并发，收到后记录告警并忽略。
`worker_id` 每次启动重新生成，该设置不跨重启保留。

命令行：`crawlo cluster state|pause|resume|shutdown|reset <project> <spider>`。`pause` / `resume`
写持久化状态并发 Pub/Sub，在线 worker 立即生效（暂停中的 worker 每 0.5 秒复查，恢复延迟不超过 0.5 秒；
正处于空闲阻塞出队的 worker 在这一轮出队结束后停止出队，这一轮至多等 `CLUSTER_CONTROL_POLL_INTERVAL`）；
`shutdown` 同样写持久化状态并发 Pub/Sub，在线 worker 立即停止出队并以关闭原因 `shutdown` 退出（错过消息的
worker 在兜底轮询时读到，关闭原因相同）；默认另删除 leader 锁，`--no-cleanup` 时保留，`control:state` 都保持
`shutdown`。`reset` 只写持久化状态。恢复后，暂停期间不计入空闲超时。

启动时读到残留的 `shutdown` 状态、且注册表中没有其他活跃 worker 时（上一轮异常退出），
`CLUSTER_AUTO_CLEAR_SHUTDOWN_ON_START = True`（默认）会把它重置为 `running`；否则本 worker 以关闭原因 `shutdown` 退出。
运行中收到的 `shutdown` 始终生效。

---

## 6. 关闭

引擎关闭时，集群节点在下载器之后、调度器之前关闭（`ClusterNode.stop()`）：

1. 注册表状态标为 `stopping`（failover 不回收该 worker 的任务）；
2. 停止消息监听与心跳，取消维护循环；
3. 释放 leader 锁与种子锁（种子未生成完时其他 worker 随即接手）；
4. 等待在途请求结束，至多 `CLUSTER_GRACEFUL_SHUTDOWN_TIMEOUT` 秒；超时的请求任务被取消，
   未确认的消息留在 PEL 中，由其他 worker 回收；
5. 从注册表注销。

---

## 7. 配置一览

| 配置 | 默认 | 说明 |
|---|---|---|
| `CLUSTER_HEARTBEAT_INTERVAL` | 15 | 心跳间隔（秒）；leader 锁 TTL 为其 2 倍 |
| `CLUSTER_WORKER_TIMEOUT` | 90 | 心跳超过该时长视为疑似死亡 |
| `CLUSTER_FAILOVER_CHECK_INTERVAL` | 15 | failover 检测间隔 |
| `CLUSTER_CONTROL_POLL_INTERVAL` | 5.0 | `control:state` 兜底轮询间隔；0 = 每轮主循环都读 |
| `CLUSTER_GRACEFUL_SHUTDOWN_TIMEOUT` | 30 | 关闭时等待在途请求的上限 |
| `CLUSTER_AUTO_CLEAR_SHUTDOWN_ON_START` | True | 启动时清除上一轮残留的 `shutdown` |
| `DISTRIBUTED_COORDINATED_SHUTDOWN_ENABLED` | True | leader 协调整个集群退出 |
| `DISTRIBUTED_WORKER_IDLE_TIMEOUT` | 120 | 本 worker 连续空闲多久后退出；0 = 不按空闲退出 |
| `DISTRIBUTED_IDLE_XCLAIM_SCAN_INTERVAL` / `DISTRIBUTED_IDLE_XCLAIM_MIN_IDLE` / `DISTRIBUTED_IDLE_XCLAIM_BATCH` | 15 / 120 / 200 | 空闲时主动回收 stale 消息的周期、最小 idle 秒数与每轮条数 |
| `DYNAMIC_CONFIG_ENABLED` | False | 本 worker 的 `DynamicConfig` 是否发布 Pub/Sub 消息 |

`RUN_MODE = 'distributed'` 的预设在 settings.py 未显式设置时把 `QUEUE_TYPE` 设为 `'redis_stream'`、
`FILTER_CLASS` 设为 `'crawlo.filters.AioRedisFilter'`。预设中的其他键只在配置中完全没有该键时补上，而它们都有
框架默认值，所以实际生效的是框架默认值：`STREAM_DELIVERY_COUNT_LIMIT = 5` 等与预设相同，但并发仍是
`CONCURRENCY = 8`、`MAX_RUNNING_SPIDERS = 3`（预设中的 16 / 10 不生效），需要更高并发时在 settings.py 中显式设置。
直接用 `CrawloConfig.distributed()` 生成配置时整套预设都会写入（包括 `CONCURRENCY = 16`、`MAX_RUNNING_SPIDERS = 10`），
可以用参数覆盖，例如 `CrawloConfig.distributed(..., concurrency=8)`。

## 相关文档

- [分布式可靠性与故障恢复](distributed-reliability.md)
- [队列后端与投递语义](queues.md)
- [Redis Key 说明](redis-keys.md)
- [分布式架构设计文档](../distributed_architecture.md)
