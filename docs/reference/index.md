# API参考

完整的 Crawlo API 技术文档。

## API文档

### [核心API](api/index.md)

### [命令行参考](cli-reference.md)
- `crawlo startproject` - 创建项目
- `crawlo genspider` - 生成爬虫
- `crawlo run` - 运行爬虫
- 其他命令

### [配置参考（全部配置项）](settings.md)
- 由 `crawlo/settings/schema.py` 生成：默认值、类型、取值约束、说明、引入版本

### [下载器能力表](downloaders.md)
- 由各下载器类的 `capabilities` 声明生成：HTTP/2、TLS 指纹、JavaScript 支持与安装方式

### [配置项参考](../guides/configuration/index.md)
- 完整配置项列表
- 默认值说明
- 使用示例

### [中间件参考](../concepts/middleware-chain.md)
- 内置中间件
- 自定义中间件
- 优先级配置

## 使用说明

- **查找API**- 按组件分类，快速定位
- **查看示例**- 每个API都有使用示例
- **了解参数**- 详细的参数说明和类型

## 相关资源

- 📚 [教程系列](../tutorials/) - 实践学习
- 🎯 [使用指南](../guides/) - 解决具体问题
- 📖 [核心概念](../concepts/) - 深入理解

---

**需要查阅API？**选择上方的分类开始。
