# -*- coding: UTF-8 -*-
"""STAB-04：kill -9 worker 后，已 ACK 请求产出的数据不丢（JsonLines 管道）

新运行时在请求的输出全部经过管道后才 ACK；此前 JsonLines 管道每 100 条才落盘，kill -9 时缓冲中
已 ACK 的数据随进程丢失（1.8.0 发布前实测 600 条丢 29 条）。未 ACK 的请求由存活 worker 回收重抓，
所以运行结束后两个 worker 的输出文件合起来必须覆盖全部页面：缺少的页面就是"已 ACK 但没落盘"的数据。
"""

import json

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


def test_kill9_worker_acked_items_not_lost(
    redis_server, site, workdir, project_name, spawn
):
    n = 600
    proj = make_project(
        workdir,
        dist_settings(
            project_name,
            redis_server.url,
            DISTRIBUTED_WORKER_IDLE_TIMEOUT=40,
            PIPELINES={"crawlo.pipelines.JsonLinesPipeline": 500},
        ),
    )
    out = workdir / "out"
    out.mkdir()
    conf = {
        "base": site.base,
        "seed_range": ["/s/", 0, n, "?d=150"],
        "follow": False,
        "items": True,
        # 数据带进程号：被杀 worker 的在途请求已在 RedisDedupPipeline 登记指纹、却没写文件，
        # 回收重抓的同内容数据会被当作重复丢弃——那是数据项去重的问题，不是本用例要测的 ACK 顺序
        "item_pid": True,
        "out_dir": str(out),
    }
    files = [out / "items.0.jsonl", out / "items.1.jsonl"]
    ws = [
        spawn(proj, conf, n=1, sets={"JSON_FILE": str(files[i])})[0] for i in range(2)
    ]
    assert wait_until(lambda: site.total("/s/") >= n // 3, timeout=90)
    parsed = per_worker_parsed(out)
    victim = max(ws, key=lambda w: parsed.get(w.pid, 0))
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
