# Crawlo 稳定性长跑报告

> 工具：`scripts/stress_run.py`（轮次压测：RSS / ResourceScope 对象斜率 / 事件循环延迟 / Redis 连接数）
> 验收标准（ROADMAP E2）：24h 后 RSS 增长 < 阈值、无泄漏告警、事件循环延迟 P99 达标。

## 状态

| 项目 | 状态 |
|---|---|
| 短跑验证 | ✅ 2026-08-24 通过 |
| **1.8.0a2 两小时长跑（TEST-15）** | ✅ 2026-12-12 通过（见下节） |
| **1.8.0rc1 24 小时长跑** | ✅ 2026-12-15 通过（第二轮，见下节） |

## 1.8.0a2 两小时长跑（2026-12-12，TEST-15）

验收标准（a2）：对象泄漏斜率 ≈ 0（< 0.05 / 轮）、事件循环延迟 P99 < 100 ms。
工具：`scripts/stress_run.py`（本版扩展：按时长运行、全程采样事件循环延迟、psutil 句柄数、
RSS 斜率、分布式多 worker + Redis 内存曲线）；目标为 `examples/real_world_catalog` 对本地 mock 站。
本机 macOS（Apple Silicon），Python 3.12，Redis 8.12.2（独立实例，127.0.0.1:6390）。

### 单机（内存队列 + 内存去重），2 小时

```bash
python scripts/stress_run.py --duration 7200 --interval 5 --warmup 3 --start-server \
    --report standalone_2h.json --markdown standalone_2h.md
```

| 指标 | 结果 |
|---|---|
| 轮次 / item | 927 轮 / 9270 条 |
| 对象泄漏斜率（Crawler / CrawlerProcess） | 0.0 / 0.0 ✅ |
| 事件循环延迟 p50 / p95 / p99 / max | 2.1 / 2.2 / **6.8** / 60.7 ms ✅ |
| RSS | 67.0 → 70.6 MB，斜率 0.48 MB/h（跳过前 10% 采样） |
| 文件描述符 | 10 → 10 |

### 分布式（redis_stream，3 个 worker + 真实 Redis），2 小时

```bash
python scripts/stress_run.py --mode distributed --workers 3 --duration 7200 --interval 5 \
    --warmup 3 --window 60 --redis-url redis://127.0.0.1:6390/0 --start-server \
    --report distributed_2h.json --markdown distributed_2h.md
```

| 指标 | worker0 | worker1 | worker2 |
|---|---|---|---|
| 轮次 / item | 355 / 1243 | 355 / 1183 | 355 / 1134 |
| 对象泄漏斜率 | 0.0 ✅ | 0.0 ✅ | 0.0 ✅ |
| 事件循环延迟 p99 | **7.2 ms** ✅ | **6.8 ms** ✅ | **7.0 ms** ✅ |
| RSS / 斜率 | 71.5 → 81.8 MB / 1.6 MB/h | 70.6 → 81.0 MB / 1.5 MB/h | 70.1 → 80.3 MB / 1.3 MB/h |
| 文件描述符 | 10 → 10 | 10 → 10 | 10 → 10 |

Redis：used_memory 1.76 → 1.82 MB（峰值 2.06 MB），斜率 ≈ 0；连接数峰值 21。
（每个 60 秒时间窗使用独立命名空间，协调进程定期删除过期时间窗的键，曲线反映框架本身而非测试数据累积。）

### 长跑中发现并修复的问题

- **auto 模式启动阻塞事件循环约 4 秒**：`CrawloConfig.auto` 同步探测 Redis，redis-py 6+ 默认对连接失败
  重试 3 次并退避；本机 6379 无 Redis 时每次启动爬虫都阻塞约 4 秒。首次单机长跑因此事件循环延迟 p99 达
  3.5 秒（不通过）；修复（f93d245：关闭探测重试、结果缓存 30 秒）后重跑，即上表结果。
  分布式长跑在修复前执行，worker 的 max 约 5 秒即同一原因（出现频率 < 1%，不影响 p99），未重跑。
- 单机长跑两次被外部 SIGTERM 中断（与执行环境的会话管理有关，非框架问题），最终一次由 launchd 托管完成。

### 结论

两项验收标准均达标：预热后对象计数零增长，事件循环延迟 p99 约 7 ms；文件描述符不增长；
RSS 小幅上升（0.5–1.6 MB/h）；rc1 的 24 小时长跑确认这部分来自压测脚本自身，框架 RSS 平稳（见下节）。

## 短跑实测（2026-08-24，本地）

```text
命令: python scripts/stress_run.py --rounds 6 --interval 2 --warmup 1 \
        --report /tmp/stress_short.json
结果: RSS 增长 13.3 MB | 泄漏斜率 {CrawlerProcess: 0.0, Crawler: 0.0}
      事件循环延迟 p50=0.016ms p95=0.034ms p99=0.034ms
```

结论：预热后对象计数零增长，短窗口内无资源泄漏迹象；RSS 首轮抬升属
解释器/连接池常驻开销，后续轮次平稳。

## 1.8.0rc1 24 小时长跑（2026-12-13 至 12-15）

环境：Apple M6（32 GB）、macOS 27.0、Python 3.12.15；Redis 7 本机独立实例；mock 站点由脚本在本机启动。
单机与分布式各一个进程组，由 launchd 托管（避免会话管理发出的 SIGTERM 中断，见 a2 一节）。

```bash
# 单机：内存队列 + 内存去重，每 5 秒一轮
python scripts/stress_run.py --duration 86400 --interval 5 --start-server \
    --report standalone.json --markdown standalone.md
# 分布式：redis_stream，3 个 worker + 真实 Redis
python scripts/stress_run.py --mode distributed --workers 3 --duration 86400 --interval 5 \
    --redis-url redis://127.0.0.1:6390/0 --base-url http://127.0.0.1:9201 --start-server \
    --report dist.json --markdown dist.md
```

### 第二轮（正式结果）：`080c6b3`，2026-12-14 21:11 → 12-15 21:11

| 进程 | 轮次 | 对象泄漏斜率 | 事件循环延迟 p50 / p95 / p99 / max | RSS 起 → 止（斜率） | FD |
|---|---|---|---|---|---|
| 单机 | 11719 | 0.0 / 轮 | 2.12 / 2.20 / 7.46 / 104.8 ms | 65.7 → 63.4 MB（−0.28 MB/h） | 7 → 7 |
| 分布式 worker0 | 6931 | 0.0 / 轮 | 2.12 / 2.20 / 2.26 / 67.5 ms | 65.7 → 64.7 MB（−0.31 MB/h） | 8 → 8 |
| 分布式 worker1 | 6941 | 0.0 / 轮 | 2.12 / 2.19 / 2.26 / 252.6 ms | 65.9 → 64.9 MB（−0.23 MB/h） | 8 → 8 |
| 分布式 worker2 | 6862 | 0.0 / 轮 | 2.12 / 2.19 / 2.25 / 75.7 ms | 65.9 → 65.0 MB（−0.23 MB/h） | 8 → 8 |

- 泄漏检测对象：`CrawlerProcess`、`Crawler`、`PipelineManager`，分布式另含 `AioRedisFilter`，预热后计数零增长。
- Redis：内存 1.76 → 1.82 MB（斜率约 0 MB/h，17261 个采样点），连接数 1 → 8（3 个 worker 的常驻连接，不随轮次增长）。
- 延迟 p50 约 2 ms 为采样器自身的调度粒度；max 的偶发尖峰（< 0.01% 的样本）未影响 p99。

### 第一轮：`34ee382`，2026-12-13 21:06 → 12-14 21:06

对象计数、事件循环延迟、FD 与第二轮一致，均通过；但 RSS 在 24 小时内线性上涨约 36 MB（单机 1.39 MB/h，
三个 worker 1.27–1.28 MB/h）。排查结论：上涨来自压测脚本本身——`stress_run.py` 把每 0.1 秒一个的延迟样本与
每轮快照全部保留在内存中（约 2.5–3 KB/轮）。经 tracemalloc 与 a2 / b1 / 当前版本（两种引擎）各 400–1000 轮对照，
框架在同一进程内重复运行不增长内存。脚本改为直方图计延迟、快照最多 500 条等间隔点（`080c6b3`）后重跑，即第二轮。

### 长跑中发现并修复的问题

- **分布式 worker 的去重管道忽略 `REDIS_URL`**：`RedisDedupPipeline`、auto 模式 Redis 探测、自适应选择器的 Redis
  后端只按分项连接，长跑的 worker 把 item 指纹写到了默认 127.0.0.1:6379（`6f0fc03`）。
- `crawlo cluster shutdown` 默认不生效、重新入队重复扣减优先级等（`34ee382`，见 CHANGELOG）。

### 结论

**通过。** 24 小时内单机与 3 worker 分布式均无对象泄漏，文件描述符与 Redis 连接不增长，事件循环延迟 p99
在 2.3–7.5 ms，RSS 平稳（略降）。ROADMAP E2 的三项验收标准全部达成。

## 附：基准补充指标（v1.7.4）

分布式模式每请求 Redis 命令数基线（`benchmark.py --distributed`，
2026-08-24 本地 11 请求冒烟）：**20.5 ops/request**。
该值是后续"入队管道化"优化（1.8+ 候选）的对照基线；优化目标为显著降低
该比值且不改变可靠性语义（SADD 去重与 XACK 均不可省略或合并到丢失语义）。
