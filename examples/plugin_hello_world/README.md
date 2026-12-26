# Crawlo 插件示例：plugin_hello_world

展示 Crawlo 的插件机制（P1-B1）：一个第三方包无需修改框架源码，
即可注册自定义 **中间件 + 管道 + 扩展**，并通过配置短名称直接启用。

## 目录结构

```text
plugin_hello_world/
├── README.md
├── __init__.py         # 包入口（re-export register_plugins）
├── hello_plugin/
│   ├── __init__.py      # register_plugins()：内部调用 register_* 三个注册函数
│   ├── middleware.py    # 自定义中间件（日志 + 请求计数）
│   ├── pipeline.py      # 自定义管道（item 统计）
│   └── extension.py     # 自定义扩展（spider 生命周期钩子）
└── settings.py          # 用短名称启用插件的配置（开头先调用 register_plugins()）
```

## 两种启用方式

### 方式一：注册表 API + 短名称

**注册不会自动发生**：import 插件包不会注册任何组件，必须在爬虫加载组件之前**显式调用**
`register_plugins()`，否则短名称解析失败（`Could not load object from path 'hello_mw'`）。
最简单的做法是写在项目 `settings.py` 的开头（本目录的 `settings.py` 就是这样做的）：

```python
# 你的项目 settings.py
from plugin_hello_world import register_plugins

register_plugins()  # 幂等，可重复调用

# 然后配置里直接用短名称：
MIDDLEWARES = {"hello_mw": 100}
PIPELINES = {"hello_pipe": 300}
EXTENSIONS = ["hello_ext"]
```

### 方式二：字符串路径（无需注册，与内置组件一致）

```python
# MIDDLEWARES = {"plugin_hello_world.hello_plugin.middleware.HelloMiddleware": 100}
# PIPELINES   = {"plugin_hello_world.hello_plugin.pipeline.HelloPipeline": 300}
# EXTENSIONS  = ["plugin_hello_world.hello_plugin.extension.HelloExtension"]
```

## 运行方式

把 `examples/` 加入 PYTHONPATH，在你的项目（含 `crawlo.cfg`）的 `settings.py` 中按上面任一方式启用插件，
例如直接复用本示例的配置：

```python
# 你的项目 settings.py
from plugin_hello_world.settings import *  # noqa: F401,F403  （已包含 register_plugins() 调用）
```

然后在项目目录中运行：

```bash
PYTHONPATH=/path/to/Crawlo/examples \
python -m crawlo.cli run <你的爬虫>
```

日志中出现 `[hello_ext] spider opened: <爬虫名>` 与 `[hello_pipe] item #1` 即说明插件已生效。

注意：`examples/plugin_hello_world/` 目录本身是插件包，包名是
`plugin_hello_world`，所以 PYTHONPATH 指向 `examples/`（包的父目录）。

插件类只需满足框架的最小契约：

| 组件 | 必须实现 |
|---|---|
| 中间件 | `create_instance(crawler)` + `process_request/process_response/process_exception` |
| 管道 | `from_crawler(crawler)` + `process_item(item, spider)` |
| 扩展 | `create_instance(crawler)`（可选 `spider_opened/spider_closed/item_successful/...` 事件钩子：按方法名订阅，**必须是 `async def`**（同步方法的扩展不会被加载），只声明用到的参数，如 `async def spider_closed(self, reason)`；爬虫从 `self.crawler.spider` 取） |

## 解析优先级

`load_object` 解析顺序：完整路径 import → 类型前缀（`middleware:hello_mw`）→ 注册表短名称。
同名冲突时完整路径优先。
