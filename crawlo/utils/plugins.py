#!/usr/bin/python
# -*- coding: UTF-8 -*-
"""
统一插件注册表（BOOT-06）
=========================

一张表、按种类（kind）分区：middleware / pipeline / extension / downloader /
queue_backend / filter。各包原有的注册入口（``crawlo.plugin.register_*``、
``crawlo.downloader.register_downloader``、``crawlo.queue.queue_manager.register_queue_backend``）
都转发到这里；``DOWNLOADER_MAP`` 与队列后端构建器表就是本表对应分区的同一个 dict。

``load_object(path)`` 的解析顺序：

1. ``kind:name``，且 ``kind`` 是已知种类 → 只查该分区；
2. 含 ``.`` 或 ``:`` 的路径 → import（``module.attr`` 或 ``module:attr``），失败时保留原异常链；
3. 裸名 → 依次查各分区。
"""

import importlib
from typing import Any, Dict, List, Optional

KINDS = (
    "middleware",
    "pipeline",
    "extension",
    "downloader",
    "queue_backend",
    "filter",
)
# 类型前缀（配置中可写 ``middleware:name``）
PREFIX_MIDDLEWARE = "middleware"
PREFIX_PIPELINE = "pipeline"
PREFIX_EXTENSION = "extension"

# queue_backend 注册的是构建器（可调用对象），其余种类注册类
_CALLABLE_KINDS = {"queue_backend"}

_REGISTRY: Dict[str, Dict[Any, Any]] = {kind: {} for kind in KINDS}


def _logger():
    # 惰性获取：logging 可能尚未初始化，且避免导入期副作用
    from crawlo.logging import get_logger

    return get_logger(__name__)


def _check_kind(kind: str) -> None:
    if kind not in _REGISTRY:
        raise ValueError(f"未知插件种类: {kind!r}，可选: {', '.join(KINDS)}")


def registry(kind: str) -> Dict[Any, Any]:
    """返回某种类的注册表（同一个 dict 对象，供兼容旧映射表使用）"""
    _check_kind(kind)
    return _REGISTRY[kind]


def install_registry(kind: str, mapping: Dict[Any, Any]) -> None:
    """用自定义映射对象替换某分区（如下载器的懒加载映射，DL-02）"""
    _check_kind(kind)
    _REGISTRY[kind] = mapping


def register(kind: str, name: Any, obj: Any, *, log: bool = True) -> None:
    """注册插件。``name`` 通常为字符串；queue_backend 允许使用 QueueType 枚举"""
    _check_kind(kind)
    if name is None or (isinstance(name, str) and not name):
        raise ValueError(f"{kind} 名称必须是非空字符串，got {name!r}")
    if obj is None:
        raise ValueError(f"{kind} 不能为 None")
    if kind in _CALLABLE_KINDS:
        if not callable(obj):
            raise ValueError(f"{kind} 必须是可调用对象")
    elif not isinstance(obj, type):
        raise ValueError(f"{kind} 必须是类对象，got {type(obj).__name__}")
    _REGISTRY[kind][name] = obj
    if log:
        target = f"{getattr(obj, '__module__', '?')}.{getattr(obj, '__name__', obj)}"
        label = getattr(name, "value", name)
        _logger().info(f"Registered {kind}: {label} -> {target}")


def unregister(kind: str, name: Any) -> bool:
    _check_kind(kind)
    return _REGISTRY[kind].pop(name, None) is not None


def get(kind: str, name: Any) -> Optional[Any]:
    _check_kind(kind)
    return _REGISTRY[kind].get(name)


def names(kind: Optional[str] = None) -> Dict[str, List[str]]:
    kinds = [kind] if kind else list(KINDS)
    for k in kinds:
        _check_kind(k)
    return {k: sorted(str(getattr(n, "value", n)) for n in _REGISTRY[k]) for k in kinds}


def resolve(name: str) -> Optional[Any]:
    """按名称查注册表；未命中返回 None。

    只有 ``kind:`` 前缀是已知种类时才按前缀拆分（``pkg.mod:Obj`` 这样的路径不会被误当作
    短名称查表，BUG-9）；含 ``.`` 的名字视为路径，不查短名称。
    """
    kind, sep, short = name.partition(":")
    if sep and kind in _REGISTRY:
        return _REGISTRY[kind].get(short)
    if sep or "." in name:
        return None
    for kind in KINDS:
        obj = _REGISTRY[kind].get(name)
        if obj is not None:
            return obj
    return None


def load_object(path: str) -> Any:
    """按路径或注册名加载对象（见模块说明的解析顺序）"""
    obj = resolve(path)
    if obj is not None:
        return obj

    kind, sep, _ = path.partition(":")
    if sep and kind in _REGISTRY:
        raise ImportError(f"未注册的 {kind} 插件: {path!r}")

    if sep:
        module_path, attr = path.split(":", 1)
    elif "." in path:
        module_path, attr = path.rsplit(".", 1)
    else:
        raise ImportError(
            f"Could not load object from path '{path}': 既不是有效路径也不是已注册插件"
        )

    try:
        module = importlib.import_module(module_path)
    except ImportError as e:
        # 保留原异常链：模块存在但其依赖缺失时，用户需要看到真正缺的是什么（[10 A7]）
        raise ImportError(f"Could not load object from path '{path}': {e}") from e
    try:
        return getattr(module, attr)
    except AttributeError as e:
        raise ImportError(
            f"Could not load object from path '{path}': 模块 {module_path!r} 中没有 {attr!r}"
        ) from e


__all__ = [
    "KINDS",
    "PREFIX_MIDDLEWARE",
    "PREFIX_PIPELINE",
    "PREFIX_EXTENSION",
    "registry",
    "register",
    "unregister",
    "get",
    "names",
    "resolve",
    "load_object",
]
