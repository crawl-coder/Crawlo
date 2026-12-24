"""SCN-A 编码：GBK / GB18030 / Big5 / Shift_JIS 页面（Content-Type 声明、meta 声明、都不声明）、
UTF-8 BOM、错误声明；断言 ``response.text`` 与选择器结果。"""

from __future__ import annotations

import pytest

from crawlo import Request

from .harness import assert_clean_logs, make_spider, record_measurement, run_crawl
from .mock_site import ENC_TEXT

pytestmark = pytest.mark.scenario

CODECS = ["gbk", "gb18030", "big5", "shift_jis"]
MODES = ["header", "meta", "none"]


def _extract(response):
    try:
        return {
            "encoding": response.encoding,
            "p_text": response.css("#t::text").get(),
            "title": response.xpath("//title/text()").get(),
            "text_ok": None,
        }
    except Exception as exc:
        return {"extract_error": f"{type(exc).__name__}: {exc}"}


@pytest.mark.timeout(60)
def test_cjk_encodings(servers, site, combo):
    base = servers.base
    k = combo.id

    def requests(spider):
        for codec in CODECS:
            for mode in MODES + ["bom", "wrong"]:
                yield Request(
                    f"{base}/enc/{codec}/{mode}?k=enc-{codec}-{mode}-{k}",
                    errback=spider.on_error,
                    meta={"case": f"{codec}/{mode}"},
                )

    spider = make_spider(f"scn_enc_{k}".replace("-", "_"), requests, extract=_extract)
    result = run_crawl(spider, combo)
    detected = {}
    wrong = {}
    for codec in CODECS:
        expected = ENC_TEXT[codec]
        for mode in MODES + ["bom"]:
            ev = result.one(f"{codec}/{mode}")
            assert "extract_error" not in ev, ev
            detected[f"{codec}/{mode}"] = ev["encoding"]
            assert ev["p_text"] == expected, (codec, mode, ev["encoding"], ev["p_text"])
            assert ev["title"] == expected, (codec, mode)
        # 错误声明（声明 iso-8859-1、实际是东亚编码）：不崩溃；记录实际解码结果
        ev = result.one(f"{codec}/wrong")
        assert "extract_error" not in ev, ev
        wrong[codec] = (ev["encoding"], ev["p_text"] == expected)
    assert result.close_reason == "finished"
    assert_clean_logs(result)
    record_measurement("encodings", combo, result, detected=detected, wrong_decl=wrong)
