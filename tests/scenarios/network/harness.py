"""场景测试的爬虫运行器：用 ``CrawlerProcess`` + Spider 真实抓取 mock 站点并收集结果。

- ``run_crawl()``：按 (下载器, 引擎) 组合运行一个爬虫，返回最终统计、关闭原因、耗时、
  回调 / errback 事件与运行期间 WARNING 以上的日志记录；整个运行有硬超时（挂死即失败）。
- ``make_spider()``：由请求列表构造探测爬虫，callback / errback 把结果按 ``meta['case']``
  记录为事件。
- ``assert_clean_logs()``：断言没有"未处理异常"类日志（未取回的任务异常、未关闭会话、
  回调 / errback 自身抛错、CRITICAL 等）；下载失败的 ERROR 日志属于框架既定行为，放行。
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, Iterable, List, Optional

from crawlo import Request, Spider

#: 协议下载器；``hybrid`` 表示默认的 HybridDownloader（协议请求委托给 aiohttp）
DOWNLOADERS = ["aiohttp", "httpx", "curl_cffi", "hybrid"]
#: (名称, LEGACY_ENGINE)
ENGINES = [("runtime", False), ("legacy", True)]

COMBOS = [(dl, eng, legacy) for dl in DOWNLOADERS for eng, legacy in ENGINES]
COMBO_IDS = [f"{dl}-{eng}" for dl, eng, _ in COMBOS]


@dataclass
class Combo:
    downloader: str
    engine: str
    legacy: bool

    @property
    def id(self) -> str:
        return f"{self.downloader}-{self.engine}"

    @property
    def lib(self) -> str:
        """实际发请求的协议库（hybrid 默认委托 aiohttp）"""
        return "aiohttp" if self.downloader == "hybrid" else self.downloader


@dataclass
class CrawlResult:
    stats: Dict[str, Any]
    close_reason: Optional[str]
    elapsed: float
    events: List[dict]
    records: List[logging.LogRecord] = field(default_factory=list)

    def stat(self, key: str, default: int = 0):
        return self.stats.get(key, default)

    def by_case(self) -> Dict[str, List[dict]]:
        out: Dict[str, List[dict]] = {}
        for ev in self.events:
            out.setdefault(ev.get("case"), []).append(ev)
        return out

    def one(self, case: str) -> dict:
        evs = self.by_case().get(case, [])
        assert len(evs) == 1, f"{case}: 期望 1 个事件，实际 {len(evs)}: {evs}"
        return evs[0]

    def error_messages(self) -> List[str]:
        return [r.getMessage() for r in self.records if r.levelno >= logging.ERROR]


# ---------------------------------------------------------------------------
# 日志收集
# ---------------------------------------------------------------------------


class _RecordCollector:
    """crawlo 的 logger 不向上传播，挂在 Logger.handle 上收集所有达到级别的记录"""

    def __init__(self, level: int = logging.WARNING) -> None:
        self.level = level
        self.records: List[logging.LogRecord] = []
        self._orig = None

    def __enter__(self):
        collector = self
        orig = logging.Logger.handle
        self._orig = orig

        def handle(logger_self, record):
            if record.levelno >= collector.level:
                collector.records.append(record)
            return orig(logger_self, record)

        logging.Logger.handle = handle  # type: ignore[method-assign]
        return self

    def __exit__(self, *exc):
        logging.Logger.handle = self._orig  # type: ignore[method-assign]
        return False


#: 视为"未处理异常 / 资源泄漏"的日志片段
_UNHANDLED_PATTERNS = (
    "Task exception was never retrieved",
    "Unclosed client session",
    "Unclosed connector",
    "Unclosed connection",
    "Exception in callback",
    "was never awaited",
    "回调处理失败",
    "errback 执行失败",
    "Exception ignored",
    "Unhandled",
)


def unhandled_records(records: Iterable[logging.LogRecord]) -> List[str]:
    bad = []
    for r in records:
        msg = r.getMessage()
        if r.levelno >= logging.CRITICAL or any(p in msg for p in _UNHANDLED_PATTERNS):
            bad.append(f"[{r.name}] {r.levelname}: {msg[:300]}")
    return bad


def assert_clean_logs(result: CrawlResult) -> None:
    bad = unhandled_records(result.records)
    assert not bad, "出现未处理异常 / 资源泄漏日志:\n" + "\n".join(bad)


# ---------------------------------------------------------------------------
# 探测爬虫
# ---------------------------------------------------------------------------


def _probe_response(response) -> dict:
    ev: Dict[str, Any] = {
        "kind": "cb",
        "url": response.url,
        "status": response.status,
        "body_len": len(response.body or b""),
        "headers": {str(k).lower(): v for k, v in dict(response.headers).items()},
    }
    return ev


def _probe_failure(failure) -> dict:
    exc = getattr(failure, "value", failure)
    original = getattr(exc, "original", None) or getattr(exc, "__cause__", None)
    return {
        "kind": "eb",
        "exc": type(exc).__name__,
        "msg": str(exc)[:500],
        "original": type(original).__name__ if original is not None else None,
        "status": getattr(exc, "status", None),
    }


def make_spider(
    name: str,
    requests: Callable[["Spider"], Iterable[Request]],
    *,
    extract: Optional[Callable[[Any], dict]] = None,
    on_response: Optional[Callable[[Any, Any], Iterable]] = None,
    attrs: Optional[dict] = None,
):
    """构造探测爬虫。``requests(spider)`` 产出种子请求（可用 ``spider.parse`` / ``spider.on_error``）；
    每个响应 / 失败按 ``meta['case']`` 记录事件；``extract(response)`` 可补充事件字段；
    ``on_response(spider, response)`` 可产出后续请求 / 数据项。"""
    events: List[dict] = []

    def start_requests(self):
        yield from requests(self)

    def parse(self, response):
        ev = _probe_response(response)
        ev["case"] = response.meta.get("case")
        ev["t"] = time.monotonic()
        if extract is not None:
            ev.update(extract(response))
        events.append(ev)
        if on_response is not None:
            yield from on_response(self, response) or ()
        else:
            # 带上 URL：内容相同的数据项会被默认的数据项去重丢弃
            yield {"case": ev["case"], "status": response.status, "url": response.url}

    def on_error(self, failure):
        ev = _probe_failure(failure)
        request = getattr(failure, "request", None)
        ev["case"] = request.meta.get("case") if request is not None else None
        ev["url"] = getattr(request, "url", None)
        ev["t"] = time.monotonic()
        events.append(ev)

    namespace = {
        "name": name,
        "start_requests": start_requests,
        "parse": parse,
        "on_error": on_error,
        "events": events,
        **(attrs or {}),
    }
    return type(f"Probe_{name}", (Spider,), namespace)


# ---------------------------------------------------------------------------
# 运行
# ---------------------------------------------------------------------------

BASE_SETTINGS = {
    "LOG_LEVEL": "WARNING",
    "LOG_FILE": None,
    "QUEUE_TYPE": "memory",
    "FILTER_CLASS": "crawlo.filters.memory_filter.MemoryFilter",
    "DOWNLOAD_DELAY": 0,
    "RANDOMNESS": False,
    "CONCURRENCY": 16,
    "MAX_RETRY_TIMES": 0,
    "DOWNLOAD_TIMEOUT": 10,
}


def combo_settings(combo: Combo) -> dict:
    settings = {"LEGACY_ENGINE": combo.legacy}
    if combo.downloader == "hybrid":
        settings["DOWNLOADER"] = "crawlo.downloader.HybridDownloader"
        settings["DOWNLOADER_TYPE"] = None
    else:
        settings["DOWNLOADER_TYPE"] = combo.downloader
    return settings


def run_crawl(
    spider_cls,
    combo: Combo,
    settings: Optional[dict] = None,
    *,
    hard_timeout: float = 60.0,
) -> CrawlResult:
    from crawlo.crawler import CrawlerProcess
    from crawlo.settings.setting_manager import SettingManager

    merged = {**BASE_SETTINGS, **combo_settings(combo), **(settings or {})}

    async def go():
        return await asyncio.wait_for(
            CrawlerProcess(SettingManager()).crawl(spider_cls, settings=merged),
            hard_timeout,
        )

    start = time.monotonic()
    with _RecordCollector() as collector:
        try:
            crawler = asyncio.run(go())
        except asyncio.TimeoutError as exc:  # pragma: no cover - 挂死时给出明确失败
            raise AssertionError(
                f"爬虫 {spider_cls.name} 在 {hard_timeout}s 内未结束（挂死）"
            ) from exc
    elapsed = time.monotonic() - start
    result = CrawlResult(
        stats=dict(crawler.final_stats or {}),
        close_reason=crawler.close_reason,
        elapsed=elapsed,
        events=list(spider_cls.events),
        records=collector.records,
    )
    return result


def record_measurement(test_id: str, combo: Combo, result: CrawlResult, **extra):
    """设置了 CRAWLO_SCN_RESULTS（文件路径）时，以 JSON 行追加记录本次实测数据"""
    path = os.environ.get("CRAWLO_SCN_RESULTS")
    if not path:
        return
    keys = (
        "response_received_count",
        "item_successful_count",
        "retry_count",
        "downloader/exception_count",
        "request_scheduler_count",
        "offsite_request_count",
        "response_total_bytes",
    )
    row = {
        "test": test_id,
        "combo": combo.id,
        "elapsed": round(result.elapsed, 3),
        "reason": result.close_reason,
        "stats": {
            k: v
            for k, v in result.stats.items()
            if k in keys
            or k.startswith(
                (
                    "download_error/",
                    "downloader/exception_type_count/",
                    "response_status_code/",
                    "response_filtered/",
                )
            )
        },
        **extra,
    }
    with open(path, "a", encoding="utf-8") as f:
        f.write(json.dumps(row, ensure_ascii=False, default=str) + "\n")


__all__ = [
    "COMBOS",
    "COMBO_IDS",
    "Combo",
    "CrawlResult",
    "DOWNLOADERS",
    "ENGINES",
    "assert_clean_logs",
    "make_spider",
    "record_measurement",
    "run_crawl",
    "unhandled_records",
]
