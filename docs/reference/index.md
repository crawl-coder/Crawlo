# API参考

完整的 Crawlo API 技术文档。

## API文档

### [API 入口](api/index.md)
- 主要入口的用法与可运行示例

### [命令行参考](cli-reference.md)
- `crawlo startproject` / `genspider` / `run` / `list` / `check` / `stats` / `shell`
- `schedule`、`dead-letter`、`cluster`、`migrate-queue`、`crawlo-mcp`

### [配置参考（全部配置项）](settings.md)
- 由 `crawlo/settings/schema.py` 生成：默认值、类型、取值约束、说明、引入版本

### [下载器能力表](downloaders.md)
- 由各下载器类的 `capabilities` 声明生成：HTTP/2、TLS 指纹、JavaScript 支持与安装方式

### [运行统计字段说明](stats-fields.md)
- 解释 `<spider> stats:` 日志中每个字段的含义、单位、来源与计算口径
- 覆盖生命周期、请求/响应/item、去重、队列、并发与延迟、MySQL 管道等字段
- 附常见异常现象的排查入口

### [配置指南](../guides/configuration/index.md)
- 按场景组织的配置说明与示例（完整配置项列表以上面的[配置参考](settings.md)为准）

### [API 面（公开符号清单）](api-surface.md)
- 全部公开符号及其状态（frozen / experimental / deprecated）

### [弃用记录](DEPRECATION.md)
- 弃用项、替代写法、`LEGACY_*` 开关与计划删除版本

### [中间件参考](../concepts/middleware-reference.md) · [中间件链](../concepts/middleware-chain.md)
- 内置中间件
- 自定义中间件
- 优先级配置

## 使用说明

- **常用写法**：先看 [API 入口](api/index.md)（Spider / Request / CrawlerProcess / 管道 / 中间件 / 扩展的可运行示例）
- **查找符号**：在 [API 面](api-surface.md) 中按模块查找，并确认状态
- **查配置**：[配置参考](settings.md) 列出每个配置项的默认值、类型与取值范围

## 相关资源

- 💡 [实战案例](../examples/index.md) - 实践学习
- 🎯 [使用指南总览](../guides/index.md) - 解决具体问题
- 📖 [核心概念](../concepts/index.md) - 深入理解

---

**需要查阅API？**选择上方的分类开始。
