# 并发与限流模型

> 本文描述 1.8 默认的新运行时（`LEGACY_ENGINE = False`）。现有引擎（`LEGACY_ENGINE = True`）的差异见文末。

1.8 的并发只由一个组件决定：**Limiter**（`crawlo.core.runtime.limiter.Limiter`）。1.7 中叠加的几层限流——
TaskManager 自适应信号量、派发在途上限、协议下载器自己的 `Semaphore(CONCURRENCY)`、`DownloadDelayMiddleware`
占着并发槽睡眠——在新运行时下都不再起作用：TaskManager 只做在途登记，协议下载器不再创建信号量，
`DownloadDelayMiddleware` 检测到 Limiter 后直接放行。

浏览器下载器的页面池是**资源池**（限制同时打开的页面数），不是限流点，与 Limiter 并存。

---

## 1. Limiter：唯一限流点

每个出队的请求在自己的任务里调用 `Limiter.acquire(request)`，返回时已占住一个全局槽和一个域名槽；
请求结束（成功、失败或取消）时释放。

```
acquire(request)
  ① 分布式令牌（仅 DISTRIBUTED_RATE_LIMIT_ENABLED=True）：向 Redis 令牌桶取该域名的令牌——不占槽，
     与②一样按"等待延迟"计（不占就绪窗口、计入该域名的等待数）
  ② 域名间隔：now < max(next_allowed[域名], meta['_not_before']) 时睡到该时刻——不占槽
  ③ 全局槽（CONCURRENCY）或域名槽（CONCURRENCY_PER_DOMAIN）已满：排队等待释放
  ④ 占槽：计数 +1，next_allowed[域名] = now + delay(域名)
release(slot)
  计数 −1，按 FIFO 唤醒第一个"域名槽未满"的等待者
```

| 配置 | 默认 | 含义 |
|---|---|---|
| `CONCURRENCY` | 8（用 `CrawloConfig.distributed()` 生成配置时为 16；只在 settings.py 写 `RUN_MODE = 'distributed'` 时仍为 8） | 本进程同时进行的下载数 |
| `CONCURRENCY_PER_DOMAIN` | 0（= `CONCURRENCY`，不额外限制） | 同一域名同时进行的下载数 |
| `DOWNLOAD_DELAY` | 0.5 | 同一域名**两次请求开始**之间的最小间隔（秒） |
| `DOWNLOAD_DELAY_OVERRIDES` | 无 | 按域名覆盖间隔：`{'api.example.com': 0, '*.example.com': 2}`；`*.example.com` 匹配 `example.com` 本身及其子域名，更长的通配优先 |
| `RANDOMNESS` / `RANDOM_RANGE` | True / `[0.5, 1.5]` | 每次间隔乘以区间内的随机系数（均值不变） |
| `LIMITER_MAX_WAITING` | 1000 | 已出队、尚未开始下载的请求总数上限（见第 2 节） |

规则要点：

- **"域名"的定义**：`request.meta['download_slot']`（若设置），否则 URL 主机名（小写、不含端口，不做注册域归并）。
  `DOWNLOAD_DELAY_OVERRIDES` 按同一个名字匹配。限流、按域名出队、分布式令牌桶都使用这一定义。
- **间隔在槽外等待**：等域名间隔的请求不占全局并发槽，因此一个慢域名不会让其他域名的请求闲着。
  同一域名的请求开始速率不超过 `1 / DOWNLOAD_DELAY`；`DOWNLOAD_DELAY = 0` 时只受 `CONCURRENCY_PER_DOMAIN` 约束。
- **`meta['_not_before']`**（墙钟时间戳）与域名间隔取较大者，同样在槽外等待。框架用它实现重试退避
  （`RETRY_QUEUE_MODE='inline'` 时先释放槽再等待；`'requeue'` 时随请求写入队列，可跨进程生效），
  见[请求生命周期](request-lifecycle.md#5-重试)。
- Limiter 的状态只在本进程内：**分布式下 `CONCURRENCY` 与 `DOWNLOAD_DELAY` 都是每个 worker 各自生效**（第 5 节）。

---

## 2. 派发与预取预算

主循环（`RuntimeDispatcher`）出队后立即为每个请求创建一个任务，任务内先 `await limiter.acquire()`。
为避免把整个队列拉进内存，主循环只在以下两个数都未超限时继续出队：

| 预算 | 统计对象 | 上限 |
|---|---|---|
| 就绪窗口 | 已出队、域名间隔已到（且已取得分布式令牌）、只差并发槽的请求 | `2 × CONCURRENCY` |
| 等待总量 | 已出队、尚未开始下载的全部请求（含正在等域名间隔或分布式令牌的） | `max(LIMITER_MAX_WAITING, 2 × CONCURRENCY)` |

正在等域名间隔或分布式令牌的请求不占就绪窗口：多域名抓取时，慢域名（或被分布式限速的热点域名）的请求
不会挡住其他域名的出队。
窗口满时主循环等待 Limiter 的状态变化通知，不轮询。

---

## 3. 按域名感知的出队

即使有就绪窗口，如果队列里连续是同一个域名的请求（列表页产出的同站链接就是这种形态），
等待总量会被这一个域名占满，其他域名的请求留在队列里出不来。为此主循环每次出队时计算**饱和域名**：

> 饱和域名 = 正在 Limiter 中等待的请求数 + 已出队尚未进入 Limiter 的请求数 ≥ `CONCURRENCY_PER_DOMAIN + 1` 的域名

并把它们传给队列后端（`QueueManager.try_get(saturated=...)`）。支持该能力
（`crawlo.queue.protocol.SupportsDomainAwareGet`）的后端跳过这些域名的请求，取下一个其他域名的请求；
不支持的后端忽略该参数，按原顺序出队。

| 后端 | 按域名出队 | 说明 |
|---|---|---|
| 内存（`SpiderPriorityQueue`） | 支持 | 每个域名一个子堆，全局序号保证"优先级小先出、同优先级按入队顺序" |
| Redis ZSET（`QUEUE_TYPE='redis'`） | 不支持 | 只能弹出分数最小的元素 |
| Redis Stream（`QUEUE_TYPE='redis_stream'`） | 不支持 | 消费组按流内顺序投递 |

---

## 4. 已知局限：Redis 队列的队头阻塞

Redis 后端无法跳读，按域名出队对它们不生效。队列中同一域名的请求成片排列时，等待总量会被该域名占满，
直到这一片消费完其他域名才能出队，整体吞吐退化为该域名的 `1 / DOWNLOAD_DELAY`。

方案阶段的模拟（并发 8、每域名间隔 0.5s、20 个域名、下载 50ms，理论上限 40 req/s）：

| 队列排列 | 内存队列 | Redis 队列 |
|---|---|---|
| 域名交错 | 39.7 req/s | 39.7 req/s |
| 每个域名连续 200 条 | 39.7 req/s | 15.0 req/s |
| 每个域名连续 2000 条 | 39.7 req/s | 2.0 req/s |

两个 Redis 后端的顺序特性不同，但都无法保证避开这一情况：

- **Stream**：同一个流内严格按入队顺序投递，成片入队就成片出队。
- **ZSET**：按分数（内部优先级）出队；同一优先级内按 member 字典序，member 为请求指纹加随机后缀，
  所以同优先级内**不保持入队顺序**，成片程度通常比 Stream 轻，但不能依赖。

这是 1.8 的已知局限。缓解办法：

- 多个 worker 各有独立的预取窗口，可部分抵消；
- 调大 `LIMITER_MAX_WAITING`，让同一时间有更多域名的请求在内存中等待；
- 让种子按域名交错入队（例如 `start_requests` 轮流产出各站点的 URL）。

根治方案是 1.8.x 计划新增的可选后端（按域名分片的 Redis 队列，路线图 QUE-17），现有两个后端不改。

---

## 5. 分布式：每 worker 生效的间隔与全局限速

Limiter 只管本进程。N 个 worker 抓同一个域名时，总速率约为单个 worker 的 N 倍（1.7 即如此）：

| 需求 | 做法 |
|---|---|
| 每个 worker 各自限速 | `DOWNLOAD_DELAY` / `CONCURRENCY_PER_DOMAIN`（本地 Limiter） |
| 整个集群对某域名的总速率 | `DISTRIBUTED_RATE_LIMIT_ENABLED = True` + 设置速率（下表） |

分布式全局限速（CLU-07）是 Limiter 的令牌来源：请求**占槽之前**先向 Redis 令牌桶
（key `crawlo:{project}:{spider}:rate:{域名}`）取一个令牌，所有 worker 共享同一域名的配额，
时间取 Redis 服务器的 `TIME`。

| 配置 | 默认 | 含义 |
|---|---|---|
| `DISTRIBUTED_RATE_LIMIT_ENABLED` | False | 启用后集群节点创建 `DistributedRateLimiter` 并接入 Limiter |
| `DISTRIBUTED_RATE_LIMIT_DEFAULT_RATE` | 0 | 未单独设置的域名的速率（req/s）；**0 = 不限**，只打开开关而不设速率时没有效果 |
| `DISTRIBUTED_RATE_LIMIT_CAPACITY` | 10 | 令牌桶容量（允许的突发数） |

- 单个域名的速率可在运行中调整：`DynamicConfig.set_rate_limit(domain, rate, capacity=None)` 写入
  `config:rate_limits` 并经 Pub/Sub `config` 频道通知在线 worker（含 `capacity`；未给 `capacity`
  时用 `DISTRIBUTED_RATE_LIMIT_CAPACITY`）；`remove_rate_limit(domain)` 撤销覆盖、回到默认速率。
  之后启动的 worker 在加入集群时加载 `config:rate_limits` 中已有的速率。发布方的
  `DYNAMIC_CONFIG_ENABLED = False` 时不发 Pub/Sub，在线 worker 不会即时收到（只有新启动的 worker 生效）。
- Redis 出错（含连接池等待超时）时**不放行**：退避（0.1 → 2 秒）后重试取令牌；同一 worker 内同一域名的
  取令牌串行进行（不再每个等待的请求各占一个 Redis 连接）。运行中调整 / 撤销速率对正在等令牌的请求立即生效。
- 本地 `DOWNLOAD_DELAY` 仍然生效：两者同时设置时，取更严格的那个。
- 仅新运行时接入；现有引擎下该开关不起作用。

---

## 现有引擎（仅 `LEGACY_ENGINE = True`）

- 并发由 TaskManager 的信号量（含自适应调整）、派发在途上限与协议下载器信号量共同限制；
  `DownloadDelayMiddleware` 在下载中间件链内占着并发槽睡眠。
- `CONCURRENCY_PER_DOMAIN`、`LIMITER_MAX_WAITING`、按域名出队、分布式全局限速都不生效。
- 分布式模式下出队按"在途 + 已出队等待并发槽 ≤ `2 × CONCURRENCY`"限额（与新运行时一致，每个 worker 的
  PEL 不超过该值）；因此自适应调整在分布式下最多把在途请求提高到 `2 × CONCURRENCY`。

## 相关文档

- [队列后端与投递语义](queues.md)：队列上限、种子水位与各后端语义
- [请求生命周期](request-lifecycle.md)：一个请求从入队到结束的完整路径
- [分布式 Worker 生命周期](distributed-worker-lifecycle.md)
- [背压系统](../guides/scheduling/backpressure.md)
