#!/usr/bin/python
# -*- coding: UTF-8 -*-
"""
响应编码检测（HTTP-02）
======================

检测顺序：显式声明（``Request.encoding``）→ BOM → ``Content-Type`` charset → HTML meta / XML 声明
→ 纯 ASCII（报 cp1252，与 1.7 / Scrapy 一致）→ UTF-8 → chardet（只取前 64KB）→ 默认 utf-8。非文本响应由 ``Response`` 只传入空 body，
不按内容猜测。

GB18030 安全阀：chardet 偶尔把无声明的 GBK 中文判成单字节西欧编码（latin-1 / cp1252 等）。
只在这种情况下用中段采样做严格的 GB2312 校验（CJK 字符占非 ASCII 字符的绝大多数）后改判
gb18030。此前安全阀作用于 chardet 的任何结果，并在 chardet 置信度低时逐个尝试东亚编码，
无声明的繁中、日文、韩文以及德语 / 西班牙语页面都会被判成 gb18030（[09 B5]）。
``LEGACY_ENCODING_GB18030_VALVE=True`` 恢复旧判定。

w3lib 是必需依赖，声明解析直接使用它（删除此前 w3lib 缺失时的内置实现）；BOM 用内置实现
（w3lib 2.6 起不识别 UTF-32 BOM）。``crawlo.utils.encoding`` 保留为本模块的再导出。
"""

from __future__ import annotations

import codecs
from typing import Any, Dict, Optional, Tuple

from w3lib.encoding import (
    html_body_declared_encoding,
    http_content_type_encoding as _w3lib_http_content_type_encoding,
    resolve_encoding as _w3lib_resolve_encoding,
)

from crawlo.logging import get_logger

#: chardet 只看前 64KB（此前整个响应体，大页面检测慢）
CHARDET_SAMPLE_SIZE = 64 * 1024

_CHARDET_UNSET: Any = object()
_chardet_mod: Any = _CHARDET_UNSET


def _get_chardet():
    """chardet 按需导入（DEP-02）；未安装时返回 None"""
    global _chardet_mod
    if _chardet_mod is _CHARDET_UNSET:
        try:
            import chardet

            _chardet_mod = chardet
        except ImportError:
            _chardet_mod = None
            get_logger(__name__).warning(
                "chardet 未安装，内容编码检测降级为东亚/西欧编码兜底；安装：pip install chardet"
            )
    return _chardet_mod


# GB 系列统一按超集 gb18030 解码：gbk/gb2312 标注的中文页面常混有超出声明范围的字符
_GB_FAMILY = frozenset({'gbk', 'gb2312', 'gb18030'})

# chardet 结果属于这些单字节西欧编码时才启用 GB18030 安全阀（codecs 规范名）
_SINGLE_BYTE_WESTERN = frozenset(
    {
        'latin_1',
        'iso8859_1',
        'cp1252',
        'iso8859_15',
        'iso8859_2',
        'iso8859_9',
        'cp1250',
        'cp1254',
        'mac_roman',
        'ascii',
    }
)


def _codec_name(encoding: Optional[str]) -> Optional[str]:
    try:
        return codecs.lookup(encoding).name if encoding else None
    except LookupError:
        return None


def _prefer_gb18030(encoding: Optional[str]) -> Optional[str]:
    return 'gb18030' if _codec_name(encoding) in _GB_FAMILY else encoding


def read_bom(data: bytes) -> Tuple[Optional[str], int]:
    """字节顺序标记 → (编码, BOM 长度)；UTF-32 必须先于 UTF-16 判断"""
    if data.startswith(b'\xef\xbb\xbf'):
        return 'utf-8', 3
    if data.startswith(b'\xff\xfe\x00\x00'):
        return 'utf-32-le', 4
    if data.startswith(b'\x00\x00\xfe\xff'):
        return 'utf-32-be', 4
    if data.startswith(b'\xff\xfe'):
        return 'utf-16-le', 2
    if data.startswith(b'\xfe\xff'):
        return 'utf-16-be', 2
    return None, 0


def resolve_encoding(encoding_alias: str) -> Optional[str]:
    """编码别名 → 规范名（w3lib / WHATWG）；WHATWG 未收录的合法编码回退到 Python 编解码器名"""
    resolved = _w3lib_resolve_encoding(encoding_alias)
    if resolved is None:
        try:
            resolved = codecs.lookup(encoding_alias).name
        except (LookupError, TypeError):
            return None
    return _prefer_gb18030(resolved)


def http_content_type_encoding(content_type: str) -> Optional[str]:
    encoding = _w3lib_http_content_type_encoding(content_type)
    return resolve_encoding(encoding) if encoding else None


def _decodes_strictly(sample: bytes, encoding: str) -> bool:
    """采样能否按 ``encoding`` 严格解码；容忍首尾被截断的多字节字符"""
    for start in (0, 1, 2):
        chunk = sample[start:]
        try:
            chunk.decode(encoding)
            return True
        except UnicodeDecodeError as error:
            if error.start >= len(chunk) - 3:
                try:
                    chunk[: error.start].decode(encoding)
                    return True
                except UnicodeDecodeError:
                    continue
        except LookupError:
            return False
    return False


def _cjk_ratio(text: str) -> float:
    non_ascii = cjk = 0
    for ch in text:
        cp = ord(ch)
        if cp > 127:
            non_ascii += 1
            if 0x4E00 <= cp <= 0x9FFF:
                cjk += 1
    return cjk / non_ascii if non_ascii else 0.0


class EncodingDetector:
    """响应编码检测"""

    DEFAULT_ENCODING = "utf-8"

    #: True 时使用 1.7 的判定（GB18030 安全阀作用于 chardet 的任何结果；低置信度时逐个尝试东亚编码）。
    #: 由 Crawler 按 ``LEGACY_ENCODING_GB18030_VALVE`` 设置
    legacy_gb18030_valve: bool = False

    # chardet 不可用时的兜底顺序（中文在先；gb18030 范围太广，放最后且要求含 CJK 字符）
    EAST_ASIAN_ENCODINGS = (
        'gbk',
        'gb2312',
        'big5',
        'euc_kr',
        'shift_jis',
        'euc_jp',
        'gb18030',
    )
    WESTERN_ENCODINGS = ('latin-1', 'cp1252', 'cp1251')

    @classmethod
    def detect(
        cls,
        body: bytes,
        headers: Optional[Dict[str, Any]] = None,
        declared_encoding: Optional[str] = None,
        use_w3lib: bool = True,  # 保留参数（w3lib 已是必需依赖，忽略）
    ) -> str:
        """检测编码：声明 → BOM → Content-Type → meta → 内容 → 默认"""
        if declared_encoding:
            return declared_encoding
        return (
            cls._detect_bom(body)
            or cls._detect_from_headers(headers or {})
            or cls._detect_from_html_meta(body)
            or cls._detect_from_content(body)
            or cls.DEFAULT_ENCODING
        )

    @classmethod
    def _detect_bom(cls, body: bytes) -> Optional[str]:
        return read_bom(body)[0]

    @classmethod
    def _detect_from_headers(cls, headers: Dict[str, Any]) -> Optional[str]:
        content_type = headers.get('content-type', '') or headers.get(
            'Content-Type', ''
        )
        if not content_type:
            return None
        if isinstance(content_type, bytes):
            content_type = content_type.decode('latin-1')
        return http_content_type_encoding(content_type)

    @classmethod
    def _detect_from_html_meta(cls, body: bytes) -> Optional[str]:
        encoding = html_body_declared_encoding(body)
        return resolve_encoding(encoding) if encoding else None

    @classmethod
    def _has_cjk_chars(cls, text: str, sample_size: int = 500) -> bool:
        """是否含中日韩字符"""
        for ch in text[:sample_size]:
            cp = ord(ch)
            if (
                0x4E00 <= cp <= 0x9FFF
                or 0x3040 <= cp <= 0x30FF
                or 0xAC00 <= cp <= 0xD7AF
            ):
                return True
        return False

    @classmethod
    def _detect_from_content(cls, body: bytes) -> Optional[str]:
        """无声明时按内容检测：UTF-8 → chardet（前 64KB）→ 兜底"""
        try:
            # 空 body / 纯 ASCII：与 1.7 及 Scrapy 一致，报 ascii 的规范名（WHATWG 为 cp1252）
            body.decode('ascii')
            return resolve_encoding('ascii')
        except UnicodeError:
            pass
        try:
            body.decode('utf-8')
            return 'utf-8'
        except UnicodeError:
            pass
        if cls.legacy_gb18030_valve:
            return cls._detect_from_content_legacy(body)

        chardet = _get_chardet()
        if chardet is not None:
            sample = body[:CHARDET_SAMPLE_SIZE]
            guess = chardet.detect(sample).get('encoding')
            resolved = resolve_encoding(guess) if guess else None
            if resolved:
                if _codec_name(resolved) in _SINGLE_BYTE_WESTERN and cls._looks_gbk(
                    body
                ):
                    return 'gb18030'
                if _decodes_strictly(sample, resolved):
                    return resolved
        return cls._fallback_scan(body)

    @classmethod
    def _looks_gbk(cls, body: bytes) -> bool:
        """GB18030 安全阀：中段采样严格按 GB2312 解码，且 CJK 字符占非 ASCII 字符 80% 以上"""
        mid = body[len(body) // 2 : len(body) // 2 + 4096] if len(body) > 4096 else body
        if not _decodes_strictly(mid, 'gb2312'):
            return False
        return _cjk_ratio(mid.decode('gb2312', errors='ignore')) > 0.8

    @classmethod
    def _fallback_scan(cls, body: bytes) -> Optional[str]:
        """chardet 不可用或无结果时：东亚编码（gb18030 需含 CJK）→ 西欧编码"""
        for enc in cls.EAST_ASIAN_ENCODINGS:
            try:
                decoded = body.decode(enc)
            except UnicodeError:
                continue
            if enc == 'gb18030' and not cls._has_cjk_chars(decoded):
                continue
            return resolve_encoding(enc) or enc
        for enc in cls.WESTERN_ENCODINGS:
            try:
                body.decode(enc)
                return enc
            except UnicodeError:
                continue
        return None

    @classmethod
    def _detect_from_content_legacy(cls, body: bytes) -> Optional[str]:
        """1.7 的判定（``LEGACY_ENCODING_GB18030_VALVE=True``）"""
        chardet = _get_chardet()
        if chardet is not None:
            result = chardet.detect(body)
            enc = result.get('encoding')
            if enc and result.get('confidence', 0) > 0.6:
                mid = (
                    body[len(body) // 2 : len(body) // 2 + 4096]
                    if len(body) > 4096
                    else body
                )
                try:
                    if cls._has_cjk_chars(mid.decode('gb18030')):
                        return 'gb18030'
                except UnicodeError:
                    pass
                return resolve_encoding(enc)
        return cls._fallback_scan(body)

    @classmethod
    def decode_body(
        cls,
        body: bytes,
        encoding: Optional[str] = None,
        headers: Optional[Dict[str, Any]] = None,
        declared_encoding: Optional[str] = None,
    ) -> str:
        """解码响应体；未给编码时先检测"""
        if not encoding:
            encoding = cls.detect(body, headers, declared_encoding)
        try:
            return body.decode(encoding, errors='replace')
        except (UnicodeError, LookupError):
            return body.decode(cls.DEFAULT_ENCODING, errors='replace')


def detect_encoding(
    body: bytes,
    headers: Optional[Dict[str, Any]] = None,
    declared_encoding: Optional[str] = None,
    use_w3lib: bool = True,
) -> str:
    """便捷函数：检测编码"""
    return EncodingDetector.detect(body, headers, declared_encoding, use_w3lib)


def decode_body(
    body: bytes,
    encoding: Optional[str] = None,
    headers: Optional[Dict[str, Any]] = None,
    declared_encoding: Optional[str] = None,
) -> str:
    """便捷函数：解码响应体"""
    return EncodingDetector.decode_body(body, encoding, headers, declared_encoding)


__all__ = [
    'EncodingDetector',
    'decode_body',
    'detect_encoding',
    'html_body_declared_encoding',
    'http_content_type_encoding',
    'read_bom',
    'resolve_encoding',
]
