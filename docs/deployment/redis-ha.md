# Redis 高可用与生产验证指南

> 覆盖四类生产验证：**Redis HA 实测 / 长跑稳定性 / 性能基准 / 故障注入**。
> 工具全部在 `scripts/` 下，可直接复跑并产出报告。

## 1. Redis Sentinel 高可用

### 架构

```text
                +------------------+
                |  Crawlo Worker   |
                |  (distributed)   |
                +--------+---------+
                         | 经 Sentinel 获取当前 master
        +----------------+-----------------+
        |                |                 |
   sentinel-1       sentinel-2        sentinel-3     (26379，法定 2/3)
        |                |                 |
        +-------+--------+--------+--------+
                |                 |
          +-----v-----+     +-----v-----+
          |  master   |<----|  replica  |          (6379，主从复制)
          +-----------+     +-----------+
```

### 启动与演练

```bash
cd scripts/redis_ha
docker compose up -d
cd ../..
python examples/real_world_catalog/demo_server.py --port 9300 # 终端 1：本地 mock 站
python scripts/redis_ha/failover_test.py # 终端 2（--base-url 默认 http://127.0.0.1:9300）
```

演练自动执行：启动 3 Sentinel + master + replica → 分布式爬虫持续抓取 →
`docker stop crawlo-redis-master` → 断言 Sentinel 在阈值内提升 replica →
爬虫无中断、DLQ 不误报 → 输出报告（默认 `/tmp/redis_ha_failover_report.json`）。

> 注意：`failover_test.py` 通过环境变量 `REDIS_SENTINEL_URLS` / `REDIS_SENTINEL_SERVICE` 指定 Sentinel，
> 但它驱动的 `examples/real_world_catalog` 示例的 settings.py 目前只读取 `REDIS_HOST` / `REDIS_PORT`
> （默认 `127.0.0.1:6379`），不读取 Sentinel 变量，框架也不会从环境变量读取 `REDIS_SENTINEL_*`。
> 要让爬虫真正经 Sentinel 连接 HA 集群，需在该示例的 settings.py 中显式读取这两个变量
> （写法见 [Kubernetes 部署 · 用环境变量配置 worker](kubernetes-deployment.md#3-用环境变量配置-worker)），
> 并让爬虫进程能访问 `ha-net` 内的 master 地址。

### 实测记录（2026-08-10，本地 Docker）

```text
初始 master: 172.28.0.10:6379
触发: docker stop crawlo-redis-master（R3 完成后）
故障切换: 172.28.0.10 → 172.28.0.11（15.4s，含 5s down-after + 选举/同步）
爬虫 5 轮（R1–R5）全部 ok，故障切换窗口内 R4/R5 无中断、无重复、DLQ 无误报
```

> 已知坑：`docker stop` 必须用**完整容器名** `crawlo-redis-master`（compose 中的 `container_name`；短名静默失败）；
> Sentinel 7.x 需配置文件落盘（`sentinel.conf` 挂载），且不能用 `:ro`（Sentinel 要写状态）；
> 为避开本地 6379 上的 Redis，compose 已把 master 映射到宿主机 `6380`（`6380:6379`），Sentinel 映射到 `26379`。

### 生产配置

```python
REDIS_SENTINEL_URLS = ["redis://10.0.0.1:26379", "redis://10.0.0.2:26379", "redis://10.0.0.3:26379"]
REDIS_SENTINEL_SERVICE = "mymaster"
RUN_MODE = "distributed"  # 预设 QUEUE_TYPE='redis_stream'
```

## 2. 24 小时长跑稳定性

```bash
python examples/real_world_catalog/demo_server.py --port 9200 # 终端 1：本地 mock 站
python scripts/stress_run.py --rounds 8640 --interval 10 \
    --report /tmp/stress_24h.json # 终端 2（约 24h；--base-url 默认 http://127.0.0.1:9200）
```

也可以不单独起 mock 站，加 `--start-server` 由 `stress_run.py` 自行启动；按时长运行用 `--duration 86400`。

报告含：RSS 曲线、对象泄漏斜率（ResourceScope）、事件循环延迟、Redis 连接数、FD 数。
验收阈值：RSS 增长 < 200 MB、泄漏斜率 < 0.05/轮、延迟 P99 < 100 ms。
短验证：`--rounds 5 --interval 2`。

## 3. 性能基准

```bash
# 单机吞吐：脚本在子进程中自带 mock 站，不依赖外网
python scripts/throughput_bench.py -n 3000 -c 32          # 默认 3000 页、并发 32、默认下载器
python scripts/throughput_bench.py -n 5000 -c 64 -d aiohttp
python scripts/throughput_bench.py --matrix               # 下载器 × 并发 全组合
python scripts/throughput_bench.py --ceiling              # 同时测裸 aiohttp + parsel 上限，输出 crawlo 占比

# 分布式基线（需要独立的 Redis 实例）
python scripts/dist_bench.py --redis-url redis://127.0.0.1:6379/0 -n 6000 --workers 3
python scripts/dist_bench.py --redis-url redis://127.0.0.1:6379/0 --modes seeds,children --children 4 \
    --repeat 3 --json-out dist.json --baseline scripts/dist_bench_baseline.json
```

`throughput_bench.py` 输出 页/秒 与进程峰值内存（`--json` 输出 JSON），用于版本间相对比较；
mock 站与爬虫在同一台机器上竞争 CPU，结果不代表真实站点的绝对吞吐。
`dist_bench.py` 输出分布式吞吐、每请求 Redis 命令数、各 worker 负载与 PEL 峰值，有两种模式：纯种子（`seeds`）与
种子 + 子请求（`children`，每个种子页产出 `--children K` 个子请求）。每请求命令数给出两种口径：
**客户端命令数**（worker 发出的命令，`EVALSHA` 计 1 条、pipeline 内每条计 1 条；"每请求 ≤ 6"按此口径）与
**commandstats**（`INFO commandstats` 差分，Lua 脚本内部执行的命令也计入，数值更大）。
`--baseline` 与上一版本的 JSON 结果对比，吞吐低于 95% 或客户端命令数超过 6 时在表格中标注；
CI 的 integration job 每次运行两种模式并写入 job summary（只标注，不让 CI 失败）。
结果与长跑报告一起归档到 `docs/releases/stability-report.md`。

## 4. 故障注入

```bash
python examples/real_world_catalog/demo_server.py --port 9200 # 另开终端：本地 mock 站
python scripts/failure_inject.py --scenario redis-down --recover 5
python scripts/failure_inject.py --scenario network-partition --recover 5
```

> **警告**：`redis-down` 场景会对本机默认 Redis（`redis-cli` 默认连接的 127.0.0.1:6379）执行
> `redis-cli shutdown nosave`（**不保存数据**），之后用 `redis-server --daemonize yes --port 6379` 重新拉起一个
> 默认配置的实例。只在没有重要数据的测试机上运行，不要对共享或生产 Redis 执行。
> `worker-crash` 场景脚本不自动执行，按下方"Worker 崩溃演练"手动进行。

预期行为：

| 故障 | 预期 | 验证点 |
|---|---|---|
| Redis 宕机 | Redis 停止期间启动的单机爬虫照常完成（`auto` 模式启动时探测不到 Redis 则用内存队列）；分布式 worker 运行中遇到 Redis 不可用会告警并退避重试，恢复后继续 | crawl 完成 |
| 网络分区 | 下载重试（默认 3 次），恢复后继续 | 统计 retry_count |
| Worker 崩溃 | leader 心跳超时确认后回收其未确认消息（XPENDING + XCLAIM，原子重新入队），见[分布式可靠性](../concepts/distributed-reliability.md) | 分布式演练 |
| 磁盘写满 | 管道写失败 → DLQ / 错误日志（需容器环境） | 文档记录 |

### Worker 崩溃演练

需要一个可用的 Redis（下例为本机 `127.0.0.1:6379`）：

```bash
# 终端 1：本地 mock 站
python examples/real_world_catalog/demo_server.py --port 9200

# 终端 2～4：在示例项目目录内启动 3 个分布式 worker
cd examples/real_world_catalog
CATALOG_BASE_URL=http://127.0.0.1:9200 CATALOG_MAX_PAGES=50 python run.py --distributed

# 抓取进行中，对其中一个 worker 发 SIGKILL（模拟崩溃，不走优雅退出）
kill -9 <worker 进程 PID>
```

验证点：

- 其余 worker 日志中 leader 在心跳超时（`CLUSTER_WORKER_TIMEOUT` + 30 秒观察期）后执行 failover 回收；
- 被杀 worker 的未确认消息被重新投递（统计 `queue/xclaim/recovered_total` 增加），抓取最终完成；
- `crawlo cluster state real_world_catalog catalog --redis-url redis://127.0.0.1:6379/0` 中崩溃节点被移出注册表；
- 存储端无丢失（回收重放可能产生少量重复，见[分布式可靠性](../concepts/distributed-reliability.md#3-重复处理与幂等)）。

## 5. 演练记录模板

每次演练后把报告追加到 `docs/releases/stability-report.md`（按日期新增一节）：

```markdown
# 稳定性演练 2026-MM-DD

- 场景：Redis 故障切换 / 24h 长跑 / 基准 / 故障注入
- 结果摘要：
- 恢复时间：
- 发现的问题与修复：
```
