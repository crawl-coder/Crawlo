# 分布式可靠性与故障恢复

> 适用于 `RUN_MODE = 'distributed'`（Redis Stream 队列）。worker 的启动、运行与关闭见
> [分布式 Worker 生命周期](distributed-worker-lifecycle.md)；三种队列后端的对比见[队列后端与投递语义](queues.md)。

---

## 1. 投递语义：至少一次

Redis Stream + 消费组提供**至少一次**投递：

- 消息被 `XREADGROUP` 投递给某个 consumer 后进入 PEL（待确认列表），直到被确认才删除；新运行时一次读取多条
  （不超过就绪窗口空位），未处理完的留在本地缓冲，worker 退出时同样不确认、由回收机制重新投递；
- 请求成功时以一个 Lua 脚本原子执行 `XACK` + `XDEL`；失败时 NACK：原子地确认并删除原消息、
  以 `retry_count + 1` 重新 `XADD`，达到 `STREAM_DELIVERY_COUNT_LIMIT` 时转入死信流 `stream:failed`；
- 回执带流名（`<流名>|<消息 ID>`），高优流与普通流的消息不会被确认到错误的流上；
- 重试 Lua 失败时消息保持未确认（不会被当作成功），稍后由回收机制重新投递。

请求结果与 ACK / NACK 的对应关系、NACK 的错误分类见[队列后端 · Stream 的确认、重投与回收](queues.md#3-stream-的确认重投与回收)。

---

## 2. 故障检测与任务回收

### failover（leader 执行）

```
worker 心跳停止
  ↓ 超过 CLUSTER_WORKER_TIMEOUT（默认 90 秒）
leader 的下一轮检测：标记 suspect（不刷新其心跳）
  ↓ 30 秒观察期；期间心跳恢复 → 回到 running，不回收
leader 的下一轮检测：确认前再读一次心跳，仍未恢复
  ↓
只回收该 worker 自己 consumer 的 PEL → 每条消息原子地重新入队（retry_count + 1，超限进死信）
  ↓
从注册表注销该 worker
```

- 检测周期为 `CLUSTER_FAILOVER_CHECK_INTERVAL`，崩溃后到任务被回收约需
  `CLUSTER_WORKER_TIMEOUT` + 30 秒 + 1~2 个检测周期（默认配置约 2~2.5 分钟）。
- 状态为 `stopping`（正在优雅关闭、等待在途请求）的 worker 不被回收。
- 只按 consumer 回收：活着但单个任务很慢（如浏览器渲染超过数分钟）的 worker 的任务不会被重复执行。
- 找不到死亡 worker 的 consumer 名时（注册信息缺失），其消息留给空闲时的主动扫描。

### 三条回收路径

三条路径共用 `RedisStreamQueue.recover_pending`：每条消息在一个 Lua 中完成 `XCLAIM`（带最小 idle）+
`XACK`/`XDEL` + 重新 `XADD`。`XCLAIM` 失败（消息已被确认、已被别的 worker 抢先回收、或 idle 不足）时跳过，
因此同一条消息不会被重复回收。

| | 启动时孤儿回收 | failover | 空闲时主动扫描 |
|---|---|---|---|
| 触发 | worker 连接队列时，消费组内没有 idle < 30 秒的 consumer | leader 确认某 worker 死亡 | 本 worker 空闲累计 `DISTRIBUTED_IDLE_XCLAIM_SCAN_INTERVAL` 秒 |
| 回收范围 | 两个流的全部 PEL | 死亡 worker 的 consumer 的 PEL | idle ≥ `DISTRIBUTED_IDLE_XCLAIM_MIN_IDLE` 秒，且所属 consumer 不在心跳中的 worker 名下 |
| 每轮上限 | 全部 | 每个流 10000 条 | `DISTRIBUTED_IDLE_XCLAIM_BATCH` |
| 互斥 | 依赖 XCLAIM | leader 锁 | 依赖 XCLAIM；查询存活 worker 失败时本轮不扫描 |

每次回收都计为一次投递，`retry_count` 加 1。

### 种子生成中途崩溃

上面三条路径回收的是已入队的消息；尚未生成的种子由种子接手补上（1.8.1）：种子 worker 在 `start_requests` 跑完之前
崩溃时，其他 worker 在种子锁失效（持有者心跳超过 `CLUSTER_WORKER_TIMEOUT`，或锁已释放 / 过期）后抢锁、重新运行
`start_requests`，已入队 / 已抓过的种子由请求去重过滤；种子完成标记 `seed:done` 写入之前，worker 不按空闲退出、leader 不发起协调退出。
详见[分布式 Worker 生命周期 · 启动](distributed-worker-lifecycle.md#2-启动)。

---

## 3. 重复处理与幂等

至少一次意味着同一请求可能被处理多次：

| 场景 | 原因 |
|---|---|
| 处理完成、ACK 之前 worker 崩溃 | 消息仍在 PEL 中，被回收后重新执行 |
| 请求因下载异常被 NACK | 按设计重新投递，最多 `STREAM_DELIVERY_COUNT_LIMIT` 次；每次都会重新执行 callback / errback（被忽略的请求与 callback 异常不重投） |
| 关闭时 drain 超时 | 被取消的请求未确认，由其他 worker 回收 |
| 种子 worker 中途崩溃后被接手 | 接手者重新运行 `start_requests`：带 `dont_filter=True` 的种子不经去重，会再处理一次（其余种子由请求去重过滤） |
| 请求入队后、登记去重指纹前 worker 崩溃 | 请求去重先占位、入队成功后再登记指纹（1.8.1，保证 worker 在入队前被杀时请求不丢）：父请求被回收重抓（或种子被接手重跑）时该请求再入队一次 |
| worker 与 Redis 网络分区 | 见第 4 节 |

建议按写入方式选择幂等手段：

- 覆盖式存储（按主键 upsert）天然幂等；
- 追加式存储用数据库唯一键，或 Item 去重管道（如 `crawlo.pipelines.RedisDedupPipeline`，按 Item 指纹去重）；
- errback 中的副作用（告警、计数）也要容忍重复执行。

请求去重（`AioRedisFilter`）只在**入队时**过滤重复指纹，不能防止同一条消息被重新投递后重复执行。
它在 worker 崩溃时宁可多入队一次也不丢请求（占位与登记的时序见[去重与队列用法](../guides/dedup-queue.md#2-内置过滤器)），不能代替下游幂等。

---

## 4. 网络分区与 Redis 故障

所有共享状态（队列、注册表、心跳、锁、控制状态）都在 Redis 中，worker 之间不直接通信。

| 场景 | 行为 | 后果 / 缓解 |
|---|---|---|
| 某 worker 与 Redis 断开超过 `CLUSTER_WORKER_TIMEOUT` + 30 秒 | 被 failover 判定死亡，其 PEL 中的消息被重新入队、注册信息被删除 | 该 worker 恢复连接后不会重新注册，但会继续处理手上的请求；它对已被回收消息的 ACK 不再生效（原消息已删除），这些请求会被执行两次——依赖第 3 节的幂等措施 |
| leader 与 Redis 断开 | 无法续期 leader 锁，锁过期后由其他 worker 接任 | 广播协调退出前 leader 会再次校验自己仍持有锁，过期的 leader 不会发出退出信号 |
| Redis 不可用 | 出队、ACK 失败（重试后仍失败才计数）；分布式令牌桶不放行、退避重试 | ACK / NACK 失败计入 `scheduler/ack_failure_count`，消息留在 PEL，Redis 恢复后被回收；生产环境用 Sentinel（`REDIS_SENTINEL_URLS`）或 Cluster（`REDIS_CLUSTER_ENABLED`） |
| 需要人工终止整个集群 | — | `crawlo cluster shutdown <project> <spider>` 写入持久化的 `shutdown` 状态 |

---

## 5. 死信

达到投递上限的消息转入 `crawlo:{project}:{spider}:stream:failed`，附带原消息 ID、死亡时间、原因与重试次数；
死信流按 `STREAM_MAX_LENGTH` 的 1/10 近似裁剪（只保留最近的死信）。

```bash
crawlo dead-letter stats  my_project my_spider
crawlo dead-letter list   my_project my_spider --limit 50
crawlo dead-letter retry  my_project my_spider          # 单轮重新入队
crawlo dead-letter replay my_project my_spider --max-per-round 100 --interval 60
```

## 相关文档

- [分布式 Worker 生命周期](distributed-worker-lifecycle.md)
- [队列后端与投递语义](queues.md)
- [Redis Key 说明](redis-keys.md)
