# Crawlo Examples

爬虫示例均使用双层项目结构（与 `crawlo startproject` 生成的一致）；`mcp_quickstart`、
`plugin_hello_world` 是单脚本 / 插件包。浏览器（动态渲染）下载器的用法见
[下载器指南](../docs/guides/downloader-guide.md)。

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
| **ofweek_standalone** | 工程化单机爬虫：通知/DB/自适应抓取 | `python run.py`；其余爬虫 `crawlo run <爬虫名>` | MySQL（`MySQLPipeline`，先用 `schema.sql` 建表）；钉钉通知读环境变量 `DINGTALK_WEBHOOK` |
| **ofweek_distributed** | 分布式爬虫：Redis Streams + Worker 集群 | `python run.py`（多终端启动多 Worker） | Redis、MySQL（表结构同 `ofweek_standalone/schema.sql`）；`QUEUE_TYPE = redis_stream` |
| **mcp_quickstart** | MCP 客户端调用 `crawlo-mcp` 抓取 | `python client_example.py` | `pip install "crawlo[mcp]"` |
| **plugin_hello_world** | 插件机制：自定义中间件/管道/扩展 + 短名称启用 | 见其 README | 无 |

> **数据库账号**：`ofweek_standalone` / `ofweek_distributed` 的 MySQL 密码从环境变量 `MYSQL_PASSWORD` 读取
> （`ofweek_distributed` 的 Redis 密码读 `REDIS_PASSWORD`），示例代码中不写密码。
> MySQL 8 默认的 `caching_sha2_password` 在未启用 TLS 时会让 asyncmy 报
> `(2061) Public key retrieval is not allowed`，`MySQLPipeline` 目前没有传 `ssl` 等连接参数的配置项，
> 请建用户时使用 `IDENTIFIED WITH mysql_native_password`，见 `ofweek_standalone/schema.sql` 头注释。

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
| simple_quickstart / ofweek_standalone / ofweek_distributed | `OFWEEK_BASE_URL`（如 `http://127.0.0.1:9100`，可用 `simple_quickstart/demo_server.py` 起 mock 站）、`OFWEEK_MAX_PAGES`（列表页数） |
| real_world_catalog | `CATALOG_BASE_URL`、`CATALOG_MAX_PAGES`、`CATALOG_OUTPUT_PATH` |
| mcp_quickstart | `MCP_EXAMPLE_URL` |

## 冒烟测试（CI）

每个示例在 [tests/examples_smoke/test_examples_smoke.py](../tests/examples_smoke/test_examples_smoke.py)
中有一条冒烟用例：子进程以 `-W error::DeprecationWarning` 运行示例入口，目标站点指向本地
mock 站，断言正常退出、没有弃用告警并产出数据。
**新增示例时需在该文件的 `SMOKE_CASES` 中登记一条用例**，否则测试失败。

```bash
python -m pytest tests/examples_smoke -q
```
