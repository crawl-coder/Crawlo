# Crawlo 文档

欢迎使用 Crawlo - 一个高性能、可扩展的 Python 爬虫框架。

## 什么是 Crawlo？

Crawlo 是一个基于 asyncio 的现代异步网络爬虫框架，专为高性能数据采集而设计。它提供了完整的工具集来处理从简单网页抓取到复杂分布式爬取的各种场景。

### 核心特性

- **高性能异步爬取**- 基于 asyncio 实现大规模并发抓取
- **智能混合下载器 (Hybrid)**- 自动在协议(aiohttp)与浏览器(Playwright)间智能切换
- **自适应选择器 (Adaptive)**- 基于元素指纹的自动修复技术，解决选择器失效痛点 — [使用指南 →](guides/adaptive-selector.md)
- **AI 适配层 (MCP Server)**- 让 LLM (Claude/Cursor) 直接驱动爬虫抓取数据
- **三种部署模式**- 支持内存模式、多节点协作、分布式系统的一键切换
- **分布式集群架构**- 无中心 Leader、Redis Stream + Consumer Group、故障自愈、协调退出 — [查看详情](distributed_architecture.md)
- **强大的反爬对抗**- Cloudflare 绕过（`CloudflareBypassMiddleware`，需在 `MIDDLEWARES` 中启用）、Stealth 指纹伪造及 Camoufox 支持
- **高度可配置的中间件**- 洋葱模型设计，处理请求、响应、重试、代理与过滤
- **详细的监控与日志**- 支持内存监控、健康检查、事件循环延迟探针及多平台消息通知

## 快速开始

### 安装

```bash
pip install crawlo
```

详见[安装指南](getting-started/installation.md)。

### 第一个爬虫

```python
from crawlo import Spider


class MySpider(Spider):
    name = 'example'
    start_urls = ['https://example.com/']

    async def parse(self, response):
        # 解析逻辑
        yield {'title': response.css('title::text').get()}

# 运行爬虫
# crawlo run example
```

## 文档导航

| 栏目 | 内容 |
|------|------|
| [快速开始](getting-started/index.md) | 安装、5 分钟上手、创建第一个爬虫 |
| [编写爬虫](guides/index.md) | [Spider 编写指南](guides/spider-guide.md)、[Request & Response](guides/request-response-usage.md)、[选择器](guides/adaptive-selector.md)、[Item 与管道](guides/items-pipelines.md)、[去重与队列](guides/dedup-queue.md)、[中间件](concepts/middleware-reference.md)、[扩展](guides/extension-guide.md)、[Shell](guides/shell-guide.md) |
| 配置与运行 | [配置指南](guides/configuration/index.md)、[运行模式](guides/configuration/run-modes.md)、[命令行](reference/cli-reference.md)、[定时任务](guides/scheduling/scheduler.md)、[背压](guides/scheduling/backpressure.md)、[检查点（断点续爬）](concepts/checkpoint-guide.md) |
| 分布式 | [分布式部署指南](guides/distributed-deployment.md)、[分布式架构](distributed_architecture.md)、[Worker 生命周期](concepts/distributed-worker-lifecycle.md)、[可靠性与故障恢复](concepts/distributed-reliability.md) |
| [生产部署](deployment.md) | systemd、Docker、Kubernetes、Redis 高可用、监控告警、代理池、升级回滚 |
| 进阶专题 | [下载器](guides/downloader-guide.md)、[CloakBrowser](guides/cloakbrowser-guide.md)、[Cloudflare 绕过](guides/cloudflare-bypass.md)、[通知](guides/notification-guide.md)、[MCP](guides/mcp-guide.md)、[插件开发](guides/plugin-development.md)、[场景决策树](guides/when-to-use.md) |
| [核心概念](concepts/index.md) | [架构设计](concepts/architecture.md)、[三种部署模式](architecture-overview.md)、请求 / 爬虫生命周期、并发与限流、队列语义、错误处理 |
| [参考](reference/index.md) | 命令行、全部配置项、统计字段、下载器能力表、API |
| [实战案例](examples/index.md) | 基础 / 进阶 / 生产级示例，[整站抓取教程](tutorials/real-world-catalog.md) |
| 升级与发布说明 | [1.7 → 1.8 升级指南](migration/1.7-to-1.8.md)、[curl 转换](migration/curl-conversion.md)、[发布说明](releases/v1.8.0rc3.md) |
| [常见问题](faq/index.md) | 安装、配置、性能、故障排查 |

## 学习路径

1. **入门**：[5 分钟快速上手](getting-started/5min-quickstart.md) → [创建第一个爬虫](getting-started/first-spider.md)
2. **写爬虫**：[Spider 编写指南](guides/spider-guide.md) → [Request & Response](guides/request-response-usage.md) → [Item 与管道](guides/items-pipelines.md)；用 [Shell](guides/shell-guide.md) 调试选择器
3. **跑起来**：[配置指南](guides/configuration/index.md) → [命令行](reference/cli-reference.md) → [检查点](concepts/checkpoint-guide.md)
4. **扩展到集群**：[三种部署模式](architecture-overview.md) → [分布式部署指南](guides/distributed-deployment.md) → [生产部署](deployment.md)
5. **深入**：[核心概念](concepts/index.md)，以及[下载器](guides/downloader-guide.md)、[自适应选择器](guides/adaptive-selector.md)等进阶专题

## 贡献

我们欢迎社区贡献！如果您想为 Crawlo 做出贡献：

1. Fork 项目仓库
2. 创建功能分支
3. 提交您的更改
4. 发起 Pull Request

## 许可证

Crawlo 采用 BSD 3-Clause 许可证发布，详见 [LICENSE](https://github.com/crawl-coder/Crawlo/blob/master/LICENSE)。