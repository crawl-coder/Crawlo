#!/usr/bin/python
# -*- coding: UTF-8 -*-
"""SET-03：唯一转换规则；旧输入结果不变，只放宽接受范围"""

import pytest

from crawlo.settings._env_config import EnvConfigManager
from crawlo.settings.setting_manager import SettingManager
from crawlo.settings.validation import _BOOL_STRINGS
from crawlo.utils.coerce import BOOL_STRINGS, parse_bool
from crawlo.utils.misc import _ConfigUtils as ConfigUtils  # 公开名已弃用（b1 核对）
from crawlo.utils.misc import get_browser_config_bool, safe_get_config

OLD_TRUE = [True, 1, "1", "true", "True", " TRUE "]
OLD_FALSE = [False, 0, "0", "false", "False"]
NEW_TRUE = ["yes", "on", "YES"]
NEW_FALSE = ["no", "off", "Off"]


@pytest.mark.parametrize("value", OLD_TRUE + NEW_TRUE)
def test_get_bool_true(value):
    assert SettingManager({"K": value}).get_bool("K") is True


@pytest.mark.parametrize("value", OLD_FALSE + NEW_FALSE)
def test_get_bool_false(value):
    assert SettingManager({"K": value}).get_bool("K") is False


def test_get_bool_still_rejects_garbage():
    with pytest.raises(ValueError):
        SettingManager({"K": "maybe"}).get_bool("K")


@pytest.mark.parametrize(
    "value, expected",
    [
        ("1", True),
        ("true", True),
        ("abc", True),
        ("0", False),
        ("no", False),
        ("off", False),
        ("", False),
        (2, True),
    ],
)
def test_safe_get_config_bool_unchanged(value, expected):
    assert safe_get_config({"K": value}, "K", None, bool) is expected


@pytest.mark.parametrize(
    "value, expected",
    [
        ("1", True),
        ("true", True),
        ("yes", True),
        ("on", True),
        ("0", False),
        ("x", False),
    ],
)
def test_env_and_config_utils_bool(monkeypatch, value, expected):
    monkeypatch.setenv("CRAWLO_SET03_PROBE", value)
    assert EnvConfigManager.get_env_var("CRAWLO_SET03_PROBE", None, bool) is expected
    assert ConfigUtils.get_config_value([{"K": value}], "K", None, bool) is expected


@pytest.mark.parametrize(
    "value, expected", [("1", True), ("true", True), ("on", True), ("x", False)]
)
def test_browser_config_bool(value, expected):
    assert (
        get_browser_config_bool({"PLAYWRIGHT_K": value}, "PLAYWRIGHT", "K") is expected
    )


def test_get_int_float_none_falls_back_to_default():
    settings = SettingManager({"N": None, "S": "7", "F": "2.5"})
    assert settings.get_int("N", 3) == 3
    assert settings.get_float("N", 1.5) == 1.5
    assert settings.get_int("S") == 7 and settings.get_float("F") == 2.5
    with pytest.raises(ValueError):
        SettingManager({"N": "abc"}).get_int("N")


def test_validation_shares_vocabulary():
    assert _BOOL_STRINGS == BOOL_STRINGS
    assert all(parse_bool(s) is not None for s in BOOL_STRINGS)
