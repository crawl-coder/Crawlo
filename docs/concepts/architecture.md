# 核心架构与部署模式

Crawlo 是基于 asyncio 的单进程异步框架；分布式部署时多个进程通过 Redis 共享队列与集群状态。
1.8 起默认运行新运行时（`crawlo/core/runtime/`，`LEGACY_ENGINE = False`）；`LEGACY_ENGINE = True` 回到现有引擎，计划 2.0 删除。

## 1. 整体结构

```mermaid
graph LR
 Seeds[start_requests] -- SeedFeeder --> Sink[RequestSink]
 Sink --> Scheduler[Scheduler<br/>去重 + 队列]
 Scheduler -- 出队 --> Dispatcher[RuntimeDispatcher]
 Dispatcher -- 每请求一个任务 --> Limiter[Limiter<br/>唯一限流点]
 Limiter --> MW[MiddlewareManager]
 MW --> Downloader[Downloader]
 Downloader --> MW
 MW -- Response / Failure --> Spider[callback / errback]
 Spider -- Request --> Sink
 Spider -- Item --> Pipeline[Pipelines]
 Dispatcher -. 分布式 .- Cluster[ClusterNode]
```

| 组件 | 职责 |
|---|---|
| `RuntimeBuilder` | 唯一组合根：按依赖顺序构造并打开调度器、下载器、管道、中间件管理器，关闭时逆序 |
| `Scheduler` / `QueueManager` | 去重、深度与优先级、队列后端（内存 / Redis ZSET / Redis Stream） |
| `SeedFeeder` | 按种子水位从 `start_requests` 拉取种子 |
| `RequestSink` | 框架内部入队的唯一入口，按来源决定去重与容量策略 |
| `RuntimeDispatcher` | 事件驱动主循环、预取预算、按域名感知出队、退出状态机 |
| `Limiter` | 全局与按域名并发、槽外域名间隔、分布式令牌 |
| `MiddlewareManager` | 唯一的下载中间件链（请求 / 响应 / 异常钩子、重试与改派） |
| `RequestRunner` / `OutputHandler` | 执行单个请求：下载、callback / errback 路由、输出当场处理、ACK |
| `ClusterNode` | 分布式模式下本 worker 的集群角色：注册心跳、种子锁、failover、协调退出、控制消息 |

各部分的规则见：[请求生命周期](request-lifecycle.md)、[并发与限流模型](concurrency.md)、
[队列后端与投递语义](queues.md)、[分布式 Worker 生命周期](distributed-worker-lifecycle.md)。

---

## 2. 部署模式

| 模式 | `RUN_MODE` | 队列 | 投递语义 | 适用场景 |
|---|---|---|---|---|
| 单机 | `standalone`（默认） | 内存 | 进程内；可用检查点续爬 | 开发调试、单机抓取 |
| 多进程共享队列 | `auto` | Redis ZSET（Redis 不可达时退回内存） | 至多一次 | 多进程分担、可接受崩溃时丢失在途请求 |
| 分布式 | `distributed` | Redis Stream + 消费组 | 至少一次（ACK、故障回收、死信） | 生产环境，可靠性要求高 |

三种模式下用户优先级的含义一致（数值越大越优先），爬虫代码无需修改。差异在于出队顺序细节
（Stream 只分两档）、可靠性与按域名出队能力，见[队列后端与投递语义](queues.md)。

`DOWNLOAD_DELAY` 与 `CONCURRENCY` 在分布式下按 worker 生效；集群总速率用分布式全局限速控制，
见[并发与限流模型](concurrency.md#5-分布式每-worker-生效的间隔与全局限速)。

各模式的完整对比（去重、崩溃恢复、集群管理能力、切换方法）见[三种部署模式详解](../architecture-overview.md)；
分布式实现见[分布式架构设计文档](../distributed_architecture.md)，操作步骤见[分布式部署指南](../guides/distributed-deployment.md)。

---

## 3. 数据流

1. SeedFeeder 在队列低于水位时从 `start_requests` 取种子，经 RequestSink 交给 Scheduler 去重入队。
2. 主循环出队，为每个请求创建一个任务；任务先在 Limiter 等到可以开始（域名间隔、并发槽）。
3. 请求经中间件链 `process_request` 到下载器，响应经 `process_response` 返回；异常经 `process_exception`。
4. 响应交给 callback，失败按规则交给 errback；它们产出的 Request 作为子请求入队（depth 自动 +1），Item 进入管道。
5. 请求结束：分布式下确认 Stream 消息，释放 Limiter 槽。
6. 种子耗尽、无在途请求且队列为空时（分布式由 ClusterNode 判断）关闭爬虫，组件按打开的逆序关闭。
