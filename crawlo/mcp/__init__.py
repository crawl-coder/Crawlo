"""
Crawlo MCP (Model Context Protocol) 模块

让 Claude、Cursor 等 AI 工具能直接调用 Crawlo 的爬取能力。

这是一个**薄适配层**，真正的能力来自 Crawlo 框架本身：
- Downloader 体系（AioHttpDownloader, DrissionPageDownloader 等）
- MiddlewareManager（自动包含 CloudflareBypassMiddleware 等）
- Settings 配置系统

使用方式:
    # 安装
    pip install crawlo[mcp]

    # 运行 MCP Server
    crawlo-mcp
"""

from typing import Any

__all__ = [
    'mcp',
    'main',
    'QuickFetcher',
    'quick_fetch',
    'FetchResult',
]


def _load_exports() -> None:
    # 按需导入：包导入时不预先导入 crawlo.mcp.server，否则 ``python -m crawlo.mcp.server``
    # 会因模块已在 sys.modules 中而发出 RuntimeWarning（并得到两份 server 模块）
    try:
        from crawlo.mcp.server import mcp, main
        from crawlo.mcp.quick_fetcher import QuickFetcher, quick_fetch, FetchResult
    except ImportError:
        # mcp 包未安装时的优雅降级
        mcp = None
        main = None
        QuickFetcher = None
        quick_fetch = None
        FetchResult = None
    globals().update(
        mcp=mcp,
        main=main,
        QuickFetcher=QuickFetcher,
        quick_fetch=quick_fetch,
        FetchResult=FetchResult,
    )


def __getattr__(name: str) -> Any:
    if name in __all__:
        _load_exports()
        return globals()[name]
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
