# 队列后端与投递语义

请求队列由 `QueueManager`（`crawlo.queue.queue_manager`）管理，它按后端声明的能力
（`crawlo.queue.protocol` 中的 `SupportsReceipt`、`SupportsRecovery`、`SupportsDomainAwareGet` 等）调用后端，
不按类名分支。本文说明三个内置后端的语义差异，以及容量控制如何作用在它们上面。
用法（队列类型选择、跨运行去重、从头抓取）见[去重与队列用法](../guides/dedup-queue.md)。

---

## 1. 选用哪个后端

队列类型由运行模式决定（`RUN_MODE` 的预设只填补未显式设置的 `QUEUE_TYPE` / `FILTER_CLASS` / `DEFAULT_DEDUP_PIPELINE`，
settings.py 中显式写出的值保留；`LEGACY_RUN_MODE_OVERRIDES = True` 恢复 1.7 的无条件覆盖）：

| `RUN_MODE` | 队列 | 去重过滤器 | 说明 |
|---|---|---|---|
| `standalone`（默认） | 内存 | `MemoryFilter` | 单进程 |
| `auto` | Redis 可达时 Redis ZSET，否则内存 | Redis 可达时 `AioRedisFilter` | 多进程共用一个 Redis 队列，无 ACK |
| `distributed` | Redis Stream | `AioRedisFilter` | 消费组 + ACK + 故障回收；Redis 不可用时启动失败。集群组件只在 `RUN_MODE='distributed'` 时启用，`auto` 下显式设 `QUEUE_TYPE='redis_stream'` 不会启用 ACK 与回收 |

`QUEUE_TYPE` 的取值：`memory`、`redis`（ZSET；distributed 模式下自动升级为 Stream）、`redis_stream`、`auto`。

---

## 2. 三个后端的语义

| | 内存（`SpiderPriorityQueue`） | Redis ZSET（`RedisPriorityQueue`） | Redis Stream（`RedisStreamQueue`） |
|---|---|---|---|
| 投递语义 | 进程内 | **至多一次** | **至少一次** |
| 出队 | 取出即删除 | Lua 原子 `ZPOPMIN` + 读出并删除载荷 | `XREADGROUP` 投递给本 consumer，进入 PEL（待确认） |
| ACK | 无 | 无（`ack` 为空操作，出队即视为完成） | 成功：Lua 原子 `XACK` + `XDEL` |
| 失败重投 | 无 | 无 | NACK 后重新入队，`retry_count + 1` |
| 死信 | 无 | 无 | 达到 `STREAM_DELIVERY_COUNT_LIMIT` 次投递后转入 `stream:failed` |
| 进程崩溃 | 队列内容丢失（可用检查点恢复） | 已出队未完成的请求丢失；队列中的请求保留在 Redis | 已投递未确认的消息由其他 worker 回收 |
| 出队顺序 | 内部优先级小先出，同优先级按入队顺序 | 内部优先级小先出，同优先级**不保证**入队顺序 | 高优流先于普通流；同一流内按入队顺序 |
| 按域名出队 | 支持 | 不支持 | 不支持 |
| 跨进程序列化 | 不序列化（保存对象本身） | `Request.to_dict()` | `Request.to_dict()` |

几点说明：

- **ZSET 不是可靠队列**：需要"处理失败或 worker 崩溃后重投"时用 Stream（`RUN_MODE='distributed'`）。
  ZSET 的 member 为请求指纹加随机后缀（同 URL 不同 method/body 不会合并），
  `LEGACY_REDIS_PRIORITY_MEMBER_HASH = True` 时新写入改回 1.7 的 `hash(url)` member（读取两种都兼容）。
- **Stream 的优先级只有两档**：用户优先级 ≥ `STREAM_HIGH_PRIORITY_THRESHOLD`（默认 100，即 `RequestPriority.HIGH`）
  的请求进高优流 `stream:tasks:high`，其余进 `stream:tasks`；`STREAM_PRIORITY_ENABLED = False` 时只用一个流。
  同一流内不按优先级排序，`DEPTH_PRIORITY` 对 Stream 的出队顺序基本没有影响。
- **Stream 不再裁剪未确认的任务**：主流中留下的都是未投递或未确认的消息，按 `STREAM_MAX_LENGTH` 裁剪等于丢任务，
  因此默认不裁剪（`LEGACY_STREAM_TRIM_UNACKED = True` 恢复 1.7 行为）；死信流始终按上限裁剪。
- 内存队列在进程退出时清空。`CHECKPOINT_ENABLED = True` 且 `CHECKPOINT_SAVE_ON_SIGNAL = True`（默认 False）时，
  收到 SIGINT / SIGTERM 关闭（`reason='shutdown'`）会把队列与去重状态写入检查点，
  见[检查点系统](checkpoint-guide.md)。

---

## 3. Stream 的确认、重投与回收

一个 Stream 消息的结局由请求的处理结果决定（新运行时在请求结束时调用 `ClusterNode.ack`）：

| 请求结果 | 对消息的操作 |
|---|---|
| callback 正常完成；中间件把请求改为调度新请求（重定向、requeue 重试）；`process_exception` 吞掉异常 | XACK + XDEL |
| 失败（进入 errback 的各种情形，见[请求生命周期](request-lifecycle.md#4-callback--errback-路由规则)） | NACK，按错误分类（下表）；callback / 输出处理抛出的异常直接按 ACK 处理（爬虫自身的确定性错误，重投无意义） |
| 尚未开始下载即被取消（关闭时） | NACK（重试） |

NACK 时 `TaskTracker.classify_error` 按异常类型名与消息文本分类：

| 分类 | 条件 | 操作 |
|---|---|---|
| RETRY | 网络类异常（`TimeoutError`、`ConnectionError`、`OSError` 等），或消息含 timeout / connection / reset / refused；**其他未识别的异常也默认 RETRY** | 原子地 XACK + XDEL + 重新 XADD（`retry_count + 1`）；达到 `STREAM_DELIVERY_COUNT_LIMIT` 时转入死信 |
| ACK | `IgnoreRequestError` 及其子类（Offsite 过滤、`HttpError` 状态码过滤等，有意放弃的请求）；或消息含 `404` / `500` / not found / internal server | XACK + XDEL（不再投递） |

`STREAM_DELIVERY_COUNT_LIMIT` 默认 5：一条消息最多投递 5 次，第 5 次失败（或第 5 次被回收）后进死信。
重试 Lua 执行失败时消息保持未确认，由下面的回收机制重新投递，不会被当作成功确认。

**每次重新投递都会重新执行整个请求**（下载、callback、errback）。因此在分布式模式下，一个持续出现下载异常的请求的
errback 最多会被调用 `STREAM_DELIVERY_COUNT_LIMIT` 次；这与下载中间件层的重试（`MAX_RETRY_TIMES`）是两层独立的机制。
被忽略的请求与 callback 异常不重新投递，errback 只调用一次。

**未确认消息的回收**（三条路径共用 `RedisStreamQueue.recover_pending`：每条消息在一个 Lua 中完成
XCLAIM + XACK/XDEL + 重新 XADD，超过投递上限进死信）：

| 路径 | 触发 | 回收范围 |
|---|---|---|
| 启动时孤儿回收 | worker 连接队列时，消费组内没有活跃 consumer（idle < 30s） | 两个流的全部 PEL |
| failover | leader 确认某 worker 死亡（见[分布式可靠性](distributed-reliability.md)） | 只回收该 worker 自己 consumer 的 PEL |
| 空闲时主动扫描 | worker 空闲累计 `DISTRIBUTED_IDLE_XCLAIM_SCAN_INTERVAL` 秒 | idle 超过 `DISTRIBUTED_IDLE_XCLAIM_MIN_IDLE` 秒、且不属于仍在心跳的 worker 的消息，每轮至多 `DISTRIBUTED_IDLE_XCLAIM_BATCH` 条 |

死信用 `crawlo dead-letter list|retry|replay|stats <project> <spider>` 查看与重新入队。

---

## 4. 容量控制：队列上限与种子水位

容量只约束**种子**，不约束回调产出的子请求（否则"回调等队列、队列等回调"会死锁）：

| 入队来源 | 去重 | 容量 |
|---|---|---|
| 种子（`start_requests`，以及公开的 `engine.enqueue_request()`） | 是 | 先受种子水位节流，再受 `SCHEDULER_MAX_QUEUE_SIZE` 硬上限约束 |
| 子请求（callback / errback 产出） | 是 | 不阻塞；队列长度超过上限 2 倍时打印一次 WARNING |
| 中间件改派、requeue 重试 | 否（强制 `dont_filter=True`） | 不阻塞 |

| 配置 | 默认 | 含义 |
|---|---|---|
| `SCHEDULER_MAX_QUEUE_SIZE` | 50000 | 队列硬上限（内存与 Redis 共用） |
| `SEED_QUEUE_WATERMARK` | 0.5 | 队列长度 < 上限 × 水位时才从 `start_requests` 拉取下一个种子 |
| `ENQUEUE_FULL_POLICY` | `'drop_with_counter'` | 种子遇到硬上限时：`'block'` 等待（受 `ENQUEUE_BLOCK_TIMEOUT` 约束，默认不限）；`'drop_with_counter'` 等待 `ENQUEUE_DROP_TIMEOUT`（默认 50 秒）后丢弃并计 `scheduler/enqueue_dropped_count`；`'raise'` 超时后抛 `QueueFullTimeout` |

- "队列长度"对 Stream 是**未被取走**的消息数（不含已投递未确认的 PEL），对 ZSET 是 `ZCARD`。
- 分布式下只有抢到种子锁的 worker 生成种子，水位按全局 Redis 队列长度判断。
- `LEGACY_QUEUE_BACKPRESSURE = True` 恢复 1.7 的队列侧背压（接近上限时逐个延迟入队、内存队列信号量）；
  `BACKPRESSURE_*` 等旧键只在该开关或现有引擎下读取。详见[背压系统](../guides/scheduling/backpressure.md)。

---

## 5. 序列化与跨版本兼容

Redis 队列与检查点用 `Request.to_dict()` / `Request.from_dict()` 保存请求：

- callback / errback 以**爬虫实例的方法名**保存，出队后重新绑定到当前爬虫；lambda、普通函数、其他对象的方法
  无法跨进程恢复——callback 丢失时由 `spider.parse` 处理，errback 丢失时不调用。
- `meta` 与 `cb_kwargs` 深拷贝后保存，必须可序列化；框架写入的 `meta['_not_before']`（退避时间）随请求传递。
- `QUEUE_SERIALIZATION_COMPAT`（默认 `'v2'`）：设为 `'v1'` 时写 1.7 格式，供 1.7 与 1.8 worker 混跑的滚动升级期间使用。
  v1 格式**不保存 errback**，二进制请求体按 UTF-8 解码保存；升级完成后应删除该设置。见
  [迁移指南](../migration/1.7-to-1.8.md)的"分布式升级步骤"。
- 出队时发现 1.7.3 及更早版本写入的 pickle 格式数据会隔离保留、不再反序列化（安全原因），
  在可信环境用 `crawlo migrate-queue <project> <spider>` 迁移（先加 `--dry-run` 预览）。

## 相关文档

- [并发与限流模型](concurrency.md)：按域名出队与 Redis 队头阻塞
- [请求生命周期](request-lifecycle.md)
- [分布式可靠性与故障恢复](distributed-reliability.md)
- [Redis Key 说明](redis-keys.md)
