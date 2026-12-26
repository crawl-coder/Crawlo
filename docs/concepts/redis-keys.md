# Redis Key 说明

Crawlo 在 Redis 中使用的全部键名由 `crawlo.utils.redis.keys.ClusterKeys` 统一生成（队列、去重、集群组件与
`crawlo cluster` / `crawlo dead-letter` 等运维命令都从这里取键名），格式为：

```
crawlo:{project}[:{spider}]:<组件>:<子组件>
```

- `{project}` 取 `PROJECT_NAME`，`{spider}` 取爬虫的 `name`（未设置爬虫名时省略这一段）。下文以 `{ns}` 表示
  `crawlo:{project}:{spider}`。
- 键名与 1.7 生成的完全一致，1.7 留在 Redis 中的数据可被 1.8 直接读取。
- 在代码中需要键名时请用 `ClusterKeys(project, spider)` 的属性（如 `.stream_tasks`、`.dedup_request`、
  `.rate(domain)`），不要自己拼字符串。

---

## 1. 请求去重与数据项去重

`RUN_MODE='auto'`（Redis 可达）与 `'distributed'` 下使用。

| Key | 类型 | 写入方 | 用途 |
|---|---|---|---|
| `{ns}:dedup:request` | SET | `AioRedisFilter` | 请求指纹（入队前检查、入队成功后登记）；`REDIS_TTL` > 0 时带过期时间 |
| `{ns}:dedup:request:claim:{指纹}` | STRING | `AioRedisFilter` | 请求入队期间的占位（1.8.1），入队成功后随指纹登记删除；持有者崩溃时按租期（1～15 秒）自动过期 |
| `{ns}:dedup:item` | SET | `RedisDedupPipeline` | 数据项指纹 |

运行结束后保留（跨运行去重）。需要从头重抓时手动删除（`redis-cli DEL crawlo:{project}:{spider}:dedup:request`）。

## 2. Redis Stream 队列（`RUN_MODE='distributed'`）

| Key | 类型 | 用途 |
|---|---|---|
| `{ns}:stream:tasks` | Stream | 普通任务流 |
| `{ns}:stream:tasks:high` | Stream | 高优任务流：用户优先级 ≥ `STREAM_HIGH_PRIORITY_THRESHOLD`（默认 100）的请求；`STREAM_PRIORITY_ENABLED=False` 时不使用 |
| `{ns}:group:workers` | 消费组名 | 两个流上的 Consumer Group（不是独立的键） |
| `{ns}:stream:failed` | Stream | 死信流：达到 `STREAM_DELIVERY_COUNT_LIMIT` 次投递的消息，按 `STREAM_MAX_LENGTH` 的 1/10 近似裁剪 |
| `{ns}:stream:legacy` | Stream | 隔离区：出队时发现的 1.7.3 及更早版本写入的 pickle 消息，用 `crawlo migrate-queue` 迁移 |

消息字段：`data`（序列化的请求）、`priority`、`retry_count`、`enqueued_at` 等（`STREAM_COMPACT=True` 时省略默认值字段）；
被回收的消息带 `failover_from`。确认、重投与回收规则见[队列后端与投递语义](queues.md#3-stream-的确认重投与回收)。

## 3. Redis ZSET 队列（`RUN_MODE='auto'` 且 Redis 可达，或显式 `QUEUE_TYPE='redis'`）

| Key | 类型 | 用途 |
|---|---|---|
| `{ns}:queue:requests` | ZSET | 待处理请求：member 为 `{namespace}:req:<指纹>:<后缀>`，score 为内部优先级 |
| `{ns}:queue:requests:data` | HASH | member → 序列化后的请求 |
| `{ns}:queue:requests:legacy` | ZSET | 隔离区：旧版 pickle 数据 |
| `{ns}:queue:failed` | LIST | 队列操作反复失败的请求 |
| `{ns}:queue:failed:retries:{key}` | STRING | 单个请求的失败计数 |

Redis Cluster 模式下以上队列键带 `{queue}` hash tag 后缀，保证落在同一个槽。

## 4. 集群协调（`RUN_MODE='distributed'`，由 `ClusterNode` 使用）

| Key | 类型 | 用途 |
|---|---|---|
| `{ns}:registry:workers` | HASH | worker 注册表：worker_id → JSON（host、pid、concurrency、Stream consumer 名、状态、在途请求数等） |
| `{ns}:registry:heartbeats` | ZSET | worker_id → 最近心跳时间戳 |
| `{ns}:lock:leader` | STRING + TTL | leader 锁（维护锁）：持有者执行 failover 检测与协调退出；TTL = 2 × `CLUSTER_HEARTBEAT_INTERVAL` |
| `{ns}:lock:leader:fence` | STRING | leader 锁的 fencing 计数器 |
| `{ns}:lock:failover` | STRING + TTL | 只在 leader 锁未初始化的退化路径中由 failover 自行加锁使用；正常运行时 failover 共用 leader 锁 |
| `{ns}:seed:generator` | STRING + TTL | 种子锁：只有持有者运行 `start_requests`；TTL 120 秒，持有者每 60 秒续期 |
| `{ns}:seed:done` | STRING | 种子已全部生成标记（值为写入者 worker_id）：种子 worker 跑完 `start_requests` 后写入；写入前其他 worker 关注种子锁、持有者失效时接手，且不按空闲退出（1.8.1） |
| `{ns}:control:state` | STRING | 持久化控制状态：`running` / `paused` / `shutdown` |
| `{ns}:control` | Pub/Sub 频道 | 控制消息（`pause` / `resume` / `shutdown`） |
| `{ns}:config` | Pub/Sub 频道 | 配置消息（`rate_limit`、`seed_urls` 等） |
| `{ns}:events` / `{ns}:alerts` | Pub/Sub 频道 | `ClusterMessenger` 订阅的事件 / 告警频道（框架本身不发布，供用户代码使用） |
| `{ns}:config:rate_limits` | HASH | 域名 → 分布式限速配置（`DynamicConfig.set_rate_limit`） |
| `{ns}:config:seed_urls` | LIST | 运行中追加的种子 URL（`DynamicConfig.add_seed_urls`） |
| `{ns}:config:concurrency` | HASH | worker_id → 并发度（`DynamicConfig.set_concurrency`） |
| `{ns}:rate:{domain}` | HASH + TTL | 分布式全局限速的令牌桶（字段 `tokens`、`ts`）；仅 `DISTRIBUTED_RATE_LIMIT_ENABLED=True` 时出现 |
| `{ns}:progress:stats` / `{ns}:progress:items` / `{ns}:progress:first_report` | HASH / HASH / STRING | `ProgressAggregator` 的进度数据；1.8 起框架不再默认创建它，只有用户代码或命令行创建时才出现 |

各键在 worker 生命周期中的作用见[分布式 Worker 生命周期](distributed-worker-lifecycle.md)；
failover 与回收见[分布式可靠性与故障恢复](distributed-reliability.md)。

## 5. 其他

| Key | 类型 | 用途 |
|---|---|---|
| `crawlo:adaptive:{domain}` | — | 自适应选择器使用 Redis 存储时的指纹数据（不带项目名） |

## 6. 运行结束后哪些键会保留

| 键 | 结束后 |
|---|---|
| `dedup:*` | 保留（跨运行去重） |
| `stream:tasks` / `stream:tasks:high` | 保留空流与消费组（已确认的消息逐条 XDEL）；未确认的消息留在 PEL 中，下次启动时由孤儿回收重新入队 |
| `stream:failed` | 保留，用 `crawlo dead-letter` 查看、重新入队 |
| `registry:*` | worker 正常退出时注销自己；崩溃的 worker 由 failover 注销 |
| `lock:leader` | worker 关闭时释放自己持有的锁；崩溃遗留的按 TTL 过期 |
| `seed:generator` | 关闭时释放；崩溃遗留的锁在持有者不在活跃 worker 列表中时被下一个 worker 清除 |
| `seed:done` | 保留；下一轮启动时抢到种子锁的 worker 清除它 |
| `control:state` | leader 协调退出后保持 `shutdown`，下次启动时若注册表中没有其他活跃 worker，由 `CLUSTER_AUTO_CLEAR_SHUTDOWN_ON_START`（默认 True）重置为 `running`；也可用 `crawlo cluster reset` 手动重置。`crawlo cluster shutdown` 写入 `shutdown`（同时发布 Pub/Sub），不加 `--no-cleanup` 时另删除 leader 锁，`control:state` 保持 `shutdown` |
| `config:*` | 保留（用户配置） |

查看与清理：

```bash
crawlo cluster state <project> <spider>       # control:state 与注册表摘要
crawlo cluster reset <project> <spider>       # 重置 control:state 并清除 leader 锁
crawlo dead-letter stats <project> <spider>   # 死信统计
```

## 相关文档

- [队列后端与投递语义](queues.md)
- [分布式 Worker 生命周期](distributed-worker-lifecycle.md)
- [分布式可靠性与故障恢复](distributed-reliability.md)
