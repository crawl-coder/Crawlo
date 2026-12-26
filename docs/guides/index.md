# 使用指南总览

使用类文档按"写爬虫 → 配置运行 → 分布式 → 生产部署 → 进阶专题"组织。不需要从头读，按需求查找即可。

## 编写爬虫

| 文档 | 内容 |
|------|------|
| [Spider 编写指南](spider-guide.md) | 类属性、`start_requests`、回调与 errback、`cb_kwargs` / `meta`、生命周期钩子、`-a` 参数、常见错误 |
| [Request & Response](request-response-usage.md) | 构造请求（GET / POST / JSON / 表单）、解析响应、`response.follow` |
| [选择器与自适应选择器](adaptive-selector.md) | CSS / XPath 提取；元素指纹让选择器在网站改版后自动恢复 |
| [Item 与管道](items-pipelines.md) | 定义 Item、编写管道、`PIPELINES` 优先级、`DropItem`、内置管道与所需依赖 |
| [去重与队列用法](dedup-queue.md) | 内存 / Redis 去重、`FILTER_CLASS`、`dont_filter`、跨运行去重、队列类型选择 |
| [中间件参考](../concepts/middleware-reference.md) | 内置下载中间件、执行顺序、自定义中间件 |
| [扩展系统](extension-guide.md) | 内置扩展（日志 / 监控 / 健康检查 / 请求录制等）与自定义扩展 |
| [交互式终端 Shell](shell-guide.md) | 调试选择器、验证提取逻辑、从 curl 命令直接抓取 |

## 配置与运行

| 文档 | 内容 |
|------|------|
| [配置指南](configuration/index.md) | 配置来源与优先级、按场景的配置示例 |
| [运行模式详解](configuration/run-modes.md) | standalone / auto / distributed 的配置与切换 |
| [命令行参考](../reference/cli-reference.md) | `crawlo run` / `list` / `check` / `shell` / `cluster` / `dead-letter` 等 |
| [定时任务调度器](scheduling/scheduler.md) | Cron 与固定间隔两种触发方式 |
| [背压系统](scheduling/backpressure.md) | 队列上限与种子水位 |
| [检查点（断点续爬）](../concepts/checkpoint-guide.md) | Ctrl+C 后从断点继续、`--fresh` |

## 分布式与生产部署

| 文档 | 内容 |
|------|------|
| [分布式部署指南](distributed-deployment.md) | 从单机切到分布式、多 worker 启动、`crawlo cluster`、`crawlo dead-letter` |
| [分布式测试](distributed-test.md) | 多 worker 分布式演练 |
| [生产部署](../deployment.md) | systemd、Docker、Kubernetes、Redis 高可用、监控告警、升级回滚 |

## 进阶专题

| 文档 | 内容 |
|------|------|
| [下载器指南](downloader-guide.md) | HybridDownloader 路由与各下载器能力 |
| [CloakBrowser](cloakbrowser-guide.md) | 源码级隐身浏览器 |
| [Cloudflare 绕过](cloudflare-bypass.md) | 自动检测挑战页并交给浏览器处理 |
| [代理配置](proxy-guide.md) | 静态代理列表、动态 API、失败切换 |
| [通知系统](notification-guide.md) | 钉钉 / 飞书 / 企微 / 邮件 / 短信与消息模板 |
| [Prometheus 集成](prometheus-integration.md) | 指标导出 |
| [MCP 集成](mcp-guide.md) | 给 AI 助手提供抓取工具 |
| [插件开发](plugin-development.md) | 打包并注册自定义中间件 / 管道 / 扩展 |
| [Helpers 工具集](helpers-reference.md) | 时间、文本清洗、文件下载等工具 |
| [场景决策树](when-to-use.md) | 按需求选功能 |

## 按场景查找

| 你的需求 | 查看 |
|---------|------|
| 写第一个正式的爬虫 | [Spider 编写指南](spider-guide.md) |
| 把数据存进文件或数据库 | [Item 与管道](items-pipelines.md) |
| 第二次运行抓到 0 条 | [去重与队列用法](dedup-queue.md) |
| 提升吞吐 | [并发与限流模型](../concepts/concurrency.md)、[背压系统](scheduling/backpressure.md) |
| 绕过反爬 | [Cloudflare 绕过](cloudflare-bypass.md)、[代理配置](proxy-guide.md)、[中间件参考](../concepts/middleware-reference.md) |
| 多台机器一起抓 | [分布式部署指南](distributed-deployment.md) |
| 部署上线 | [生产部署](../deployment.md) |
