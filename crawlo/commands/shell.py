#!/usr/bin/python
# -*- coding: UTF-8 -*-
"""
命令行入口：crawlo shell [url]
交互式终端，用于调试选择器、测试动态渲染和验证逻辑。

用法：
    crawlo shell                    # 启动空 Shell
    crawlo shell https://example.com # 启动并预抓取 URL
"""

import asyncio
import sys

from crawlo.logging import get_logger
from crawlo.commands.shell_core import CrawloShell

_logger = None


def logger():
    """延迟获取 logger 实例"""
    global _logger
    if _logger is None:
        _logger = get_logger(__name__)
    return _logger


def _load_project_settings():
    """尝试加载项目配置（不在项目内或项目无法加载时返回 None）"""
    try:
        from crawlo.commands._project import ProjectContext

        ctx = ProjectContext.discover_optional()
        if ctx is None:
            return None
        return ctx.settings
    except Exception as e:
        logger().debug(f"Failed to load project settings: {e}")
        return None


def build_parser():
    """``crawlo shell`` 的 parser（CLI-03）"""
    from crawlo.commands._cli_parser import build_command_parser

    parser = build_command_parser(
        'shell',
        '启动交互式抓取终端（可选预抓取一个 URL 或 curl 命令）',
        "示例:\n  crawlo shell\n  crawlo shell https://example.com\n"
        "  crawlo shell --curl 'curl https://example.com -H \"Key: val\"'",
    )
    parser.add_argument('url', nargs='?', help='预抓取的 URL')
    parser.add_argument('--curl', metavar='CMD', help='用 curl 命令预抓取')
    return parser


def main(args):
    """
    主函数：启动交互式终端

    用法:
        crawlo shell [url]
        crawlo shell --curl 'curl https://example.com -H "Key: val"'
    """
    from crawlo.commands._cli_parser import parse_command_args

    ns = parse_command_args(build_parser(), args)
    url = ns.url
    curl_cmd = ns.curl

    print("\n" + "=" * 50)
    print("  Crawlo Shell - Interactive Console")
    print("=" * 50)

    # 尝试加载项目配置
    settings = _load_project_settings()

    if settings:
        print(f"  Settings loaded: {settings.get('PROJECT_NAME', 'unknown')}")
    else:
        print("  No project settings found (running in standalone mode)")

    if url:
        print(f"  Pre-fetch URL: {url}")
    if curl_cmd:
        print("  Pre-fetch via: curl command")

    print("=" * 50 + "\n")

    # 创建 Shell 实例
    shell = CrawloShell(settings=settings)

    try:
        # 控制台在主线程同步运行；抓取在 shell 的后台常驻事件循环上执行（CLI-04）
        # 同时给出 URL 与 --curl 时只用 curl 预抓取（历史行为）
        shell.run(url=None if curl_cmd else url, curl_cmd=curl_cmd)
    except KeyboardInterrupt:
        print("\nShell interrupted by user")
    except SystemExit:
        pass
    except Exception as e:
        logger().error(f"Shell error: {type(e).__name__}: {e}")
    finally:
        # 清理资源
        try:
            asyncio.run(shell.close())
        except Exception as e:
            logger().debug("Suppressed exception: %s", e)

    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
