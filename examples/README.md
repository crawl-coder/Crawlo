# Crawlo Examples

爬虫示例均使用双层项目结构（与 `crawlo startproject` 生成的一致）；`mcp_quickstart`、
`plugin_hello_world` 是单脚本 / 插件包，`scrapy_ofweek` 是 Scrapy 对照项目。

> **统一学习路径**：大部分示例围绕同一个网站
> [ee.ofweek.com](https://ee.ofweek.com/)（新闻目录站）展开——
> `simple_quickstart`（最小爬虫）→ `real_world_catalog`（整站抓取）→
> `ofweek_standalone`（工程化）→ `ofweek_distributed`（分布式）。
> 场景选择见 [docs/guides/when-to-use.md](../docs/guides/when-to-use.md)。

## 示例索引

| 示例 | 学什么 | 运行方式 | 外部依赖 / 关键配置 |
|------|--------|---------|---------|
| **simple_quickstart** | 不到 30 行跑通第一个爬虫（ee.ofweek.com） | `python run.py` | 无 |
| **real_world_catalog** | 整站抓取 cookbook：分页/去重/存储/监控 | `python run.py` | `demo_server.py` 本地目录站；`--distributed` 需 Redis |
| **ofweek_spider** | 最简模板项目（startproject 生成后微调） | `python run.py` | `SPIDER_MODULES` |
| **ofweek_standalone** | 工程化单机爬虫：通知/DB/自适应抓取 | `python run.py` | MySQL（`MySQLPipeline`）；钉钉通知读环境变量 `DINGTALK_WEBHOOK` |
| **ofweek_distributed** | 分布式爬虫：Redis Streams + Worker 集群 | `python run.py`（多终端启动多 Worker） | Redis、MySQL；`QUEUE_TYPE = redis_stream` |
| **eastmoney_fin_report_crawler** | 多 spider 并发：6 个财报爬虫同时运行 | `python run.py` | `CONCURRENCY`；只抓指定股票用 `EASTMONEY_STOCKS` |
| **infoq_dynamic_test** | 动态下载器：Playwright/CloakBrowser | `python run.py protocol` | 浏览器（`pip install "crawlo[stealth]"`，Playwright 用 `crawlo[render]`）；`DOWNLOADER` |
| **mcp_quickstart** | MCP 客户端调用 `crawlo-mcp` 抓取 | `python client_example.py` | `pip install "crawlo[mcp]"` |
| **plugin_hello_world** | 插件机制：自定义中间件/管道/扩展 + 短名称启用 | 见其 README | 无 |
| **scrapy_ofweek** | Scrapy 对照示例（非 Crawlo 原生） | `scrapy crawl ofweek_spider` | Scrapy |

## 通用运行方式

```bash
# 正常爬虫运行模式
cd examples/<project_name>
python run.py

# 定时任务模式
python run.py --schedule
```

> **注意**：运行示例前需将 Crawlo 安装到当前环境（`pip install -e .`），或将仓库根目录加入 `PYTHONPATH`。

## 指向本地 mock 站（无网环境）

示例的目标站点可以用环境变量改成本地地址（不设时抓真实站点）：

| 示例 | 环境变量 |
|------|---------|
| simple_quickstart / ofweek_spider / ofweek_standalone / ofweek_distributed | `OFWEEK_BASE_URL`（如 `http://127.0.0.1:9100`，可用 `simple_quickstart/demo_server.py` 起 mock 站）、`OFWEEK_MAX_PAGES`（列表页数） |
| real_world_catalog | `CATALOG_BASE_URL`、`CATALOG_MAX_PAGES`、`CATALOG_OUTPUT_PATH` |
| eastmoney_fin_report_crawler | `EASTMONEY_API_BASE`（两个接口域名统一指向该地址）、`EASTMONEY_STOCKS` |
| mcp_quickstart | `MCP_EXAMPLE_URL` |

## 冒烟测试（CI）

每个示例在 [tests/examples_smoke/test_examples_smoke.py](../tests/examples_smoke/test_examples_smoke.py)
中有一条冒烟用例：子进程以 `-W error::DeprecationWarning` 运行示例入口，目标站点指向本地
mock 站，断言正常退出、没有弃用告警并产出数据（浏览器示例只检查可加载，Scrapy 示例只检查语法）。
**新增示例时需在该文件的 `SMOKE_CASES` 中登记一条用例**，否则测试失败。

```bash
python -m pytest tests/examples_smoke -q
```
