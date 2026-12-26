#!/usr/bin/python
# -*- coding: UTF-8 -*-
"""
TEST-13：混合版本集群（1.7.5 worker 与当前分支 worker 共用一个 Redis 队列）

两个子进程分别用 1.7.5 的解释器与当前分支的解释器运行 ``worker.py``：同一 PROJECT_NAME、
分布式模式、``QUEUE_SERIALIZATION_COMPAT='v1'``。两种入队方向各跑一遍：

- seeder=old：1.7.5 先启动并写入种子，当前分支随后加入；
- seeder=new：反过来。

页面 a → 3 个 b → 各 1 个 c，后继请求由处理上一跳的 worker 入队，因此两个版本互相消费对方入队的请求。
断言：
1. 无丢失：每个 URL 都被处理；
2. 无重复：每个 URL 恰好处理一次（本场景没有 worker 崩溃，Stream 不会触发 XCLAIM
   重投；若出现重复即为缺陷，不放宽）；
3. 回调不错配：回调名与 URL 路径一致，cb_kwargs 序号与 URL 一致，POST 请求体完整；
4. 双方都处理过对方入队的请求（按 meta['enq'] 判断）。

运行条件（缺任一项则 skip）：
- ``CRAWLO_MIXED_PY175``：装有 crawlo==1.7.5 的解释器路径；
- ``CRAWLO_MIXED_REDIS_URL``：真实 Redis（不能用 fakeredis：两个进程要共享同一实例）。
- ``CRAWLO_MIXED_REQUIRED=1``（CI 用）：条件不满足时报错而不是 skip。

默认测试轮不跑：带 ``mixed_version`` marker，CI 由单独的 ``mixed-version`` job 执行。
本地示例::

    redis-server --port 6391 --save '' --appendonly no --daemonize yes
    CRAWLO_MIXED_PY175=/tmp/crawlo-175-venv/bin/python \\
    CRAWLO_MIXED_REDIS_URL=redis://127.0.0.1:6391/0 \\
    python -m pytest tests/integration/mixed_version -m mixed_version -v
"""

import asyncio
import collections
import json
import os
import subprocess  # nosec B404 - 启动两个版本的 worker 子进程
import sys
import threading
import time
import uuid
from pathlib import Path
from urllib.parse import urlparse

import pytest

PY175 = os.environ.get("CRAWLO_MIXED_PY175", "")
REDIS_URL = os.environ.get("CRAWLO_MIXED_REDIS_URL", "")
WORKER = Path(__file__).with_name("worker.py")
ROOT = Path(__file__).resolve().parents[3]

SEEDS = 10  # 每个场景 10 个种子
FANOUT = (
    3  # 每个 /a 派生 3 个 /b，每个 /b 派生 1 个 /c：共 10 × (1 + 3 + 3) = 70 个 URL
)
PAGE_DELAY = 0.5  # 每页延迟：seeder 单独跑完约需 18 秒，后加入的 worker（启动约 2~3 秒）有足够的活


def _redis_reachable(url: str) -> bool:
    import socket

    if not url:
        return False
    parsed = urlparse(url)
    try:
        socket.create_connection(
            (parsed.hostname or "127.0.0.1", parsed.port or 6379), timeout=1
        ).close()
        return True
    except OSError:
        return False


def _skip_reason() -> str:
    if not PY175:
        return "未设置 CRAWLO_MIXED_PY175（1.7.5 解释器路径）"
    if not Path(PY175).exists():
        return f"CRAWLO_MIXED_PY175 不存在: {PY175}"
    if not REDIS_URL:
        return "未设置 CRAWLO_MIXED_REDIS_URL（真实 Redis）"
    if not _redis_reachable(REDIS_URL):
        return f"Redis 不可达: {REDIS_URL}"
    return ""


_SKIP_REASON = _skip_reason()
if _SKIP_REASON and os.environ.get("CRAWLO_MIXED_REQUIRED") == "1":
    # CI 专用 job 设置 CRAWLO_MIXED_REQUIRED=1：环境没准备好时报错，而不是静默 skip 后显示通过
    raise RuntimeError(f"CRAWLO_MIXED_REQUIRED=1 但运行条件不满足: {_SKIP_REASON}")

pytestmark = [
    pytest.mark.mixed_version,
    pytest.mark.skipif(bool(_SKIP_REASON), reason=_SKIP_REASON or "ok"),
]


@pytest.fixture(scope="module")
def py175_version():
    """确认 CRAWLO_MIXED_PY175 里装的确实是 1.7.5（而不是当前分支）"""
    env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}
    out = subprocess.run(  # nosec B603
        [PY175, "-c", "import crawlo; print(crawlo.__version__)"],
        capture_output=True,
        text=True,
        env=env,
        cwd="/",
        timeout=60,
    )
    version = out.stdout.strip()
    assert version == "1.7.5", f"CRAWLO_MIXED_PY175 的 crawlo 版本是 {version!r}"
    return version


@pytest.fixture(scope="module")
def site():
    """本地站点：GET 返回固定页面，POST 原样回显请求体；每页延迟 PAGE_DELAY 秒"""
    from aiohttp import web

    holder, ready = {}, threading.Event()

    def run():
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)

        async def handler(request):
            await asyncio.sleep(PAGE_DELAY)
            if request.method == "POST":
                body = await request.read()
                return web.Response(body=body, content_type="application/json")
            return web.Response(text="<html>ok</html>", content_type="text/html")

        app = web.Application()
        app.router.add_route("*", "/{tail:.*}", handler)
        runner = web.AppRunner(app)
        loop.run_until_complete(runner.setup())
        tcp = web.TCPSite(runner, "127.0.0.1", 0)
        loop.run_until_complete(tcp.start())
        holder["port"] = tcp._server.sockets[0].getsockname()[1]
        holder["loop"] = loop
        ready.set()
        loop.run_forever()
        loop.run_until_complete(runner.cleanup())
        loop.close()

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    assert ready.wait(10)
    yield f"http://127.0.0.1:{holder['port']}"
    holder["loop"].call_soon_threadsafe(holder["loop"].stop)
    thread.join(timeout=10)


@pytest.fixture
def project():
    """唯一的 project 命名空间；结束后删除该命名空间下的全部键"""
    import redis

    name = f"mixed_{uuid.uuid4().hex[:8]}"
    yield name
    client = redis.Redis.from_url(REDIS_URL)
    for key in client.scan_iter(f"crawlo:{name}:*"):
        client.delete(key)
    client.close()


def _start_worker(label, *, tmp_path, site, project, queue_type, seeds, compat):
    out = tmp_path / f"{label}.jsonl"
    log = open(tmp_path / f"{label}.log", "w", encoding="utf-8")
    cmd = [
        PY175 if label == "old" else sys.executable,
        str(WORKER),
        "--label",
        label,
        "--redis-url",
        REDIS_URL,
        "--project",
        project,
        "--base-url",
        site,
        "--queue-type",
        queue_type,
        "--seeds",
        str(seeds),
        "--fanout",
        str(FANOUT),
        "--out",
        str(out),
        "--compat",
        compat,
    ]
    env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}
    if label == "new":
        env["PYTHONPATH"] = str(ROOT)  # 当前分支源码
    workdir = tmp_path / label  # 空目录：避免读到仓库里的 settings / crawlo.cfg
    workdir.mkdir()
    proc = subprocess.Popen(  # nosec B603
        cmd, stdout=log, stderr=subprocess.STDOUT, env=env, cwd=str(workdir)
    )
    return proc, out, log


def _read(path: Path):
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text("utf-8").splitlines() if line]


def _run_cluster(tmp_path, site, project, queue_type, seeder, compat="v1"):
    """先启动 seeder（独占种子锁并写入种子），见到第一条处理记录后再启动另一方"""
    other = "new" if seeder == "old" else "old"
    workers = {
        seeder: _start_worker(
            seeder,
            tmp_path=tmp_path,
            site=site,
            project=project,
            queue_type=queue_type,
            seeds=SEEDS,
            compat=compat,
        )
    }
    deadline = time.monotonic() + 60
    while not _read(workers[seeder][1]):
        assert workers[seeder][0].poll() is None, _logs(tmp_path)
        assert time.monotonic() < deadline, "seeder 60 秒内没有处理任何页面\n" + _logs(
            tmp_path
        )
        time.sleep(0.1)
    workers[other] = _start_worker(
        other,
        tmp_path=tmp_path,
        site=site,
        project=project,
        queue_type=queue_type,
        seeds=0,
        compat=compat,
    )
    try:
        for proc, _, _ in workers.values():
            proc.wait(timeout=180)
    finally:
        for proc, _, log in workers.values():
            if proc.poll() is None:
                proc.kill()
                proc.wait()
            log.close()
    for label, (proc, _, _) in workers.items():
        assert proc.returncode == 0, f"{label} worker 退出码 {proc.returncode}\n" + (
            _logs(tmp_path)
        )
    return {label: _read(out) for label, (_, out, _) in workers.items()}


def _logs(tmp_path) -> str:
    parts = []
    for name in ("old", "new"):
        path = tmp_path / f"{name}.log"
        if path.exists():
            text = path.read_text("utf-8", errors="replace")
            parts.append(f"===== {name}.log（末尾 4000 字符）=====\n{text[-4000:]}")
    return "\n".join(parts)


@pytest.mark.parametrize("seeder", ["old", "new"], ids=["seed_by_175", "seed_by_new"])
@pytest.mark.parametrize("queue_type", ["redis_stream", "redis"])
def test_mixed_version_cluster(
    tmp_path, site, project, py175_version, queue_type, seeder
):
    records = _run_cluster(tmp_path, site, project, queue_type, seeder)
    every = [r for rs in records.values() for r in rs]
    logs = _logs(tmp_path)

    expected = {f"/a/{n}" for n in range(SEEDS)} | {
        f"/{hop}/{n}-{k}"
        for hop in ("b", "c")
        for n in range(SEEDS)
        for k in range(FANOUT)
    }
    counts = collections.Counter(r["url"] for r in every)

    # 1. 无丢失
    lost = sorted(expected - set(counts))
    assert not lost, f"丢失 {len(lost)} 个 URL: {lost[:10]}\n{logs}"
    # 2. 无重复、无多余
    duplicated = {u: c for u, c in counts.items() if c > 1}
    assert not duplicated, f"重复处理: {duplicated}"
    assert set(counts) == expected, f"多余的 URL: {set(counts) - expected}"

    # 3. 回调不错配
    def _expected_args(url):
        hop, ident = url.split("/")[1:3]
        n, _, k = ident.partition("-")
        return f"parse_{hop}", int(n), int(k) if k else None

    mismatched = [
        r for r in every if (r["cb"], r["n"], r["k"]) != _expected_args(r["url"])
    ]
    assert not mismatched, f"回调或 cb_kwargs 错配: {mismatched[:10]}"
    bad_body = [r for r in every if r["url"].startswith("/b/") and not r["body_ok"]]
    assert not bad_body, f"POST 请求体损坏: {bad_body[:10]}"
    # 4. 双方都消费到对方入队的请求
    cross = {
        label: sum(1 for r in rs if r["enq"] not in (None, label))
        for label, rs in records.items()
    }
    print(
        f"[TEST-13] queue={queue_type} seeder={seeder} "
        f"processed={ {k: len(v) for k, v in records.items()} } cross={cross}"
    )
    assert cross["new"] > 0, f"当前分支没有消费到 1.7.5 入队的请求: {cross}\n{logs}"
    assert cross["old"] > 0, f"1.7.5 没有消费到当前分支入队的请求: {cross}\n{logs}"
    # 入队方标签必须是两者之一（meta 往返完整）
    assert {r["enq"] for r in every} <= {"old", "new"}


def test_default_v2_breaks_175_worker(tmp_path, site, project, py175_version):
    """对照组：当前分支保持默认 ``QUEUE_SERIALIZATION_COMPAT='v2'`` 时，1.7.5 worker 取到
    当前分支入队的请求会丢回调（v2 把回调名放在顶层 ``callback`` 键，1.7.5 只认
    ``meta['_callback_info']``），请求落到默认 ``parse``，后继请求不再产生。
    证明滚动升级期间必须设 ``'v1'``。"""
    records = _run_cluster(
        tmp_path, site, project, "redis_stream", seeder="new", compat="v2"
    )
    old_from_new = [r for r in records["old"] if r["enq"] == "new"]
    assert old_from_new, "1.7.5 没有取到当前分支入队的请求，对照组不成立"
    lost_callback = [r for r in old_from_new if r["cb"] == "parse"]
    print(
        f"[TEST-13] v2 对照组: 1.7.5 处理当前分支入队的请求 {len(old_from_new)} 个，"
        f"其中回调丢失 {len(lost_callback)} 个"
    )
    assert lost_callback == old_from_new
