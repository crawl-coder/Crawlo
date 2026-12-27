# 分布式部署指南

本篇是操作手册：把一个单机爬虫切换到分布式模式、启动多个 worker、用 `crawlo cluster` 控制集群、用
`crawlo dead-letter` 处理死信。工作原理见[分布式架构](../distributed_architecture.md)、
[Worker 生命周期](../concepts/distributed-worker-lifecycle.md)与[可靠性与故障恢复](../concepts/distributed-reliability.md)；
全部配置项见[配置参考](../reference/settings.md)。

> 本文的命令输出均来自本地实测（Redis 8 + 本地 mock 站点，两个 worker）；时间戳、worker ID 等会因环境不同而变化。

---

## 1. 前提

- **Redis 5.0+**（推荐 7+），所有 worker 都能访问同一个实例。生产环境的高可用见 [Redis 高可用](../deployment/redis-ha.md)。
- 每个 worker 运行**同一份项目代码**（同一个 `PROJECT_NAME`、同名爬虫）。Redis 中的键按
  `crawlo:{PROJECT_NAME}:{爬虫名}` 划分命名空间（见 [Redis Key 说明](../concepts/redis-keys.md)），项目名或爬虫名不一致的
  worker 不会消费同一个队列。

---

## 2. 从单机切换到分布式

三种模式的区别见[运行模式详解](configuration/run-modes.md)。只有 `RUN_MODE='distributed'` 会启用 Redis Stream 队列、ACK、
worker 注册 / 心跳、故障回收与集群控制；`RUN_MODE='auto'` 探测到 Redis 时只是多个进程共享一个 Redis 队列，
`crawlo cluster` 对它无效。

### 方式一：修改 settings.py（推荐用于生产）

`crawlo startproject` 生成的 settings.py 使用 `CrawloConfig.auto(...)`，把它改成 `CrawloConfig.distributed(...)`，
并填写 Redis 地址：

```python
from crawlo.core.config import CrawloConfig

config = CrawloConfig.distributed(
    project_name='my_project',
    concurrency=16,              # 每个 worker 各自的并发
    download_delay=0.5,
    redis_host='10.0.0.5',
    redis_port=6379,
    redis_password='',
    redis_db=0,
)

locals().update(config.to_dict())
```

`CrawloConfig.distributed()` 会设置 `RUN_MODE='distributed'`、`QUEUE_TYPE='redis_stream'`、
`FILTER_CLASS='crawlo.filters.AioRedisFilter'`、`DEFAULT_DEDUP_PIPELINE='crawlo.pipelines.RedisDedupPipeline'`，
并根据 Redis 参数生成 `REDIS_URL`。Redis 地址要写在 `CrawloConfig.distributed(...)` 的参数里——在
`locals().update()` 之后再单独写 `REDIS_HOST` / `REDIS_PORT` 不会生效（框架连接时 `REDIS_URL` 优先）。

不使用 `CrawloConfig` 时，直接写配置项也可以：

```python
PROJECT_NAME = 'my_project'
RUN_MODE = 'distributed'          # 自动补上 Stream 队列、Redis 去重等预设
REDIS_URL = 'redis://:password@10.0.0.5:6379/0'
CONCURRENCY = 16
```

`REDIS_URL` 未设置时由 `REDIS_HOST` / `REDIS_PORT` / `REDIS_USER` / `REDIS_PASSWORD` / `REDIS_DB` 拼出。
Sentinel / Cluster 见 [Redis 高可用](../deployment/redis-ha.md)。

### 方式二：命令行临时切换

settings.py 保持 `CrawloConfig.auto(...)`（Redis 地址已填好）时，可以只在启动时切换：

```bash
crawlo run my_spider --mode distributed
```

启动日志中应看到：

```text
[crawlo.framework] - INFO: Run mode: distributed, Queue type: redis_stream
[RuntimeEngine] - INFO: Cluster initialized: worker=host-41921-a028a095, heartbeat=15s, failover=15s, rate_limit=off, dynamic_config=off
```

没有 `Cluster initialized` 这一行，说明集群组件没有启用（通常是 `RUN_MODE` 不是 `distributed`）。

### Redis 不可用时

分布式模式启动前会检查 Redis，连不上直接以退出码 1 失败，**不会**降级为内存队列：

```text
检查 Redis 连接: redis://127.0.0.1:6379/0
Redis 连接检查失败: 无法连接到 Redis 服务器 redis://127.0.0.1:6379/0
```

---

## 3. 启动多个 worker

每个 worker 就是一个普通的 `crawlo run` 进程，在同一台机器或多台机器上各启动一个即可，没有主从之分：

```bash
# 机器 A
crawlo run my_spider

# 机器 B（可以随时加入，也可以晚于 A 启动）
crawlo run my_spider
```

- **种子只生成一次**：抢到种子锁的 worker 运行 `start_requests`，其余 worker 只消费队列，日志中会看到
  `another Worker is generating seed URLs, skipping start_requests`。种子 worker 在生成完之前退出时由其他 worker 接手，见[常见问题](#6-常见问题)。
  1.8.2 起种子按批（最多 64 个）去重与入队、队列长度按批检查，种子 worker 在生成间隙照常消费队列
  （1.8.1 及以前每个种子单独入队，单个 worker 每秒约入队 800 个种子，持种子锁的 worker 几乎处理不到页面）。
- **并发按 worker 计算**：`CONCURRENCY`、`DOWNLOAD_DELAY`、`CONCURRENCY_PER_DOMAIN` 都是每个 worker 各自生效；
  N 个 worker 的总并发是 N 倍。需要所有 worker 共享按域名的限速时开启 `DISTRIBUTED_RATE_LIMIT_ENABLED`，
  见[分布式架构](../distributed_architecture.md)。
- **日志按 worker 分文件**：分布式模式下日志文件名自动追加 worker ID（如 `logs/my_project.host-41921-a028a095.log`），
  不需要时设 `LOG_FILE_WORKER_ID = False`。
- **所有 worker 用相同的启动参数**：`-a` 爬虫参数、`-s` 覆盖项应保持一致；只有种子 worker 运行 `start_requests`，
  但回调在所有 worker 上执行。
- **数据输出**：每个 worker 有自己的管道实例。写本地文件（JSON Lines / CSV）时每个 worker 各写一个文件（多台机器上文件分散在各自本地）；
  需要汇总时用数据库管道，见 [Item 与管道](items-pipelines.md)。

实测：两个 worker 同时启动抓取 400 个详情页，一个生成种子、两个共同消费，结果不重不漏：

```text
worker 1: item_successful_count 220
worker 2: item_successful_count 180      合计 400，按 URL 去重后 400
```

Docker Compose（`docker compose up --scale crawler=N`）与 Kubernetes（Deployment `replicas` / HPA）的编排方式见
[Docker 部署](../deployment/docker-deployment.md)与 [Kubernetes 部署](../deployment/kubernetes-deployment.md)；
本地一键起 5 个 worker 的完整演示见 [5 Worker 分布式测试](distributed-test.md)。

### worker 何时退出

| 情况 | 行为 |
|---|---|
| 任务全部完成 | leader 确认种子已全部生成、队列为空、所有 worker 无在途请求后广播 `shutdown`，所有 worker 一起退出（`DISTRIBUTED_COORDINATED_SHUTDOWN_ENABLED`，默认开启） |
| 长时间没有任务 | 连续空闲 `DISTRIBUTED_WORKER_IDLE_TIMEOUT` 秒（默认 120，0 = 不按空闲退出）后退出；种子尚未全部生成时不计空闲 |
| Ctrl+C / SIGTERM | 优雅退出：停止取新任务，在 `CLUSTER_GRACEFUL_SHUTDOWN_TIMEOUT` 秒内处理完在途请求、刷出管道后注销；关闭原因为 `shutdown` |
| `crawlo cluster shutdown` | 所有在线 worker 停止，见下节 |

---

## 4. 集群控制：`crawlo cluster`

```bash
crawlo cluster state    <project> <spider>                 # 查看控制状态、worker 数、队列长度
crawlo cluster pause    <project> <spider>                 # 暂停所有 worker
crawlo cluster resume   <project> <spider>                 # 恢复
crawlo cluster shutdown <project> <spider> [--no-cleanup]  # 停止所有 worker
crawlo cluster reset    <project> <spider>                 # 清除残留的控制状态与 leader 锁（兜底）
```

- `<project>` 是 `PROJECT_NAME`，`<spider>` 是爬虫的 `name`，两者都必须写。
- 这些命令不读取项目 settings，Redis 地址按 `--redis-url` > 环境变量 `CRAWLO_REDIS_URL` > `REDIS_URL` >
  `redis://127.0.0.1:6379/0` 的顺序取，可以在任何能访问 Redis 的机器上执行。

```bash
export CRAWLO_REDIS_URL=redis://10.0.0.5:6379/0
```

### 查看状态

```text
$ crawlo cluster state my_project my_spider
[cluster] project=my_project spider=my_spider namespace=crawlo:my_project:my_spider
  control:state      = <running (no key)>
  lock:leader        = cf38c601-0e3d-4c45-a14a-022d0e3a...
  registry workers   = 2 total / 2 alive (heartbeats)
  stream xlen        = main:1162  high:0  dead_letter:0
```

`registry workers` 是已注册 / 心跳存活的 worker 数；`stream xlen` 是普通、高优先级与死信三个 Stream 的长度。

### 暂停、恢复、停止

```text
$ crawlo cluster pause my_project my_spider
[cluster pause] my_project/my_spider ...
✓ pause 成功：SET control:state = paused + PUBLISH control:pause 发出

$ crawlo cluster resume my_project my_spider
[cluster resume] my_project/my_spider ...
✓ resume 成功：SET control:state = running + PUBLISH control:resume 发出

$ crawlo cluster shutdown my_project my_spider
[cluster shutdown] my_project/my_spider  cleanup=True ...
✓ shutdown 成功：SET control:state = shutdown + PUBLISH control:shutdown 发出，已删除 lock:leader
  control:state 保持 shutdown：Worker 全部退出后，下次启动由 CLUSTER_AUTO_CLEAR_SHUTDOWN_ON_START 自动清除，或执行 crawlo cluster reset
```

- 命令同时写入持久化的 `control:state` 并发布 Pub/Sub 消息：在线 worker 立即生效，错过消息的 worker 最迟在
  `CLUSTER_CONTROL_POLL_INTERVAL`（默认 5 秒）后生效。暂停期间 worker 保持在线、不取新任务。
- `shutdown` 只让 worker 退出，**不清空队列**：队列中未处理的任务与去重指纹都保留。之后重新启动 worker 会接着处理剩余任务——
  实测在 1500 个任务处理到 626 个时执行 `shutdown`，重新启动一个 worker 后处理完剩余 874 个，启动日志提示：

  ```text
  [RuntimeEngine] - WARNING: [AutoFix P3-B-02] 检测到 control:state = shutdown 残留，但 registry 中只有 1 个活跃 Worker（本 Worker 自己）。 已自动重置 control:state → running，避免上次异常退出导致本次启动即退出。
  ```

  这是 `CLUSTER_AUTO_CLEAR_SHUTDOWN_ON_START`（默认开启）的效果。关闭它时需要先执行 `crawlo cluster reset`。
- `--no-cleanup`：不删除 leader 锁。

### 兜底重置

所有 worker 都已退出，但 `control:state` 残留 `shutdown` / `paused`（或 leader 锁残留）导致新 worker 启动即退出时：

```text
$ crawlo cluster reset my_project my_spider
[cluster reset] namespace=crawlo:my_project:my_spider 即将执行：
  - SET  crawlo:my_project:my_spider:control:state = running   （替代 shutdown/paused 残留）
  - DEL  crawlo:my_project:my_spider:lock:leader                （清孤立 Leader 锁）

确认执行? [y/N] y
  ✓ control:state → running
  ✓ lock:leader deleted
  ℹ registry:heartbeats = 0，确认集群当前无活跃 Worker，reset 安全。

reset 完成：Worker 下次启动将正常进入 running 状态。
```

`reset` 需要交互确认；提示 `registry:heartbeats 仍有 N 条记录` 时说明还有 worker 在运行，应先停止它们。

---

## 5. 死信：`crawlo dead-letter`

### 什么会进死信

分布式模式下每个任务是 Stream 中的一条消息，处理失败时按错误类型决定去向：

| 失败类型 | 去向 |
|---|---|
| 网络错误（超时、连接被拒等）、未知异常 | 重新入队，消息的重试计数 +1 |
| 被有意放弃的请求（HTTP 错误状态码过滤、Offsite 过滤等）、错误信息含 404 / 500 的异常 | 直接确认，不重投、不进死信 |
| 同一消息累计投递达到 `STREAM_DELIVERY_COUNT_LIMIT` 次（默认 5，含 worker 崩溃后被回收的投递） | 转入死信流 `{ns}:stream:failed` |

注意它与请求层重试的区别：`MAX_RETRY_TIMES`（默认 3）是一次投递内 RetryMiddleware 的下载重试次数；
`STREAM_DELIVERY_COUNT_LIMIT` 是队列层的投递次数。一个始终连不上的 URL 最多被下载
`(1 + MAX_RETRY_TIMES) × STREAM_DELIVERY_COUNT_LIMIT` 次后进入死信。完整规则见
[队列后端与投递语义](../concepts/queues.md#3-stream-的确认重投与回收)。

### 查看与重放

命令格式与 `crawlo cluster` 相同（Redis 地址的取法也相同）：

```bash
crawlo dead-letter stats  <project> <spider>                      # 统计
crawlo dead-letter list   <project> <spider> [--limit N]          # 最近 N 条（默认 20）
crawlo dead-letter retry  <project> <spider> [--count N]          # 单轮重新入队（默认最多 100 条）
crawlo dead-letter replay <project> <spider> [--max-per-round N] [--interval S] [--rounds N]
```

```text
$ crawlo dead-letter stats my_project broken
项目: my_project/broken
待处理: 0
Pending: 0
死信:   2
死信率: 100.0%

$ crawlo dead-letter list my_project broken --limit 5
死信队列: crawlo:my_project:broken:stream:failed (共 2 条，显示最近 2 条)
------------------------------------------------------------

[消息 1798292277535-0...]
  dead_at: 1798292277.535821
  dead_reason: failed
  retry_count: 1
...
```

`list` 只显示 `dead_at` / `dead_reason` / `retry_count`；要看是哪个 URL，用 `redis-cli XRANGE crawlo:{project}:{spider}:stream:failed - + COUNT 5`
查看消息的 `data` 字段。

排除故障原因（如目标站恢复、修好代理）后重新入队：

```text
$ crawlo dead-letter replay my_project broken --max-per-round 1
[第 1 轮] 重放 1 条，剩余死信 1
单轮模式结束：剩余 1 条（使用 --interval <秒> 开启循环重放）

$ crawlo dead-letter retry my_project broken
重新入队 1/1 条死信到 crawlo:my_project:broken:stream:tasks
```

- 重放把消息放回主 Stream（重试计数归零）并从死信流删除，不会重复入队。
- 重放只是把任务放回队列，**需要有 worker 在运行**（或之后启动 worker）才会被处理。
- `replay --interval 60` 每 60 秒重放一轮，直到死信清空、达到 `--rounds` 上限或 Ctrl+C；后台定期重放建议用 cron 调用单轮命令。
- 死信流按 `STREAM_MAX_LENGTH` 的 1/10 近似裁剪，只保留最近的死信，请及时处理。

---

## 6. 常见问题

**Q：第二次运行同一个爬虫抓到 0 条？**
分布式模式的请求去重指纹保存在 Redis（`{ns}:dedup:request`），跨运行保留。第二次运行时种子请求全部被过滤，统计中可以看到
`AioRedisFilter/filtered_count`。需要重新抓取时删除去重键（`redis-cli DEL crawlo:{project}:{spider}:dedup:request`），
或用 `REDIS_TTL` 让指纹过期。`crawlo run --fresh` 只删除检查点，不清除去重指纹，详见[去重与队列用法](dedup-queue.md)。

**Q：新启动的 worker 马上退出了？**
先执行 `crawlo cluster state` 查看 `control:state`。若为 `paused` 用 `crawlo cluster resume`；若为 `shutdown` 且仍有其他 worker
在线，说明集群正在停止，等它们退出后再启动；所有 worker 都已退出仍残留时执行 `crawlo cluster reset`。

**Q：`crawlo cluster pause` 对我的 worker 没有效果？**
确认 worker 启动日志中有 `Cluster initialized`。`RUN_MODE='auto'` 时即使用了 Redis 队列也不启用集群组件；另外检查
`<project>` 是否为 `PROJECT_NAME`（不是目录名）、`<spider>` 是否为爬虫 `name`，以及命令连的是否是同一个 Redis
（`--redis-url` / `CRAWLO_REDIS_URL`）。

**Q：一个 worker 崩溃（kill -9、宕机）了，它手上的任务会丢吗？**
队列层不会：未确认的消息留在 Stream 的 pending 列表中，由三条路径回收——leader 的 failover（心跳超过
`CLUSTER_WORKER_TIMEOUT`，默认 90 秒，再经 30 秒确认）、空闲 worker 的主动扫描（pending 超过
`DISTRIBUTED_IDLE_XCLAIM_MIN_IDLE`，默认 120 秒）、以及新 worker 启动时的孤儿回收。投递语义是"至少一次"，被回收的任务可能被处理两次，
写库请做幂等（见[可靠性与故障恢复](../concepts/distributed-reliability.md)）。
管道层：一个请求要等它产出的数据全部经过管道后才确认（默认引擎与 `LEGACY_ENGINE = True` 相同）；1.8.1 起 JSON Lines / CSV 管道在每条数据写入文件
（flush 到操作系统）后才返回，所以 kill -9 不会丢失已确认请求的数据（1.8.0 及以前 JSON Lines 每 100 条落盘一次，
实测崩溃 worker 丢失了 29 条已确认的数据）。仍需注意：写入只保证交给操作系统，整机掉电不在保证范围内；
数据项去重：1.8.1 起去重管道只先检查，数据通过整条管道链（写入完成）后才登记指纹，被杀 worker 在途请求产出、
尚未写出的数据不会留下指纹，回收重抓的同内容数据正常写入（1.8.0 及以前在写入之前就登记，重抓的数据被当作重复丢弃）。
代价是两个 worker 几乎同时处理同内容数据时（都在对方登记之前完成检查），两条都可能写入，下游仍需幂等。
种子层：生成种子的 worker 在 `start_requests` 尚未执行完时被杀，1.8.1 起由在线的其他 worker 接手：种子锁失效
（持有者心跳超过 `CLUSTER_WORKER_TIMEOUT`，或锁已释放 / 过期）后，某个 worker 抢到锁并重新运行 `start_requests`
（日志 `taking over start_requests`），已入队 / 已抓过的种子由 Redis 请求去重过滤，不会重复抓取；`dont_filter=True`
的种子不经去重，会再处理一次。种子全部生成之前（集群级标记 `seed:done` 写入之前），其他 worker 不因队列暂时为空而按空闲退出，
leader 也不发起协调退出。1.8.0 及以前其他 worker 不接手，消费完队列即以 finished 退出，未生成的种子页全部漏抓
（实测 600 页种子、生成到约 300 页时被杀，漏抓 293 页）。种子 worker 健在、只是生成慢时不会被接手（锁每 60 秒续期，以心跳判断存活）。
正常停止请用 Ctrl+C / SIGTERM，对数据完整性要求高时用数据库管道并做幂等写入。

**Q：如何扩容、缩容？**
扩容直接启动新的 worker，它会注册并开始从队列取任务；缩容向要下线的 worker 发送 SIGTERM，让它处理完在途请求后退出。
不要用 kill -9 缩容。K8s 下的优雅停机配置见 [Kubernetes 部署](../deployment/kubernetes-deployment.md)。

**Q：如何监控集群？**
`crawlo cluster state` 适合临时查看；长期监控（队列积压、死信数、worker 数）见[监控与告警](../deployment/monitoring-alerting.md)
与 [Prometheus 集成](prometheus-integration.md)。

**Q：从 1.7 升级正在运行的分布式集群？**
见[升级与回滚](../deployment/upgrade-rollback.md)与 [1.7 → 1.8 升级指南](../migration/1.7-to-1.8.md)，混合版本期间需要设置
`QUEUE_SERIALIZATION_COMPAT`。

---

## 相关文档

- [分布式架构](../distributed_architecture.md)：组成、任务生命周期、协调退出
- [分布式 Worker 生命周期](../concepts/distributed-worker-lifecycle.md)：启动、维护循环、关闭的细节
- [分布式可靠性与故障恢复](../concepts/distributed-reliability.md)：投递语义、故障检测、幂等
- [Redis Key 说明](../concepts/redis-keys.md)：全部键名与清理方式
- [命令行参考](../reference/cli-reference.md#6-分布式运维)：`crawlo cluster` / `crawlo dead-letter` 全部选项
- [5 Worker 分布式测试](distributed-test.md)：本地多 worker 演示
- 生产部署：[Docker](../deployment/docker-deployment.md) · [Kubernetes](../deployment/kubernetes-deployment.md) ·
  [Redis 高可用](../deployment/redis-ha.md) · [监控与告警](../deployment/monitoring-alerting.md) ·
  [代理池](../deployment/proxy-rotation.md) · [升级与回滚](../deployment/upgrade-rollback.md)
