"""
定时任务命令行扩展
"""

import sys


def build_parser():
    """``crawlo schedule`` 的 parser（CLI-03，无参数）"""
    from crawlo.commands._cli_parser import build_command_parser

    return build_command_parser(
        "schedule",
        "启动定时任务守护进程（需在项目配置中设置 CRON_ENABLED = True；"
        "与 crawlo run schedule 相同，后者需在含 crawlo.cfg 的项目目录中运行）",
    )


def main(args):
    """运行定时任务命令"""
    from crawlo.commands._cli_parser import parse_command_args

    parse_command_args(build_parser(), args)
    # 加载项目配置（裸 SettingManager() 只含默认值，项目里的 CRON_ENABLED 读不到）
    from crawlo.commands._project import load_settings_optional

    ctx, settings = load_settings_optional()

    if not settings.get_bool('CRON_ENABLED', False):
        print("定时任务未启用，如需启用请在配置中设置 CRON_ENABLED = True")
        return 1

    # 启动定时任务调度器
    try:
        from crawlo.commands.scheduler import start_scheduler

        start_scheduler(str(ctx.root) if ctx else None)
    except KeyboardInterrupt:
        print("\n接收到中断信号，正在停止调度器...")
    except Exception as e:
        print(f"调度器运行出错: {e}")
        import traceback

        traceback.print_exc()
        sys.exit(1)

    return 0
