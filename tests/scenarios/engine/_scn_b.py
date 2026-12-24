"""
SCN-B 场景测试的公共设施：本地 aiohttp mock 站点 + 进程内运行爬虫的辅助函数。

本组（引擎 / 调度 / 管道 / 生命周期）专用，不与其他场景组共享。

mock 站点按 URL 第一段（``tag``）隔离各用例的计数：``{base}/{tag}/...``。
查询参数：

- ``sleep=秒``：响应前等待（用于观察并发峰值 / 背压）；
- ``links=N``：页面里放 N 个链接 ``/{tag}/{path}/{i}``（爬虫可自行解析，也可直接构造）；
- ``status=码``：返回指定状态码；
- ``slot=名``：仅用于站点侧按"槽位"统计同时在途峰值（配合 ``meta['download_slot']``）。
"""

from __future__ import annotations

import asyncio
import gc
import itertools
import os
import socket
import threading
import time
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

from aiohttp import web

CRAWL_TIMEOUT = 60
_SEQ = itertools.count()

# 所有场景共用的基础配置：不写日志文件、无下载延迟、不重试（各用例按需覆盖）
BASE_SETTINGS: Dict[str, Any] = {
    "LOG_LEVEL": "CRITICAL",
    "LOG_FILE": None,
    "DOWNLOAD_DELAY": 0,
    "RANDOMNESS": False,
    "MAX_RETRY_TIMES": 0,
    "STATS_DUMP": False,
    "CONCURRENCY": 8,
}


def unique(prefix: str) -> str:
    """每次调用返回唯一名字（爬虫名 / tag / 项目名），避免重复定义告警与计数串扰"""
    return f"{prefix}_{os.getpid()}_{next(_SEQ)}"


@dataclass
class Hit:
    tag: str
    path: str
    query: Dict[str, str]
    method: str
    host: str
    body: bytes
    start: float
    end: float = 0.0


@dataclass
class _TagState:
    inflight: int = 0
    peak: int = 0
    slot_inflight: Counter = field(default_factory=Counter)
    slot_peak: Counter = field(default_factory=Counter)
    hits: List[Hit] = field(default_factory=list)


class Site:
    """后台线程里的本地站点；计数在站点线程中更新，读取时加锁"""

    def __init__(self):
        self._lock = threading.Lock()
        self._tags: Dict[str, _TagState] = defaultdict(_TagState)
        self.base = ""
        self.port = 0
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._thread: Optional[threading.Thread] = None

    # ---------------- 服务端 ----------------
    async def _handler(self, request: web.Request) -> web.StreamResponse:
        parts = request.path.strip("/").split("/", 1)
        tag = parts[0]
        rest = parts[1] if len(parts) > 1 else ""
        q = dict(request.query)
        slot = q.get("slot", "")
        body = await request.read()
        hit = Hit(
            tag=tag,
            path=rest,
            query=q,
            method=request.method,
            host=(request.host or "").split(":")[0],
            body=body,
            start=time.monotonic(),
        )
        with self._lock:
            st = self._tags[tag]
            st.hits.append(hit)
            st.inflight += 1
            st.peak = max(st.peak, st.inflight)
            if slot:
                st.slot_inflight[slot] += 1
                st.slot_peak[slot] = max(st.slot_peak[slot], st.slot_inflight[slot])
        try:
            sleep = float(q.get("sleep", 0) or 0)
            if sleep:
                await asyncio.sleep(sleep)
            status = int(q.get("status", 200))
            n = int(q.get("links", 0) or 0)
            links = "".join(f'<a href="/{tag}/{rest}/{i}">l{i}</a>' for i in range(n))
            return web.Response(
                status=status,
                text=f"<html><body><h1>{rest}</h1>{links}</body></html>",
                content_type="text/html",
            )
        finally:
            with self._lock:
                st.inflight -= 1
                if slot:
                    st.slot_inflight[slot] -= 1
                hit.end = time.monotonic()

    def start(self) -> "Site":
        ready = threading.Event()

        def run():
            loop = asyncio.new_event_loop()
            asyncio.set_event_loop(loop)
            app = web.Application(client_max_size=64 * 1024 * 1024)
            app.router.add_route("*", "/{tail:.*}", self._handler)
            runner = web.AppRunner(app, access_log=None)
            loop.run_until_complete(runner.setup())
            site = web.TCPSite(runner, "127.0.0.1", 0, backlog=1024)
            loop.run_until_complete(site.start())
            self.port = site._server.sockets[0].getsockname()[1]
            self._loop = loop
            ready.set()
            loop.run_forever()
            loop.run_until_complete(runner.cleanup())
            loop.close()

        self._thread = threading.Thread(target=run, daemon=True, name="scn-b-site")
        self._thread.start()
        assert ready.wait(10), "mock 站点启动超时"
        self.base = f"http://127.0.0.1:{self.port}"
        return self

    def stop(self) -> None:
        if self._loop is not None:
            self._loop.call_soon_threadsafe(self._loop.stop)
        if self._thread is not None:
            self._thread.join(10)

    # ---------------- 查询 ----------------
    def url(self, tag: str, path: str = "", host: str = "127.0.0.1", **query) -> str:
        qs = "&".join(f"{k}={v}" for k, v in query.items())
        return f"http://{host}:{self.port}/{tag}/{path}" + (f"?{qs}" if qs else "")

    def hits(self, tag: str) -> List[Hit]:
        with self._lock:
            return list(self._tags[tag].hits)

    def count(self, tag: str) -> int:
        with self._lock:
            return len(self._tags[tag].hits)

    def peak(self, tag: str) -> int:
        with self._lock:
            return self._tags[tag].peak

    def slot_peak(self, tag: str) -> Dict[str, int]:
        with self._lock:
            return dict(self._tags[tag].slot_peak)

    def paths(self, tag: str) -> List[str]:
        return [h.path for h in self.hits(tag)]


# ---------------- 运行爬虫 ----------------


@dataclass
class RunResult:
    crawler: Any
    reason: Optional[str]
    stats: Dict[str, Any]
    elapsed: float
    loop_errors: List[Dict[str, Any]]

    def stat(self, key: str, default: Any = 0) -> Any:
        return self.stats.get(key, default)


def make_settings(legacy: bool, extra: Optional[Dict[str, Any]] = None) -> dict:
    settings = dict(BASE_SETTINGS)
    settings["LEGACY_ENGINE"] = legacy
    settings.setdefault("QUEUE_TYPE", "memory")
    settings.setdefault("FILTER_CLASS", "crawlo.filters.memory_filter.MemoryFilter")
    if extra:
        settings.update(extra)
    return settings


def run_crawl(
    spider_cls,
    settings: Dict[str, Any],
    timeout: float = CRAWL_TIMEOUT,
    *,
    close_pools: bool = True,
) -> RunResult:
    """在新事件循环中运行一个爬虫；超时即失败（不挂死）。

    收集事件循环的未处理异常（"Task exception was never retrieved" 等），供用例断言。

    ``close_pools``：结束前在同一事件循环中关闭进程级共享 Redis 连接池。共享池按 URL 缓存、
    不区分事件循环，不关闭时同一进程中下一次 ``asyncio.run`` 的爬取会拿到绑定在已关闭循环上的
    连接（见 SCN-B-01）；这里默认关闭以隔离用例，SCN-B-01 的复现用例传 False。
    """
    from crawlo.crawler import CrawlerProcess
    from crawlo.settings.setting_manager import SettingManager

    loop_errors: List[Dict[str, Any]] = []

    async def go():
        loop = asyncio.get_running_loop()
        loop.set_exception_handler(lambda _loop, ctx: loop_errors.append(ctx))
        try:
            return await asyncio.wait_for(
                CrawlerProcess(SettingManager()).crawl(spider_cls, settings=settings),
                timeout,
            )
        finally:
            if close_pools:
                from crawlo.utils.redis import close_all_pools

                await close_all_pools()
            gc.collect()
            await asyncio.sleep(0)

    started = time.monotonic()
    crawler = asyncio.run(go())
    elapsed = time.monotonic() - started
    return RunResult(
        crawler=crawler,
        reason=getattr(crawler, "close_reason", None),
        stats=dict(getattr(crawler, "final_stats", None) or {}),
        elapsed=elapsed,
        loop_errors=loop_errors,
    )


def assert_clean(result: RunResult) -> None:
    """无未处理异常（事件循环异常处理器未被调用）"""
    msgs = [
        str(c.get("message")) + " " + repr(c.get("exception"))
        for c in result.loop_errors
    ]
    assert not msgs, f"事件循环出现未处理异常: {msgs}"


def _fake_response_middleware():
    from crawlo.http.response import Response
    from crawlo.middleware import BaseMiddleware

    class FakeResponseMiddleware(BaseMiddleware):
        """不走网络：在请求阶段最后一个位置直接构造 200 响应（用于万级规模的引擎 / 调度测试）"""

        @classmethod
        def create_instance(cls, crawler):
            return cls()

        def process_request(self, request, spider):
            body = request.meta.get("fake_body", b"<html><body>ok</body></html>")
            return Response(
                request.url,
                body=body,
                request=request,
                headers={"Content-Type": "text/html; charset=utf-8"},
            )

    return FakeResponseMiddleware


FakeResponseMiddleware = _fake_response_middleware()
FAKE_MW = {f"{__name__}.FakeResponseMiddleware": 50}


def rss_mb() -> float:
    import psutil

    return psutil.Process().memory_info().rss / 1024 / 1024


class RssSampler:
    """后台线程按间隔采样 RSS，记录峰值（MB）"""

    def __init__(self, interval: float = 0.05):
        self.interval = interval
        self.base = rss_mb()
        self.peak = self.base
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True)

    def _run(self):
        while not self._stop.is_set():
            self.peak = max(self.peak, rss_mb())
            self._stop.wait(self.interval)

    def __enter__(self):
        self._thread.start()
        return self

    def __exit__(self, *exc):
        self._stop.set()
        self._thread.join(5)
        self.peak = max(self.peak, rss_mb())

    @property
    def growth(self) -> float:
        return self.peak - self.base


# ---------------- 子进程 crawlo run ----------------


def repo_root() -> str:
    """被测 crawlo 包所在的仓库根目录（子进程 PYTHONPATH 指向它，而不是 venv 中的安装位置）"""
    import crawlo

    return os.path.dirname(os.path.dirname(os.path.abspath(crawlo.__file__)))


def make_project(root, pkg: str, spiders: Dict[str, str], settings_py: str = "") -> str:
    """在 root 下生成最小项目：crawlo.cfg + <pkg>/settings.py + <pkg>/spiders/<模块>.py"""
    import textwrap

    root = str(root)
    pkg_dir = os.path.join(root, pkg)
    os.makedirs(os.path.join(pkg_dir, "spiders"), exist_ok=True)
    with open(os.path.join(root, "crawlo.cfg"), "w", encoding="utf-8") as f:
        f.write(f"[settings]\ndefault = {pkg}.settings\n")
    with open(os.path.join(pkg_dir, "__init__.py"), "w", encoding="utf-8") as f:
        f.write("")
    with open(
        os.path.join(pkg_dir, "spiders", "__init__.py"), "w", encoding="utf-8"
    ) as f:
        f.write("")
    base_settings = textwrap.dedent(
        f"""
        PROJECT_NAME = {pkg!r}
        RUN_MODE = 'standalone'
        LOG_LEVEL = 'WARNING'
        LOG_FILE = None
        DOWNLOAD_DELAY = 0
        RANDOMNESS = False
        MAX_RETRY_TIMES = 0
        STATS_RECORD_DIR = None
        """
    )
    with open(os.path.join(pkg_dir, "settings.py"), "w", encoding="utf-8") as f:
        f.write(base_settings + textwrap.dedent(settings_py))
    for module, source in spiders.items():
        with open(
            os.path.join(pkg_dir, "spiders", f"{module}.py"), "w", encoding="utf-8"
        ) as f:
            f.write(textwrap.dedent(source))
    return root


def cli_env(extra: Optional[Dict[str, str]] = None) -> Dict[str, str]:
    env = {
        k: v
        for k, v in os.environ.items()
        if not k.startswith("CRAWLO_") and k not in ("PYTHONPATH",)
    }
    env["PYTHONPATH"] = repo_root()
    env["PYTHONUNBUFFERED"] = "1"
    env["COLUMNS"] = "200"
    if extra:
        env.update(extra)
    return env


def crawlo_cmd(*args: str) -> List[str]:
    import sys

    return [sys.executable, "-m", "crawlo.cli", "run", *args]


def crawlo_run(project: str, *args: str, env=None, timeout: float = 90):
    """同步运行 ``crawlo run ...``，返回 CompletedProcess（超时即失败）"""
    import subprocess

    return subprocess.run(
        crawlo_cmd(*args),
        cwd=project,
        env=cli_env(env),
        capture_output=True,
        text=True,
        timeout=timeout,
    )


def crawlo_popen(project: str, *args: str, env=None):
    import subprocess

    return subprocess.Popen(
        crawlo_cmd(*args),
        cwd=project,
        env=cli_env(env),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )


def parse_json_stdout(stdout: str) -> Dict[str, Any]:
    """``--json`` 的 stdout 应只有一个 JSON 对象"""
    import json

    return json.loads(stdout)


def read_events(path: str) -> List[Dict[str, Any]]:
    import json

    if not os.path.exists(path):
        return []
    with open(path, encoding="utf-8") as f:
        return [json.loads(line) for line in f if line.strip()]


def run_child(
    site: "Site",
    legacy: bool,
    settings: Dict[str, Any],
    *,
    n: int = 3,
    timeout: float = 8,
    kill_after: float = 14,
) -> Dict[str, Any]:
    """子进程中运行一次爬取；``kill_after`` 秒仍未结束视为挂死（返回 ``{"hung": True}``）"""
    import json
    import subprocess
    import sys

    tag = unique("child")
    spec = {
        "base": site.base,
        "tag": tag,
        "n": n,
        "legacy": legacy,
        "settings": settings,
        "timeout": timeout,
    }
    proc = subprocess.Popen(
        [sys.executable, "-m", "tests.scenarios.engine._scn_b_child", json.dumps(spec)],
        cwd=repo_root(),
        env=cli_env(),
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        text=True,
    )
    try:
        out, _ = proc.communicate(timeout=kill_after)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.communicate()
        return {"hung": True, "pages": site.count(tag)}
    line = next((x for x in out.splitlines() if x.startswith("RESULT ")), None)
    if line is None:
        return {"hung": False, "crashed": True, "returncode": proc.returncode}
    data = json.loads(line[len("RESULT ") :])
    data["hung"] = False
    return data


def free_port(start: int, end: int) -> int:
    for port in range(start, end):
        with socket.socket() as s:
            try:
                s.bind(("127.0.0.1", port))
            except OSError:
                continue
            return port
    raise RuntimeError(f"{start}-{end} 无空闲端口")
