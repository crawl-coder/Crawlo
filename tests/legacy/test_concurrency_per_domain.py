"""
TEST-11 开关矩阵：CONCURRENCY_PER_DOMAIN 两种取值的行为用例

0（默认，等同旧行为"无按域名限制"）：同一域名可占满全部 CONCURRENCY 槽；
正整数（新行为）：同一域名同时在途的请求数不超过该值，其他域名不受影响（CORE-04）。
只经新运行时（RuntimeEngine 构造的 Limiter）生效。
"""

import asyncio
from unittest.mock import MagicMock

from crawlo import Request
from crawlo.core.runtime import RuntimeEngine
from crawlo.settings.setting_manager import SettingManager


def _limiter(per_domain):
    crawler = MagicMock()
    crawler.settings = SettingManager()
    crawler.settings.set("CONCURRENCY", 4)
    crawler.settings.set("CONCURRENCY_PER_DOMAIN", per_domain)
    crawler.settings.set("DOWNLOAD_DELAY", 0)
    return RuntimeEngine(crawler).limiter


async def test_zero_old_value_same_domain_uses_all_slots():
    limiter = _limiter(0)
    slots = [await limiter.acquire(Request(f"http://a.com/{i}")) for i in range(4)]
    assert limiter.in_use == 4
    for slot in slots:
        limiter.release(slot)


async def test_positive_new_value_caps_same_domain():
    limiter = _limiter(1)
    first = await limiter.acquire(Request("http://a.com/1"))
    blocked = asyncio.ensure_future(limiter.acquire(Request("http://a.com/2")))
    await asyncio.sleep(0.01)
    assert not blocked.done()  # 同域名第二个请求等待槽释放
    other = await asyncio.wait_for(
        limiter.acquire(Request("http://b.com/1")), timeout=0.5
    )
    assert limiter.in_use == 2  # 其他域名不受影响
    limiter.release(first)
    second = await asyncio.wait_for(blocked, timeout=0.5)
    limiter.release(second)
    limiter.release(other)
    assert limiter.in_use == 0
