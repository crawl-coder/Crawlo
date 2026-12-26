"""plugin_hello_world：Crawlo 插件示例包。

用法（把 examples/ 加入 PYTHONPATH 后）：

    from plugin_hello_world import register_plugins
    register_plugins()   # 必须显式调用：import 本包不会自动注册
"""

from plugin_hello_world.hello_plugin import (
    HelloExtension,
    HelloMiddleware,
    HelloPipeline,
    register_plugins,
)

__all__ = [
    "HelloExtension",
    "HelloMiddleware",
    "HelloPipeline",
    "register_plugins",
]
