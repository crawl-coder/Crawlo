# -*- coding: UTF-8 -*-
"""STAB-04：kill -9 worker 后，已 ACK 请求产出的数据不丢（JsonLines 管道）

新运行时在请求的输出全部经过管道后才 ACK；此前 JsonLines 管道每 100 条才落盘，kill -9 时缓冲中
已 ACK 的数据随进程丢失（1.8.0 发布前实测 600 条丢 29 条）。未 ACK 的请求由存活 worker 回收重抓，
所以运行结束后两个 worker 的输出文件合起来必须覆盖全部页面：缺少的页面就是"已 ACK 但没落盘"的数据。

STAB-13：数据不带进程号时，回收重抓的数据与被杀 worker 在途请求产出的数据内容相同；此前
``RedisDedupPipeline`` 在下游写入之前就登记了指纹，重抓的数据被当作重复丢弃（发布前实测丢 8 条）。
现在指纹在数据通过整条管道链后才登记，两种数据都不得丢失。
STAB-14：现有引擎（LEGACY_ENGINE=True）同样要求请求的数据经过管道后才 ACK（经核实本就如此，用例锁定该行为）。
"""

import json
import time

import pytest

from tests.scenarios._scn_c.harness import (
    dist_settings,
    make_project,
    per_worker_parsed,
    wait_all,
    wait_until,
)

pytestmark = pytest.mark.scenario


def _jsonl_urls(path):
    urls = []
    if not path.exists():
        return urls
    with path.open(encoding="utf-8") as f:
        for line in f:
            try:
                urls.append(json.loads(line)["url"])
            except ValueError:
                # 被 kill 时写了一半的末行：对应请求尚未 ACK，会被回收重抓
                continue
    return urls


def _seed_worker_pid(client, project):
    """持有种子锁的 worker 进程号（worker_id 形如 ``host-<pid>-<随机串>``）"""
    # 只读种子锁本身（STAB-15 起同一前缀下还有种子完成标记 seed:done）
    for key in client.scan_iter(match=f"crawlo:{project}*:seed:generator", count=1000):
        holder = client.get(key)
        if holder:
            try:
                return int(holder.decode().rsplit("-", 2)[-2])
            except (ValueError, IndexError):
                return None
    return None


def _just_parsed(out, ws, timeout=30.0):
    """返回刚刚解析过页面的 worker：它这批数据正在管道中（SlowPipeline 的 sleep 窗口内）。

    worker 按批取请求，按页面计数挑选被杀者时常常落在两批之间（管道中没有数据），测不到 STAB-13。
    """
    deadline = time.time() + timeout
    before = per_worker_parsed(out)
    while time.time() < deadline:
        time.sleep(0.03)
        now = per_worker_parsed(out)
        grown = [w for w in ws if now.get(w.pid, 0) > before.get(w.pid, 0)]
        if grown:
            return max(grown, key=lambda w: now.get(w.pid, 0))
        before = now
    parsed = per_worker_parsed(out)
    return max(ws, key=lambda w: parsed.get(w.pid, 0))


@pytest.mark.parametrize("legacy", [False, True], ids=["runtime", "legacy"])
@pytest.mark.parametrize(
    "item_pid",
    [
        # STAB-13：同内容数据（默认去重管道），重抓的数据不得被当作重复丢弃
        pytest.param(False, id="same_content"),
        # STAB-04：数据带进程号，只验证 ACK 与落盘顺序
        pytest.param(True, id="item_pid"),
    ],
)
def test_kill9_worker_acked_items_not_lost(
    redis_server, site, workdir, project_name, spawn, item_pid, legacy
):
    n = 600
    proj = make_project(
        workdir,
        dist_settings(
            project_name,
            redis_server.url,
            DISTRIBUTED_WORKER_IDLE_TIMEOUT=40,
            PIPELINES={
                # 拉长"去重登记 → 写入文件"之间的窗口，使 kill -9 必然落在其中（STAB-13）
                "scnproj.spiders.scn.SlowPipeline": 450,
                "crawlo.pipelines.JsonLinesPipeline": 500,
            },
            LEGACY_ENGINE=legacy,
        ),
    )
    out = workdir / "out"
    out.mkdir()
    conf = {
        "base": site.base,
        "seed_range": ["/s/", 0, n, "?d=150"],
        "follow": False,
        "items": True,
        "item_pid": item_pid,
        "pipeline_sleep": 0.3,
        "out_dir": str(out),
    }
    files = [out / "items.0.jsonl", out / "items.1.jsonl"]
    ws = [
        spawn(proj, conf, n=1, sets={"JSON_FILE": str(files[i])})[0] for i in range(2)
    ]
    assert wait_until(lambda: site.total("/s/") >= n // 3, timeout=90)
    # 只从不生成种子的 worker 中挑：本用例只验证 ACK 与落盘顺序（种子 worker 中途被杀的接手见 test_seed_takeover.py）
    seed_pid = _seed_worker_pid(redis_server.client(), project_name)
    assert seed_pid in {w.pid for w in ws}, seed_pid
    victim = _just_parsed(out, [w for w in ws if w.pid != seed_pid])
    victim.kill9()
    survivor = next(w for w in ws if w is not victim)
    wait_all([survivor], timeout=240)
    assert survivor.proc.returncode == 0, survivor.describe()
    assert survivor.result().get("reason") == "finished", survivor.describe()

    victim_file = files[ws.index(victim)]
    victim_urls = _jsonl_urls(victim_file)
    assert victim_urls, "被杀 worker 没有写出任何数据，测不到缓冲丢失"
    expected = {f"{site.base}/s/{i}?d=150" for i in range(n)}
    got = set(victim_urls) | set(_jsonl_urls(files[ws.index(survivor)]))
    missing = expected - got
    assert not missing, (
        f"已 ACK 的数据丢失 {len(missing)} 条，例如 {sorted(missing)[:5]}"
    )
