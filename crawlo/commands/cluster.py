#!/usr/bin/python
# -*- coding: UTF-8 -*-
"""
命令行入口：crawlo cluster，分布式集群管理（P3-B-02 方案 C 兜底）。

用法：
    crawlo cluster state   <project> <spider>                查看当前 control:state
    crawlo cluster reset   <project> <spider>                重置 control:state→running + 清 leader 锁（B-02 兜底：0 Worker 残留 shutdown 时用）
    crawlo cluster pause   <project> <spider>                暂停所有 Worker（持久化 SET + Pub/Sub）
    crawlo cluster resume  <project> <spider>                恢复所有 Worker
    crawlo cluster shutdown <project> <spider> [--no-cleanup] 通知所有 Worker 停止（SET + Pub/Sub；默认删 leader 锁）

默认连接 redis://127.0.0.1:6379/0，如需自定义用环境变量 REDIS_URL 或 --redis-url：
    crawlo cluster reset map_project map_spider --redis-url redis://user:pass@host:6379/2
"""

import sys
import asyncio

from crawlo.logging import get_logger
from crawlo.utils.redis.keys import ClusterKeys

logger = get_logger(__name__)


_ACTIONS = {
    "state": "查看 control:state + registry 摘要",
    "reset": "清 control:state + leader（B-02 兜底命令）",
    "pause": "持久化暂停所有 Worker",
    "resume": "恢复所有 Worker",
    "shutdown": "通知所有 Worker 停止（默认删除 leader 锁）",
}


def build_parser():
    """``crawlo cluster`` 的 parser（CLI-03）：子命令 state/reset/pause/resume/shutdown"""
    import argparse

    from crawlo.commands._cli_parser import build_command_parser

    common = argparse.ArgumentParser(add_help=False)
    common.add_argument(
        "--redis-url",
        metavar="URL",
        help="目标 Redis（--redis-url > CRAWLO_REDIS_URL > REDIS_URL > 默认 redis://127.0.0.1:6379/0）",
    )

    parser = build_command_parser(
        "cluster",
        "分布式集群管理（P3-B-02）",
        "公共选项 --redis-url 可写在任一位置。\n示例:\n"
        "  crawlo cluster state my_project my_spider\n"
        "  crawlo cluster reset my_project my_spider --redis-url redis://host:6379/2",
    )
    subparsers = parser.add_subparsers(dest="action", metavar="<action>")
    for name, help_text in _ACTIONS.items():
        sub = subparsers.add_parser(
            name,
            parents=[common],
            help=help_text,
            description=help_text,
            allow_abbrev=False,
        )
        sub.add_argument("project", nargs="?", help="项目名（PROJECT_NAME）")
        sub.add_argument("spider", nargs="?", help="爬虫名")
        if name == "shutdown":
            sub.add_argument(
                "--no-cleanup",
                action="store_true",
                help="不删除 leader 锁（control:state 始终保持 shutdown，dedup/registry 始终保留）",
            )
    return parser


def main(args):
    from crawlo.commands._cli_parser import (
        parse_command_args,
        split_subcommand,
        subcommand_parsers,
    )

    parser = build_parser()
    action, rest = split_subcommand(args, value_options=("--redis-url",))
    if action is None:
        if rest == ["--help"]:
            parser.print_help()
            return
        _print_usage()
        return

    if action == "help":
        _print_usage()
        return

    sub = subcommand_parsers(parser).get(action)
    if sub is None:
        print(f"未知 action: {action}")
        _print_usage()
        sys.exit(1)

    ns = parse_command_args(sub, rest)
    if not ns.project or not ns.spider:
        print("错误：缺少 <project> / <spider> 参数")
        _print_usage()
        sys.exit(1)

    project = ns.project
    spider = ns.spider
    redis_url = _extract_redis_url(
        ["--redis-url", ns.redis_url] if ns.redis_url else []
    )

    if action == "state":
        asyncio.run(_show_state(project, spider, redis_url))
    elif action == "reset":
        asyncio.run(_reset(project, spider, redis_url))
    elif action == "pause":
        asyncio.run(_pause(project, spider, redis_url))
    elif action == "resume":
        asyncio.run(_resume(project, spider, redis_url))
    elif action == "shutdown":
        asyncio.run(_shutdown(project, spider, redis_url, cleanup=not ns.no_cleanup))


def _print_usage():
    print("crawlo cluster — 分布式集群管理（P3-B-02）")
    print()
    print("用法:")
    print(
        "  crawlo cluster state    <project> <spider>                  查看 control:state + registry 摘要"
    )
    print(
        "  crawlo cluster reset    <project> <spider>                  清 control:state + leader（B-02 兜底命令）"
    )
    print(
        "  crawlo cluster pause    <project> <spider>                  持久化暂停所有 Worker"
    )
    print(
        "  crawlo cluster resume   <project> <spider>                  恢复所有 Worker"
    )
    print(
        "  crawlo cluster shutdown <project> <spider> [--no-cleanup]   通知所有 Worker 停止（默认删除 leader 锁）"
    )
    print()
    print("公共选项（任一位置可加）:")
    print(
        "  --redis-url redis://host:port/db                            目标 Redis（--redis-url > CRAWLO_REDIS_URL > REDIS_URL > 默认值）"
    )


def _extract_redis_url(args):
    from crawlo.commands._redis_url import resolve_redis_url

    return resolve_redis_url(args)


# ----------------------------------------------------------------------
# 实际动作（都走 aioredis，避免依赖完整 Crawlo settings）
# ----------------------------------------------------------------------


async def _show_state(project, spider, redis_url):
    keys = ClusterKeys(project, spider)
    ns = keys.base
    try:
        import redis.asyncio as aioredis

        r = aioredis.from_url(redis_url, socket_connect_timeout=3)
    except Exception as e:
        print(f"[cluster state] 无法创建 Redis 客户端: {e}")
        sys.exit(1)

    # 键名与运行时同源（ClusterKeys，CLU-02）
    control_key = keys.control_state
    leader_key = keys.lock("leader")
    workers_key = keys.registry_workers
    heartbeats_key = keys.registry_heartbeats

    # ---- 控制状态 ----
    state = await r.get(control_key)
    if isinstance(state, bytes):
        state = state.decode("utf-8")
    leader = await r.get(leader_key)
    if isinstance(leader, bytes):
        leader = leader.decode("utf-8")[:32] + ("..." if len(leader) > 32 else "")
    alive_cnt = await r.zcard(heartbeats_key)
    workers_cnt = await r.hlen(workers_key)

    stream_main = keys.stream_tasks
    stream_high = keys.stream_tasks_high
    stream_failed = keys.stream_failed
    xlen_main = await r.xlen(stream_main)
    xlen_high = await r.xlen(stream_high)
    xlen_dead = await r.xlen(stream_failed)

    print(f"[cluster] project={project} spider={spider} namespace={ns}")
    print(f"  control:state      = {state or '<running (no key)>'}")
    print(f"  lock:leader        = {leader or '<none>'}")
    print(
        f"  registry workers   = {workers_cnt} total / {alive_cnt} alive (heartbeats)"
    )
    print(
        f"  stream xlen        = main:{xlen_main}  high:{xlen_high}  dead_letter:{xlen_dead}"
    )

    # ---- XPENDING 概览（仅在有消息时执行，避免 INFO 级报错）----
    try:
        for sname, skey in (("main", stream_main), ("high", stream_high)):
            if xlen_main or sname != "main":
                pending = await r.xpending(skey)
                if pending and pending.get("pending"):
                    print(
                        f"  pending[{sname}] total={pending['pending']}  consumers={list(pending.get('consumers', {}).keys())[:3]}"
                    )
    except Exception as e:
        logger.debug(f"XPENDING overview failed: {e}")

    await r.aclose()


async def _reset(project, spider, redis_url):
    """B-02 方案 C 兜底：强制清理 control:state + lock:leader 以及可选 stream:failed 清零"""
    keys = ClusterKeys(project, spider)
    ns = keys.base
    print(f"[cluster reset] namespace={ns} 即将执行：")
    print(f"  - SET  {ns}:control:state = running   （替代 shutdown/paused 残留）")
    print(f"  - DEL  {ns}:lock:leader                （清孤立 Leader 锁）")
    print()
    resp = input("确认执行? [y/N] ").strip().lower()
    if resp not in ("y", "yes"):
        print("已取消。")
        return

    try:
        import redis.asyncio as aioredis

        r = aioredis.from_url(redis_url, socket_connect_timeout=3)
    except Exception as e:
        print(f"[cluster reset] 无法创建 Redis 客户端: {e}")
        sys.exit(1)

    try:
        control_key = keys.control_state
        leader_key = keys.lock("leader")
        await r.set(control_key, "running")
        await r.delete(leader_key)
        print("  ✓ control:state → running")
        print("  ✓ lock:leader deleted")

        # 额外：如果 registry:heartbeats 全 dead（> 1 天老）也提示
        heartbeats_key = keys.registry_heartbeats
        hb_cnt = await r.zcard(heartbeats_key)
        if hb_cnt == 0:
            print(
                "  ℹ registry:heartbeats = 0，确认集群当前无活跃 Worker，reset 安全。"
            )
        else:
            print(
                f"  ⚠ registry:heartbeats 仍有 {hb_cnt} 条记录。若 Worker 还在运行，请先停止它们。"
            )
    finally:
        try:
            await r.aclose()
        except Exception as e:
            logger.debug(f"Redis client close failed: {e}")
    print()
    print("reset 完成：Worker 下次启动将正常进入 running 状态。")


async def _pause(project, spider, redis_url):
    print(f"[cluster pause] {project}/{spider} ...")
    try:
        from crawlo.cluster.config import DynamicConfig
        from crawlo.cluster.messaging import ClusterMessenger
        import redis.asyncio as aioredis

        r = aioredis.from_url(redis_url, socket_connect_timeout=3)
        namespace = ClusterKeys(project, spider).base
        # 除持久化 control:state 外同时 PUBLISH：在线 Worker 立即暂停 / 恢复（含空闲阻塞出队中的），
        # 不必等 CLUSTER_CONTROL_POLL_INTERVAL 轮询（此前只写键，输出却称已 PUBLISH）
        dc = DynamicConfig(
            r,
            messenger=ClusterMessenger(r, namespace),
            namespace=namespace,
            enabled=True,
        )
        await dc.pause_spider()
        print("✓ pause 成功：SET control:state = paused + PUBLISH control:pause 发出")
        await r.aclose()
    except Exception as e:
        print(f"pause 失败: {e}")
        sys.exit(1)


async def _resume(project, spider, redis_url):
    print(f"[cluster resume] {project}/{spider} ...")
    try:
        from crawlo.cluster.config import DynamicConfig
        from crawlo.cluster.messaging import ClusterMessenger
        import redis.asyncio as aioredis

        r = aioredis.from_url(redis_url, socket_connect_timeout=3)
        namespace = ClusterKeys(project, spider).base
        # 除持久化 control:state 外同时 PUBLISH：在线 Worker 立即暂停 / 恢复（含空闲阻塞出队中的），
        # 不必等 CLUSTER_CONTROL_POLL_INTERVAL 轮询（此前只写键，输出却称已 PUBLISH）
        dc = DynamicConfig(
            r,
            messenger=ClusterMessenger(r, namespace),
            namespace=namespace,
            enabled=True,
        )
        await dc.resume_spider()
        print(
            "✓ resume 成功：SET control:state = running + PUBLISH control:resume 发出"
        )
        await r.aclose()
    except Exception as e:
        print(f"resume 失败: {e}")
        sys.exit(1)


async def _shutdown(project, spider, redis_url, cleanup=True):
    print(f"[cluster shutdown] {project}/{spider}  cleanup={cleanup} ...")
    try:
        from crawlo.cluster.config import DynamicConfig
        from crawlo.cluster.messaging import ClusterMessenger
        import redis.asyncio as aioredis

        r = aioredis.from_url(redis_url, socket_connect_timeout=3)
        namespace = ClusterKeys(project, spider).base
        # 与 pause/resume 一致：持久化 control:state 的同时 PUBLISH，在线 Worker 立即停止；
        # cleanup 只删 leader 锁，不再把 control:state 改回 running（此前紧接着覆盖了 shutdown，
        # 只靠轮询的 Worker 读不到停止信号）
        dc = DynamicConfig(
            r,
            messenger=ClusterMessenger(r, namespace),
            namespace=namespace,
            enabled=True,
        )
        await dc.shutdown_cluster(cleanup=cleanup)
        print(
            "✓ shutdown 成功：SET control:state = shutdown + PUBLISH control:shutdown 发出"
            + ("，已删除 lock:leader" if cleanup else "（保留 lock:leader）")
        )
        print(
            "  control:state 保持 shutdown：Worker 全部退出后，下次启动由 "
            "CLUSTER_AUTO_CLEAR_SHUTDOWN_ON_START 自动清除，或执行 crawlo cluster reset"
        )
        await r.aclose()
    except Exception as e:
        print(f"shutdown 失败: {e}")
        sys.exit(1)
