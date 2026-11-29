# 分布式集群、配置、MCP 审计

审计范围：`crawlo/cluster/`（15 文件，3029 行）、`crawlo/settings/`（4 文件，1768 行）、`crawlo/mcp/`（3 文件，1172 行）。
所有文件均已逐行完整阅读。证据标注：**[已验证]** = 读通调用路径或运行了代码片段；**[已复现]** = 用脚本实际跑出了问题；**[疑似]** = 推理得出，未运行。
复现脚本在 本地验证脚本（未入库）（`keys.py` 配置键交叉核对，`seed.py` 集群 bug 复现，使用 fakeredis）。

---

## 包职责与现状概览

### cluster（3029 行）

| 文件 | 行 | 作用 |
|---|---|---|
| `__init__.py` | 41 | 再导出 9 个组件 + `ClusterMixin`/`ClusterState`/`_ack_message` |
| `coordinator.py` | 99 | `_ack_message`（engine 级 ACK 辅助函数）、`ClusterState` dataclass、组合 4 个 mixin 得到 `ClusterMixin` |
| `coordinator_seed.py` | 162 | 种子锁（Lua 脚本 + 续期） |
| `coordinator_lifecycle.py` | 392 | `_init_cluster`（创建 9 个组件）、启动后台任务、关闭、drain |
| `coordinator_leader.py` | 161 | leader 锁 + 协调退出循环 |
| `coordinator_messaging.py` | 109 | pub/sub 处理函数 + failover 循环 + 钉钉告警 |
| `registry.py` | 301 | Worker 注册表：HASH 存 JSON + ZSET 存心跳 |
| `heartbeat.py` | 145 | 心跳守护协程 |
| `lock.py` | 216 | SET NX PX 锁 + Lua 释放/续期 + fencing token |
| `failover.py` | 306 | 死节点检测（suspect 两阶段）+ XCLAIM 回收 + 死信重试 |
| `progress.py` | 169 | 进度聚合（**无人调用 report()**） |
| `monitor.py` | 218 | 集群状态视图（**engine 里只创建、从不使用**） |
| `rate_limiter.py` | 231 | Redis 令牌桶（**从不调用 acquire**） |
| `messaging.py` | 220 | Pub/Sub 消息器 |
| `config.py` | 258 | DynamicConfig：control:state、限速、动态种子、并发度 |

各部分关系：`Engine(RequestGenerationMixin, ClusterMixin)`（`core/engine.py:71`）通过 MRO 拿到 4 个集群 mixin，这些 mixin 声明了 8 个以上要从 Engine 读的属性（`scheduler`、`running`、`_background_tasks`、`_start_requests_source`、`task_manager`、`crawler`、`settings`、`logger`、`_seed_lock_key`）。另外还有一个 `core/engine_distributed.py::DistributedCoordinator`（组合模式，不在本切片，但与本切片强耦合），它读写 `engine._idle_since`、`engine._cluster_state` 等。集群相关逻辑因此分散在 **3 种风格**里：mixin（cluster/coordinator_*）、组合对象（core/engine_distributed.py），以及 engine 自己的内联代码（`core/engine.py:279-297` 种子锁调用、`engine_dispatch.py:73-78` 每轮查控制状态）。

### settings（1768 行）

- `default_settings.py`（838 行，**360 个大写键**，已用 `keys.py` 实测；api-surface 写 344，roadmap 写 358，三处数字都不一致）。
- `setting_manager.py`（671 行）：组件配置归一化/合并函数、`SettingManager(MutableMapping)`、`EnvConfigManager`（3 个静态方法读环境变量 + 版本号）。
- `validation.py`（252 行）：1.7.5 起的轻量校验（按默认值推断类型、拼写提示、无效键提示）。
- `__init__.py`（7 行）：空。

### mcp（1172 行）

- `server.py`：FastMCP stdio 服务，提供 6 个 tool（fetch/extract/spider/evaluate/screenshot/status）和 2 个 prompt。
- `quick_fetcher.py`：自带 aiohttp 会话 + DrissionPage/Camoufox 单例浏览器的轻量抓取器。**它完全不走** Crawlo 的 downloader/middleware 体系（与 `__init__.py` 文档中"真正的能力来自 Downloader 体系、MiddlewareManager"的说法相反）。
- 依赖：extra `mcp = mcp>=1.0,<2.0, markdownify`（`setup.cfg:86-88`）；控制台脚本 `crawlo-mcp`（`setup.cfg:121`）。

---

## 逐文件审计

### crawlo/cluster/__init__.py (41 行)
- 职责：统一再导出。
- 结论：**保留**（public frozen，api-surface §12）。但 `_ack_message` 是下划线名，却写进了 `__all__`（`:40`），应移出。
- 符号：

| 符号 | 行 | 公开API | 问题 | 更好的方案 |
|---|---|---|---|---|
| 模块导入 | 12-25 | 是 | 导入 `crawlo.cluster` 会顺带导入全部 mixin，mixin 又导入 `queue.task_tracker`、`extensions.notifications`（import-linter 豁免 `pyproject.toml:97-100`） | 1.8 后 `crawlo.cluster` 只导出组件，`ClusterMixin` 改为惰性 `__getattr__` + DeprecationWarning |
| `__all__` 含 `_ack_message` | 40 | 否 | 下划线名不应导出 | 移到 core，cluster 保留别名 |

- 调用方：`core/engine.py:40`、`coordinator_lifecycle.py:16-18`（自引用：lifecycle 从包 `__init__` 导入，而包 `__init__` 又导入 coordinator→lifecycle，属于循环导入，靠 try/except ImportError 兜底，`coordinator_lifecycle.py:15-32`）；tests：`test_coordinator_phase4/5*.py`、`test_lock_fencing.py`。

### crawlo/cluster/coordinator.py (99 行)
- 职责：ACK 辅助函数、集群状态容器、mixin 组合。
- 结论：**重写**。由 `ClusterNode` 组合对象替代（见目标设计），`ClusterMixin`/`ClusterState` 保留为弃用 shim（api-surface 未列出这两个名字，但它们在 `crawlo.cluster.__all__` 里，按 public 处理）。

| 符号 | 行 | 公开API | 问题 | 更好的方案 |
|---|---|---|---|---|
| `_ack_message(request, engine, success, error)` | 23-62 | 否 | 写在 cluster 包里，却以 engine 为参数，读 `engine._cluster_state`、`engine.scheduler`、`engine.crawler.stats`，是一个 engine 关注点。`task_tracker.classify_error` 只拿来分类错误，`TaskTracker` 的其余部分无人调用（见 task_tracker 说明） | 移到 `ClusterNode.ack(message_id, ok, error)`，不再接收 engine；错误分类做成纯函数 |
| `ClusterState` | 65-89 | 准公开 | 18 个 `Optional[Any]` 字段，类型信息全部丢失；同时混放组件、任务句柄和运行标志（`paused`） | 拆为 `ClusterNode` 的私有属性，类型精确 |
| 延迟导入 mixin | 92-95 | — | `# noqa: E402` 用来规避循环导入 | 删除 mixin 后循环自然消失 |
| `ClusterMixin` | 98-99 | 准公开 | 见"跨文件问题 1" | 弃用 shim |

- 调用方：`core/engine.py:40,71,101,413,439,442`。

### crawlo/cluster/coordinator_seed.py (162 行)
- 职责：分布式下保证只有一个 worker 执行 `start_requests`。
- 结论：**重写**（含严重 bug）。

| 符号 | 行 | 公开API | 问题 | 更好的方案 |
|---|---|---|---|---|
| `ClusterSeedMixin` | 13 | 否 | mixin 依赖 engine 的 `running`、`_seed_lock_key` | 并入 `ClusterNode.acquire_seed_role()` |
| `_SEED_LOCK_LUA` | 22-43 | 否 | 设计本身合理（活跃 worker 白名单 + 清理陈旧锁），但调用方传入的白名单永远为空（见下一行） | 保留思路，但活跃判断放进 Lua，直接用 `ZRANGEBYSCORE heartbeats` 计算，不再由客户端传列表 |
| `_renew_seed_lock` | 45-53 | 否 | ① 用裸 `EXPIRE`，不校验持有者，可能给别人的锁续期；② 续期持续到整个 crawl 结束（只在 `engine.py:343` 清理时才取消），而不是种子生成结束；③ 退出时从不 `DEL`，锁会残留 120s | 改用 `DistributedLock.extend()`；种子耗尽或退出时调用 `release()` |
| `_try_acquire_seed_lock_atomic` | 55-158 | 否 | **BUG**：调用 `registry.list_workers()`（`:76,:96`），但 `WorkerRegistry` 没有这个方法（全仓 grep 只有这两处），AttributeError 被 `except Exception` 吞掉 → 每次启动白等 2.3s（20×0.1+0.3），且 `active_workers` 永远是 `[]`；即使方法存在，也读的是 `w.get('worker_id')`，而注册表里的字段名是 `id`（`registry.py:103`）。后果：Lua 在 `active_count==0` 时永远不清陈旧锁 → 上次运行残留锁时，本次所有 worker 都跳过种子生成 [已复现]；还有 5 次重试的递增 sleep；最后的 SETNX 兜底只在 Lua 抛异常时走 | 一次 Lua 调用完成；活跃集合直接从 ZSET 读；参数传 worker_id |
| 尾部空段落 "组件初始化" | 160-162 | — | P2-6 拆分遗留 | 删除 |

- 调用方：`core/engine.py:284,297`。测试未 mock `list_workers`（`grep tests` 无结果），因此没有测试覆盖到这个 bug。

### crawlo/cluster/coordinator_lifecycle.py (392 行)
- 职责：组件装配、后台任务启停、优雅关闭。
- 结论：**重写**成 `ClusterNode.start()/stop()`，装配逻辑改为工厂函数 `build_cluster_node(settings, redis)`。

| 符号 | 行 | 公开API | 问题 | 更好的方案 |
|---|---|---|---|---|
| try-import 块 + `CLUSTER_AVAILABLE` | 15-32 | 否 | 从自己所在的包 `__init__` 导入，属于循环导入；redis 是核心依赖，这里的 ImportError 实际上只会由循环导入触发 | 直接导入各子模块 |
| `_init_cluster` | 45-249 | 否 | ① 一个函数 200 行，把 9 个组件全部无条件创建，包括 3 个从不使用的组件：ProgressAggregator、ClusterMonitor、DistributedRateLimiter（见跨文件 3）；② 访问私有属性 `scheduler.queue_manager._queue`、`queue._redis`、`task_manager._concurrency_limit`；③ `suspect_timeout=30` 写死（`:187`）；`CLUSTER_FAILOVER_CHECK_INTERVAL` 的回退值 30 ≠ 默认值 15（`:144`）；`CLUSTER_AUTO_DEREGISTER`、`DISTRIBUTED_LOCK_TIMEOUT` 不读；④ **BUG**：异常路径会 `aclose()` `_cluster_state.redis`（`:244-249`），但这个 client 可能复用自 scheduler 的队列（`:74-78`）→ 集群初始化失败时把 scheduler 的 Redis 连接也关了 [已验证，读代码]；⑤ 键名前缀各不相同（见跨文件 4）；⑥ `RedisKeyManager` 已经有了，却只交给 registry/progress 使用 | 工厂函数 + 只创建会用到的组件；redis 所有权明确（谁创建谁关闭） |
| `_apply_worker_id_to_log_file` | 251-274 | 否 | 集群代码里修改全局 LogManager 的文件路径，属于跨层副作用 | 注册后由 engine/crawler 以 `on_worker_registered(worker_id)` 回调处理 |
| `_start_cluster_tasks` | 280-299 | 否 | 无论 `DYNAMIC_CONFIG_ENABLED` 是否开启，messenger（独占一条 pubsub 连接）、failover、leader 循环全部启动；`dynamic_config` 永远非 None，所以 `coordinated_shutdown_enabled and dynamic_config` 实际只看前一个开关 | `ClusterNode.start()` 内部用一个 `TaskGroup` 管理 |
| `_shutdown_cluster` | 305-357 | 否 | 顺序基本正确（先标 stopping 再 drain 再注销）；但 failover 任务被取消时可能正持有 failover 锁，锁要等 TTL 过期；异常只记 debug 日志 | `stop()` 用 `try/finally` 依次关闭 |
| `_drain_inflight_tasks` | 359-392 | 否 | 等待的是 engine 的 `_background_tasks`，这是 engine 的职责；超时后 cancel，未 ACK 的消息交给 XCLAIM 回收（正确） | 留在 engine，ClusterNode 不管 drain |

- 调用方：`core/engine.py:268,324,624`；tests：`test_coordinator_phase4/5`、`test_log_worker_id.py`。

### crawlo/cluster/coordinator_leader.py (161 行)
- 职责：leader 选举（仅用于协调退出）。
- 结论：**重写**（并入 `ClusterNode`）。

| 符号 | 行 | 公开API | 问题 | 更好的方案 |
|---|---|---|---|---|
| `ClusterLeaderMixin` | 14 | 否 | 声明了 8 个从 engine 读的属性 | 组合 |
| `_leader_shutdown_loop` | 26-72 | 否 | ① 锁 TTL=心跳间隔×2=30s，检查周期 10s，续期余量足够；② 非 leader 每 10s 一次 SET NX，再加 0.5s 重试；③ leader 在条件检查通过后、发现锁已丢失时执行 `self.running=False`（`:57`），**worker 因为失去 leader 身份就停止自己**；此时它的条件检查是通过的，结果影响不大，但语义错误 [疑似]；④ 广播用 `shutdown_cluster(cleanup=False)`；`CLUSTER_CLEANUP_ON_SHUTDOWN` 不读（validation 已登记为 ineffective） | 失锁时只 `continue`；cleanup 读设置 |
| `_try_acquire_leader_lock` | 78-95 | 否 | 先 extend，失败再 acquire，正确。acquire 每次都生成新 uuid，并递增 fence | 无问题（迁移即可） |
| `_release_leader_lock` | 97-104 | 否 | 无问题 | — |
| `_check_leader_shutdown_conditions` | 110-157 | 否 | ① `tasks_processing` 永远是 0：心跳的 stats provider 是 `TaskTracker`，它没有 `tasks_processing/tasks_completed/tasks_failed` 属性，也不可调用（`queue/task_tracker.py:138-148` 只有 `processing_count`/`stats`），`on_dispatched` 也无人调用 → `_collect_stats` 永远返回 `{}` → 第 5 个条件形同虚设 [已验证]。实际的安全性来自 `RedisStreamQueue.empty()`，它要求 pending==0（`redis_stream.py:795`）；② 固定 sleep 2s 后重检 | 心跳上报 `engine.task_manager` 的 in-flight 数（或者去掉这个条件，只依赖 Stream 的 pending） |
| 尾部空段落 "关闭与 Drain" | 159-161 | — | 拆分遗留 | 删除 |

### crawlo/cluster/coordinator_messaging.py (109 行)
- 结论：**合并到 ClusterNode**。

| 符号 | 行 | 公开API | 问题 | 更好的方案 |
|---|---|---|---|---|
| try-import notifications | 13-19 | 否 | cluster（低层）导入 extensions（高层），import-linter 豁免 `pyproject.toml:100` | ClusterNode 发事件 `cluster.worker_lost`，告警由 extensions 订阅 |
| `_on_control_message` | 32-43 | 否 | 无问题 | — |
| `_on_config_message` | 45-56 | 否 | 收到 `rate_limit` 时丢掉 `capacity`；`seed_urls` 构造的 `Request(url)` 没有 callback/priority；依赖的限流器本身没人用 | 限流消息直接交给统一限流器 |
| `_failover_loop` | 62-88 | 否 | 告警写死钉钉渠道；除 Cancelled 外的异常静默 sleep 5s，不记日志 | 发事件 + 记 warning |
| `_inc_stats_counter` | 90-109 | 否 | 与 `engine_distributed.py:177` 重复 | ClusterNode 注入 `stats` |

### crawlo/cluster/registry.py (301 行)
- 结论：**保留，修 bug，并改为管道化/Lua**（public frozen）。

| 符号 | 行 | 公开API | 问题 | 更好的方案 |
|---|---|---|---|---|
| `WorkerRegistry` / 状态常量 | 21-40 | 是 | `STATUS_IDLE` 从不被写入（grep 无结果），monitor 的 idle 计数恒为 0 | 心跳上报空闲状态，或删掉这个常量（2.0） |
| `__init__` | 42-67 | 是 | `auto_deregister` 只保存不使用 | 弃用参数 |
| `worker_timeout`/`heartbeats_key` | 71-79 | 是 | 无问题 | — |
| `register` | 83-131 | 是 | HSET + ZADD 分两次往返 | pipeline(transaction=True) |
| `deregister` | 133-143 | 是 | 两次往返 | pipeline |
| `heartbeat` | 147-171 | 是 | ZADD + HGET + HSET = 3 RTT，读-改-写 JSON 存在竞争：可能覆盖掉 failover 刚写入的 `suspect`；反过来，worker 恢复后心跳**从不把 status 改回 running**，永久停留在 `suspect` [已验证]；之后只要再错过一次心跳就会被立即回收（suspect_since 早已超时） | 把状态字段拆进单独的 HASH 字段（`HSET workers:{id} status ... last_hb ...`），心跳只做 `ZADD + HSET last_hb/stats`，一次 pipeline |
| `update_status` | 173-193 | 是 | **BUG**：`:193` 每次改状态都刷新心跳 ZSET。failover 标记 suspect 时会刷新死节点的心跳 → 下一轮检测不到 → 要等再过一个 `worker_timeout` 才能确认死亡。实际回收延迟约 2×90s 加检测周期，而不是文档写的 90+30s [已复现：`seed.py` round2 `detect_dead_workers()==[]`] | 只在 `status=stopping` 时刷新，或者完全不刷新 |
| `get_active_workers` | 197-228 | 是 | **BUG**：查询中带 `ZREMRANGEBYSCORE 0 deadline` 副作用（`:208`），删除了 >timeout 的心跳 → failover 的 `detect_dead_workers` 再也看不到这些死节点 → 不会标 suspect、不会 XCLAIM，HASH 条目泄漏。调用方：leader 退出检查（`coordinator_leader.py:141`）、`engine_distributed.py:93`、monitor [已验证]。另外每个 worker 一次 HGET，N+2 RTT | 查询不带副作用；一次 `HMGET` |
| `get_worker_info` | 230-241 | 是 | 无问题 | — |
| `get_worker_count` | 243-245 | 是 | 无问题 | — |
| `detect_dead_workers` | 247-276 | 是 | 无问题（本身没有副作用），但前面有两处清理会抢先删掉数据（见上一行和 failover `_cleanup_expired_heartbeats`） | — |
| `_generate_worker_id` | 280-288 | 否 | 无问题 | — |
| `_get_worker_info_raw` | 290-296 | 否 | 无问题 | — |

### crawlo/cluster/heartbeat.py (145 行)
- 结论：**保留**（public frozen），实现很小。

| 符号 | 行 | 公开API | 问题 | 更好的方案 |
|---|---|---|---|---|
| `HeartbeatDaemon.__init__` | 29-53 | 是 | 无问题 | — |
| `set_stats_provider` | 57-67 | 是 | 实际注入的 TaskTracker 不满足约定（见 leader 节） | 注入 `lambda: {...}` |
| `start` | 71-84 | 是 | 声明为 async 但只 create_task；docstring 示例写成 `asyncio.create_task(daemon.start())`，会生成二层 task | 文档修正 |
| `stop` | 86-95 | 是 | 无问题 | — |
| `_loop` | 99-125 | 否 | 失败时 warning 带完整 traceback，Redis 抖动时会刷屏 | 限频 |
| `_collect_stats` | 127-140 | 否 | 无问题 | — |

Redis 成本：每个 worker 每 15s±20% 3 RTT（来自 registry.heartbeat）。

### crawlo/cluster/lock.py (216 行)
- 结论：**保留**（public frozen），小修。

| 符号 | 行 | 公开API | 问题 | 更好的方案 |
|---|---|---|---|---|
| `_RELEASE_LUA` | 26-32 | — | 无问题 | 用 `register_script`（EVALSHA） |
| `DistributedLock.__init__` | 46-73 | 是 | 偷偷加 `crawlo:` 前缀（`:65`），docstring 示例传 `"crawlo:project:lock:failover"`，结果会变成 `crawlo:crawlo:...` | 文档修正；1.8 新增 `key=` 参数表示完整键名 |
| `acquire` | 77-125 | 是 | 每次调用都覆盖 `_holder_id`，所以对同一个实例并发 acquire 是不安全的；获取成功后 INCR fence 是第二次往返，不原子（SET 成功、INCR 失败时退化为只校验持有者，已有处理） | SET+INCR 合成一个 Lua |
| `release` | 127-146 | 是 | 无问题 | — |
| `extend` | 148-172 | 是 | 每次都 EVAL 原文脚本 | EVALSHA |
| `is_locked` | 176-181 | 是 | 无问题 | — |
| `is_holder` | 183-201 | 是 | 2 次 GET，可合并 | MGET |
| `acquired`/`holder_id` | 203-211 | 是 | 无问题 | — |

### crawlo/cluster/failover.py (306 行)
- 结论：**保留类（frozen），重写回收逻辑**，与 `RedisStreamQueue.claim_stale_pending` 合并成同一条路径。

| 符号 | 行 | 公开API | 问题 | 更好的方案 |
|---|---|---|---|---|
| `FailoverManager.__init__` | 42-69 | 是 | 无问题 | — |
| `failover_interval` | 73-76 | 是 | 无问题 | — |
| `check_and_recover` | 80-120 | 是 | 每个 worker 每轮都去抢锁；非持有者用 `DISTRIBUTED_LOCK_RETRY_COUNT=3`×0.5s 重试 → 白白多出 4 次 SET 和 1.5s 阻塞（锁对象构造见 `coordinator_lifecycle.py:173-179`） | `acquire(retry=0)` |
| `_cleanup_expired_heartbeats` | 124-133 | 否 | 删除 >2×timeout 的心跳，**先于**检测执行 → 心跳已超过 2×timeout 的死节点（例如所有 worker 同时重启、或 failover 循环卡住时）永远检测不到 [已复现：心跳 −10s、timeout=2 时 round1 `suspect_marked=0`] | 先检测再清理；清理只针对 HASH 中已不存在的条目 |
| `_handle_suspected_worker` | 135-183 | 否 | 被 `update_status` 刷新心跳的 bug 拖慢（见 registry） | — |
| `_claim_worker_tasks` | 185-253 | 否 | **BUG/设计错误**：`claim_pending` 按 group 回收所有 idle≥`STREAM_CONSUMER_IDLE_TIMEOUT`(90s) 的消息，**不按死亡 consumer 过滤** → 活着但处理较慢（>90s，比如浏览器渲染）的 worker 的任务也会被回收并重新入队，造成重复执行 [已验证，读 `redis_stream.py:653-680`]；XACK+XDEL+XADD 不是原子操作，在两步之间崩溃会丢消息；重入队失败的分支也 `total_claimed += 1`（`:242`），计数偏大；直接调用私有方法 `_escalate_to_dead_letter`；与 `RedisStreamQueue.claim_stale_pending`（主动层）逻辑重复 | 用 `XPENDING ... consumer=<dead>` 过滤后再 XCLAIM；"重新入队"做成一个 Lua（XACK+XDEL+XADD）；与主动层共用一个 `queue.requeue_pending(ids)` |
| `get_dead_letter_stats` | 257-265 | 是 | 无问题 | — |
| `retry_dead_letters` | 267-301 | 是 | 先 XADD 再 XDEL，崩溃时会重复（可接受）；文档写"低优先级队列"，实际写入 `stream`（普通队列）；`commands/dead_letter.py:207` 自己另有实现 | 命令复用此方法 |

Redis 成本：每 worker 每 15s 1-4 次 SET NX；持有者额外执行 ZREMRANGE+ZRANGE+每个可疑节点 HGET/HSET+EVAL 释放。

### crawlo/cluster/progress.py (169 行)
- 结论：**保留类但标为实验性**（public？api-surface §12 第 316 行附近未列出，需核对；`crawlo.cluster.__all__` 导出了它）。engine 里 `report()` **从未被调用**（`grep "\.report("` 无结果）→ 全局统计恒为 0。

| 符号 | 行 | 公开API | 问题 | 更好的方案 |
|---|---|---|---|---|
| `__init__` | 30-46 | 是 | 键名是 `crawlo:{ns}:progress:*`（ns=`project:spider`），与 registry 一致 | — |
| `report` | 50-79 | 是 | 3 次 HINCRBY 加 HSET、EXISTS、SET，最多 6 RTT；函数体内 `import json` | pipeline + `SET NX` |
| `get_global_stats` | 83-110 | 是 | 无问题 | — |
| `get_worker_stats`/`get_all_workers` | 112-130 | 是 | 函数体内 import | — |
| `estimate_completion` | 132-160 | 是 | 无问题 | — |
| `reset` | 164-166 | 是 | 无问题 | — |

1.8：不在 engine 中创建；如需全局进度，由 stats 的 redis 后端承担（`STATS_BACKEND='redis'` 已存在）→ 2.0 再考虑删除。

### crawlo/cluster/monitor.py (218 行)
- 结论：**保留**（工具类）；engine 中不再创建（`coordinator_lifecycle.py:210` 创建后无任何读取，grep `ClusterMonitor` 在 cluster 外只有 `__init__`）。

| 符号 | 行 | 公开API | 问题 | 更好的方案 |
|---|---|---|---|---|
| `status` | 40-92 | 是 | `pending` 用的是 `stream_queue.size()`，而这个方法自己的文档说它返回"历史消息数，不用于 idle"（`redis_stream.py:774-779`）→ 数值错误；idle 恒为 0（见 STATUS_IDLE） | 用 XINFO GROUPS 的 `lag` |
| `workers`/`worker_detail` | 96-111 | 是 | 无问题 | — |
| `queue_info` | 115-133 | 是 | 同 `status` 的 pending 问题 | — |
| `pending_tasks` | 135-160 | 是 | 访问私有 `_redis`；只看普通流，漏掉高优流 | — |
| `diagnose` | 164-196 | 是 | "No progress" 条件依赖 progress，而 progress 恒为 0（elapsed=0），所以永远不触发 | — |
| `print_summary` | 200-215 | 是 | 库代码里直接 `print` | 返回字符串，由 CLI 打印 |

`crawlo cluster` 命令（`commands/cluster.py`）并未使用 ClusterMonitor，而是自己拼 key。

### crawlo/cluster/rate_limiter.py (231 行)
- 结论：**保留类（frozen），但当前是死接线**：engine 创建了它（`coordinator_lifecycle.py:202`），全仓却没有任何 `acquire/wait_and_acquire` 调用 → `DISTRIBUTED_RATE_LIMIT_ENABLED=True` 不生效 [已验证 grep]。

| 符号 | 行 | 公开API | 问题 | 更好的方案 |
|---|---|---|---|---|
| `_TOKEN_BUCKET_LUA` | 21-47 | — | 用客户端传入的 `now`（`:129`）→ 多机时钟偏差会导致令牌算错（负 elapsed 会扣减令牌，然后 ts 回拨）；两个 key 都没有 TTL，每个域名永久残留；用 GET/SET 两个 key 而不是一个 HASH | `redis.call('TIME')`；一个 HASH + `PEXPIRE` |
| `__init__` | 62-90 | 是 | 无问题 | — |
| `acquire` | 94-134 | 是 | `rate or ...`，传 0 时无法表示"本次不限"；Redis 故障时放行（合理，应记录在文档） | — |
| `wait_and_acquire` | 136-191 | 是 | 先 sleep 后才检查超时，最多可能超时 2s；占着并发槽 sleep（如果放在 downloader 内部就是如此） | 作为统一限流器的"远端令牌源" |
| `set_rate`/`remove_rate` | 195-212 | 是 | 只改本进程内存，其它 worker 依赖 pub/sub，而 pub/sub 在 `DYNAMIC_CONFIG_ENABLED=False`（默认）时不会发布 | 速率存到 Redis HASH，由 Lua 读取 |
| `enabled`/`default_rate` 属性 | 214-228 | 是 | 无问题 | — |

与"单一限流器"计划的关系：见目标设计 §C。

### crawlo/cluster/messaging.py (220 行)
- 结论：**保留**（frozen）。

| 符号 | 行 | 公开API | 问题 | 更好的方案 |
|---|---|---|---|---|
| 频道常量 / `__init__` | 44-79 | 是 | `_pubsub: Optional[asyncio.Task]` 字段类型错误，且从不使用 | 删除 |
| `start`/`stop` | 83-101 | 是 | 每个 worker 占一条专用 pubsub 连接，DYNAMIC_CONFIG 关闭时同样占用 | 只在需要时 start |
| `publish` | 105-118 | 是 | 失败只记 debug | — |
| `subscribe` | 122-132 | 是 | 无问题 | — |
| `get_control_state` | 136-153 | 是 | 与 `DynamicConfig.get_control_state` 重复（同一个 key） | 只保留一处 |
| `_listen_loop` | 157-187 | 否 | 订阅 4 个频道，其中 events/alerts 没有任何订阅者也没有发布者（grep） | 只订阅有 handler 的频道 |
| `_dispatch` | 189-217 | 否 | handler 串行 await，一个慢 handler（例如 `seed_urls` 入队 100 个请求）会阻塞 control 消息 | 可接受；或 per-handler create_task |

### crawlo/cluster/config.py (258 行)
- 结论：**保留**（frozen），修 key 名 bug。

| 符号 | 行 | 公开API | 问题 | 更好的方案 |
|---|---|---|---|---|
| `DynamicConfig.__init__` | 33-63 | 是 | `enabled=False` 只关掉 publish，SET 照常写 → 默认配置下 pause/shutdown 只能靠轮询 `control:state` 才能生效 | 明确语义：enabled 控制"是否推送"，轮询始终开启 |
| `pause_spider`/`resume_spider` | 67-83 | 是 | 无问题 | — |
| `shutdown_cluster` | 85-98 | 是 | 无问题 | — |
| `get_control_state` | 100-112 | 是 | **热路径成本**：`engine_dispatch.py:73-74` 在主循环**每次迭代**都调一次，即每批派发一次 GET（[已验证]）。docstring 写的是"每次处理请求前" | 本地缓存，pub/sub 推送 + 每 N 秒兜底轮询 |
| `_cleanup_run_data` | 114-151 | 否 | **BUG**：删除的是 `{ns}:cluster:leader`（`:131`），而真正的 leader 锁键是 `crawlo:{p}:{s}:lock:leader`（`lock.py:65` + `coordinator_lifecycle.py:136`）→ 删的是一个不存在的键；`crawlo cluster reset` 命令同样操作 `cluster:leader`（`commands/cluster.py:97,158`），文档声称的"清 leader 锁"无效 [已验证] | 键名统一由 `ClusterKeys` 生成 |
| `set_rate_limit`/`remove_rate_limit`/`get_rate_limits` | 155-197 | 是 | 依赖不生效的限流器 | — |
| `add_seed_urls`/`pop_seed_urls` | 201-225 | 是 | 逐条 RPUSH/LPOP，每条一个 RTT | `RPUSH key *urls`，`LPOP key count`（Redis 6.2） |
| `set_concurrency`/`get_concurrency` | 229-243 | 是 | 写入后**没有任何消费者**（`_on_config_message` 不处理 `concurrency`） | 标为未实现，或接到 TaskManager |
| `_publish` | 247-255 | 否 | 无问题 | — |

---

### crawlo/settings/__init__.py (7 行)
- 结论：保留。无问题。

### crawlo/settings/default_settings.py (838 行，360 键)
- 职责：默认值。
- 结论：**拆分（生成）**：1.8 引入 `settings/schema.py` 作为唯一来源，`default_settings.py` 保留并改为从 schema 生成模块属性（兼容 `from crawlo.settings import default_settings`、`dir()` 用法）。
- **导入期环境变量（BUG）**：`:11-17` 在导入期 `from crawlo.settings.setting_manager import EnvConfigManager`，而 `setting_manager.py:33` 又 `from crawlo.settings import default_settings`。只要 setting_manager 先被导入，就会出现循环导入：default_settings 拿到的是未初始化完的 setting_manager → ImportError → `_cfg={}`、`_version='0.0.0'`。实测 `crawlo.project`、`crawlo.crawler`、`crawlo.commands.run`、`crawlo.cli` 四个真实入口全部是这条路径：`CRAWLO_CONCURRENCY=32` 被忽略，`CONCURRENCY=8`，`VERSION='0.0.0'`；只有直接 `import crawlo.settings.default_settings` 时才生效（=32、1.7.5）[已复现]。也就是说 `CRAWLO_PROJECT_NAME`/`CRAWLO_MODE`/`CRAWLO_CONCURRENCY` 三个环境变量在实际运行中**不生效**，`VERSION` 键恒为 '0.0.0'（且没有任何代码读 VERSION）。
- 按段逐组结论（"未读" = 在 `crawlo/` 中除 default_settings/validation 外找不到字面量，也没有前缀拼接读取；由 `keys.py` 统计）：

| 段/键组 | 行 | 结论 |
|---|---|---|
| 1 框架基础 PROJECT_NAME/VERSION/RUN_MODE/CONCURRENCY/MAX_RUNNING_SPIDERS | 19-23 | 环境变量注入失效（见上）。VERSION 未读。PROJECT_NAME 回退值不一致：'default'（`aioredis_filter.py:109`、`checkpoint/manager.py:50,109`、`queue/config.py:76`）、'unknown'（`crawler/_framework.py:55`）。MAX_RUNNING_SPIDERS 回退 1（`core/config/validator.py:70`）≠ 3。CONCURRENCY 回退 12（`aiohttp_downloader.py:145`、`httpx_downloader.py:61`）≠ 8 |
| SPIDER_MODULES/SPIDER_LOADER_WARN_ONLY/DOWNLOADER | 29-36 | 已用。DOWNLOADER 回退 ''（`downloader/__init__.py:152`） |
| 2 下载延迟 DOWNLOAD_DELAY/RANDOMNESS/RANDOM_RANGE | 47-49 | 回退值冲突：`download_delay.py:77-78` 用 0.0/False，`core/config/validator.py:52` 用 1.0 |
| DEPTH_PRIORITY | 58 | 已用 |
| 2.1 队列大小 ×3 | 64-66 | **重复**：SCHEDULER_MAX_QUEUE_SIZE 与 MEMORY_/REDIS_ 变体并存；回退值 10000（`engine.py:166`、`queue_backpressure.py:70`）、2000（`validator.py:81`）、0（`log_interval.py:308`）各不相同 |
| 2.2 背压 | 73-97 | **重复/冲突**：旧 BACKPRESSURE_* 5 个与 MEMORY_/REDIS_ 各 5 个并存；`queue_backpressure.py:28-93` 中旧键的回退值又是另一套（0.6/0.8/0.5/0.1…）；ENGINE 里 BACKPRESSURE_RATIO 回退 0.9（`engine.py:169`）。ADAPTIVE_BACKPRESSURE_ENABLED 未读（已登记 ineffective） |
| 2.2.1 入队策略 ENQUEUE_* | 107-110 | 已用；ENQUEUE_FULL_POLICY 是枚举，但 validation 只校验 str 类型 |
| 请求生成 REQUEST_GENERATION_*/ENABLE_CONTROLLED_REQUEST_GENERATION | 113-115 | 已用 |
| 2.3 QUEUE_TYPE 等 | 121-135 | QUEUE_TYPE 默认 'auto'，但 6 处回退写 'memory'（`project.py:404`、`coordinator_lifecycle.py:56`、`validator.py:76`、`built_in.py:293`、`spider.py:338`）。QUEUE_SERIALIZATION_FORMAT 与 STREAM_SERIALIZATION_FORMAT 两个键，默认 msgpack vs json，易混淆 |
| Sentinel/Cluster REDIS_SENTINEL_*/REDIS_CLUSTER_* | 140-143 | 已用 |
| 分布式 worker DISTRIBUTED_WORKER_IDLE_TIMEOUT 等 | 146-149 | CLUSTER_CLEANUP_ON_SHUTDOWN 未读（已登记）。CLUSTER_AUTO_CLEAR_SHUTDOWN_ON_START 已用，但同时在 `core/config/base.py:52` 又定义了一份默认值（重复来源） |
| idle XCLAIM ×3 | 154-156 | 已用 |
| 集群 CLUSTER_* | 159-164 | CLUSTER_AUTO_DEREGISTER 未读（已登记）；CLUSTER_FAILOVER_CHECK_INTERVAL 回退 30 ≠ 15 |
| 分布式锁 DISTRIBUTED_LOCK_* | 167-169 | DISTRIBUTED_LOCK_TIMEOUT 未读（已登记）；另两个只作用于 failover 锁，命名过于泛化 |
| PROGRESS_REPORT_INTERVAL | 172 | 被读取但**无效**（progress 从不上报）——validation 没登记 |
| DISTRIBUTED_RATE_LIMIT_* ×3 | 175-177 | 被读取但**无效**（限流器从不 acquire）——validation 没登记 |
| DYNAMIC_CONFIG_ENABLED | 180 | 只控制 pub/sub 推送；名字暗示的"关闭动态配置"不成立 |
| 3.1 下载通用 | 191-197 | DOWNLOAD_RETRY_TIMES 未读（已登记，替代 MAX_RETRY_TIMES）；DOWNLOAD_TIMEOUT 回退 30（`validator.py:48`、`shell_core.py:507`）≠ 15；CONNECTION_POOL_LIMIT 回退 50（`validator.py:60`）≠ 100 |
| 3.2 重试 | 203-207 | 已用 |
| 3.3 AIOHTTP/CURL | 214-223 | CURL_BROWSER_VERSION_MAP 回退 {}（`cffi_downloader.py:53`） |
| 3.4 Hybrid | 230-236 | HYBRID_DEFAULT_DYNAMIC_DOWNLOADER 回退 'playwright'（`hybrid_downloader.py:63`）≠ 'cloakbrowser' |
| 3.4.1 BROWSER_* | 246-260 | 通过 `get_browser_config(prefix,key)` 读取（validation 的 `_BROWSER_SETTINGS` 已覆盖）。**CLOAKBROWSER_PROXY 放在 BROWSER 段**（`:252`），注释说对 CloakBrowser/Camoufox/Playwright 都生效，实际是 `{PREFIX}_PROXY` 模式，只有 CloakBrowser 用这个键；没有 BROWSER_PROXY 默认值 |
| 3.5-3.8 PLAYWRIGHT_/DRISSIONPAGE_/CAMOUFOX_/CLOAKBROWSER_* | 268-324 | 已用；CLOAKBROWSER_BACKEND 未读（已登记） |
| 4 MIDDLEWARES | 332-350 | 已用；合并语义见 setting_manager |
| 5 PIPELINES | 357-359 | 已用；`_ensure_dedup_pipeline` 会插入 dedup，实际默认值是 `{Console:100, MemoryDedup:1}` [已复现] |
| 6.1 Redis | 377-385 | REDIS_POOL_SHARED_MODE、DECODE_RESPONSES 未读（已登记）；REDIS_HOST 回退 'localhost'（5 处：`aioredis_filter.py:92`、`dedup/redis.py:51`、`response_adaptive.py:60`、`stats/backends.py:277,286`）≠ '127.0.0.1'；REDIS_USER 与 EXTRA_KNOWN 里的 REDIS_USERNAME 重复；FILTER_DEBUG 默认 True，但 3 处回退 False（`memory_filter.py:53,276`、`aioredis_filter.py:126`），**默认开启调试日志**这个值本身也可疑 |
| 6.2 MySQL | 391-420 | MYSQL_BATCH_TIMEOUT/CHECK_TABLE_EXISTS/HEALTH_CHECK_INTERVAL/POOL_REPAIR_ATTEMPTS/POOL_SHARED_MODE 未读（已登记）；BATCH/RETRY/INSERT 等通过 `generic_sql.py:112-135` 的 `f'{prefix}_…'` 读取（已用）；MYSQL_POOL_MIN/MAX 回退 3/10（`pipelines/sql/mysql.py:40-41`）、5（`mysql_helper.py:70`）≠ 2/30；MYSQL_DB 回退 'crawlo'（`mysql_helper.py:68`）≠ 'crawlo_db' |
| 6.3 SQLite / 6.4 PG | 426-461 | 前缀读取，已用 |
| 6.5 ClickHouse / 6.6 Mongo / 6.7 ES | 467-511 | `*_EXECUTE_MAX_RETRIES/_RETRY_DELAY/_FALLBACK_THRESHOLD/_USE_BATCH/_BATCH_SIZE/_TABLE` 没有字面量读取；generic_sql 只覆盖 SQL 类。需要在 pipelines 切片中确认 Mongo/ES/CH 是否也走前缀读取 [疑似未读 12 个键，未登记 INEFFECTIVE]。MONGO_DB 与 EXTRA_KNOWN 里的 MONGO_DATABASE 重复 |
| 6.8 HBase / 6.9 CSV / 6.10 JSON | 517-542 | 已用 |
| 6.11 去重 | 548-562 | FILTER_CLASS/DEFAULT_DEDUP_PIPELINE 回退 None/''（`queue_manager.py:563-569`、`spider.py:339`）；DB_* 与 MYSQL_* 是两套 MySQL 连接配置 |
| 7 网络 | 573-599 | DEFAULT_REQUEST_HEADERS 回退 {}（`default_header.py:47`）；PROXY_API_URL 回退 None（`cloakbrowser_downloader.py:100`） |
| 8 反爬 DYNAMIC_RENDER_*/CLOUDFLARE_BYPASS_* | 611-627 | CLOUDFLARE_BYPASS_DOWNLOADER 与 _CHAIN 两个键表达同一件事 |
| 9.1 HEALTH_CHECK_* | 638-639 | 已用 |
| 9.2 日志/统计 | 648-670 | `SETTINGS_VALIDATION` 由 validation 自读（已用）。`INTERVAL`（`:669`）是泛名，实际是 LogInterval 的间隔。LOG_LEVEL 回退 'DEBUG'（`pipelines/console.py:42`）。LOG_RETENTION_DAYS 回退 1（`engine.py:165`）≠ 7。STATS_PREFIX 回退 ''（`stats/backends.py:268`） |
| 9.3-9.6 监控 | 676-703 | MYSQL/REDIS_MONITOR_INTERVAL 回退 60（`extensions/monitor/mysql.py:27`、`redis.py:26`）≠ 300 |
| 10 EXTENSIONS | 710-719 | 已用；列表会被归一为 dict（优先级 500），类型随之改变 [已复现] |
| 11 通知 | 726-759 | 只在 `notifications/utils/config_loader.py` 中读取；EMAIL_*/SMS_* 没有默认值（在 EXTRA_KNOWN 里），与钉钉/飞书/企微的处理方式不一致 |
| 12 定时任务 SCHEDULER_* | 770-806 | **命名空间冲突**：同一个 `SCHEDULER_` 前缀既指 cron 调度（commands），又指请求调度器（SCHEDULER_MAX_QUEUE_SIZE）。9 个高级键未读（已登记）。**SCHEDULER_JOBS 默认值是一个 `enabled: True` 的示例任务 'spider_name'**（`:771-781`），`commands/scheduler.py:62-64` 会遍历并创建它 → 开启 SCHEDULER_ENABLED 却未写 SCHEDULER_JOBS 时，会每 2 分钟尝试运行不存在的爬虫 [疑似，未运行] |
| 13 自适应选择器 | 816-819 | ADAPTIVE_SIMILARITY_THRESHOLD 回退 0（`response_adaptive.py:58`）≠ 30.0 |
| 14 检查点 | 835-838 | 已用 |

小结：360 键中，22 个已登记无效；另有约 5 个"被读取但无效"（PROGRESS_REPORT_INTERVAL、DISTRIBUTED_RATE_LIMIT_×3、VERSION）未登记；疑似未读 12 个（Mongo/ES/CH 批量/重试，待 pipelines 切片确认）；**40 个键的代码回退值与默认值不一致**（`keys.py` 输出，上表列出了主要的）。由于 SettingManager 总会先加载全部默认值，这些回退值只在 settings 是普通 dict、或键被删除时才会生效。它们大多是死值，但会误导读者，也会让单元测试（常用 dict 当 settings）与真实运行行为不一致。

### crawlo/settings/setting_manager.py (671 行)
- 结论：**重写内部、保留接口**（`SettingManager` 通过 `crawler.settings` 广泛使用；api-surface 只把 `setting_manager`（`EnvConfigManager`）列为 frozen）。

| 符号 | 行 | 公开API | 问题 | 更好的方案 |
|---|---|---|---|---|
| 模块 docstring | 1-24 | — | 写"简单列表格式默认优先级 0"，代码实际是 500（`:45`）；而且 0 在合并时表示"禁用" | 文档修正 |
| `ConfigFormat` | 36-40 | 准 | 从不使用（grep 仅定义处） | 弃用 |
| `normalize_component_config` | 43-96 | 准 | 去除字符串值中 `#` 之后的内容（`:68-69`），在 dict 值上这样做很奇怪；list 输入一律给 500，因此用户的 list 无法表达顺序（相同优先级时按插入顺序） | list 按顺序赋 500+i（`_ensure_dedup_pipeline` 已经这样做了，两处不一致） |
| `merge_component_configs` | 99-125 | 准 | 0 表示禁用：用户写 `{X: 0}` 本意可能是"最高优先级"，结果被删除；无法整体替换默认组件（用户的 list 只能追加，ConsolePipeline 只能用 `{path: None}` 删除） | 显式 `None` 才禁用；提供 `PIPELINES_BASE`（Scrapy 式 `_BASE`）或 `REPLACE` 标记 |
| `SettingManager` 类 | 128 | 是 | — | — |
| `__init__` | 150-160 | 是 | `set_settings(default_settings)` 也走 `_merge_config` → 默认值与空 dict 合并；`_process_dynamic_config` 执行两次 | 默认值直接加载 |
| `_merge_config` | 162-183 | 否 | 先处理组件键、再处理其它键、最后 dedup：用户在同一次 update 里设 `DEFAULT_DEDUP_PIPELINE=None` **无法移除**已在初始化时插入的 MemoryDedupPipeline [已复现：s3 结果仍含 `MemoryDedupPipeline: 1`] | dedup 注入推迟到 crawler 冻结配置时，按最终值计算一次 |
| `_merge_component_config` | 185-208 | 否 | 无问题（逻辑见上） | — |
| `_ensure_dedup_pipeline` | 210-235 | 否 | 用户最小优先级为 1 时，dedup 也是 1，出现并列，顺序不确定；每次 update 都重新计算 | 见上 |
| `set_settings` | 237-254 | 是 | 模块中所有大写名都会被收进来（包括 import 进来的常量，例如 `from x import FOO`） | — |
| `_process_dynamic_config` | 256-261 | 否 | **BUG**：初始化时 LOG_FILE 已按默认 PROJECT_NAME 算成 `logs/crawlo.log`，之后用户设置 PROJECT_NAME 时因为 LOG_FILE 已非 None 不再重算 → 用户项目日志永远写到 `logs/crawlo.log`（除非显式设 LOG_FILE）[已复现：`SettingManager({'PROJECT_NAME':'shop'})['LOG_FILE']=='logs/crawlo.log'`]。还读了没有默认值的 `LOG_DIR` | 派生值在冻结时计算（schema 里声明 `derived=`） |
| `_SENTINEL`/`get` | 266-295 | 是 | 键存在就返回值（包括 None）；`get(k, d)` 在值为 None 时也返回 None，因此 `get_int(k, 5)` 遇到 None 会 TypeError [已复现] | `get_int` 等对 None 回退到 default |
| `_get_builtin_default` | 297-352 | 否 | **硬编码回退表**：22 个键全部已在 default_settings 中定义（实测"不在 defaults 中的键 = []"），只有调用者先 `del` 掉某个键时才会走到 → 死代码；而且与 schema 形成第二个默认值来源 | 删除，改为从 schema 取默认值 |
| `get_int`/`get_float` | 354-360 | 是 | None → TypeError | 见上 |
| `get_bool` | 362-377 | 是 | 只接受 0/1/true/false；而 `validation._BOOL_STRINGS` 接受 yes/no/on/off，`EnvConfigManager` 也接受 yes/on → 校验通过但读取抛 ValueError [已复现：`'yes'` → ValueError，`collect_issues` 不报错] | 三处共用一个 `parse_bool` |
| `get_list` | 379-387 | 是 | `default or []` 无法区分空列表和未提供 | — |
| `get_dict` | 389-397 | 是 | 无问题 | — |
| `get_enum` | 399-437 | 是 | 中文错误信息；仅 2 处使用（grep 可验证） | 保留 |
| `set` | 441-449 | 是 | **语义不一致**：`s['PIPELINES']=x` 与 `set()` 整体替换，`update({'PIPELINES':x})` 却是合并 | 文档化；1.8 新增 `set(key, value, merge=False)`，在 update 中发 DeprecationWarning 时说明 |
| `setdefault` | 451-464 | 是 | 无问题 | — |
| `update`/`update_attributes` | 466-483 | 是 | 两个别名 | 保留 |
| MutableMapping 方法 | 487-508 | 是 | `__getitem__` 不走 builtin 默认值，`get` 走——不一致（影响很小） | — |
| `copy`/`__deepcopy__` | 512-529 | 是 | deepcopy 失败时静默共享引用 | 可接受 |
| `to_dict` | 531-538 | 是 | 无问题 | — |
| `get_component_priority`/`set_component_priority` | 542-578 | 是 | 无问题 | — |
| `EnvConfigManager` | 581 | **是（frozen）** | 第 3 套配置系统，只读 7 个环境变量 | 保留类，实现改为委托给 schema 的 `env=` 字段 |
| `get_env_var` | 587-614 | 是 | 布尔解析与 get_bool 不一致 | 共用 `parse_bool` |
| `get_redis_config` | 616-629 | 是 | 在 `crawlo/` 中无调用者（需 grep 确认，本次 grep 只看到定义）[疑似死代码] | 弃用 |
| `get_runtime_config` | 631-643 | 是 | 只在 default_settings 导入期使用，而且如上所述实际不生效 | 由 schema 的 env 映射替代 |
| `get_version` | 645-671 | 是 | 回退版本号 '1.0.0'；default_settings 自己的回退是 '0.0.0'，两者不一致 | 直接 `crawlo.__version__` |

- 调用方：几乎全部组件（`crawler.settings`）；tests：`test_settings_fixes.py`、`test_config_merge.py`、`test_config_system_merge.py` 等。

### crawlo/settings/validation.py (252 行)
- 结论：**保留，并改为由 schema 驱动**（public frozen：api-surface §16 列出了 7 个名字）。

| 符号 | 行 | 公开API | 问题 | 更好的方案 |
|---|---|---|---|---|
| `EXTRA_KNOWN_SETTINGS` | 37-54 | 是 | 约 55 个"读取却没有默认值"的键；其中 PROJECT_NAME/RUN_MODE/QUEUE_TYPE 已在 defaults 中（`:53`），重复；CRAWLO_MODE/CRAWLO_REDIS_URL 是环境变量名，也被当作 setting 键 | schema 中这些键 `default=None` 并带说明；该常量改为由 schema 派生 |
| `INEFFECTIVE_SETTINGS` | 58-81 | 是 | 漏掉 PROGRESS_REPORT_INTERVAL、DISTRIBUTED_RATE_LIMIT_*、VERSION（以及疑似的 12 个 NoSQL 键） | schema 中 `deprecated=`/`effective=False` |
| `_BROWSER_*` | 85-93 | 否 | 无问题 | schema 中模式键 |
| `_TYPE_OVERRIDES` | 96-101 | 否 | 无问题 | schema 的 `type=` |
| `_BOOL_STRINGS` | 103 | 否 | 与 get_bool 冲突（见上） | 共用 parse_bool |
| `_reported` | 106 | 否 | 进程级全局 set，测试间会互相影响 | — |
| `SettingIssue` | 109-120 | 是 | 无问题 | — |
| `_kind_of`/`_is_float_str`/`_accepts` | 123-171 | 否 | 不校验枚举取值（QUEUE_TYPE='redsi' 能通过）和范围（CONCURRENCY=-1） | schema 的 `choices=`/`min=` |
| `_defaults` | 178-180 | 否 | 无问题 | — |
| `collect_issues` | 183-220 | 是 | 无问题（逻辑正确；拼写提示 cutoff 0.9 偏保守，合理） | — |
| `settings_validation_mode` | 223-226 | 是 | 无问题 | — |
| `format_issues` | 229-232 | 是 | 无问题 | — |
| `validate_settings` | 235-252 | 是 | 无问题 | — |

---

### crawlo/mcp/__init__.py (36 行)
- 结论：**保留，修导入**。`server` 和 `quick_fetcher` 放在同一个 try 块里 → 没装 `mcp` 包时，本来可以独立使用的 `QuickFetcher`/`quick_fetch`（只依赖 aiohttp）也变成 None [已验证，读代码；当前 venv 装了 mcp，所以未复现]。

| 符号 | 行 | 公开API | 问题 | 更好的方案 |
|---|---|---|---|---|
| try 导入 | 19-28 | 是 | 见上；还会吞掉真正的导入错误 | quick_fetcher 无条件导入；server 惰性 `__getattr__` |

### crawlo/mcp/server.py (458 行)
- 结论：**保留**（frozen：`mcp`/`main` 和 6 个 tool）。

| 符号 | 行 | 公开API | 问题 | 更好的方案 |
|---|---|---|---|---|
| 模块级 `mcp = FastMCP(...)` | 33 | 是 | 导入即创建 | 可接受 |
| `_resolve_runtime_context` | 35-45 | 否 | 与 quick_fetcher 中的同名函数完全重复；mcp（顶层）依赖 core.application 的 DI 容器去存一个本属于 mcp 的单例 | 模块级单例 + `asyncio.Lock` |
| `_get_fetcher` | 48-71 | 否 | 与 `quick_fetcher.get_fetcher` 重复；在 async 中使用 `threading.Lock` | 同上 |
| `_ERROR_HINTS`/`_error_hint`/`_format_result` | 75-120 | 否 | 无问题 | — |
| `fetch` tool | 127-167 | 是 | 不传 `timeout` | — |
| `extract` tool | 170-237 | 是 | 用户正则可能 ReDoS（MCP 场景可接受） | — |
| `spider` tool | 240-308 | 是 | 文档写"max 5"，并未强制；`cookies` 参数**被忽略**（没有传给 `fetch_multiple`）[已验证 `:267-273`] | 限制并传递 cookies |
| `evaluate`/`screenshot` tool | 311-364 | 是 | 无问题 | — |
| `status` tool | 367-422 | 是 | 列出的下载器与 QuickFetcher 实际用到的不一致（HybridDownloader 等 QuickFetcher 根本不用） | 只列出 basic/stealth/max-stealth 依赖 |
| prompts | 429-449 | 是 | 无问题 | — |
| `main` | 452-454 | 是 | api-surface 写 `crawlo-mcp` 支持 `--host/--port/--transport`（`api-surface.md:422`），实现里只有 stdio，没有 argparse → 文档与实现不符 | 加 argparse 或改文档 |

### crawlo/mcp/quick_fetcher.py (678 行)
- 结论：**保留（frozen），修安全问题**。

| 符号 | 行 | 公开API | 问题 | 更好的方案 |
|---|---|---|---|---|
| `_COOKIE_FILE` | 33 | 否 | 全局 `~/.crawlo/mcp_cookies.json` | 按域名存储，文件权限 0600 |
| `_redirect_browser_stdout` | 36-72 | 否 | 异常分支在已经 yield 之后再次 `yield` → 若 yield 体内抛异常，会出现 "generator didn't stop" [疑似] | 用 `contextlib.redirect_stdout` |
| `FetchResult` | 75-87 | 是 | 无问题 | — |
| `QuickFetcher.__init__` | 100-113 | 是 | `custom_settings` 只保存不使用 | 文档注明 |
| `_get_session` | 115-129 | 否 | 无问题 | — |
| `fetch` | 131-236 | 是 | **安全 BUG**：`self._cookies` 是不分域名的 `name→value` 扁平 dict，每次请求都会把**所有站点**积累下来的 cookie 发给任意目标 URL（`:180-182`、`:211-213`、`:244`），并写入全局文件（默认 0644）→ 站点 A 的会话 cookie 会泄漏给站点 B [已验证，读代码]；`timeout` 参数在 basic 模式下未使用（session 固定 30s）；`headers` 在 stealth 模式下未使用 | 使用 aiohttp CookieJar（按域）持久化 |
| `_fetch_basic` | 238-259 | 否 | cookie 域匹配 `host.endswith(domain)` 没有点边界（`evil-example.com` 能匹配 `example.com`） | 用 jar 的 `filter_cookies(url)` |
| `_get_stealth_page`/`_stealth_try_quit` | 261-289 | 否 | DrissionPage 是同步 API，在事件循环里直接调用，会阻塞 3-10s | `asyncio.to_thread` |
| `_fetch_stealth` | 291-340 | 否 | `try: pass except ImportError` 是死代码（`:293-296`）；status 是伪造的（内容 <50 字符判 502，URL 变化判 302）；阻塞调用 | 同上 |
| `_get_camoufox_browser`/`_camoufox_try_close` | 342-369 | 否 | 手动调用 `__aenter__/__aexit__`；camoufox 0.4 已改为 sync API（`setup.cfg:63-65` 注释），这里仍用 `camoufox.async_api` [疑似与 extra 版本不兼容] | 与 `CamoufoxDownloader` 共用适配层 |
| `_fetch_max_stealth` | 371-424 | 否 | 同样的死 try；异常时 page/context 不关闭，直接关整个浏览器 | `try/finally` |
| `fetch_multiple` | 426-479 | 是 | `_delay_counter` 未使用；stealth 串行（正确） | — |
| `_html_to_text`/`_html_to_markdown` | 481-498 | 否 | 无问题 | — |
| `_save_cookies`/`_load_cookies` | 502-519 | 否 | 见安全问题 | — |
| `evaluate`/`screenshot` | 523-593 | 是 | 死 try；同步 page 调用会阻塞 | — |
| `close` | 595-602 | 是 | 清空内存中的 cookie，但不清文件 | — |
| `_resolve_runtime_context`/`_cleanup_fetcher` + `atexit` | 605-636 | 否 | 导入模块即注册 atexit；退出时 `get_event_loop()` 新建 loop 去关闭属于旧 loop 的 aiohttp session → 出错被吞 | 由 server `main()` 用 `try/finally` 关闭 |
| `get_fetcher` | 639-656 | 是？（api-surface 只列了 `QuickFetcher/quick_fetch/FetchResult`） | 与 server 中的 `_get_fetcher` 重复 | 统一 |
| `quick_fetch` | 659-678 | 是 | 无问题 | — |

- 调用方：`core/application.py:52`（仅 `TYPE_CHECKING` 下，用于 `RuntimeContext.quick_fetcher/mcp_fetcher/mcp_fetcher_lock` 三个字段的类型注解，`:161-163`）；tests：`tests/unit/test_mcp_server.py`。
- **耦合结论**：core → mcp 的依赖**只用于类型注解和单例存放位置**，所以 import-linter 豁免 `crawlo.core.application -> crawlo.mcp.quick_fetcher`（`pyproject.toml:103`）完全可以消除：把单例移回 mcp 模块内，RuntimeContext 的 3 个字段保留为 `Any` 类型（弃用）即可。
- **归属**：mcp 已经是一个 extra（`crawlo[mcp]`），代码量 1.1k 行，与框架核心路径没有交集（它甚至不使用框架的 downloader）。1.8 保持在主包中（public frozen 名字 `crawlo.mcp`），但做到零 core 耦合；2.0 可以拆为独立分发 `crawlo-mcp`，主包保留 `crawlo.mcp` 重导出 shim。

---

## 跨文件问题

1. **Mixin 与隐式依赖**（[已验证]）：4 个集群 mixin 共声明了 `_cluster_state, logger, _logger, settings, scheduler, crawler, running, _background_tasks, _start_requests_source, task_manager, _seed_lock_key` 这些 engine 属性（`coordinator_leader.py:17-24`、`coordinator_lifecycle.py:38-43`、`coordinator_messaging.py:25-30`、`coordinator_seed.py:16-19`）。另外 `DistributedCoordinator`（`core/engine_distributed.py:40-65`）用 lambda 读写 `engine._idle_since/_idle_scan_counter/_request_available/_worker_idle_timeout`。同一个"集群节点"概念被分成 mixin、组合对象、engine 内联三处。mixin 读写 `self.running=False`（`coordinator_leader.py:45,57,65`、`coordinator_messaging.py:43`），等于直接改 engine 的生命周期标志。
2. **engine 真正需要的接口**（[已验证]，基于全部调用点）：
   - 启动：`await node.start()` → 返回 worker_id（`engine.py:268`）；
   - 种子角色：`await node.acquire_seed_role() -> bool` / `release_seed_role()`（`engine.py:279-297`）；
   - 消息 ACK：`await node.ack(message_id, ok, error)`（`engine.py:413,439,442`）——实际上属于队列（scheduler.ack/nack），node 只负责错误分类；
   - 主循环闸门：`node.paused: bool`、`node.should_stop: bool`（替代 `engine_dispatch.py:73-78` 的每轮 GET 和 `running=False` 写入）；
   - 空闲回收：`await node.on_idle(idle_seconds)`（XCLAIM 主动层）；
   - 关闭：`await node.stop()`（`engine.py:624`）；
   - node 需要 engine 提供的：`is_locally_idle() -> bool`（种子耗尽 + 无 in-flight）、`inflight_count() -> int`、`enqueue(request)`、`stats`。
   这就是一个 5 方法 + 2 属性的窄接口。
3. **死接线组件**（[已验证]）：ProgressAggregator（report 无人调用）、ClusterMonitor（创建后不读）、DistributedRateLimiter（不 acquire）、`DynamicConfig.set_concurrency`（无消费者）、`ClusterMessenger` 的 events/alerts 频道、`WorkerRegistry.STATUS_IDLE`、`auto_deregister`、TaskTracker 除 `classify_error` 外的部分（`on_dispatched` 无调用者）。对应的设置 `PROGRESS_REPORT_INTERVAL`、`DISTRIBUTED_RATE_LIMIT_*` 实际无效。
4. **键命名不一致**（[已验证]）：
   - `crawlo:{p}:{s}:registry:*`、`progress:*`（经 `RedisKeyManager.namespace`，`utils/redis/keys.py:44,58`）；
   - `crawlo:{p}:{s}:lock:leader|failover`（`DistributedLock` 自动加 `crawlo:` 前缀 + 调用方拼 `{p}:{s}:lock:*`）；
   - `crawlo:{p}:{s}:seed:generator`（engine 内联，`engine.py:282`）；
   - `crawlo:{p}:{s}:control:state`、`config:*`、`rate:*`、pubsub 频道 `crawlo:{p}:{s}:control`（手写字符串 `f"crawlo:{project}:{spider_name}"`，`coordinator_lifecycle.py:203,219,227`）；
   - 文档注释写的是 `crawlo:{project}:control:state`（`config.py:12`、`messaging.py:11`），少了 spider 段；
   - `cluster:leader`（`config.py:131`、`commands/cluster.py:97,158`）是不存在的键；
   - `default_settings.py:371-375` 的"键命名规范"注释（`crawlo:{PROJECT_NAME}:filter:fingerprint`、`queue:requests`）与实际的 stream 键无关。
   建议：`ClusterKeys(project, spider)` 数据类集中生成所有键，`RedisKeyManager` 增加这些方法。
5. **Redis 成本（每个 worker，默认配置）**：
   - 心跳：每约 15s 3 RTT；
   - failover：每 15s 1-4 次 SET（非持有者重试 3 次，阻塞 1.5s）；持有者 +3~N RTT；
   - leader 循环：每 10s 1-2 次 SET/EVAL；leader 每轮再加 GET + 2×`empty()`（每次多个 XINFO/XPENDING）+ 2s sleep + `get_active_workers`（N+2 RTT）+ 2 次 GET；
   - pubsub：每 worker 1 条常驻连接；
   - **主循环：每次迭代 1 次 GET control:state**（`engine_dispatch.py:73-74`）——唯一位于热路径的成本，频率等于派发批次频率；
   - 种子锁续期：每 60s 1 次 EXPIRE（整个 crawl 期间）。
   10 个 worker 时，后台流量约 6-10 ops/s，可以忽略；主循环 GET 才是需要去掉的部分。
6. **两套 XCLAIM 回收**：被动层 `FailoverManager._claim_worker_tasks` 与主动层 `RedisStreamQueue.claim_stale_pending`（`redis_stream.py:683`）代码几乎相同，都不按 consumer 过滤，阈值也不同（90s vs 120s）。合并为同一个实现。
7. **3 套配置系统 + 硬编码回退表**：`EnvConfigManager`（导入期，实际失效）、`SettingManager`（含 `_get_builtin_default` 第二默认值表）、`core/config/base.py`（`CrawloConfig`，又一份默认值，例如 `:52`）。另有 40 个键在代码中写着不同的回退值。
8. **布尔解析三套**：`get_bool`（`setting_manager.py:362`）、`EnvConfigManager.get_env_var`（`:606`）、`validation._BOOL_STRINGS`（`:103`），可接受的字符串集合各不相同。
9. **分层违规**（import-linter 豁免）：`cluster.coordinator* -> queue.task_tracker / queue.backends.redis_stream / extensions.notifications`（`pyproject.toml:97-100`），`core.application -> mcp.quick_fetcher`（`:103`）。按目标设计全部可以消除：ClusterNode 放在 core 层（或 `crawlo/core/cluster_node.py`），cluster 包只保留与 Redis 打交道的底层原语；告警改为事件。
10. **数字不一致**：设置键数量 360（实测）/ 358（roadmap）/ 344（api-surface `:378`）。

---

## 目标设计

### A. 集群：`ClusterNode`（组合，显式依赖）

```
crawlo/cluster/            # 底层原语（层：queue|filters|items|cluster|stats），只依赖 redis/logging/utils
  keys.py        ClusterKeys(project, spider)  —— 唯一的键名来源
  registry.py    WorkerRegistry（修 bug；pipeline；查询无副作用）
  heartbeat.py   HeartbeatDaemon
  lock.py        DistributedLock（+ key= 全名参数；EVALSHA；SET+INCR 原子）
  failover.py    FailoverManager（按 consumer 过滤；调用 queue.requeue_pending）
  messaging.py / config.py / monitor.py / progress.py / rate_limiter.py  —— 保留 frozen
  coordinator*.py  —— 弃用 shim（ClusterMixin 委托给 engine._cluster_node）
crawlo/core/cluster_node.py   # 位于 core 层，可以 import queue/extensions 事件
  class EngineHooks(Protocol):
      def is_locally_idle(self) -> bool
      def inflight_count(self) -> int
      async def enqueue(self, request) -> None
      def request_stop(self, reason: str) -> None
  class ClusterNode:
      def __init__(self, settings, redis, queue: RedisStreamQueue, hooks: EngineHooks, stats)
      worker_id: str | None; paused: bool
      async def start(self) -> str
      async def acquire_seed_role(self) -> bool; async def release_seed_role(self)
      async def on_idle(self, idle_s: float) -> int      # 主动 XCLAIM
      def classify_error(self, exc) -> TaskResult
      async def stop(self) -> None
```

- 后台任务只有 3 个：心跳（心跳中顺带上报 in-flight 和 paused 状态）、维护任务（failover + leader 共用一个循环、同一把锁：持锁者既做 failover 也判断是否协调退出，省掉一把锁和一个循环）、pubsub 监听（只有 `DYNAMIC_CONFIG_ENABLED` 时开启；否则每 5s 轮询一次 control:state）。
- 主循环不再访问 Redis：只读 `node.paused`，退出时由 node 调用 `hooks.request_stop()`。
- 默认只创建 registry/heartbeat/lock/failover/messenger/config；monitor/progress/rate_limiter 按需由命令行或用户代码创建。
- Engine 去掉 `ClusterMixin` 基类会改变 MRO 和 `isinstance`，这算 public 吗？`Engine` 的 mixin 基类不在 api-surface 中，但为保守起见：1.8 中 `ClusterMixin` 保留为空壳基类（方法全部委托给 `self._cluster_node` 并发 DeprecationWarning），2.0 删除。

### B. 种子锁 / leader / failover 的正确性修正
- 种子锁：Lua 内部用 `ZRANGEBYSCORE heartbeats now-timeout +inf` 判断持有者是否存活；种子耗尽或退出时释放；续期使用持有者校验。
- leader：保持 SET NX PX + fencing；失锁时不停止 worker；协调退出条件 = Stream `empty()`（pending==0 且 lag==0）+ 所有存活 worker 心跳上报 `inflight==0` + 本地空闲，连续 2 次满足。
- failover：先检测后清理；`update_status` 不刷新心跳；心跳恢复时把 suspect 改回 running；XCLAIM 只处理死亡 consumer 的 PEL（`XPENDING key group - + n consumer`）；重新入队用原子 Lua。

### C. 分布式限流 vs 单一限流器
1.8 计划只保留一个并发/速率限制器（per-domain slot + delay）。建议：统一限流器 `RateLimiter` 接口为 `async with limiter.slot(domain)`，本地实现为令牌桶 + 并发上限；分布式时**只把令牌来源换成 Redis**（`DistributedRateLimiter.acquire` 作为 `TokenSource`），等待发生在**获取并发槽之前**（避免占槽 sleep）。`DISTRIBUTED_RATE_LIMIT_ENABLED=True` 时启用 Redis 令牌源，从而让这个开关第一次真正生效（这是行为变化，但目前该开关无任何效果，不会破坏现有用户）。Lua 改用 Redis TIME、单 HASH 并加 TTL。

### D. 配置：schema 单一来源

```python
# crawlo/settings/schema.py
@dataclass(frozen=True, slots=True)
class Setting:
    name: str
    type: type | tuple[type, ...]       # bool/int/float/str/list/dict/None-able
    default: Any
    doc: str                            # 中文一句话
    group: str                          # 'downloader' / 'cluster' ...（=文档章节）
    owner: str                          # 读取它的模块，如 'crawlo.cluster.failover'
    since: str = '1.0'
    deprecated: str | None = None       # '1.8: use MAX_RETRY_TIMES'
    replaced_by: str | None = None
    choices: tuple | None = None
    min: float | None = None; max: float | None = None
    env: str | None = None              # 'CRAWLO_CONCURRENCY'
    effective: bool = True              # False = 当前不生效
    pattern: bool = False               # 'BROWSER_*' 前缀/模式键
SETTINGS: dict[str, Setting] = {s.name: s for s in [...]}
```

- `default_settings.py`：保留为模块，内容改为 `globals().update({k: s.default for k, s in SETTINGS.items()})`（或由脚本生成静态文件，以保留 IDE 补全；推荐生成，CI 检查一致性）。
- `SettingManager`：加载默认值时直接复制；`_get_builtin_default` 改为 `SETTINGS[key].default`；`get_int/get_bool…` 共用 `parse_bool`，None 回退到 default；环境变量在 `SettingManager.__init__` 阶段（而不是导入期）按 `Setting.env` 覆盖 → 修复导入顺序 bug；派生值（LOG_FILE）在 `freeze()` 时计算。
- `validation.py`：`INEFFECTIVE_SETTINGS = {k: s.replaced_by for k,s in SETTINGS.items() if not s.effective or s.deprecated}`、`EXTRA_KNOWN_SETTINGS` 由 schema 派生（保留名字以兼容 frozen API）；新增 choices/min/max 校验。
- 文档：`scripts/gen_settings_doc.py` 按 group 生成 `docs/reference/settings.md`；项目模板 `templates/project/settings.py.tmpl` 中的注释行从 schema 生成；架构测试 `test_settings_validation_registry.py` 改为"代码中读取的每个键都必须在 SETTINGS 中"。
- 回退值：静态检查（ruff 自定义规则或架构测试）禁止 `get('KEY', <literal>)` 的字面量与 schema default 不一致；推荐改写为 `settings.get('KEY')`。
- 组件合并：保留 dict/list 输入；list 按顺序赋优先级；`None` 表示禁用，`0` 在 1.8 发弃用警告（2.0 起 0 成为合法优先级）；新增 `PIPELINES_BASE`/`MIDDLEWARES_BASE`/`EXTENSIONS_BASE` 承载默认值，`PIPELINES` 只放用户值（Scrapy 语义），合并在冻结时进行，dedup 注入也在冻结时进行。

### E. MCP
- `crawlo/mcp/__init__.py`：quick_fetcher 无条件导出，server 惰性导出。
- 单例放在 mcp 模块内部（`_fetcher: QuickFetcher | None` + `asyncio.Lock`），RuntimeContext 的 3 个字段保留但改为 `Any` 并弃用 → 删除 import-linter 豁免。
- cookie 改为按域名的 CookieJar（0600 权限）；同步浏览器调用改用 `to_thread`；`spider` tool 传递 cookies；`main()` 加 `--transport` 参数或修正文档。
- 2.0：拆分为独立分发包。

---

## 工作项

| ID | 内容 | 文件 | 风险 | 量 | 兼容策略 | 验证 |
|---|---|---|---|---|---|---|
| C1 | 修种子锁：去掉 `list_workers`，Lua 内部按心跳判断存活；退出时释放；续期校验持有者 | coordinator_seed.py, engine.py:279-349 | 中 | S | 内部 | `seed.py` 复现脚本转为单测（残留锁 + 新 worker → acquired=True） |
| C2 | registry：`update_status` 不刷新心跳；`get_active_workers` 去掉 ZREM；心跳恢复时 suspect→running；pipeline/HMGET | registry.py, failover.py | 中 | S | 行为修复 | fakeredis：标 suspect 后 suspect_timeout 到期即确认死亡 |
| C3 | failover：先检测后清理；按死亡 consumer 过滤 XCLAIM；原子重入队；与 `claim_stale_pending` 合并 | failover.py, queue/backends/redis_stream.py | 高 | M | 内部（frozen 方法签名不变） | 集成测试：慢 worker（>90s）的任务不被回收；死 worker 的任务被回收 |
| C4 | 修 leader 键名：`_cleanup_run_data` 与 `crawlo cluster reset/state` 使用真实的 `lock:leader` | config.py, commands/cluster.py, 新 keys.py | 低 | S | 同时清理旧键 | 单测检查键名 |
| C5 | `_init_cluster` 失败时不关闭借用的 redis client | coordinator_lifecycle.py | 低 | S | — | 单测：注入失败，scheduler 的 redis 仍可用 |
| C6 | 引入 `ClusterKeys` | cluster/keys.py, 各组件 | 低 | S | 生成的键名与现在一致 | 快照测试列出全部键 |
| C7 | `ClusterNode` + `EngineHooks`，engine 改为组合；`ClusterMixin`/`ClusterState` 改为委托 shim + DeprecationWarning；DistributedCoordinator 并入 | core/cluster_node.py, core/engine*.py, cluster/coordinator*.py | 高 | L | shim 保留到 2.0 | `test_coordinator_phase4/5` 迁移；分布式集成测试 `test_distributed_all_scenarios.py` |
| C8 | 主循环去掉每轮 GET：pubsub 推送 + 5s 兜底轮询 | engine_dispatch.py, cluster_node | 中 | S | `CLUSTER_CONTROL_POLL_INTERVAL`（新增，设为 0 恢复旧行为） | 计数 Redis 命令数（fakeredis monitor） |
| C9 | 默认不创建 monitor/progress/rate_limiter；心跳上报 in-flight（修 `tasks_processing` 永远为 0） | lifecycle, heartbeat | 低 | S | — | 单测 |
| C10 | 分布式限流接入统一限流器（Redis TIME、HASH+TTL） | rate_limiter.py + 限流器切片 | 中 | M | 开关默认 False，不变 | 两进程压测，速率误差 <10% |
| C11 | 消除 cluster 的 3 条 import-linter 豁免（告警改为事件） | coordinator_messaging, pyproject | 低 | S | — | `lint-imports` |
| S1 | 修环境变量导入顺序：环境变量在 SettingManager 初始化时应用；VERSION 改用 `crawlo.__version__` | default_settings.py, setting_manager.py | 中 | S | 行为修复（文档化：这些环境变量此前不生效） | 子进程测试：`CRAWLO_CONCURRENCY=32 python -c "import crawlo.crawler; ..."` |
| S2 | 修 LOG_FILE 派生（按最终 PROJECT_NAME 计算） | setting_manager.py | 低 | S | 行为修复；用户显式设置的 LOG_FILE 不受影响 | 单测 |
| S3 | `parse_bool` 统一；`get_int/float` 遇 None 回退 default | setting_manager.py, validation.py | 低 | S | 只放宽接受范围 | 单测 |
| S4 | `schema.py` + 由 schema 生成 default_settings；validation 由 schema 派生；文档/模板生成 | settings/*, scripts/, docs/, templates/ | 中 | L | 模块属性、`INEFFECTIVE_SETTINGS`/`EXTRA_KNOWN_SETTINGS` 名字保留 | 生成结果与当前 `dir(default_settings)` 逐项相等（360 键）；`test_settings_validation_registry.py` |
| S5 | 删除 `_get_builtin_default` 表（改为 schema 默认值） | setting_manager.py | 低 | S | 返回值不变 | 单测 |
| S6 | 回退值一致性检查（40 处），改为无字面量 `get('KEY')` | 各模块 | 低 | M | 运行时值不变（SettingManager 总有默认值） | 架构测试 |
| S7 | 组件合并：`*_BASE` 键、list 按顺序、0 优先级弃用警告；dedup 在冻结时注入（修 `DEFAULT_DEDUP_PIPELINE=None` 无效） | setting_manager.py | 中 | M | 旧写法继续生效并发警告 | `test_config_merge.py` 扩充 |
| S8 | 补登 INEFFECTIVE：PROGRESS_REPORT_INTERVAL、VERSION；确认 Mongo/ES/CH 键（与 pipelines 切片协作）；SCHEDULER_JOBS 默认值改为 `[]` | validation.py, default_settings.py | 低 | S | SCHEDULER_JOBS 改变属于行为变化 → 示例任务设为 `enabled: False` 即可 | 单测 |
| M1 | mcp `__init__` 解耦；单例回归 mcp；RuntimeContext 字段改为 Any；删除豁免 | mcp/*, core/application.py, pyproject | 低 | S | 字段名保留 | `lint-imports`；不装 mcp 时 `from crawlo.mcp import QuickFetcher` 非 None |
| M2 | cookie 按域名 + 0600；`spider` tool 传 cookies；`to_thread` 包同步浏览器 | quick_fetcher.py, server.py | 中 | M | 旧 cookie 文件忽略（迁移时丢弃扁平数据） | 单测：站点 A 的 cookie 不发给站点 B |
| M3 | `crawlo-mcp` 参数与文档对齐 | server.py 或 api-surface.md | 低 | S | — | — |

建议顺序：C1、C2、C4、C5、S1、S2、M2（bug 修复，可以先进 1.7.x 补丁）→ C6、S3、S5、M1 → S4、C7、C8、C3 → C9-C11、S6-S8、M3。

---

## 发现的 bug

| # | 位置 | 场景 | 状态 |
|---|---|---|---|
| B1 | `cluster/coordinator_seed.py:76,96`（调用不存在的 `registry.list_workers`；字段名 `worker_id` vs `id`） | 上次运行残留种子锁（锁不会被释放、TTL 120s，`_renew_seed_lock` 在整个 crawl 期间续期）→ 120s 内重启的所有 worker 都返回 False、跳过 `start_requests` → 无任务，idle 120s 后退出；每次启动还白等约 5s | **已复现**（`seed.py`：`acquired = False`） |
| B2 | `cluster/registry.py:193`（`update_status` 刷新心跳） | failover 标 suspect 时刷新了死节点心跳 → 下一轮检测不到，确认死亡要再等一个 worker_timeout（默认 90s）；实际回收延迟约 3-3.5 分钟，而不是文档写的 2 分钟 | **已复现**（round2 `detect_dead_workers()==[]`） |
| B3 | `cluster/failover.py:98,128`（检测前清理 >2×timeout 的心跳） | 心跳已超过 2×timeout 的死节点永远不会被检测、不会被 XCLAIM（只能等主动层在 idle 时以 120s 阈值兜底），注册表 HASH 泄漏 | **已复现**（timeout=2、心跳 −10s → `suspect_marked=0`） |
| B4 | `cluster/registry.py:208`（`get_active_workers` 带 ZREM 副作用） | leader 在空闲检查或 control 检查时调用 → 删除 >timeout 的心跳 → failover 看不到这些死节点（同 B3 的后果） | 已验证（读代码） |
| B5 | `cluster/failover.py:208-212` + `redis_stream.py:653`（XCLAIM 不按 consumer 过滤） | 活着但单任务处理 >90s（浏览器渲染）的 worker 的任务在任意一次 failover 回收中被重新入队 → 重复执行；原 worker 之后 ACK 一个已被 XDEL 的消息 | 已验证（读代码），未运行 |
| B6 | `cluster/config.py:131`、`commands/cluster.py:97,158`（`cluster:leader` 键名错误） | `crawlo cluster reset` 声称会清除 leader 锁，实际删除的是不存在的键；`state` 命令总显示 `<none>` | 已验证（键名对照 `lock.py:65`、`coordinator_lifecycle.py:136`） |
| B7 | `cluster/coordinator_lifecycle.py:244-249` | 集群初始化中途异常时，`aclose()` 关闭的是从 scheduler 队列借用的 redis client → scheduler 之后的所有 Redis 操作失败 | 已验证（读代码） |
| B8 | `cluster/coordinator_leader.py:146` + `queue/task_tracker.py:138-148` | 心跳 stats provider 不满足约定 → `tasks_processing` 恒为 0，协调退出的"其他 worker 空闲"检查形同虚设（目前靠 Stream pending==0 兜底，未造成提前退出） | 已验证 |
| B9 | `cluster/registry.py:162-171` | 被标 suspect 的 worker 恢复心跳后 status 永远停留在 suspect；之后只要错过一次心跳就会被立即回收 | 已验证（读代码） |
| B10 | `settings/default_settings.py:11-17` ↔ `setting_manager.py:33` 循环导入 | 所有真实入口（`crawlo.cli/crawler/project/commands.run`）下 `CRAWLO_CONCURRENCY/CRAWLO_MODE/CRAWLO_PROJECT_NAME` 被忽略，`VERSION='0.0.0'` | **已复现** |
| B11 | `settings/setting_manager.py:256-261` | 用户设置 `PROJECT_NAME='shop'` 却未设 LOG_FILE → 日志仍写入 `logs/crawlo.log`，多项目共享同一个日志文件 | **已复现**（需确认 `core/initialization/built_in.py:86` 没有另行重算；本次只看了 setting_manager 层） |
| B12 | `settings/setting_manager.py:162-183,210-235` | `DEFAULT_DEDUP_PIPELINE=None` 无法移除初始化时已注入的 MemoryDedupPipeline | **已复现** |
| B13 | `settings/setting_manager.py:362-377` vs `validation.py:103` | 用户写 `DOWNLOAD_STATS='yes'`：校验通过，`get_bool` 抛 ValueError | **已复现** |
| B14 | `settings/default_settings.py:771-781` | 开启 `SCHEDULER_ENABLED` 但未写 `SCHEDULER_JOBS` → 默认示例任务 `spider_name`（enabled=True）每 2 分钟被调度 | 疑似（已读 `commands/scheduler.py:62-68`，未运行） |
| B15 | `mcp/quick_fetcher.py:180-182,211-213,244,502-519` | MCP fetch 把所有站点积累的 cookie 发给任意 URL，并以默认权限写入 `~/.crawlo/mcp_cookies.json` → 会话 cookie 跨站泄漏 | 已验证（读代码）——**安全问题** |
| B16 | `mcp/quick_fetcher.py:257` | cookie 域匹配没有点边界（`evil-example.com` 能匹配 `example.com`） | 已验证（读代码） |
| B17 | `mcp/server.py:267-273` | `spider` tool 的 `cookies` 参数被丢弃 | 已验证 |
| B18 | `mcp/__init__.py:19-28` | 未安装 `mcp` 时 `from crawlo.mcp import QuickFetcher` 为 None，尽管它只依赖 aiohttp | 已验证（读代码；当前 venv 装了 mcp，未复现） |
| B19 | `cluster/rate_limiter.py` 全文 + `coordinator_lifecycle.py:199-207` | `DISTRIBUTED_RATE_LIMIT_ENABLED=True` 完全无效（全仓无 acquire 调用） | 已验证（grep） |
