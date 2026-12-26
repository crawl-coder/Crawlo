# -*- coding: UTF-8 -*-
"""STAB-15：种子 worker 在 start_requests 未执行完时被 kill -9，剩余种子由其他 worker 接手

此前只有启动时抢到种子锁的 worker 运行 ``start_requests``，其他 worker 不再关注种子锁：种子 worker
中途被杀后剩余种子无人生成，其他 worker 消费完队列照常以 finished 退出，未生成的种子页全部漏抓
（STAB-14 核查时 600 页漏 293 页）。现在种子锁失效（持有者心跳超时 / 锁过期）后在线 worker 接手、
重新运行 ``start_requests``，已入队 / 已抓过的种子由 Redis 请求去重过滤；集群级"种子已全部生成"
标记写入前，worker 不因队列暂时为空而退出。

种子生成用队列余量限速（现有引擎背压、新运行时 ``SCHEDULER_MAX_QUEUE_SIZE`` × 水位），
保证 kill -9 落在生成中途。
"""

from collections import Counter

import pytest

from crawlo.utils.redis.keys import ClusterKeys
from tests.scenarios._scn_c.harness import (
    dist_settings,
    make_project,
    wait_all,
    wait_until,
)

pytestmark = pytest.mark.scenario


def _seed_holder_pid(client, project):
    """持有种子锁的 worker 进程号（worker_id 形如 ``host-<pid>-<随机串>``）"""
    holder = client.get(ClusterKeys(project, "scn").seed_generator_lock)
    if not holder:
        return None
    try:
        return int(holder.decode().rsplit("-", 2)[-2])
    except (ValueError, IndexError):
        return None


def _queue_state(client, project, missing):
    """漏抓时的诊断：漏抓页是否仍在流 / PEL / 死信中"""
    keys = ClusterKeys(project, "scn")
    info = {}
    for name in ("stream_tasks", "stream_tasks_high", "stream_failed"):
        key = getattr(keys, name)
        try:
            entries = client.xrange(key)
        except Exception as e:  # pragma: no cover - 诊断信息
            info[name] = repr(e)
            continue
        hits = [
            eid
            for eid, fields in entries
            if any(m.encode() in b"".join(fields.values()) for m in missing)
        ]
        info[name] = {"len": len(entries), "missing_hits": len(hits)}
        try:
            info[name]["pending"] = client.xpending(key, keys.consumer_group)
        except Exception:  # nosec B110 - 死信流没有消费组
            pass
    return info


def _parsed_by_pid(out_dir):
    result = {}
    for path in out_dir.glob("parsed.*.txt"):
        pid = int(path.name.split(".")[1])
        with path.open(encoding="utf-8") as f:
            result[pid] = Counter(line.strip() for line in f if line.strip())
    return result


@pytest.mark.parametrize("legacy", [False, True], ids=["runtime", "legacy"])
def test_kill9_seed_worker_mid_generation_seeds_taken_over(
    redis_server, site, workdir, project_name, spawn, legacy
):
    n = 600
    proj = make_project(
        workdir,
        dist_settings(
            project_name,
            redis_server.url,
            CONCURRENCY=4,
            DISTRIBUTED_WORKER_IDLE_TIMEOUT=6,
            # 新运行时：队列余量很小时种子按消费速度生成（水位 0.5 × 40 = 20）
            SCHEDULER_MAX_QUEUE_SIZE=40,
            LEGACY_ENGINE=legacy,
        ),
    )
    out = workdir / "out"
    out.mkdir()
    conf = {
        "base": site.base,
        "seed_range": ["/s/", 0, n, "?d=200"],
        "follow": False,
        "out_dir": str(out),
    }
    ws = spawn(proj, conf, n=3)
    client = redis_server.client()
    assert wait_until(lambda: _seed_holder_pid(client, project_name), timeout=30)
    assert wait_until(lambda: site.total("/s/") >= n // 4, timeout=90)
    seed_pid = _seed_holder_pid(client, project_name)
    victim = next((w for w in ws if w.pid == seed_pid), None)
    assert victim is not None, (seed_pid, [w.pid for w in ws])
    victim.kill9()
    fetched_at_kill = site.total("/s/")
    assert fetched_at_kill < n * 0.8, f"kill 时种子大概率已生成完毕：{fetched_at_kill}"

    survivors = [w for w in ws if w is not victim]
    wait_all(survivors, timeout=240)
    for w in survivors:
        assert w.proc.returncode == 0, w.describe()
        assert w.result().get("reason") == "finished", w.describe()

    expected = {f"{site.base}/s/{i}?d=200" for i in range(n)}
    by_pid = _parsed_by_pid(out)
    survivor_counts = Counter()
    for w in survivors:
        survivor_counts.update(by_pid.get(w.pid, Counter()))
    victim_counts = by_pid.get(victim.pid, Counter())
    got = set(survivor_counts) | set(victim_counts)
    missing = expected - got
    assert not missing, (
        f"漏抓 {len(missing)} 页（kill 时已抓 {fetched_at_kill}），例如 {sorted(missing)[:5]}；"
        f"{_queue_state(client, project_name, missing)}"
    )
    # Redis 去重：接手者重新运行 start_requests 时已入队 / 已抓过的种子被过滤，存活 worker 不重复处理
    dup = {u: c for u, c in survivor_counts.items() if c > 1}
    assert not dup, f"存活 worker 重复处理 {len(dup)} 页，例如 {list(dup.items())[:5]}"
    # 与被杀 worker 重叠的只能是它的在途请求（未 ACK，被回收重抓；至多约 2×CONCURRENCY）
    overlap = set(survivor_counts) & set(victim_counts)
    assert len(overlap) <= 2 * 4 + 4, f"重叠 {len(overlap)} 页"
