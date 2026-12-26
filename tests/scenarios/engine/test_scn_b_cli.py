"""SCN-B 生命周期与 ``crawlo run``（子进程）：退出码、``--json`` 字段、SIGINT / SIGTERM 优雅关闭与二次信号强制退出、
检查点保存与续爬（不重不漏）/ ``--fresh``、``crawlo run all`` 与 CrawlerProcess 多爬虫（一个失败不影响其他）、
跨运行去重（auto 模式 Redis）与 ``--fresh`` / ``--mode standalone``、``-s`` 覆盖优先级、strict 校验、FILTER_DEBUG。

每个用例在 tmp 下生成独立项目；子进程 PYTHONPATH 指向被测仓库。
"""

import os
import signal
import sys
import time
from collections import Counter

import pytest

from crawlo import Request, Spider
from tests.scenarios.engine._scn_b import (
    crawlo_popen,
    crawlo_run,
    make_project,
    make_settings,
    parse_json_stdout,
    read_events,
    run_crawl,
    unique,
)

pytestmark = [
    pytest.mark.scenario,
    pytest.mark.timeout(180),
    pytest.mark.skipif(sys.platform == "win32", reason="信号场景仅在 POSIX 上验证"),
]


def spider_src(
    name: str,
    base: str,
    tag: str,
    events: str,
    *,
    n: int = 10,
    sleep: float = 0,
    mode: str = "ok",
) -> str:
    """生成爬虫模块源码：每次 parse / 关闭 / 设置回显都追加一行 JSON 到 events 文件"""
    return f'''
import json
from crawlo import Request, Spider

EVENTS = {events!r}


def emit(**kw):
    with open(EVENTS, "a", encoding="utf-8") as f:
        f.write(json.dumps(kw) + "\\n")


class GeneratedSpider(Spider):
    name = {name!r}

    def start_requests(self):
        s = self.crawler.settings
        emit(event="settings", spider=self.name, CONCURRENCY=s.get_int("CONCURRENCY"),
             DOWNLOAD_DELAY=s.get_float("DOWNLOAD_DELAY"), LEGACY_ENGINE=s.get_bool("LEGACY_ENGINE"),
             QUEUE_TYPE=s.get("QUEUE_TYPE"), FILTER_CLASS=s.get("FILTER_CLASS"))
        mode = {mode!r}
        if mode == "plain_error":
            raise RuntimeError("seed boom before first yield")
        for i in range({n}):
            if mode == "seed_error" and i == 2:
                raise RuntimeError("seed boom")
            yield Request("{base}/{tag}/p%d?sleep={sleep}" % i)
            if mode == "dupes":
                yield Request("{base}/{tag}/p%d?sleep={sleep}" % i)

    def parse(self, response):
        emit(event="parse", spider=self.name, url=response.url.split("?")[0])

    def spider_closed(self):
        emit(event="closed", spider=self.name)
'''


def _engine_args(legacy):
    return ["-s", f"LEGACY_ENGINE={legacy}"]


def _project(tmp_path, site, specs, settings_py=""):
    """specs: [(模块名, 爬虫名, kwargs)]；返回 (项目目录, events 文件, tag)"""
    tag = unique("cli")
    events = str(tmp_path / "events.jsonl")
    spiders = {
        module: spider_src(name, site.base, tag, events, **kw)
        for module, name, kw in specs
    }
    pkg = unique("scnproj")
    root = make_project(tmp_path, pkg, spiders, settings_py)
    return root, events, tag, pkg


def _parses(events, spider=None):
    return [
        e["url"]
        for e in read_events(events)
        if e["event"] == "parse" and (spider is None or e["spider"] == spider)
    ]


def _wait_for(predicate, timeout=20.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.05)
    return False


# ---------------------------------------------------------------------------
# --json 与退出码
# ---------------------------------------------------------------------------


def test_json_output_single_success(tmp_path, site, legacy_engine):
    root, events, tag, _ = _project(tmp_path, site, [("ok", "scn_ok", {"n": 6})])
    proc = crawlo_run(root, "scn_ok", "--json", *_engine_args(legacy_engine))
    assert proc.returncode == 0, proc.stderr[-2000:]
    data = parse_json_stdout(proc.stdout)
    assert set(data) >= {"spider", "success", "reason", "stats"}
    assert data["spider"] == "scn_ok"
    assert data["success"] is True and data["reason"] == "finished"
    assert data["stats"]["response_received_count"] == 6
    assert data["stats"]["reason"] == "finished"
    assert site.count(tag) == 6
    assert [e["event"] for e in read_events(events)].count("closed") == 1


@pytest.mark.parametrize("mode", ["seed_error", "plain_error"])
def test_start_requests_error_exit_code(tmp_path, site, legacy_engine, mode):
    """start_requests 抛异常：退出码 1，--json 的 success=false、reason=error"""
    root, events, tag, _ = _project(
        tmp_path, site, [("bad", "scn_bad", {"n": 6, "mode": mode})]
    )
    proc = crawlo_run(root, "scn_bad", "--json", *_engine_args(legacy_engine))
    assert proc.returncode == 1, (proc.stdout[-1000:], proc.stderr[-2000:])
    data = parse_json_stdout(proc.stdout)
    assert data["success"] is False
    assert data["reason"] == "error"
    if mode == "seed_error":
        assert site.count(tag) == 2  # 抛异常前已产出的种子照常处理
        assert data["stats"]["reason"] == "error"
    else:
        assert site.count(tag) == 0
        # 文档：爬取抛异常时 stats 为 null 并带 error 字段；实测 crawlo run 下仍返回 Crawler（stats 有值）
        assert "error" in data or data["stats"]["reason"] == "error", data


def test_run_all_one_failure(tmp_path, site, legacy_engine):
    """crawlo run all：一个爬虫 start_requests 失败不影响其他两个完成；退出码 1；--json 列出每个爬虫的结果"""
    specs = [
        ("a", "scn_all_a", {"n": 5, "sleep": 0.05}),
        ("b", "scn_all_b", {"n": 5, "sleep": 0.05}),
        ("c", "scn_all_c", {"n": 5, "mode": "seed_error"}),
    ]
    root, events, tag, _ = _project(tmp_path, site, specs)
    proc = crawlo_run(root, "all", "--json", *_engine_args(legacy_engine))
    assert proc.returncode == 1, proc.stderr[-2000:]
    data = parse_json_stdout(proc.stdout)
    assert data["success"] is False
    results = {r["spider"]: r for r in data["results"]}
    assert set(results) == {"scn_all_a", "scn_all_b", "scn_all_c"}
    for name in ("scn_all_a", "scn_all_b"):
        assert (
            results[name]["success"] is True and results[name]["reason"] == "finished"
        )
        assert results[name]["stats"]["response_received_count"] == 5
        assert len(_parses(events, name)) == 5
    assert results["scn_all_c"]["success"] is False
    assert results["scn_all_c"]["reason"] == "error"


def test_crawler_process_multiple_one_failure(site, legacy_engine):
    """CrawlerProcess.crawl([A, B, Bad])：Bad 的 start_requests 抛异常，A / B 照常 finished，
    返回值逐个对应（Crawler 或异常）"""
    import asyncio

    from crawlo.crawler import CrawlerProcess
    from crawlo.settings.setting_manager import SettingManager

    tag = unique("multi")

    def make(name_prefix, fail=False):
        class S(Spider):
            name = unique(name_prefix)

            def start_requests(self):
                for i in range(4):
                    if fail and i == 1:
                        raise RuntimeError("bad seeds")
                    yield Request(site.url(tag, f"{self.name}/p{i}", sleep=0.05))

            def parse(self, response):
                pass

        return S

    a, b, bad = make("ma"), make("mb"), make("mbad", fail=True)

    async def go():
        return await asyncio.wait_for(
            CrawlerProcess(SettingManager()).crawl(
                [a, b, bad], settings=make_settings(legacy_engine)
            ),
            60,
        )

    results = asyncio.run(go())
    assert len(results) == 3
    reasons = [getattr(r, "close_reason", type(r).__name__) for r in results]
    assert reasons[0] == "finished" and reasons[1] == "finished", reasons
    assert reasons[2] == "error", reasons
    paths = site.paths(tag)
    assert sum(p.startswith(a.name) for p in paths) == 4
    assert sum(p.startswith(b.name) for p in paths) == 4


# ---------------------------------------------------------------------------
# 信号
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "signum", [signal.SIGINT, signal.SIGTERM], ids=["SIGINT", "SIGTERM"]
)
def test_signal_graceful_shutdown(tmp_path, site, legacy_engine, signum):
    """运行中收到 SIGINT / SIGTERM：优雅关闭（spider_closed 调用、在途请求完成）、关闭原因 shutdown、
    按文档退出码 0（reason != error）、10 秒内退出"""
    root, events, tag, _ = _project(
        tmp_path, site, [("slow", "scn_slow", {"n": 40, "sleep": 0.4})]
    )
    proc = crawlo_popen(
        root, "scn_slow", "--json", "--concurrency", "2", *_engine_args(legacy_engine)
    )
    try:
        assert _wait_for(lambda: len(_parses(events)) >= 3), "爬虫未开始抓取"
        proc.send_signal(signum)
        sent = time.monotonic()
        out, err = proc.communicate(timeout=30)
        elapsed = time.monotonic() - sent
    finally:
        if proc.poll() is None:
            proc.kill()
    print(
        f"\n[SCN-B signal] legacy={legacy_engine} sig={signum.name} rc={proc.returncode} elapsed={elapsed:.2f}s"
    )
    assert elapsed < 10
    data = parse_json_stdout(out)
    assert data["reason"] == "shutdown", data
    assert proc.returncode == 0, (data, err[-1500:])
    assert [e["event"] for e in read_events(events)].count("closed") == 1
    assert len(_parses(events)) < 40


def test_second_signal_forces_exit(tmp_path, site, legacy_engine):
    """在途请求很慢（站点 sleep 30s）：第一次 SIGINT 后应尽快结束——新运行时取消在途请求立即关闭；
    现有引擎等待在途请求，此时第二次 SIGINT 强制退出（退出码非 0，5 秒内）"""
    root, events, tag, _ = _project(
        tmp_path, site, [("hang", "scn_hang", {"n": 4, "sleep": 30})]
    )
    proc = crawlo_popen(root, "scn_hang", *_engine_args(legacy_engine))
    second_sent = False
    try:
        assert _wait_for(lambda: site.count(tag) >= 1), "请求未发出"
        proc.send_signal(signal.SIGINT)
        first_sent = time.monotonic()
        try:
            proc.wait(timeout=1.0)
        except Exception:
            proc.send_signal(signal.SIGINT)
            second_sent = True
        proc.communicate(timeout=20)
        elapsed = time.monotonic() - first_sent
    finally:
        if proc.poll() is None:
            proc.kill()
    print(
        f"\n[SCN-B double SIGINT] legacy={legacy_engine} second_sent={second_sent} "
        f"rc={proc.returncode} elapsed={elapsed:.2f}s"
    )
    assert elapsed < 6, f"信号后 {elapsed:.1f}s 才退出"
    if second_sent:
        assert proc.returncode != 0
    else:
        assert proc.returncode == 0


# ---------------------------------------------------------------------------
# 检查点
# ---------------------------------------------------------------------------


def _checkpoint_project(tmp_path, site, n):
    ckpt_dir = tmp_path / "ckpt"
    settings_py = f"""
CHECKPOINT_ENABLED = True
CHECKPOINT_SAVE_ON_SIGNAL = True
CHECKPOINT_DIR = {str(ckpt_dir)!r}
"""
    root, events, tag, pkg = _project(
        tmp_path, site, [("ck", "scn_ck", {"n": n, "sleep": 0.25})], settings_py
    )
    return root, events, tag, ckpt_dir / pkg / "scn_ck.json"


def _interrupt_after(root, events, args, parses):
    proc = crawlo_popen(root, *args)
    try:
        assert _wait_for(lambda: len(_parses(events)) >= parses)
        proc.send_signal(signal.SIGINT)
        out, _ = proc.communicate(timeout=30)
    finally:
        if proc.poll() is None:
            proc.kill()
    return out


def test_checkpoint_resume_no_dup_no_miss(tmp_path, site, legacy_engine):
    """CHECKPOINT_ENABLED + CHECKPOINT_SAVE_ON_SIGNAL：抓取中 SIGINT 保存检查点 → 不带 --fresh 再次运行续爬：
    两次运行的 parse 合起来覆盖全部 30 个页面、无重复（不重不漏）"""
    n = 30
    root, events, tag, ckpt_file = _checkpoint_project(tmp_path, site, n)
    args = ("scn_ck", "--json", "--concurrency", "2", *_engine_args(legacy_engine))
    out = _interrupt_after(root, events, args, 6)
    first = _parses(events)
    assert parse_json_stdout(out)["reason"] == "shutdown"
    assert ckpt_file.exists()
    os.remove(events)
    proc2 = crawlo_run(root, *args)
    assert proc2.returncode == 0, proc2.stderr[-2000:]
    all_urls = first + _parses(events)
    expected = {f"{site.base}/{tag}/p{i}" for i in range(n)}
    print(
        f"\n[SCN-B checkpoint] legacy={legacy_engine} first={len(first)} total={len(all_urls)} "
        f"dup={len(all_urls) - len(set(all_urls))} missing={len(expected - set(all_urls))}"
    )
    assert len(all_urls) == len(set(all_urls)), "续爬后有页面被重复处理"
    assert set(all_urls) == expected, f"漏抓 {sorted(expected - set(all_urls))}"


_CK_N = 40  # 页面数；最后 _CK_SLOW 页较慢，保证"接近完成"时刻仍有在途请求
_CK_SLOW = 3


def _ck_matrix_spider_src(name: str, base: str, tag: str, events: str) -> str:
    """检查点矩阵用爬虫：前 N-3 页快（站点 sleep 0.05~0.2s 错开完成时刻）、最后 3 页慢（1s）"""
    return f'''
import json
from crawlo import Request, Spider

EVENTS = {events!r}


def emit(**kw):
    with open(EVENTS, "a", encoding="utf-8") as f:
        f.write(json.dumps(kw) + "\\n")


class GeneratedSpider(Spider):
    name = {name!r}

    def start_requests(self):
        for i in range({_CK_N}):
            sleep = 1.0 if i >= {_CK_N - _CK_SLOW} else 0.05 + (i % 4) * 0.05
            yield Request("{base}/{tag}/p%d?sleep=%s" % (i, sleep))

    def parse(self, response):
        emit(event="parse", spider=self.name, url=response.url.split("?")[0])
'''


@pytest.mark.parametrize("queue", ["memory", "redis"])
@pytest.mark.parametrize("concurrency", [1, 8, 32])
@pytest.mark.parametrize("timing", ["early", "mid", "late"])
def test_checkpoint_resume_matrix(
    tmp_path, site, legacy_engine, timing, concurrency, queue, request
):
    """SCN-B-06：不同中断时机（开始抓取后 0.2s / 完成一半 / 只剩最后几页在途）× CONCURRENCY 1 / 8 / 32
    × 内存队列 / Redis 队列（RUN_MODE='auto'）× 新旧引擎：SIGINT 保存检查点后续爬，
    两次运行的 parse 覆盖全部页面且每页恰好一次（不重不漏）；被取消的在途请求续爬时最多重新下载一次：
    每个 URL 的下载次数 ≤ 2，重新下载的 URL 数 ≤ CONCURRENCY"""
    n = _CK_N
    tag = unique("ckm")
    events = str(tmp_path / "events.jsonl")
    pkg = unique("scnckm")
    ckpt_dir = tmp_path / "ckpt"
    settings_py = f"""
CHECKPOINT_ENABLED = True
CHECKPOINT_SAVE_ON_SIGNAL = True
CHECKPOINT_DIR = {str(ckpt_dir)!r}
"""
    redis_info = None
    if queue == "redis":
        redis_info = request.getfixturevalue("redis_server")
        settings_py += f"RUN_MODE = 'auto'\nREDIS_URL = {redis_info['url']!r}\n"
    root = make_project(
        tmp_path,
        pkg,
        {"ckm": _ck_matrix_spider_src("scn_ckm", site.base, tag, events)},
        settings_py,
    )
    ckpt_file = ckpt_dir / pkg / "scn_ckm.json"
    args = (
        "scn_ckm",
        "--json",
        "--concurrency",
        str(concurrency),
        *_engine_args(legacy_engine),
    )
    try:
        proc = crawlo_popen(root, *args)
        try:
            if timing == "early":
                assert _wait_for(lambda: site.count(tag) >= 1), "请求未发出"
                time.sleep(0.2)
            elif timing == "mid":
                assert _wait_for(lambda: len(_parses(events)) >= n // 2)
            else:
                assert _wait_for(lambda: len(_parses(events)) >= n - _CK_SLOW)
            proc.send_signal(signal.SIGINT)
            out, err = proc.communicate(timeout=30)
        finally:
            if proc.poll() is None:
                proc.kill()
        data = parse_json_stdout(out)
        assert data["reason"] == "shutdown", (data, err[-1500:])
        assert ckpt_file.exists(), err[-1500:]
        first = _parses(events)
        if os.path.exists(events):
            os.remove(events)

        proc2 = crawlo_run(root, *args)
        assert proc2.returncode == 0, proc2.stderr[-2000:]
        second = _parses(events)
    finally:
        if redis_info is not None:
            client = redis_info["client"]
            keys = client.keys(f"crawlo:{pkg}*")
            if keys:
                client.delete(*keys)

    all_urls = first + second
    expected = {f"{site.base}/{tag}/p{i}" for i in range(n)}
    downloads = Counter(h.path for h in site.hits(tag))
    refetched = [p for p, c in downloads.items() if c > 1]
    print(
        f"\n[SCN-B checkpoint matrix] legacy={legacy_engine} timing={timing} "
        f"conc={concurrency} queue={queue} first={len(first)} second={len(second)} "
        f"dup={len(all_urls) - len(set(all_urls))} missing={len(expected - set(all_urls))} "
        f"refetched={len(refetched)}"
    )
    assert len(all_urls) == len(set(all_urls)), "续爬后有页面被重复处理"
    assert set(all_urls) == expected, f"漏抓 {sorted(expected - set(all_urls))}"
    assert max(downloads.values()) <= 2, downloads
    assert len(refetched) <= concurrency, refetched
    assert not ckpt_file.exists(), "续爬正常结束后应清除检查点"


def _parse_count(events: str) -> int:
    """已写完整的 parse 事件行数（高频轮询时不解析可能写了一半的行）"""
    if not os.path.exists(events):
        return 0
    with open(events, encoding="utf-8") as f:
        return sum(1 for line in f if line.endswith("\n") and '"parse"' in line)


def test_checkpoint_repeated_interrupts_redis(
    tmp_path, site, legacy_engine, redis_server
):
    """SCN-B-06：Redis ZSET 队列（RUN_MODE='auto'）、CONCURRENCY=1 下反复"运行 → 本次运行再 parse
    6~10 页后立即 SIGINT → 续爬"，直到某次运行正常结束；全部运行的 parse 合起来覆盖全部页面且每页恰好一次。

    主循环在一个请求结束、批内最后一个请求派发后紧接着出队下一批：parse 事件一出现就（2ms 轮询）
    发信号，并让中断点在各次运行间错开，使取消更容易落在出队 await 中途（Redis 已弹出、请求尚未
    交给引擎；修复前这样的请求会丢失而指纹已在去重集合中）"""
    n = _CK_N
    tag = unique("ckr")
    events = str(tmp_path / "events.jsonl")
    pkg = unique("scnckr")
    ckpt_dir = tmp_path / "ckpt"
    settings_py = f"""
CHECKPOINT_ENABLED = True
CHECKPOINT_SAVE_ON_SIGNAL = True
CHECKPOINT_DIR = {str(ckpt_dir)!r}
RUN_MODE = 'auto'
REDIS_URL = {redis_server['url']!r}
"""
    root = make_project(
        tmp_path,
        pkg,
        {"ckr": _ck_matrix_spider_src("scn_ckr", site.base, tag, events)},
        settings_py,
    )
    ckpt_file = ckpt_dir / pkg / "scn_ckr.json"
    args = ("scn_ckr", "--json", "--concurrency", "1", *_engine_args(legacy_engine))
    interrupts = 0
    try:
        for i in range(n):
            target = len(_parses(events)) + 6 + i % 5
            # 只剩最后几页时不再中断：信号若落在正常结束的收尾阶段，会走 KeyboardInterrupt 退出
            interrupt = target < n - _CK_SLOW
            proc = crawlo_popen(root, *args)
            try:
                deadline = time.monotonic() + 30
                while time.monotonic() < deadline and proc.poll() is None:
                    if interrupt and _parse_count(events) >= target:
                        break
                    time.sleep(0.002)
                if proc.poll() is None:
                    proc.send_signal(signal.SIGINT)
                    interrupts += 1
                out, err = proc.communicate(timeout=30)
            finally:
                if proc.poll() is None:
                    proc.kill()
            data = parse_json_stdout(out)
            reason = data.get("reason")
            if reason == "finished":
                break
            assert reason == "shutdown", (data, err[-1500:])
            assert ckpt_file.exists(), err[-1500:]
        else:
            pytest.fail("续爬未能结束")
    finally:
        client = redis_server["client"]
        keys = client.keys(f"crawlo:{pkg}*")
        if keys:
            client.delete(*keys)

    all_urls = _parses(events)
    expected = {f"{site.base}/{tag}/p{i}" for i in range(n)}
    print(
        f"\n[SCN-B checkpoint repeated] legacy={legacy_engine} interrupts={interrupts} "
        f"total={len(all_urls)} dup={len(all_urls) - len(set(all_urls))} "
        f"missing={len(expected - set(all_urls))}"
    )
    assert interrupts >= 2
    assert len(all_urls) == len(set(all_urls)), "续爬后有页面被重复处理"
    assert set(all_urls) == expected, f"漏抓 {sorted(expected - set(all_urls))}"
    assert not ckpt_file.exists(), "续爬正常结束后应清除检查点"


def test_checkpoint_saved_cleared_and_fresh(tmp_path, site, legacy_engine):
    """检查点生命周期：SIGINT 时保存（reason=shutdown）→ 续爬只处理检查点中的待处理请求、不重复已完成页面，
    正常结束后清除检查点 → 再次中断产生检查点后 --fresh 删除它并从头抓取全部页面"""
    import json

    n = 30
    root, events, tag, ckpt_file = _checkpoint_project(tmp_path, site, n)
    args = ("scn_ck", "--json", "--concurrency", "2", *_engine_args(legacy_engine))
    out = _interrupt_after(root, events, args, 6)
    assert parse_json_stdout(out)["reason"] == "shutdown"
    assert ckpt_file.exists(), "SIGINT 后应保存检查点"
    saved = json.loads(ckpt_file.read_text(encoding="utf-8"))
    first = _parses(events)

    os.remove(events)
    proc2 = crawlo_run(root, *args)
    assert proc2.returncode == 0, proc2.stderr[-2000:]
    second = _parses(events)
    assert len(second) == saved["pending_count"], (len(second), saved["pending_count"])
    assert not set(first) & set(second), "续爬重复处理了已完成的页面"
    assert not ckpt_file.exists(), "正常结束后应清除检查点"

    os.remove(events)
    _interrupt_after(root, events, args, 4)
    assert ckpt_file.exists()
    os.remove(events)
    proc4 = crawlo_run(root, *args, "--fresh")
    assert proc4.returncode == 0, proc4.stderr[-2000:]
    assert len(_parses(events)) == n, "--fresh 应删除检查点并从头抓取全部页面"
    assert not ckpt_file.exists()


# ---------------------------------------------------------------------------
# 跨运行去重：auto 模式（Redis 可达）
# ---------------------------------------------------------------------------


def test_auto_mode_dedup_across_runs(tmp_path, site, legacy_engine, redis_server):
    """RUN_MODE='auto' 且 Redis 可达：Redis ZSET 队列 + AioRedisFilter；
    第二次运行全部被去重（0 页）；--fresh 只删检查点、不清指纹（仍 0 页，文档如此）；
    --mode standalone 改用内存去重（重新抓取全部）"""
    n = 5
    settings_py = f"""
RUN_MODE = 'auto'
REDIS_URL = {redis_server['url']!r}
"""
    root, events, tag, pkg = _project(
        tmp_path, site, [("au", "scn_auto", {"n": n})], settings_py
    )
    base_args = ("scn_auto", "--json", *_engine_args(legacy_engine))

    def run(*extra):
        if os.path.exists(events):
            os.remove(events)
        proc = crawlo_run(root, *base_args, *extra)
        assert proc.returncode == 0, proc.stderr[-2000:]
        settings_echo = next(e for e in read_events(events) if e["event"] == "settings")
        return len(_parses(events)), settings_echo, parse_json_stdout(proc.stdout)

    c1, s1, _ = run()
    assert s1["QUEUE_TYPE"] in ("redis", "auto") and "Redis" in s1["FILTER_CLASS"], s1
    assert c1 == n
    c2, _, d2 = run()
    assert c2 == 0, "Redis 去重应跨运行保留"
    assert d2["stats"].get("AioRedisFilter/filtered_count") == n
    c3, _, _ = run("--fresh")
    assert c3 == 0, "--fresh 不清除 Redis 指纹（文档）"
    c4, s4, _ = run("--mode", "standalone")
    assert "MemoryFilter" in s4["FILTER_CLASS"], s4
    assert c4 == n
    client = redis_server["client"]
    keys = client.keys(f"crawlo:{pkg}*")
    if keys:
        client.delete(*keys)


# ---------------------------------------------------------------------------
# 配置覆盖与校验
# ---------------------------------------------------------------------------


def test_setting_override_priority(tmp_path, site, legacy_engine):
    """优先级：默认 < settings.py < --concurrency < -s（-s 最高）"""
    settings_py = "CONCURRENCY = 2\nDOWNLOAD_DELAY = 0.3\n"
    root, events, tag, _ = _project(
        tmp_path, site, [("ov", "scn_ov", {"n": 1})], settings_py
    )

    def echo(*extra):
        if os.path.exists(events):
            os.remove(events)
        proc = crawlo_run(root, "scn_ov", *_engine_args(legacy_engine), *extra)
        assert proc.returncode == 0, proc.stderr[-2000:]
        return next(e for e in read_events(events) if e["event"] == "settings")

    e0 = echo()
    assert (e0["CONCURRENCY"], e0["DOWNLOAD_DELAY"]) == (2, 0.3)
    e1 = echo("--concurrency", "3")
    assert e1["CONCURRENCY"] == 3
    e2 = echo("--concurrency", "3", "-s", "CONCURRENCY=5", "-s", "DOWNLOAD_DELAY=0")
    assert (e2["CONCURRENCY"], e2["DOWNLOAD_DELAY"]) == (5, 0.0)
    assert e2["LEGACY_ENGINE"] is legacy_engine


@pytest.mark.parametrize("mode, expected_rc", [("warn", 0), ("strict", 1)])
def test_validation_mode_exit_code(tmp_path, site, legacy_engine, mode, expected_rc):
    """DOWNLOAD_DELAY=-1：warn 照常运行（退出码 0）；strict 启动即失败（退出码 1、不发请求）"""
    settings_py = f"SETTINGS_VALIDATION = {mode!r}\nDOWNLOAD_DELAY = -1\n"
    root, events, tag, _ = _project(
        tmp_path, site, [("va", "scn_va", {"n": 3})], settings_py
    )
    proc = crawlo_run(root, "scn_va", "--json", *_engine_args(legacy_engine))
    assert proc.returncode == expected_rc, (proc.stdout[-1500:], proc.stderr[-1500:])
    if mode == "strict":
        assert site.count(tag) == 0
        assert "DOWNLOAD_DELAY" in proc.stdout + proc.stderr
    else:
        assert site.count(tag) == 3


def test_filter_debug_cli(tmp_path, site, legacy_engine):
    """FILTER_DEBUG=True（-L DEBUG）：去重过滤器为每个重复请求写 DEBUG 日志；默认 False 时过滤器不写"""
    root, events, tag, _ = _project(
        tmp_path, site, [("fd", "scn_fd", {"n": 3, "mode": "dupes"})]
    )

    def run(debug):
        log_file = str(tmp_path / f"fd_{debug}.log")
        proc = crawlo_run(
            root,
            "scn_fd",
            "-L",
            "DEBUG",
            "-s",
            f"LOG_FILE={log_file!r}",
            "-s",
            f"FILTER_DEBUG={debug}",
            *_engine_args(legacy_engine),
        )
        assert proc.returncode == 0, proc.stderr[-2000:]
        with open(log_file, encoding="utf-8") as f:
            return [
                line
                for line in f
                if "[MemoryFilter]" in line and "Filtered duplicate request" in line
            ]

    assert len(run(True)) == 3
    assert run(False) == []
    assert site.count(tag) == 6  # 两次运行各抓 3 页


def test_in_process_redis_run_cleans_up(site, legacy_engine, redis_server):
    """进程内 Redis 队列运行结束后不留下队列 / 数据键（去重指纹按设计保留）"""
    project = unique("cleanup")
    tag = unique("cleanup")

    class S(Spider):
        name = unique("cleanup")

        def start_requests(self):
            for i in range(5):
                yield Request(site.url(tag, f"p{i}"))

        def parse(self, response):
            pass

    r = run_crawl(
        S,
        make_settings(
            legacy_engine,
            {
                "QUEUE_TYPE": "redis",
                "FILTER_CLASS": "crawlo.filters.aioredis_filter.AioRedisFilter",
                "REDIS_URL": redis_server["url"],
                "PROJECT_NAME": project,
            },
        ),
    )
    assert r.reason == "finished"
    client = redis_server["client"]
    keys = sorted(k.decode() for k in client.keys(f"crawlo:{project}*"))
    leftover = [k for k in keys if ":dedup:" not in k]
    assert not leftover, f"残留键：{leftover}"
    if keys:
        client.delete(*keys)
