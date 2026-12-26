# Crawlo 三种部署模式详解

> 从单机调试到多节点集群，说明三种部署模式的设计差异。本文描述 1.8 默认的新运行时（`LEGACY_ENGINE = False`）。
> 运行时组件见[核心架构](concepts/architecture.md)，队列语义见[队列后端与投递语义](concepts/queues.md)。

---

## 目录

- [1. 设计原则](#1-设计原则)
- [2. 三种部署模式总览](#2-三种部署模式总览)
- [3. 单机模式（standalone）](#3-单机模式standalone)
- [4. 多进程共享队列（auto + Redis）](#4-多进程共享队列auto--redis)
- [5. 分布式模式（distributed）](#5-分布式模式distributed)
- [6. 三种模式对比](#6-三种模式对比)
- [7. 模式切换：只改配置](#7-模式切换只改配置)
- [8. 共享的运行时](#8-共享的运行时)

---

## 1. 设计原则

> **同一份爬虫代码，能跑在单机上，也能跑在集群上。**

- 爬虫的 `parse()` 逻辑不需要关心自己跑在哪；
- 队列、去重、集群协调由 `RUN_MODE` 决定，从单机扩展到集群只改配置。

```
┌─────────────────────────────────────────────┐
│ 业务层（不变）                               │
│ Spider.parse() / Item / Pipeline             │
├─────────────────────────────────────────────┤
│ 基础设施层（按 RUN_MODE 切换）                │
│ 队列后端 / 去重过滤器 / ClusterNode           │
└─────────────────────────────────────────────┘
```

---

## 2. 三种部署模式总览

| 维度 | 单机 | 多进程共享队列 | 分布式 |
|------|------|---------------|--------|
| **配置** | `RUN_MODE='standalone'`（默认） | `RUN_MODE='auto'` | `RUN_MODE='distributed'` |
| **队列** | 内存优先级队列 | Redis ZSET（Redis 不可达时退回内存） | Redis Stream + 消费组 |
| **去重** | `MemoryFilter`（进程内） | `AioRedisFilter`（Redis SET） | `AioRedisFilter`（Redis SET） |
| **任务确认** | 无（进程内） | 无（出队即完成） | ACK / NACK |
| **投递语义** | 进程内 | 至多一次 | 至少一次 |
| **崩溃恢复** | 检查点续爬（需开启） | 已出队未完成的请求丢失 | 未确认消息被其他 worker 回收 |
| **节点协调** | 无 | 无（竞争消费） | 注册心跳、种子锁、leader（failover + 协调退出） |
| **外部依赖** | 无 | Redis | Redis 5.0+ |
| **适用场景** | 开发调试、单机抓取 | 多进程分担、可接受崩溃时丢失在途请求 | 生产环境、可靠性要求高 |

`RUN_MODE` 的预设只填补未显式设置的 `QUEUE_TYPE` / `FILTER_CLASS` / `DEFAULT_DEDUP_PIPELINE`；
settings.py 中显式写出的值保留（`LEGACY_RUN_MODE_OVERRIDES = True` 恢复 1.7 的无条件覆盖）。

---

## 3. 单机模式（standalone）

零外部依赖、即装即用，适合开发调试与单机抓取。

```
┌───────────────────────── 单进程 ─────────────────────────┐
│ start_requests → SeedFeeder → Scheduler(内存队列 + MemoryFilter) │
│ RuntimeDispatcher → Limiter → 中间件 → Downloader          │
│ callback / errback → 子请求入队 / Item → Pipeline           │
│ 检查点（可选）：本地文件                                      │
└──────────────────────────────────────────────────────────┘
```

- **内存优先级队列**（`SpiderPriorityQueue`，基于 `asyncio.PriorityQueue`）：用户优先级数值越大越先出队，
  同优先级按入队顺序；支持按域名感知出队。
- **内存去重**：`MemoryFilter` 在进程内保存请求指纹，进程结束即释放；需要跨运行去重时用
  `MemoryFileFilter` 或 Redis 过滤器。
- **退出条件**：种子耗尽、无在途请求且队列为空时关闭。
- **检查点**：`CHECKPOINT_ENABLED = True` 时，关闭（如 Ctrl+C）会把队列与去重状态写入检查点，下次启动续爬，
  见[检查点系统](concepts/checkpoint-guide.md)。

```python
RUN_MODE = 'standalone'   # 默认值，可不写
```

局限：单进程；未开启检查点时进程崩溃会丢失队列；去重集合随抓取量增长。

---

## 4. 多进程共享队列（auto + Redis）

多个进程（可在多台机器上）共用一个 Redis 队列与去重集合，不需要集群管理，适合可接受偶发丢失的场景。

```
 ┌──────────────────────────┐
 │ Redis                    │
 │ ZSET queue:requests      │
 │ SET  dedup:request       │
 └──────────────────────────┘
     ▲ 出队（Lua ZPOPMIN）  ▲
 ┌───┴──────┐          ┌────┴─────┐
 │ Worker 1 │   ...    │ Worker N │
 └──────────┘          └──────────┘
```

- **Redis ZSET 队列**（`RedisPriorityQueue`）：载荷存在 `queue:requests:data` HASH 中，出队用 Lua 原子地
  弹出 member 并取走载荷。
- **竞争消费**：谁先弹出谁处理，没有任务分配器。
- **全局去重**：`AioRedisFilter` 用 `SADD` 写入 `dedup:request`，所有进程共享。
- **无 ACK**：请求出队即视为完成；进程在处理中崩溃时，这个请求丢失。没有注册、心跳与故障转移。
- **启动时探测 Redis**：Redis 可达时用 ZSET 队列与 Redis 去重，否则退回内存队列与 `MemoryFilter`。

```python
RUN_MODE = 'auto'
REDIS_HOST = '127.0.0.1'
REDIS_PORT = 6379
```

局限：至多一次投递；各进程独立判断"队列空且空闲"后退出，不协调；不能运行时暂停、限速或停止整个集群。
需要可靠性时用分布式模式。

---

## 5. 分布式模式（distributed）

生产级可靠性：至少一次投递、崩溃可恢复、集群可管理。

```
┌──────────────────────────── Redis 5.0+ ────────────────────────────┐
│ Stream + 消费组（tasks / tasks:high / failed）   dedup:*             │
│ registry:workers / heartbeats   lock:leader   seed:generator         │
│ control:state + Pub/Sub   config:*   rate:{domain}                   │
└─────────────────────────────────────────────────────────────────────┘
        ▲                       ▲                       ▲
┌───────┴───────┐       ┌───────┴───────┐       ┌───────┴───────┐
│ Worker 1      │       │ Worker 2      │       │ Worker N      │
│ 新运行时       │       │ 新运行时       │       │ 新运行时       │
│ ClusterNode   │       │ ClusterNode   │       │ ClusterNode   │
└───────────────┘       └───────────────┘       └───────────────┘
```

每个 worker 的集群职责由 `ClusterNode`（`crawlo/core/cluster_node.py`）承担：注册与心跳、种子锁、
leader 维护循环（failover 检测与协调退出）、控制消息、分布式 ACK 与可选的全局限速。引擎以组合方式持有它
（`engine._cluster_node`）；1.7 的 `ClusterMixin` 与 `DistributedCoordinator` 已并入 ClusterNode。

### 核心机制（摘要）

- **Stream + 消费组**：任务 `XADD` 进 Stream，worker 用 `XREADGROUP` 读取；成功 XACK + XDEL，可重试的失败 NACK 重投，
  达到 `STREAM_DELIVERY_COUNT_LIMIT`（默认 5）转入死信 `stream:failed`。
- **注册与心跳、两阶段故障检测**：心跳超过 `CLUSTER_WORKER_TIMEOUT` 先标记 suspect，观察期后仍未恢复才回收该 worker 的未确认消息。
- **leader**：持有 `lock:leader` 的 worker 执行 failover 检测与协调退出；锁过期后由其他 worker 接任。
- **种子锁**：只有抢到 `seed:generator` 的 worker 运行 `start_requests`，可以随时加入新 worker。
- **双流优先级**：用户优先级 ≥ `STREAM_HIGH_PRIORITY_THRESHOLD`（默认 100）进高优流，worker 先读高优流。
- **控制**：`crawlo cluster pause / resume / shutdown` 写入持久化的 `control:state`，并经 Pub/Sub 即时通知。

各机制的完整说明（含 Redis 命令序列与时序）见[分布式架构设计文档](distributed_architecture.md)；
操作步骤见[分布式部署指南](guides/distributed-deployment.md)。

```python
RUN_MODE = 'distributed'
REDIS_HOST = '127.0.0.1'
REDIS_PORT = 6379
```

或使用工厂方法：

```python
from crawlo.core.config import CrawloConfig

config = CrawloConfig.distributed(
    redis_host='10.0.0.1',
    redis_port=6379,
    concurrency=16,
)
```

详细规则见[分布式 Worker 生命周期](concepts/distributed-worker-lifecycle.md)、
[分布式可靠性与故障恢复](concepts/distributed-reliability.md)与[分布式架构设计文档](distributed_architecture.md)。

---

## 6. 三种模式对比

### 任务可靠性

| 场景 | 单机 | 多进程共享队列 | 分布式 |
|------|------|---------------|--------|
| 正常完成 | ✅ | ✅ | ✅ |
| 进程崩溃 | ⚠️ 未开检查点时队列丢失 | ❌ 在途请求丢失，队列中的保留 | ✅ 未确认消息被回收 |
| 下载失败 | 中间件重试（`MAX_RETRY_TIMES`） | 同左 | 同左，耗尽后 NACK 重投，最多 `STREAM_DELIVERY_COUNT_LIMIT` 次后进死信 |
| Redis 重启 | N/A | 取决于 Redis 持久化 | 取决于 Redis 持久化；消费组丢失时自动重建 |
| 重启续爬 | ⚠️ 需检查点 | ✅ 队列在 Redis 中 | ✅ 队列与 PEL 在 Redis 中 |

至少一次投递意味着同一请求可能被处理多次，存储端请做幂等，见
[分布式可靠性 · 重复处理与幂等](concepts/distributed-reliability.md#3-重复处理与幂等)。

### 集群管理能力

| 能力 | 单机 | 多进程共享队列 | 分布式 |
|------|------|---------------|--------|
| worker 注册 / 心跳 | N/A | ❌ | ✅ |
| 故障转移 | N/A | ❌ | ✅ 两阶段确认 |
| 只一个 worker 生成种子 | N/A | ❌（每个进程都运行 `start_requests`，靠去重过滤） | ✅ 种子锁 |
| 协调退出 | 自动 | ❌ 各自退出 | ✅ leader |
| 动态扩缩容 | N/A | ⚠️ 可加可减，减时丢在途请求 | ✅ |
| 暂停 / 恢复 / 停止 | N/A | ❌ | ✅ `crawlo cluster` |
| 死信 | N/A | ❌ | ✅ `crawlo dead-letter` |
| 全局限速 | N/A | ❌ | ✅ `DISTRIBUTED_RATE_LIMIT_ENABLED` |

`CONCURRENCY`、`DOWNLOAD_DELAY` 在多进程与分布式模式下都按进程各自生效，N 个 worker 的总速率约为单个的 N 倍，
见[并发与限流模型](concepts/concurrency.md)。

---

## 7. 模式切换：只改配置

```python
# 单机
RUN_MODE = 'standalone'

# 多进程共享队列
RUN_MODE = 'auto'

# 分布式
RUN_MODE = 'distributed'
```

命令行可临时覆盖：`crawlo run my_spider --mode distributed`；也可用环境变量 `CRAWLO_MODE`。

爬虫代码不变：

```python
from crawlo import Spider


class MySpider(Spider):
    name = 'my_spider'

    async def parse(self, response):
        yield {'title': response.css('h1::text').get()}
        next_href = response.css('.next::attr(href)').get()
        if next_href:
            yield response.follow(next_href)
```

注意 1.8 之前 `crawlo startproject` 生成的 settings.py 显式写了 `QUEUE_TYPE = 'memory'` 等，切换到
`'distributed'` 时请一并删除这几行（框架会对分布式模式下显式的内存组件告警），见[迁移指南](migration/1.7-to-1.8.md)。

### 切换路径建议

```
开发阶段             多进程分担              生产 / 大规模
standalone    →     auto + Redis     →     distributed
（内存）              （ZSET）                （Stream + 消费组）
```

---

## 8. 共享的运行时

三种模式运行同一套新运行时（`crawlo/core/runtime/`），组件与数据流见[核心架构](concepts/architecture.md)。
差异只在可替换的部件：

| 部件 | 单机 | 多进程共享队列 | 分布式 |
|------|------|---------------|--------|
| 队列后端 | `SpiderPriorityQueue` | `RedisPriorityQueue` | `RedisStreamQueue` |
| 去重 | `MemoryFilter` | `AioRedisFilter` | `AioRedisFilter` |
| 集群协调 | 无 | 无 | `ClusterNode` |
| 检查点 | 本地文件 | 本地文件 | 本地文件；未确认消息留在 Redis PEL |

`QueueManager` 按后端声明的能力（`crawlo.queue.protocol`）调用后端，运行时不按模式分支。

---

*更多详情：[核心架构](concepts/architecture.md) | [分布式架构设计文档](distributed_architecture.md) |
[部署模式配置指南](guides/configuration/run-modes.md) | [分布式部署指南](guides/distributed-deployment.md) | [生产部署](deployment.md)*
