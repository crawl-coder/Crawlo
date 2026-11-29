# 下载器 (crawlo/downloader/) 审计

> 审计人：slice 04。全部 22 个文件已逐行通读。标注 **[已验证]** = 读通代码路径或运行了脚本；**[疑似]** = 推断、未复现（playwright / DrissionPage / cloakbrowser / camoufox 在 .venv 中均未安装，浏览器类问题都无法运行）。
> 复现脚本：本地验证脚本（未入库）、本地验证脚本（未入库）（用 `.venv/bin/python -I` 运行）。

## 包职责与现状概览

职责：把 `Request` 变成 `Response`。`DownloaderBase.fetch()` 走 `MiddlewareManager.download()`，中间件链最后通过 `crawler.engine.downloader.download` 回调到具体下载器（`middleware_manager.py:83-103`）。

| 组 | 文件 | LOC |
|---|---|---|
| 基类/注册 | `__init__.py` | 318 |
| 协议下载器 | `aiohttp_downloader.py` 526、`httpx_downloader.py` 425、`cffi_downloader.py` 361 | 1312 |
| 路由 | `hybrid_downloader.py` | 262 |
| Playwright 组 | `playwright_downloader.py` 345、`playwright_pool.py` 97、`playwright_context.py` 140、`playwright_actions.py` 222、`wait_strategies.py` 289、`stealth.py` 55 | 1148 |
| 其他浏览器 | `cloakbrowser_downloader.py` 1025、`drissionpage_downloader.py` 656、`camoufox_downloader.py` 233 | 1914 |
| 反检测 JS | `stealth_scripts/`（`__init__` 58、navigator 160、chrome_runtime 116、webgl 123、canvas 170、drissionpage 249） | 876 |
| 其他 | `constants.py` 142、`interfaces.py` 101 | 243 |
| **合计** | | **6073** |

现状要点：
- 默认链路：`DOWNLOADER = HybridDownloader`（`default_settings.py:36`）→ 协议下载器 `aiohttp`（`:230`）→ 动态下载器默认 **`cloakbrowser`**（`:231`），而代码里的回退默认值是 `"playwright"`（`hybrid_downloader.py:63`）。
- 三个协议下载器和四个浏览器下载器之间**没有共享中间层**，全部直接继承 `DownloaderBase`。代理解析、超时、请求体编码、响应构造、体积上限、统计、关闭都各写一遍，而且写得不一样（见"跨文件问题"）。
- 只有 Playwright 拆成了 mixin（`P2-6`）；CloakBrowser 把这些 mixin 复制粘贴了一遍（约 400 行），只改了 meta 前缀，又加了 `time.sleep`。
- `import crawlo.downloader` 会立刻导入 aiohttp/httpx/curl_cffi，并尝试导入全部 8 个下载器模块（`__init__.py:242-249`）[已验证：导入后 `sys.modules` 里有 `aiohttp, httpx, curl_cffi`]。

## 逐文件审计

### crawlo/downloader/__init__.py (318 行)
- 职责：`DownloaderBase` ABC、`ActivateRequestManager`、下载器加载、`DOWNLOADER_MAP`、注册 API。
- 结论：**重写**（保留全部公开名，内部改成懒加载，并把共享逻辑放进新的 `_http_base.py` / `_browser_base.py`）。
- 逐个类/函数/方法：

| 符号 | 行 | 是否公开API | 问题 | 更好的方案 |
|---|---|---|---|---|
| `_ActivatedRequest` | 29-47 | 否 | 无问题（类式 CM 规避 3.12 bug，合理） | 保留 |
| `ActivateRequestManager` | 50-99 | 是 (frozen) | 无问题；`_active` 为 `Set[Any]`，请求对象需可哈希（Request 默认按 id 哈希，OK） | 保留 |
| `.add/.remove/.__call__/.__len__/.get_stats/.reset_stats` | 59-99 | 是 | 无问题 | 保留 |
| `DownloaderBase.__init__` | 105-111 | 是 | 无问题 | 保留 |
| `DownloaderBase.create_instance` | 113-116 | 是 | 无问题 | 保留 |
| `DownloaderBase.open` | 118-147 | 是 | (1) **每个下载器实例都建一个 `MiddlewareManager`**；Hybrid 的子下载器也会建，导致重复实例化中间件和重复订阅事件（bug B1）。(2) 依赖 `middleware_manager`，属于分层倒置（pyproject 的 ignore_imports 有 `crawlo.downloader -> crawlo.middleware.middleware_manager`）。(3) 第 125-131 行为了"子下载器不打日志"去解析主下载器类，脆弱 | 中间件链交给 engine 持有；下载器只负责 `download()`。1.8 过渡做法：`open(self, *, middleware=None)`，Hybrid 给子下载器传 `middleware=False`；engine 通过 `crawler` 注入单例 MM，`fetch()` 保留并委托给它 |
| `DownloaderBase._get_main_downloader_cls` | 149-164 | 否 | 只用于日志去重 | 删除；改由 Hybrid 给子下载器传 `_is_sub=True` |
| `DownloaderBase.fetch` | 166-179 | 是 | 无问题（每请求一次 debug f-string 格式化，开销小） | 保留，逻辑交给 engine 持有的 MM |
| `DownloaderBase.download` | 181-184 | 是 (abstract) | 返回类型写的是 `Response`，但实际所有实现都会返回 `None` | 类型改成 `Optional[Response]`，并在文档里说明 None 的语义 |
| `DownloaderBase.close` | 186-190 | 是 | 7 个子类里**没有一个调用 `super().close()`**（Hybrid 除外），所以 `_closed` 一直是 False，`health_check()` 关闭后仍报 healthy [已验证] | 改成模板方法：基类 `close()` 设置 `_closed` 后调用 `_close_resources()` |
| `DownloaderBase.idle` | 192-194 | 是 | aiohttp/httpx 覆盖了它，只看自己的信号量，丢掉了"请求还在中间件阶段"的计数（见跨文件 X6） | 子类不得覆盖 |
| `__len__/get_stats/reset_stats/health_check` | 196-223 | 是 | 无问题；`get_stats` 不会合并 Hybrid 子下载器的数据 | Hybrid 覆盖 `get_stats` 合并子下载器 |
| `_import_downloader` | 231-240 | 否 | (1) 导入时急切加载；(2) 改写 `cls.__module__='crawlo.downloader'` 会让 `inspect.getsource(AioHttpDownloader)` 抛 `could not find class definition` [已验证]，同时误导 traceback/pickle 工具；(3) 只捕获 `ImportError`，第三方库在导入期抛别的异常会让整个包导入失败 | PEP 562 `__getattr__` 懒加载；不再改 `__module__` |
| 8 个模块级类名 | 242-249 | 是（4 个 frozen + 4 个 optional） | 急切导入 | `__getattr__` 懒解析，导入路径不变 |
| `__all__` 动态拼接 | 252-270, 318 | — | 依赖导入结果 | 静态列表 + `__dir__` |
| `DOWNLOADER_MAP` | 273-284 | 是 (frozen) | (1) 急切；(2) camoufox/cloakbrowser 在库**未安装**时也会出现在 map 里，因为这两个模块是在函数内部才导入第三方库 [已验证：map 包含 camoufox、cloakbrowser]，"仅包含可用的"这个注释不成立；(3) 与 `hybrid_downloader.py:111-119` 的第二张表重复且不一致（Hybrid 那张没有 `cffi`、`hybrid`） | 一张 `_LazyDownloaderMap(dict)`：值存 `"module:Class"` 字符串，`__getitem__` 时解析；dict 接口保持不变 |
| `get_downloader_class` | 287-291 | 是 | 无问题 | 已知但依赖缺失时抛 `ImportError` 并附安装提示（engine 已捕获 ImportError） |
| `register_downloader/unregister_downloader` | 294-315 | 是 | 无问题；但 Hybrid 不认注册名（见 hybrid） | Hybrid 改为通过 `get_downloader_class` 解析 |

- 调用方：`crawlo/__init__.py:36`（懒加载 DownloaderBase）、`core/engine.py:33,209,217`、`commands/shell_core.py:385`、`extensions/log_interval.py:408`（p99）、`core/engine_dispatch.py:172`（idle）；tests：`unit/test_downloader_registry.py`、`unit/test_default_downloader.py`、`arch/test_import_path_compat.py:99-100`、`integration/test_downloader_fixes.py:61,167`（对 `DownloaderBase.open` 做 `inspect.getsource` 断言源码文本，重构时会碰到）。

### crawlo/downloader/aiohttp_downloader.py (526 行)
- 职责：默认协议下载器。
- 结论：**重写**（迁到 `HttpDownloaderBase` 上，预计约 150 行）。
- 逐个类/函数/方法：

| 符号 | 行 | 是否公开API | 问题 | 更好的方案 |
|---|---|---|---|---|
| `encode_basic_auth` 兼容垫片 | 23-37 | 否（tests 有导入：`test_auth_verify_flags.py:17`） | 无问题 | 移到 `_http_base` 并在此处再导出 |
| `_supports_happy_eyeballs` | 51-60 | 否 | 无问题 | 保留 |
| `_connector_kwargs` | 63-86 | 否（tests 有导入） | 无问题；顶层模块中间（87 行）有一处 `import`（E402） | 保留 |
| `AioHttpDownloader.__init__` | 101-121 | 是 | `_concurrency=12` 与全局 `CONCURRENCY=8` 不一致；`_timeout_secs=30` 的注释与默认 15 不符 | 删掉信号量字段 |
| `.open` | 123-184 | 是 | (1) 自建 `Semaphore(CONCURRENCY)`，回退值 12（第 145 行），属于第 4 层并发限制；(2) `sock_read=50%` 意味着超时 15 s 时单次读取 7.5 s 就会超时，大响应体容易误判 | 配置集中到 `_HttpConfig` 数据类；去掉信号量 |
| `.download` | 186-287 | 是 | (1) 重试分支和普通分支是同一段 `ensure_future+wait_for+cancel` 写了两遍（220-267）；(2) 每次重试都**新建 TCPConnector + ClientSession**（`_download_with_timeout` 314-326），没有连接复用，每次重新 TLS 握手，而 aiohttp 本来就支持按请求传 `timeout=`；(3) 每个请求都多 `ensure_future` 一次 task（再加一次任务跳转）；(4) 忽略 `request.timeout` / `meta['download_timeout']`（bug B7）；(5) session 未打开时返回 None，不抛异常 | `async with asyncio.timeout(...)`（3.11+）/ 在 3.10 上用 `wait_for(coro)`，不额外包 task；用 `session.request(..., timeout=ClientTimeout(...))` 实现按请求超时 |
| `.p99_response_ms` | 293-300 | 文档引用了（`docs/guides/prometheus-integration.md`），但不在 api-surface 里 | 只有 aiohttp 有，换成其他下载器后 stats 里就没有 p99 | 移到基类，所有下载器都提供 |
| `._download_with_timeout` | 302-330 | 否 | 临时 session 不继承 `auto_decompress`、`limit_per_host`（给的是 0） | 删除 |
| `._process_response` | 332-356 | 否 | (1) 只检查 Content-Length；chunked / 无长度的响应会被 `resp.read()` 无上限读进内存；(2) Content-Length 非法时 `int()` 抛 `ValueError` | 分块读取 + 累计上限（`resp.content.iter_chunked`），超限时抛 `DownloadError` |
| `._send_request` | 358-448 | 否 | (1) 通过 `getattr(session, method)` 分派，用 `session.request(method, …)` 即可；(2) 代理只接受 http/https，curl_cffi 支持 socks；(3) 代理认证从 URL 或 `meta['proxy_auth']` 取，而 cffi 读的是 `meta['proxy_auth_header']`，两边 meta 键不同；(4) `request.verify=False` 在这里生效 | 公共 `_resolve_proxy()` 返回 `ProxySpec(url, auth_header)` |
| `._structure_response` | 450-469 | 否 | `dict(resp.headers)` 把多值头压成第一个值，**多个 `Set-Cookie` 只剩一个** [已验证：`{'Set-Cookie': 'a=1'}`] | 基类统一构造，保留多值头（需与 http 切片协商 Response.headers 的表示方式） |
| `._handle_download_error` | 471-488 | 否 | **死代码**：grep 不到任何调用方（只有 aiohttp/cffi 内部定义处） | 删除 |
| `.close` | 490-517 | 是 | (1) 不调用 `super().close()`，`_closed` 一直为 False [已验证]；(2) 把 `self.logger=None`、`self.crawler=None`，之后再调用 `idle()` / `download()` 会抛 AttributeError [已验证：`'NoneType' object has no attribute 'debug'`]；(3) `asyncio.sleep(0.25)` 是旧 aiohttp 的 SSL 关闭技巧；(4) `_tcp_connector`、`_log_interval_ext` 这两个属性从来没被赋值过 | 模板方法；不要把 logger 置 None |
| `.idle` | 519-526 | 是 | 覆盖基类，只看信号量计数（X6） | 删除 |

- 调用方：`__init__.py`、hybrid（默认协议下载器）、`core/engine.py:217`（兜底）、`commands/shell_core.py:385`；tests：`test_default_downloader.py`、`test_auth_verify_flags.py`、`test_175_small_fixes.py`。

### crawlo/downloader/httpx_downloader.py (425 行)
- 职责：httpx 下载器（HTTP/2）。
- 结论：**重写**（迁到 `HttpDownloaderBase`）。
- 逐个类/函数/方法：

| 符号 | 行 | 是否公开API | 问题 | 更好的方案 |
|---|---|---|---|---|
| `HttpXDownloader.__init__` | 28-44 | 是 | 回退并发数 12 | 去掉信号量 |
| `.open` | 46-108 | 是 | (1) 没有"已打开"保护（aiohttp/cffi 有）；(2) Timeout 没有 total，只有 connect/read/write/pool，与 aiohttp 的比例（connect 33% / read 50%）也不同；(3) `follow_redirects=True` 写死在 client 上（按请求覆盖可以生效） | `_HttpConfig` |
| `.download` | 110-392 | 是 | (1) **`request.verify=False` 会让每个请求都抛 `TypeError`**：`AsyncClient.request()` 不接受 `verify` 参数 [已验证：httpx 0.29 抛 `unexpected keyword argument 'verify'`]（bug B2）；(2) 代理请求**每次新建 AsyncClient**（已知）；(3) 直连重试也**每次新建 client**（246-272），这一点是新发现；(4) 临时 client 不共享主 client 的 cookie jar，代理请求和重试会丢登录态（aiohttp 是共享的）；(5) **把 `asyncio.CancelledError` 转成 `DownloadError`**（323-331），吞掉了任务取消，关停时被取消的请求会被 RetryMiddleware 当作网络错误重试（bug B3）；`_cancel_logged` 在整个实例生命周期只记一次；(6) 第 131-133 行 `time.time()` 结果被丢弃，是死代码；(7) `except HTTPStatusError` 是死分支：代码从不调用 `raise_for_status()`；(8) 体积上限只看 Content-Length；(9) 先拿信号量再检查 `_client`；(10) 构造 proxy client 失败时 `return None`，注释却写"快速失败" | 按代理 URL 缓存 client（LRU，上限 N 个），关闭时统一 aclose；`verify` 按 client 维度区分（`verify=False` 走第二个 client）；不捕获 CancelledError |
| `.structure_response` | 394-403 | 否（没有下划线，但不在 api-surface） | `dict(httpx.Headers)` 会把多个 `Set-Cookie` 用 `", "` 拼起来 [已验证：`'a=1, b=2'`]，与 aiohttp 的行为相反，而且带 `Expires=Wed, …` 的 cookie 会被解析错 | 基类统一 |
| `.close` | 405-416 | 是 | 不调用 `super().close()`；进行中的临时 client 由各自请求的 finally 关闭（可以接受） | 模板方法 |
| `.idle` | 418-425 | 是 | 同 aiohttp | 删除 |

- 调用方：`__init__.py`、hybrid（`HYBRID_DEFAULT_PROTOCOL_DOWNLOADER="httpx"`）；tests：`test_175_small_fixes.py` 等。

### crawlo/downloader/cffi_downloader.py (361 行)
- 职责：curl_cffi 下载器（浏览器 TLS 指纹）。
- 结论：**重写**（迁到 `HttpDownloaderBase`）。
- 逐个类/函数/方法：

| 符号 | 行 | 是否公开API | 问题 | 更好的方案 |
|---|---|---|---|---|
| `CurlCffiDownloader.__init__` | 26-31 | 是 | **没有信号量**，与 aiohttp/httpx 不一致（这一点反而是对的方向） | — |
| `.open` | 33-81 | 是 | 无大问题；`browser_type_str` 直到 open 时才定义，open 之前调用 `_download_with_timeout` 会报 AttributeError | `_HttpConfig` |
| `._get_default_browser_map` | 83-91 | 否 | 与 `CURL_BROWSER_VERSION_MAP`（`default_settings.py:218`）重复 | 只保留 settings 里那份 |
| `.download` | 93-185 | 是 | (1) 与 aiohttp 一样，`wait_for` 包装写了两遍；(2) 重试**新建 AsyncSession**（210-216），新 curl 句柄不带 cookie；(3) 绝对超时：重试时用 NORMAL，代理时用 EXTENDED；aiohttp 是"重试→EXTENDED"，httpx 是"代理→EXTENDED"，三套规则各不相同；(4) `strict_timeout=min(10.1, 0.67*t)` 是个魔数 | 按请求传 `timeout=`（curl_cffi 支持） |
| `._download_with_timeout` | 187-219 | 否 | 同上 | 删除 |
| `._execute_download` | 221-258 | 否 | 体积检查发生在 `response.content` 已经全部进入内存之后（251-255），起不到防 OOM 的作用 | `stream=True` + 分块累计 |
| `._build_request_kwargs` | 260-306 | 否 | (1) **忽略 `request.auth` 和 `request.verify`**（bug B4，可直接读出：kwargs 里根本没有这两项）；(2) `self.default_headers` 从未定义过，271 行的 `hasattr` 分支是死代码；(3) 296 行 `kwargs["headers"]["Proxy-Authorization"] = …` 直接**改写了 `request.headers`**（`headers` 就是 request 的那个 dict 对象），重试拷贝和日志都会带上这个头；(4) 读 `meta['proxy_auth_header']`，与 aiohttp 的 `meta['proxy_auth']` 不同；(5) 不认识的代理协议只记 warning 然后照用 | 公共 `_resolve_proxy`；auth 走 `auth=`，verify 走 `verify=` |
| `._structure_response` | 308-327 | 否 | `dict(Headers)` 拼接 Set-Cookie [已验证] | 基类统一 |
| `._handle_download_error` | 329-348 | 否 | **死代码** | 删除 |
| `.close` | 350-361 | 是 | 不调用 `super().close()` | 模板方法 |

- 调用方：`__init__.py`（`curl_cffi`、`cffi` 两个别名）；tests：`unit/test_cffi_response_status.py`。

### crawlo/downloader/hybrid_downloader.py (262 行)
- 职责：按 meta / URL 正则 / 域名 / 扩展名在协议下载器和动态下载器之间路由。
- 结论：**保留，局部重写**。
- 逐个类/函数/方法：

| 符号 | 行 | 是否公开API | 问题 | 更好的方案 |
|---|---|---|---|---|
| `HybridDownloader.__init__` | 54-78 | 是 | 回退默认动态下载器是 `"playwright"`，settings 里是 `"cloakbrowser"`，两处不一致 | 以 settings 为准，代码不写回退值 |
| `.open` | 80-84 | 是 | 自己建一个 MM 后，子下载器又各建一个（B1） | 给子下载器传 `_sub=True` |
| `._initialize_default_downloaders` | 86-106 | 否 | 协议类加载失败时只在每个请求上记 error（见 B5） | 加载失败直接在 open 中抛异常 |
| `._get_downloader_class` | 108-133 | 否 | **第二张硬编码表**：不认识 `cffi` 别名，也不认识 `register_downloader` 注册的名字。`HYBRID_DEFAULT_PROTOCOL_DOWNLOADER="cffi"` 时**每个请求都返回 None** [已验证：`protocol sub=None`，`download → None`]（bug B5） | 用 `get_downloader_class(name)` |
| `.download` | 135-149 | 是 | 调用的是子下载器的 `download()`（不再经过一遍中间件，正确）；动态下载器在第一次 `download` 里**同步** `open()`：DrissionPage 的 open 会同步启动浏览器，失败时还会 `time.sleep(2/4)`，全程阻塞事件循环 | `await asyncio.to_thread(sub.open)` 或在 open 阶段预热；加 asyncio.Lock |
| `._determine_downloader_type` | 151-227 | 否 | (1) 只看 `request.meta['use_dynamic_loader']`，**不看 `Request(use_dynamic_loader=True)` 这个构造参数**：构造函数只设置属性、不写 meta（`request.py:179`）[已验证：attr=True、meta=None]，所以这个公开构造参数在路由里**完全没用**（bug B6）；`set_dynamic_loader()` 会写 meta，所以那条路径能工作；(2) 每个分支都重复 `if self.verbose_logging` 的写法；(3) 每个请求都 `urlparse` 一次，中间件里又 `urlparse` 一次 | 判断 `request.use_dynamic_loader or meta.get(...)`；把规则抽成 `RouteRules` 对象，让中间件与 Hybrid 共用 |
| `._get_or_create_downloader` | 229-252 | 否 | 同步执行、没有 await，所以不会并发重复创建（OK）；但 open 失败抛出的异常会冒到请求上，并且之后每个请求都会重试创建 | 记录失败状态 |
| `.close` | 254-263 | 是 | 无问题 | 保留 |

- 与 DynamicRenderMiddleware 的交互（`middleware/dynamic_render_middleware.py`）[已验证，阅读代码]：
  - 优先级：用户 meta > `DYNAMIC_RENDER_URL_PATTERNS/STATIC_PATTERNS` > `DYNAMIC_RENDER_DOMAINS/STATIC_DOMAINS` > 中间件缓存 > `DYNAMIC_RENDER_DEFAULT_DYNAMIC` →（未打标时）`HYBRID_DYNAMIC/PROTOCOL_URL_PATTERNS` > `HYBRID_*_DOMAINS` > 静态扩展名 > 协议。
  - **两套平行配置**（`DYNAMIC_RENDER_*` 与 `HYBRID_*`）表达的是同一件事，中间件那套的优先级更高。
  - 中间件的**缓存按域名记录"URL 正则命中"的结果**（`dynamic_render_middleware.py:180,200-201`）：某个域名下有一个 URL 命中 `/spa/` 之后，该域名下所有不匹配的 URL 也会被打上 dynamic 标（只要没有命中 static 规则）。这是把 URL 规则放大成了域名规则（bug B8，属于中间件切片，在此记录交互影响）。
- 调用方：默认 `DOWNLOADER`；tests：`integration/test_hybrid_downloader_optimization.py`（第 65 行对模块做 `inspect.getsource`）。

### crawlo/downloader/playwright_downloader.py (345 行)
- 职责：Playwright 动态下载器，组合了 5 个 mixin。
- 结论：**重写**（迁到 `BrowserDownloaderBase` + 组合的 `PagePool`/`ContextManager`）。
- 逐个类/函数/方法：

| 符号 | 行 | 是否公开API | 问题 | 更好的方案 |
|---|---|---|---|---|
| `PlaywrightDownloader.__init__` | 63-108 | 是 (optional) | `scroll_count`（101 行）读出后**从未使用**；`load_timeout` 默认 10 s，Camoufox/Cloak 的默认是 60 s | 用 `BrowserConfig` 数据类统一读取 |
| `.open` | 110-112 | 是 | 无问题（懒初始化） | — |
| `.download` | 114-223 | 是 | (1) **只发 GET**：`request.method/body/auth/verify/allow_redirects` 全部被忽略（四个浏览器下载器都是这样）；(2) 每次下载都在**复用的页面**上 `add_init_script(stealth)`，init 脚本会越积越多；脚本顶层的 `const originalQuery` 等在同一页面重复声明会抛 SyntaxError [疑似]；(3) 每次下载都 `page.route("**/*")`，路由处理器在池化页面上越积越多 [疑似：不确定 Playwright 是否去重]；(4) `set_extra_http_headers(request.headers)` 设置在池化页面上，下一个请求如果 headers 为空就会**沿用上一个请求的头**；(5) `body=page.content().encode('utf-8')`，但保留了原始响应头里的 `charset=gbk`，Response 会按 gbk 解码 utf-8 字节，**出现乱码** [已验证：模拟该路径得到 `涓枃鍐呭`]（bug B9）；(6) 初始化失败时 `return None`，不抛异常；(7) `_check_proxy_change` 没有加锁 | `BrowserResponseBuilder` 统一把 Content-Type 改写成 `charset=utf-8`；stealth 只在建 context 时 `context.add_init_script` 一次；路由在 context 级注册一次 |
| `._initialize_playwright` | 225-284 | 否 | 失败后 `self.playwright` 已启动但没有 stop，会泄漏驱动进程 [已验证：try/except 只 raise，没有清理] | 失败路径调用 `close()` |
| `._get_cookies` | 286-295 | 否 | 返回整个 context 的 cookie（跨域名），挂到 `response.cookies` 这个动态属性上；协议下载器的 Response 根本没有 `.cookies` | 统一由 `Response.get_cookies()` 提供 |
| `.close` | 297-345 | 是 | 不调用 `super().close()` | 模板方法 |

- 调用方：`__init__.py`、hybrid；tests：`integration/test_browser_proxy_switching.py`、`test_anti_detection*.py`。

### crawlo/downloader/playwright_pool.py (97 行)
- 职责：`PagePoolMixin`，页面池。
- 结论：**合并到** `_browser_base.PagePool`（组合，不用 mixin），Playwright 与 CloakBrowser 共用。
- 逐个类/函数/方法：

| 符号 | 行 | 是否公开API | 问题 | 更好的方案 |
|---|---|---|---|---|
| `PagePoolMixin` | 14 | 否 | 隐式依赖宿主的 `context/single_browser_mode/_page_semaphore/_page_pool/_used_pages/_page_semaphore_lock/logger` | `PagePool(context, max_pages)` 类 |
| `._get_page` | 17-57 | 否 | 线性扫描 + `id(page)` 集合；`single_browser_mode=False` 时 `_page_semaphore` 为 None，不限制页数 | `asyncio.Queue` 存空闲页 |
| `._release_page` | 59-97 | 否 | context 重建后，旧 Semaphore 上的等待者**永远不会被唤醒**（见 B10） | 由 pool 对象整体替换，关闭旧 pool 时唤醒所有等待者 |

- 调用方：只有 playwright_downloader。

### crawlo/downloader/playwright_context.py (140 行)
- 职责：`ContextProxyMixin`，创建 context、按代理重建 context。
- 结论：**合并到** `_browser_base.ContextManager`。
- 逐个类/函数/方法：

| 符号 | 行 | 是否公开API | 问题 | 更好的方案 |
|---|---|---|---|---|
| `._create_context` | 18-51 | 否 | `color_scheme="dark"`、`device_scale_factor=2`、`permissions` 都写死；与 Cloak 的版本（只有 viewport + ignore_https_errors）不同 | 统一，可配置 |
| `._check_proxy_change` | 53-89 | 否 | (1) 不加锁，并发请求可能同时触发重建；(2) 配合 ProxyMiddleware **每请求轮换代理**时，几乎每个请求都要重建 context，同时把并发中的其他页面关掉（它们会报错并进入重试） | 按代理缓存 context（LRU，每个 context 各带一个 PagePool），加锁 |
| `._rebuild_context` | 91-125 | 否 | 关闭**正在使用中**的页面；**替换 `_page_semaphore`**：此时还在 `await old_sem.acquire()` 的协程永远拿不到许可，因为之后的 release 都作用在新信号量上（`_used_pages` 已被清空）→ **死锁**（B10）[疑似，逻辑推演] | 同上 |
| `._apply_global_settings` | 127-140 | 否 | 只设置 `User-Agent` 请求头，`navigator.userAgent` 不变，两者不一致本身就是检测特征；`google_referer` 分支是空的 `pass` | 用 `new_context(user_agent=...)` |

### crawlo/downloader/playwright_actions.py (222 行)
- 职责：`PageActionsMixin`，请求级设置、自定义动作、翻页动作。
- 结论：**合并到** `_browser_base.ActionRunner`（异步 Playwright API 共用；CloakBrowser 现在有一份几乎相同的拷贝）。
- 逐个类/函数/方法：

| 符号 | 行 | 是否公开API | 问题 | 更好的方案 |
|---|---|---|---|---|
| `._apply_request_settings` | 18-36 | 否 | cookie 的 domain 用了 `netloc`（带端口，Playwright 不接受带端口的 domain）[疑似]；在循环里重复 `urlparse` | 用 `url=` 字段代替 `domain/path` |
| `._execute_custom_actions` | 38-145 | 否 | 一个大 if/elif；动作语义与 DrissionPage 不一致：`wait` 在这里用 `params.timeout`（毫秒），DrissionPage 用 `params.time`（秒）；`click_and_wait` 这里用 `wait_timeout`（毫秒），DrissionPage 用 `wait_time`（秒）；DrissionPage 的 `scroll` 用 `distance`，这里用 `position` | 以 `PageActionHandler` 为单一 schema，把单位规范化后分派表 |
| `._click_with_selector/_fill_with_selector` | 147-180 | 否 | 无问题 | 合并 |
| `._execute_pagination_actions` | 182-221 | 否 | 与 custom_actions 有重叠 | 合并为同一个分派器 |

### crawlo/downloader/wait_strategies.py (289 行)
- 职责：`WaitStrategy`/`ResourceType` 常量、`SmartWaitMixin`（等待、资源屏蔽、滚动）。
- 结论：**保留**（改为组合，meta 键加统一前缀）。
- 逐个类/函数/方法：

| 符号 | 行 | 是否公开API | 问题 | 更好的方案 |
|---|---|---|---|---|
| `SPA_CONTENT_SELECTORS` | 21-24 | 否（测试引用） | 无问题 | 保留 |
| `WaitStrategy` | 26-32 | 否（不在 api-surface） | 无问题；可以是 `StrEnum`（但 3.10 没有 StrEnum） | 保留 |
| `ResourceType` | 37-47 | 否 | **未使用**：grep 到的 `ResourceType` 都是 `utils/resource_manager.ResourceType`，不是这个 | 删除（无需弃用期） |
| `._get_wait_until` | 57-70 | 否 | meta 键写死为 `playwright_*`，CloakBrowser 只好整段覆盖改前缀 | `self.meta_prefix`，并回退读取 `browser_*` |
| `._smart_wait_for_page_load` | 72-100 | 否 | 同上；全局 `wait_for_element` 用的是 `load_timeout` 而不是 `wait_timeout` | 同上 |
| `._auto_wait_strategy/_detect_spa` | 102-172 | 否 | 无问题；AUTO 模式在 `download()` 末尾还会再等一次 networkidle（5 s），对非 SPA 页面相当于等两次 | 去掉 `download` 末尾那次重复等待 |
| `._setup_resource_blocking` | 176-208 | 否 | 页面加载完成**之后**才注册，主文档的子资源已经加载完了，屏蔽基本只对后续请求生效；`AD_DOMAINS` 里的 `'facebook.com/tr'` 带路径，与 netloc 子串匹配永远不会命中 | 在 context 级、goto 之前注册一次 |
| `._should_auto_scroll/_scroll_to_bottom/_auto_scroll_page` | 212-289 | 否 | 无 `max_scrolls` 上限：无限加载的页面只要每次都长高就会一直滚（DrissionPage 版本有 50 次上限） | 加上限 |

### crawlo/downloader/stealth.py (55 行)
- 职责：`StealthMixin._inject_stealth_scripts`。
- 结论：**合并到** `_browser_base`（一个函数即可）。
- `_inject_stealth_scripts` (18-55)：每次请求都 `page.add_init_script` 并累积（见 playwright 第 (2) 点）。更好的方案：建 context 时调用一次 `context.add_init_script`；请求级的 stealth_level 覆盖在页面复用模型下实际无法真正生效，应当去掉或改成按 level 分 context。

### crawlo/downloader/stealth_scripts/ (876 行)
- 职责：JS 反检测脚本字符串。
- 结论：**保留，去重**。
- `__init__.get_stealth_scripts` (36-58)：无问题。
- `navigator.NAVIGATOR_STEALTH_SCRIPT` 与 `drissionpage.DRISSIONPAGE_STEALTH_SCRIPT` **除注释标题和 console.log 文本外完全相同** [已验证：difflib 只有 2 行差异]。`DRISSIONPAGE_ADVANCED_SCRIPT` 是 canvas/webgl 的简化版。更好的方案：`DRISSIONPAGE_STEALTH_SCRIPT = NAVIGATOR_STEALTH_SCRIPT` 作为别名保留（tests 引用了 `DRISSIONPAGE_ADVANCED_SCRIPT`、`get_drissionpage_stealth_script`）。
- 每个脚本都会 `console.log('[Stealth] … injected')`：页面可以 hook `console.log` 看到这句，反检测脚本自己暴露了自己 [已验证，阅读源码]。应当删除。
- `chrome_runtime.py:15-21` 主动设置 `window.cdc_adoQpoasnfa76pfcZLmcfl_*`。这正是 ChromeDriver 的指纹变量，检测脚本就是靠查它的存在来识别自动化，**设置它适得其反** [已验证，阅读源码；结论基于对常见检测方式的了解]。应当删除这一段。
- `navigator.py` 的 platform 写死为 `'Win32'`，在 macOS/Linux 上与 UA、`userAgentData` 冲突；languages 写死为 zh-CN。
- 调用方：stealth.py、drissionpage；tests：`arch/test_api_surface_coverage.py:48`（把模块列在覆盖范围里）、`integration/test_anti_detection.py`。

### crawlo/downloader/cloakbrowser_downloader.py (1025 行)
- 职责：CloakBrowser（打过补丁的 Chromium，跑在 Playwright 上），也是 Hybrid 的**默认动态下载器**。
- 结论：**重写/拆分**：页面池、context/代理、等待、屏蔽、滚动、动作约 600 行与 Playwright 组重复 → 改用共享组件；只保留启动参数、CF 等待、持久化 context，预计约 250 行。
- 逐个类/函数/方法：

| 符号 | 行 | 是否公开API | 问题 | 更好的方案 |
|---|---|---|---|---|
| `CLOUDFLARE_CHALLENGE_PATTERNS` | 48-52 | 否 | 与 `middleware/cloudflare_bypass.py` 很可能重复 [疑似，未核对] | 放到同一处 |
| `CloakBrowserDownloader.__init__` | 76-129 | 是 (optional) | `backend` 写死为 `"playwright"`，`CLOAKBROWSER_BACKEND` 设置项因此无效（`default_settings.py:316`） | 弃用该设置项 |
| `.open` | 131-133 | 是 | 无问题 | — |
| `._initialize_browser` | 135-235 | 否 | (1) 启动超时借用的是页面超时 `CLOAKBROWSER_TIMEOUT`；(2) 失败后没有清理 | `CLOAKBROWSER_LAUNCH_TIMEOUT` |
| `._launch_with_timeout` | 237-257 | 否 | 超时后调用 `_kill_orphan_chromium` | 见下一行 |
| `._kill_orphan_chromium` | 259-287 | 否 | **`pkill -f chrome` / `taskkill /IM chrome.exe` 会杀掉整台机器上所有 Chrome 进程**，包括用户自己的浏览器和同机其他爬虫（bug B11）；而且是同步 `subprocess.run`（每条最多 5 s，最多 3 条）在事件循环上执行 | 只杀自己拉起的进程：拿到 launch 返回的 pid / 进程组，或者 `wait_for` 超时后对 browser 对象调用 `close()` |
| `.download` | 289-442 | 是 | (1) CF 绕过成功后**把状态码改写成 200**，headers 仍是 403 那次的；(2) finally 里在 CF 绕过之后 `wait_for_timeout(3000)`，每个此类请求白白多占页面 3 s（像调试遗留）；(3) 编码问题同 B9；(4) 只发 GET | 状态码改写放到 meta 标记里；去掉 3 s 等待 |
| `._create_context/_check_proxy_change/_rebuild_context` | 446-552 | 否 | 与 `playwright_context.py` 几乎逐行相同，也有 B10 死锁 | 共享 `ContextManager` |
| `._resolve_proxy` | 554-618 | 否 | 自己实现了一遍代理 API 拉取（与 `ProxyMiddleware` 重复，后者有 `PROXY_EXTRACTOR`、TTL、单飞）；在浏览器包里硬依赖 aiohttp | 删除，代理只交给 ProxyMiddleware（`CLOAKBROWSER_PROXY` 静态值保留） |
| `._get_page/_release_page` | 620-678 | 否 | 与 `playwright_pool.py` 逐行重复 | 共享 `PagePool` |
| `._get_wait_until/_smart_wait_for_page_load/_setup_resource_blocking/_should_auto_scroll/_auto_scroll_page` | 682-759 | 否 | 拷贝 SmartWaitMixin，只是把 `playwright_` 换成 `cloakbrowser_`（而且这个类本身已经继承了 SmartWaitMixin） | 用 `meta_prefix` 参数 |
| `._scroll_to_bottom` | 761-805 | 否 | **779 行 `time.sleep` 在 `async def` 内直接执行 → 阻塞事件循环** [已验证：没有 to_thread / executor]。注释说这样做是为了"避免发出 CDP 命令"，但 `asyncio.sleep` 同样不发 CDP 命令，效果一样且不阻塞 | `await asyncio.sleep(...)` |
| `._apply_request_settings` | 809-821 | 否 | 拷贝 | 共享 |
| `._execute_custom_actions` | 825-911 | 否 | 857、872、883 行三处 `time.sleep` 阻塞事件循环（`CLOAKBROWSER_HUMANIZE=True` 时） | `asyncio.sleep` |
| `._click_with_selector/_fill_with_selector` | 913-935 | 否 | 拷贝 | 共享 |
| `._execute_pagination_actions` | 939-977 | 否 | 959、969 行 `time.sleep` 阻塞事件循环 | `asyncio.sleep` |
| `._get_cookies` | 981-990 | 否 | 拷贝 | 共享 |
| `.close` | 994-1025 | 是 | 不调用 `super().close()`；进行中的页面直接被关 | 模板方法 |

- **time.sleep 定性** [已验证]：779/857/872/883/959/969 共 6 处，全部在 `async def` 方法体里同步执行，**运行在事件循环线程上**，不在线程池里。只在 `humanize=True` 时触发（默认 `CLOAKBROWSER_HUMANIZE` 回退到 `BROWSER_HUMANIZE=False`）。一旦开启，每次等待都会冻结整个爬虫（所有协议请求、心跳、Redis 续租），时长最长为 `delay`（默认 0.5–2 s），乘以滚动/点击次数。
- 调用方：`__init__.py`、hybrid（默认动态下载器）；tests：`integration/test_cloakbrowser_*.py`（4 个文件）、`test_browser_proxy_switching.py`。

### crawlo/downloader/drissionpage_downloader.py (656 行)
- 职责：DrissionPage（同步 CDP 库），通过 `asyncio.to_thread` 调用。
- 结论：**重写**。
- 逐个类/函数/方法：

| 符号 | 行 | 是否公开API | 问题 | 更好的方案 |
|---|---|---|---|---|
| `DrissionPageDownloader.__init__` | 51-74 | 是 (optional) | `max_pages`、`_used_pages` 从未使用；`self.timeout` 单位是秒（其他浏览器下载器是毫秒） | — |
| `._cleanup_orphan_processes` | 76-109 | 否（tests 对源码做断言 `test_downloader_fixes.py:150`） | open 时 **`pgrep -f drissionpage` 然后 SIGTERM 所有匹配进程**：同机其他使用 DrissionPage 的爬虫、包括本进程以外命令行里含有 "drissionpage" 的任何进程都会被杀（bug B11 同类）；Windows 分支什么都不做 | 删除 |
| `.open` | 111-178 | 是 | **同步**启动浏览器，失败重试时同步 `time.sleep(2)`、`time.sleep(4)`。engine 在 `async start_spider` 里调用 `open()`（`engine.py:248`），Hybrid 在 `download()` 里懒调用（`hybrid_downloader.py:249`）→ 阻塞事件循环最多约 6 s + 3 次启动时间 [已验证，阅读代码]；第 2 次尝试固定用端口 9222，可能与已有调试实例冲突；第 161 行引用的 `self._browser` 从未定义 | `async open` / `to_thread` |
| `._create_options` | 180-209 | 否 | 无问题 | 保留 |
| `.download` | 211-236 | 是 | (1) **所有请求共用同一个 `self.page`，又没有任何并发限制**：N 个 `to_thread` 并发对同一个标签页 `get()`，请求 A 可能拿到请求 B 的页面内容（bug B12）[疑似，逻辑推演，未安装 DrissionPage 无法复现]；(2) 没有代理切换，`request.proxy` 被忽略 | 每个标签页一把锁，或者用标签页池 + 专用单线程 executor |
| `._download_sync` | 238-281 | 否 | **吞掉所有异常并返回 None**，RetryMiddleware 永远看不到错误；状态码永远是 200；stealth 脚本在 `page.get()` **之后**才注入，对首屏加载没有作用 | 抛出异常；在导航前通过 CDP `Page.addScriptToEvaluateOnNewDocument` 注入 |
| `._should_auto_scroll` | 283-285 | 否 | 无问题 | — |
| `._inject_stealth_scripts` | 287-315 | 否 | 见上 | — |
| `._smart_wait_for_page_load` | 317-328 | 否 | `self.page.ele(sel, timeout=self.timeout*1000)`：DrissionPage 的 timeout 单位是秒，这里传了 30000 秒 [疑似：基于 DrissionPage API 文档，timeout 单位为秒] | 直接用 `self.timeout` |
| `._auto_scroll_page` | 330-377 | 否 | 第 346 行有一次结果被丢弃的 `run_js`；`time.sleep` 在工作线程里执行（可以接受） | 合并到 `_scroll_to_bottom` |
| `._scroll_to_bottom` | 379-430 | 否 | 与 `_auto_scroll_page` 重复；第 388 行把 `params.scroll_delay`（毫秒）÷1000，但 `self.scroll_delay` 已经是秒，又 ×1000 再 ÷1000，单位很绕但结果正确 | — |
| `._execute_custom_actions` | 432-502 | 否 | 动作 schema 与 Playwright 不一致（单位是秒，键名不同）；不支持 `click_in_frame` | 统一 schema |
| `._click_with_selector/_fill_with_selector` | 504-539 | 否 | 无问题 | — |
| `._execute_pagination_actions` | 541-593 | 否 | 支持 `wait`，Playwright 版不支持 | 统一 |
| `._get_cookies` | 595-602 | 否 | 无问题 | — |
| `.new_tab/_new_tab_sync/close_tab/_close_tab_sync` | 604-639 | 否（无下划线，但不在 api-surface） | **没有任何调用方**（grep 只在本文件中出现） | 弃用（因为没有下划线，保守起见保留一个版本的弃用期） |
| `.close` | 641-656 | 是 | 只 `page.close()` 关标签页，**从不调用 `quit()`**，浏览器进程泄漏 [疑似：DrissionPage 中 `ChromiumPage.close()` 关闭标签页，`quit()` 才关闭浏览器] | `page.quit()` |

- 调用方：`__init__.py`、hybrid；tests：`integration/test_downloader_fixes.py`、`test_anti_detection.py`。

### crawlo/downloader/camoufox_downloader.py (233 行)
- 职责：Camoufox（基于 Firefox），使用同步 API + `to_thread`。
- 结论：**重写**：改用 `camoufox.async_api.AsyncCamoufox`，接入共享的 Playwright 组件。
- 逐个类/函数/方法：

| 符号 | 行 | 是否公开API | 问题 | 更好的方案 |
|---|---|---|---|---|
| `CamoufoxDownloader.__init__` | 44-70 | 是 (optional) | 读取了 13 个设置，但 `timeout/load_timeout/viewport_*/block_resources/auto_scroll/scroll_delay/wait_*/solve_cloudflare` **全部没有使用** [已验证：除 headless/proxy/humanize 外，没有任何一处引用]，相当于静默忽略用户配置 | 接入共享组件后让这些设置生效 |
| `.open` | 72-74 | 是 | 无问题 | — |
| `._initialize_browser` | 76-117 | 否 | 在 `to_thread` 的某个工作线程里创建 Playwright **同步** API 对象 | 改用异步 API |
| `._sync_download` | 121-144 | 否 | 只等 `domcontentloaded`，不做任何等待/滚动/动作；编码问题同 B9 | — |
| `.download` | 146-166 | 是 | **单页面、无并发限制**；`to_thread` 每次可能落在默认线程池的不同线程上，而 Playwright 同步 API 是 greenlet 实现、与创建它的线程绑定，跨线程调用会报错；即使在同一线程，并发 goto 同一个页面也会串内容（bug B13）[疑似，未安装 camoufox] | 异步 API + PagePool |
| `._check_proxy_change/_restart_browser` | 168-209 | 否 | 重启浏览器时，其他线程正在使用的页面会直接崩溃 | 共享 `ContextManager` |
| `.close` | 211-233 | 是 | 不调用 `super().close()` | 模板方法 |

- 调用方：`__init__.py`、hybrid。

### crawlo/downloader/interfaces.py (101 行)
- 职责：`IDownloader` Protocol。
- 结论：**保留**（作为第三方实现的类型契约），删掉不合理的部分。
- `IDownloader` (21-96)：(1) Protocol 上加 `@abstractmethod` 没有意义；`create_instance` 用 `@classmethod` 写在 Protocol 里，`runtime_checkable` 只检查属性名是否存在；(2) docstring 示例"每个请求新建一个 ClientSession"是反模式；(3) 该模块 `TYPE_CHECKING` 下导入 `crawlo.crawler` 也被列进了 import-linter 例外（`pyproject.toml` 中的 `crawlo.downloader.interfaces -> crawlo.crawler`），而这个导入只在类型检查时生效，可以改成字符串注解或 `Any` 从而去掉这条例外。grep：除 `docs/releases/v1.7.3.md` 外没有使用者。不在 api-surface 里。
- 更好的方案：保留 `IDownloader`，加上 `open()`；用 `Protocol` 的正常写法，去掉 abstractmethod 和 classmethod。

### crawlo/downloader/constants.py (142 行)
- 职责：浏览器启动参数、广告域名。
- 结论：**保留**。
- `HARMFUL_ARGS/DEFAULT_ARGS/STEALTH_ARGS/WEBRTC_PROTECTION_ARGS/WEBGL_DISABLE_ARGS/CANVAS_NOISE_ARG`：只有 Playwright 使用；`STEALTH_ARGS` 里有 `--lang=zh-CN`、`--disable-cookie-encryption` 等带地域/行为倾向的硬编码参数，应可配置。
- `EXTRA_RESOURCES` (118-129)：**未使用**（grep 只出现在定义处）→ 删除。
- `AD_DOMAINS` (132-142)：`'facebook.com/tr'` 带路径，用 netloc 子串匹配永远不会命中（见 wait_strategies）。

## 跨文件问题

**X1 协议下载器重复（三份实现，三种行为）** [已验证，阅读代码]：

| 关注点 | aiohttp | httpx | curl_cffi |
|---|---|---|---|
| 下载器级信号量 | 有，`CONCURRENCY` 回退 12 (`:145`) | 有，回退 12 (`:61`) | **无** |
| 默认超时 | 字段 30 / 设置读取回退 15 | 15 | 15 |
| 超时拆分 | total + connect 33% / read 50% | 无 total；connect 17% / read 50% / write 17% / pool 1 s | 只有 total |
| 重试 | 新建临时 Connector+Session（共享 cookie jar） | 直连重试新建 client（不共享 cookie） | 新建 AsyncSession（不共享 cookie） |
| 绝对超时用 EXTENDED 系数的条件 | 重试 | 代理 | 代理 |
| 代理 | 只支持 http/https；dict 取 https 优先；URL 中的认证转成 Proxy-Authorization 头；`meta['proxy_auth']` | 按请求 scheme 从 dict 里选；每个代理请求新建 client；认证交给 httpx 从 URL 解析 | 支持 socks；dict 原样传入；`meta['proxy_auth_header']`，并直接改写 `request.headers` |
| `request.auth` | 支持（Basic） | 支持 | **忽略** |
| `request.verify=False` | 支持 | **每个请求都抛 TypeError** | **忽略** |
| `request.cookies` | `cookies=`（进入 jar） | 拼进 Cookie 头 | `cookies=` |
| `request.timeout` / `meta['download_timeout']` | 忽略 | 忽略 | 忽略 |
| HTTP/2 | 否 | 是（写死） | 由 impersonate 决定 |
| 体积上限 | 只看 Content-Length | 只看 Content-Length | 读完之后再检查 |
| 多值响应头（Set-Cookie） | 只保留第一个 | `", "` 拼接 | `", "` 拼接 |
| p99 统计 | 有 | 无 | 无 |
| CancelledError | 透传 | **转成 DownloadError** | 透传 |
| `close()` 调用 super | 否 | 否 | 否 |

共享基类应当负责：配置读取（`_HttpConfig`）、按请求超时（统一使用 `request.timeout`，没有则用 `DOWNLOAD_TIMEOUT`）、单一的"绝对超时"包装、`ProxySpec` 解析（str/dict/URL 认证/meta 认证）、请求体编码（json_body / dict / form / bytes）、分块读取 + 体积上限、响应构造（保留多值头）、RT 环形缓冲与 p99、模板化的 `close`。子类只实现 `_open_session()`、`_send(spec) -> RawResponse`、`_close_session()`。

**X2 浏览器下载器重复**：
- 页面池：`playwright_pool.py:17-97` ≡ `cloakbrowser_downloader.py:620-678`（逐行相同）。
- context/代理切换：`playwright_context.py:18-125` ≈ `cloakbrowser_downloader.py:446-552`，`camoufox_downloader.py:168-204` 是同一套逻辑的"重启浏览器"版本。
- 等待/屏蔽/滚动：`wait_strategies.py:57-289` 与 `cloakbrowser_downloader.py:682-805` 只差 meta 前缀和 `time.sleep`。
- 动作：`playwright_actions.py:18-221` ≈ `cloakbrowser_downloader.py:809-977`；DrissionPage `:432-593` 是同步版本，而且 schema 不同。
- 响应构造 + cookie：四份。
- stealth：navigator ≡ drissionpage 脚本。
- 合计约 900 行可以删除。

**X3 并发层**：aiohttp/httpx 的 `Semaphore(CONCURRENCY)`、Playwright/Cloak 的 `_page_semaphore(MAX_PAGES)`，再加上 engine 的全局限流器。协议下载器的信号量等于 `CONCURRENCY`，在全局限流已经封顶的情况下是冗余的；自适应扩容超过 `CONCURRENCY` 时，它又会**静默截断**扩容效果。页数信号量是真实的资源约束（标签页数量），应当保留，但要放进 PagePool。DrissionPage/Camoufox **没有任何**并发约束，却又不能并发。

**X4 默认值不一致**：并发回退 8（`__init__.py:136`、settings）vs 12（aiohttp `:115,145`、httpx `:42,61`）；aiohttp 超时字段写 30、读取回退 15；Playwright `LOAD_TIMEOUT` 回退 10 s，Cloak/Camoufox 回退 60 s（而 settings 里的 `BROWSER_LOAD_TIMEOUT=10000` 会让这些回退都不生效）；DrissionPage 用秒，其他用毫秒；Hybrid 动态下载器默认在代码里是 playwright、在 settings 里是 cloakbrowser；Camoufox humanize 默认 True，其他默认 False。

**X5 同一个 Request 在不同下载器下的行为差异**：除 X1 表格外——浏览器下载器只发 GET（method/body 被忽略），`allow_redirects` 被忽略，`verify` 由 `ignore_https_errors=True` 写死；cookie 写入共享 context 后会**泄漏到后续请求**；请求头在池化页面上残留；响应编码见 B9；状态码：DrissionPage 永远 200，Cloak 在 CF 绕过后改写为 200。

**X6 idle 语义**：aiohttp/httpx 覆盖 `idle()`，只统计 `download()` 阶段（拿到信号量之后）；基类的 `_active` 统计的是整个 `fetch()`（包括中间件，例如 DownloadDelay 的 sleep）。因此请求还处在中间件阶段时，这两个下载器会报告 idle。engine 退出检查还要求 task_manager 也已完成，所以实际导致提前退出的可能性较低 [疑似：只是语义错误，未复现提前退出]。

**X7 分层**：`crawlo.downloader -> crawlo.middleware.middleware_manager`（下载器持有中间件链，属于倒置）；`crawlo.downloader -> crawlo`（`from crawlo import Response` 一类）；`aiohttp_downloader -> crawlo.crawler`、`interfaces -> crawlo.crawler`（都只在 TYPE_CHECKING 下）；`httpx_downloader -> crawlo.http.exceptions`（aiohttp/cffi 也导入同一个模块，却不在例外清单里，说明 `crawlo.http` 尚未分层）。全部 5 条例外都可以清零：TYPE_CHECKING 导入改字符串注解；MM 交给 engine。

**X8 资源清理**：(1) `close()` 都不设置 `_closed`；(2) Playwright 初始化失败时泄漏 driver；(3) DrissionPage 永远不 quit 浏览器；(4) Camoufox/Cloak 关闭时不等待进行中的页面；(5) engine 对 `close()` 只给 5 s（`engine.py:610`），浏览器关闭可能超过这个时间，超时后 task 被取消，浏览器子进程变成孤儿 [疑似]；(6) 两处 pkill 是"用错误的方式补救"泄漏。

**X9 其他死代码**：`_handle_download_error`（aiohttp、cffi）、`ResourceType`、`EXTRA_RESOURCES`、`PLAYWRIGHT_SCROLL_COUNT`（`scroll_count`）、`CLOAKBROWSER_BACKEND`、DrissionPage 的 `new_tab/close_tab/max_pages/_used_pages`、httpx 的 `HTTPStatusError` 分支和 `time.time()`、cffi 的 `default_headers`。grep 范围：`crawlo/ tests/ examples/ docs/`。

**X10 MiddlewareManager.open/close 从未在真实运行中被调用**（顺带发现，属于 core 切片）：`processor.py:114,301` 检查的是 `crawler.middleware_manager`，但整个仓库中**没有任何地方给它赋值**（grep `middleware_manager\s*=` 无结果，Crawler 也没有 `__getattr__`）。实际的 MM 是 `DownloaderBase.open` 创建、挂在 `downloader.middleware` 上的。所以中间件的 `open()/close()` 生命周期钩子从来不会执行。内置中间件都没有实现 open，影响的是用户自定义中间件 [已验证，grep]。

## 目标设计

```
crawlo/downloader/
  __init__.py          DownloaderBase, ActivateRequestManager, register/unregister/get_downloader_class,
                       DOWNLOADER_MAP(_LazyDownloaderMap), PEP 562 __getattr__ 懒加载 8 个类
  _registry.py         _BUILTIN = {"aiohttp": "crawlo.downloader.aiohttp_downloader:AioHttpDownloader", ...}
  _http_base.py        HttpDownloaderBase, _HttpConfig, ProxySpec, build_response(), read_limited()
  aiohttp_downloader.py / httpx_downloader.py / cffi_downloader.py   每个约 120-180 行
  hybrid_downloader.py 用 get_downloader_class；RouteRules（与 DynamicRenderMiddleware 共用）
  _browser_base.py     BrowserDownloaderBase, BrowserConfig(prefix), PagePool, ContextPool(按代理),
                       ActionRunner(sleep=asyncio.sleep), Waiter(meta_prefix), build_browser_response()
  playwright_downloader.py / cloakbrowser_downloader.py / camoufox_downloader.py（改用异步 API）
  drissionpage_downloader.py  专用单线程 executor + 标签页池 + 统一 ActionRunner schema（同步适配）
  playwright_pool.py / playwright_context.py / playwright_actions.py / wait_strategies.py / stealth.py
                       保留为薄的兼容模块（再导出 mixin 名，内部委托），2.0 删除
  stealth_scripts/     去重，删除 console.log 和 cdc_ 变量
  interfaces.py        IDownloader（Protocol 的正常写法）
```

关键接口：
- `DownloaderBase`：不变的公开方法（`create_instance/open/fetch/download/close/idle/get_stats/reset_stats/health_check/__len__`）。新增 `async def aopen()`（默认调用 `open()`；engine 和 Hybrid 优先 await 它，让浏览器启动不再阻塞事件循环）；`close()` 改成模板方法，子类实现 `_close_resources()`；`idle()` 不允许子类覆盖。
- 中间件链：engine 创建唯一的 `MiddlewareManager` 并赋给 `crawler.middleware_manager`（顺带修好 X10）。`DownloaderBase.open()` 只在 `crawler.middleware_manager` 不存在时才自己创建（兼容直接使用下载器的场景，如 shell、测试）。`self.middleware` 属性保留并指向同一个实例。
- `HttpDownloaderBase.download(request)` 流程：`spec = self._prepare(request)`（url、method、headers、body、ProxySpec、timeout、verify、auth、allow_redirects）→ `raw = await self._with_deadline(self._send(spec))` → `read_limited` → `build_response`。三个子类只负责 `_send/_open_session/_close_session`。
- 并发：删除协议下载器的信号量，加开关 `DOWNLOADER_LOCAL_SEMAPHORE`（默认 False；设为 True 时恢复 1.7 行为）。浏览器的页数限制在 PagePool 中保留。
- 浏览器代理：`ContextPool` 按代理缓存 context（LRU，`BROWSER_MAX_CONTEXTS` 默认 4），每个 context 自带 PagePool；淘汰时等待该 context 的页面全部归还后再关闭。
- meta 键：统一的 `browser_wait_strategy/browser_block_resources/...`，同时读取 `playwright_*`、`cloakbrowser_*`、`drissionpage_*` 作为别名（打 DeprecationWarning）。
- 继续公开的：api-surface 第 5 节的全部符号，以及 `crawlo.downloader.xxx_downloader.XxxDownloader` 这些完整路径。mixin 和私有方法不是公开 API，但第三方可能继承 `PlaywrightDownloader` 并覆盖 `_get_page` 一类方法 → 兼容模块里保留同名方法并委托给新组件，1.8 期间不删。

懒加载做法（不破坏导入路径）：
```python
_LAZY = {"AioHttpDownloader": "aiohttp_downloader", ...}
def __getattr__(name):
    if name in _LAZY:
        mod = importlib.import_module(f".{_LAZY[name]}", __name__)
        cls = getattr(mod, name); globals()[name] = cls; return cls
    raise AttributeError(name)
```
`from crawlo.downloader import AioHttpDownloader`、`load_object("crawlo.downloader.HybridDownloader")`（通过 getattr）、`crawlo.downloader.AioHttpDownloader` 都能继续使用。`DOWNLOADER_MAP` 改为在 `__getitem__/get/values/items` 时解析的 dict 子类；可选依赖缺失时 `get_downloader_class` 抛 ImportError（engine `:212` 已捕获）。行为变化：原来"依赖未安装时模块属性为 None"，现在变成访问时抛 ImportError。需要在 `docs/reference/DEPRECATION.md` 中注明；如果有人依赖 `if crawlo.downloader.PlaywrightDownloader is None` 这种写法，提供 `available_downloaders()` 作为替代。

## 工作项

| ID | 内容 | 文件 | 风险 | 工作量 | 兼容策略 | 验证 |
|---|---|---|---|---|---|---|
| D1 | 修 B2：httpx 不再给 `request()` 传 `verify`（为 verify=False 单独建一个 client） | httpx_downloader.py | 低 | S | 纯修复 | 单测：`Request(verify=False)` 走 httpx 不抛 TypeError |
| D2 | 修 B4：cffi 支持 auth/verify；不再改写 request.headers | cffi_downloader.py | 低 | S | 纯修复 | 单测检查 kwargs |
| D3 | 修 B3：httpx 不再吞 CancelledError | httpx_downloader.py | 低 | S | 纯修复 | 单测：取消任务后得到 CancelledError |
| D4 | 修 B5/B6：Hybrid 用 `get_downloader_class` 解析；同时识别 `request.use_dynamic_loader` | hybrid_downloader.py | 低 | S | 纯修复 | `_dl_probe2.py` 中 `cffi` 用例；use_dynamic_loader 用例 |
| D5 | 修 B1：Hybrid 子下载器不再创建 MM；engine 赋值 `crawler.middleware_manager`（同时修 X10） | __init__.py, hybrid, core/engine.py | 中 | M | `downloader.middleware` 属性保留 | 统计 IGNORE_REQUEST 订阅数 = 1；中间件 open 钩子被调用 |
| D6 | 修 B11：删除 pkill/taskkill 和 `_cleanup_orphan_processes`；改为只终止自己的子进程 | cloakbrowser, drissionpage | 低 | S | 删除私有方法；更新 `test_downloader_fixes.py:150` | 代码审查；手工启动超时测试 |
| D7 | 修 cloakbrowser 中 6 处 `time.sleep` → `asyncio.sleep` | cloakbrowser_downloader.py | 低 | S | 纯修复 | 单测：humanize 模式下事件循环延迟 < 50 ms |
| D8 | 修 B9：浏览器响应统一 `Content-Type: …; charset=utf-8` | 4 个浏览器下载器 | 低 | S | 纯修复 | gbk 页面用例 |
| D9 | 模板化 `close()` + `_closed`；aiohttp 不再把 logger/crawler 置 None | 全部 | 低 | S | — | `_dl_probe2.py` 关闭后 health=unhealthy |
| D10 | `__init__` 懒加载 + 不再改写 `__module__` + `_LazyDownloaderMap` | __init__.py | 中 | M | 导入路径不变；None 语义 → ImportError（写进文档） | `import crawlo.downloader` 后 `sys.modules` 中没有 aiohttp/httpx/curl_cffi；`test_import_path_compat` 通过；`inspect.getsource(AioHttpDownloader)` 成功 |
| D11 | `HttpDownloaderBase`：统一配置、`request.timeout`、按请求超时（不再建临时 session）、ProxySpec、分块体积上限、多值头、p99 | 新 _http_base.py + 3 个下载器 | 高 | L | 加 `DOWNLOADER_LOCAL_SEMAPHORE` 开关；超时比例变化写进发布说明 | 三个下载器使用同一套参数化测试（auth/verify/cookies/proxy/redirect/size/timeout）；压测对比 RPS |
| D12 | httpx 按代理缓存 client（LRU） | httpx_downloader.py | 中 | M | 无 | 代理压测时 TLS 握手次数下降 |
| D13 | `_browser_base`：PagePool / ContextPool / ActionRunner / Waiter；Playwright 与 Cloak 迁移；修 B10 | 新文件 + playwright_*、cloakbrowser | 高 | L | mixin 模块保留为兼容层；meta 别名 | `test_browser_proxy_switching`、cloakbrowser 集成测试；并发 + 代理轮换下无死锁 |
| D14 | Camoufox 改用异步 API 并接入 D13 | camoufox_downloader.py | 中 | M | 设置项开始生效（文档说明） | 并发 10 个请求的集成测试 |
| D15 | DrissionPage：专用线程 + 标签页池 + 抛异常 + quit + 导航前注入 stealth | drissionpage_downloader.py | 中 | M | `new_tab/close_tab` 弃用 | 并发内容一致性测试 |
| D16 | stealth_scripts 去重，删除 console.log 与 cdc_ 段 | stealth_scripts/ | 低 | S | 常量名保留为别名 | `test_anti_detection` |
| D17 | 统一 Hybrid 与 DynamicRender 的规则（`RouteRules`）；修复中间件缓存按域名放大的问题 B8 | hybrid, middleware/dynamic_render_middleware.py | 中 | M | `HYBRID_*` 与 `DYNAMIC_RENDER_*` 合并，旧键作为别名 | 路由矩阵单测 |
| D18 | 清理死代码（X9）并弃用无效设置（`PLAYWRIGHT_SCROLL_COUNT`、`CLOAKBROWSER_BACKEND`） | 多个 | 低 | S | 设置项走弃用流程 | grep 结果为空 |
| D19 | 清零 5 条 import-linter 例外 | __init__, aiohttp, httpx, interfaces | 低 | S | — | `lint-imports` 通过 |

顺序建议：D1-D9（纯 bug 修复，可以进 1.7.x）→ D10 → D11/D12 → D13-D15 → D16-D19。

## 发现的 bug

| ID | 位置 | 描述与失败场景 | 是否复现 |
|---|---|---|---|
| B1 | `__init__.py:143` + `hybrid_downloader.py:95-96,248-249` | 默认 Hybrid 会创建 2 个（启用动态下载器后是 3 个）`MiddlewareManager`，所有中间件都被重复实例化。`RequestIgnoreMiddleware` 在 `create_instance` 中订阅 `IGNORE_REQUEST`（`request_ignore.py:40`），结果被订阅 2-3 次 → `request_ignore_count` 统计**翻倍或三倍** | **已复现**：MM 实例数 2、订阅数 2 |
| B2 | `httpx_downloader.py:167-168` | `Request(verify=False)` 配合 httpx 下载器时，每次都 `TypeError: unexpected keyword argument 'verify'` → 请求必然失败 | **已复现**（httpx 0.29） |
| B3 | `httpx_downloader.py:323-331` | `CancelledError` 被转成 `DownloadError`：关停或超时取消时，任务不会结束，而是被 RetryMiddleware 当作网络错误继续重试 | 读代码确认，未运行 |
| B4 | `cffi_downloader.py:260-306` | curl_cffi 静默忽略 `request.auth` 和 `request.verify`：需要 Basic Auth 的接口返回 401；自签名证书站点即使 `verify=False` 也会失败 | 读代码确认 |
| B5 | `hybrid_downloader.py:111-123` | `HYBRID_DEFAULT_PROTOCOL_DOWNLOADER="cffi"`（`DOWNLOADER_MAP` 里明明有这个别名）或任何 `register_downloader` 注册的名字 → 协议下载器为 None → **每个请求都返回 None** | **已复现** |
| B6 | `hybrid_downloader.py:174` + `request.py:179` | `Request(url, use_dynamic_loader=True)` 不会走动态下载器，因为构造函数只设置属性、不写 meta | **已复现**（attr=True，meta=None） |
| B7 | 全部协议下载器 | `Request(timeout=…)` / `meta['download_timeout']`（`request.py:170`）被所有下载器忽略 | 读代码确认（grep 结果为空） |
| B8 | `dynamic_render_middleware.py:180,200-201` | URL 正则命中的结果按域名缓存，导致同域名下其他 URL 也被路由到浏览器 | 读代码确认 |
| B9 | `playwright_downloader.py:197-203`、`cloakbrowser:416-422`、`camoufox:134-140` | body 是 utf-8 编码，但 headers 保留原 charset → gbk/big5 站点出现乱码 | **已复现**（模拟构造 Response） |
| B10 | `playwright_context.py:118-120`、`cloakbrowser:549-550` | 重建 context 时替换了信号量，在旧信号量上等待的协程永远阻塞 → 代理轮换 + 页面池满时爬虫挂起 | 疑似（逻辑推演，Playwright 未安装） |
| B11 | `cloakbrowser:259-287`、`drissionpage:76-109` | `pkill -f chrome` / SIGTERM 所有匹配 `drissionpage` 的进程：杀掉用户自己的 Chrome 和同机其他爬虫 | 读代码确认（未执行） |
| B12 | `drissionpage_downloader.py:223,242` | 所有请求共用一个标签页、又没有并发控制 → 响应内容串到别的请求 | 疑似 |
| B13 | `camoufox_downloader.py:112,163` | Playwright 同步 API 对象跨 `to_thread` 线程使用、并发 goto 同一个页面 → 报错或内容串到别的请求 | 疑似 |
| B14 | `aiohttp_downloader.py:451-469`；httpx `:395-403`；cffi `:309-327` | 多个 `Set-Cookie`：aiohttp 只保留第一个，httpx/cffi 用 `", "` 拼接 → `Response.get_cookies()` 丢 cookie 或解析错误；三个下载器结果不一致 | **已复现**（header 压平行为） |
| B15 | `aiohttp:490-517`、httpx `:405-416`、cffi `:350-361` 等 | `close()` 后 `_closed` 仍为 False、`health_check` 仍报 healthy；aiohttp 关闭后如果再调用 `idle()`/`download()` 会抛 AttributeError（logger 已被置 None） | **已复现** |
| B16 | `cloakbrowser:779,857,872,883,959,969` | humanize 模式下 `time.sleep` 阻塞事件循环 | 读代码确认 |
| B17 | `drissionpage_downloader.py:279-281` | 所有异常都被吞掉并返回 None，重试机制失效 | 读代码确认 |
| B18 | `drissionpage_downloader.py:641-656` | 关闭时不调用 `quit()`，Chrome 进程泄漏 | 疑似（基于 DrissionPage API） |
| B19 | `__init__.py:237` | 改写 `__module__` 导致 `inspect.getsource(AioHttpDownloader)` 失败 | **已复现** |
| B20 | `playwright_downloader.py:225-284` | 浏览器启动失败时 Playwright driver 没有 stop，进程泄漏；之后每个请求都会重新初始化，每次泄漏一个 driver | 读代码确认 |
| B21 | `processor.py:114,301`（core 切片） | `crawler.middleware_manager` 从未被赋值 → 中间件的 open/close 钩子从不执行 | 读代码确认（grep） |
