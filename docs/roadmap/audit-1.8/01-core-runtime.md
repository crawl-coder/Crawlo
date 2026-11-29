# 核心运行时（请求生命周期）审计

审计范围：`crawlo/core/engine.py`、`engine_dispatch.py`、`engine_distributed.py`、`engine_generation.py`、`engine_helpers.py`、`processor.py`、`checkpoint_coordinator.py`、`core/scheduling/{__init__,task_manager,task_scheduler}.py`、`core/errors.py`、`crawlo/errors.py`、`crawlo/event.py`。所有文件均已完整阅读。

复现脚本：本地验证脚本（未入库）（用 `.venv/bin/python -I` 运行，Python 3.12.15）。下文"已复现"均指该脚本的输出。

---

## 包职责与现状概览

| 文件 | 行数 | 角色 |
|---|---|---|
| core/engine.py | 665 | Engine 骨架：组件装配、生命周期、`_crawl`/`_fetch` 单请求处理、close_spider |
| core/engine_dispatch.py | 223 | RequestDispatcher：主循环、派发、空闲/退出判定 |
| core/engine_distributed.py | 240 | DistributedCoordinator：control state、分布式 idle、XCLAIM 扫描 |
| core/engine_generation.py | 333 | RequestGenerationMixin：start_requests 两种生成模式 + spider 输出处理 |
| core/engine_helpers.py | 518 | 背压适配器、生成统计、start_requests/callback 返回值归一化 |
| core/processor.py | 330 | Processor：Request/Item 输出队列 + pipeline 调用 |
| core/checkpoint_coordinator.py | 136 | 检查点恢复/保存/清除编排 |
| core/scheduling/task_manager.py | 447 | TaskManager + DynamicSemaphore（全局并发 + 自适应调整） |
| core/scheduling/task_scheduler.py | 564 | Scheduler：去重 + QueueManager 封装 + 模式切换 + ACK |
| core/scheduling/__init__.py | 4 | 导出 Scheduler/TaskManager |
| core/errors.py | 8 | `crawlo.errors` 的兼容别名 |
| errors.py | 428 | ErrorClassifier、异常体系、Failure |
| event.py | 378 | CrawlerEvent、Subscriber 发布订阅 |
| **合计** | **4274** | |

### 实际请求路径（已按代码核实）

```
Crawler._run_crawler → Engine.start_spider（装配 scheduler/downloader/processor，集群初始化，检查点恢复，seed 锁）
  → _open_spider → crawl()
       ├─ 生成任务（_traditional_request_generation：next(start_requests) → enqueue_request → scheduler）
       └─ RequestDispatcher.run_main_loop
            每轮：最多 batch_size 次 scheduler.next_request()（内部 get(timeout=0.01)）
            → dispatch_requests：len(engine._background_tasks) >= max_inflight 时等 _slot_available
            → engine._create_background_task(engine._crawl(req))          ← 任务 #1（外层包装任务）
                 _crawl → task_manager.create_task_nowait(crawl_task())
                       → DynamicSemaphore.acquire() → asyncio.create_task  ← 任务 #2（真正干活）
                 任务 #1 在任务 #2 创建后立即结束
            任务 #2：downloader.fetch → MiddlewareManager → callback → _handle_spider_output
                   → processor.enqueue(x) → queue.put → （Processor 状态是 IDLE）process_once() 当场把共享队列排空
                       Request → engine.enqueue_request → scheduler.enqueue_request（可能阻塞到 50s）
                                → _create_background_task(notify(REQUEST_SCHEDULED))  ← 每次入队 +1 个任务
                       Item → pipelines.process_item
                   → _ack_message
            空闲时：should_exit（5 元组）/ check_all_idle，每 0.1s/0.5s 等待超时后轮询
  → finally _cleanup_crawl → close_spider
```

关键事实（与已有结论相比有修正）：
1. **Processor 实际上不是"单消费者"**。`Processor.start()` 在 `crawlo/` 中没有调用者（grep `processor\.start` 只有测试），状态一直是 `IDLE`，所以 `enqueue()`（processor.py:263-267）每次都在调用方的爬取任务里直接执行 `process_once()`。Item/Request 是在最多 N 个爬取任务里**并发、当场**处理的，`_run_loop`/`stop`/`_drain_queue` 在生产代码里没有被执行到。`docs/roadmap/v1.8.md:65` 的"单消费者"说法不准确，W2.4"多 worker"要解决的问题并不存在；真正的代价是：①共享 `asyncio.Queue` + 每个结果 4 次 `AsyncRLock` 进出是白开销；②pipeline 和子请求入队的耗时占着并发槽。
2. **两跳任务 + 在途上限只限制"等待中"的数量**。包装任务（#1）在 `create_task_nowait` 拿到信号量后立刻结束，所以 `engine._background_tasks` 里只剩还在等信号量的包装任务，再加上事件通知任务。`dispatch_requests` 的上限 `max(base+3, dynamic+3)`（engine_dispatch.py:49-55）限制的是"排队等信号量的数量 + 事件任务数"，而不是在途请求数。
3. **任务层面实际有 6 层"限流"**：dispatcher 在途上限、DynamicSemaphore、自适应调整（最高到 3 倍 CONCURRENCY）、下载器自带 Semaphore（aiohttp_downloader.py:145-146，httpx_downloader.py:62）、生成侧背压（两套：engine_generation.py:51-72 的高低水位，加上 EngineBackpressureAdapter）、QueueManager.put 队列满阻塞。

---

## 逐文件审计

### crawlo/core/engine.py (665 行)
- 职责：Engine 骨架。
- 结论：**重写**（保留公开方法签名；改为组合结构，去掉两个 Mixin 继承和对外薄代理）。理由：①靠继承 `RequestGenerationMixin` + `ClusterMixin`（再混 4 个）共享 `self.*` 状态；②`_crawl` 的两跳任务和吞掉关键错误的问题；③close_spider 顺序和等待语义不对；④所有设置项在 `_init_configs` 里一次读成实例属性，分布式相关设置却又被 DistributedCoordinator 通过 lambda 反向读取。
- 逐个类/函数/方法：

| 符号 | 行 | 是否公开API | 问题 | 更好的方案 |
|---|---|---|---|---|
| `__all__` | 57-68 | 部分 | 把 helper（GenerationStats、EngineBackpressureAdapter、safe_queue_size…）从 engine 再导出，扩大了表面积；api-surface 只列了 Engine | 1.8 保留导出，非 Engine 名字通过模块 `__getattr__` 发 DeprecationWarning，2.0 删除 |
| `Engine` 类 | 71 | 是（frozen，签名哈希守护 tests/arch/test_public_api_signatures.py:63-71） | 继承两个 Mixin；dispatcher/coordinator 读写它的私有状态 | 改为组合，见"目标设计" |
| `CRITICAL_EXCEPTIONS` | 73 | 否（未列出） | 无调用方（grep 只命中定义处） | 保留别名，无需改 |
| `__init__` | 75-130 | 是 | `normal`(84) 在 crawlo/ 中无人读（只有测试赋值）；`dispatcher_cls/distributed_cls` 注入和 `ENGINE_*_CLASS` 设置是为了"可配置"而加的扩展点，只有 tests/unit/test_engine_composition.py 用到 | 签名保留；内部改为构造显式组件；`ENGINE_*_CLASS` 在 1.8 继续接受并发弃用警告 |
| `_resolve_engine_component` | 132-145 | 否 | 加载失败静默回退（只打 warning） | 随 ENGINE_*_CLASS 一起弃用 |
| `_create_background_task` | 150-159 | 否 | 用 getattr 取 `_dispatcher._notify_slot_available` 挂回调：Engine 去碰 dispatcher 的私有方法；事件通知任务也占在途名额 | 删除；事件走 `emit_nowait`（不建任务或只建 1 个），请求任务由 Runner 管 |
| `_init_configs` | 161-204 | 否 | 22 个设置读成实例属性；`days`、`version`、`downloader_type` 等只用一次；分布式设置挂在 Engine 上，再被 Coordinator 反读 | 各组件从 settings 读自己的配置（一个 `EngineConfig` dataclass 即可），Engine 不保存别人的设置 |
| `_get_downloader_cls` | 206-223 | 否 | DOWNLOADER 为空时回退到 AioHttpDownloader，和 default_settings 里的默认 DOWNLOADER（Hybrid）不是一回事；DOWNLOADER_TYPE 和 DOWNLOADER 两个设置都能选下载器 | 下载器解析放到 downloader 包的工厂里（`downloader.create(crawler)`），Engine 不做 |
| `engine_start` | 225-227 | 是 | 只设置 `running=True` | 保留 |
| `start_spider` | 232-319 | 是 | ①它最后调用 `_open_spider` → `crawl()`，所以 start_spider **会跑完整个爬取过程**，名不副实；②`hasattr(self.scheduler,'open')` + iscoroutinefunction 双重判断是多余的（Scheduler.open 一定是 async）；③`downloader.open()` 同步调用，如果子类把 open 写成 async 会静默不 await；④seed 锁逻辑（278-297）是分布式专属代码，却写在骨架里；⑤`Spider.spider_opened()` 钩子从来没被调用（见 bug B7） | 拆成 `_open_components()` / `_resolve_seeds()` / `crawl()`；seed 锁移到 DistributedRuntime；调用 spider_opened 钩子 |
| `crawl` | 321-330 | 是 | 无问题（流程清楚） | 保留，内部改为 `Dispatcher.run()` |
| `_setup_generation` | 332-337 | 否 | 两种生成模式（见 engine_generation） | 只留一种 |
| `_cleanup_crawl` | 339-372 | 否 | 读 `crawler._process._shutdown_requested`（跨对象读私有属性，365） | 由 CrawlerProcess 在收到信号时调用 `engine.request_stop('shutdown')` |
| `_open_spider` | 374-376 | 否 | SPIDER_OPENED 用后台任务发出、不带 spider 参数，和 crawl 竞争；扩展里的 spider_opened 可能在第一批请求之后才跑完 | `await notify(SPIDER_OPENED, spider)` 后再开始 crawl（时间受 Subscriber timeout 限制） |
| `_handle_request_failure` | 381-413 | 否 | 无大问题；`hasattr(self.crawler,'stats')` 是防御性写法 | 移到 RequestRunner |
| `_crawl` | 415-465 | 否 | ①两跳任务；②`raise handled_error`/`raise`（425、449）抛进 TaskManager 的任务里，只被 done_callback 记日志，**关键错误不会停止爬虫**（bug B2，已复现）；③`_cancel_logged` 是动态属性；④response_time 包含下载延迟和 callback 时间，却被用来调整并发 | 主循环先拿限流槽，再建**一个**任务跑 `runner.process(request)`；关键错误通过 `engine.request_stop('error')` 显式上报 |
| `_fetch` | 467-500 | 否 | 无大问题（rescheduled 标志处理正确） | 移到 RequestRunner |
| `enqueue_request` | 505-509 | 是 | 无问题 | 保留 |
| `_schedule_request` | 511-515 | 否 | 每次成功入队都建一个后台任务发 REQUEST_SCHEDULED，哪怕没有订阅者；这些任务还占 dispatcher 在途名额 | `subscriber.emit_nowait(...)`：没有订阅者时零开销 |
| `_get_next_request` | 517-520 | 否 | 无问题 | 合并到 Dispatcher |
| `_check_control_state` / `_handle_distributed_idle` / `_try_claim_stale_pending` | 525-532 | 否 | 纯转发；只有测试调用 | 删除（下划线方法；测试改为直接测组件） |
| `_run_main_loop` / `_dispatch_requests` / `_check_components_idle` / `_exit` / `_check_all_idle` / `_should_exit` | 537-553 | 否 | 纯转发；`_exit` 还被 engine_generation.py:89 通过 self 调用 | 删除转发；生成器不应该决定 Engine 是否退出 |
| `close_spider` | 558-654 | 是 | ①只有 `reason != 'finished'` 时才等 task_manager 里的任务（568），`finished` 但仍有在途任务时（leader 协调关闭、control shutdown 都走 running=False → finished）会先关 pipelines 再关下载器（bug B5，疑似）；②`spider_closed()` 直接 await，用户写同步钩子会抛 TypeError，被当成 warning（592）；③异常路径用 `ensure_future` 发 SPIDER_CLOSED(reason='error')，任务没保存引用，而且 Crawler._cleanup（_crawler.py:325）还会再发一次；④调用 `processor.pipelines.close()`，却不调用 `processor.close()`，所以 MiddlewareManager.close 永远不执行（见 processor）；⑤两段几乎一样的"wait_for(5s)+cancel"代码 | 固定顺序：停止派发 → 等在途请求（带超时）→ 检查点 → spider_closed 钩子（common_call）→ pipelines → 中间件 → 下载器 → 集群 → 调度器；抽一个 `_close_with_timeout(coro, name)` |
| `get_generation_stats` | 659-665 | 是 | 依赖 `_backpressure_ctrl`、`task_manager.current_task` | 保留签名，数据从新组件取；`backpressure_stats` 字段保留（值来自 SeedFeeder） |

- 调用方：`crawlo/crawler/_crawler.py:289`（start_spider）、`:397/402`（close / close_spider；Engine 没有 `close`，被 hasattr 跳过）；`crawlo/stats/collector.py:110-127`（engine.task_manager.get_stats）；`crawlo/utils/concurrency/process_utils.py:111-113`（engine.task_manager.current_task）；`crawlo/cluster/*`（以 Mixin 的 self 访问 running/scheduler/_background_tasks/task_manager）；`crawlo/core/processor.py:185`（crawler.engine.enqueue_request）。测试：tests/ 中约 20 个文件，其中 tests/unit/test_engine_phase4.py、test_engine_phase5_coverage.py、test_critical3_double_cleanup.py、test_stale_pending_xclaim.py 用 `Engine.__new__` 手工拼属性，并且用 `inspect.getsource` 断言源码。

### crawlo/core/engine_dispatch.py (223 行)
- 职责：主循环、派发、空闲/退出判定。
- 结论：**重写**。名义上是组合，实际上 16 处读写 `engine.*` 私有状态（`_background_tasks`、`_fc_logged`、`task_manager._concurrency_limit`、`semaphore.current_value`、`_start_requests_source` …）；退出判定靠轮询。
- 逐个类/函数/方法：

| 符号 | 行 | 是否公开API | 问题 | 更好的方案 |
|---|---|---|---|---|
| `RequestDispatcher` | 25 | 否（不在 api-surface；在 engine.__all__ 里） | 持有整个 engine | 改为依赖显式端口：scheduler、limiter、runner、seed_feeder、exit_policy |
| `__init__` | 34-43 | 否 | 用 lambda"别名"engine 字段，形式上像封装，实际仍然是共享可变状态 | 构造参数注入 |
| `_notify_slot_available` | 45-47 | 否 | 被 Engine 通过 getattr 调用 | 槽位释放由 Limiter 自己唤醒 |
| `_current_max_inflight` | 49-55 | 否 | 读 TaskManager 私有 `_concurrency_limit` 和 semaphore；"+3"是魔法数 | 删除，主循环直接 `await limiter.acquire(request)` |
| `run_main_loop` | 60-127 | 否 | ①每轮最多 batch_size 次 `get(timeout=0.01)`；②`RUN_MODE` 每次空闲都重新读 settings（94、198）；③退出检查节奏有 3 个变量（exit_check_interval/min/max），而且在有请求的分支里也会每 10~20 轮跑一次完整的 5 组件检查；④`sleep(0.000001)` 作为让步；⑤空闲时 wait_for(0.1/0.5) 轮询，且每次都 `clear()`，可能吞掉在 wait 返回和 clear 之间设置的事件（影响很小，下一轮会重新取）；⑥分布式空闲分支调用 `handle_distributed_idle` 时会阻塞最多 30s，期间不处理 control 消息 | 事件驱动循环（见目标设计"退出状态机"） |
| `dispatch_requests` | 132-149 | 否 | 上限只约束"等信号量的包装任务 + 事件任务"（见概览第 2 点）；`_fc_logged` 写在 engine 上 | 由 Limiter 取代 |
| `check_components_idle` | 154-180 | 否 | 5 元组；`processor_idle` 与 `task_manager_done` 重复（Processor 在爬取任务里同步执行，见 processor）；`downloader.idle()` 也与 task_manager 重复（下载只在爬取任务里发生） | 只需要 `inflight == 0 and seeds_exhausted and queue_empty` |
| `exit_fast` | 182-185 | 否 | 只被 `_exit` 和 check_all_idle 用 | 删除 |
| `check_all_idle` | 187-189 | 否 | 与 exit_fast 完全相同 | 删除 |
| `should_exit` | 191-220 | 否 | `last_component_states` 只用于打 debug 日志；`has_pending_enqueues` 是为绕开"子请求 put 阻塞占槽导致死锁"而加的补丁 | 见目标设计：子请求入队不阻塞，这个检查就不需要了 |

- 调用方：crawlo/core/engine.py（构造 + 转发）；tests/unit/test_engine_composition.py、tests/fixtures/engine_components.py 等 5 个测试文件；docs 2 处。

### crawlo/core/engine_distributed.py (240 行)
- 职责：分布式 control state、idle 退出、主动 XCLAIM。
- 结论：**合并到 DistributedRuntime**（与 ClusterMixin 的 4 个子 Mixin 合并为一个组合对象，Engine 只通过窄接口调用）。
- 逐个类/函数/方法：

| 符号 | 行 | 是否公开API | 问题 | 更好的方案 |
|---|---|---|---|---|
| `DistributedCoordinator` | 30 | 否 | 22 处 `engine.*` 访问；配置通过 lambda 读 Engine 属性 | 自己从 settings 读配置 |
| `__init__` | 40-65 | 否 | `_idle_since_ref` 定义了却没人用（grep 只命中定义处）；idle 状态放在 Engine 上，"因为主循环也要读写"，但主循环并不读写它 | idle 状态归 DistributedRuntime 所有 |
| `check_control_state` | 70-115 | 否 | 每次主循环迭代都调用一次 Redis GET（engine_dispatch.py:73-74，只要启用了 messenger + dynamic_config）；Pub/Sub 已经推送 control 消息（coordinator_messaging.py:32-43），GET 只是兜底，没必要每轮都查；直接写 `engine.running=False` | 兜底轮询改为每 N 秒一次；用 `stop(reason)` 回调代替直接改 running |
| `handle_distributed_idle` | 120-171 | 否 | ①用 `scheduler.next_request_blocking` 取请求，**不做 callback 恢复**（bug B1）；②直接 `_create_background_task(engine._crawl(request))`，绕过在途上限；③阻塞期间（最长 30s）主循环不响应 pause/shutdown | 把阻塞取数统一放进 Scheduler.next_request(timeout=…)，统一恢复 callback；派发统一走 Limiter |
| `_inc_stats_counter` | 177-190 | 否 | 与 coordinator_messaging.py:90 重复 | 一个共享 helper（或直接 `stats.inc_value`，stats 总是存在） |
| `_set_stats_gauge` | 192-202 | 否 | 无调用方（grep 只命中定义处） | 删除 |
| `try_claim_stale_pending` | 207-237 | 否 | 访问 `scheduler.queue_manager._queue` 私有属性 | Scheduler 暴露 `claim_stale(min_idle, count)`，非 stream 队列返回 0 |

- 调用方：engine.py（构造 + 3 个转发）；tests 5 个文件（含 test_stale_pending_xclaim.py）；docs 3 处。

### crawlo/core/engine_generation.py (333 行)
- 职责：start_requests 生成 + spider 输出分发。
- 结论：**拆分**：生成部分 → `SeedFeeder`（只保留一种模式）；输出处理部分 → `OutputHandler`（与 Processor 合并）。
- 逐个类/函数/方法：

| 符号 | 行 | 是否公开API | 问题 | 更好的方案 |
|---|---|---|---|---|
| `RequestGenerationMixin` | 24 | 否（engine.__all__ 有，api-surface 没有） | 用类注解声明它依赖宿主的属性，是隐式接口 | SeedFeeder 组合对象；名字保留为已弃用别名 |
| `enqueue_request`（桩） | 36-37 | 否 | 只为类型检查 | 删除 |
| `_traditional_request_generation` | 39-104 | 否 | ①背压阈值 `max(concurrency*3*ratio, 20)` / `max(concurrency*ratio, 10)` 与 EngineBackpressureAdapter、`SCHEDULER_MAX_QUEUE_SIZE` 都不是一套规则；②每 0.1s 轮询 `async_size()`（Redis 队列是一次网络请求）；③异常分支调用 `self._exit()`，如果当时组件都空闲就把 `running=False`，**整个爬取以 finished 结束并清掉检查点**；④用 `sleep(0.00001)` 让步 | 单一水位：队列 < 低水位才拉下一批种子；内存队列用 Condition 唤醒，Redis 队列低频轮询；种子迭代器抛异常时记日志并标记 seeds_exhausted，不改 running |
| `_controlled_request_generation` | 106-152 | 否 | 默认关闭（`ENABLE_CONTROLLED_REQUEST_GENERATION=False`，default_settings.py:115），tests/ 中 0 引用（只有 docs 3 处）；`except Exception` 吞掉一切错误；同步分支在事件循环里直接 `for request in source`，不让步 | 弃用该设置（1.8 映射到统一的 SeedFeeder，打警告），2.0 删除 |
| `_process_generation_batch` | 154-211 | 否 | 用 gather 并发入队会打乱种子顺序；"最多等 1 秒后跳过"只是 break 出等待循环，并没有真的跳过，注释和行为不符；用的 queue_size 是批开始时的旧值 | 随受控模式删除 |
| `_enqueue_single_request` | 213-225 | 否 | 吞掉异常 | 删除 |
| `_should_pause_generation` / `_is_queue_full` / `_wait_for_capacity` | 227-247 | 否 | 只服务受控模式 | 删除 |
| `_handle_spider_output` | 253-288 | 否 | ①`processor is None` 时静默丢弃全部输出；②每个输出都经过 Processor 的队列 + 锁；③异常输出用后台任务通知 SPIDER_ERROR 后 raise | OutputHandler.handle(output, parent)：Request 注入 depth 后入队（不阻塞，见目标设计），Item 直接进 pipelines |
| `_handle_errback_output` | 290-333 | 否 | 与 engine_helpers.process_callback_output 是同一套"返回值归一化"逻辑的第二份实现（dict/list/gen/coroutine 分支重复） | 统一成一个 `iterate_outputs(result) -> AsyncIterator` |

- 调用方：engine.py（继承）；tests 2 个文件；docs 2 处。

### crawlo/core/engine_helpers.py (518 行)
- 职责：工具函数和背压适配器。
- 结论：**拆分**：`resolve_start_requests` / `process_callback_output` / `_as_item` 保留（合并成一个输出归一化模块）；`GenerationStats` 精简；`EngineBackpressureAdapter` **删除（需要弃用期：是，名字在 engine.__all__ 中再导出）**；`safe_queue_size` / `has_pending_enqueues` 删除（内部）。
- 逐个类/函数/方法：

| 符号 | 行 | 是否公开API | 问题 | 更好的方案 |
|---|---|---|---|---|
| `safe_queue_size` | 36-51 | 否 | 访问 `scheduler._is_memory_queue()` 和 `queue_manager._queue` 私有成员；非内存队列返回 -1，导致 EngineBackpressureAdapter 对 Redis 队列永远不暂停 | Scheduler 暴露一个同步、尽力而为的 `approx_size()` |
| `has_pending_enqueues` | 54-65 | 否 | 是针对"子请求 put 阻塞"死锁的补丁 | 子请求入队不阻塞后删除 |
| `GenerationStats` | 68-146 | 否（不在 api-surface） | `increment_batch`、`mark_start`、`mark_end` 没有调用方（grep 只命中定义处），所以 `duration`、`generation_rate`、`batches_processed` 永远是 0；`reset`、`__repr__` 也无调用方 | 只保留计数字段 + to_dict（get_generation_stats 依赖其 key） |
| `EngineBackpressureAdapter` | 149-355 | 否（engine.__all__ 再导出） | ①只有受控生成模式会用到（默认关闭）；②`is_overloaded` 读 `semaphore._initial_value` 私有属性；③`is_queue_full` 读 `_unified.strategy._config.threshold`；④创建了一个 BackpressureController，但只用了它的阈值；⑤wait_for_capacity 是带指数退避的轮询 | 删除；1.8 保留类（模块 `__getattr__` 发弃用警告） |
| `.__init__` / `_resolve_strategy` / `pause_count` / `total_wait_time` / `is_queue_full` / `is_overloaded` / `should_pause` / `wait_for_capacity` / `get_stats` / `reset` / `__repr__` | 169-355 | 否 | 同上；`reset`、`pause_count`、`total_wait_time` 只有测试使用 | 同上 |
| `resolve_start_requests` | 358-415 | 否（engine.__all__） | 逻辑正确；分支较多但都必要 | 保留 |
| `process_callback_output` | 418-490 | 否（engine.__all__） | 与 `_handle_errback_output` 重复；`spider is None` 检查多余（调用方已检查） | 合并成 `iterate_outputs` |
| `_as_item` | 493-506 | 否 | 无问题 | 保留 |
| `_coerce_async` / `_coerce_sync` | 509-518 | 否 | 无问题 | 保留 |

- 调用方：engine.py、engine_generation.py、engine_dispatch.py；tests 7 个文件。

### crawlo/core/processor.py (330 行)
- 职责：把回调产出的 Request/Item 交给调度器/管道。
- 结论：**重写**（保留类名和 api-surface 里的 9 个方法签名）。
- 逐个类/函数/方法：

| 符号 | 行 | 是否公开API | 问题 | 更好的方案 |
|---|---|---|---|---|
| `ProcessorState` | 27-32 | 否（未列出） | 生产路径里永远是 IDLE | 保留（get_stats 输出 state 名） |
| `Processor` | 35 | 是（frozen，签名哈希守护） | 见下 | 内部改为"当场处理"，不再有队列 |
| `__init__` | 61-96 | 是 | `PROCESSOR_BATCH_SIZE` 读了但没用；`_processing` dict + 计数器只为 idle 判断 | 去掉队列/锁/批量设置（设置保留读取但忽略，打弃用警告） |
| `open` | 98-121 | 是 | `crawler.middleware_manager` **没有任何地方赋值**（grep `middleware_manager\s*=` 0 命中），所以 MiddlewareManager.open() 在生产中从不执行；pipelines 的 open_spider 在这里调用，与 PipelineManager 的职责重叠 | 中间件生命周期交给下载器（下载器持有 MiddlewareManager，downloader/__init__.py:142）；Processor 只管 pipelines |
| `start` | 123-138 | 是 | 生产代码不调用 | 保留为空操作（返回 None 或已完成的 task），文档说明 |
| `_run_loop` | 140-168 | 否 | 生产中不执行；`wait_for(queue.get(), 1.0)` 轮询 | 删除 |
| `_handle_result` | 170-204 | 否 | 每个结果进出 `AsyncRLock` 4 次；单线程 asyncio 里计数器根本不需要锁；`except Exception` 吞掉 scheduler 的 `QueueFullTimeout`（policy=raise 时用户本来希望看到） | `handle(output)`：直接分发，计数器用普通 int |
| `_process_item` | 206-217 | 否 | 无问题 | 保留 |
| `_drain_queue` | 219-226 | 否 | 生产中不执行 | 删除 |
| `stop` | 228-252 | 是 | 生产中不执行 | 保留为空操作 |
| `enqueue` | 254-267 | 是 | put 后立即 process_once 把**整个共享队列**排空，任务 A 可能处理任务 B 的输出（因为中间有 await）；结果正确但没意义 | `await self.handle(output)` |
| `process_once` | 269-280 | 是 | 同上 | 保留，队列为空时直接返回 |
| `idle_async` | 282-290 | 是 | 与 task_manager.all_done 重复 | 保留，返回 `self._inflight == 0` |
| `close` | 292-307 | 是 | crawlo/ 中没有调用者；而且 middleware_manager 属性不存在，所以即使调用也是空操作 | 由 Engine.close_spider 调用，负责关闭 pipelines |
| `get_stats` | 309-324 | 是 | 无问题 | 保留 |
| `__len__` / `__repr__` | 326-330 | 否 | 无问题 | 保留 |

- 调用方：engine.py:261-263、:596-597、engine_generation.py:278/280、engine_dispatch.py:176；tests 11 个文件（含 test_high2_processor_race.py 的 getsource 断言）。

### crawlo/core/checkpoint_coordinator.py (136 行)
- 职责：检查点编排。
- 结论：**保留**（组合用法正确，没有碰 Engine 私有状态）。
- 逐个类/函数/方法：

| 符号 | 行 | 是否公开API | 问题 | 更好的方案 |
|---|---|---|---|---|
| `CheckpointCoordinator` | 19 | 否 | 无问题 | 保留 |
| `__init__` | 29-31 | 否 | 无问题 | 保留 |
| `resume_from_checkpoint` | 33-90 | 否 | 恢复出的请求直接 `scheduler.enqueue_request`，绕过 Engine，不会 set `_request_available`（主循环最多 0.1s 后会自己醒，问题不大）；`restore_fingerprints` 内部如何访问 scheduler 不在本切片 | 无需改 |
| `save_checkpoint` | 92-120 | 否 | 每次 new 一个 CheckpointManager（3 个方法各 new 一次），可以接受 | 可选：构造时创建一次 |
| `clear_checkpoint` | 122-136 | 否 | 无问题 | 保留 |

- 调用方：engine.py:204/272/578/585；tests 2 个文件。

### crawlo/core/scheduling/__init__.py (4 行)
- 结论：**保留**（frozen 导出 `Scheduler`/`TaskManager`）。无问题。

### crawlo/core/scheduling/task_manager.py (447 行)
- 职责：全局并发信号量 + 自适应调整 + 任务跟踪 + 统计。
- 结论：**重写**：TaskManager 保留为"在途任务登记 + 统计"（public 名字，api-surface 标为 experimental，导出名 frozen）；并发控制移到新 Limiter；`DynamicSemaphore` **弃用**（需要弃用期：是，模块级名字可被导入，但不在 api-surface）。
- 逐个类/函数/方法：

| 符号 | 行 | 是否公开API | 问题 | 更好的方案 |
|---|---|---|---|---|
| `TaskStats` | 43-71 | 否 | 无问题 | 保留 |
| `DynamicSemaphore` | 74-193 | 否 | ①**会悄悄改变用户设置的并发数**：平均耗时 < 0.2s 时 +5（最多 3 倍），> 1.0s 时 -5（最少 initial//3）。已复现：CONCURRENCY=8 → 13；响应慢 → 3。②用来调整的"响应时间"是整条 crawl_task 的耗时（含 DownloadDelay 睡眠、callback、pipeline），默认 DOWNLOAD_DELAY=0.5 下几乎不可能 < 0.2s，所以只会往下调；③每完成 2 个任务就 `asyncio.create_task(adjust_concurrency())` 一次，任务没保存引用（task_manager.py:300） | 删除自适应；如果要保留"自动限速"能力，做成 opt-in 的 AutoThrottle（按域名、基于下载延迟而不是整条任务耗时），1.8 提供 `CONCURRENCY_ADAPTIVE=True` 开关恢复旧行为 |
| `.acquire` | 93-112 | 否 | 先拿 asyncio.Lock 再判断，热路径上多一次加锁；取消处理正确 | Limiter 中用无锁计数 + waiter deque |
| `.release` | 114-121 | 否 | 无问题 | — |
| `._wake_waiters` | 123-135 | 否 | 没有跳过已取消（done）的 waiter，但取消路径会自己移除或归还，结果正确 | — |
| `.record_response_time` / `.adjust_concurrency` / `._adjust_semaphore_value` | 137-183 | 否 | 见上 | 删除 / 移到 AutoThrottle |
| `.current_value` / `.active_count` | 185-193 | 否 | dispatcher 和背压适配器通过它读状态 | Limiter 暴露 `in_use` / `capacity` |
| `TaskManager` | 196 | 是（experimental；名字 frozen） | 文档说它是"定时任务调度器"（api-surface 第 67 行），与实际不符 | 改文档；类保留 |
| `.__init__` | 203-216 | 是 | `current_task` 被 stats/collector、process_utils、close_spider 直接读 | 保留 `current_task` 属性 |
| `.create_task` | 218-303 | 是 | 先 acquire 信号量再建任务，这就是第二跳；done_callback 里计数、日志、释放、调整混在一起 | 1.8：新增参数 `acquire=True`（Engine 传 False，并发已由 Limiter 控制）；保持签名兼容（新增 kw-only 参数需要更新签名哈希） |
| `.create_task_nowait` | 305-324 | 是 | 名字叫 nowait，但会等信号量 | 保留 |
| `._wrap_with_timeout` | 327-338 | 否 | 多建一个任务 | 用 `asyncio.timeout`（3.11+）/ wait_for（3.10） |
| `.all_done` | 340-342 | 是 | 无问题 | 保留 |
| `.record_response_time` | 344-351 | 是 | 喂给自适应 | 弃用后为空操作 |
| `.get_stats` | 353-382 | 是 | 读 semaphore 私有 `_response_times` | 从 Limiter 取 |
| `.close` | 384-423 | 是 | **cancel_pending=False 时不等待任何任务就返回**：等待逻辑被缩进到 `if cancel_pending:` 分支下 `if self.current_task:` 的 else 里（406-423），这个 else 永远走不到（bug B3，已复现：等待 0.000s，仍有 1 个任务在跑）。crawlo/ 中没有调用者，所以只影响直接使用 TaskManager 的用户 | 修正缩进 |
| `._wait_all_done` | 425-427 | 否 | 只在走不到的分支里用 | 修正后保留 |
| `__enter__`/`__exit__`/`__aenter__`/`__aexit__` | 429-447 | 是 | 同步上下文管理器只是打 warning；`__aexit__` 因为 B3 不会等待 | 修正 B3 |

- 调用方：engine.py（构造、create_task_nowait、record_response_time、current_task、_concurrency_limit）、engine_dispatch.py、engine_helpers.py、engine_generation.py:51、cluster/coordinator_lifecycle.py:154（`_concurrency_limit`）、stats/collector.py:110-127、utils/concurrency/process_utils.py:111-113；tests 7 个文件（tests/unit/test_concurrency_control.py 直接构造）。

### crawlo/core/scheduling/task_scheduler.py (564 行)
- 职责：去重 → QueueManager；运行期 memory/redis 模式切换；ACK/NACK。
- 结论：**保留，局部修改**（公开方法全部 frozen；内部清理）。另外两点：①"运行期根据队列类型改写 settings（FILTER_CLASS、PIPELINES）"属于配置解析，应该在 Crawler 初始化时一次决定，不应该放在 Scheduler.open 里（与配置统一工作项衔接）；②阻塞取数要统一恢复 callback。
- 逐个类/函数/方法：

| 符号 | 行 | 是否公开API | 问题 | 更好的方案 |
|---|---|---|---|---|
| 模块常量 `_DEFAULT_CONCURRENCY` / `_DEFAULT_DELAY` | 29-30 | 否 | 无引用（grep 只命中定义处） | 删除 |
| `_MODE_CONFIG` | 35-54 | 否 | 靠类路径子串匹配（'memory_filter' in …）识别过滤器 | 移到配置解析阶段，按类判断 |
| `Scheduler` | 57 | 是（frozen） | — | — |
| `__init__` | 58-67 | 是 | 无问题 | 保留 |
| `_get_setting` / `_set_setting` | 73-86 | 否 | 运行期写 settings | 配置解析阶段完成后删除写操作 |
| `queue_type` | 92-97 | 是 | 读 `queue_manager._queue_type` 私有属性 | QueueManager 暴露 `queue_type` |
| `_is_memory_queue` / `_is_redis_queue` / `_is_stream_queue` | 99-106 | 否 | 被 engine_helpers.safe_queue_size 跨模块调用 | 公开为属性或保持内部 |
| `pending_enqueue_count` | 108-116 | 否 | 见 has_pending_enqueues | 子请求不阻塞后可删除 |
| `create_instance` | 122-136 | 是 | 无问题 | 保留 |
| `open` | 142-162 | 是 | 混合了队列创建和配置改写 | 只创建队列 |
| `_set_spider_name_on_config` | 164-172 | 否 | 运行期写 settings['SPIDER_NAME']，供 RedisKeyManager 读取（隐式数据流） | 显式把 spider_name 传给 QueueConfig |
| `_resolve_and_apply_config` / `_detect_mode_mismatch` / `_switch_to_correct_mode` / `_apply_mode_config` / `_swap_dedup_in_pipelines` | 178-280 | 否 | 运行期改写配置；`_swap_dedup_in_pipelines` 原地修改了 settings 中的 list（273-276） | 移到配置解析 |
| `_log_open_summary` | 282-289 | 否 | 无问题 | 保留 |
| `_check_filter_config` / `_process_filter_updates` / `_is_filter_matching_queue_type` / `_switch_to_redis_config` / `_switch_to_memory_config` / `_switch_config` | 292-315 | 否（下划线 + 注释 deprecated） | crawlo/ 和 tests/ 中 0 调用（已 grep） | 直接删除（内部名，不需要弃用期） |
| `next_request` | 321-340 | 是 | 每次调用 `get(timeout=0.01)`：主循环空闲时一轮最多 batch_size 次 → 至少 10ms 空转 | 增加 `timeout` 参数（kw-only，默认维持行为），主循环在空闲时一次阻塞等待 |
| `next_request_blocking` | 342-354 | 是 | **不调用 `restore_after_deserialization`**，Redis 取出的请求丢失 callback（bug B1） | 与 next_request 共用反序列化恢复 |
| `enqueue_request` | 356-397 | 是 | 访问 `queue_manager._priority_calculator` 私有成员 | QueueManager 在 put 成功后自己更新 |
| `_get_enqueue_full_policy` / `_resolve_put_timeout` | 399-425 | 否 | 有 settings 回退的双路径 | 只从 QueueConfig 读 |
| `_handle_queue_full_timeout` | 427-449 | 否 | 无问题 | 保留 |
| `async_idle` / `async_size` | 455-469 | 是 | 无问题 | 保留 |
| `__bool__` | 471-473 | 否 | 是为历史 `__len__` 加的；`_ack_message` 的注释（cluster/coordinator.py:36-37）已经过时 | 保留，修注释 |
| `close` | 479-491 | 是 | `isinstance(closed, Callable)` 写法古怪，但能用 | `callable(...)` |
| `next_request_with_ack` | 493-524 | 是 | crawlo/ 中无调用者（只出现在签名哈希测试里）；访问 `queue_manager._queue` | 保留（frozen），内部改为通过 QueueManager 公开方法 |
| `ack_request` / `nack_request` | 526-564 | 是 | 访问 `queue_manager._queue`；`nack_request` 末尾 564 行是一段死字符串 | 删死字符串；QueueManager 暴露 ack/nack |

- 调用方：engine.py、engine_distributed.py、checkpoint_coordinator.py、cluster/*（scheduler.queue_manager、async_idle、enqueue_request）、cluster/coordinator.py:43-49（ack/nack）；tests 很多（签名哈希、tests/unit 中的 scheduler 测试）。

### crawlo/core/errors.py (8 行)
- 职责：`crawlo.errors` 的兼容别名。
- 结论：**保留**（api-surface 把 `Failure` 的来源写成 `crawlo.core.errors`，frozen）。无问题。可以考虑把 api-surface 的"实际来源"改为 `crawlo.errors`。
- 调用方：crawlo/ 中 0 处 import（已 grep），只给外部用户使用。

### crawlo/errors.py (428 行)
- 职责：错误分类器、异常体系、Failure。
- 结论：**保留，修 ErrorClassifier 分类顺序**；异常类型全部保留（`Failure`/`ErrorContext`/`DetailedException` frozen）。
- 逐个类/函数/方法：

| 符号 | 行 | 是否公开API | 问题 | 更好的方案 |
|---|---|---|---|---|
| `ErrorClassifier` | 37 | 未列出（随 errors 模块导出） | ①`RESOURCE_EXCEPTIONS` 里的 5 个类型**全部是 OSError 的子类**，而 `NETWORK_EXCEPTIONS`/`RETRYABLE_EXCEPTIONS` 包含 OSError，所以 `get_error_category` 永远不会返回 'resource'，`should_retry(PermissionError())` 返回 True（已复现）；②`CRITICAL_EXCEPTIONS` 包含 KeyboardInterrupt/SystemExit，这两个不是 Exception 子类，`except Exception` 根本接不到，写在这里没意义；③`NETWORK_EXCEPTIONS` 与 `RETRYABLE_EXCEPTIONS` 内容完全相同。crawlo/ 中只有 engine.py 用 `is_critical`（pipelines/generic_sql.py 用的是 utils.db 里另一个同名 ErrorClassifier） | 先判断 resource，再判断 network；文档说明 critical 列表；同名类是重复实现，改名或合并（与 utils 切片协调） |
| `is_critical` / `is_network_error` / `is_data_error` / `is_resource_error` / `should_retry` / `get_error_category` / `get_all_categories` | 86-144 | 同上 | 见上 | 见上 |
| `is_critical_error` / `should_retry_error` / `get_error_category` | 147-156 | 同上 | crawlo/ 中无调用者 | 保留（体量小） |
| `CrawloException` 及其子类（ComponentInitException、MiddlewareInitError、PipelineInitError、ExtensionInitError、ConfigException、NotConfigured、NotConfiguredError、ConfigValidationError、TransformTypeError、ReceiverTypeError、ScheduleException、OutputException、OutputError、InvalidOutputError） | 164-255 | 是 | `NotConfigured` 和 `NotConfiguredError` 名字几乎一样、语义不同，容易混淆；`ReceiverTypeError` 与 event.py:54 的同名类**是两个不同的类**（event 中的那个只继承 TypeError），`except crawlo.errors.ReceiverTypeError` 抓不到 Subscriber.subscribe 抛出的异常 | event.py 改为从 errors 导入（errors 版同时是 TypeError 子类，原有 `except TypeError` 不受影响） |
| `DetailedException` | 259-301 | 是（frozen） | 无问题 | 保留 |
| `ErrorContext` | 305-323 | 是（frozen） | 无问题；utils/errors 已经是从这里再导出（utils/errors/__init__.py:15），不是重复实现 | 保留 |
| `Failure` | 329-382 | 是（frozen） | 无问题（Twisted 风格接口 getErrorMessage/getTraceback 是有意的兼容） | 保留 |

- 调用方：engine.py、engine_generation.py、utils/errors、大量模块导入异常类型；tests 大量使用。

### crawlo/event.py (378 行)
- 职责：事件枚举 + 发布订阅。
- 结论：**重写 Subscriber 内部**（公开名字 `CrawlerEvent`/`Subscriber`/`NotifyResult`/`CRITICAL_EVENTS` frozen，方法签名不变）。
- 逐个类/函数/方法：

| 符号 | 行 | 是否公开API | 问题 | 更好的方案 |
|---|---|---|---|---|
| `CrawlerEvent` | 18-46 | 是（frozen） | 无问题 | 保留 |
| `ReceiverTypeError` | 54-55 | 是（`__all__`） | 与 errors.ReceiverTypeError 重复（见上） | `from crawlo.errors import ReceiverTypeError` |
| `ReceiverCoroutine` | 58 | 否 | 无问题 | 保留 |
| `CRITICAL_EVENTS` | 62-66 | 是（frozen） | 无问题 | 保留 |
| `NotifyResult` | 69-92 | 是（frozen） | `success_count = len(results) - len(errors)`：订阅者"返回"一个 Exception 对象时它进了 errors 却不进 results（270-281），计数会偏少 | 统一：每个订阅者在 results 里恰好占一格 |
| `Subscriber` | 95 | 是（frozen） | — | — |
| `.__init__` | 108-129 | 是 | 注释写"弱引用"，实际是强引用 dict | 改注释 |
| `.subscribe` | 131-149 | 是 | 无问题 | 保留 |
| `.unsubscribe` | 151-164 | 是 | 无问题 | 保留 |
| `._get_sorted_subscribers` | 166-195 | 否 | `isinstance(receiver, Callable)` 的"弱引用检查"永远为真；访问不存在的 event 时会因为 defaultdict 插入空 dict | 只做排序 + 缓存 |
| `.notify` | 197-327 | 是 | ①每次调用 `get_logger`（219）；②每个订阅者建一个任务（233/235），`timeout>0` 时 `wait_for` 在 3.11 以下还会再包一层；③任务是先全部创建再逐个 `wait_for`，所以排在后面的订阅者实际可用时间比 timeout 长；④超时后 `task.cancel()` 是多余的（wait_for 已经取消）；⑤引擎侧对 REQUEST_SCHEDULED/ITEM_* 等高频事件是 `create_task(notify(...))` 发出的，再加上每个订阅者一个任务，按已知结论每个请求要多派生 2+ 个任务 | 见目标设计"事件分发" |
| `._safe_execute` | 329-344 | 否 | 非协程分支永远走不到（subscribe 拒绝非协程函数） | 删除 |
| `._throttle_tasks` | 346-368 | 否 | **限流无效**：传进来的任务已经在运行，再用 Semaphore 包一层并不能限制并发（已复现：max_concurrency=1，3 个订阅者同时运行）；而且等待完后，notify 又会对同一批任务再 wait_for 一次 | 删除；如果确实需要限流，在调用订阅者之前获取信号量 |

- 调用方：crawlo/core/factories.py:146（`Subscriber()`，默认参数）；notify 调用点：engine.py:375/515/648、engine_generation.py:284、crawler/_crawler.py:325、middleware/middleware_manager.py:212/276/288、pipelines/manager.py:220/227；subscribe 调用点：extensions/__init__.py:75-91、log_interval.py、request_recorder.py、monitor/base.py、middleware/request_ignore.py:40；tests 13 个文件（tests/unit/test_high1_subscriber_silent_error.py 断言 NotifyResult / `_last_notify_result`）。

---

## 跨文件问题

1. **跨对象访问私有状态**（已 grep）：
   - `engine_dispatch.py` → `engine._background_tasks`(137/140/145/178)、`engine._fc_logged`(138/142/148)、`engine._start_requests_source`(41)、`engine._request_available`(42)、`task_manager._concurrency_limit`(52/66)、`task_manager.semaphore.current_value`(53-54)。
   - `engine_distributed.py` → `engine._idle_since`/`_idle_scan_counter`(131-163)、`engine._worker_idle_timeout` 等 4 个配置(52-55)、`engine.running`(110)、`engine._create_background_task`/`_crawl`(149)、`scheduler.queue_manager._queue`(221)。
   - `engine.py` → `dispatcher._notify_slot_available`(155-158)、`crawler._process._shutdown_requested`(365)、`crawler._resource_manager`(251-253)。
   - `engine_helpers.py` → `scheduler._is_memory_queue()`(44)、`queue_manager._queue`(46)、`semaphore._initial_value`(268)、`_unified.strategy._config`(248)。
   - `cluster/coordinator_lifecycle.py:154`、`coordinator_leader.py:45/57/65`、`coordinator_messaging.py:43` 以 Mixin 身份直接写 `self.running`、读 `self._background_tasks`、`self.task_manager._concurrency_limit`。
   - `cluster/coordinator.py:30/47-48` `_ack_message` 读 `engine._cluster_state`。
2. **同一逻辑多份实现**：
   - "回调返回值归一化"：engine_helpers.process_callback_output(418-490) 与 engine_generation._handle_errback_output(290-333)。
   - 生成侧背压：engine_generation.py:51-72（高低水位）与 EngineBackpressureAdapter（受控模式）与 QueueManager.put 的阻塞。
   - 空闲判断：dispatcher.check_components_idle、cluster `_check_leader_shutdown_conditions`（coordinator_leader.py:110-140）各写了一套，判据不同（后者只看 `_background_tasks`）。
   - `_inc_stats_counter`：engine_distributed.py:177 与 coordinator_messaging.py:90。
   - `ReceiverTypeError`：errors.py:236 与 event.py:54。
   - `ErrorClassifier`：crawlo/errors.py:37 与 crawlo/utils/db/pipeline_utils.py（同名不同类）。
3. **默认值不一致**：CONCURRENCY 回退值 engine.py:162 为 8、aiohttp_downloader.py:145 为 12（default_settings 提供 8，所以只在 settings 缺失时才有差别）；DOWNLOADER 为空时 Engine 回退到 AioHttp（engine.py:216-218），而 default_settings 指定 Hybrid。
4. **`_background_tasks` 的含义被误用**：它只包含"等信号量的包装任务 + 事件任务"，但 cluster `_drain_inflight_tasks`（coordinator_lifecycle.py:369）和 `_check_leader_shutdown_conditions`（coordinator_leader.py:128）把它当成"在途爬取任务"（bug B4）。
5. **中间件生命周期是死代码**：MiddlewareManager.open/close 只被 Processor 通过 `crawler.middleware_manager` 调用，而这个属性从未被赋值。目前 crawlo/middleware 中也没有中间件定义 open/close（grep 只命中 manager 自己），所以当前没有可见故障，但用户中间件写的 open/close 钩子不会执行。
6. **Spider 钩子不对称**：`spider_closed()` 由 Engine 调用（engine.py:589-594），`spider_opened()` 在 crawlo/ 中没有调用点（grep 只命中扩展的 super() 调用和订阅）。
7. **分层**：本切片本身没有 import-linter 例外（`ignore_imports` 中无 crawlo.core.engine*/processor/scheduling 条目）。engine.py 从 cluster（更低层）导入 `ClusterMixin`/`_ack_message` 是合规的，但"高层继承低层 Mixin、低层 Mixin 再写高层状态"在逻辑上是反向依赖。
8. **测试依赖源码文本**：本切片相关 11 个测试文件使用 `inspect.getsource`（test_asyncio_cleanup、test_critical3_double_cleanup、test_high2_processor_race、test_engine_phase4、test_stale_pending_xclaim、test_high3_semaphore_lock、integration/test_core_fixes、test_optimization_plan、test_optimization_verification、arch/test_v2_deletion_checklist、test_root_scripts_optimizations）。重写前需要先把这些测试改成行为测试，否则任何重构都会导致它们失败。

---

## 目标设计

原则：一个请求一个任务；一个限流点；组件之间只通过构造时注入的窄接口通信；退出由状态变化触发，不靠轮询。

### 模块划分（都放在 `crawlo/core/` 下，不新增包层级）

```
core/engine.py         Engine：公开生命周期方法（签名不变），装配 + 持有 RunState
core/limiter.py        Limiter：全局 + 按域名并发，延迟在槽外等待                （新）
core/runner.py         RequestRunner：download → callback → outputs → ack         （新，取代 _crawl/_fetch）
core/outputs.py        iterate_outputs() + OutputHandler（深度注入、入队、交给 pipelines）（新，合并 helpers 与 errback 处理）
core/seeds.py          SeedFeeder：start_requests → scheduler，单一水位             （新，取代 RequestGenerationMixin）
core/dispatch.py       Dispatcher：主循环 + ExitPolicy（Standalone / Distributed）  （重写 engine_dispatch）
cluster/runtime.py     DistributedRuntime：ClusterState、seed 锁、control、idle、XCLAIM、ack/nack（合并 engine_distributed + ClusterMixin 的 4 个子 Mixin；放在 cluster 层，只依赖下面定义的协议）
core/processor.py      Processor：保留公开方法，内部当场处理
core/scheduling/*      Scheduler 保留；TaskManager 变为在途登记 + 统计
```

### 关键接口

```python
@dataclass
class RunState:                       # Engine 唯一持有，其他组件只读或通过回调修改
    running: bool = False
    close_reason: str = 'finished'
    seeds_exhausted: bool = False
    inflight: int = 0
    wake: asyncio.Event               # 入队 / 任务完成 / 种子耗尽 / 停止请求时 set

class EngineControl(Protocol):        # 传给 DistributedRuntime / SeedFeeder / Runner
    def request_stop(self, reason: str) -> None: ...
    @property
    def state(self) -> RunState: ...  # 只读使用

class Limiter:
    def __init__(self, concurrency: int, per_domain: int, delay_fn: Callable[[str], float]): ...
    async def acquire(self, request) -> Slot      # 可取消；返回时已占全局 + 域名槽
    def release(self, slot) -> None
    in_use: int; capacity: int
```

### 单一限流器（Limiter）的行为

- 位置：`crawlo/core/limiter.py`。它在 core 层，因为下载器（低层）不应该决定调度。下载器不再自己建并发 Semaphore（aiohttp/httpx 的 `_semaphore` 在 1.8 改为读取同一个 CONCURRENCY 但设为不限制，或在设置 `DOWNLOADER_OWN_SEMAPHORE=True` 时保留，作为兼容开关）。浏览器下载器的 page semaphore 是资源池而不是限流，保留。
- 算法（单线程 asyncio，不需要锁）：
  1. 取域名 d，读 `next_allowed[d]`。如果 `now < next_allowed[d]`，**不占任何槽**直接 `sleep(next_allowed[d] - now)`，醒来后重新检查（别的请求可能已经把时间推后）。
  2. 如果 `global_in_use >= concurrency` 或 `domain_in_use[d] >= per_domain`，挂到等待队列（全局一个 deque，按域名过滤唤醒），被 release 唤醒后回到第 1 步。
  3. 占槽：`global_in_use += 1; domain_in_use[d] += 1; next_allowed[d] = now + delay_fn(d)`（随机化逻辑与 DownloadDelayMiddleware 相同：`uniform(delay*lo, delay*hi)`）。
  4. release：两个计数减一，唤醒第一个可以运行的等待者。
- 主循环对 Limiter 的使用：**先 acquire 再出队**是不可行的（不知道域名），所以是"出队 → acquire → 建任务"。为了避免某个域名被延迟时堵住其他域名，Dispatcher 对每个出队的请求单独 `create_task(run_one(request))`，任务内部先 `await limiter.acquire()`；同时 Dispatcher 用一个"已出队未拿槽"上限（= concurrency）防止把整个队列都拉进内存。这样每个请求只有**一个**任务，延迟等待时不占全局槽。
- DownloadDelayMiddleware：Limiter 启用延迟时（默认），中间件的 `process_request` 变为直接放行（读取 `DOWNLOAD_DELAY_IN_LIMITER`，默认 True；设为 False 恢复旧的"占槽睡眠"行为）。用户通过 `DOWNLOAD_DELAY`、`RANDOMNESS`、按域名延迟设置的配置，Limiter 用同一套解析函数读取，语义（同一域名两次请求开始之间的最小间隔）不变。
- 重试退避：配合已承诺的 `RETRY_QUEUE_MODE=requeue`，重新入队时写入 `meta['not_before']`，Limiter 第 1 步同时检查它。
- 自适应：默认关闭（1.8 行为变更，提供 `CONCURRENCY_ADAPTIVE=True` 恢复 DynamicSemaphore 旧行为）。理由：当前实现会悄悄违背用户的 CONCURRENCY 设置，并且依据的是整条任务耗时（已复现 8→13 / 8→3）。

### TaskManager / DynamicSemaphore / 背压适配器的去留

- **TaskManager**：保留（名字 frozen，api-surface 标 experimental）。Engine 用它登记在途任务和统计（`current_task`、`get_stats`、`all_done` 仍然有效，stats/collector 和 process_utils 不用改），但并发由 Limiter 控制：`create_task(coro, timeout=None, *, acquire=True)`，Engine 传 `acquire=False`。修复 B3。`_concurrency_limit` 保留为只读别名（cluster 在读）。
- **DynamicSemaphore**：弃用。只在 `CONCURRENCY_ADAPTIVE=True` 时由 Limiter 包装使用；2.0 删除。
- **EngineBackpressureAdapter**、**受控生成模式**、`_traditional_request_generation` 的独立水位：删除，用 SeedFeeder 的单一水位替代。`BACKPRESSURE_STRATEGY`、`ENABLE_CONTROLLED_REQUEST_GENERATION`、`REQUEST_GENERATION_BATCH_SIZE`、`REQUEST_GENERATION_INTERVAL` 在 1.8 读取时发弃用警告。`queue/backpressure`（QueueManager 侧）属于队列切片，不在这里处理。

### 子请求入队不阻塞（消除死锁补丁）

当前：回调产出的子请求在爬取任务里 `await scheduler.enqueue_request`，队列满时阻塞到 `ENQUEUE_DROP_TIMEOUT`（默认 50s），同时占着并发槽；主循环又要等槽才能继续出队，于是可能所有槽都卡在 put 上，直到超时丢请求（疑似 B6）。`has_pending_enqueues` 就是为了这个而加的补丁。

目标：`SCHEDULER_MAX_QUEUE_SIZE` 只约束 **种子生成**（SeedFeeder 在队列低于水位时才拉取），回调子请求总是直接入队（内存队列允许超过软上限；Redis 队列本来就没有硬上限）。这与 Scrapy 只对 start_requests 做背压的做法一致。设置 `ENQUEUE_CHILD_BLOCKING=True` 保留旧行为。之后 `pending_enqueue_count` 和 `has_pending_enqueues` 都可以从退出判定中去掉。

### Processor（多 worker 的问题）

由于 Processor 实际上是在爬取任务里当场执行的，"多 worker"没有意义。推荐：
- `OutputHandler.handle(output)` 当场执行：Request → 注入 depth → `scheduler.enqueue_request`（不阻塞，见上）；Item → `pipelines.process_item`。没有队列、没有锁。
- 并发度天然等于在途请求数（≤ CONCURRENCY），与现在实际行为一致，不是行为变更。
- `Processor` 类保留全部 9 个公开方法：`enqueue` = `await handle(output)`；`start`/`stop` 为空操作；`process_once` 在内部队列为空时直接返回；`idle_async` 返回内部在途计数是否为 0。
- 如果以后要把慢 pipeline 和下载解耦，再加可选的 `PROCESSOR_WORKERS=N` + 有界队列（队列满时让爬取任务等待，即背压）。1.8 不需要。
- 这与 roadmap W2.4 不同，W2.4 的前提（单消费者）不成立。

### 事件分发（不为每个订阅者建任务）

- `Subscriber.notify(event, *a, **kw)`（保留签名，等待全部订阅者）：
  - 没有订阅者：立即返回 `[]`（不创建协程）。
  - 按优先级**依次** `await receiver(...)`，每个订阅者用 `asyncio.timeout(self._timeout)`（3.11+）；3.10 上只有 timeout>0 时才用 wait_for。这改变了"并发通知"的语义，订阅者之间变为串行：总耗时可能变长，但事件只有 8 种，订阅者都是轻量扩展。提供 `Subscriber(concurrent=True)` 或设置 `EVENT_NOTIFY_CONCURRENT=True` 恢复 gather。
  - 模块级 logger，不在每次调用时 get_logger。
- 新增 `emit_nowait(event, *a, **kw)`：没有订阅者时什么都不做；否则建**一个**任务依次执行订阅者，任务登记在 Subscriber 自己的集合里（close 时等待），**不**计入引擎在途数。引擎、中间件、管道里原来 `create_task(subscriber.notify(...))` 的 8 处全部换成它。
- 删除 `_throttle_tasks`（无效）和 `_safe_execute`（走不到的分支）；`max_concurrency` 参数保留但 1.8 发弃用警告（因为从来没生效过）。

### 退出 / 空闲状态机

当前问题：5 组件元组 + 二次确认 + 3 个节奏变量 + 0.1s/0.5s 轮询 + `has_pending_enqueues` 补丁；其中 processor/downloader 两项与 task_manager 重复；而且 `_background_tasks` 和真实在途数不是一回事。正确性大体可以，但只是靠轮询"凑出来"的，很难推理。

在新结构下，所有状态变化都发生在已知位置，可以做成事件驱动：

```
状态：RUNNING → DRAINING → STOPPED
inflight：在 run_one 任务开始时 +1、finally 中 -1（outputs 已经当场处理完，子请求已在队列中）
seeds_exhausted：SeedFeeder 迭代结束 / 抛错 / 检查点恢复 / 非 seed 节点时置 True

Dispatcher.run():
    while state.running:
        req = await scheduler.next_request()          # 非阻塞
        if req: spawn run_one(req); continue
        if exit_policy.should_finish(state, scheduler):   # Standalone: seeds_exhausted and inflight==0 and await scheduler.async_idle()
            break
        state.wake.clear()
        await exit_policy.wait(state)                 # Standalone: await wake.wait()（内存队列）或 wait_for(wake, poll)（Redis 队列，有外部生产者）
                                                      # Distributed: scheduler.next_request(timeout=…) 阻塞取 + idle 计时 + 低频 control 兜底
wake.set() 的位置：enqueue 成功、run_one 结束、seeds_exhausted、request_stop()
```

为什么不需要"二次确认"：单线程 asyncio 中，`inflight==0` 意味着没有任务处在 download/callback/输出处理之中，子请求已经同步写入了队列；判断和 `async_idle()` 之间唯一的 await 点是 Redis 查询，期间只有外部生产者能改变状态，这种情况由 Redis 场景的轮询兜底。事件订阅者不再影响退出判断（emit_nowait 的任务由 Subscriber 在 close 时等待）。

分布式 ExitPolicy：把 `handle_distributed_idle`（idle 超时 + XCLAIM）、leader 协调关闭、control state 都收进 DistributedRuntime，它通过 `EngineControl.request_stop(reason)` 结束运行，判断"本 worker 是否空闲"时读 `state.inflight`，而不是 `_background_tasks`（修 B4）。

### 公开面与兼容

- Engine：`__init__`（含 dispatcher/distributed 参数，1.8 接受并忽略非 None 值并发警告）、`engine_start`、`start_spider`、`crawl`、`enqueue_request`、`close_spider`、`get_generation_stats` 签名不变；`engine.task_manager`、`engine.scheduler`、`engine.downloader`、`engine.processor`、`engine.spider`、`engine.running`（property → RunState）保持可读。
- Engine 不再继承 `ClusterMixin`：`ClusterMixin`/`ClusterState` 在 api-surface 是 frozen，类本身保留可导入（ClusterMixin 1.8 标记弃用）。Engine 上旧的 `_init_cluster`/`_shutdown_cluster` 等下划线方法，1.8 通过 `__getattr__` 转发到 DistributedRuntime 并发 DeprecationWarning，2.0 删除。
- `RequestGenerationMixin`、`RequestDispatcher`、`DistributedCoordinator`、`EngineBackpressureAdapter`、`GenerationStats`、`safe_queue_size`、`has_pending_enqueues` 从 `crawlo.core.engine` 仍可导入（模块 `__getattr__` + 警告）。
- 签名哈希测试：TaskManager.create_task 新增 kw-only 参数，Scheduler.next_request 新增 kw-only `timeout`，需要更新 BASELINE（属于新增，不是删除）。

---

## 工作项

| ID | 内容 | 涉及文件 | 风险 | 工作量 | 兼容策略 | 验证 |
|---|---|---|---|---|---|---|
| R0 | 先把 11 个 `inspect.getsource` 测试改为行为测试；为当前的退出/关闭行为补端到端基准测试（standalone 正常结束、shutdown 信号、callback 抛 MemoryError、distributed 用 fakeredis） | tests/unit/*、tests/integration/* | 低 | M | — | 测试在旧实现上全部通过 |
| R1 | 修复独立 bug：B1（next_request_blocking 恢复 callback）、B3（TaskManager.close 缩进）、B7（调用 spider_opened 钩子）、B8（spider_closed 用 common_call）、ErrorClassifier 分类顺序、event.ReceiverTypeError 改为从 errors 导入、删除 `_throttle_tasks` | task_scheduler.py、task_manager.py、engine.py、errors.py、event.py | 低 | S | 纯修复 | 新增针对性单测（repro01.py 中 A/C/D/F 的断言反转） |
| R2 | 关键错误上报：`_crawl` 中的关键错误改为 `request_stop('error')`，不再 raise 进任务（B2） | engine.py | 低 | S | 行为修复（原意就是停止） | 单测：callback 抛 MemoryError → crawl 结束且 close_reason='error' |
| R3 | 事件：Subscriber 串行分发 + `emit_nowait`；8 处 `create_task(notify())` 替换；模块级 logger | event.py、engine.py、engine_generation.py、middleware_manager.py、pipelines/manager.py | 中（订阅者执行顺序/并发语义变化） | S | `EVENT_NOTIFY_CONCURRENT=True` 恢复 gather | test_high1_subscriber_silent_error 通过；基准：每请求任务数 |
| R4 | Limiter（全局 + 按域名 + 槽外延迟）；Engine 用它代替 DynamicSemaphore + dispatcher 在途上限；TaskManager `acquire=False`；单任务派发；DownloadDelayMiddleware 在 Limiter 模式下放行 | 新 core/limiter.py、engine.py、engine_dispatch.py、task_manager.py、middleware/download_delay.py、downloader/aiohttp_downloader.py、httpx_downloader.py | 高（吞吐与礼貌性行为） | L | `DOWNLOAD_DELAY_IN_LIMITER=False`、`CONCURRENCY_ADAPTIVE=True`、`DOWNLOADER_OWN_SEMAPHORE=True` 三个开关恢复旧行为 | 本地 mock 服务器：同域名请求间隔 ≥ delay；并发 64 吞吐 ≥ 并发 8；任意时刻在途 ≤ CONCURRENCY |
| R5 | 子请求入队不阻塞；SeedFeeder 单一水位；删除受控生成模式和 EngineBackpressureAdapter 的使用 | 新 core/seeds.py、engine_generation.py、engine_helpers.py、task_scheduler.py（或 queue_manager 的 put 选项） | 中 | M | `ENQUEUE_CHILD_BLOCKING=True`；旧设置读取时警告 | 小队列（MAX_QUEUE_SIZE=20）+ 每页产出 50 个子请求：不丢请求、不卡住 |
| R6 | Processor/OutputHandler 当场处理，去掉队列和锁；合并两份输出归一化 | processor.py、新 core/outputs.py、engine_generation.py、engine_helpers.py | 低（与现行实际行为一致） | M | Processor 9 个公开方法保持 | 签名哈希测试；Item 数与旧实现一致 |
| R7 | 事件驱动的退出状态机 + ExitPolicy；删除 5 组件检查、`has_pending_enqueues` | engine_dispatch.py → core/dispatch.py | 中 | M | 无配置变化 | R0 的端到端测试；空闲退出延迟 < 50ms（当前最多约 0.5s） |
| R8 | DistributedRuntime：合并 DistributedCoordinator + ClusterMixin 4 个子 Mixin，通过 EngineControl 交互；修 B4（以 inflight 判断空闲 / drain）；control state 兜底改为低频 | engine_distributed.py、cluster/coordinator*.py、engine.py | 高 | L | ClusterMixin/ClusterState 保留可导入；Engine 下划线方法 `__getattr__` 转发 + 警告 | fakeredis 集成测试：pause/resume/shutdown、idle 超时、XCLAIM、drain 等到真实在途任务 |
| R9 | Engine 骨架收尾：去掉两个 Mixin 继承和转发方法；close_spider 固定顺序并始终等待在途任务（修 B5）；中间件生命周期交给下载器；`_cleanup_crawl` 不读 CrawlerProcess 私有属性 | engine.py、processor.py、downloader/__init__.py、crawler_process | 中 | M | 公开方法签名不变；ENGINE_*_CLASS 警告 | `engine._` 跨对象访问 grep 结果为 0；签名哈希测试 |
| R10 | Scheduler 清理：删除 6 个 deprecated 内部方法和 2 个无用常量、nack_request 末尾死字符串；通过 QueueManager 公开方法访问 `_queue`/`_priority_calculator`；配置改写移到配置解析（与配置切片协调） | task_scheduler.py、queue/queue_manager.py | 低~中 | M | 公开方法不变 | 现有 scheduler 测试 |

---

## 发现的 bug

| ID | 位置 | 描述 / 失败场景 | 状态 |
|---|---|---|---|
| B1 | core/scheduling/task_scheduler.py:342-354（由 core/engine_distributed.py:143 调用） | `next_request_blocking` 不调用 `restore_after_deserialization`。Redis 队列（stream 用 `Request.from_dict`）反序列化后 `callback=None`，callback 信息还留在 `meta['_callback_info']` 里。分布式模式下，只要非阻塞 `get()` 取空，主循环就进入 `handle_distributed_idle`，这一路取到的请求会被交给 `spider.parse` 而不是用户指定的回调（例如详情页被列表页解析函数处理）。队列接近空的时候（长尾、多 worker 抢任务）很常见 | **部分复现**：repro01.py F 证明 to_dict/from_dict 后 callback 为 None 且 `_callback_info` 仍在 meta 中；阻塞路径不做恢复是读代码确认的；未用真实 Redis 端到端跑 |
| B2 | core/engine.py:424-425、447-449 | 关键错误（MemoryError/RecursionError/SystemError）在 crawl_task 里 `raise`，但 crawl_task 是 TaskManager 创建的独立任务，异常只被 done_callback 记录（task_manager.py:282-289），爬虫不会停止，与日志"遇到关键错误，停止爬虫"相反 | **已复现**（repro01.py B：create_task_nowait 正常返回，只有 exception_count=1） |
| B3 | core/scheduling/task_manager.py:406-423 | `close(cancel_pending=False)`（默认）不等待任务：等待分支被缩进到 `if cancel_pending:` 下面，属于不可达的 else。`async with TaskManager()` 退出时同样不等待 | **已复现**（repro01.py A：等待 0.000s，仍有 1 个任务） |
| B4 | cluster/coordinator_lifecycle.py:369、cluster/coordinator_leader.py:128（根因在 core/engine.py:453-456 的两跳任务） | `_drain_inflight_tasks` 和 leader 协调关闭的"本 worker 空闲"判断看的是 `engine._background_tasks`，但真正的爬取任务在 `task_manager.current_task` 里，包装任务在拿到信号量后马上结束。优雅关闭时不会等待在途爬取（30s drain 实际是空操作），worker 注销后 failover 才回收；leader 可能在自己还有在途请求时判断为空闲 | 读代码确认；未复现 |
| B5 | core/engine.py:568 | close_spider 只有在 `reason != 'finished'` 时才等待在途任务。分布式里 leader 协调关闭（coordinator_leader.py:45-65）和 control shutdown（coordinator_messaging.py:43、engine_distributed.py:110）都是设置 `running=False`，然后以 `finished` 进入 close_spider，此时可能仍有爬取任务在运行，pipelines（597）和下载器（605-622）会在它们下面被关掉，Item 丢失或报错；同时还会清掉检查点（585） | 疑似（读代码）；未复现 |
| B6 | core/engine_generation.py:278 → processor → task_scheduler.py:389-397 | 回调子请求在爬取任务里 `await put`，队列满时阻塞最多 `ENQUEUE_DROP_TIMEOUT`（50s）并占着信号量；主循环在 `dispatch_requests` 等在途名额时不再出队，可能形成"所有槽都在等队列空间、队列等消费者"的活锁，最终以丢请求结束（`scheduler/enqueue_dropped_count`）。`has_pending_enqueues` 只能防止提前退出，不能解除活锁 | 疑似（读代码推理）；未复现，需要很小的 SCHEDULER_MAX_QUEUE_SIZE |
| B7 | core/engine.py:374-376 | 文档承诺的 `Spider.spider_opened()` 钩子（spider/spider.py:127、401）没有任何调用点；`spider_closed()` 却会被调用 | 读代码 + grep 确认 |
| B8 | core/engine.py:592 | `await self.spider.spider_closed()`：用户覆盖为同步方法时，方法会执行，但 await None 抛 TypeError，被记录为"spider_closed hook failed" | 读代码确认 |
| B9 | crawlo/event.py:346-368 | `Subscriber(max_concurrency=N)` 没有效果：被限流的是已经在运行的任务 | **已复现**（repro01.py C：max_concurrency=1，峰值 3） |
| B10 | crawlo/errors.py:57-84 | `ErrorClassifier`：所有 RESOURCE 类型都是 OSError 子类，会先命中 NETWORK，'resource' 分类不可达；`should_retry(PermissionError/FileNotFoundError)` 为 True | **已复现**（repro01.py D） |
| B11 | core/scheduling/task_manager.py:158-173、299-300 | DynamicSemaphore 会把实际并发调到 CONCURRENCY 之外（最多 3 倍、最少 1/3），用户设置不被遵守；调整任务没有保存引用 | **已复现**（repro01.py E：8→13、8→3）。属于设计缺陷，见 R4 |
| B12 | core/engine_generation.py:85-93 | start_requests 迭代抛出普通异常时，如果此刻组件都空闲（典型：第一个种子就出错），会把 `running=False`，爬取以 `finished` 结束并清除检查点，而不是报错 | 读代码确认；是否算 bug 需要维护者决定 |
| B13 | core/engine.py:642-654 与 crawler/_crawler.py:325 | close_spider 失败时用 `ensure_future` 发 SPIDER_CLOSED(reason='error')（任务无引用），随后 Crawler._cleanup 再发一次 SPIDER_CLOSED，订阅者会收到两次 | 读代码确认 |
| B14 | crawlo/event.py:270-281 | 订阅者返回 Exception 对象时进入 errors 但不进入 results，`NotifyResult.success_count` 偏少 | 读代码确认 |
