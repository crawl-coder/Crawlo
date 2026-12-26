# 5 Worker 分布式测试

本文以 `examples/ofweek_distributed` 为例，演示如何启动 5 个 Worker 进行分布式爬取，
并验证负载均衡、去重效果和协调退出。

## 环境准备

```bash
# 确保 Redis 运行中
redis-cli ping

# 进入示例项目
cd examples/ofweek_distributed

# 列表页数由环境变量 OFWEEK_MAX_PAGES 控制（默认 50）
# 分布式模式使用 Redis Streams，自动创建 Consumer Group
```

示例的 `PIPELINES` 启用了 `crawlo.pipelines.MySQLPipeline`，还需要：

- MySQL 可用，连接参数见 `ofweek_distributed/settings.py` 中的 `MYSQL_*`；
- 按 `examples/ofweek_standalone/schema.sql` 建好表（MySQLPipeline 不自动建表）。

只想验证分布式调度与去重时，可把 `settings.py` 中的 `'crawlo.pipelines.MySQLPipeline': 500` 一行注释掉，只保留 `ConsolePipeline`。

## 启动脚本

项目已提供 `run_5_workers.py`，自动启动 5 个子进程，每个子进程运行 `run.py`。

```python
WORKER_COUNT = 5  # Worker 数量
time.sleep(5)  # 每个 Worker 间隔 5 秒启动
```

### 运行

```bash
cd examples/ofweek_distributed
python run_5_workers.py

# 调整列表页数（每页约 10 条详情）
OFWEEK_MAX_PAGES=200 python run_5_workers.py
```

输出示例：

```
============================================================
 5 Worker Distributed Test
 OFWEEK_MAX_PAGES=50 (list pages, ~10 detail pages each)
 RUN_MODE=distributed, QUEUE_TYPE=redis_stream
============================================================

 Worker 1 started (PID=26428)
 Waiting 5s before next worker...
 Worker 2 started (PID=7284)
 Waiting 5s before next worker...
 Worker 3 started (PID=3372)
 ...
 All 5 workers started

 Worker 1 (PID=26428) exited with code 0
 Worker 2 (PID=7284) exited with code 0
 ...
 Test complete
```

### 手动启动（不依赖启动脚本）

也可以手动在多个终端启动：

```bash
# 终端 1
cd examples/ofweek_distributed
python run.py

# 终端 2（5 秒后）
python run.py

# 终端 3-5（依次间隔 5 秒）
python run.py
```

## 测试结果范例

> 以下数据来自一次 `max_page=200` 的历史运行（约 4000 个详情请求），对应现在的 `OFWEEK_MAX_PAGES=200`。
> 按默认 50 页运行时，Item 总数约为其四分之一；具体数字取决于目标站点当时的内容。

### Worker 统计

| Worker | 运行时长 | Item | Pages/min | 启动时间 |
|--------|----------|:----:|:---------:|---------|
| Worker 1 | 323s | 814 | 164 | +0s |
| Worker 2 | 317s | 800 | 161 | +5s |
| Worker 3 | 313s | 780 | 159 | +10s |
| Worker 4 | 308s | 790 | 160 | +15s |
| Worker 5 | 303s | 810 | 161 | +20s |
| **合计**| **~5.3min**| **3,994**| **avg 161**| |

### 去重验证

5 个 Worker 共处理 **3,994 条 Item**，跨 Worker 检查 URL 唯一性：

```
Worker 1: 814 items, 814 unique
Worker 2: 800 items, 800 unique
...
Total: 3994 items, 3994 unique  零重复
```

> 分布式去重（`RedisDedupPipeline` + `AioRedisFilter`）确保同一个 URL
> 不会被多个 Worker 重复处理。

### 协调退出

leader（持有 `lock:leader` 的 Worker，SET NX PX 抢锁，锁过期后由其他 Worker 接任）
在确认种子已生成完毕、队列为空、所有 Worker 无在途请求后，把 `control:state` 设为 `shutdown`，
其他 Worker 读到后依次退出（见[分布式 Worker 生命周期](../concepts/distributed-worker-lifecycle.md)）：

```
[Engine] WARNING: Coordinated shutdown: all tasks complete,
 all workers idle, broadcasting shutdown signal
[DynamicConfig] WARNING: Cluster shutdown signal sent
[WorkerRegistry] INFO: Worker deregistered: ...
[Engine] INFO: Cluster shutdown complete: ...
```

## 各 Worker 日志位置

| 内容 | 位置 |
|------|------|
| Worker 日志（`run_5_workers.py` 自动生成） | `examples/ofweek_distributed/worker_{1..5}.log` |
| 爬虫日志（每个 Worker 自动创建） | `examples/ofweek_distributed/logs/ofweek_distributed.<worker_id>.log` |

`LOG_FILE = 'logs/ofweek_distributed.log'`；分布式模式下文件名自动追加 worker_id（`LOG_FILE_WORKER_ID`），每个 Worker 一个文件。

查看单个 Worker 统计：

```bash
# 统计各 Worker 的处理量（ConsolePipeline 每条 Item 输出一行）
grep -c "Item processed" logs/ofweek_distributed.*.log

# 查看某个 Worker 的最终统计（<worker_id> 换成实际文件名中的 ID）
grep -A 30 "stats:" logs/ofweek_distributed.<worker_id>.log
```

## Redis Key 状态

运行期间可用 Redis CLI 查看：

```bash
# 查看所有 crawlo 相关 Key
redis-cli keys 'crawlo:*'

# 查看当前队列长度
redis-cli xlen crawlo:ofweek_distributed:of_week_distributed:stream:tasks

# 查看 Consumer Group 状态
redis-cli xinfo groups crawlo:ofweek_distributed:of_week_distributed:stream:tasks

# 查看已注册 Worker
redis-cli hgetall crawlo:ofweek_distributed:of_week_distributed:registry:workers

# 查看 Leader（leader 锁，值为持有者 ID）
redis-cli get crawlo:ofweek_distributed:of_week_distributed:lock:leader
```

## 参数调整

```python
# run_5_workers.py
WORKER_COUNT = 10  # 增加到 10 个 Worker
time.sleep(3)  # 间隔改为 3 秒
```

任务量由环境变量控制（爬虫在 `__init__` 中读取，改类属性无效）：

```bash
OFWEEK_MAX_PAGES=500 python run_5_workers.py   # 增加到 500 页
```
