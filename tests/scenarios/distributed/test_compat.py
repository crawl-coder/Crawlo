# -*- coding: UTF-8 -*-
"""SCN-C 滚动升级兼容开关 ``QUEUE_SERIALIZATION_COMPAT='v1'``（单版本模拟）：
全部 worker 写 1.7 格式、以及 v1 / v2 worker 混跑（读取两种格式都支持）时不重不漏。"""

import pytest

from tests.scenarios._scn_c.harness import (
    dist_settings,
    make_project,
    parsed_urls,
    tree_paths,
    wait_all,
)

pytestmark = pytest.mark.scenario


def _run(redis_server, site, workdir, project_name, spawn, compat_per_worker):
    n, f = 500, 6
    proj = make_project(workdir, dist_settings(project_name, redis_server.url))
    conf = {
        "base": site.base,
        "seeds": [f"/t/0?n={n}&f={f}&d=20"],
        "follow": True,
        "out_dir": str(workdir / "out"),
    }
    ws = []
    for compat in compat_per_worker:
        ws += spawn(proj, conf, n=1, sets={"QUEUE_SERIALIZATION_COMPAT": compat})
    wait_all(ws, timeout=180)
    for w in ws:
        assert w.proc.returncode == 0, w.describe()
        assert w.result().get("reason") == "finished", w.describe()
        assert "Deserialization failed" not in w.stderr(), w.describe()
    expected = {site.base + p for p in tree_paths(n, f, "&d=20")}
    parsed = parsed_urls(workdir / "out")
    assert set(parsed) == expected
    assert max(parsed.values()) == 1
    counts = site.counts()
    assert max(counts.values()) == 1
    return ws


def test_compat_v1_all_workers(redis_server, site, workdir, project_name, spawn):
    _run(redis_server, site, workdir, project_name, spawn, ["v1", "v1", "v1"])


def test_compat_v1_and_v2_mixed(redis_server, site, workdir, project_name, spawn):
    """滚动升级窗口：部分 worker 已切回 v2、部分仍为 v1，互相读取对方写入的请求"""
    ws = _run(
        redis_server, site, workdir, project_name, spawn, ["v1", "v2", "v1", "v2"]
    )
    per_worker = [
        int((w.result().get("stats") or {}).get("response_received_count", 0))
        for w in ws
    ]
    assert sum(1 for x in per_worker if x > 0) >= 2, per_worker
