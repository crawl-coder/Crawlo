#!/usr/bin/python
# -*- coding: UTF-8 -*-
"""
DOC-05：examples/ 冒烟测试
==========================

每个示例一条用例：在子进程中以 ``-W error::DeprecationWarning`` 运行示例入口
（同时设置 ``PYTHONWARNINGS``，示例再拉起的子进程也生效），目标站点全部指向本模块
起的 aiohttp mock 站，不访问外网。断言退出码为 0、输出中没有 DeprecationWarning，
并且产出了数据（JSONL 行数或统计里的 ``item_successful_count``）。

示例本身只通过对用户无害的覆盖点接入 mock 站：
- 站点基址 / 页数：示例已有的环境变量（``OFWEEK_BASE_URL``、``CATALOG_BASE_URL``、
  ``EASTMONEY_API_BASE``、``MCP_EXAMPLE_URL`` 等）；
- 外部依赖（MySQL 管道、DB 种子、自动探测 Redis）：用框架已有的
  ``CRAWLO_SETTINGS_MODULE`` 指向临时的"覆盖 settings"——``from <示例>.settings import *``
  之后只改少数几项，示例自己的 settings 仍被完整导入（其中的弃用配置照样会告警）。

无法在 CI 运行的部分（说明见各用例 docstring）：
- infoq_dynamic_test：依赖 CloakBrowser/Playwright 浏览器，只做"导入 + 爬虫类可加载
  + 实例化 + 配置无弃用告警"；
- scrapy_ofweek：Scrapy 项目（不使用 Crawlo），CI 不安装 Scrapy，只做语法级检查，
  本地装了 Scrapy 时额外导入爬虫类。

分布式示例需要 Redis：优先用环境变量 ``CRAWLO_EXAMPLES_REDIS_URL``（CI 指向 Redis
service），否则在本进程起 fakeredis TCP 服务。键名带随机 PROJECT_NAME，不清库。
"""

import asyncio
import json
import os
import py_compile
import re
import subprocess
import sys
import textwrap
import threading
import uuid
from pathlib import Path
from urllib.parse import urlparse

import pytest
from aiohttp import web

pytestmark = pytest.mark.examples

ROOT = Path(__file__).resolve().parents[2]
EXAMPLES = ROOT / "examples"
WARN_FILTER = "error::DeprecationWarning"
RUN_TIMEOUT = 180
OVERLAY_MODULE = "doc05_smoke_settings"


# ---------------------------------------------------------------------------
# mock 站
# ---------------------------------------------------------------------------

NEWS_PER_PAGE = 3


def _ofweek_list(page: int) -> str:
    """与 ee.ofweek.com 列表页同结构（各 ofweek 示例的 XPath 都能命中）。"""
    rows = "".join(
        f'<div class="model_right model_right2">'
        f'<h3><a href="/news/{i}">News {i:03d}</a></h3></div>'
        for i in range((page - 1) * NEWS_PER_PAGE + 1, page * NEWS_PER_PAGE + 1)
    )
    return (
        '<html><body><div class="main_left"><div class="list_model">'
        f"{rows}</div></div></body></html>"
    )


async def _ofweek_list_handler(request):
    page = int(request.match_info["page"])
    return web.Response(text=_ofweek_list(page), content_type="text/html")


async def _ofweek_detail_handler(request):
    i = int(request.match_info["id"])
    html = (
        f'<html><body><div class="title"><h1>News {i:03d}</h1></div>'
        '<div class="time fl">2026-01-01 08:00</div>'
        '<div class="source-name">mock</div>'
        f'<div class="TRS_Editor"><p>Content of news {i:03d}.</p></div>'
        "</body></html>"
    )
    return web.Response(text=html, content_type="text/html")


async def _catalog_handler(request):
    page = max(1, int(request.query.get("page", "1")))
    cards = "".join(
        f'<div class="product-card">'
        f'<a class="product-link" href="/product/{i}">Product {i:04d}</a>'
        f'<span class="product-title">Product {i:04d}</span>'
        f'<span class="product-price">${i}.99</span>'
        f'<span class="product-category">category_{i % 3}</span></div>'
        for i in range((page - 1) * 3 + 1, page * 3 + 1)
    )
    nav = (
        f'<a class="pagination-link next" href="/catalog?page={page + 1}">next</a>'
        if page < 2
        else ""
    )
    return web.Response(
        text=f"<html><body><h1>Catalog</h1>{cards}<nav>{nav}</nav></body></html>",
        content_type="text/html",
    )


async def _product_handler(request):
    pid = int(request.match_info["id"])
    html = (
        f"<html><body><h1 class='product-title'>Product {pid:04d}</h1>"
        f"<div class='product-description'>Desc for {pid}</div>"
        f"<div class='product-sku'>SKU-{pid:04d}</div>"
        "<div class='stock-status in-stock'>in stock</div></body></html>"
    )
    return web.Response(text=html, content_type="text/html")


def _eastmoney_row() -> dict:
    """东方财富接口的一行数据：高管 / 高管变动两个爬虫无报告期过滤，必定产出 item。"""
    return {
        "SECUCODE": "603129.SH",
        "SECURITY_CODE": "603129",
        "SECURITY_NAME_ABBR": "MOCK",
        "SECURITY_NAME": "MOCK",
        "REPORT_DATE": "2025-09-30 00:00:00",
        "PERSON_NAME": "张三",
        "SEX": "男",
        "AGE": "50",
        "HIGH_DEGREE": "硕士",
        "HOLD_NUM": 1000,
        "SALARY": 100.5,
        "POSITION": "董事长",
        "INCUMBENT_TIME": "2020-01-01至今",
        "RESUME": "mock resume",
        "CHANGE_DATE": "2025-01-02 00:00:00",
        "DSE_PERSON_NAME": "张三",
        "CHANGE_SHARES": 100,
        "CHANGE_AFTER_HOLDNUM": 1100,
        "CHANGE_REASON": "竞价交易",
        "AVERAGE_PRICE": 12.3456,
    }


async def _eastmoney_handler(request):
    return web.json_response(
        {
            "message": "ok",
            "success": True,
            "result": {"data": [_eastmoney_row()], "pages": 1, "count": 1},
        }
    )


async def _hello_handler(request):
    return web.Response(
        text="<html><head><title>Hello Mock</title></head>"
        "<body><h1>Hello from DOC-05 mock site</h1></body></html>",
        content_type="text/html",
    )


@pytest.fixture(scope="module")
def mock_site():
    """所有示例共用的 mock 站（后台线程 + 独立事件循环，随机端口）。"""
    port_holder = {}
    started = threading.Event()
    stop = threading.Event()

    async def _wait_stop():
        while not stop.is_set():
            await asyncio.sleep(0.1)

    def _serve():
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        app = web.Application()
        app.router.add_get(
            "/CATList-2800-8100-ee-{page:\\d+}.html", _ofweek_list_handler
        )
        app.router.add_get("/news/{id:\\d+}", _ofweek_detail_handler)
        app.router.add_get("/catalog", _catalog_handler)
        app.router.add_get("/product/{id:\\d+}", _product_handler)
        app.router.add_get("/securities/api/data/get", _eastmoney_handler)
        app.router.add_get("/securities/api/data/v1/get", _eastmoney_handler)
        app.router.add_get("/emdatacenter/ggcg/detaillist", _eastmoney_handler)
        app.router.add_get("/hello", _hello_handler)
        runner = web.AppRunner(app)
        loop.run_until_complete(runner.setup())
        site = web.TCPSite(runner, "127.0.0.1", 0)
        loop.run_until_complete(site.start())
        port_holder["port"] = site._server.sockets[0].getsockname()[1]
        started.set()
        loop.run_until_complete(_wait_stop())
        loop.run_until_complete(runner.cleanup())
        loop.close()

    thread = threading.Thread(target=_serve, daemon=True)
    thread.start()
    assert started.wait(timeout=10), "mock 站启动超时"
    yield f"http://127.0.0.1:{port_holder['port']}"
    stop.set()
    thread.join(timeout=10)


@pytest.fixture(scope="module")
def redis_url():
    """分布式示例用的 Redis：环境变量优先（CI 的 Redis service），否则 fakeredis。"""
    url = os.environ.get("CRAWLO_EXAMPLES_REDIS_URL")
    if url:
        yield url
        return
    fakeredis = pytest.importorskip("fakeredis")
    server = fakeredis.TcpFakeServer(("127.0.0.1", 0), server_type="redis")
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f"redis://127.0.0.1:{server.server_address[1]}/0"
    server.shutdown()
    server.server_close()
    thread.join(timeout=10)


# ---------------------------------------------------------------------------
# 运行辅助
# ---------------------------------------------------------------------------


def _compile_sources(example_dir: Path, tmp_path: Path) -> None:
    """示例目录下所有 .py 至少能编译（覆盖入口没有走到的脚本）。"""
    cfile = tmp_path / "compile_check.pyc"
    for path in sorted(example_dir.rglob("*.py")):
        py_compile.compile(str(path), cfile=str(cfile), doraise=True)


def _write_overlay(tmp_path: Path, base_module: str, **overrides) -> dict:
    """写覆盖 settings 模块，返回需要设置的环境变量（CRAWLO_SETTINGS_MODULE）。"""
    lines = [
        "# DOC-05 冒烟：导入示例自己的 settings，再覆盖少数与外部依赖有关的配置",
        f"from {base_module} import *  # noqa: F401,F403",
        "",
    ]
    lines += [f"{key} = {value!r}" for key, value in overrides.items()]
    (tmp_path / f"{OVERLAY_MODULE}.py").write_text(
        "\n".join(lines) + "\n", encoding="utf-8"
    )
    return {"CRAWLO_SETTINGS_MODULE": OVERLAY_MODULE}


def _run(args, *, cwd: Path, env=None, pythonpath=(), timeout=RUN_TIMEOUT) -> str:
    """以 -W error::DeprecationWarning 运行子进程，断言成功并返回合并后的输出。"""
    full_env = os.environ.copy()
    for key in ("CRAWLO_SETTINGS_MODULE", "CRAWLO_MODE", "CRAWLO_TEST_LEGACY_ENGINE"):
        full_env.pop(key, None)
    paths = [str(cwd), str(ROOT), *map(str, pythonpath)]
    if full_env.get("PYTHONPATH"):
        paths.append(full_env["PYTHONPATH"])
    full_env["PYTHONPATH"] = os.pathsep.join(paths)
    full_env["PYTHONWARNINGS"] = WARN_FILTER
    full_env["PYTHONIOENCODING"] = "utf-8"
    full_env.update(env or {})
    proc = subprocess.run(
        [sys.executable, "-W", WARN_FILTER, *map(str, args)],
        cwd=str(cwd),
        env=full_env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
    )
    output = (proc.stdout or "") + "\n" + (proc.stderr or "")
    # 完整输出留在用例临时目录，失败时便于排查（断言信息里只带末尾）
    (cwd / "_smoke_output.log").write_text(output, encoding="utf-8")
    tail = output[-8000:]
    assert proc.returncode == 0, f"示例退出码 {proc.returncode}：\n{tail}"
    assert "DeprecationWarning" not in output, f"示例输出中出现弃用告警：\n{tail}"
    # settings 模块导入失败（如 -W error 把弃用告警变成异常）时框架直接报错退出（上面的退出码断言）；
    # 其他初始化阶段失败仍改用兜底配置、只记 ERROR 日志，这里同样当失败，避免示例在默认配置下"碰巧"跑通
    assert "框架初始化失败" not in output, f"示例 settings 未能加载：\n{tail}"
    return output


def _item_count(output: str) -> int:
    """统计输出中各爬虫 stats 的 item_successful_count 之和。"""
    return sum(int(n) for n in re.findall(r"'item_successful_count': (\d+)", output))


def _jsonl(path: Path) -> list:
    assert path.exists(), f"缺少输出文件: {path}"
    text = path.read_text(encoding="utf-8").strip()
    return [json.loads(line) for line in text.splitlines() if line.strip()]


# ---------------------------------------------------------------------------
# 各示例
# ---------------------------------------------------------------------------


def smoke_simple_quickstart(ctx):
    """完整运行：列表页 → 详情页 → JSONL。"""
    ex = EXAMPLES / "simple_quickstart"
    output = _run([ex / "run.py"], cwd=ctx.tmp, env={"OFWEEK_BASE_URL": ctx.site()})
    records = _jsonl(ctx.tmp / "output" / "items.jsonl")
    assert len(records) == NEWS_PER_PAGE, output[-3000:]
    assert all(r["url"].startswith(ctx.site()) for r in records)


def smoke_real_world_catalog(ctx):
    """完整运行：分页 → 详情 → 去重 → JSONL（auto 模式固定为单机，避免依赖本机 Redis）。"""
    ex = EXAMPLES / "real_world_catalog"
    out_file = ctx.tmp / "catalog.jsonl"
    env = {
        "CATALOG_BASE_URL": ctx.site(),
        "CATALOG_MAX_PAGES": "2",
        "CATALOG_OUTPUT_PATH": str(out_file),
    }
    env.update(
        _write_overlay(ctx.tmp, "real_world_catalog.settings", RUN_MODE="standalone")
    )
    _run([ex / "run.py"], cwd=ctx.tmp, env=env, pythonpath=[ex])
    records = _jsonl(out_file)
    assert len(records) == 6
    assert len({r["url"] for r in records}) == 6
    assert all(r["title"] and r["sku"] and r["in_stock"] is True for r in records)


def smoke_ofweek_spider(ctx):
    """完整运行 run.py（of_week）；auto 模式固定为单机，下载延迟置 0 缩短耗时。"""
    ex = EXAMPLES / "ofweek_spider"
    env = {"OFWEEK_BASE_URL": ctx.site(), "OFWEEK_MAX_PAGES": "2"}
    env.update(
        _write_overlay(
            ctx.tmp, "ofweek_spider.settings", RUN_MODE="standalone", DOWNLOAD_DELAY=0
        )
    )
    output = _run([ex / "run.py"], cwd=ctx.tmp, env=env, pythonpath=[ex])
    assert _item_count(output) == 2 * NEWS_PER_PAGE, output[-3000:]


def smoke_ofweek_standalone(ctx):
    """完整运行 run.py（of_week）；MySQL 管道换成框架内置 JSONL 管道。

    其余 4 个爬虫（自适应 / DB / 存在性检查 / 通知）随 SPIDER_MODULES 一起被导入加载。
    """
    ex = EXAMPLES / "ofweek_standalone"
    out_file = ctx.tmp / "ofweek_standalone.jsonl"
    env = {"OFWEEK_BASE_URL": ctx.site(), "OFWEEK_MAX_PAGES": "2"}
    env.update(
        _write_overlay(
            ctx.tmp,
            "ofweek_standalone.settings",
            PIPELINES={"crawlo.pipelines.JsonLinesPipeline": 300},
            JSON_FILE=str(out_file),
            DOWNLOAD_DELAY=0,
            NOTIFICATION_ENABLED=False,
        )
    )
    output = _run([ex / "run.py"], cwd=ctx.tmp, env=env, pythonpath=[ex])
    assert _item_count(output) == 2 * NEWS_PER_PAGE, output[-3000:]
    records = _jsonl(out_file)
    assert len(records) == 2 * NEWS_PER_PAGE
    assert all(r["title"] and r["content"] for r in records)


def smoke_ofweek_distributed(ctx):
    """完整运行 run.py（redis_stream 队列，单 Worker）；MySQL 管道去掉，保留 Console。"""
    ex = EXAMPLES / "ofweek_distributed"
    redis = urlparse(ctx.redis_url())
    project = f"ofweek_distributed_smoke_{uuid.uuid4().hex[:8]}"
    env = {"OFWEEK_BASE_URL": ctx.site(), "OFWEEK_MAX_PAGES": "2"}
    env.update(
        _write_overlay(
            ctx.tmp,
            "ofweek_distributed.settings",
            PROJECT_NAME=project,
            REDIS_URL=ctx.redis_url(),
            REDIS_HOST=redis.hostname,
            REDIS_PORT=redis.port or 6379,
            REDIS_DB=int((redis.path or "/0").lstrip("/") or 0),
            REDIS_PASSWORD=redis.password or "",
            PIPELINES={"crawlo.pipelines.ConsolePipeline": 300},
            DOWNLOAD_DELAY=0,
        )
    )
    try:
        output = _run([ex / "run.py"], cwd=ctx.tmp, env=env, pythonpath=[ex])
    finally:
        _delete_redis_keys(ctx.redis_url(), f"crawlo:{project}:*")
    assert _item_count(output) == 2 * NEWS_PER_PAGE, output[-3000:]
    assert "Cluster shutdown complete" in output, output[-3000:]


def _delete_redis_keys(url: str, pattern: str) -> None:
    """清理本次运行写入的键（随机 PROJECT_NAME 前缀），不动库里其他数据。"""
    import redis

    client = redis.Redis.from_url(url)
    try:
        keys = list(client.scan_iter(match=pattern, count=500))
        if keys:
            client.delete(*keys)
    finally:
        client.close()


def smoke_eastmoney_fin_report_crawler(ctx):
    """完整运行 run.py（6 个爬虫同进程并发）；JSON 接口指向 mock 站。

    mock 数据的报告期不一定命中筛选，断言以必定产出的高管 / 高管变动两个爬虫为准。
    """
    ex = EXAMPLES / "eastmoney_fin_report_crawler"
    # 各爬虫 custom_settings 里 DOWNLOAD_DELAY 为 3~5 秒，只抓 1 只股票（每个爬虫 1 个请求）
    env = {"EASTMONEY_API_BASE": ctx.site(), "EASTMONEY_STOCKS": "603129.SH"}
    env.update(
        _write_overlay(
            ctx.tmp, "eastmoney_fin_report_crawler.settings", RUN_MODE="standalone"
        )
    )
    output = _run([ex / "run.py"], cwd=ctx.tmp, env=env, pythonpath=[ex])
    assert _item_count(output) >= 2, output[-3000:]


def smoke_infoq_dynamic_test(ctx):
    """仅加载：settings（含 settings_no_limit）可导入、全部爬虫类可加载并实例化。

    运行需要 CloakBrowser/Playwright 浏览器，CI 不安装浏览器。
    """
    ex = EXAMPLES / "infoq_dynamic_test"
    script = ctx.tmp / "load_infoq.py"
    script.write_text(
        textwrap.dedent(
            """
            from crawlo.project import get_settings
            from crawlo.settings.setting_manager import SettingManager
            from crawlo.spider.loader import SpiderLoader

            settings = get_settings()
            loader = SpiderLoader.from_settings(settings)
            names = sorted(loader.list())
            for name in names:
                loader.load(name)()
            SettingManager().set_settings("infoq_dynamic_test.settings_no_limit")
            print("LOADED", ",".join(names))
            """
        ),
        encoding="utf-8",
    )
    env = {"CRAWLO_SETTINGS_MODULE": "infoq_dynamic_test.settings"}
    output = _run([script], cwd=ctx.tmp, env=env, pythonpath=[ex])
    loaded = re.search(r"LOADED (\S+)", output).group(1).split(",")
    assert "infoq_spider" in loaded and len(loaded) >= 4, loaded


def smoke_mcp_quickstart(ctx):
    """完整运行客户端：stdio 拉起 crawlo-mcp 服务器 → list_tools → fetch(mock) → status。"""
    pytest.importorskip("mcp")
    ex = EXAMPLES / "mcp_quickstart"
    output = _run(
        [ex / "client_example.py"],
        cwd=ctx.tmp,
        env={"MCP_EXAMPLE_URL": f"{ctx.site()}/hello"},
    )
    assert "可用工具" in output and "fetch" in output
    assert "Hello from DOC-05 mock site" in output, output[-3000:]


def smoke_plugin_hello_world(ctx):
    """完整运行：临时项目按示例 settings.py 用短名称启用插件，跑一个最小爬虫。"""
    proj = ctx.tmp / "hello_proj"
    pkg = proj / "hello_proj"
    (pkg / "spiders").mkdir(parents=True)
    (proj / "crawlo.cfg").write_text(
        "[settings]\ndefault = hello_proj.settings\n", encoding="utf-8"
    )
    (pkg / "__init__.py").write_text("", encoding="utf-8")
    (pkg / "settings.py").write_text(
        textwrap.dedent(
            """
            from plugin_hello_world import register_plugins

            register_plugins()

            from plugin_hello_world.settings import *  # noqa: F401,F403

            SPIDER_MODULES = ["hello_proj.spiders"]
            RUN_MODE = "standalone"
            """
        ),
        encoding="utf-8",
    )
    (pkg / "spiders" / "__init__.py").write_text("", encoding="utf-8")
    (pkg / "spiders" / "hello.py").write_text(
        textwrap.dedent(
            """
            import os

            from crawlo import Item, Spider


            class HelloSpider(Spider):
                name = "hello"

                def __init__(self, *args, **kwargs):
                    super().__init__(*args, **kwargs)
                    self.start_urls = [os.environ["HELLO_URL"]]

                def parse(self, response):
                    yield Item(title=response.xpath("//h1/text()").get())
            """
        ),
        encoding="utf-8",
    )
    output = _run(
        ["-m", "crawlo.cli", "run", "hello"],
        cwd=proj,
        env={"HELLO_URL": f"{ctx.site()}/hello"},
        pythonpath=[EXAMPLES],
    )
    assert "[hello_ext] spider opened: hello" in output, output[-3000:]
    assert "[hello_pipe] item #1" in output, output[-3000:]
    assert "Hello from DOC-05 mock site" in output


def smoke_scrapy_ofweek(ctx):
    """语法级：Scrapy 项目（不使用 Crawlo API），CI 不安装 Scrapy。

    本地装了 Scrapy 时额外导入爬虫类。
    """
    ex = EXAMPLES / "scrapy_ofweek"
    assert "crawlo" not in "".join(
        p.read_text(encoding="utf-8") for p in ex.rglob("*.py")
    ), "scrapy_ofweek 是 Scrapy 对照示例，不应引用 crawlo"
    try:
        import scrapy  # noqa: F401
    except ImportError:
        return
    script = ctx.tmp / "load_scrapy.py"
    script.write_text(
        "from scrapy_ofweek.spiders.ofweek_spider import OfweekSpider\n"
        "print('LOADED', OfweekSpider.name)\n",
        encoding="utf-8",
    )
    output = subprocess.run(
        [sys.executable, str(script)],
        cwd=str(ctx.tmp),
        env={**os.environ, "PYTHONPATH": str(ex)},
        capture_output=True,
        text=True,
        timeout=RUN_TIMEOUT,
    )
    assert output.returncode == 0, output.stderr[-3000:]


SMOKE_CASES = {
    "eastmoney_fin_report_crawler": smoke_eastmoney_fin_report_crawler,
    "infoq_dynamic_test": smoke_infoq_dynamic_test,
    "mcp_quickstart": smoke_mcp_quickstart,
    "ofweek_distributed": smoke_ofweek_distributed,
    "ofweek_spider": smoke_ofweek_spider,
    "ofweek_standalone": smoke_ofweek_standalone,
    "plugin_hello_world": smoke_plugin_hello_world,
    "real_world_catalog": smoke_real_world_catalog,
    "scrapy_ofweek": smoke_scrapy_ofweek,
    "simple_quickstart": smoke_simple_quickstart,
}


class _Ctx:
    """用例上下文：临时目录 + 按需取 fixture（只有分布式示例才起 Redis）。"""

    def __init__(self, request, tmp_path):
        self._request = request
        self.tmp = tmp_path

    def site(self) -> str:
        return self._request.getfixturevalue("mock_site")

    def redis_url(self) -> str:
        return self._request.getfixturevalue("redis_url")


def test_harness_fails_on_deprecated_setting(mock_site, tmp_path):
    """对照组：示例配置里出现已弃用的键（SET-09 改名的 ``INTERVAL``）时冒烟必须失败。"""
    ex = EXAMPLES / "simple_quickstart"
    env = {"OFWEEK_BASE_URL": mock_site}
    env.update(_write_overlay(tmp_path, "simple_quickstart.settings", INTERVAL=30))
    with pytest.raises(AssertionError, match="INTERVAL 已更名为 LOG_INTERVAL"):
        _run([ex / "run.py"], cwd=tmp_path, env=env, pythonpath=[ex])


def test_every_example_has_smoke_case():
    """新增示例必须同时在 SMOKE_CASES 里登记一条冒烟用例。"""
    dirs = sorted(
        p.name
        for p in EXAMPLES.iterdir()
        if p.is_dir() and not p.name.startswith((".", "_"))
    )
    assert dirs == sorted(SMOKE_CASES)


@pytest.mark.parametrize("example", sorted(SMOKE_CASES))
def test_example_smoke(example, request, tmp_path):
    _compile_sources(EXAMPLES / example, tmp_path)
    SMOKE_CASES[example](_Ctx(request, tmp_path))
