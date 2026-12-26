#!/usr/bin/python
# -*- coding:UTF-8 -*-
"""Crawlo CLI commands module

Provides command-line interface commands for Crawlo framework:
- startproject: Create new Crawlo project
- genspider: Generate spider template
- run: Execute spider
- check: Validate spider definitions
- list: List available spiders
- stats: Show crawling statistics
- help: Display help information
- schedule: Schedule spider execution
- shell: Interactive crawling shell
"""

_commands = {
    'startproject': 'crawlo.commands.startproject',
    'genspider': 'crawlo.commands.genspider',
    'run': 'crawlo.commands.run',
    'check': 'crawlo.commands.check',
    'list': 'crawlo.commands.list',
    'stats': 'crawlo.commands.stats',
    'help': 'crawlo.commands.help',
    'schedule': 'crawlo.commands.schedule',
    'shell': 'crawlo.commands.shell',
    'dead-letter': 'crawlo.commands.dead_letter',
    'cluster': 'crawlo.commands.cluster',  # P3-B-02 分布式集群管理（state/reset/pause/resume/shutdown）
    'release': 'crawlo.commands.release',  # 弃用桩（CLI-07）：转调 scripts/release_check.py，仅源码仓库可用，2.0 删除
    'migrate-queue': 'crawlo.commands.migrate_queue',  # 旧版 pickle 队列数据迁移
}


def get_commands():
    return _commands


__all__ = ['get_commands']
