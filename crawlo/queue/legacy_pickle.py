#!/usr/bin/python
# -*- coding: UTF-8 -*-
"""
旧版 pickle 队列数据的识别、隔离与迁移

1.7.3 及更早版本的 Redis 队列默认用 pickle 序列化请求。新版本出于安全
考虑不再反序列化 pickle（共享 Redis 被写入恶意数据时等同远程代码执行），
改用 msgpack / json。为避免升级后队列里尚未处理的旧请求被当作脏数据删除：

- 运行时：Worker 读到旧格式数据时**只隔离、不解析、不删除**
  （优先级队列移入 ``<queue>:legacy`` ZSET，Stream 队列移入
  ``crawlo:<project>:<spider>:stream:legacy``），并提示运行迁移命令；
- 迁移：由运维在可信环境显式执行 ``crawlo migrate-queue``，用受限的
  Unpickler 解析旧数据并改写为新格式，放回原队列。
"""

import io

# pickle 仅用于受限的 RestrictedUnpickler（只在运维显式迁移时调用）
import pickle  # nosec B403
from typing import Any

import msgpack

__all__ = [
    'LegacyPickleError',
    'RestrictedUnpickler',
    'is_legacy_pickle',
    'convert_legacy_payload',
    'legacy_queue_hint',
]


class LegacyPickleError(ValueError):
    """旧 pickle 数据无法被受限 Unpickler 安全还原。"""


def is_legacy_pickle(raw: Any) -> bool:
    """判断字节串是否为 pickle 协议 2–5 写出的数据。

    pickle 2+ 以 PROTO 操作码（0x80 + 协议号）开头、以 STOP（``.``）结尾。
    msgpack 中 0x80 是空 map，后面不可能再紧跟合法的协议号与结尾，
    json 不会以 0x80 开头，因此不会误判新格式数据。
    """
    return (
        isinstance(raw, (bytes, bytearray))
        and len(raw) >= 3
        and raw[0] == 0x80
        and 2 <= raw[1] <= 5
        and raw[-1:] == b'.'
    )


# pickle 还原过程中允许引用的非 crawlo 全局对象（均为纯数据容器或协议辅助函数）
_SAFE_GLOBALS = {
    ('builtins', 'object'),
    ('builtins', 'set'),
    ('builtins', 'frozenset'),
    ('builtins', 'bytearray'),
    ('builtins', 'complex'),
    ('builtins', 'slice'),
    ('collections', 'OrderedDict'),
    ('collections', 'defaultdict'),
    ('collections', 'deque'),
    ('copyreg', '_reconstructor'),
    ('copyreg', '__newobj__'),
    ('datetime', 'datetime'),
    ('datetime', 'date'),
    ('datetime', 'time'),
    ('datetime', 'timedelta'),
    ('datetime', 'timezone'),
    ('decimal', 'Decimal'),
}


class RestrictedUnpickler(pickle.Unpickler):
    """只允许还原纯数据与 crawlo 自身类的 Unpickler。

    - crawlo 包内只放行**类**（如 Request、Item），不放行函数：
      函数可被 REDUCE 调用，形成任意代码执行的利用链；
    - 其余模块只放行 ``_SAFE_GLOBALS`` 中的数据容器与协议辅助函数；
    - 其他一律拒绝（包括 ``builtins.getattr`` / ``eval`` / ``os.*`` 等）。
    """

    def find_class(self, module: str, name: str) -> Any:
        if (module, name) in _SAFE_GLOBALS:
            return super().find_class(module, name)
        if module == 'crawlo' or module.startswith('crawlo.'):
            obj = super().find_class(module, name)
            if isinstance(obj, type):
                return obj
        raise LegacyPickleError(f"拒绝还原不受信任的对象: {module}.{name}")


def _restricted_loads(raw: bytes) -> Any:
    try:
        return RestrictedUnpickler(io.BytesIO(raw)).load()
    except LegacyPickleError:
        raise
    except Exception as e:  # 截断、版本不兼容的类定义等
        raise LegacyPickleError(f"旧数据还原失败: {type(e).__name__}: {e}") from e


def _to_plain(obj: Any) -> Any:
    """把还原出的对象转为可用 msgpack / json 存储的纯数据。"""
    from crawlo.http.request import Request

    if isinstance(obj, Request):
        return obj.to_dict()
    if isinstance(obj, dict):
        return {k: _to_plain(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_to_plain(v) for v in obj]
    return obj


def convert_legacy_payload(raw: bytes, serialization_format: str = 'msgpack') -> bytes:
    """把一条旧 pickle 负载改写为新格式（msgpack 或 json）。

    Raises:
        LegacyPickleError: 数据不是旧 pickle 格式，或含有不允许还原的对象
    """
    if not is_legacy_pickle(raw):
        raise LegacyPickleError("不是旧版 pickle 数据")
    data = _to_plain(_restricted_loads(bytes(raw)))
    if serialization_format == 'json':
        import json

        return json.dumps(data, ensure_ascii=False, default=str).encode('utf-8')
    return msgpack.packb(data, default=str, use_bin_type=True)


def legacy_queue_hint(project: str, spider: str) -> str:
    """隔离旧数据时给运维的提示文案。"""
    return (
        f"检测到 1.7.3 及更早版本写入的 pickle 格式队列数据，已隔离保留、未处理。"
        f"请在可信环境执行 `crawlo migrate-queue {project} {spider}` 迁移为新格式"
        f"（先加 --dry-run 预览）。"
    )
