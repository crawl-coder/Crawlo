# 安装指南

本指南介绍如何安装 Crawlo 框架及其依赖。

## 系统要求

- **Python**: 3.10+（推荐 3.11+）
- **操作系统**: Windows / macOS / Linux
- **内存**: 至少 512MB（推荐 2GB+）
- **磁盘空间**: 50MB+

---

## 快速安装

### 方式1: 安装 1.8 预发布（推荐，本文档描述的版本）

1.8 预发布不发布到 PyPI，从 Git tag 安装：

```bash
pip install "crawlo @ git+https://github.com/crawl-coder/Crawlo.git@v1.8.0rc1"
```

> **稳定版**：`pip install crawlo` 安装的是 PyPI 上的稳定版（目前为 1.7.x），行为与本文档描述的 1.8 有差异
> （见[迁移指南](../migration/1.7-to-1.8.md)）。1.8.0 正式版发布到 PyPI 后改回 `pip install crawlo`。

### 方式2: 安装最新开发版本

```bash
pip install "crawlo @ git+https://github.com/crawl-coder/Crawlo.git@develop"
```

### 方式3: 从源码安装

```bash
# 克隆仓库
git clone https://github.com/crawl-coder/Crawlo.git
cd Crawlo

# 安装
pip install -e .
```

---

## 可选依赖

### 浏览器渲染支持

如果你需要抓取动态网页（JavaScript渲染），需要安装渲染依赖：

```bash
pip install "crawlo[render] @ git+https://github.com/crawl-coder/Crawlo.git@v1.8.0rc1"

# 安装 Playwright 浏览器
playwright install
```

> **说明**：`render` 包含 Playwright、Camoufox 与 DrissionPage；CloakBrowser 在 `stealth` extra 中
> （`"crawlo[stealth] @ git+...@v1.8.0rc1"`）。稳定版写法为 `pip install "crawlo[render]"`。

### MCP Server 支持

如果你需要使用 AI 集成（MCP Server）：

```bash
pip install "crawlo[mcp] @ git+https://github.com/crawl-coder/Crawlo.git@v1.8.0rc1"
```

> **版本兼容**：MCP Server 依赖 `mcp>=1.0,<2.0`（mcp 2.x 移除了 `mcp.server.fastmcp`，安装最新版会导致启动即崩溃）。Crawlo 已锁定该范围，无需手动干预。
>
> **max-stealth 模式预下载**：首次使用 Camoufox 浏览器（max-stealth 模式）时需下载约 300MB 二进制。在 Claude/Cursor 中首次触发下载时，进度条会打到 stdout，可能干扰 stdio 协议的 JSON-RPC 消息流。建议提前手动预下载：
>
> ```bash
> pip install "camoufox>=0.4,<0.5"   # 与 crawlo[render] 锁定的版本范围一致
> python -m camoufox fetch
> ```
>
> Crawlo 也已内置防护：下载日志会被临时重定向到 `~/.crawlo/camoufox_download.log`，避免污染协议通道。

### 全部依赖

```bash
pip install "crawlo[all] @ git+https://github.com/crawl-coder/Crawlo.git@v1.8.0rc1"
```

> **注意**：基础安装只包含 Redis 客户端（`redis`）。MySQL（asyncmy）、MongoDB（motor / pymongo）等数据库驱动
> 在 `database` extra 中：`"crawlo[database] @ git+...@v1.8.0rc1"`；也可只装单个驱动，如 `pip install asyncmy`。

---

## 验证安装

安装完成后，验证是否成功：

```bash
# 检查版本
crawlo --version

# 创建测试项目
crawlo startproject test_project
cd test_project

# 生成测试爬虫
crawlo genspider test example.com

# 运行爬虫
crawlo run test
```

如果看到爬虫成功运行并输出日志，说明安装成功！

---

## 常见问题

### 问题1: pip 安装失败

**原因**: Python 版本不兼容或 pip 版本过低

**解决方案**:

```bash
# 升级 pip
pip install --upgrade pip

# 检查 Python 版本
python --version

# 重新安装（1.8 预发布）
pip install "crawlo @ git+https://github.com/crawl-coder/Crawlo.git@v1.8.0rc1"
```

### 问题2: Playwright 安装失败

**原因**: 网络问题或缺少系统依赖

**解决方案**:

```bash
# 使用国内镜像
pip install playwright -i https://pypi.tuna.tsinghua.edu.cn/simple

# 安装浏览器（可能需要科学上网）
playwright install
```

### 问题3: Windows 上的编码问题

**原因**: Windows 控制台编码设置

**解决方案**:

```bash
# 设置 UTF-8 编码
chcp 65001

# 或在 Python 脚本开头添加
import sys
import io
sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding='utf-8')
```

---

## 下一步

- 🚀 [5分钟快速上手](../getting-started/5min-quickstart.md) - 创建你的第一个爬虫
- 📖 [三种部署模式详解](../guides/configuration/run-modes.md) - 了解三种部署模式
- ❓ [安装问题 FAQ](../faq/installation.md) - 解决安装问题

---

**遇到问题？**查看 [FAQ](../faq/) 或提交 [GitHub Issue](https://github.com/crawl-coder/Crawlo/issues)
