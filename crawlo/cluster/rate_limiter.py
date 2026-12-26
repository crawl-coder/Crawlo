#!/usr/bin/python
# -*- coding: UTF-8 -*-
"""
分布式限流器

基于 Redis Lua 脚本的令牌桶算法，跨节点控制域名级请求速率。
所有 Worker 共享同一域名配额，解决多节点速率叠加问题。

Key 设计：
    crawlo:{project}:{spider}:rate:{domain}     HASH  tokens（当前令牌数）、ts（上次补充时刻，Redis TIME 秒）
                                                       带 TTL，空闲域名自动过期
"""

import asyncio
import time
from typing import Dict, Optional

from crawlo.logging import get_logger


# Lua 脚本：原子令牌桶操作（CLU-07）
# - 时间取 Redis 服务器的 TIME：各 worker 的本机时钟可能不一致（此前用调用方的 time.time()）；
# - 令牌数与时间戳放在同一个 HASH 中并设置 TTL（空闲域名自动过期）。
_TOKEN_BUCKET_LUA = """
if redis.replicate_commands then pcall(redis.replicate_commands) end
local key = KEYS[1]
local rate = tonumber(ARGV[1])      -- 每秒补充令牌数
local capacity = tonumber(ARGV[2])  -- 桶容量
local requested = tonumber(ARGV[3]) -- 请求的令牌数
local ttl = tonumber(ARGV[4])       -- 键的过期秒数
local t = redis.call('TIME')
local now = tonumber(t[1]) + tonumber(t[2]) / 1000000
local h = redis.call('HMGET', key, 'tokens', 'ts')
local tokens = tonumber(h[1]) or capacity
local last_ts = tonumber(h[2]) or now
tokens = math.min(capacity, tokens + math.max(0, now - last_ts) * rate)
local allowed = 0
local wait_ms = 0
if tokens >= requested then
    tokens = tokens - requested
    allowed = 1
else
    wait_ms = math.ceil((requested - tokens) / rate * 1000)
end
redis.call('HSET', key, 'tokens', tostring(tokens), 'ts', tostring(now))
redis.call('EXPIRE', key, ttl)
return {allowed, math.floor(tokens), wait_ms}
"""


class DistributedRateLimiter:
    """
    跨节点的分布式限流（Redis 令牌桶）。

    使用示例：
        limiter = DistributedRateLimiter(redis_client, "crawlo:project")
        # 限速 2 req/s，允许突发 5 个
        allowed = await limiter.acquire("example.com", rate=2.0, capacity=5)
        if not allowed:
            await limiter.wait_and_acquire("example.com", rate=2.0, timeout=10)
    """

    def __init__(
        self,
        redis_client,
        namespace: str,
        enabled: bool = True,
        default_rate: float = 0,
        default_capacity: int = 10,
    ):
        """
        初始化分布式限流器。

        Args:
            redis_client: Redis 异步客户端
            namespace: 命名空间（如 "crawlo:project:spider"）
            enabled: 是否启用（False 时所有请求放行）
            default_rate: 默认速率（req/s），0 = 不限
            default_capacity: 默认桶容量（允许突发）
        """
        self._redis = redis_client
        self._ns = namespace
        self._enabled = enabled
        self._default_rate = default_rate
        self._default_capacity = default_capacity

        # 域名级速率覆盖
        self._domain_rates: Dict[str, float] = {}
        self._domain_capacities: Dict[str, int] = {}
        # Redis 错误告警的节流时刻（monotonic）
        self._last_error_log = 0.0

        self.logger = get_logger(self.__class__.__name__)

    # ---- 令牌申请 ----

    async def acquire(
        self,
        domain: str,
        rate: Optional[float] = None,
        capacity: Optional[int] = None,
        count: int = 1,
    ) -> bool:
        """
        申请令牌（非阻塞）。

        Args:
            domain: 域名
            rate: 速率（req/s），None 则使用默认值
            capacity: 桶容量，None 则使用默认值
            count: 请求的令牌数

        Returns:
            True = 允许，False = 拒绝（需等待）
        """
        if not self._enabled:
            return True

        effective_rate = rate or self._domain_rates.get(domain, self._default_rate)
        if effective_rate <= 0:
            return True  # 不限速

        effective_capacity = capacity or self._domain_capacities.get(
            domain, self._default_capacity
        )

        try:
            result = await self._eval(domain, effective_rate, effective_capacity, count)
            return result[0] == 1
        except Exception as e:
            # SCN-C-07：Redis 错误（含连接池等待超时）时不放行——此前降级放行，连接池耗尽时
            # 启动瞬间的突发远超桶容量。调用方按"拒绝"处理（稍后重试）
            self._log_redis_error(domain, e)
            return False

    async def wait_and_acquire(
        self,
        domain: str,
        rate: Optional[float] = None,
        capacity: Optional[int] = None,
        timeout: float = 30.0,
        count: int = 1,
    ) -> bool:
        """
        阻塞等待直到获取令牌（带超时）。

        Args:
            domain: 域名
            rate: 速率
            capacity: 桶容量
            timeout: 最大等待时间（秒）
            count: 请求的令牌数

        Returns:
            True = 成功获取，False = 超时
        """
        if not self._enabled:
            return True
        start = time.time()
        error_delay = 0.0

        while True:
            # 每轮重新取速率（SCN-C-02 后果）：运行中 set_rate / remove_rate 对正在等待的请求
            # 立即生效（此前速率在进入等待时取定，撤销限速后已在等的请求仍按旧速率放行）
            effective_rate = rate or self._domain_rates.get(domain, self._default_rate)
            if not self._enabled or effective_rate <= 0:
                return True
            effective_capacity = capacity or self._domain_capacities.get(
                domain, self._default_capacity
            )
            try:
                result = await self._eval(
                    domain, effective_rate, effective_capacity, count
                )
                error_delay = 0.0
                if result[0] == 1:
                    return True

                # 按令牌补足所需时间等待（下限 5ms，上限 2s）
                wait_ms = result[2] if len(result) > 2 else 100
                wait_s = max(0.005, min(wait_ms / 1000, 2.0))
            except Exception as e:
                # SCN-C-07：Redis 错误（含连接池等待超时）时不放行，退避后重试取令牌
                # （0.1 → 0.2 → … ≤ 2 秒）；此前降级放行，启动突发远超桶容量
                self._log_redis_error(domain, e)
                error_delay = min(2.0, error_delay * 2 if error_delay else 0.1)
                wait_s = error_delay

            if time.time() - start >= timeout:
                return False

            await asyncio.sleep(wait_s)

    def _log_redis_error(self, domain: str, error: Exception) -> None:
        """Redis 错误告警（按 10 秒节流，避免故障期间刷屏）"""
        now = time.monotonic()
        if now - self._last_error_log >= 10.0:
            self._last_error_log = now
            self.logger.warning(
                "Rate limiter Redis error for %s, not granting token (will retry): %s",
                domain,
                error,
            )
        else:
            self.logger.debug("Rate limiter Redis error for %s: %s", domain, error)

    async def _eval(self, domain: str, rate: float, capacity: int, count: int):
        ttl = int(max(60, capacity / rate * 2 + 60))
        return await self._redis.eval(
            _TOKEN_BUCKET_LUA,
            1,
            f"{self._ns}:rate:{domain}",
            rate,
            capacity,
            count,
            ttl,
        )

    def rate_for(self, domain: str) -> float:
        """域名当前生效的速率（req/s），0 = 不限"""
        if not self._enabled:
            return 0.0
        return float(self._domain_rates.get(domain, self._default_rate) or 0)

    # ---- 配置 ----

    async def set_rate(self, domain: str, rate: float, capacity: Optional[int] = None):
        """
        动态调整域名级速率。

        Args:
            domain: 域名
            rate: 新速率（req/s），0 = 不限
            capacity: 桶容量
        """
        self._domain_rates[domain] = rate
        if capacity is not None:
            self._domain_capacities[domain] = capacity
        self.logger.info(f"Rate limit updated: {domain} -> {rate} req/s")

    async def remove_rate(self, domain: str):
        """移除域名级速率限制"""
        self._domain_rates.pop(domain, None)
        self._domain_capacities.pop(domain, None)

    @property
    def enabled(self) -> bool:
        return self._enabled

    @enabled.setter
    def enabled(self, value: bool):
        self._enabled = value

    @property
    def default_rate(self) -> float:
        return self._default_rate

    @default_rate.setter
    def default_rate(self, value: float):
        self._default_rate = value


class DistributedTokenSource:
    """把 :class:`DistributedRateLimiter` 适配为新运行时 Limiter 的 ``TokenSource``（CLU-07）：
    请求占用并发槽之前先向 Redis 令牌桶取令牌，所有 worker 共享同一域名配额。
    域名未限速（速率 0）时立即返回；Redis 错误时不放行，退避后重试（SCN-C-07）。

    同一 worker 内同一域名的取令牌串行进行（每域名一把 ``asyncio.Lock``，FIFO）：
    等令牌的请求不再各自并发 EVAL（此前每个等待的请求各占一个 Redis 连接，
    并发 16 即可耗尽连接池，SCN-C-07）。
    """

    def __init__(self, limiter: DistributedRateLimiter):
        self.limiter = limiter
        self._locks: Dict[str, asyncio.Lock] = {}

    async def acquire(self, domain: str) -> None:
        if self.limiter.rate_for(domain) <= 0:
            return
        lock = self._locks.get(domain)
        if lock is None:
            lock = self._locks[domain] = asyncio.Lock()
        async with lock:
            while not await self.limiter.wait_and_acquire(domain, timeout=30.0):
                pass


__all__ = ["DistributedRateLimiter", "DistributedTokenSource"]
