# 实战案例库

Crawlo 内置了多个实战案例，您可以直接参考其项目结构和抓取逻辑。仓库 [`examples/`](https://github.com/crawl-coder/Crawlo/blob/develop/examples/) 目录共有 6 个示例
（完整索引见 [examples/README.md](https://github.com/crawl-coder/Crawlo/blob/develop/examples/README.md)）：

| 示例 | 学什么 |
|------|--------|
| `simple_quickstart` | 最小爬虫，快速上手 |
| `real_world_catalog` | 整站抓取：分页 / 去重 / 存储 / 监控，自带本地 mock 站（教程见 [实战教程](../tutorials/real-world-catalog.md)） |
| `ofweek_standalone` | 工程化单机爬虫：通知 / 数据库 / 自适应选择器 |
| `ofweek_distributed` | 分布式爬虫：Redis Stream + 多 Worker |
| `mcp_quickstart` | MCP 客户端调用 `crawlo-mcp` |
| `plugin_hello_world` | 插件机制：自定义中间件 / 管道 / 扩展 |

## 文档内案例

| 文档 | 案例 |
|------|------|
| [基础爬虫示例](basic-spiders.md) | [简单网页抓取](basic-spiders.md#案例1-简单网页抓取) · [分页抓取](basic-spiders.md#案例2-分页抓取) · [表单提交](basic-spiders.md#案例3-表单提交) |
| [进阶爬虫示例](advanced-spiders.md) | [动态渲染](advanced-spiders.md#案例4-动态渲染) · [API 抓取](advanced-spiders.md#案例5-api-抓取) · [登录抓取](advanced-spiders.md#案例6-登录抓取) |
| [生产级爬虫示例](production-spiders.md) | [分布式抓取](production-spiders.md#案例7-分布式抓取) · [定时任务](production-spiders.md#案例8-定时任务) · [数据监控](production-spiders.md#案例9-数据监控) |
| [整站抓取 Cookbook（教程）](../tutorials/real-world-catalog.md) | 分页 / 去重 / 存储 / 监控，配套仓库示例 `real_world_catalog` |

---

## 仓库示例精选

以下精选了 `ofweek_standalone` 中两个基于同一站点的不同抓取方式，方便您对比学习。

---

## 1. OFweek 维科网自适应爬虫 (选择器自愈)
这个案例展示了 Crawlo 独有的**自适应选择器 (Adaptive Selector)**。

- **源码位置**: `examples/ofweek_standalone/ofweek_standalone/spiders/of_week_adaptive.py`
- **核心技术**:
    - **协议下载**: 项目 settings 使用 `AioHttpDownloader`，不启动浏览器；需要渲染 JavaScript 时见[下载器指南](../guides/downloader-guide.md)。
    - **`adaptive=True`**: 开启元素指纹追踪，当网站改版（如 Class 名变更）导致选择器失效时，框架能自动匹配相似元素。
    - **`identifier`**: 为每个选择器分配唯一 ID，实现跨运行周期的定位自愈。
- **适用场景**: 经常改版导致选择器失效的网站（详见[自适应选择器](../guides/adaptive-selector.md)）。

---

## 2. OFweek 维科网基础抓取 (高性能协议模式)
这个案例展示了在目标网站支持直接请求时，如何利用 **协议模式**实现极致的抓取性能。

- **源码位置**: `examples/ofweek_standalone/ofweek_standalone/spiders/of_week.py`
- **核心技术**: 
    - **异步 I/O**: 利用 `aiohttp` 或 `httpx` 进行非阻塞抓取。
    - **轻量级解析**: 直接解析返回的 HTML 源码，无需启动浏览器内核。
    - **极低资源占用**: 相比动态渲染模式，协议模式的并发能力提升 10 倍以上。
- **适用场景**: 接口公开、结构稳定、追求抓取速度的大规模项目。

---

## 如何运行这些示例？

1. **进入示例项目目录**:
 ```bash
 cd examples/ofweek_standalone
 ```
2. **安装 Crawlo**（该示例没有单独的 requirements.txt）:
 ```bash
 pip install crawlo
 # 或在仓库根目录: pip install -e .
 ```
3. **运行指定爬虫**:
 ```bash
 # 运行自适应选择器爬虫
 crawlo run of_week_adaptive

 # 运行基础协议爬虫
 crawlo run of_week
 ```

 > 无网环境可用 `OFWEEK_BASE_URL` 指向本地 mock 站（`python examples/simple_quickstart/demo_server.py`），见 [examples/README.md](https://github.com/crawl-coder/Crawlo/blob/develop/examples/README.md)。

---

## 更多功能参考
如果您想快速了解某个特定功能：

- [Cloudflare 绕过指南](../guides/cloudflare-bypass.md): 启用 `CloudflareBypassMiddleware` 与浏览器链配置。
- [代理池与轮换](../deployment/proxy-rotation.md): 静态代理与动态代理的配置。
- [通知指南](../guides/notification-guide.md) 与 `examples/ofweek_standalone/ofweek_standalone/spiders/of_week_with_notifications.py`: 飞书、钉钉等通知渠道的集成。
