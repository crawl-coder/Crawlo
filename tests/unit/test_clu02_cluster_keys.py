"""
CLU-02：ClusterKeys 为唯一键名来源；生成的键名与 1.7 一致（快照）；
RedisKeyManager 键缓存；修 extract_spider_name_from_key / get_key_info（[09 B15]）
"""

from unittest.mock import MagicMock

import pytest

from crawlo.cluster.keys import ClusterKeys
from crawlo.utils.redis.keys import (
    RedisKeyManager,
    RedisKeyValidator,
    validate_redis_key_naming,
)

SNAPSHOT = {
    "config_concurrency": "crawlo:P:S:config:concurrency",
    "config_rate_limits": "crawlo:P:S:config:rate_limits",
    "config_seed_urls": "crawlo:P:S:config:seed_urls",
    "consumer_group": "crawlo:P:S:group:workers",
    "control_state": "crawlo:P:S:control:state",
    "dedup_item": "crawlo:P:S:dedup:item",
    "dedup_request": "crawlo:P:S:dedup:request",
    "failed_queue": "crawlo:P:S:queue:failed",
    "processing_data": "crawlo:P:S:queue:processing:data",
    "processing_queue": "crawlo:P:S:queue:processing",
    "progress_first_report": "crawlo:P:S:progress:first_report",
    "progress_items": "crawlo:P:S:progress:items",
    "progress_stats": "crawlo:P:S:progress:stats",
    "registry_heartbeats": "crawlo:P:S:registry:heartbeats",
    "registry_workers": "crawlo:P:S:registry:workers",
    "requests_data": "crawlo:P:S:queue:requests:data",
    "requests_queue": "crawlo:P:S:queue:requests",
    "seed_generator_done": "crawlo:P:S:seed:done",
    "seed_generator_lock": "crawlo:P:S:seed:generator",
    "stream_failed": "crawlo:P:S:stream:failed",
    "stream_legacy": "crawlo:P:S:stream:legacy",
    "stream_tasks": "crawlo:P:S:stream:tasks",
    "stream_tasks_high": "crawlo:P:S:stream:tasks:high",
}

# Key 校验工具已弃用（b1 核对补警告，弃用测试见 tests/unit/test_b1_deprecation_backfill.py）；
# 这里继续验证校验规则本身
pytestmark = pytest.mark.filterwarnings(
    r"ignore:(RedisKeyValidator|validate_redis_key_naming\(\)|validate_multiple_redis_keys\(\)|print_validation_report\(\)) 已弃用:DeprecationWarning"
)


def test_key_snapshot():
    keys = ClusterKeys("P", "S")
    assert keys.all_static_keys() == SNAPSHOT
    assert keys.failed_retries("k") == "crawlo:P:S:queue:failed:retries:k"
    assert keys.lock("leader") == "crawlo:P:S:lock:leader"
    assert keys.lock_name("failover") == "P:S:lock:failover"
    assert keys.rate("a.com") == "crawlo:P:S:rate:a.com"
    assert keys.channel("control") == "crawlo:P:S:control"
    assert ClusterKeys("P").dedup_request == "crawlo:P:dedup:request"


def test_from_base_and_namespace_round_trip():
    assert (
        ClusterKeys.from_base("crawlo:P:S").control_state == SNAPSHOT["control_state"]
    )
    assert ClusterKeys.from_namespace("P:S").stream_tasks == SNAPSHOT["stream_tasks"]
    km = MagicMock(spec=["namespace"])
    km.namespace = "P:S"
    assert ClusterKeys.of(km).registry_workers == SNAPSHOT["registry_workers"]


def test_key_manager_matches_cluster_keys_and_caches():
    km = RedisKeyManager("P", "S")
    keys = ClusterKeys("P", "S")
    assert km.get_requests_queue_key() == keys.requests_queue
    assert km.get_processing_data_key() == keys.processing_data
    assert km.get_failed_retries_key("k") == keys.failed_retries("k")
    assert km.get_dedup_request_key() == keys.dedup_request
    assert km.get_item_fingerprint_key() == keys.dedup_item
    assert km.get_requests_queue_key() is km.get_requests_queue_key()  # 缓存

    km.set_spider_name("T")
    assert km.get_requests_queue_key() == "crawlo:P:T:queue:requests"
    km.set_spider_name("")
    assert km.get_requests_queue_key() == "crawlo:P:queue:requests"


def test_cluster_components_use_same_keys():
    from crawlo.cluster.config import DynamicConfig
    from crawlo.cluster.progress import ProgressAggregator
    from crawlo.cluster.registry import WorkerRegistry

    km = RedisKeyManager("P", "S")
    reg = WorkerRegistry(MagicMock(), km)
    assert reg.heartbeats_key == SNAPSHOT["registry_heartbeats"]
    assert reg._workers_key == SNAPSHOT["registry_workers"]
    prog = ProgressAggregator(MagicMock(), km)
    assert prog._stats_key == SNAPSHOT["progress_stats"]
    cfg = DynamicConfig(MagicMock(), None, "crawlo:P:S")
    assert cfg._control_key == SNAPSHOT["control_state"]
    assert cfg._seed_key == SNAPSHOT["config_seed_urls"]


def test_extract_spider_name_without_spider_segment():
    extract = RedisKeyManager.extract_spider_name_from_key
    assert extract("crawlo:P:dedup:request") is None  # 旧实现返回 'dedup'
    assert extract("crawlo:P:stream:tasks") is None
    assert extract("crawlo:P:S:queue:requests") == "S"
    assert extract("crawlo:P:S:stream:tasks") == "S"


def test_get_key_info_stream_key_with_spider():
    info = RedisKeyValidator().get_key_info("crawlo:P:S:stream:tasks")
    assert info == {
        "valid": True,
        "framework": "crawlo",
        "project": "P",
        "spider": "S",
        "component": "stream",
        "sub_component": "tasks",
    }


def test_validator_return_values_unchanged():
    valid = [
        "crawlo:P:queue:requests",
        "crawlo:P:S:queue:processing",
        "crawlo:P:filter:fingerprint",
        "crawlo:P:S:dedup:item",
        "crawlo:P:S:stream:failed",
        "crawlo:P:S:group:workers",
    ]
    invalid = [
        "other:P:queue:requests",
        "crawlo:P",
        "crawlo:P:S:queue",
        "crawlo:P:S:queue:bogus",
        "crawlo:P:S:registry:workers",
        "crawlo:P:dedup:bogus",
    ]
    assert all(validate_redis_key_naming(k) for k in valid)
    assert not any(validate_redis_key_naming(k) for k in invalid)
    assert not validate_redis_key_naming("crawlo:P:queue:requests", "Q")
