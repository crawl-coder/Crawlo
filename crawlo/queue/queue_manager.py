#!/usr/bin/python
# -*- coding: UTF-8 -*-
"""
统一的队列管理器

提供简洁、一致的队列接口，自动处理不同队列类型的差异。

重新设计的队列和背压系统：
- 支持多种队列类型：内存、Redis
- 内置背压控制机制
- 统一的接口设计
"""

import asyncio
import time
import traceback
from typing import Optional, TYPE_CHECKING, Dict, Callable, Any, List, Tuple

if TYPE_CHECKING:
    from crawlo.http.request import Request

from crawlo.utils.redact import redact_url
from crawlo.queue.backends.memory import SpiderPriorityQueue
from crawlo.queue.queue_types import QueueType
from crawlo.queue.config import QueueConfig
from crawlo.queue.priority_calculator import PriorityCalculator
from crawlo.utils.errors.error_handler import ErrorHandler
from crawlo.logging import get_logger
from crawlo.utils.misc import safe_get_config
from crawlo.queue.exceptions import QueueFullTimeout
from crawlo.queue.protocol import QueueSnapshot, Receipt, _BackendAdapter

try:
    # 使用完整版Redis队列
    from crawlo.queue.backends.redis_priority import RedisPriorityQueue
    from crawlo.queue.backends.redis_stream import RedisStreamQueue

    REDIS_AVAILABLE = True
except ImportError:
    RedisPriorityQueue: Any = None  # type: ignore[no-redef]
    RedisStreamQueue: Any = None  # type: ignore[no-redef]
    REDIS_AVAILABLE = False


from crawlo.queue.queue_status import QueueStatusMixin
from crawlo.utils import plugins as _plugins
from crawlo.queue.queue_backpressure import QueueBackpressureMixin


# ── 队列后端注册表（P3-2 统一扩展点）──
# 第三方可通过 register_queue_backend 注册自定义后端；
# _create_queue 优先查注册表，未命中再走内置分支。
# 即统一插件注册表的 queue_backend 分区（同一个 dict，BOOT-06）
_QUEUE_BUILDERS: Dict[QueueType, Callable] = _plugins.registry('queue_backend')


def register_queue_backend(queue_type, builder) -> None:
    """注册自定义队列后端构建器。

    Args:
        queue_type: QueueType 枚举值或字符串名称（如 'my_queue'）
        builder: async callable(queue_manager) -> queue 实例
    """
    if isinstance(queue_type, str):
        try:
            queue_type = QueueType(queue_type)
        except ValueError:
            # 允许自定义字符串类型：扩展 QueueType 枚举或在配置层转换
            raise ValueError(
                f"未知队列类型: {queue_type!r}。内置: {[t.value for t in QueueType]}"
            )
    _plugins.register('queue_backend', queue_type, builder)


def unregister_queue_backend(queue_type) -> bool:
    """注销自定义队列后端。"""
    if isinstance(queue_type, str):
        try:
            queue_type = QueueType(queue_type)
        except ValueError:
            return False
    existed = queue_type in _QUEUE_BUILDERS
    if existed:
        del _QUEUE_BUILDERS[queue_type]
    return existed


# 不阻塞入队时每多少次抽查一次队列长度（只用于超限告警）
_NONBLOCK_SIZE_SAMPLE = 64


class QueueManager(QueueStatusMixin, QueueBackpressureMixin):
    """Unified queue manager"""

    def __init__(self, config: QueueConfig):
        self.config = config
        # 延迟初始化logger和error_handler避免循环依赖
        self._logger = None
        self._error_handler = None
        self._queue: Any = None
        # 后端适配器（QUE-02）：按 _queue 惰性构造，_queue 被替换（回退内存队列、测试注入）时自动重建
        self._adapter: Optional[_BackendAdapter] = None
        self._queue_semaphore: Optional[asyncio.Semaphore] = None
        self._queue_type: Optional[QueueType] = None
        self._health_status = "unknown"
        self._priority_calculator = PriorityCalculator()  # 优先级计算器
        # PriorityCalculator 默认关闭（QUE-03）：它把用户优先级再加一遍并按域名访问次数调整，
        # 导致"降低优先级"实为提高、同优先级不 FIFO（QUE-B4）。LEGACY_QUEUE_PRIORITY_CALCULATOR=True 恢复
        self.use_priority_calculator = bool(
            safe_get_config(
                self.config.settings, 'LEGACY_QUEUE_PRIORITY_CALCULATOR', False, bool
            )
        )
        # QUE-04：put 路径只保留一层容量控制（硬上限 + 种子水位）。True 时恢复旧的内存队列
        # Semaphore 与队列侧背压延迟（队列超过阈值时每次入队 sleep，[03 W5]）
        self.legacy_backpressure = bool(
            safe_get_config(
                self.config.settings, 'LEGACY_QUEUE_BACKPRESSURE', False, bool
            )
        )
        # 队列不满的条件变量，put 阻塞等待 / get 唤醒
        # 替代原 Scheduler 层的 _queue_not_full，统一由 QueueManager 管理
        self._queue_not_full = asyncio.Condition()
        # 正在阻塞等待入队的请求数（防死锁：idle 判定需检查此值）
        # 若 > 0 表示有 put 在 block 等待，Engine 不应提前退出
        self._pending_enqueue_count = 0
        # 非阻塞入队（block=False）未占用内存信号量的次数；出队时据此少释放，保持信号量平衡
        self._unacquired_puts = 0
        self._overflow_warned = False
        self._nonblock_puts = 0

        # 初始化新的背压策略系统
        from crawlo.queue.backpressure import (
            BackpressureController,
            QueueSizeStrategy,
            BackpressureStrategyConfig,
        )

        # 获取背压策略类型配置
        strategy_type = safe_get_config(
            self.config.settings, 'BACKPRESSURE_STRATEGY', 'queue_size'
        )

        # 创建策略配置
        bp_config = BackpressureStrategyConfig(
            threshold=config.backpressure_ratio,
            base_delay=config.backpressure_delay_base,
            max_delay=config.backpressure_delay_max,
        )

        # 根据配置创建对应策略
        strategy: Any = None
        if strategy_type == 'adaptive':
            from crawlo.queue.backpressure import AdaptiveStrategy

            strategy = AdaptiveStrategy(config=bp_config)
        elif strategy_type == 'composite':
            from crawlo.queue.backpressure import CompositeStrategy

            strategy = CompositeStrategy([QueueSizeStrategy(config=bp_config)])
        else:  # 默认使用queue_size策略
            strategy = QueueSizeStrategy(config=bp_config)

        # 创建背压控制器（可选集成智能计算器增强精度）
        intelligent_calc = None
        backpressure_enabled = safe_get_config(
            self.config.settings, 'BACKPRESSURE_ENABLED', True, bool
        )
        if backpressure_enabled and self._memory_monitor_enabled():
            try:
                # QUE-12：包级名已弃用，内部直接从子模块导入（不触发 DeprecationWarning）
                from crawlo.queue.backpressure.intelligent_calculator import (
                    IntelligentBackpressureCalculator,
                )

                intelligent_calc = IntelligentBackpressureCalculator(base_delay=0.5)
            except ImportError:
                pass

        self._backpressure_controller = BackpressureController(
            strategy=strategy,
            enabled=backpressure_enabled,
            intelligent_calculator=intelligent_calc,
        )

        self._backpressure_strategy_type = strategy_type

    @property
    def _backend(self) -> _BackendAdapter:
        """当前后端的适配器（能力在适配器构造时判断一次）；调用方须先确认队列已初始化"""
        queue = self._queue
        if queue is None:
            raise RuntimeError("队列未初始化")
        # getattr：兼容绕过 __init__ 构造的实例（子类 / 测试）
        adapter = getattr(self, '_adapter', None)
        if adapter is None or adapter.backend is not queue:
            adapter = self._adapter = _BackendAdapter(queue)
        return adapter

    @property
    def backend(self) -> Any:
        """底层队列后端对象（只读；需要后端专有能力时使用，如集群组件复用 Stream 连接）"""
        return self._queue

    @property
    def logger(self):
        if self._logger is None:
            self._logger = get_logger(self.__class__.__name__)
        return self._logger

    @property
    def error_handler(self):
        if self._error_handler is None:
            self._error_handler = ErrorHandler(self.__class__.__name__)
        return self._error_handler

    async def initialize(self) -> bool:
        """初始化队列"""
        try:
            from crawlo.http.request import set_serialization_compat

            set_serialization_compat(
                safe_get_config(
                    self.config.settings, 'QUEUE_SERIALIZATION_COMPAT', 'v2'
                )
            )
            queue_type = await self._determine_queue_type()
            self._queue = await self._create_queue(queue_type)
            self._queue_type = queue_type

            # Test queue health status
            health_check_result = await self._health_check()

            # Only output queue init log in debug mode to avoid noise
            self.logger.debug(
                f"Queue initialized successfully Type: {queue_type.value}"
            )
            # Output detailed config in debug mode
            self.logger.debug(f"Queue configuration: {self._get_queue_info()}")

            # B-08：打印 dedup filter + dedup pipeline 信息（排障 2 行就能确认三模式配置）
            self._log_dedup_config()

            # Backpressure initialization log is already output in _recreate_backpressure_controller()
            # Skip duplicate log here to avoid redundancy

            # 如果健康检查返回True，表示队列类型发生了切换，需要更新配置
            if health_check_result:
                return True

            return False  # 默认不需要更新配置

        except RuntimeError as e:
            # Distributed 模式下的 RuntimeError 必须重新抛出
            if self.config.run_mode == 'distributed':
                self.logger.error(f"Queue initialization failed: {e}")
                self._health_status = "error"
                raise  # 重新抛出异常
            # 其他模式记录错误但不抛出
            self.logger.error(f"Queue initialization failed: {e}")
            self.logger.debug(f"详细错误信息:\n{traceback.format_exc()}")
            self._health_status = "error"
            return False
        except Exception as e:
            # 记录详细的错误信息和堆栈跟踪
            self.logger.error(f"Queue initialization failed: {e}")
            self.logger.debug(f"详细错误信息:\n{traceback.format_exc()}")
            self._health_status = "error"
            return False

    async def put(
        self,
        request: "Request",
        priority: int = 0,
        *,
        timeout: Optional[float] = None,
        block: bool = True,
        wait: Optional[bool] = None,
    ) -> bool:
        """Unified enqueue interface

        队列满时阻塞等待，超时抛 ``QueueFullTimeout``。
        把"丢弃"从隐式 ``return False`` 变成显式异常，由调用方（Scheduler）按
        ``ENQUEUE_FULL_POLICY`` 决策。

        Args:
            request: 请求对象
            priority: 优先级
            timeout: 阻塞等待超时（秒）。``None`` = 无限等待；超时抛 ``QueueFullTimeout``。
            block: False 时不做容量等待与队列侧背压延迟，直接入队（新运行时的子请求，CORE-05）：
                队列允许超过上限，超过 2 倍时记录一次 WARNING
            wait: ``block`` 的别名（QUE-04，``put(..., wait=False)`` 供子请求使用）；给出时优先

        Returns:
            True 表示入队成功

        Raises:
            QueueFullTimeout: 队列满且等待超时
            RuntimeError: 队列未初始化
        """
        if not self._queue:
            raise RuntimeError("队列未初始化")
        if wait is not None:
            block = wait

        semaphore_acquired = False  # 跟踪信号量状态
        unacquired_counted = False  # 非阻塞入队未占信号量并已记账

        try:
            # 应用智能调度算法计算优先级
            # 分布式模式下跳过：Domain throttle 由 DistributedRateLimiter 处理，
            # PriorityCalculator 的负值修正会将所有请求路由到高优 Stream
            if (
                self._queue_type == QueueType.REDIS_STREAM
                or not self.use_priority_calculator
            ):
                final_priority = priority
            else:
                intelligent_priority = self._priority_calculator.calculate_priority(
                    request
                )
                final_priority = priority + intelligent_priority
                # 更新统计信息
                self._priority_calculator.update_stats(request)

            # 获取当前队列大小用于背压控制。不阻塞入队（回调产出的子请求）只用它做一次性的超限告警：
            # Redis Stream 每 _NONBLOCK_SIZE_SAMPLE 次抽查一次、告警后不再查询，避免每个子请求一次
            # 长度查询（Stream 为 2 条 XLEN + XPENDING，PERF-04）；其他队列（内存 / ZSET 的长度查询很便宜）
            # 保持每次查询，入队时序不变
            if not self._queue:
                current_queue_size = 0
            elif block or self._queue_type != QueueType.REDIS_STREAM:
                current_queue_size = await self.size()
            else:
                self._nonblock_puts += 1
                if self._overflow_warned or self._nonblock_puts % _NONBLOCK_SIZE_SAMPLE:
                    current_queue_size = 0
                else:
                    current_queue_size = await self.size()

            # 获取配置的最大队列大小
            max_size = self.config.max_queue_size if hasattr(self, 'config') else 1000

            if not block:
                if current_queue_size >= 2 * max_size and not self._overflow_warned:
                    self._overflow_warned = True
                    self.logger.warning(
                        f"队列长度 {current_queue_size} 已超过上限 {max_size} 的 2 倍"
                        "（回调产出的子请求不受上限阻塞）。内存占用持续增长时请改用 Redis 队列"
                        "或调小 SEED_QUEUE_WATERMARK"
                    )
            # ===== 硬限制改为阻塞等待（替代原 return False）=====
            # 队列满时用 Condition 等待消费者腾出空间，超时抛 QueueFullTimeout
            elif current_queue_size >= max_size:
                self.logger.debug(
                    f"Queue full ({current_queue_size}/{max_size}), "
                    f"blocking enqueue (timeout={timeout}): {request.url}"
                )
                await self.wait_for_capacity(timeout, current_size=current_queue_size)
                # 重新获取队列大小（腾出空间后）
                current_queue_size = await self.size()

            # ===== 软限制：队列超过阈值时延迟入队（仅 LEGACY_QUEUE_BACKPRESSURE=True）=====
            # QUE-04：默认不再延迟——容量只由上面的硬上限与种子水位控制，
            # 两层叠加此前让入队在远未满时就被逐个 sleep 拖慢
            if (
                block
                and self.legacy_backpressure
                and hasattr(self, '_backpressure_controller')
                and self._backpressure_controller.enabled
            ):
                # 使用新的背压策略系统检查是否需要应用背压
                if await self._backpressure_controller.should_apply(self):
                    # 计算背压延迟
                    delay = await self._backpressure_controller.calculate_delay(self)

                    if delay > 0:
                        # 记录背压激活日志（仅在状态变更时）
                        if not self._backpressure_controller.active:
                            metrics = await self._backpressure_controller.get_metrics(
                                self
                            )
                            self.logger.info(
                                f"Backpressure activated: queue={metrics.queue_size}/{metrics.max_queue_size} "
                                f"(utilization: {metrics.utilization:.0%}, delay: {delay:.2f}s, "
                                f"level: {metrics.level.value})"
                            )

                        # 应用背压延迟
                        self.logger.debug(
                            f"Backpressure delay: {delay:.2f}s "
                            f"(queue={current_queue_size}/{max_size})"
                        )
                        await asyncio.sleep(delay)

                        # 喂入实际延迟供自适应策略学习
                        if hasattr(
                            self._backpressure_controller.strategy, 'record_delay'
                        ):
                            self._backpressure_controller.strategy.record_delay(delay)

            # 背压控制（仅对内存队列）
            if self._queue_semaphore:
                if block or not self._queue_semaphore.locked():
                    # 对于大量请求，使用阻塞式等待而不是跳过
                    # 这样可以确保不会丢失任何请求
                    await self._queue_semaphore.acquire()
                    semaphore_acquired = True
                else:
                    # 非阻塞入队且信号量已满：不占信号量，记账以便出队时对应地少释放一次
                    self._unacquired_puts += 1
                    unacquired_counted = True

            # 统一的入队操作（QUE-02：经适配器调用，后端返回 None 视为成功）
            success = await self._backend.put(request, final_priority)

            # 修复信号量泄漏：如果 put 返回 False（请求未真正入队），
            # 必须释放已 acquire 的信号量，否则会造成永久泄漏
            # （get 时不会 release，因为队列里没有对应元素）
            if not success and unacquired_counted:
                self._unacquired_puts -= 1
            if not success and semaphore_acquired and self._queue_semaphore:
                try:
                    self._queue_semaphore.release()
                except ValueError:
                    pass

            return success

        except QueueFullTimeout:
            # 队列满超时：不在此处理，向上抛给 Scheduler 按 policy 决策
            raise
        except Exception as e:
            if unacquired_counted:
                self._unacquired_puts -= 1
            self.logger.error(f"Failed to enqueue request: {e}")
            # 只在已获取信号量时才释放
            if semaphore_acquired and self._queue_semaphore:
                try:
                    self._queue_semaphore.release()
                except ValueError:
                    pass
            return False

    def _supports_put_many(self) -> bool:
        """后端能否一次 pipeline 入队多个请求（PERF-02，Redis Stream / ZSET）。

        需要与 ``put(..., wait=False)`` 等价的路径：不经旧的队列侧背压与内存信号量，
        优先级不经 PriorityCalculator 改写。
        """
        queue = self._queue
        if queue is None or not callable(getattr(queue, '_put_many', None)):
            return False
        if getattr(self, 'legacy_backpressure', False) or getattr(
            self, '_queue_semaphore', None
        ):
            return False
        return (
            self._queue_type == QueueType.REDIS_STREAM
            or not self.use_priority_calculator
        )

    async def _put_many(self, items: List[Tuple["Request", int]]) -> List[bool]:
        """``put(request, priority, wait=False)`` 的批量版本（调用方已做容量判断），返回逐条是否成功"""
        if not self._queue:
            raise RuntimeError("队列未初始化")
        try:
            results = list(await self._queue._put_many(items))
        except Exception as e:
            self.logger.error(f"Failed to enqueue {len(items)} requests: {e}")
            return [False] * len(items)
        if len(results) != len(items):  # 防御：后端返回长度不符时按失败处理
            return [False] * len(items)
        return [bool(r) for r in results]

    async def wait_for_capacity(
        self, timeout: Optional[float] = None, *, current_size: Optional[int] = None
    ) -> None:
        """等到队列低于硬上限（``max_queue_size``）；超时抛 ``QueueFullTimeout``。

        QUE-04：容量判断由 Scheduler 负责——它先调用本方法按 ``ENQUEUE_FULL_POLICY`` 等待 /
        丢弃，再以 ``put(..., wait=False)`` 入队。等待期间计入 ``pending_enqueue_count``，
        防止引擎误判空闲提前退出。

        Args:
            timeout: 最长等待秒数；None 表示无限等待
            current_size: 调用方已取得的队列长度（省一次查询）
        """
        max_size = self.config.max_queue_size
        size = current_size if current_size is not None else await self.size()
        if size < max_size:
            return
        self._pending_enqueue_count += 1
        try:
            waited = await self._wait_for_space(max_size, timeout)
        finally:
            self._pending_enqueue_count -= 1
        if not waited:
            raise QueueFullTimeout(
                queue_name=self.config.queue_name,
                waited_seconds=timeout if timeout is not None else 0.0,
                queue_size=await self.size(),
                max_size=max_size,
            )

    async def _wait_for_space(self, max_size: int, timeout: Optional[float]) -> bool:
        """等待队列腾出空间。

        队列满时阻塞等待，由 ``get`` 成功取出后通过
        ``_notify_space_available`` 唤醒。

        Args:
            max_size: 队列最大容量
            timeout: 等待超时（秒）。``None`` = 无限等待。

        Returns:
            True 表示队列已有空位；False 表示超时。
        """
        start = time.monotonic()
        async with self._queue_not_full:
            while await self.size() >= max_size:
                if timeout is None:
                    await self._queue_not_full.wait()
                else:
                    elapsed = time.monotonic() - start
                    remaining = timeout - elapsed
                    if remaining <= 0:
                        return False
                    try:
                        await asyncio.wait_for(
                            self._queue_not_full.wait(), timeout=remaining
                        )
                    except asyncio.TimeoutError:
                        # 超时后继续循环检查，可能刚好有空位
                        pass
            return True

    async def _notify_space_available(self) -> None:
        """通知所有等待入队的协程：队列有空间了。

        在 ``get`` / ``get_blocking`` 成功取出元素后调用，唤醒阻塞的 ``put``。
        """
        async with self._queue_not_full:
            self._queue_not_full.notify_all()

    async def get(self, *, saturated=None) -> Optional["Request"]:
        """Unified dequeue interface

        队列为空时最多等待 10ms（现有引擎依赖这一等待作为空闲时的节奏）。

        Args:
            saturated: 可选的域名集合（QUE-16）：后端支持按域名感知出队时跳过这些域名的请求，
                队列非空但全部属于这些域名时返回 None；后端不支持时忽略
        """
        return await self._dequeue(saturated, nonblocking=False)

    async def try_get(self, *, saturated=None) -> Optional["Request"]:
        """不等待的出队（QUE-10）：队列为空时立即返回 None。

        新运行时使用：派发循环在队列为空时自己等待唤醒事件（入队、请求结束等），出队本身
        不应再等待。此前每次以 timeout=0.01 出队：内存队列空等 10ms、ZSET 每 1ms 一次
        ZPOPMIN、Stream 以 BLOCK 10ms 读取。后端未实现 ``try_get`` 时退回 ``get(timeout=0.01)``。
        """
        return await self._dequeue(saturated, nonblocking=True)

    def pending_requests(self) -> Optional[List["Request"]]:
        """不出队地导出队列中的全部请求（按出队顺序，CKPT-02，检查点使用）。

        后端不支持 ``snapshot()`` 时返回 None（调用方自行处理；Redis 队列的数据本就持久化在 Redis 中）。
        """
        if not self._queue or not self._backend.has_snapshot:
            return None
        requests = []
        for _priority, item in self._queue.snapshot():
            request = self._as_request(item)
            if request is not None:
                requests.append(request)
        return requests

    async def _dequeue(
        self, saturated, *, nonblocking: bool, timeout: float = 0.01
    ) -> Optional["Request"]:
        if not self._queue:
            raise RuntimeError("队列未初始化")

        try:
            if nonblocking:
                result = await self._backend.try_get(saturated)
            else:
                result = await self._backend.get(timeout, saturated)

            # 修复信号量泄漏：只要从队列取出元素（无论后续校验是否通过），
            # 都必须释放信号量。原实现只在 result 真值时 release，
            # 导致反序列化异常返回 None 时信号量永不释放。
            # 使用 try/finally 确保对称释放。
            if self._queue_semaphore and result is not None:
                try:
                    if self._unacquired_puts:
                        self._unacquired_puts -= 1  # 对应一次未占信号量的非阻塞入队
                    else:
                        self._queue_semaphore.release()
                except ValueError:
                    # 信号量可能已被其他路径释放，忽略下溢
                    pass

            # 成功取出元素后通知等待入队的 put（队列腾出了空间）
            if result is not None:
                await self._notify_space_available()

            # 后端返回 Request；callback 恢复在 Scheduler 中处理
            return self._as_request(result)
        except Exception as e:
            self.logger.error(f"Failed to dequeue request: {e}")
            return None

    def _as_request(self, result: Any) -> Optional["Request"]:
        """校验出队结果：返回 Request；无效对象记录告警并丢弃"""
        if not result:
            return None
        if isinstance(result, tuple) and len(result) == 2:
            result = result[1]  # 兼容直接以 (priority, request) 元组入队的旧调用方
        if hasattr(result, 'url'):
            return result
        self.logger.warning(
            f"Dequeued non-Request object from {self._queue_type} queue, discarding"
        )
        return None

    async def get_blocking(self, timeout: float = 30.0) -> Optional["Request"]:
        """阻塞式获取（后端支持阻塞出队时使用，否则 fallback 到普通 get）"""
        if not self._queue:
            raise RuntimeError("队列未初始化")

        backend = self._backend
        if backend.has_blocking_get:
            result = await backend.get_blocking(timeout)
            if result and hasattr(result, 'url'):
                # 成功取出后通知等待入队的 put
                await self._notify_space_available()
                return result
            return None

        # 无原生阻塞出队的后端（内存/磁盘）：按 timeout 等待（QUE-B33；_dequeue 内部已处理 notify）
        return await self._dequeue(None, nonblocking=False, timeout=timeout)

    async def size(self) -> int:
        """Get queue size"""
        if not self._queue:
            return 0

        try:
            # 长度来源由适配器按能力决定：Stream 用 backlog（未被取走的消息数，QUE-B32）、
            # 内存队列用 qsize、ZSET 用 size()（ZCARD，QUE-B1）
            return await self._backend.size()
        except Exception as e:
            self.logger.warning(f"Failed to get queue size: {e}")
            return 0

    @property
    def max_size(self) -> int:
        """返回最大队列大小（IQueue接口）"""
        return self.config.max_queue_size

    @property
    def pending_enqueue_count(self) -> int:
        """正在阻塞等待入队的请求数。

        Engine 的 idle 判定需检查此值：若 > 0 表示有 put 在 block 等待，
        Engine 不应提前退出（否则消费者停了 → 入队永远等不到消费 → 死锁）。
        """
        return self._pending_enqueue_count

    async def async_empty(self) -> bool:
        """Check if queue is empty (asynchronous version, more accurate)

        对于 Redis Stream：消费后消息不会被删除（由 maxlen 控制淘汰），
        因此必须使用后端的 empty() 方法，而不是 size()==0（xinfo_stream.length 返回历史总数）。
        """
        try:
            if not self._queue:
                return True
            # 优先使用后端自带 empty()（Stream 需按未取走 / 未确认判断，不能看历史总长）
            try:
                result = await self._backend.empty()
                if result is not None:
                    return result
            except Exception as e:
                self.logger.debug("Suppressed exception: %s", e)
            return await self.size() == 0
        except Exception as e:
            self.logger.error(f"检查队列是否为空时出错: {e}")
            return True

    async def _backend_unreachable(self) -> bool:
        """Redis 队列后端当前不可达（PING 失败）时返回 True（STAB-01）。

        调度器据此区分入队失败是 Redis 暂时不可用（等待恢复后重试）还是其他原因（不重试）。
        非 Redis 队列总是返回 False。
        """
        if self._queue_type not in (QueueType.REDIS, QueueType.REDIS_STREAM):
            return False
        client = getattr(self._queue, '_redis', None)
        if client is None:
            return True
        try:
            await client.ping()
            return False
        except Exception:
            return True

    async def close(self) -> None:
        """Close queue"""
        if self._queue and hasattr(self._queue, 'close'):
            try:
                await self._backend.close()
                # Change INFO level log to DEBUG level to avoid redundant output
                self.logger.debug("Queue closed")
            except Exception as e:
                self.logger.warning(f"Error closing queue: {e}")

    # ------------------------------------------------------------------
    # 回执 / 回收 / 观测（QUE-02）：后端不支持的能力为安全的空操作
    # ------------------------------------------------------------------

    async def get_with_receipt(self, timeout: float = 30.0) -> Optional[tuple]:
        """带回执出队：返回 ``(request, receipt)`` 或 None。

        支持确认语义的后端（Redis Stream）返回消息回执，处理完后调用 :meth:`ack` / :meth:`nack`；
        其余后端 receipt 为 None（出队即视为完成）。
        """
        if not self._queue:
            raise RuntimeError("队列未初始化")
        result = await self._backend.get_with_receipt(timeout)
        if not result:
            return None
        request, receipt = result
        if request is not None:
            await self._notify_space_available()
        return request, receipt

    async def ack(self, receipt: Receipt) -> None:
        """确认处理完成（receipt 为 None 或后端无确认语义时为空操作）"""
        if self._queue:
            await self._backend.ack(receipt)

    async def nack(
        self, receipt: Receipt, error: Optional[str] = None, result: Any = None
    ) -> None:
        """报告处理失败；``result`` 为 ``TaskResult``，由后端决定重试 / 死信 / 丢弃"""
        if self._queue:
            await self._backend.nack(receipt, error, result)

    async def recover_stale(self, min_idle_sec: int, count: int = 100) -> int:
        """回收空闲超过 ``min_idle_sec`` 秒的未确认消息并重新入队，返回回收数（不支持时 0）"""
        if not self._queue:
            return 0
        return await self._backend.recover_stale(min_idle_sec, count)

    async def pending_count(self) -> int:
        """已取走但未确认的消息数（不支持时 0）"""
        if not self._queue:
            return 0
        return await self._backend.pending_count()

    def size_nowait(self) -> Optional[int]:
        """同步读取队列长度；只有内存队列支持，其余后端返回 None"""
        if not self._queue:
            return 0
        try:
            return self._backend.size_nowait()
        except Exception:
            return None

    async def snapshot(self) -> QueueSnapshot:
        """一次读取队列状态（长度、容量、未确认数、等待入队数、背压是否激活）"""
        controller = getattr(self, '_backpressure_controller', None)
        return QueueSnapshot(
            queue_type=getattr(self._queue_type, 'value', str(self._queue_type)),
            size=await self.size(),
            max_size=self.max_size,
            pending=await self.pending_count(),
            pending_enqueue=self._pending_enqueue_count,
            backpressure_active=bool(controller and controller.active),
        )

    # ------------------------------------------------------------------
    # 配置排障辅助：Dedup / Filter 信息打印（P3-B-08）
    # ------------------------------------------------------------------

    def _log_dedup_config(self) -> None:
        """
        打印当前生效的去重配置。
        让排障时一眼确认三模式配置（例如 Auto 模式是否真的切到了 AioRedisFilter）。
        """
        try:
            settings = self.config.settings or {}
            filter_cls = (
                settings.get('FILTER_CLASS')
                if isinstance(settings, dict)
                else getattr(settings, 'FILTER_CLASS', None)
            )
            dedup_pipe = (
                settings.get('DEFAULT_DEDUP_PIPELINE')
                if isinstance(settings, dict)
                else getattr(settings, 'DEFAULT_DEDUP_PIPELINE', None)
            )
            # 兜底也从 safe_get_config 里读（部分旧路径 settings 是 dict-like 对象需 dict 访问）
            if not filter_cls:
                filter_cls = safe_get_config(self.config.settings, 'FILTER_CLASS')
            if not dedup_pipe:
                dedup_pipe = safe_get_config(
                    self.config.settings, 'DEFAULT_DEDUP_PIPELINE'
                )

            # 判断是否跨运行持久化
            persistence_tag = "OFF (memory-only)"
            if filter_cls and (
                'Redis' in str(filter_cls) or 'redis' in str(filter_cls).lower()
            ):
                persistence_tag = "ON (Redis-backed, cross-run dedup)"
            self.logger.info(
                f"Dedup filter:  {filter_cls or '<not configured>'}   (persistence={persistence_tag})"
            )

            pipe_persistence = "OFF (memory-only)"
            if dedup_pipe and (
                'Redis' in str(dedup_pipe) or 'redis' in str(dedup_pipe).lower()
            ):
                pipe_persistence = "ON (Redis-backed)"
            self.logger.info(
                f"Dedup pipeline: {dedup_pipe or '<not configured>'}   (persistence={pipe_persistence})"
            )
        except Exception as e:
            # 日志辅助函数必须不影响主流程
            self.logger.debug(f"Log dedup config skipped: {e}")

    async def _test_redis_connection(self) -> bool:
        """测试 Redis 连接是否可用（纯 ping，不创建任何队列/stream/key）"""
        try:
            import redis.asyncio as aioredis

            r = aioredis.from_url(self.config.redis_url, socket_connect_timeout=3)
            await r.ping()
            await r.aclose()
            return True
        except Exception:
            return False

    def _memory_monitor_enabled(self) -> bool:
        """内存监控扩展是否启用（SET-09：由 EXTENSIONS 决定，不再读 MEMORY_MONITOR_ENABLED）"""
        settings = self.config.settings
        if not settings or not hasattr(settings, 'get'):
            return False
        from crawlo.settings.setting_manager import enabled_extensions

        try:
            paths = enabled_extensions(settings)
        except Exception:
            return False
        return any(p.rsplit('.', 1)[-1] == 'MemoryMonitorExtension' for p in paths)

    async def _determine_queue_type(self) -> QueueType:
        """Determine queue type"""
        if self.config.queue_type == QueueType.AUTO:
            # 自动选择：Redis 可用时使用 Redis ZSET 队列（与 master 分支行为一致）
            # ZSET 语义：消费完消息立即从集合移除 → empty 即空队列 → 完美匹配 auto 单机退出判断
            # Redis Stream 仅用于 distributed 模式（需要 Consumer Group / Pending / Claim 多 Worker 机制）
            if REDIS_AVAILABLE and self.config.redis_url:
                if await self._test_redis_connection():
                    self.logger.info(
                        "Queue type: redis (auto-detected, Redis available, ZSET queue)"
                    )
                    self._apply_redis_backpressure_config()
                    return QueueType.REDIS
                else:
                    self.logger.info(
                        "Queue type: memory (auto-detected, Redis unavailable)"
                    )
                    self._apply_memory_backpressure_config()
                    return QueueType.MEMORY
            else:
                self.logger.info(
                    "Queue type: memory (auto-detected, Redis not configured)"
                )
                self._apply_memory_backpressure_config()
                return QueueType.MEMORY

        elif self.config.queue_type == QueueType.REDIS:
            if self.config.run_mode == 'distributed':
                # distributed 模式：用户显式 QUEUE_TYPE=redis，但 distributed 语义必须用 Stream
                # （因为 ZSET 无法做 pending 消息回收和多消费者分配）
                self.logger.info(
                    "Distributed mode: upgrading QUEUE_TYPE=redis → redis_stream "
                    "(Stream is required for multi-worker coordination & pending claim)"
                )
                if not REDIS_AVAILABLE:
                    error_msg = (
                        "Distributed 模式要求 Redis 可用，但 Redis 客户端库未安装。\n"
                        "请安装 Redis 支持: pip install redis"
                    )
                    self.logger.error(error_msg)
                    raise RuntimeError(error_msg)
                if not self.config.redis_url:
                    error_msg = (
                        "Distributed 模式要求配置 Redis 连接信息。\n"
                        "请在 settings.py 中配置 REDIS_HOST、REDIS_PORT 等参数"
                    )
                    self.logger.error(error_msg)
                    raise RuntimeError(error_msg)
                if not await self._test_redis_connection():
                    error_msg = (
                        f"Distributed 模式要求 Redis 可用，但无法连接到 Redis 服务器。\n"
                        f"Redis URL: {redact_url(self.config.redis_url)}\n"
                        f"请检查：\n"
                        f"  1. Redis 服务是否正在运行\n"
                        f"  2. Redis 连接配置是否正确\n"
                        f"  3. 网络连接是否正常"
                    )
                    self.logger.error(error_msg)
                    raise RuntimeError(error_msg)
                self.logger.debug("Distributed mode: Redis connection verified")
                return QueueType.REDIS_STREAM
            else:
                if REDIS_AVAILABLE and self.config.redis_url:
                    if await self._test_redis_connection():
                        self.logger.debug(
                            "Redis mode: Redis available, using ZSET queue"
                        )
                        return QueueType.REDIS
                    else:
                        self.logger.warning(
                            "Redis mode: Redis unavailable, falling back to memory queue"
                        )
                        return QueueType.MEMORY
                else:
                    self.logger.warning(
                        "Redis mode: Redis not configured, falling back to memory queue"
                    )
                    return QueueType.MEMORY

        elif self.config.queue_type == QueueType.REDIS_STREAM:
            # 修复：移除调试残留 `or True` 恒真分支
            # REDIS_STREAM 模式对所有 run_mode 都要求 Redis 可用
            if not REDIS_AVAILABLE:
                error_msg = (
                    "REDIS_STREAM 模式要求 Redis 客户端库已安装。\n"
                    "请安装: pip install redis"
                )
                self.logger.error(error_msg)
                raise RuntimeError(error_msg)
            if not self.config.redis_url:
                error_msg = (
                    "REDIS_STREAM 模式要求配置 Redis 连接信息。\n"
                    "请在 settings.py 中配置 REDIS_HOST、REDIS_PORT 等参数"
                )
                self.logger.error(error_msg)
                raise RuntimeError(error_msg)
            if not await self._test_redis_connection():
                error_msg = (
                    f"REDIS_STREAM 模式无法连接到 Redis 服务器。\n"
                    f"Redis URL: {redact_url(self.config.redis_url)}"
                )
                self.logger.error(error_msg)
                raise RuntimeError(error_msg)
            self.logger.debug("REDIS_STREAM mode: Redis connection verified")
            return QueueType.REDIS_STREAM

        elif self.config.queue_type == QueueType.MEMORY:
            return QueueType.MEMORY

        else:
            raise ValueError(f"不支持的队列类型: {self.config.queue_type}")

    async def _create_queue(self, queue_type: QueueType):
        """Create queue instance"""
        queue: Any = None
        builder = _QUEUE_BUILDERS.get(queue_type)
        if builder is not None:
            return await builder(self)

        if queue_type == QueueType.REDIS_STREAM:
            # RedisStreamQueue
            if not REDIS_AVAILABLE:
                raise RuntimeError("REDIS_STREAM队列不可用：未能导入RedisStreamQueue")

            project_name = "default"
            spider_name = None

            if hasattr(self.config, 'settings') and self.config.settings:
                try:
                    from crawlo.utils.redis import RedisKeyManager

                    key_manager = RedisKeyManager.from_settings(self.config.settings)
                    project_name = key_manager.project_name
                    spider_name = key_manager.spider_name
                except Exception as e:
                    self.logger.warning(f"无法从配置中解析项目名称和爬虫名称: {e}")
                    project_name = "default"
                    spider_name = None

            if (
                not spider_name
                and hasattr(self.config, 'settings')
                and self.config.settings
            ):
                try:
                    spider_name = self.config.settings.get('SPIDER_NAME', None)
                except Exception as e:
                    self.logger.debug("Suppressed exception: %s", e)

            # 读取 Stream 配置
            stream_max_length = safe_get_config(
                self.config.settings if hasattr(self.config, 'settings') else None,
                'STREAM_MAX_LENGTH',
                100000,
            )
            stream_delivery_count_limit = safe_get_config(
                self.config.settings if hasattr(self.config, 'settings') else None,
                'STREAM_DELIVERY_COUNT_LIMIT',
                5,
            )
            stream_block_timeout = safe_get_config(
                self.config.settings if hasattr(self.config, 'settings') else None,
                'STREAM_BLOCK_TIMEOUT',
                5000,
            )

            queue = RedisStreamQueue(
                redis_url=self.config.redis_url,
                project_name=project_name,
                spider_name=spider_name,
                max_length=stream_max_length,
                # 只作为 RedisStreamQueue.claim_pending() 未传 min_idle_ms 时的默认值（框架路径不调用）；
                # 保持原默认 90000ms（对应配置项已标为无效）
                consumer_idle_timeout=90000,
                delivery_count_limit=stream_delivery_count_limit,
                block_timeout=stream_block_timeout,
                serialization_format=safe_get_config(
                    self.config.settings if hasattr(self.config, 'settings') else None,
                    'STREAM_SERIALIZATION_FORMAT',
                    'json',
                ),
                stream_compact=safe_get_config(
                    self.config.settings if hasattr(self.config, 'settings') else None,
                    'STREAM_COMPACT',
                    True,
                    bool,
                ),
                priority_enabled=safe_get_config(
                    self.config.settings if hasattr(self.config, 'settings') else None,
                    'STREAM_PRIORITY_ENABLED',
                    True,
                    bool,
                ),
                sentinel_urls=safe_get_config(
                    self.config.settings if hasattr(self.config, 'settings') else None,
                    'REDIS_SENTINEL_URLS',
                    [],
                ),
                sentinel_service=safe_get_config(
                    self.config.settings if hasattr(self.config, 'settings') else None,
                    'REDIS_SENTINEL_SERVICE',
                    'mymaster',
                ),
                cluster_enabled=safe_get_config(
                    self.config.settings if hasattr(self.config, 'settings') else None,
                    'REDIS_CLUSTER_ENABLED',
                    False,
                    bool,
                ),
                cluster_nodes=safe_get_config(
                    self.config.settings if hasattr(self.config, 'settings') else None,
                    'REDIS_CLUSTER_NODES',
                    [],
                ),
            )
            # QUE-05：进入高优流的用户优先级下限（修 [03 B10]）
            queue.high_priority_threshold = safe_get_config(
                self.config.settings if hasattr(self.config, 'settings') else None,
                'STREAM_HIGH_PRIORITY_THRESHOLD',
                100,
                int,
            )
            # QUE-06：默认不按 STREAM_MAX_LENGTH 裁剪未 ACK 的任务（裁剪即丢任务，[03 B20]）
            queue.trim_unacked = safe_get_config(
                self.config.settings if hasattr(self.config, 'settings') else None,
                'LEGACY_STREAM_TRIM_UNACKED',
                False,
                bool,
            )
            # Stream queue 需要立即 connect 以创建 Consumer Group
            await queue.connect()
            return queue

        elif queue_type == QueueType.REDIS:
            # RedisPriorityQueue 已在文件顶部导入
            if not REDIS_AVAILABLE:
                raise RuntimeError("Redis队列不可用：未能导入RedisPriorityQueue")

            # 统一使用RedisKeyManager.from_settings来解析项目名称和爬虫名称
            project_name = "default"
            spider_name = None

            if hasattr(self.config, 'settings') and self.config.settings:
                try:
                    from crawlo.utils.redis import RedisKeyManager

                    key_manager = RedisKeyManager.from_settings(self.config.settings)
                    project_name = key_manager.project_name
                    spider_name = key_manager.spider_name
                except Exception as e:
                    self.logger.warning(f"无法从配置中解析项目名称和爬虫名称: {e}")
                    # 回退到默认值
                    project_name = "default"
                    spider_name = None

            # 如果没有从extra_config获取到，尝试从settings中获取
            if (
                not spider_name
                and hasattr(self.config, 'settings')
                and self.config.settings
            ):
                try:
                    spider_name = self.config.settings.get('SPIDER_NAME', None)
                except Exception as e:
                    self.logger.debug("Suppressed exception: %s", e)

            queue = RedisPriorityQueue(
                redis_url=self.config.redis_url,
                queue_name=None,  # 不再使用config.queue_name，让RedisPriorityQueue自动生成
                max_retries=self.config.max_retries,
                timeout=self.config.timeout,
                project_name=project_name,  # 使用解析后的project_name参数
                spider_name=spider_name,  # 使用解析后的spider_name参数
                serialization_format=self.config.serialization_format,  # 传递序列化格式
            )
            # QUE-07：True 时新写入仍用旧 member（hash(url)），[03 B3]
            queue.legacy_member_hash = safe_get_config(
                self.config.settings if hasattr(self.config, 'settings') else None,
                'LEGACY_REDIS_PRIORITY_MEMBER_HASH',
                False,
                bool,
            )
            # 不需要立即连接，使用 lazy connect
            return queue

        elif queue_type == QueueType.MEMORY:
            queue = SpiderPriorityQueue()
            # 为内存队列设置背压控制
            if self.legacy_backpressure:
                self._queue_semaphore = asyncio.Semaphore(self.config.max_queue_size)
            # 注入统一背压控制器，避免 Mixin 内部重复计算
            if (
                hasattr(queue, '_bp_delegate')
                and self._backpressure_controller is not None
            ):
                queue._bp_delegate = self._backpressure_controller
            return queue

        else:
            raise ValueError(f"不支持的队列类型: {queue_type}")

    async def _health_check(self) -> bool:
        """Health check"""
        try:
            if self._queue_type == QueueType.REDIS and self._queue:
                # 测试 Redis 连接（后端提供 connect() 时）
                connect = getattr(self._queue, 'connect', None)
                if connect is not None:
                    await connect()
                self._health_status = "healthy"
            else:
                # 内存队列总是健康的
                self._health_status = "healthy"
                return False  # 内存队列不需要更新配置
        except Exception as e:
            self.logger.warning(f"Queue health check failed: {e}")
            self._health_status = "unhealthy"

            # Distributed 模式下 Redis 健康检查失败应该报错
            if self.config.run_mode == 'distributed':
                error_msg = (
                    f"Distributed 模式下 Redis 健康检查失败。\n"
                    f"错误信息: {e}\n"
                    f"Redis URL: {redact_url(self.config.redis_url)}\n"
                    f"分布式模式不允许降级到内存队列，请修复 Redis 连接问题。"
                )
                self.logger.error(error_msg)
                raise RuntimeError(error_msg) from e

            # 非 Distributed 模式：如果是 Redis（REDIS 或 REDIS_STREAM）队列且健康检查失败，
            # 尝试切换到内存队列；AUTO 模式允许回退
            if (
                self._queue_type in (QueueType.REDIS, QueueType.REDIS_STREAM)
                and self.config.queue_type == QueueType.AUTO
            ):
                self.logger.info(
                    "Redis queue unavailable, attempting to switch to memory queue..."
                )
                try:
                    if self._queue:
                        await self._queue.close()
                except Exception as e:
                    self.logger.debug("Suppressed exception: %s", e)
                self._queue = None
                # 重新创建内存队列
                self._queue = await self._create_queue(QueueType.MEMORY)
                self._queue_type = QueueType.MEMORY
                # 重要：更新背压配置为Memory配置
                self._apply_memory_backpressure_config()
                if self.legacy_backpressure:
                    self._queue_semaphore = asyncio.Semaphore(
                        self.config.max_queue_size
                    )
                self._health_status = "healthy"
                self.logger.info(
                    "Switched to memory queue with memory backpressure config"
                )
                # 返回一个信号，表示需要更新过滤器和去重管道配置
                return True
        return False
