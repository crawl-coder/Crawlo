# 使用指南

本系列指南按使用场景分类，帮助你解决具体的开发问题。

## 指南分类

### [配置指南](configuration/index.md)
- 基础配置
- [三种运行模式详解](configuration/run-modes.md)（单机 / 多进程共享队列 / 分布式）
- 高级配置
- 配置示例

### [扩展系统](extension-guide.md)
- 9 个内置扩展：日志/监控/健康检查/请求录制/事件循环延迟探针
- 自定义扩展开发
- ExtensionManager 事件订阅

### [通知系统](notification-guide.md)
- 5 渠道：钉钉/飞书/企微/邮件/短信
- 31 个内置消息模板（通用 17 个 + 资源监控 14 个）
- 自定义模板 + 防刷机制

### [中间件参考](../concepts/middleware-reference.md)
- 11 个内置中间件逐一说明
- 洋葱模型执行顺序 + 优先级表
- 自定义中间件开发

### [代理配置](proxy-guide.md)
- 静态代理列表 + 动态 API
- 失败计数 + 自动切换 / 直连降级

### [Cloudflare 绕过](cloudflare-bypass.md)
- 自动检测 JS Challenge / Turnstile
- CloakBrowser / Camoufox / Playwright 三种浏览器
- 与 HybridDownloader 协同

### [交互式终端 Shell](shell-guide.md)
- 调试选择器 / 分析页面结构 / 验证提取逻辑
- 快速测试请求参数、Headers、Cookies、代理
- 自适应选择器工作流
- 从 curl 命令直接抓取

### [Helpers 工具集](helpers-reference.md)
- TimeUtils: 时间格式化与解析
- TextCleaner: HTML/空白符/文本清洗
- FileDownloader: 异步下载 + 失败重试（不支持断点续传）
- MySQLExistsChecker: 数据库去重检查

### [自适应选择器](adaptive-selector.md)
- 元素指纹 + 多维度相似度匹配
- 网站改版时选择器自动恢复
- class/层级/文本/属性变化全覆盖
- SQLite/Redis 双存储后端

### 调度指南
- [定时任务调度器](scheduling/scheduler.md) — Cron + Interval 双触发模式
- 并发控制与限速：见 [并发与限流模型](../concepts/concurrency.md)、[下载与频率控制](configuration/index.md)（第 2 节）
- [背压系统](scheduling/backpressure.md)

### 其他指南
- [下载器指南](downloader-guide.md) — HybridDownloader 路由与各下载器能力
- [CloakBrowser](cloakbrowser-guide.md) — 源码级隐身浏览器
- [Request & Response](request-response-usage.md) — 请求构造与响应解析
- [MCP 集成](mcp-guide.md) — 给 AI 助手提供抓取工具
- [Prometheus 集成](prometheus-integration.md) — 指标导出
- [插件开发](plugin-development.md) — 自定义组件注册
- [场景决策树](when-to-use.md) — 按需求选功能
- [分布式测试](distributed-test.md) — 5 Worker 分布式演练


## 按场景查找

| 你的需求 | 查看指南 |
|---------|---------|
| **如何配置爬虫？**| [配置指南](configuration/index.md) |
| **如何提升性能？**| [并发与限流模型](../concepts/concurrency.md)、[背压系统](scheduling/backpressure.md) |
| **如何绕过反爬？**| [Cloudflare 绕过](cloudflare-bypass.md)、[中间件参考](../concepts/middleware-reference.md) |
| **如何存储数据？**| [数据存储 (Pipeline) 配置](configuration/index.md)（第 6 节） |
| **如何部署上线？**| 查看[生产部署文档](../deployment.md) |

## 使用建议

- 🔍 **按需查阅**：不需要从头到尾阅读，根据需求查找对应指南
- 📝 **参考示例**：每个指南都有实际代码示例
- 🔗 **交叉引用**：相关主题会互相链接，方便深入学习

---

**需要解决具体问题？**选择上方的指南分类开始阅读。
