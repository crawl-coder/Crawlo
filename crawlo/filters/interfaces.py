#!/usr/bin/python
# -*- coding: UTF-8 -*-
"""
过滤器层接口定义
================
IFilter（请求去重过滤器接口）。

QUE-12（1.8）：``IFilter`` 已弃用（框架内零引用，过滤器统一继承
``crawlo.filters.BaseFilter``），计划 2.0 删除；仅通过模块 ``__getattr__`` 提供并发出
DeprecationWarning，返回同一个类对象，isinstance 判断不受影响。
"""

import warnings
from abc import abstractmethod
from typing import TYPE_CHECKING, Any, Protocol, runtime_checkable

if TYPE_CHECKING:
    # 只用于类型注解；crawlo.http 位于 filters 之下（方案 3.14.1），方向正确
    from crawlo.http.request import Request


# ==================== 过滤器接口 ====================


@runtime_checkable
class _IFilter(Protocol):
    """
    请求去重过滤器接口

    负责识别和过滤重复请求。

    实现示例：
        class MemoryFilter(IFilter):
            def __init__(self):
                self._fingerprints = set()

            def requested(self, request: "Request") -> bool:
                fp = self._get_fingerprint(request)
                if fp in self._fingerprints:
                    return True
                self._fingerprints.add(fp)
                return False
    """

    @abstractmethod
    def requested(self, request: 'Request') -> bool:
        """
        检查请求是否重复

        Args:
            request: 请求对象

        Returns:
            bool: True 表示重复（已请求过），False 表示新请求
        """
        ...

    @abstractmethod
    def add_fingerprint(self, fp: str) -> None:
        """
        添加请求指纹

        Args:
            fp: 请求指纹字符串
        """
        ...

    @abstractmethod
    def __contains__(self, fp: str) -> bool:
        """
        检查指纹是否存在

        Args:
            fp: 请求指纹字符串

        Returns:
            bool: 是否已存在
        """
        ...

    def close(self) -> None:
        """
        关闭过滤器并清理资源（可选实现）
        """
        ...

    @classmethod
    def create_instance(cls, *args, **kwargs) -> '_IFilter':
        """
        创建过滤器实例的工厂方法
        """
        ...


# QUE-12：IFilter 已弃用，不再列入 __all__，仍可经 __getattr__ 访问
__all__: list = []


def __getattr__(name: str) -> Any:
    if name == 'IFilter':
        warnings.warn(
            "crawlo.filters.interfaces.IFilter 已弃用（计划 2.0 删除），"
            "请改为继承 crawlo.filters.BaseFilter",
            DeprecationWarning,
            stacklevel=2,
        )
        return _IFilter
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
