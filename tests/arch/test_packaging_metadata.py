#!/usr/bin/python
# -*- coding: UTF-8 -*-
"""
打包元数据守护（1.8.0 首次以 1.8 发布到 PyPI，元数据上传后不能改）
================================================================

1. ``all`` extra 只由其他 extras 的引用组成（并集），不单独列包——曾混入与核心 redis
   冲突的 redis-py-cluster（要求 redis<4）导致 ``pip install crawlo[all]`` 无法解析；
2. 已确认无代码使用的历史依赖不得回到任何 extra；
3. 代码依赖的最低版本：redis.asyncio 的 ``aclose()``（redis 5.0.1）、curl_cffi 的
   ``impersonate='chrome136'``（curl-cffi 0.11）；
4. requirements.txt 的核心依赖与 setup.cfg install_requires 一致；
5. classifiers / project_urls / license 等元数据完整。
"""

import configparser
import re
from pathlib import Path

from packaging.requirements import Requirement
from packaging.version import Version

ROOT = Path(__file__).resolve().parents[2]


def _raw_cfg():
    cfg = configparser.ConfigParser(interpolation=None)
    cfg.read(ROOT / "setup.cfg", encoding="utf-8")
    return cfg


def _lines(value):
    return [
        line.strip()
        for line in value.splitlines()
        if line.strip() and not line.strip().startswith("#")
    ]


def _reqs(value):
    return [Requirement(line) for line in _lines(value)]


def _min_version(req):
    lows = [Version(s.version) for s in req.specifier if s.operator in (">=", "==")]
    assert lows, f"{req} 缺少下限"
    return max(lows)


def test_all_extra_is_union_of_other_extras():
    extras = _raw_cfg()["options.extras_require"]
    all_lines = _lines(extras["all"])
    refs = []
    for line in all_lines:
        match = re.fullmatch(r"%\(([\w-]+)\)s", line)
        assert match, f"all 只应引用其他 extras，不应直接列包: {line!r}"
        refs.append(match.group(1))
    # 每个 extra（除 all 自身及被 db-all 聚合的数据库子项）都要进 all
    covered = set(refs)
    if "db-all" in covered:
        covered |= {
            m.group(1)
            for line in _lines(extras["db-all"])
            if (m := re.fullmatch(r"%\(([\w-]+)\)s", line))
        }
    missing = set(extras) - {"all"} - covered
    assert not missing, f"all 缺少这些 extras: {sorted(missing)}"


def test_no_unused_legacy_dependencies():
    cfg = configparser.ConfigParser()  # 展开 %(x)s 引用
    cfg.read(ROOT / "setup.cfg", encoding="utf-8")
    text = "\n".join(
        [cfg.get("options", "install_requires")]
        + [cfg.get("options.extras_require", k) for k in cfg["options.extras_require"]]
    ).lower()
    for name in ("redis-py-cluster", "pyexecjs", "bitarray", "aioredis"):
        assert name not in text, f"{name} 无代码使用，不应出现在依赖中"


def test_all_extra_resolves_without_conflicts():
    """展开后的 all：同名包的约束不能互相矛盾（如 pymongo 的两个下限）"""
    cfg = configparser.ConfigParser()
    cfg.read(ROOT / "setup.cfg", encoding="utf-8")
    seen = {}
    for req in _reqs(cfg.get("options.extras_require", "all")):
        key = req.name.lower()
        seen.setdefault(key, set()).add(str(req.specifier))
    dup = {k: v for k, v in seen.items() if len(v) > 1}
    assert not dup, f"all 中同一包有不同约束: {dup}"


def test_core_dependency_lower_bounds():
    reqs = {r.name.lower(): r for r in _reqs(_raw_cfg()["options"]["install_requires"])}
    assert _min_version(reqs["redis"]) >= Version("5.0.1"), (
        "代码使用 redis.asyncio 的 aclose()"
    )
    assert _min_version(reqs["curl-cffi"]) >= Version("0.11.0"), (
        "默认 impersonate 为 chrome136"
    )
    assert _min_version(reqs["lxml"]) >= Version("6.0.1"), (
        "需要 3.10–3.14 均有 wheel 的版本"
    )
    for req in reqs.values():
        if req.name != "tzdata":
            _min_version(req)


def test_requirements_txt_matches_install_requires():
    install = {str(r) for r in _reqs(_raw_cfg()["options"]["install_requires"])}
    text = (ROOT / "requirements.txt").read_text(encoding="utf-8")
    core = text.split("\n\n", 1)[0]
    listed = {
        str(Requirement(line.split("  #", 1)[0].strip())) for line in _lines(core)
    }
    assert listed == install, (
        f"requirements.txt 核心段与 setup.cfg 不一致：\n"
        f"  仅 requirements.txt: {sorted(listed - install)}\n"
        f"  仅 setup.cfg: {sorted(install - listed)}"
    )


def test_metadata_fields():
    meta = _raw_cfg()["metadata"]
    classifiers = set(_lines(meta["classifiers"]))
    for minor in range(10, 15):
        assert f"Programming Language :: Python :: 3.{minor}" in classifiers
    assert "Framework :: AsyncIO" in classifiers
    assert "Typing :: Typed" in classifiers
    # PEP 639：有 license_expression 时不得再写 License :: 分类（setuptools 会报错）
    assert meta["license_expression"] == "BSD-3-Clause"
    assert not any(c.startswith("License ::") for c in classifiers)
    assert "Redistribution and use in source and binary forms" in (
        ROOT / "LICENSE"
    ).read_text(encoding="utf-8"), "LICENSE 应为 BSD-3-Clause 文本"
    assert not meta["url"].endswith(".git")
    assert not meta["description"].rstrip().endswith("。")
    urls = dict(
        (k.strip(), v.strip())
        for k, v in (line.split("=", 1) for line in _lines(meta["project_urls"]))
    )
    assert set(urls) >= {"Documentation", "Changelog", "Issues", "Source"}
    assert all(u.startswith("https://") for u in urls.values())


def test_build_backend_supports_license_expression():
    """setup.cfg 的 license_expression 需要 setuptools>=77（更早版本静默丢弃许可证）"""
    text = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    match = re.search(r'requires = \["setuptools>=([\d.]+)"', text)
    assert match and Version(match.group(1)) >= Version("77.0.3")
