#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""crawlo-mcp 客户端示例。

用法:
    python client_example.py

依赖:
    pip install "crawlo[mcp]"
"""

import asyncio
import os
import sys

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import get_default_environment, stdio_client

# 抓取目标：默认 example.com；本地 mock 站 / CI 冒烟时用环境变量 MCP_EXAMPLE_URL 覆盖
TARGET_URL = os.environ.get("MCP_EXAMPLE_URL", "https://example.com")


async def main() -> int:
    # 使用当前 Python 解释器启动服务器，避免 PATH 中的旧入口指向其他环境
    # 服务器子进程默认只继承 HOME/PATH 等少数环境变量（mcp 的安全策略）；
    # 透传 PYTHONPATH / PYTHONWARNINGS，以源码目录（未 pip 安装）运行时服务器才能导入 crawlo
    env = get_default_environment()
    for key in ("PYTHONPATH", "PYTHONWARNINGS"):
        if key in os.environ:
            env[key] = os.environ[key]
    params = StdioServerParameters(
        command=sys.executable, args=["-m", "crawlo.mcp.server"], env=env
    )

    async with stdio_client(params) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()

            # 1. 列出工具
            tools = await session.list_tools()
            print("可用工具:", [t.name for t in tools.tools])
            print()

            # 2. 抓取 TARGET_URL（basic 模式，markdown 输出，限制长度）
            result = await session.call_tool(
                "fetch",
                {
                    "url": TARGET_URL,
                    "mode": "basic",
                    "format": "markdown",
                    "max_length": 500,
                },
            )
            print("=== fetch 结果 ===")
            for block in result.content:
                print(getattr(block, "text", str(block))[:600])
            print()

            # 3. 服务器状态
            status = await session.call_tool("status", {})
            print("=== status 结果 ===")
            for block in status.content:
                print(getattr(block, "text", str(block))[:300])

    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
