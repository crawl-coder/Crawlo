# -*- coding: UTF-8 -*-
"""
定时任务（crawlo schedule）端到端场景测试的公共部件
====================================================

- ``Site``：本地 HTTP 站点（标准库 ThreadingHTTPServer，在测试进程的线程里运行），
  记录每个路径的访问次数；``/hook`` 记录 POST 内容（mock 通知 webhook）。
- ``make_project``：用 ``crawlo startproject`` 生成真实项目，写入场景爬虫 / 管道，
  改写 settings（Redis 端口改为临时端口，绝不探测 6379）。
- ``Daemon``：以子进程运行 ``crawlo schedule``，采集输出，发送信号，读取爬虫落盘的运行记录。
- ``RedisServer``：临时 redis-server（不持久化）。

端口只用 19400-19449。
"""

import json
import os
import shutil
import signal
import socket
import subprocess
import sys
import threading
import time
from collections import Counter
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Dict, List, Optional
from urllib.parse import parse_qs, urlparse

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", ".."))
PORT_RANGE = (19400, 19450)


def free_port(lo: int = PORT_RANGE[0], hi: int = PORT_RANGE[1], exclude=()) -> int:
    for port in range(lo, hi):
        if port in exclude:
            continue
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            try:
                s.bind(("127.0.0.1", port))
            except OSError:
                continue
            return port
    raise RuntimeError(f"{lo}-{hi} 没有空闲端口")


def closed_port(exclude=()) -> int:
    """一个当前无人监听的端口（用作"站点不可达" / auto 模式下 Redis 不可达）"""
    return free_port(19440, 19450, exclude=exclude)


# --------------------------------------------------------------------------- #
# 本地站点
# --------------------------------------------------------------------------- #


class Site:
    """路由：

    - ``/list/<tag>?n=N``：列表页，链接到 ``/item/<tag>/<i>``（i < N）
    - ``/item/<tag>/<i>``：详情页
    - ``/slow/<tag>?d=<毫秒>``：延迟响应
    - ``/fail/<tag>``：500
    - ``/hook/<tag>``：POST，记录请求体（mock webhook）
    """

    def __init__(self):
        self.port = None
        self.counts: Counter = Counter()
        self.hooks: List[dict] = []
        self._lock = threading.Lock()
        self._server = None

    def start(self) -> "Site":
        site = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *a):  # 静默
                pass

            def _send(self, code: int, body: bytes, ctype="text/html; charset=utf-8"):
                self.send_response(code)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):
                u = urlparse(self.path)
                q = parse_qs(u.query)
                parts = [p for p in u.path.split("/") if p]
                with site._lock:
                    site.counts[u.path] += 1
                if parts[:1] == ["list"] and len(parts) == 2:
                    n = int(q.get("n", ["5"])[0])
                    links = "".join(
                        f"<a class='it' href='/item/{parts[1]}/{i}'>i{i}</a>"
                        for i in range(n)
                    )
                    return self._send(
                        200,
                        f"<html><title>list</title><body>{links}</body></html>".encode(),
                    )
                if parts[:1] == ["item"]:
                    return self._send(
                        200,
                        f"<html><title>{u.path}</title><body>ok</body></html>".encode(),
                    )
                if parts[:1] == ["slow"]:
                    time.sleep(int(q.get("d", ["1000"])[0]) / 1000.0)
                    return self._send(200, b"<html><title>slow</title></html>")
                if parts[:1] == ["fail"]:
                    return self._send(500, b"fail")
                return self._send(404, b"nf")

            def do_POST(self):
                u = urlparse(self.path)
                length = int(self.headers.get("Content-Length") or 0)
                body = self.rfile.read(length) if length else b""
                with site._lock:
                    site.counts[u.path] += 1
                    try:
                        payload = json.loads(body or b"{}")
                    except ValueError:
                        payload = {"raw": body.decode("utf-8", "replace")}
                    site.hooks.append({"path": u.path, "body": payload})
                return self._send(
                    200, b'{"errcode":0,"errmsg":"ok","code":0}', "application/json"
                )

        self.port = free_port()
        self._server = ThreadingHTTPServer(("127.0.0.1", self.port), Handler)
        self._server.daemon_threads = True
        threading.Thread(target=self._server.serve_forever, daemon=True).start()
        return self

    def stop(self):
        if self._server:
            self._server.shutdown()
            self._server.server_close()

    @property
    def base(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    def count(self, prefix: str) -> int:
        with self._lock:
            return sum(v for k, v in self.counts.items() if k.startswith(prefix))

    def hooks_for(self, prefix: str) -> List[dict]:
        with self._lock:
            return [h for h in self.hooks if h["path"].startswith(prefix)]


# --------------------------------------------------------------------------- #
# 临时 Redis
# --------------------------------------------------------------------------- #


class RedisServer:
    def __init__(self, workdir: str, exclude=()):
        self.exe = shutil.which("redis-server")
        self.port = None
        self.workdir = workdir
        self.exclude = exclude

    def start(self) -> "RedisServer":
        if not self.exe:
            raise RuntimeError("未找到 redis-server")
        self.port = free_port(exclude=self.exclude)
        os.makedirs(self.workdir, exist_ok=True)
        subprocess.run(
            [
                self.exe,
                "--port",
                str(self.port),
                "--bind",
                "127.0.0.1",
                "--save",
                "",
                "--appendonly",
                "no",
                "--daemonize",
                "yes",
                "--dir",
                self.workdir,
                "--pidfile",
                os.path.join(self.workdir, f"redis_{self.port}.pid"),
            ],
            check=True,
            stdout=subprocess.DEVNULL,
        )
        for _ in range(50):
            try:
                with socket.create_connection(("127.0.0.1", self.port), timeout=0.2):
                    return self
            except OSError:
                time.sleep(0.1)
        raise RuntimeError("redis-server 未能启动")

    def cli(self, *args: str) -> str:
        out = subprocess.run(
            ["redis-cli", "-p", str(self.port), *args], capture_output=True, text=True
        )
        return out.stdout.strip()

    def stop(self):
        if self.port:
            subprocess.run(
                ["redis-cli", "-p", str(self.port), "shutdown", "nosave"],
                capture_output=True,
            )
            self.port = None


# --------------------------------------------------------------------------- #
# 项目生成
# --------------------------------------------------------------------------- #

SPIDERS_PY = r'''
import json, os, threading, time, uuid

from crawlo import Request, Spider

try:
    import psutil
except ImportError:  # pragma: no cover
    psutil = None


def _out(settings):
    d = settings.get('SCN_OUT_DIR')
    os.makedirs(d, exist_ok=True)
    return d


def _append(path, rec):
    with open(path, 'a', encoding='utf-8') as f:
        f.write(json.dumps(rec, ensure_ascii=False, default=str) + '\n')


class _Base(Spider):
    name = '_scn_base'
    custom_settings = {}

    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        self.run_id = uuid.uuid4().hex[:8]
        self.t0 = time.time()

    @property
    def site(self):
        return self.crawler.settings.get('SCN_SITE')

    async def parse_item(self, response):
        yield {'url': response.url, 'run': self.run_id}

    async def spider_closed(self):
        st = self.crawler.stats.get_stats() if self.crawler and self.crawler.stats else {}
        engine = getattr(self.crawler, 'engine', None)
        rec = {
            'spider': self.name, 'run': self.run_id, 't0': self.t0, 't1': time.time(),
            'reason': getattr(engine, 'close_reason', None),
            'job': self.crawler.settings.get('SCN_JOB'),
            'stats': {k: v for k, v in st.items() if isinstance(v, (int, float, str))},
            'threads': threading.active_count(),
            'thread_names': sorted(t.name for t in threading.enumerate()),
        }
        if psutil:
            p = psutil.Process()
            rec['fds'] = p.num_fds()
            rec['rss_mb'] = round(p.memory_info().rss / 1048576, 1)
            rec['conns'] = len(p.net_connections(kind='tcp'))
        _append(os.path.join(_out(self.crawler.settings), 'runs.jsonl'), rec)


class PagesA(_Base):
    """列表页 + N 个详情页（详情页走默认去重）"""
    name = 'pages_a'
    tag = 'a'
    n = 5

    def start_requests(self):
        yield Request(f'{self.site}/list/{self.tag}?n={self.n}', callback=self.parse, dont_filter=True)

    async def parse(self, response):
        for href in response.css('a.it::attr(href)').getall():
            yield response.follow(href, callback=self.parse_item)


class PagesB(PagesA):
    name = 'pages_b'
    tag = 'b'
    n = 3


class Slow(_Base):
    """单个慢请求，时长由 SCN_SLOW_MS 决定"""
    name = 'slow'

    def start_requests(self):
        d = self.crawler.settings.get_int('SCN_SLOW_MS', 8000)
        yield Request(f'{self.site}/slow/s?d={d}&r={uuid.uuid4().hex}', callback=self.parse_item, dont_filter=True)


class Slow2(Slow):
    name = 'slow2'


class SlowMany(_Base):
    """SCN_SLOW_N 个慢请求（CONCURRENCY=1 时其余请求在 Limiter / 并发槽前等待）"""
    name = 'slow_many'

    def start_requests(self):
        d = self.crawler.settings.get_int('SCN_SLOW_MS', 8000)
        for i in range(self.crawler.settings.get_int('SCN_SLOW_N', 3)):
            yield Request(f'{self.site}/slow/m{i}?d={d}&r={uuid.uuid4().hex}', callback=self.parse_item, dont_filter=True)


class Slow3(Slow):
    name = 'slow3'


class Boom(_Base):
    """start_requests 直接抛错"""
    name = 'boom'

    def start_requests(self):
        _append(os.path.join(_out(self.crawler.settings), 'boom_calls.jsonl'), {'t': time.time()})
        raise RuntimeError('boom in start_requests')


class ParseErr(_Base):
    """回调抛错"""
    name = 'parse_err'

    def start_requests(self):
        yield Request(f'{self.site}/item/pe/0', callback=self.parse, dont_filter=True)

    async def parse(self, response):
        raise ValueError('parse error')


class Unreach(_Base):
    """站点不可达（SCN_DEAD_URL 指向无人监听的端口）"""
    name = 'unreach'

    def start_requests(self):
        yield Request(self.crawler.settings.get('SCN_DEAD_URL'), callback=self.parse_item, dont_filter=True)


class Notify(_Base):
    """爬虫级通知配置（STAB-10）：custom_settings 打开通知，webhook 指向本地 mock"""
    name = 'notify'
    custom_settings = {
        'NOTIFICATION_ENABLED': True,
        'NOTIFICATION_CHANNELS': ['dingtalk'],
        'DINGTALK_WEBHOOK': '__HOOK__/notify',
    }

    async def start_requests(self):
        from crawlo.extensions.notifications import ChannelType, async_send_crawler_status

        resp = await async_send_crawler_status(f'{self.name} 启动', self.run_id, channel=ChannelType.DINGTALK)
        _append(os.path.join(_out(self.crawler.settings), 'notify.jsonl'),
                {'spider': self.name, 'run': self.run_id, 'success': getattr(resp, 'success', None),
                 'sent': getattr(resp, 'sent_count', None), 'msg': getattr(resp, 'message', None)})
        yield Request(f'{self.site}/item/{self.name}/0', callback=self.parse_item, dont_filter=True)


class Notify2(Notify):
    name = 'notify2'
    custom_settings = {
        'NOTIFICATION_ENABLED': True,
        'NOTIFICATION_CHANNELS': ['dingtalk'],
        'DINGTALK_WEBHOOK': '__HOOK__/notify2',
    }


class NotifyOff(Notify):
    """不配置通知：项目 settings 未启用通知，应发不出去"""
    name = 'notify_off'
    custom_settings = {}
'''

PIPELINE_PY = r'''
import json, os


class JsonlPipeline:
    @classmethod
    def from_crawler(cls, crawler):
        return cls(crawler.settings.get('SCN_OUT_DIR'))

    def __init__(self, out):
        self.out = out
        os.makedirs(out, exist_ok=True)

    async def process_item(self, item, spider):
        with open(os.path.join(self.out, f'{spider.name}.jsonl'), 'a', encoding='utf-8') as f:
            f.write(json.dumps(dict(item), ensure_ascii=False) + '\n')
        return item
'''


def cli_env(extra: Optional[Dict[str, str]] = None) -> Dict[str, str]:
    env = dict(os.environ)
    env["PYTHONPATH"] = REPO_ROOT + os.pathsep + env.get("PYTHONPATH", "")
    env["PYTHONUNBUFFERED"] = "1"
    env.pop("CRAWLO_MODE", None)
    env.update(extra or {})
    return env


def crawlo_cmd(*args: str) -> List[str]:
    return [sys.executable, "-m", "crawlo.cli", *args]


def make_project(
    parent: str,
    name: str,
    site: Site,
    redis_port: int,
    settings_extra: str = "",
    mode: str = "auto",
    cron_enabled: bool = True,
) -> str:
    """用 crawlo startproject 生成项目并写入场景爬虫。

    redis_port：auto 模式探测的 Redis 端口（传一个无人监听的端口即退化为单机内存模式）。
    mode：auto | standalone（standalone 时改用 CrawloConfig.standalone）。
    """
    os.makedirs(parent, exist_ok=True)
    root = os.path.join(parent, name)
    if os.path.exists(root):
        shutil.rmtree(root)
    r = subprocess.run(
        crawlo_cmd("startproject", name),
        cwd=parent,
        env=cli_env(),
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert r.returncode == 0, r.stdout + r.stderr
    pkg = os.path.join(root, name)
    sp = os.path.join(pkg, "settings.py")
    with open(sp, encoding="utf-8") as f:
        text = f.read()
    # 绝不探测 6379：先改端口
    assert "redis_port=6379" in text, "startproject 模板变化：找不到 redis_port=6379"
    text = text.replace("redis_port=6379", f"redis_port={redis_port}")
    if mode == "standalone":
        text = text.replace("CrawloConfig.auto(", "CrawloConfig.standalone(")
        text = text.replace(
            f"    redis_host='127.0.0.1',\n    redis_port={redis_port},\n"
            "    redis_password='',\n    redis_db=0,\n",
            "",
        )
    out_dir = os.path.join(root, "out")
    text += (
        "\n\n# ---- 场景测试追加 ----\n"
        f"SCN_SITE = {site.base!r}\n"
        f"SCN_OUT_DIR = {out_dir!r}\n"
        f"SCN_DEAD_URL = 'http://127.0.0.1:{closed_port(exclude=(redis_port, site.port))}/dead'\n"
        f"PIPELINES = {{'{name}.scn_pipeline.JsonlPipeline': 300}}\n"
        "DOWNLOAD_DELAY = 0\n"
        "RANDOMNESS = False\n"
        "STATS_DUMP = False\n"
        + ("CRON_ENABLED = True\n" if cron_enabled else "")
        + "CRON_RESOURCE_MONITOR_ENABLED = False\n"
        + settings_extra
    )
    with open(sp, "w", encoding="utf-8") as f:
        f.write(text)
    with open(
        os.path.join(pkg, "spiders", "scn_spiders.py"), "w", encoding="utf-8"
    ) as f:
        f.write(SPIDERS_PY.replace("__HOOK__", f"{site.base}/hook/dingtalk"))
    with open(os.path.join(pkg, "scn_pipeline.py"), "w", encoding="utf-8") as f:
        f.write(PIPELINE_PY)
    return root


# --------------------------------------------------------------------------- #
# 守护进程
# --------------------------------------------------------------------------- #


class Daemon:
    def __init__(self, project: str, args=("schedule",), env=None):
        self.project = project
        self.log_path = os.path.join(project, "daemon.out")
        self._f = open(self.log_path, "w", encoding="utf-8")
        self.proc = subprocess.Popen(
            crawlo_cmd(*args),
            cwd=project,
            env=cli_env(env),
            stdout=self._f,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )
        self.started = time.time()

    @property
    def pid(self) -> int:
        return self.proc.pid

    def output(self) -> str:
        if not self._f.closed:
            self._f.flush()
        with open(self.log_path, encoding="utf-8", errors="replace") as f:
            return f.read()

    def project_log(self) -> str:
        p = os.path.join(self.project, "logs")
        out = []
        if os.path.isdir(p):
            for fn in sorted(os.listdir(p)):
                with open(os.path.join(p, fn), encoding="utf-8", errors="replace") as f:
                    out.append(f.read())
        return "\n".join(out)

    def runs(self, spider: Optional[str] = None) -> List[dict]:
        path = os.path.join(self.project, "out", "runs.jsonl")
        if not os.path.exists(path):
            return []
        with open(path, encoding="utf-8") as f:
            recs = [json.loads(line) for line in f if line.strip()]
        return [r for r in recs if spider is None or r["spider"] == spider]

    def items(self, spider: str) -> List[dict]:
        path = os.path.join(self.project, "out", f"{spider}.jsonl")
        if not os.path.exists(path):
            return []
        with open(path, encoding="utf-8") as f:
            return [json.loads(line) for line in f if line.strip()]

    def wait_for(self, cond, timeout: float, step: float = 0.2) -> bool:
        end = time.time() + timeout
        while time.time() < end:
            if cond():
                return True
            if self.proc.poll() is not None:
                return bool(cond())
            time.sleep(step)
        return bool(cond())

    def signal(self, sig=signal.SIGTERM):
        if self.proc.poll() is None:
            os.kill(self.proc.pid, sig)

    def wait_exit(self, timeout: float) -> Optional[int]:
        try:
            return self.proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            return None

    def children(self) -> List[int]:
        try:
            import psutil

            return [
                c.pid for c in psutil.Process(self.proc.pid).children(recursive=True)
            ]
        except Exception:
            return []

    def kill(self):
        if self.proc.poll() is None:
            try:
                os.killpg(self.proc.pid, signal.SIGKILL)
            except OSError:
                pass
            self.proc.wait(timeout=10)
        self._f.close()
