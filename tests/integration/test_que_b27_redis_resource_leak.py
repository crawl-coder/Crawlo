"""
QUE-B27 回归：``QUEUE_TYPE='redis'`` 单机跑完一个最小爬虫后不应留下未关闭的资源
（此前：ResourceWarning: unclosed Connection / transport ×3）。

子进程中运行（``-W error::ResourceWarning``）：未关闭对象的告警发生在 ``__del__``/GC 中，
无法以异常形式传回，只会以 "Exception ignored ... ResourceWarning" 打到 stderr，
因此断言 stderr 中不出现 ResourceWarning。现有引擎与新运行时各跑一遍。
"""

import os
import subprocess
import sys
import textwrap
import uuid

import pytest

from tests.integration.test_exit_baseline_cluster import REDIS_URL, _redis_available

_REPO_ROOT = os.path.dirname(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
)

pytestmark = pytest.mark.skipif(not _redis_available(), reason="需要 127.0.0.1:6379")

_SCRIPT = textwrap.dedent(
    """
    import asyncio, gc, sys, threading

    from aiohttp import web

    from crawlo import Request, Spider
    from crawlo.crawler import CrawlerProcess
    from crawlo.settings import default_settings
    from crawlo.settings.setting_manager import SettingManager

    from crawlo.queue.queue_manager import QueueManager

    legacy, project, redis_url = sys.argv[1] == "1", sys.argv[2], sys.argv[3]
    default_settings.LEGACY_ENGINE = legacy

    # 记录实际使用的队列类型（防止回退到内存队列而使测试失去意义）
    queue_types = []
    _orig_init = QueueManager.initialize

    async def _spy_init(self):
        ok = await _orig_init(self)
        queue_types.append(str(getattr(self, "_queue_type", None)))
        return ok

    QueueManager.initialize = _spy_init

    holder, ready = {}, threading.Event()

    def serve():
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)

        async def handler(request):
            return web.Response(text="<html><body>ok</body></html>", content_type="text/html")

        app = web.Application()
        app.router.add_get("/{tail:.*}", handler)
        runner = web.AppRunner(app)
        loop.run_until_complete(runner.setup())
        site = web.TCPSite(runner, "127.0.0.1", 0)
        loop.run_until_complete(site.start())
        holder["port"] = site._server.sockets[0].getsockname()[1]
        ready.set()
        loop.run_forever()

    threading.Thread(target=serve, daemon=True).start()
    assert ready.wait(10)
    base = f"http://127.0.0.1:{holder['port']}"

    class B27Spider(Spider):
        name = f"b27_{project}"
        parsed = 0

        def start_requests(self):
            for i in range(3):
                yield Request(f"{base}/page/{i}", dont_filter=True)

        def parse(self, response):
            type(self).parsed += 1

    settings = {
        "PROJECT_NAME": project,
        "QUEUE_TYPE": "redis",
        "REDIS_URL": redis_url,
        "LOG_LEVEL": "ERROR",
        "LOG_FILE": None,
        "DOWNLOAD_DELAY": 0,
    }
    asyncio.run(
        asyncio.wait_for(
            CrawlerProcess(SettingManager()).crawl(B27Spider, settings=settings), 60
        )
    )
    gc.collect()
    print(f"PARSED={B27Spider.parsed}")
    print(f"QUEUE_TYPES={queue_types}")
    """
)


def _cleanup(project):
    try:
        import redis as sync_redis

        client = sync_redis.from_url(REDIS_URL)
        for key in client.scan_iter(f"crawlo:{project}:*"):
            client.delete(key)
        client.close()
    except Exception:
        pass


@pytest.mark.parametrize("legacy", [True, False], ids=["legacy", "runtime"])
def test_redis_queue_standalone_leaves_no_unclosed_resources(legacy, tmp_path):
    project = f"que_b27_{uuid.uuid4().hex[:8]}"
    try:
        proc = subprocess.run(
            [
                sys.executable,
                "-W",
                "error::ResourceWarning",
                "-c",
                _SCRIPT,
                "1" if legacy else "0",
                project,
                REDIS_URL,
            ],
            capture_output=True,
            text=True,
            timeout=120,
            cwd=tmp_path,  # 避免在仓库目录生成 logs/ 等文件
            env={
                **os.environ,
                "PYTHONPATH": os.pathsep.join(
                    p for p in (_REPO_ROOT, os.environ.get("PYTHONPATH")) if p
                ),
            },
        )
    finally:
        _cleanup(project)

    assert proc.returncode == 0, proc.stderr[-3000:]
    assert "PARSED=3" in proc.stdout, proc.stdout + proc.stderr[-3000:]
    assert "REDIS" in proc.stdout.upper().split("QUEUE_TYPES=")[-1], proc.stdout
    assert "MEMORY" not in proc.stdout.upper().split("QUEUE_TYPES=")[-1], proc.stdout
    assert "ResourceWarning" not in proc.stderr, proc.stderr[-3000:]
    assert "unclosed" not in proc.stderr.lower(), proc.stderr[-3000:]
