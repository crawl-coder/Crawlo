#!/usr/bin/python
# -*- coding: UTF-8 -*-
"""
# @Time    : 2025-08-31 22:36
# @Author  : crawl-coder
# @Desc    : 命令行入口：crawlo run <spider_name>|all，用于运行指定爬虫。
"""

import argparse
import ast
import os
import sys
import asyncio
from typing import Any, Dict, List
from importlib import import_module

from crawlo.project import read_crawlo_cfg

from rich.console import Console
from rich.panel import Panel
from rich.progress import Progress, SpinnerColumn, TextColumn
from rich.markup import escape
from rich.text import Text

from crawlo.crawler import CrawlerProcess
from crawlo.project import _find_project_root

# 使用新的统一初始化系统
from crawlo.core.application import initialize_framework
from crawlo.logging import get_logger
from crawlo.utils.concurrency import run_with_cleanup

# 延迟获取logger，确保在日志系统配置之后获取
_logger = None


def logger():
    """延迟获取logger实例，确保在日志系统配置之后获取"""
    global _logger
    if _logger is None:
        # 使用改进后的日志系统，可以安全地在任何时候创建
        _logger = get_logger(__name__)
    return _logger


console = Console()
# --json 模式下 stdout 只留一个 JSON 对象，提示 / 警告 / 进度改写 stderr
stderr_console = Console(stderr=True)


def check_redis_connection(settings, quiet=False):
    """检查Redis连接（分布式模式下）

    quiet=True（--json）时进度信息不写 stdout（stdout 只留一个 JSON 对象），失败原因写 stderr。
    """

    def say(message, failure=False):
        if not quiet:
            console.print(message)
        elif failure:
            print(message, file=sys.stderr)

    try:
        # 检查是否为分布式模式
        run_mode = settings.get('RUN_MODE', 'standalone')
        queue_type = settings.get('QUEUE_TYPE', 'auto')

        if run_mode == 'distributed' or queue_type == 'redis':
            import redis.asyncio as redis

            from crawlo.utils.redact import redact_url
            from crawlo.utils.redis.config import redis_url_from_settings

            redis_url = os.environ.get("CRAWLO_REDIS_URL") or redis_url_from_settings(
                settings
            )

            say(f"检查 Redis 连接: {redact_url(redis_url)}")

            # 创建Redis连接进行测试
            async def _test_redis():
                try:
                    r = redis.from_url(
                        redis_url, encoding="utf-8", decode_responses=True
                    )
                    await r.ping()
                    # redis-py 5.0.1+ 用 aclose()（close() 已弃用）；setup.cfg 允许 redis>=4.6
                    _close = getattr(r, 'aclose', None) or r.close
                    await _close()
                    return True
                except Exception as e:
                    say(f"Redis 连接失败: {e}", failure=True)
                    return False

            # 运行异步测试
            if not asyncio.run(_test_redis()):
                raise ConnectionError(
                    f"无法连接到 Redis 服务器 {redact_url(redis_url)}"
                )

            say("Redis 连接正常")
            return True
        else:
            # 非分布式模式，跳过Redis检查
            return True
    except ImportError:
        say("Redis 客户端未安装，跳过连接检查")
        return True
    except Exception as e:
        say(f"Redis 连接检查失败: {e}", failure=True)
        return False


RUN_MODES = ('standalone', 'distributed', 'auto')

_RUN_EPILOG = """\
示例:
  crawlo run baidu
  crawlo run all --json --no-stats
  crawlo run schedule                       # 启动定时任务调度器
  crawlo run baidu -L DEBUG --concurrency 32
  crawlo run baidu -s DOWNLOAD_DELAY=1.5 -s LOG_LEVEL=DEBUG
  crawlo run baidu -a category=books -a page=2
  crawlo run baidu --mode distributed

-s 的值按 Python 字面量解析（1 / 1.5 / True / None / [1, 2] / {"a": 1}），
其余按字符串处理；需要字符串形式的数字时加引号：-s 'REDIS_PASSWORD="123"'。
-a 的值始终为字符串，运行前设置为爬虫类属性（仅对单个爬虫生效）。

命令行覆盖项（-L / --concurrency / --no-stats / -s / --mode）作用于项目配置层：
覆盖 settings.py，但爬虫 custom_settings 中的同名键仍以 custom_settings 为准。
"""


def _key_value(text):
    """argparse type：解析 KEY=VALUE"""
    key, sep, value = text.partition('=')
    key = key.strip()
    if not sep or not key:
        raise argparse.ArgumentTypeError(f"需要 KEY=VALUE 形式，收到 {text!r}")
    return key, value


def _setting_value(raw):
    """-s 的值：Python 字面量优先（数字/布尔/None/列表/字典），否则原样字符串"""
    lowered = raw.strip().lower()
    if lowered in ('true', 'false'):
        return lowered == 'true'
    try:
        value = ast.literal_eval(raw)
    except (ValueError, SyntaxError, MemoryError, RecursionError):
        return raw
    return value


def build_parser():
    """``crawlo run`` 的 parser（CLI-03）"""
    from crawlo.commands._cli_parser import build_command_parser

    parser = build_command_parser(
        'run', '运行指定爬虫、全部爬虫（all）或定时任务调度器（schedule）', _RUN_EPILOG
    )
    parser.add_argument(
        'spider',
        nargs='?',
        help='爬虫名称；all = 运行全部爬虫；schedule = 启动定时调度器',
    )
    parser.add_argument('--json', action='store_true', help='以 JSON 输出运行结果')
    parser.add_argument(
        '--no-stats', action='store_true', help='不输出统计信息（STATS_DUMP=False）'
    )
    parser.add_argument(
        '-L',
        '--log-level',
        metavar='LEVEL',
        help='日志级别（DEBUG/INFO/WARNING/ERROR）',
    )
    parser.add_argument(
        '--concurrency',
        metavar='NUM',
        help='并发数（正整数，覆盖 settings.py 的 CONCURRENCY；custom_settings 中的同名键优先）',
    )
    parser.add_argument(
        '-s',
        '--set',
        dest='settings',
        action='append',
        type=_key_value,
        default=[],
        metavar='KEY=VALUE',
        help='覆盖项目配置项，可重复（custom_settings 中的同名键优先）',
    )
    parser.add_argument(
        '-a',
        dest='spider_args',
        action='append',
        type=_key_value,
        default=[],
        metavar='KEY=VALUE',
        help='爬虫参数，可重复（设置为爬虫属性，值为字符串）',
    )
    parser.add_argument(
        '--mode',
        choices=RUN_MODES,
        help='运行模式，覆盖 RUN_MODE（含对应的队列/去重配置）',
    )
    parser.add_argument(
        '--fresh', action='store_true', help='清除检查点后从头开始（单个爬虫）'
    )
    parser.add_argument(
        '--no-resume', action='store_true', help='同 --fresh（兼容别名）'
    )
    parser.add_argument(
        '--clean-checkpoint', action='store_true', help='清除检查点并提示（单个爬虫）'
    )
    # --config 从未实现（settings 模块由 crawlo.cfg 指定），接受但提示已忽略
    parser.add_argument('--config', nargs='?', const='', help=argparse.SUPPRESS)
    return parser


def _parse_concurrency(raw, out=None):
    """--concurrency：非法值或非正数给出提示并忽略（保持历史上"忽略"的退出码）

    ``out``：提示输出到的 Console（--json 时为 stderr）
    """
    if raw is None:
        return None
    try:
        value = int(raw)
    except (TypeError, ValueError):
        value = 0
    if value <= 0:
        (out or console).print(
            f"[yellow]--concurrency 需要正整数，收到 {escape(str(raw))!r}，已忽略。[/yellow]"
        )
        return None
    return value


_MODE_PRIORITY_KEYS = (
    'RUN_MODE',
    'QUEUE_TYPE',
    'FILTER_CLASS',
    'DEFAULT_DEDUP_PIPELINE',
)


def _effective_queue_type(mode_settings, overrides):
    """去重组件按实际生效的 QUEUE_TYPE 推导：-s QUEUE_TYPE 优先于模式预设（STAB-09）"""
    queue_type = (overrides or {}).get('QUEUE_TYPE') or mode_settings.get(
        # schema-fallback: mode_settings 是运行模式预设字典，不是完整配置
        'QUEUE_TYPE',
        'memory',
    )
    return str(queue_type).lower()


def _mode_priority_overrides(mode, overrides=None):
    """--mode 的队列/去重配置（不依赖项目名），在框架初始化前放入覆盖项，
    使启动日志里的 Run mode / Queue type 与实际一致；auto 模式的 Redis 探测在
    初始化后由 _apply_run_mode 完成。

    ``overrides``（-s）给出 QUEUE_TYPE 时不放入模式预设的去重组件，由配置加载按实际生效的
    QUEUE_TYPE 推导（与写在 settings.py 相同）。STAB-09：此前取模式预设，
    ``--mode standalone -s QUEUE_TYPE=redis`` 得到 MemoryFilter，与写在 settings.py 不一致"""
    from crawlo.core.config import CrawloConfig

    mode_settings = getattr(CrawloConfig, mode)().to_dict()
    result = {k: mode_settings[k] for k in _MODE_PRIORITY_KEYS if k in mode_settings}
    if (overrides or {}).get('QUEUE_TYPE'):
        result.pop('FILTER_CLASS', None)
        result.pop('DEFAULT_DEDUP_PIPELINE', None)
    return result


def _apply_run_mode(settings, mode, overrides):
    """--mode：与在 settings.py 中设置 RUN_MODE 等价（队列/去重等模式配置一并切换），
    随后重新应用 -s 覆盖项，保证命令行显式值优先"""
    if not hasattr(settings, 'set') or not hasattr(settings, 'attributes'):
        settings['RUN_MODE'] = mode
        return
    from crawlo.project import _get_mode_settings, _update_queue_related_settings

    mode_settings = _get_mode_settings(settings, mode)
    _update_queue_related_settings(
        mode_settings, _effective_queue_type(mode_settings, overrides), settings
    )
    for key, value in mode_settings.items():
        if key in _MODE_PRIORITY_KEYS or key not in settings.attributes:
            settings.set(key, value)
    settings.set('RUN_MODE', mode)
    for key, value in overrides.items():
        settings.set(key, value)


def _apply_spider_args(process, spider_name, spider_args):
    """-a：运行前把参数设置为爬虫类属性（Spider() 无参构造，实例读取类属性）"""
    if not spider_args:
        return
    spider_cls = process.get_spider_class(spider_name)
    for key, value in spider_args.items():
        setattr(spider_cls, key, value)


# 视为失败的关闭原因：引擎关键错误 / 种子失败 / 爬取异常都记为 error（CORE-02）
_FAILED_REASONS = frozenset({'error'})
# 中断（SIGINT / SIGTERM、cluster shutdown）：未爬完，success=False，但退出码仍为 0（STAB-05）
_INTERRUPTED_REASONS = frozenset({'shutdown'})


def _exit_failed(r: Dict[str, Any]) -> bool:
    """以 1 退出：关闭原因为 error，或关闭时检查点保存失败（STAB-05）"""
    return r["reason"] in _FAILED_REASONS or r.get("checkpoint_saved") is False


def _crawl_results(result: Any, names: List[str]) -> List[Dict[str, Any]]:
    """把 CrawlerProcess.crawl 的返回值整理为每个爬虫一条结果：spider / success / reason / stats。

    单个爬虫返回 Crawler；多个爬虫返回 Crawler 或异常组成的列表（gather(return_exceptions=True)）。
    关闭原因为 error 或爬取抛出异常时 success=False，`crawlo run` 据此以 1 退出。
    STAB-05：关闭原因为 shutdown（被中断）时 success=False（退出码仍为 0）；关闭时尝试过保存检查点的
    结果带 ``checkpoint_saved``，保存失败时 success=False 且以 1 退出。
    """
    items = result if isinstance(result, list) else [result]
    out: List[Dict[str, Any]] = []
    for idx, item in enumerate(items):
        name = names[idx] if idx < len(names) else None
        if isinstance(item, BaseException):
            out.append(
                {
                    "spider": name,
                    "success": False,
                    "reason": "error",
                    "error": f"{type(item).__name__}: {item}",
                    "stats": None,
                }
            )
            continue
        spider_cls = getattr(item, 'spider_cls', None) or getattr(
            item, '_spider_cls', None
        )
        name = getattr(spider_cls, 'name', None) or name
        reason = getattr(item, 'close_reason', None) or 'finished'
        checkpoint_saved = getattr(item, 'checkpoint_saved', None)
        entry: Dict[str, Any] = {
            "spider": name,
            "success": reason not in _FAILED_REASONS
            and reason not in _INTERRUPTED_REASONS
            and checkpoint_saved is not False,
            "reason": reason,
            "stats": getattr(item, 'final_stats', None),
        }
        if isinstance(checkpoint_saved, bool):
            entry["checkpoint_saved"] = checkpoint_saved
        out.append(entry)
    return out


def _result_panel(r: Dict[str, Any], spider_name: str):
    """单个爬虫结束时的提示面板（非 --json）"""
    name = escape(spider_name)
    reason = escape(str(r["reason"]))
    if r.get("checkpoint_saved") is False:
        return Panel(
            f"[bold red]爬虫 '[cyan]{name}[/cyan]' 已停止（关闭原因：{reason}），"
            "但检查点保存失败，无法从此处续爬（见日志中的 ERROR）[/bold red]",
            title="检查点保存失败",
            border_style="red",
        )
    if r["success"]:
        return Panel(
            f"[bold green]爬虫 '[cyan]{name}[/cyan]' 运行完成！[/bold green]",
            title="完成",
            border_style="green",
        )
    if r["reason"] in _INTERRUPTED_REASONS:
        saved = "，检查点已保存" if r.get("checkpoint_saved") else ""
        return Panel(
            f"[bold yellow]爬虫 '[cyan]{name}[/cyan]' 被中断（关闭原因：{reason}）{saved}[/bold yellow]",
            title="已中断",
            border_style="yellow",
        )
    return Panel(
        f"[bold red]爬虫 '[cyan]{name}[/cyan]' 运行失败（关闭原因：{reason}）[/bold red]",
        title="运行失败",
        border_style="red",
    )


def main(args):
    """
    主函数：运行指定爬虫
    用法:
        crawlo run <spider_name>|all|schedule [--json] [--no-stats] [-L LEVEL]
                   [--concurrency NUM] [-s KEY=VALUE ...] [-a KEY=VALUE ...]
                   [--mode standalone|distributed|auto]
                   [--fresh] [--no-resume] [--clean-checkpoint]
    """
    # 注：v2.0 重构后 get_framework_initializer() 在 ApplicationContext 未就绪时会抛
    # RuntimeError，不能在此处（初始化前）调用。框架初始化由下方 initialize_framework() 完成。
    from crawlo.commands._cli_parser import parse_command_args

    ns = parse_command_args(build_parser(), args)

    if not ns.spider:
        if ns.json:
            console.print_json(
                data={
                    "success": False,
                    "error": "用法: crawlo run <爬虫名称>|all|schedule（完整参数: crawlo run -h）",
                }
            )
            return 1
        console.print(
            "[bold red]用法:[/bold red] [blue]crawlo run[/blue] <爬虫名称>|all|schedule [bold yellow][--json] [--no-stats] [-L LEVEL] [--concurrency NUM] [-s KEY=VALUE] [-a KEY=VALUE] [--mode MODE][/bold yellow]"
        )
        console.print("示例:")
        console.print("   [blue]crawlo run baidu[/blue]")
        console.print("   [blue]crawlo run all[/blue]")
        console.print("   [blue]crawlo run schedule[/blue]")
        console.print("   [blue]crawlo run all --json --no-stats[/blue]")
        console.print("   完整参数: [blue]crawlo run -h[/blue]")
        return 1

    # 解析参数
    spider_arg = ns.spider

    # 如果指定的是 schedule，启动定时任务调度器
    if spider_arg == 'schedule':
        try:
            from crawlo.commands.scheduler import start_scheduler

            project_root = _find_project_root()
            if not project_root:
                console.print(
                    "[bold red]找不到 'crawlo.cfg'[/bold red]，请在项目目录中运行此命令。"
                )
                return 1
            if start_scheduler(str(project_root)) is False:
                return 1  # 未启用定时任务：与 crawlo schedule 一致以 1 退出
        except KeyboardInterrupt:
            console.print("[bold yellow]调度器被用户中断。[/bold yellow]")
        except Exception as e:
            console.print(f"[bold red]调度器运行出错: {escape(str(e))}[/bold red]")
            return 1  # 与 crawlo schedule 一致
        return 0
    show_json = ns.json
    no_stats = ns.no_stats
    log_level = ns.log_level
    # 非结果类输出（提示、警告、进度）：--json 时写 stderr
    notice = stderr_console if show_json else console

    # --config 从未实现（settings 模块由 crawlo.cfg 指定），明确告知而不是静默忽略
    if ns.config is not None:
        notice.print(
            "[yellow]--config 参数暂不支持，已忽略；settings 模块请在 crawlo.cfg 中配置。[/yellow]"
        )

    concurrency = _parse_concurrency(ns.concurrency, out=notice)
    setting_overrides = {key: _setting_value(value) for key, value in ns.settings}
    spider_args = dict(ns.spider_args)
    if 'name' in spider_args:
        msg = "-a 不能覆盖爬虫的 name 属性"
        if show_json:
            console.print_json(data={"success": False, "error": msg})
        else:
            console.print(f"[bold red]{msg}[/bold red]")
        return 1
    if spider_args and spider_arg.lower() == 'all':
        notice.print(
            "[yellow]-a 爬虫参数只对单个爬虫生效，crawlo run all 时已忽略。[/yellow]"
        )
        spider_args = {}

    # 解析检查点参数
    fresh = ns.fresh
    no_resume = ns.no_resume
    clean_checkpoint = ns.clean_checkpoint

    from crawlo.commands._output import Reporter
    from crawlo.commands._project import ProjectContext, ProjectError

    reporter = Reporter(json=show_json, console=console)

    try:
        # 1-3. 定位项目、读取 crawlo.cfg、导入项目包（CLI-02：ProjectContext）
        try:
            ctx = ProjectContext.discover(
                find_root=_find_project_root,
                read_cfg=read_crawlo_cfg,
                importer=import_module,
            )
        except ProjectError as e:
            return reporter.project_error(e)
        # 4. 启动框架并加载 settings
        # 如果指定了日志级别，则添加到自定义设置中
        custom_settings = {}
        if log_level:
            custom_settings['LOG_LEVEL'] = log_level
        if concurrency:
            custom_settings['CONCURRENCY'] = concurrency
        if no_stats:
            custom_settings['STATS_DUMP'] = False
        # 显式 -s 与上面的快捷选项冲突时以 -s 为准；这些覆盖项作用于项目配置层，
        # 爬虫 custom_settings 中的同名键仍优先（与 1.7 行为一致）
        run_mode = setting_overrides.get('RUN_MODE', ns.mode)
        if run_mode in RUN_MODES:
            custom_settings.update(
                _mode_priority_overrides(run_mode, setting_overrides)
            )
        custom_settings.update(setting_overrides)

        settings = ctx.load_settings(custom_settings, loader=initialize_framework)
        # --mode 或 -s RUN_MODE=...：切换模式时同步其余模式配置（auto 模式探测 Redis）
        if run_mode in RUN_MODES:
            _apply_run_mode(settings, run_mode, setting_overrides)

        # crawlo stats 读取 <项目>/logs/stats；项目未自行配置时由 crawlo run 开启记录
        if not settings.get('STATS_RECORD_DIR'):
            # initialize_framework 可能返回 dict 或 SettingManager，两者都支持下标赋值
            settings['STATS_RECORD_DIR'] = str(ctx.stats_dir)

        # 清除检查点文件（--fresh/--no-resume/--clean-checkpoint 都清除检查点）
        if (fresh or no_resume or clean_checkpoint) and spider_arg.lower() != 'all':
            try:
                from crawlo.checkpoint import CheckpointManager

                checkpoint_mgr = CheckpointManager(spider_arg, settings)
                asyncio.run(checkpoint_mgr.clear())
                if clean_checkpoint:
                    notice.print(f"[green]检查点已清除: {escape(spider_arg)}[/green]")
            except Exception as e:
                notice.print(f"[yellow]清除检查点失败: {escape(str(e))}[/yellow]")

        # 检查Redis连接（如果是分布式模式）
        if not check_redis_connection(settings, quiet=show_json):
            if show_json:
                console.print_json(
                    data={"success": False, "error": "Redis连接检查失败"}
                )
                return 1
            else:
                return 1

        # SPIDER_MODULES 为空时回退 <包>.spiders（与 list / check 一致）
        spider_modules = ctx.spider_modules(settings)
        # 合并重复的调试信息
        process = CrawlerProcess(settings=settings, spider_modules=spider_modules)

        # 不再需要手动导入爬虫模块，框架内部会自动处理
        # 检查注册表中的爬虫
        from crawlo.spider import get_global_spider_registry

        registry = get_global_spider_registry()
        spider_names = list(registry.keys())
        # 减少重复的调试日志输出
        # logger().debug(f"SPIDER_MODULES from settings: {spider_modules}")
        # logger().debug(f"Registered spiders after import: {spider_names}")
        # logger().debug(f"SPIDER_MODULES: {spider_modules}")
        # logger().debug(f"Available spiders: {process.get_spider_names()}")

        # === 情况1：运行所有爬虫 ===
        if spider_arg.lower() == "all":
            spider_names = process.get_spider_names()
            if not spider_names:
                msg = "未找到爬虫。"
                if show_json:
                    console.print_json(data={"success": False, "error": msg})
                    return 1
                else:
                    console.print(
                        Panel(
                            Text.from_markup(
                                "[bold red]未找到爬虫。[/bold red]\n\n"
                                "[bold]确保:[/bold]\n"
                                "  • 爬虫定义于 '[cyan]spiders/[/cyan]' 目录\n"
                                "  • 具有 [green]`name`[/green] 属性\n"
                                "  • 模块已导入 (例如通过 [cyan]__init__.py[/cyan])"
                            ),
                            title="未找到爬虫",
                            border_style="red",
                            padding=(1, 2),
                        )
                    )
                    return 1

            # 显示即将运行的爬虫列表
            # 根据用户要求，不再显示详细的爬虫列表信息

            # 并行运行所有爬虫
            with Progress(
                SpinnerColumn(),
                TextColumn("[progress.description]{task.description}"),
                transient=True,
                console=notice,
            ) as progress:
                progress.add_task("正在运行所有爬虫...", total=None)
                result = run_with_cleanup(process.crawl(spider_names))

            results = _crawl_results(result, spider_names)
            ok = all(r["success"] for r in results)
            exit_failed = any(_exit_failed(r) for r in results)
            if show_json:
                console.print_json(
                    data={"success": ok, "spiders": spider_names, "results": results},
                    default=str,
                )
            elif ok:
                console.print(
                    Panel(
                        "[bold green]所有爬虫运行完成！[/bold green]",
                        title="全部完成",
                        border_style="green",
                    )
                )
            else:
                failed = ", ".join(
                    f"{r['spider']}({r['reason']}"
                    + ("，检查点未保存" if r.get("checkpoint_saved") is False else "")
                    + ")"
                    for r in results
                    if not r["success"]
                )
                if exit_failed:
                    title, color, text = "运行失败", "red", "部分爬虫运行失败"
                else:
                    title, color, text = "已中断", "yellow", "部分爬虫被中断"
                console.print(
                    Panel(
                        f"[bold {color}]{text}：{escape(failed)}[/bold {color}]",
                        title=title,
                        border_style=color,
                    )
                )
            # 任一爬虫关闭原因为 error 或检查点保存失败时以 1 退出；仅被中断（shutdown）时为 0
            return 1 if exit_failed else 0

        # === 情况2：运行单个爬虫 ===
        spider_name = spider_arg
        if not process.is_spider_registered(spider_name):
            available = process.get_spider_names()
            if show_json:
                console.print_json(
                    data={
                        "success": False,
                        "error": f"爬虫 '{spider_name}' 未找到。",
                        "available": available,
                    }
                )
                return 1
            else:
                # Text.append 不解析 rich 标记：样式用 style 参数给出，用户输入按原文显示
                panel_content = Text("爬虫 '")
                panel_content.append(spider_name, style="cyan")
                panel_content.append("' 未找到。\n")
                if available:
                    panel_content.append("\n可用爬虫:\n")
                    for name in sorted(available):
                        cls = process.get_spider_class(name)
                        class_name = cls.__name__ if cls else 'Unknown'
                        panel_content.append("  • ")
                        panel_content.append(name, style="cyan")
                        panel_content.append(" (")
                        panel_content.append(class_name, style="green")
                        panel_content.append(")\n")
                else:
                    panel_content.append("\n未找到爬虫。请检查爬虫模块。")

                console.print(
                    Panel(
                        panel_content,
                        title="爬虫未找到",
                        border_style="red",
                        padding=(1, 2),
                    )
                )
                return 1

        _apply_spider_args(process, spider_name, spider_args)

        # 运行爬虫 (使用增强版的 run_with_cleanup)
        with Progress(
            SpinnerColumn(),
            TextColumn("[progress.description]{task.description}"),
            transient=True,
            console=notice,
        ) as progress:
            progress.add_task(f"正在运行 {spider_name}...", total=None)
            result = run_with_cleanup(process.crawl(spider_name))

        r = _crawl_results(result, [spider_name])[0]
        if show_json:
            console.print_json(data=r, default=str)
        else:
            console.print(_result_panel(r, spider_name))
        return 1 if _exit_failed(r) else 0

    except KeyboardInterrupt:
        msg = "爬虫被用户中断。"
        if show_json:
            console.print_json(data={"success": False, "error": msg})
        else:
            console.print(f"[bold yellow]{msg}[/bold yellow]")
        return 1
    except Exception as e:
        logger().exception("Exception during 'crawlo run'")
        msg = f"意外错误: {e}"
        if show_json:
            console.print_json(data={"success": False, "error": msg})
        else:
            console.print(f"[bold red]{escape(msg)}[/bold red]")
        return 1


if __name__ == "__main__":
    """
    支持直接运行：
        python -m crawlo.commands.run spider_name
    """
    sys.exit(main(sys.argv[1:]))
