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
    """尝试加载项目配置"""
    try:
        from crawlo.project import _find_project_root
        from crawlo.core.application import initialize_framework

        project_root = _find_project_root()
        if not project_root:
            return None

        # 将项目根目录加入 sys.path
        project_root_str = str(project_root)
        if project_root_str not in sys.path:
            sys.path.insert(0, project_root_str)

        # 初始化框架并加载 settings
        settings = initialize_framework()
        return settings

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
        if curl_cmd:
            # 先通过 curl 命令预抓取，再启动 Shell
            async def _start_with_curl():
                await shell.from_curl(curl_cmd)
                await shell.start(url=None)

            asyncio.run(_start_with_curl())
        else:
            asyncio.run(shell.start(url=url))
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
