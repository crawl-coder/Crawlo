#!/usr/bin/python
# -*- coding:UTF-8 -*-
"""
统一指纹生成工具
================
提供一致的指纹生成方法，确保在框架各组件中生成的指纹保持一致。

特点:
- 算法优化: 请求指纹使用 MD5（高性能），数据指纹使用 SHA256（高准确）
- 格式一致: 相同数据在不同场景下生成相同指纹
- 高性能: 针对不同场景选择最优算法
- 易扩展: 支持不同类型数据的指纹生成
"""

import hashlib
import json
from typing import Any, Dict, Iterable, Optional
from w3lib.url import canonicalize_url

# ---------------------------------------------------------------------------
# 数据指纹模式开关（UTIL-07，[09 B22]）
# ---------------------------------------------------------------------------
# True（1.8 默认，= 旧行为）：嵌套 dict/set 的值直接 str()，键顺序/集合迭代顺序
#   不同 → 同一数据项指纹不同（item 去重漏判）。
# False：嵌套结构递归排序后序列化（稳定指纹）。顶层字段为标量（str/int/...）时
#   与旧指纹逐字相同，只有含嵌套 dict/list/tuple/set 值的数据项指纹会变化。
# 2.0 默认改为 False，3.0 删除开关。对应 setting：``LEGACY_ITEM_FINGERPRINT``。
_LEGACY_ITEM_FINGERPRINT = True

_SCALAR_TYPES = (str, int, float, bool, type(None))


def set_legacy_item_fingerprint(enabled: bool) -> None:
    """设置进程级默认数据指纹模式（由去重管道按 ``LEGACY_ITEM_FINGERPRINT`` 设置）。

    单次调用可用 ``generate_data_fingerprint(data, legacy=...)`` 覆盖。
    """
    global _LEGACY_ITEM_FINGERPRINT
    _LEGACY_ITEM_FINGERPRINT = bool(enabled)


def is_legacy_item_fingerprint() -> bool:
    """当前进程级默认数据指纹模式（True = 旧的不稳定模式）"""
    return _LEGACY_ITEM_FINGERPRINT


def _normalize(value: Any) -> Any:
    """把任意值递归转换为可确定性 JSON 序列化的结构（dict 键转 str，set 排序）"""
    if isinstance(value, _SCALAR_TYPES):
        return value
    if hasattr(value, 'to_dict') and callable(value.to_dict):
        value = value.to_dict()
    elif hasattr(value, '_asdict') and callable(value._asdict):
        value = value._asdict()
    if isinstance(value, dict):
        return {str(k): _normalize(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_normalize(v) for v in value]
    if isinstance(value, (set, frozenset)):
        return sorted((_normalize(v) for v in value), key=_canonical_json)
    if isinstance(value, bytes):
        return value.decode('utf-8', errors='backslashreplace')
    return str(value)


def _canonical_json(value: Any) -> str:
    return json.dumps(
        value, sort_keys=True, ensure_ascii=False, separators=(',', ':'), default=str
    )


def _stable_value_str(value: Any) -> str:
    """稳定模式下单个顶层字段值的字符串形式：标量与旧模式一致（str），
    容器递归排序后序列化"""
    if isinstance(value, (dict, list, tuple, set, frozenset)) or (
        hasattr(value, 'to_dict') and callable(value.to_dict)
    ):
        return _canonical_json(_normalize(value))
    return str(value)


def generate_data_fingerprint(data: Any, *, legacy: Optional[bool] = None) -> str:
    """
    生成数据指纹

    基于数据内容生成唯一指纹，用于去重判断。
    使用 SHA256 算法确保数据准确性。

    :param data: 要生成指纹的数据（支持 dict, Item, namedtuple, str 等类型）
    :param legacy: True 使用旧算法（嵌套结构键顺序敏感）；False 使用稳定算法；
        None（默认）取进程级开关（``set_legacy_item_fingerprint``，1.8 默认 True）
    :return: 数据指纹（hex string，64字符）
    """
    if legacy is None:
        legacy = _LEGACY_ITEM_FINGERPRINT

    # 将数据转换为可序列化的字典
    if hasattr(data, 'to_dict'):
        # 支持 Item 等实现了 to_dict 方法的对象
        data_dict = data.to_dict()
    elif hasattr(data, '_asdict'):
        # 支持 namedtuple 对象
        data_dict = data._asdict()
    elif isinstance(data, dict):
        data_dict = data
    else:
        # 其他类型转换为字符串处理
        data_dict = {'__data__': str(data)}

    if legacy:
        # 旧算法：仅顶层排序，嵌套值直接 str()（键顺序敏感，[09 B22]）
        sorted_items = sorted(data_dict.items())
        fingerprint_string = '|'.join(
            [f"{k}={v}" for k, v in sorted_items if v is not None]
        )
    else:
        # 稳定算法：顶层按 str(key) 排序（容忍混合类型键），嵌套结构递归排序
        sorted_items = sorted(data_dict.items(), key=lambda kv: str(kv[0]))
        fingerprint_string = '|'.join(
            [f"{k}={_stable_value_str(v)}" for k, v in sorted_items if v is not None]
        )

    # 使用 SHA256 生成固定长度的指纹（数据去重需要高准确性）
    return hashlib.sha256(fingerprint_string.encode('utf-8')).hexdigest()


def generate_request_fingerprint(
    method: str,
    url: str,
    body: bytes = b'',
    headers: Dict[str, str] = None,
    meta: Dict[str, Any] = None,
    include_headers: Iterable[str] = None,
) -> str:
    """
    生成请求指纹

    默认基于 method、规范化 URL 与 body 生成唯一指纹
    （与 Scrapy 默认行为一致：headers/meta 不参与，避免随机 UA、
    按请求变化的 Cookie 等导致同一 URL 去重失效）。
    使用 MD5 算法确保高性能（请求去重频率极高，不需要密码学安全）。

    :param method: HTTP方法
    :param url: 请求URL
    :param body: 请求体
    :param headers: 请求头（仅在 ``include_headers`` 显式指定时参与指纹）
    :param meta: 元数据（由调用方预先筛选，如 ``DUPEFILTER_INCLUDE_META``）
    :param include_headers: 纳入指纹的 header 名称列表（大小写不敏感）；
        为空/None 时所有 headers 均不参与指纹
    :return: 请求指纹（hex string，32字符）
    """
    hash_func = hashlib.md5()  # nosec B324

    hash_func.update(method.encode('utf-8'))
    hash_func.update(canonicalize_url(url).encode('utf-8'))
    hash_func.update(body or b'')

    # headers：默认不参与；显式指定 include_headers 时才纳入指定项
    if include_headers and headers:
        header_map = {str(k).lower(): v for k, v in headers.items()}
        for name in sorted({str(h).lower() for h in include_headers}):
            value = header_map.get(name)
            if value is None:
                continue
            hash_func.update(f"{name}:{value}".encode('utf-8'))

    # meta：调用方预先筛选后传入（如 DUPEFILTER_INCLUDE_META），全部参与
    if meta:
        for key in sorted(meta.keys(), key=str):
            hash_func.update(f"meta_{key}:{str(meta[key])}".encode('utf-8'))

    return hash_func.hexdigest()


class FingerprintGenerator:
    """指纹生成器类"""

    @staticmethod
    def item_fingerprint(item, *, legacy: Optional[bool] = None) -> str:
        """
        生成数据项指纹

        :param item: 数据项
        :param legacy: 见 ``generate_data_fingerprint``；None 取进程级开关
        :return: 指纹字符串
        """
        return generate_data_fingerprint(item, legacy=legacy)

    @staticmethod
    def request_fingerprint(
        method: str,
        url: str,
        body: bytes = b'',
        headers: Dict[str, str] = None,
        meta: Dict[str, Any] = None,
        include_headers: Iterable[str] = None,
    ) -> str:
        """
        生成请求指纹

        :param method: HTTP方法
        :param url: 请求URL
        :param body: 请求体
        :param headers: 请求头（默认不参与指纹，与 Scrapy 一致）
        :param meta: 元数据（调用方预先筛选后传入）
        :param include_headers: 纳入指纹的 header 名称（大小写不敏感）；
            1.8 起透传给 ``generate_request_fingerprint``（此前无法通过本类指定）
        :return: 请求指纹（hex string，32字符）
        """
        return generate_request_fingerprint(
            method, url, body, headers, meta, include_headers=include_headers
        )

    @staticmethod
    def data_fingerprint(data: Any) -> str:
        """
        生成通用数据指纹（取进程级开关，见 ``set_legacy_item_fingerprint``）

        :param data: 任意数据
        :return: 指纹字符串
        """
        return generate_data_fingerprint(data)
