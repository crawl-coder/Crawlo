#!/usr/bin/python
# -*- coding: UTF-8 -*-
"""
请求的"域名槽"（CORE-04 / QUE-16）
=================================

限流与按域名出队共用的"域名"定义：``request.meta['download_slot']``（若设置），
否则 URL 主机名（小写，不含端口），与 1.7 ``DownloadDelayMiddleware`` 的取法一致。
非请求对象（如旧调用方直接入队的元组）返回空字符串。
"""

from urllib.parse import urlsplit


def request_slot(request) -> str:
    meta = getattr(request, "meta", None) or {}
    slot = meta.get("download_slot") if isinstance(meta, dict) else None
    if slot:
        return str(slot)
    url = getattr(request, "url", None)
    if not url:
        return ""
    try:
        return (urlsplit(url).hostname or "").lower()
    except (ValueError, AttributeError):
        return ""


__all__ = ["request_slot"]
