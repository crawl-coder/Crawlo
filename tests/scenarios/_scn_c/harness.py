# -*- coding: UTF-8 -*-
"""
SCN-C（分布式与极限规模）场景测试的公共设施
==========================================

- :class:`RedisServer`：临时 redis-server（不持久化，端口 19380-19389），用完关闭；
- :class:`MockSite`：子进程启动 :mod:`mock_site`，合并各进程的 URL 计数；
- :func:`make_project`：在临时目录生成最小 Crawlo 项目（crawlo.cfg + settings + ``scn`` 爬虫）；
- :class:`Worker`：``crawlo run scn --json`` 子进程（分布式 worker / 单机运行），可 kill -9；
- :class:`ProcSampler`：psutil 采样子进程 RSS / FD / 线程数曲线。

所有端口限定在 19300-19399；临时产物默认放 ``$SCN_C_TMP``（缺省为系统临时目录下 ``crawlo_scn_c``）。
"""

from __future__ import annotations

import json
import os
import shutil
import signal
import socket
import subprocess  # nosec B404 - 测试需要启动 redis-server / mock 站点 / worker 子进程
import sys
import tempfile
import threading
import time
import uuid
from collections import Counter
from collections.abc import Iterable
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
REPO_ROOT = HERE.parents[2]
PYTHON = sys.executable
TMP_ROOT = Path(
    os.environ.get("SCN_C_TMP") or Path(tempfile.gettempdir()) / "crawlo_scn_c"
)

REDIS_PORTS = range(19380, 19390)
SITE_PORTS = range(19310, 19330)
CLI = "import sys; from crawlo.cli import main; sys.exit(main())"


def port_free(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            s.bind(("127.0.0.1", port))
        except OSError:
            return False
    return True


def pick_port(ports: Iterable[int]) -> int:
    for port in ports:
        if port_free(port):
            return port
    raise RuntimeError(f"no free port in {ports}")


def wait_port(port: int, timeout: float = 15.0) -> None:
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=0.5):
                return
        except OSError:
            time.sleep(0.1)
    raise TimeoutError(f"port {port} not ready")


def new_workdir(tag: str) -> Path:
    path = TMP_ROOT / f"{tag}_{uuid.uuid4().hex[:6]}"
    path.mkdir(parents=True, exist_ok=True)
    return path


def child_env(extra: dict[str, str] | None = None) -> dict[str, str]:
    env = dict(os.environ)
    # 子进程使用当前工作树的 crawlo（而不是 venv 里 editable 安装指向的路径）
    env["PYTHONPATH"] = os.pathsep.join(
        [str(REPO_ROOT)] + [p for p in env.get("PYTHONPATH", "").split(os.pathsep) if p]
    )
    env.pop("CRAWLO_REDIS_URL", None)
    env.pop("REDIS_URL", None)
    env.pop("CRAWLO_MODE", None)
    env["PYTHONUNBUFFERED"] = "1"
    if extra:
        env.update(extra)
    return env


# ---------------------------------------------------------------------------
# Redis
# ---------------------------------------------------------------------------


class RedisServer:
    """临时 redis-server；``restart(keep_data=...)`` 模拟重启（保留数据用 RDB 快照）"""

    def __init__(self, port: int | None = None, workdir: Path | None = None):
        self.port = port or pick_port(REDIS_PORTS)
        self.workdir = workdir or new_workdir(f"redis{self.port}")
        self.proc: subprocess.Popen | None = None

    @property
    def url(self) -> str:
        return f"redis://127.0.0.1:{self.port}/0"

    def start(self) -> RedisServer:
        if not shutil.which("redis-server"):
            raise RuntimeError("redis-server not found")
        self.proc = subprocess.Popen(  # nosec B603 B607
            [
                "redis-server",
                "--port",
                str(self.port),
                "--bind",
                "127.0.0.1",
                "--save",
                "",
                "--appendonly",
                "no",
                "--dir",
                str(self.workdir),
                "--dbfilename",
                "dump.rdb",
                "--maxclients",
                "10000",
            ],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        deadline = time.time() + 10
        while time.time() < deadline:
            try:
                if self.client().ping():
                    return self
            except Exception:
                time.sleep(0.1)
        raise TimeoutError("redis-server not ready")

    def client(self):
        import redis

        return redis.Redis.from_url(self.url, socket_connect_timeout=2)

    def stop(self, keep_data: bool = False) -> None:
        """停止 Redis。``keep_data`` 时用 ``SHUTDOWN SAVE``（优雅关闭：已确认的写入全部落盘，
        重启后数据完整）；否则直接 kill 并删除快照（数据全部丢失）。"""
        if self.proc is None:
            return
        if keep_data:
            try:
                self.client().shutdown(save=True)
            except Exception:  # nosec B110 - SHUTDOWN 成功时连接被断开
                pass
            try:
                self.proc.wait(timeout=20)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait(timeout=10)
        else:
            self.proc.kill()
            self.proc.wait(timeout=10)
            try:
                (self.workdir / "dump.rdb").unlink()
            except OSError:
                pass
        self.proc = None

    def freeze(self) -> None:
        """SIGSTOP：进程冻结（模拟网络分区 / Redis 卡死，数据不丢）"""
        assert self.proc is not None
        os.kill(self.proc.pid, signal.SIGSTOP)

    def unfreeze(self) -> None:
        assert self.proc is not None
        os.kill(self.proc.pid, signal.SIGCONT)

    def restart(self, keep_data: bool, down_seconds: float = 0.0) -> None:
        self.stop(keep_data=keep_data)
        time.sleep(down_seconds)
        self.start()

    def __enter__(self):
        return self.start()

    def __exit__(self, *exc):
        self.stop()
        shutil.rmtree(self.workdir, ignore_errors=True)


def ns_keys(redis_client, project: str) -> list[str]:
    return sorted(
        k.decode() if isinstance(k, bytes) else k
        for k in redis_client.scan_iter(match=f"crawlo:{project}*", count=1000)
    )


# ---------------------------------------------------------------------------
# Mock 站点
# ---------------------------------------------------------------------------


class MockSite:
    def __init__(self, procs: int = 1, port: int | None = None):
        self.port = port or pick_port(SITE_PORTS)
        self.procs = procs
        self.state_dir = new_workdir(f"site{self.port}")
        self.proc: subprocess.Popen | None = None

    @property
    def base(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    def start(self) -> MockSite:
        self.proc = subprocess.Popen(  # nosec B603
            [
                PYTHON,
                str(HERE / "mock_site.py"),
                "--port",
                str(self.port),
                "--state-dir",
                str(self.state_dir),
                "--procs",
                str(self.procs),
            ],
            env=child_env(),
            stdout=subprocess.DEVNULL,
            stderr=open(self.state_dir / "site.log", "w"),
        )
        wait_port(self.port)
        return self

    def stop(self) -> None:
        if self.proc is not None and self.proc.poll() is None:
            self.proc.send_signal(signal.SIGTERM)
            try:
                self.proc.wait(timeout=20)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait()
        self.proc = None

    def snapshot(self) -> dict[str, Any]:
        """合并各进程的计数文件（运行中读取有约 1 秒滞后）"""
        counts: Counter = Counter()
        rl_times: list[float] = []
        max_inflight = 0
        hosts = 0
        for path in self.state_dir.glob("counts.*.json"):
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            counts.update(data.get("counts", {}))
            rl_times.extend(data.get("rl_times", []))
            max_inflight += int(data.get("max_inflight", 0))
            hosts += int(data.get("hosts", 0))
        return {
            "counts": counts,
            "rl_times": sorted(rl_times),
            "max_inflight": max_inflight,
            "hosts": hosts,
        }

    def counts(self, settle: bool = True) -> Counter:
        """URL 计数；``settle`` 时先等一个落盘周期（mock 站点约每秒写一次计数文件）"""
        if settle:
            time.sleep(1.3)
        return self.snapshot()["counts"]

    def rl_times(self, settle: bool = True) -> list[float]:
        """``/rl/`` 路由的请求时间戳（已排序）"""
        if settle:
            time.sleep(1.3)
        return self.snapshot()["rl_times"]

    def total(self, prefix: str = "") -> int:
        """运行中的近似请求总数（不等落盘）"""
        counts = self.snapshot()["counts"]
        return sum(v for k, v in counts.items() if k.startswith(prefix))

    def __enter__(self):
        return self.start()

    def __exit__(self, *exc):
        self.stop()
        shutil.rmtree(self.state_dir, ignore_errors=True)


def tree_paths(n: int, f: int, extra: str = "") -> list[str]:
    """树形站点全部页面的路径（与 mock_site 的 /t 路由生成方式一致）"""
    return [f"/t/{i}?n={n}&f={f}{extra}" for i in range(n)]


# ---------------------------------------------------------------------------
# 临时项目
# ---------------------------------------------------------------------------

BASE_SETTINGS: dict[str, Any] = {
    "LOG_LEVEL": "INFO",
    "DOWNLOAD_DELAY": 0,
    "RANDOMNESS": False,
    "STATS_DUMP": False,
    "DOWNLOADER": "crawlo.downloader.AioHttpDownloader",
    "DOWNLOAD_TIMEOUT": 15,
    "MAX_RETRY_TIMES": 2,
}


def make_project(
    workdir: Path,
    settings: dict[str, Any] | None = None,
    package: str = "scnproj",
) -> Path:
    """生成 ``<workdir>/proj``：crawlo.cfg、``<package>.settings``、``<package>.spiders.scn``"""
    root = workdir / "proj"
    pkg = root / package
    (pkg / "spiders").mkdir(parents=True, exist_ok=True)
    (root / "crawlo.cfg").write_text(
        f"[settings]\ndefault = {package}.settings\n", encoding="utf-8"
    )
    (pkg / "__init__.py").write_text("", encoding="utf-8")
    (pkg / "spiders" / "__init__.py").write_text("", encoding="utf-8")
    shutil.copy(HERE / "scn_spider.py", pkg / "spiders" / "scn.py")
    merged = dict(BASE_SETTINGS)
    merged["SPIDER_MODULES"] = [f"{package}.spiders"]
    merged.update(settings or {})
    lines = ["# 由 SCN-C 场景测试生成"]
    lines += [f"{k} = {v!r}" for k, v in merged.items()]
    (pkg / "settings.py").write_text("\n".join(lines) + "\n", encoding="utf-8")
    return root


def dist_settings(project: str, redis_url: str, **overrides: Any) -> dict[str, Any]:
    """分布式 worker 的公共配置（短心跳 / 短空闲，便于测试快速收敛）"""
    settings: dict[str, Any] = {
        "RUN_MODE": "distributed",
        "QUEUE_TYPE": "redis_stream",
        "PROJECT_NAME": project,
        "REDIS_URL": redis_url,
        "DISTRIBUTED_WORKER_IDLE_TIMEOUT": 6,
        "CLUSTER_CONTROL_POLL_INTERVAL": 1.0,
        "CLUSTER_HEARTBEAT_INTERVAL": 2,
        "CLUSTER_WORKER_TIMEOUT": 8,
        "CLUSTER_FAILOVER_CHECK_INTERVAL": 2,
        "DISTRIBUTED_IDLE_XCLAIM_SCAN_INTERVAL": 2,
        "DISTRIBUTED_IDLE_XCLAIM_MIN_IDLE": 10,
        "CONCURRENCY": 8,
    }
    settings.update(overrides)
    return settings


# ---------------------------------------------------------------------------
# Worker 子进程
# ---------------------------------------------------------------------------


class Worker:
    """``crawlo run scn --json`` 子进程"""

    def __init__(
        self,
        project_dir: Path,
        conf: dict[str, Any],
        *,
        name: str = "w",
        mode: str | None = "distributed",
        sets: dict[str, Any] | None = None,
        extra_args: list[str] | None = None,
        env: dict[str, str] | None = None,
    ):
        self.project_dir = project_dir
        self.name = name
        self.log_dir = project_dir.parent / "logs"
        self.log_dir.mkdir(exist_ok=True)
        self.stdout_path = self.log_dir / f"{name}.out"
        self.stderr_path = self.log_dir / f"{name}.err"
        args = [PYTHON, "-c", CLI, "run", "scn", "--json"]
        if mode:
            args += ["--mode", mode]
        for key, value in (sets or {}).items():
            args += ["-s", f"{key}={value!r}"]
        args += extra_args or []
        self.args = args
        self.env = child_env({"SCN_CONF": json.dumps(conf), **(env or {})})
        self.proc: subprocess.Popen | None = None
        self.started_at = 0.0
        self.ended_at = 0.0

    def start(self) -> Worker:
        self._out = open(self.stdout_path, "w")
        self._err = open(self.stderr_path, "w")
        self.started_at = time.time()
        self.proc = subprocess.Popen(  # nosec B603
            self.args,
            cwd=self.project_dir,
            env=self.env,
            stdout=self._out,
            stderr=self._err,
            start_new_session=True,
        )
        return self

    @property
    def pid(self) -> int:
        assert self.proc is not None
        return self.proc.pid

    def alive(self) -> bool:
        return self.proc is not None and self.proc.poll() is None

    def kill9(self) -> None:
        if self.alive():
            os.kill(self.pid, signal.SIGKILL)
            self.proc.wait()
            self.ended_at = time.time()

    def wait(self, timeout: float) -> int:
        assert self.proc is not None
        try:
            code = self.proc.wait(timeout=timeout)
        finally:
            if self.ended_at == 0.0:
                self.ended_at = time.time()
            self._out.close()
            self._err.close()
        return code

    def terminate(self) -> None:
        if self.alive():
            try:
                os.killpg(self.pid, signal.SIGKILL)
            except OSError:
                pass
            self.proc.wait()

    def result(self) -> dict[str, Any]:
        """--json 输出（stdout 只有一个 JSON 对象）；没有时返回 {}"""
        try:
            text = self.stdout_path.read_text(encoding="utf-8").strip()
        except OSError:
            return {}
        if not text:
            return {}
        try:
            return json.loads(text)
        except ValueError:
            start = text.rfind("\n{")
            try:
                return json.loads(text[start + 1 :] if start >= 0 else text)
            except ValueError:
                return {"_raw": text[-2000:]}

    def stderr(self) -> str:
        try:
            return self.stderr_path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            return ""

    def describe(self) -> str:
        res = self.result()
        tail = self.stderr()[-3000:]
        code = self.proc.returncode if self.proc else None
        return (
            f"[{self.name}] code={code} reason={res.get('reason')} stderr tail:\n{tail}"
        )


def wait_all(workers: list[Worker], timeout: float) -> list[int]:
    deadline = time.time() + timeout
    codes = []
    try:
        for w in workers:
            codes.append(w.wait(max(1.0, deadline - time.time())))
    except subprocess.TimeoutExpired:
        for w in workers:
            w.terminate()
        raise
    return codes


def stop_all(workers: list[Worker]) -> None:
    for w in workers:
        w.terminate()


def parsed_urls(out_dir: Path) -> Counter:
    """各 worker 解析过的 URL（行缓冲写入，含被 kill 的 worker 已写入的部分）"""
    counter: Counter = Counter()
    for path in out_dir.glob("parsed.*.txt"):
        with path.open(encoding="utf-8") as f:
            counter.update(line.strip() for line in f if line.strip())
    return counter


def per_worker_parsed(out_dir: Path) -> dict[int, int]:
    result = {}
    for path in out_dir.glob("parsed.*.txt"):
        pid = int(path.name.split(".")[1])
        with path.open(encoding="utf-8") as f:
            result[pid] = sum(1 for _ in f)
    return result


def closed_info(out_dir: Path) -> list[dict[str, Any]]:
    infos = []
    for path in out_dir.glob("closed.*.json"):
        try:
            infos.append(json.loads(path.read_text(encoding="utf-8")))
        except (OSError, ValueError):
            continue
    return infos


def wait_until(predicate, timeout: float, interval: float = 0.2) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        if predicate():
            return True
        time.sleep(interval)
    return False


# ---------------------------------------------------------------------------
# 资源采样
# ---------------------------------------------------------------------------


class ProcSampler:
    """后台线程按间隔采样一组进程（含子进程）的 RSS / FD / 线程数 / TCP 连接数"""

    def __init__(self, pids_fn, interval: float = 0.5):
        self.pids_fn = pids_fn
        self.interval = interval
        self.points: list[dict[str, Any]] = []
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True)
        self.t0 = time.time()

    def _run(self) -> None:
        import psutil

        while not self._stop.is_set():
            point: dict[str, Any] = {"t": round(time.time() - self.t0, 2), "procs": {}}
            for pid in self.pids_fn():
                try:
                    p = psutil.Process(pid)
                    with p.oneshot():
                        point["procs"][pid] = {
                            "rss_mb": round(p.memory_info().rss / 1048576, 1),
                            "fds": p.num_fds(),
                            "threads": p.num_threads(),
                        }
                except Exception:  # nosec B112
                    continue
            self.points.append(point)
            self._stop.wait(self.interval)

    def start(self) -> ProcSampler:
        self._thread.start()
        return self

    def stop(self) -> None:
        self._stop.set()
        self._thread.join(timeout=5)

    def summary(self) -> dict[str, Any]:
        per: dict[int, dict[str, Any]] = {}
        for point in self.points:
            for pid, v in point["procs"].items():
                s = per.setdefault(
                    pid, {"rss_peak_mb": 0.0, "fd_peak": 0, "rss_series": []}
                )
                s["rss_peak_mb"] = max(s["rss_peak_mb"], v["rss_mb"])
                s["fd_peak"] = max(s["fd_peak"], v["fds"])
                s["rss_series"].append((point["t"], v["rss_mb"]))
                s["rss_last_mb"] = v["rss_mb"]
                s["fd_last"] = v["fds"]
        for s in per.values():
            series = s.pop("rss_series")
            # 曲线压缩为约 20 个点
            step = max(1, len(series) // 20)
            s["rss_curve"] = series[::step]
        return per


def slope(points: list[tuple]) -> float:
    n = len(points)
    if n < 2:
        return 0.0
    mx = sum(x for x, _ in points) / n
    my = sum(y for _, y in points) / n
    den = sum((x - mx) ** 2 for x, _ in points)
    return 0.0 if den == 0 else sum((x - mx) * (y - my) for x, y in points) / den


def write_report(name: str, data: dict[str, Any]) -> Path:
    """极限测试结果写到 ``$SCN_C_TMP/reports/<name>.json`` 便于汇总"""
    path = TMP_ROOT / "reports" / f"{name}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(data, ensure_ascii=False, indent=2, default=str), encoding="utf-8"
    )
    return path


def run_cli(args: list[str], timeout: float = 60, stdin: str | None = None):
    """运行 ``crawlo <args>``（当前工作树的 crawlo），返回 CompletedProcess"""
    TMP_ROOT.mkdir(parents=True, exist_ok=True)
    return subprocess.run(  # nosec B603
        [PYTHON, "-c", CLI, *args],
        env=child_env(),
        input=stdin,
        capture_output=True,
        text=True,
        timeout=timeout,
        cwd=str(TMP_ROOT),
    )


def run_inproc(
    conf: dict[str, Any],
    settings: dict[str, Any],
    name: str,
    timeout: float = 900,
    nofile: int = 0,
) -> dict[str, Any]:
    """子进程运行 :mod:`run_inproc`（单机一次爬取 + 资源采样），返回报告 dict；
    ``nofile`` 非 0 时把爬虫进程的 FD 软限制调到该值（mock 站点不受影响）"""
    report = TMP_ROOT / "reports" / f"{name}.inproc.json"
    report.parent.mkdir(parents=True, exist_ok=True)
    log = TMP_ROOT / "reports" / f"{name}.inproc.log"
    with open(log, "w") as f:
        proc = subprocess.run(  # nosec B603
            [
                PYTHON,
                str(HERE / "run_inproc.py"),
                "--conf",
                json.dumps(conf),
                "--settings",
                json.dumps(settings),
                "--report",
                str(report),
                "--nofile",
                str(nofile),
            ],
            env=child_env(),
            stdout=subprocess.DEVNULL,
            stderr=f,
            timeout=timeout,
            cwd=str(TMP_ROOT),
        )
    if proc.returncode != 0 or not report.exists():
        tail = log.read_text(encoding="utf-8", errors="replace")[-3000:]
        raise AssertionError(f"run_inproc failed ({proc.returncode}):\n{tail}")
    return json.loads(report.read_text(encoding="utf-8"))
