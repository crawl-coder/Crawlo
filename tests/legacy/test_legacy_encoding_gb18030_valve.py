#!/usr/bin/python
# -*- coding: UTF-8 -*-
"""
TEST-11 开关矩阵：LEGACY_ENCODING_GB18030_VALVE 新旧两种取值的行为用例（HTTP-02）

Crawler 初始化时按本开关设置 ``EncodingDetector.legacy_gb18030_valve``；这里直接设置该类属性
（monkeypatch 自动恢复），对无 charset 声明的韩文 EUC-KR 页面做检测：

- False（1.8 默认）：检测正确，按 EUC-KR 系编码解码后与原文一致；
- True（1.7 判定）：GB18030 安全阀覆盖 chardet 结果，误判为 gb18030（[09 B5]）。
两种取值下无声明的简体中文 GBK 页面都能正确解码。
"""

import pytest

from crawlo.http._encoding import EncodingDetector

KO = (
    "서울은 대한민국의 수도이자 최대 도시입니다. 경복궁과 창덕궁 같은 조선 시대의 궁궐과 "
    "남산타워, 한강 공원 등 다양한 명소가 있습니다. 서울의 지하철은 노선이 많고 편리하여 시민과 관광객 모두에게 "
    "중요한 교통수단입니다. 한국 음식은 김치, 불고기, 비빔밥 등이 유명하며 세계적으로 사랑받고 있습니다."
)
ZH = (
    "北京是中华人民共和国的首都，也是全国的政治中心、文化中心、国际交往中心和科技创新中心。"
    "这座城市拥有三千多年的建城史和八百多年的建都史，故宫、天坛、长城等名胜古迹吸引着来自世界各地的游客。"
)


def _page(text):
    body = "".join(f"<p>{text}</p>\n" for _ in range(3))
    return f"<html><head><title>t</title></head><body>\n{body}</body></html>"


@pytest.fixture
def valve(monkeypatch):
    def set_valve(value):
        monkeypatch.setattr(EncodingDetector, 'legacy_gb18030_valve', value)

    return set_valve


def _detect(text, enc):
    html = _page(text)
    body = html.encode(enc)
    detected = EncodingDetector.detect(body)
    return detected, body.decode(detected, errors='replace') == html


def test_new_false_korean_page_detected_correctly(valve):
    valve(False)
    detected, ok = _detect(KO, 'euc_kr')
    assert ok, detected


def test_old_true_korean_page_misjudged_as_gb18030(valve):
    valve(True)
    detected, ok = _detect(KO, 'euc_kr')
    assert detected.lower().replace('-', '') == 'gb18030'
    assert not ok


@pytest.mark.parametrize('legacy', [False, True])
def test_chinese_gbk_page_correct_in_both_modes(valve, legacy):
    valve(legacy)
    detected, ok = _detect(ZH, 'gbk')
    assert ok, detected
