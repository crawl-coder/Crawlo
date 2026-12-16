# 安装问题

## 安装 Crawlo 的最低要求是什么？

- **Python**: 3.10+
- **操作系统**: Windows/Linux/macOS
- **内存**: 最少 512MB
- **磁盘**: 最少 100MB

## 如何安装 Crawlo？

### 基础安装

```bash
# 1.8 预发布（文档描述的版本）：从 Git tag 安装
pip install "crawlo @ git+https://github.com/crawl-coder/Crawlo.git@v1.8.0rc1"

# 稳定版（PyPI，目前为 1.7.x）
pip install crawlo
```

包含核心功能：异步请求、CSS/XPath 选择器、数据管道等。1.8 预发布不在 PyPI 上，1.8.0 正式版发布后改回 `pip install crawlo`。

### 完整安装（推荐）

```bash
pip install "crawlo[render] @ git+https://github.com/crawl-coder/Crawlo.git@v1.8.0rc1" # 浏览器渲染
playwright install # 安装浏览器内核

# 或者安装全部依赖
pip install "crawlo[all] @ git+https://github.com/crawl-coder/Crawlo.git@v1.8.0rc1"
```

包含：浏览器渲染、AI 集成等高级功能。

### 开发安装

```bash
git clone https://github.com/crawl-coder/Crawlo.git
cd Crawlo
pip install -e .
```

## 安装失败怎么办？

### 问题 1: pip 版本过旧

**错误信息**：
```
ERROR: Could not find a version that satisfies the requirement crawlo
```

**解决方案**：
```bash
pip install --upgrade pip
pip install crawlo
```

> 注意：PyPI 上只有稳定版（1.7.x）。1.8 预发布要从 Git tag 安装，见上文"基础安装"。

### 问题 2: Python 版本不兼容

**错误信息**：
```
ERROR: Package 'crawlo' requires a different Python: 3.9.x not in '>=3.10'
```

**解决方案**：
升级到 Python 3.10+：
```bash
# 使用 conda
conda create -n crawlo python=3.10
conda activate crawlo
pip install "crawlo @ git+https://github.com/crawl-coder/Crawlo.git@v1.8.0rc1"
```

### 问题 3: 权限不足

**错误信息**：
```
ERROR: Could not install packages due to an EnvironmentError: [Errno 13] Permission denied
```

**解决方案**：
```bash
# 方式1: 使用 --user
pip install --user "crawlo @ git+https://github.com/crawl-coder/Crawlo.git@v1.8.0rc1"

# 方式2: 使用虚拟环境（推荐）
python -m venv venv
source venv/bin/activate # Linux/Mac
venv\Scripts\activate # Windows
pip install "crawlo @ git+https://github.com/crawl-coder/Crawlo.git@v1.8.0rc1"
```

## Playwright 安装失败怎么办？

### 问题 1: 下载浏览器内核失败

**错误信息**：
```
ERROR: Failed to download browsers
```

**解决方案**：
```bash
# 使用国内镜像
export PLAYWRIGHT_DOWNLOAD_HOST=https://npmmirror.com/mirrors/playwright/
playwright install
```

### 问题 2: Windows 缺少依赖

**错误信息**：
```
ERROR: Missing dependencies
```

**解决方案**：
```bash
# 安装 Windows 依赖
playwright install --with-deps
```

### 问题 3: Linux 缺少系统库

**错误信息**：
```
ERROR: libnss3.so: cannot open shared object file
```

**解决方案**：
```bash
# Ubuntu/Debian
sudo apt-get install -y libnss3 libatk1.0-0 libatk-bridge2.0-0 libcups2 libdrm2

# CentOS/RHEL
sudo yum install -y nss atk at-spi2-libs cups-libs libdrm
```

## 如何验证安装是否成功？

运行以下命令：

```bash
# 检查版本
crawlo --version

# 创建测试项目
crawlo startproject test_project
cd test_project
crawlo genspider test example.com

# 运行测试
crawlo run test
```

如果能看到爬虫运行日志，说明安装成功！

## Crawlo 可以和其他爬虫框架共存吗？

可以！Crawlo 使用独立的命名空间，不会与 Scrapy 等框架冲突。

```bash
pip install crawlo scrapy # 可以同时安装
```

## 如何升级 Crawlo？

```bash
# 升级到 PyPI 最新稳定版
pip install --upgrade crawlo

# 升级到指定版本（PyPI 稳定版）
pip install crawlo==1.7.5

# 升级到指定的预发布 tag
pip install --upgrade "crawlo @ git+https://github.com/crawl-coder/Crawlo.git@v1.8.0rc1"
```

## 如何卸载 Crawlo？

```bash
pip uninstall crawlo
```

## 安装后无法导入模块？

**错误信息**：
```
ModuleNotFoundError: No module named 'crawlo'
```

**可能原因**：
1. 安装到了错误的 Python 环境
2. 虚拟环境未激活

**解决方案**：
```bash
# 检查 Python 路径
which python # Linux/Mac
where python # Windows

# 检查 crawlo 安装位置
pip show crawlo

# 重新安装
pip install --force-reinstall "crawlo @ git+https://github.com/crawl-coder/Crawlo.git@v1.8.0rc1"
```

## 需要安装可选依赖吗？

可选依赖根据需求安装：

| 依赖 | 功能 | 安装命令 |
|------|------|---------|
| **render**| 浏览器渲染（Playwright / Camoufox / DrissionPage） | `pip install "crawlo[render] @ git+https://github.com/crawl-coder/Crawlo.git@v1.8.0rc1"` |
| **stealth**| CloakBrowser 隐身浏览器 | `pip install "crawlo[stealth] @ git+https://github.com/crawl-coder/Crawlo.git@v1.8.0rc1"` |
| **mcp**| AI 集成 | `pip install "crawlo[mcp] @ git+https://github.com/crawl-coder/Crawlo.git@v1.8.0rc1"` |
| **database**| MySQL / MongoDB / PostgreSQL / SQLite / ClickHouse / Elasticsearch / HBase 驱动 | `pip install "crawlo[database] @ git+https://github.com/crawl-coder/Crawlo.git@v1.8.0rc1"` |
| **sqlite** / **postgresql** / **clickhouse** / **elasticsearch** / **hbase** | 单个数据库驱动 | 如 `pip install "crawlo[sqlite] @ git+https://github.com/crawl-coder/Crawlo.git@v1.8.0rc1"` |
| **monitoring**| Prometheus 指标、内存监控（psutil） | `pip install "crawlo[monitoring] @ git+https://github.com/crawl-coder/Crawlo.git@v1.8.0rc1"` |
| **cli** / **dates** / **bloom** | `crawlo check --watch` 文件监听 / 日期解析 / Bloom 去重管道 | 如 `pip install "crawlo[cli] @ git+https://github.com/crawl-coder/Crawlo.git@v1.8.0rc1"` |
| **all**| 全部依赖 | `pip install "crawlo[all] @ git+https://github.com/crawl-coder/Crawlo.git@v1.8.0rc1"` |

稳定版（PyPI）写法为 `pip install "crawlo[render]"` 等。

> **说明**：基础安装只包含 Redis 客户端（`redis`）；MySQL（asyncmy）、MongoDB（motor / pymongo）等数据库驱动需安装 `database` extra 或单独安装对应驱动。
>
> **MCP 场景（max-stealth 模式）**：首次使用 Camoufox 浏览器时，需要下载约 300MB 的浏览器二进制。在 MCP（Claude Desktop / Cursor）中触发下载时，进度条会直接打到 stdout，可能干扰 stdio 协议的 JSON-RPC 消息流。**建议提前手动预下载**：
>
> ```bash
> pip install "camoufox>=0.4,<0.5"   # 与 crawlo[render] 锁定的版本范围一致
> python -m camoufox fetch
> ```
>
> 即使未预下载，Crawlo 也已内置防护：会临时把下载日志重定向到 `~/.crawlo/camoufox_download.log`，避免污染协议通道。

## 在 Docker 中使用 Crawlo？

创建 `Dockerfile`：

```dockerfile
FROM python:3.11-slim

# slim 镜像没有 git，从 Git tag 安装前先装 git
RUN apt-get update && apt-get install -y --no-install-recommends git && rm -rf /var/lib/apt/lists/*
RUN pip install "crawlo @ git+https://github.com/crawl-coder/Crawlo.git@v1.8.0rc1"

WORKDIR /app
COPY . /app

CMD ["crawlo", "run", "my_spider"]
```

构建和运行：
```bash
docker build -t crawlo-spider .
docker run crawlo-spider
```

---

**还有其他安装问题？**查看 [一般问题](general.md) 或提交 [GitHub Issue](https://github.com/crawl-coder/Crawlo/issues)。
