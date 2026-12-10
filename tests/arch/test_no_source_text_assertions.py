#!/usr/bin/python
# -*- coding: UTF-8 -*-
"""TEST-01 守护：测试只断言行为，不读取框架源码文本（a1 退出标准：tests 中 getsource = 0）"""

from pathlib import Path

TESTS = Path(__file__).resolve().parents[1]
FORBIDDEN = ("inspect.getsource", "getsource(")


def test_no_getsource_in_tests():
    offenders = []
    for path in TESTS.rglob("*.py"):
        if path.name == Path(__file__).name:
            continue
        text = path.read_text(encoding="utf-8")
        if any(token in text for token in FORBIDDEN):
            offenders.append(str(path.relative_to(TESTS)))
    assert not offenders, f"以下测试读取了源码文本，请改为行为断言：{offenders}"
