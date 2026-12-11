# crawlo/cli.py
# !/usr/bin/python
# -*- coding: UTF-8 -*-
"""
crawlo 命令行入口（CLI-03）

只看 argv[0] 决定命令，其余参数原样交给命令模块的 ``main(args)``，由各命令自己的
argparse parser 解析：``crawlo run --help`` 显示 run 自己的帮助（此前顶层
``parse_known_args`` 会从任意位置吃掉 ``-h``，只能看到总帮助）。

命令模块按需惰性导入，``crawlo -h`` / ``crawlo -v`` 不会导入 CrawlerProcess 等重模块。
"""

import sys
from importlib import import_module

from crawlo.commands import get_commands
from crawlo.settings.setting_manager import EnvConfigManager

_HELP_FLAGS = ('-h', '--help')
_VERSION_FLAGS = ('-v', '--version')


def _show_global_help(commands) -> int:
    try:
        module = import_module(commands['help'])
        return module.main([]) or 0
    except ImportError as e:
        print(f"Failed to load help command: {e}")
        return 1
    except Exception as e:
        print(f"Help command failed: {e}")
        return 1


def main(argv=None):
    """命令行入口；``argv`` 缺省取 ``sys.argv[1:]``。以 SystemExit 结束（保持历史行为）。"""
    argv = sys.argv[1:] if argv is None else list(argv)
    commands = get_commands()

    # 无参数 / 顶层 -h：总帮助
    if not argv or argv[0] in _HELP_FLAGS:
        sys.exit(_show_global_help(commands))

    # 顶层 -v：版本
    if argv[0] in _VERSION_FLAGS:
        print(f"Crawlo {EnvConfigManager.get_version()}")
        sys.exit(0)

    name, rest = argv[0], argv[1:]

    # 检查命令是否存在
    if name not in commands:
        print(f"Unknown command: {name}")
        print(f"Available commands: {', '.join(commands.keys())}")
        _show_global_help(commands)
        sys.exit(1)

    # 动态导入并执行命令（命令自己的 -h/--help 由其 parser 处理，以 SystemExit(0) 结束）
    try:
        module = import_module(commands[name])
        sys.exit(module.main(rest))
    except ImportError as e:
        print(f"Failed to load command '{name}': {e}")
        sys.exit(1)
    except Exception as e:
        print(f"Command '{name}' failed: {e}")
        sys.exit(1)


if __name__ == '__main__':
    main()
