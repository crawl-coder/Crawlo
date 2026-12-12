#!/usr/bin/python
# -*- coding:UTF-8 -*-
"""ClusterMixin 种子锁子 Mixin（弃用 shim）；种子锁 Lua 脚本是集群原语，仍在此定义

1.8 起（CLU-03）实现迁至 ``crawlo.core.cluster_node.ClusterNode``；本模块只保留弃用 shim：
方法发 DeprecationWarning 后委托 ``self._cluster_node``，2.0 删除。
"""

from crawlo.cluster.coordinator import make_delegating_method

# 原子种子锁 Lua：返回 1=新获取，2=清除陈旧锁后获取，0=被活跃 worker 持有
SEED_LOCK_LUA = (
    "local key = KEYS[1] "
    "local my_id = ARGV[1] "
    "local ttl_ms = tonumber(ARGV[2]) * 1000 "
    "local active_count = tonumber(ARGV[3]) "
    "local current = redis.call('GET', key) "
    "if current == my_id then "
    "  redis.call('PEXPIRE', key, ttl_ms) "
    "  return 1 "
    "end "
    "if current then "
    "  for i = 4, #ARGV do "
    "    if ARGV[i] == current then return 0 end "
    "  end "
    "  if active_count == 0 then return 0 end "
    "  redis.call('DEL', key) "
    "  redis.call('SET', key, my_id, 'PX', ttl_ms) "
    "  return 2 "
    "end "
    "redis.call('SET', key, my_id, 'PX', ttl_ms) "
    "return 1"
)

# 仅当锁仍由自己持有时才删除（防误删他人持有的锁）
SEED_UNLOCK_LUA = (
    "if redis.call('GET', KEYS[1]) == ARGV[1] then "
    "  return redis.call('DEL', KEYS[1]) "
    "end "
    "return 0"
)


class ClusterSeedMixin:
    """已弃用：委托 ClusterNode（2.0 删除）"""

    _SEED_LOCK_LUA = SEED_LOCK_LUA
    _SEED_UNLOCK_LUA = SEED_UNLOCK_LUA

    _list_active_worker_ids = make_delegating_method('_list_active_worker_ids')
    _release_seed_lock = make_delegating_method('_release_seed_lock')
    _renew_seed_lock = make_delegating_method('_renew_seed_lock')
    _try_acquire_seed_lock_atomic = make_delegating_method(
        '_try_acquire_seed_lock_atomic'
    )


__all__ = ['ClusterSeedMixin', 'SEED_LOCK_LUA', 'SEED_UNLOCK_LUA']
