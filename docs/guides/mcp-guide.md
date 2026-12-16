# MCP 集成指南

> Crawlo 提供 `crawlo-mcp`（Model Context Protocol）服务器，把框架的抓取能力暴露给 Claude / Cursor 等 AI 助手，让 AI 直接读取网页、抽取数据、批量抓取多个页面。

## 什么是 MCP

MCP（Model Context Protocol）是 AI 助手与外部工具之间的标准协议。`crawlo-mcp` 以 **stdio 传输**运行一个 MCP 服务器，AI 客户端（Claude Desktop、Cursor、Codex 等）配置后即可调用 Crawlo 的抓取能力。

## 安装与启动

```bash
# 安装带 mcp 扩展的 Crawlo（1.8 预发布版；开发版把 @v1.8.0rc1 换成 @develop）
pip install "crawlo[mcp] @ git+https://github.com/crawl-coder/Crawlo.git@v1.8.0rc1"

# 启动服务器（stdio，供 MCP 客户端拉起）
crawlo-mcp

# 或
python -m crawlo.mcp.server
```

验证是否可用：

```bash
crawlo-mcp --help # 若正常输出帮助即安装成功
```

> 说明：`stealth` 模式使用 DrissionPage，`max-stealth` 模式使用 Camoufox，两者都在 `render` 扩展里（`stealth` 扩展只含 CloakBrowser，MCP 用不到）：
> `pip install "crawlo[mcp,render] @ git+https://github.com/crawl-coder/Crawlo.git@v1.8.0rc1"`。
> `stealth` 模式需要本机已安装 Chrome / Chromium；`max-stealth` 模式需先执行一次 `python -m camoufox fetch` 下载浏览器。

## 六个工具

服务器暴露以下工具（`crawlo.mcp.server`）：

| 工具 | 说明 | 主要参数 |
|---|---|---|
| `fetch` | 抓取网页内容 | `url`、`mode`（basic/stealth/max-stealth）、`format`（html/markdown/text，默认 markdown）、`max_length`、`cookies`、`persist_session`（默认 True，按主机保存 Cookie 供后续请求使用） |
| `extract` | 抓取页面转为纯文本后按正则匹配，返回每处匹配及上下文 | `url`、`pattern`（正则，忽略大小写）、`mode`、`context_chars`（默认 150）、`cookies` |
| `spider` | 并发抓取多个 URL，返回汇总 | `urls`（列表）、`mode`、`format`、`concurrency`（默认 2，最大 5）、`delay`（批次间隔秒，默认 0）、`cookies` |
| `evaluate` | 在页面执行 JS 并返回结果 | `url`、`script`、`mode` |
| `screenshot` | 页面截图（返回 base64 PNG） | `url`、`mode`（stealth/max-stealth） |
| `status` | 服务器/框架状态 | 无 |

### fetch 三级抓取模式

- **basic**：普通 HTTP 请求（1-3s），适合大多数公开页面。
- **stealth**：无头浏览器 + 反检测（3-10s），适合有基础反爬的站点。
- **max-stealth**：Camoufox 隐身浏览器（10s+），适合强防护站点（如 Cloudflare）。

## 与 Claude / Cursor 集成

在 MCP 客户端配置文件中注册：

```json
{
  "mcpServers": {
    "crawlo": {
      "command": "crawlo-mcp",
      "args": []
    }
  }
}
```

（Claude Desktop：`~/Library/Application Support/Claude/claude_desktop_config.json`；Cursor：`~/.cursor/mcp.json`。）

配置后，AI 对话中即可说："用 crawlo 抓取 https://example.com 并总结"、"抽取这个页面的所有商品标题" 等。

## 客户端编程示例

用 Python MCP 客户端库直接调用：

```python
import asyncio
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client


async def main():
    params = StdioServerParameters(command="crawlo-mcp", args=[])
    async with stdio_client(params) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            tools = await session.list_tools()
            print("可用工具:", [t.name for t in tools.tools])

            result = await session.call_tool(
                "fetch",
                {"url": "https://example.com", "mode": "basic", "format": "markdown"},
            )
            print(result.content[0].text[:300])


asyncio.run(main())
```

完整可运行示例见 [`examples/mcp_quickstart`](https://github.com/crawl-coder/Crawlo/blob/develop/examples/mcp_quickstart/)。

## 配置项

`crawlo-mcp` 没有专用的配置项或环境变量，行为由命令行参数与每次工具调用的参数决定：

- 命令行：`--transport`（stdio / sse / streamable-http，默认 stdio）、`--host`、`--port`（仅 HTTP 传输）
- 抓取模式：每次调用通过 `mode` 参数指定（basic / stealth / max-stealth；`fetch` 默认 basic，`evaluate` / `screenshot` 默认 stealth）
- 返回内容上限：`fetch` 的 `max_length` 参数（字符，0 = 不限制）
- 抓取超时：内置为 30 秒，暂不可配置
- 浏览器参数为内置固定值，不读取项目 settings（`BROWSER_HEADLESS`、`CAMOUFOX_HUMANIZE`、`BROWSER_MAX_PAGES` 等均不生效）：stealth 模式为无头 DrissionPage 单页面，max-stealth 模式为无头 Camoufox

## 实现细节与注意事项

- **stdio 输出污染**：Camoufox 等浏览器可能向 stdout 打印日志，破坏 MCP 协议；服务器通过 `_redirect_browser_stdout()` 重定向浏览器输出，保证 stdio 通道纯净。
- **浏览器单例池**：`stealth` / `max-stealth` 模式各复用一个浏览器实例，长连接下注意内存；浏览器参数不可配置，内存过高时重启 `crawlo-mcp` 即可。
- **错误提示**：工具失败时返回带 `hint` 的引导信息，方便 AI 自行调整参数重试。
- 生产环境建议通过 supervisor 等守护 `crawlo-mcp`，并限制可访问域名。

## 常见问题

**Q: `crawlo-mcp` 启动后没有任何输出？**A: stdio 服务器正常，等待客户端连接时不输出内容属正常现象。

**Q: `fetch` 在 stealth 模式下报浏览器未安装？**A: 安装 `render` 扩展（见上文安装命令），并确认本机有 Chrome / Chromium（DrissionPage 使用）；max-stealth 模式还需执行 `python -m camoufox fetch`。

**Q: 如何让 AI 只抓取特定域名？**A: `crawlo-mcp` 本身不限制 URL，也不读取项目配置或中间件；需在 MCP 客户端的工具授权或网络层（出口代理 / 防火墙）做限制。
