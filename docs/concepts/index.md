# 核心概念

深入理解 Crawlo 的设计与运行规则。以下文档描述 1.8 默认的新运行时（`LEGACY_ENGINE = False`）；
只适用于现有引擎（`LEGACY_ENGINE = True`）的行为在各文档中单独标注。

## 架构与运行时

### [架构设计](architecture.md)
- 新运行时的组件与职责
- 三种部署模式摘要
- 数据流

### [核心组件](core-components.md)
- 下载器、调度器、中间件、管道、爬虫的功能与配置

### [请求生命周期](request-lifecycle.md)
- 入队来源与去重、depth 与优先级
- 中间件钩子的返回值语义
- callback / errback 路由规则
- 重试（inline / requeue）与跨进程传递

### [爬虫生命周期](spider-lifecycle.md)
- 爬虫钩子（`start_requests`、`spider_opened`、`spider_closed`）
- 启动顺序、退出条件与关闭顺序

### [并发与限流模型](concurrency.md)
- Limiter：全局 / 按域名并发、槽外域名间隔
- 预取预算与按域名感知出队
- Redis 队列头阻塞（已知局限）
- 分布式：每 worker 生效的间隔与全局限速

### [队列后端与投递语义](queues.md)
- 内存 / Redis ZSET / Redis Stream 的语义对比
- Stream 的确认、重投、死信与回收
- 队列上限、种子水位与序列化兼容

### [错误处理机制](error-handling.md)
- 异常体系与各层职责
- 统计键与日志级别
- 在 errback 中处理失败

### [中间件链](middleware-chain.md) · [中间件参考](middleware-reference.md)
- 执行顺序与优先级
- 内置中间件

### [三种部署模式详解](../architecture-overview.md)
- standalone / auto / distributed 的队列、去重、投递语义与集群能力对比

用法类文档（[检查点](checkpoint-guide.md)、[去重与队列用法](../guides/dedup-queue.md)等）见"编写爬虫"与"配置与运行"栏目。

## 分布式

分布式相关文档集中在"分布式"栏目，从[分布式部署指南](../guides/distributed-deployment.md)开始。

### [分布式 Worker 生命周期](distributed-worker-lifecycle.md)
- ClusterNode 的职责
- 启动、运行、leader 与协调退出、关闭

### [分布式可靠性与故障恢复](distributed-reliability.md)
- 至少一次投递
- failover 与三条回收路径
- 重复处理、网络分区与死信

### [Redis Key 说明](redis-keys.md)
- 分布式模式下各 Redis Key 的用途

### [分布式架构设计文档](../distributed_architecture.md)
- 组成、任务生命周期、协调退出、控制命令

## 阅读建议

1. 先读[架构设计](architecture.md)了解整体；
2. 写爬虫时重点看[请求生命周期](request-lifecycle.md)与[错误处理机制](error-handling.md)；
3. 调优吞吐看[并发与限流模型](concurrency.md)与[队列后端](queues.md)；
4. 部署分布式前读两篇分布式文档。
