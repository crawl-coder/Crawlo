# 请求/响应对象、中间件与爬虫基类 审计

范围：`crawlo/middleware/`（16 文件，3,401 行）、`crawlo/http/`（6 文件，1,919 行）、`crawlo/spider/`（9 文件，1,583 行）、`crawlo/items/`（5 文件，330 行）。合计 7,184 行（`wc -l`）。
验证脚本放在 本地验证脚本（未入库）（仓库外），用 `.venv/bin/python` 运行。标注 **[已验证]** = 跑过脚本或逐行读完调用链；**[疑似]** = 只读了代码，没有复现。

## 包职责与现状概览

- **http**：`Request`（`__slots__`，构造时做 URL 规范化 + meta 深拷贝 + body 编码）、`Response`（构造时立即做编码检测；`xpath/css` 通过模块级 4 线程池执行后 `future.result()` 阻塞等待；另有 ~15 个便捷方法；通过 `ResponseAdaptiveMixin` 带入自适应选择器，状态存放在类级全局变量）。`exceptions.py` 放网络层异常。
- **middleware**：`BaseMiddleware` + `MiddlewareManager`（链式调度、重试递归、重新入队）+ 11 个内置中间件 + UA 数据表 + 优先级常量。默认启用 9 个（`settings/default_settings.py:332-350`）。`ProxyMiddleware` 和 `FileMiddleware` 不在默认栈里。
- **spider**：`Spider` 基类 + `SpiderMeta` 元类，类定义时就自动注册；`registry.py` 是一个代理 dict，转发到 `ctx.registries.spider_registry`，在 import 期回退到 `_fallback`；`loader.py`（`SpiderLoader`，自带一份 `_spiders` dict）；`resolver.py`（`SpiderResolver`，供 `CrawlerProcess` 使用）；`discovery.py`（类级全局状态）；`stats.py`（`SpiderStatsTracker`，框架内没有任何使用方）。
- **items**：`Item(MutableMapping)` + `ItemMeta(ABCMeta)` + `Field.validate`。

数据流（现状，[已验证]）：`Engine._fetch` → `DownloaderBase.fetch`（`downloader/__init__.py:179`）→ `MiddlewareManager.download` → `_try_fetch`：
1. 先执行 `process_request` 链（降序），再调用 `downloader.download`。
2. 拿到 Response 后执行 `_record_response` 和 `process_response` 链（升序）。
3. 如果链返回 Request：`retry_times>0` 时在**同一个任务、同一个槽位**里先 sleep 退避，再递归 `_download`；否则调用 `engine.enqueue_request`，并给原请求打上 `_crawlo_rescheduled` 标记。
4. 回到 Engine：如果拿到的是 Response，就调用 callback（`request.callback or spider.parse`）；如果是 `None` 且带 rescheduled 标记，就静默结束；如果是 `None` 且没有标记，或者抛了异常，就进入 `_handle_request_failure`，记 ERROR 日志（带 `exc_info`）并调用 errback（`core/engine.py:381-413, 468-500`）。

## 逐文件审计

### crawlo/middleware/middleware_manager.py (425 行)
- 职责：加载中间件，按优先级排序，执行三条链，处理重试递归和重新入队，做响应统计。
- 结论：**重写**（保持公开面 `create_instance` / `download` 不变）。控制流里有多个真实缺陷，重试和入队逻辑放错了层。
- **今天的确切语义 [已验证，脚本 v05_mm.py]：**
  - 构建：`MIDDLEWARES` 支持 dict、list[str] 或 list[tuple]，按数值**降序**排列（`:362`）。`methods[...]` 按这个顺序追加。只有覆盖了 `BaseMiddleware` 默认实现的方法才会挂链（`:414-419`）；不继承 `BaseMiddleware` 的鸭子类型中间件，三个方法全部挂链。
  - `process_request`：降序执行。返回 `Request` 或 `Response` 就短路，其他非 None 值抛 `InvalidOutputError`。任何异常都会先记一条 ERROR（`:198-200`）再抛出。
  - `process_response`：**升序**执行（`reversed`，`:208`）。返回 `Request` 就短路，返回 `Response` 就继续。**`IgnoreRequestError` 会被捕获并发出 IGNORE_REQUEST 事件，然后用原 response 继续往下走**（`:211-216`）。所以 `ResponseFilterMiddleware` 从来没有生效过。实测：404 响应会作为 `<404>` 交给 callback；503 重试耗尽后同样把 `<503>` 交给 callback。
  - `process_exception`：降序执行（和请求链同序）。返回 `Request` 或 `Response` 就接管。返回其他 truthy 值会 `break`，结果返回 None，引擎随后报 "Downloader returned empty response"，把一个误导性的 RuntimeError 交给 errback（`:229-230`）。全部返回 None 时重新抛出原异常。
  - `_try_fetch`：**任何 `KeyError`**（无论来自中间件还是下载器内部）都会被改写成 `RequestMethodError("get is not supported")`，而且不经过 `process_exception`，所以不会重试（`:272-273`）。
  - `IgnoreRequestError`（例如 Offsite）：先 notify，再走 `process_exception`。内置中间件全部返回 None，所以最终会**抛到引擎**，触发 ERROR 日志（带堆栈）、`downloader/exception_count` 计数和 errback。实测 offsite 请求会产生两条 ERROR。
  - `_handle_request_result`：`retry_depth >= 5` 时抛 `RuntimeError`。由于 `MAX_RETRY_TIMES` 可配，`MAX_RETRY_TIMES=7` 时第 6 次重试会变成 RuntimeError 交给 errback（实测 sleeps=[1,2,4,8,16] 后抛出）。退避时间由 Manager 自己计算（`1*2^(n-1)`，上限 30），覆盖了 RetryMiddleware 写入的 `retry_backoff`，而且 **sleep 时一直占着并发槽位**。
  - 所有 `retry_times==0` 的 Request（Cloudflare 绕过副本、用户中间件返回的新请求）都会调用 `engine.enqueue_request`，**走调度器去重**（`core/scheduling/task_scheduler.py:368`），而指纹只取 method+URL+body（`utils/request/fingerprint.py:53-98`）。结果同 URL 的副本被当成重复请求丢掉，原请求又带着 rescheduled 标记静默结束：**callback 和 errback 都不会被调用**。
- **应有语义（建议 1.8）：**
  1. 三条链语义保持不变（Scrapy 同款，测试 `tests/arch/test_middleware_order_contract.py` 已锁定）。
  2. `process_response` 抛 `IgnoreRequestError` 时：notify，停止后续链，把 `Failure(IgnoreRequest/HttpError)` 交给 errback，**不调用 callback**，记 INFO/DEBUG 日志，不记 ERROR。用开关 `RESPONSE_FILTER_LEGACY_PASSTHROUGH=True`（1.8 默认保留旧行为，非 2xx 进入 callback 时发一次 `DeprecationWarning`；2.0 翻转默认值）。
  3. `process_request` 和 `process_exception` 链上出现的 `IgnoreRequestError` 也一样：交给 errback 但不记 ERROR，计入 `request_ignore_count`，不计 `downloader/exception_count`。
  4. 重试不在 Manager 里递归。RetryMiddleware 返回的副本带 `dont_filter=True` 和 `meta['retry_at']=now+backoff`，由调度器延迟队列（或 TaskManager 的定时 re-put）重新入队，**释放槽位**。用开关 `RETRY_INLINE=True` 保留旧的递归行为。去掉 `MAX_RETRY_DEPTH` 和 Manager 自己的退避计算，退避只由 RetryMiddleware 一处决定。
  5. 非重试的 Request 结果在重新入队时强制 `dont_filter=True`（中间件返回 Request 的意思就是"我要再抓一次"）。
  6. 删除 `except KeyError` 改写。
  7. 返回 truthy 非 Request/Response 值时抛 `InvalidOutputError`。
- 逐个类/函数/方法：

| 符号 | 行 | 公开API | 问题 | 更好的方案 |
|---|---|---|---|---|
| `RESCHEDULED_META_KEY` / `_RESCHEDULED` / `pop_rescheduled_flag` | 28-39 | 否（`pop_rescheduled_flag` 被 engine 使用） | 用 meta 做带外信号，把"重新入队"编码进用户可见的 meta | 让 `download()` 返回 `DownloadOutcome`（Response / Rescheduled / Failure）这样的小型标签类型，engine 按类型分派；meta 键保留到 2.0 |
| `MiddlewareManager` 类属性 `_logged_enabled` | 44 | 否 | 进程级只打印一次；多爬虫场景下第二个 crawler 的中间件列表不打印 | 改成实例级，或按 crawler 记一次 |
| `MAX_RETRY_DEPTH/RETRY_BACKOFF_*` | 47-49 | 否 | 硬编码，和 `MAX_RETRY_TIMES` 冲突（bug B3）；退避和 RetryMiddleware 重复 | 删除，退避统一由 RetryMiddleware 负责 |
| `__init__` | 51-73 | 是 | 每个下载器实例各建一个 Manager（见跨文件问题 X1） | 由 Crawler 只建一个，注入下载器 |
| `_create_background_task` | 75-80 | 否 | 每个响应都 `create_task(notify)`，热路径上多一次任务创建 | 直接调用同步计数，或让 notify 在无订阅者时短路 |
| `download_method` property | 82-108 | 否 | 延迟绑定绕过循环依赖 | Crawler 构建时显式注入 |
| `open/close` | 110-178 | 否 | 无问题。注意：`open()` 不会被调用（DownloaderBase.open 只 `create_instance`，没有 await `open()`）[疑似，grep 未找到 `middleware.open(` 调用] | 由 Crawler 生命周期调用 |
| `_process_request` | 180-205 | 否 | 每个异常都记 ERROR（IgnoreRequest 也记）；`_cancel_logged` 是隐式属性 | 只在非控制流异常时记日志 |
| `_process_response` | 207-220 | 否 | 吞掉 `IgnoreRequestError`（已知问题）| 见上方第 2 点 |
| `_process_exception` | 222-235 | 否 | 返回 truthy 时 `break` 会把结果变成 None | 抛 InvalidOutputError |
| `download` | 237-251 | 是 | 返回 None 有两种含义 | 见 `DownloadOutcome` |
| `_download` | 253-266 | 否 | 递归 | 去掉递归 |
| `_try_fetch` | 268-283 | 否 | KeyError 改写（bug B4）| 删除这个分支 |
| `_record_response` | 285-300 | 否 | 和 `ResponseCodeMiddleware` 分工分裂（同一组状态码统计放在两处）| 合并到一处（建议放 Manager 或 stats 扩展）|
| `_handle_request_result` | 302-333 | 否 | 占槽 sleep、深度上限、入队走去重（bug B2/B3）| 见上方第 4、5 点 |
| `create_instance` | 335-337 | 是 | 无问题 | — |
| `_add_middleware` | 339-387 | 否 | 无效条目被静默跳过；同优先级时顺序不稳定（依赖 dict 插入顺序，Python 排序是稳定的，所以实际可预测）| 遇到无效条目时 warning |
| `_validate_middleware` | 389-400 | 否 | 名字叫 validate 实际在实例化；没有使用 `plugin._MIDDLEWARE_REGISTRY` 短名称 [疑似：`load_object` 是否查 plugin 注册表没有核实] | 改名为 `_instantiate` |
| `_add_method` / `_validate_middleware_method` | 402-419 | 否 | 对不继承 BaseMiddleware 的类用 `getattr(type(m), name)`，staticmethod 情况下没问题 | 无问题 |
| `_get_method_class_name` | 421-426 | 否 | 无问题 | — |
- 调用方：`downloader/__init__.py:22,143`、`core/engine.py:34,479`；tests 8 个文件；docs 2 处。

### crawlo/middleware/__init__.py (137 行)
- 职责：`BaseMiddleware` 和 `__getattr__` 懒加载映射。
- 结论：**保留**。
- 

| 符号 | 行 | 公开 | 问题 | 方案 |
|---|---|---|---|---|
| `BaseMiddleware` | 13-91 | 是（frozen）| `process_*` 是 async，但 Manager 也接受 sync（`common_call`）；文档两种写法都有 | 无问题，文档里统一说明 |
| `__getattr__` | 95-118 | 是 | 映射里缺 `MiddlewarePriority` 等（它们走 `crawlo.utils` 导出）| 可选：补上 |
| 从 `crawlo.plugin` 重导出 `register_middleware` | 5-8 | 是 | middleware 层 import 了 `crawlo.plugin`（顶层模块），分层不清 | 2.0 前保留 |

### crawlo/middleware/interfaces.py (100 行)
- 职责：`IMiddleware` Protocol。
- 结论：**删除（不需要弃用期）**：不在 api-surface 中，`crawlo/`、`tests/` 里零引用（grep `middleware.interfaces`：crawlo=0、tests=0，docs 1 处）。签名错误（缺 `spider` 参数，`:44,58,75`），docstring 提到的 `RetryException` 并不存在。另外它还是 import-linter 豁免项 `crawlo.middleware.interfaces -> crawlo.crawler`（pyproject）。删除可以直接消掉一条豁免。如果要保留 Protocol，就按 BaseMiddleware 的真实签名重写，并用 `TYPE_CHECKING` 导入。
- | `IMiddleware` | 21-95 | 否 | 签名错、无人使用 | 删除 |

### crawlo/middleware/retry.py (182 行)
- 职责：按状态码或异常重试；代理切换启发式；退避值；优先级调整。
- 结论：**重写（保留类名和设置键）**。
- 

| 符号 | 行 | 公开 | 问题 | 方案 |
|---|---|---|---|---|
| `_retry_exceptions` 模块级收集 | 13-47 | 否（被 proxy.py 导入）| import 时就尝试导入 anyio/httpcore/httpx/aiohttp，拖慢启动、引入可选依赖；`aiohttp.ClientTimeout` 是配置类而不是异常（`:41,43`），放进 isinstance 元组里没有意义；`ClientResponseError` 也包含在内 | 每个下载器把原生异常包装成 `DownloadError`/`DownloadTimeoutError`（下载器层已有 `DownloadError`），重试只认框架异常 + `RETRY_EXCEPTIONS` |
| `__init__` | 52-70 | 是 | `proxy_switch_threshold` 是隐式策略 | 去掉代理策略（见下）|
| `create_instance` | 72-100 | 是 | 无问题 | — |
| `process_response` | 102-116 | 是 | `ignore_http_codes` 只表示"不重试"，并不忽略响应（命名误导）；重试成功时打 INFO | 改成 DEBUG |
| `process_exception` | 118-121 | 是 | 每次异常都打 debug f-string | — |
| `_retry` | 123-182 | 否 | ① 依赖 `request.copy()`，而它会丢 raw body（bug B1）；② `reason.isdigit()` 永远为 False，因为 reason 是 `"response code 503"`（`:109,143`），HTTP 错误被当成网络错误，**每次都清掉代理**；③ 代理决策写在重试中间件里，与 ProxyMiddleware 重复；④ 退避值会被 Manager 覆盖；⑤ 读 `spider._closing`，这是私有约定 | 只负责计数、加 `dont_filter=True`、算退避；代理策略交给 ProxyMiddleware |
- 调用方：tests 37 个文件、docs 22 处（`retry` 关键字较泛）；`proxy.py:38` 导入了 `_retry_exceptions`。

### crawlo/middleware/response_code.py (127 行)
- 职责：成功/错误计数 + `response_total_bytes`。
- 结论：**合并到 MiddlewareManager._record_response（或 stats 扩展），类保留为空壳，弃用期 1.8→2.0**。5 个 `_is_*` 私有方法和 `Response.is_*` 属性重复。`_get_status_category` 没人调用（grep：只有定义）。
- | `ResponseCodeMiddleware` 全部方法 | 22-127 | 类公开 | 重复统计；`content_length` 依赖响应头，不准 | `len(response.body)` 放进 `_record_response` |

### crawlo/middleware/response_filter.py (135 行)
- 职责：非允许状态码 → `IgnoreRequestError`。
- 结论：**保留，并在 Manager 修复后真正生效（带开关）**。另建议支持 `meta['handle_httpstatus_list']` / `handle_httpstatus_all`（对齐 Scrapy），否则用户无法按请求放行 404。现在 `IGNORE_HTTP_CODES`（retry）、`ALLOWED_RESPONSE_CODES`/`DENIED_RESPONSE_CODES`（filter）、`CHALLENGE_STATUS_CODES`（CF）、`PROXY_BAN_STATUS_CODES`（proxy）四套状态码集合互不知晓。
- 

| 符号 | 行 | 公开 | 问题 | 方案 |
|---|---|---|---|---|
| `__init__` | 24-49 | 是 | 无问题 | — |
| `_is_response_allowed` | 68-93 | 否 | 无问题 | 加上 meta 放行 |
| `_get_filter_reason` | 95-110 | 否 | 无问题 | — |
| `process_response` | 112-136 | 是 | 被 Manager 吞掉 | 抛 `HttpError(response)`（`IgnoreRequestError` 子类，带 response）|

### crawlo/middleware/download_delay.py (173 行)
- 职责：按域名的最小间隔 + 随机化 + 域名覆盖。
- 结论：**合并到调度层的单一 per-domain limiter（1.8 目标"一个并发限制器"）；中间件保留为兼容 no-op 或薄封装**。
- 问题 [已验证读码]：① 在 `process_request` 里 `asyncio.sleep`，这时已经占用了引擎任务槽和下载器信号量（已知）；② **并发不安全**：N 个协程同时读到同一个 `last_time`，同时 sleep 同样时长后一起发出，间隔约束在并发下失效（`:140-168`，先算等待时间再 sleep，最后才写时间戳；正确做法是先"预约"一个时间槽）；③ 用 `time.time()`，应改为 monotonic；④ 默认值 0.5 加随机 [0.5,1.5]，配合 CONCURRENCY=8 实际吞吐约 2 req/s/域名，与并发设置相互矛盾；⑤ `*.example.com` 通配匹配会命中 `badexample.com`（`endswith(suffix)` 没有加 `.`，`:118`）[已验证读码]；⑥ 重试递归时又会 sleep 一次。
- 方案：调度器 / TaskManager 在出队时按域名 `next_allowed_at` 预约（`max(now, last)+delay`，先写回再 sleep 到出队）。等待期间不占下载槽，同时取代 dispatcher 的部分节流。
- | 方法 `__init__/create_instance/_get_delay/_calculate_wait_time/process_request` | 37-170 | 类公开 | 见上 | 见上 |

### crawlo/middleware/default_header.py (114 行)
- 结论：**保留**。小问题：`if added: pass` 是死代码（`:104-105`）；固定 UA 只在 header 缺失时补上，正确；没有配置时抛 NotConfigured，但默认 `USER_AGENT` 有值，所以永远启用。轮换 UA 和 CF 绕过 / 浏览器下载器的指纹可能不一致（浏览器下载器有自己的 UA）[疑似]。
- | `__init__/create_instance/_get_rotated_user_agent/process_request` | 35-114 | 公开 | 无大问题 | 删除死代码 |

### crawlo/middleware/user_agents.py (397 行)
- 结论：**保留，但改为懒加载**：`default_header.py:22` 在模块顶层导入，数据量不大但会进入 import 链。`parse_user_agent` 等 5 个工具函数在 `crawlo/` 内零调用（grep：只有 default_header 用 `get_user_agents`），tests 有 7 个文件引用。不在 api-surface 中，可以弃用后移到 `crawlo.utils`。`parse_user_agent` 对 Firefox 的版本解析取到串尾，对 Edge 的版本解析不切空格，结果不准 [已验证读码 `:306,310`]。`SAFARI_USER_AGENTS` 会把 Firefox 以外的移动端 Chrome 排除掉，但会包含 iPad 的 WebView 串，这一点可以接受。
- | 13 个常量 + 5 个函数 | 24-369 | 否 | 见上 | 移到 `utils/user_agents`，加弃用期 |

### crawlo/middleware/dynamic_render_middleware.py (232 行)
- 结论：**合并到 HybridDownloader 的路由器（1.8 弃用这个中间件；`DYNAMIC_RENDER_*` 作为 `HYBRID_*` 的别名）**。两套配置（`DYNAMIC_RENDER_URL_PATTERNS/DOMAINS` vs `HYBRID_DYNAMIC_URL_PATTERNS/DOMAINS`，`default_settings.py:233-235,611-617`）做的是同一件事，只是优先级不同，靠 docstring 解释（`:38-49`）。"缓存"只缓存显式规则的命中结果，等价于按域名重复查一次 set，几乎没有收益，反而引入了 bug：URL 模式命中后把**整个域名**缓存成 dynamic，之后同域名的所有 URL 都会走浏览器（`:180,200-201`）[已验证读码]。
- | `__init__/create_instance/_compile_patterns/process_request/_resolve_channel/_cache_domain/get_stats` | 63-232 | 类公开 | 见上 | 路由逻辑放进 `downloader/routing.py`，只保留一个 `resolve_channel(request)` |

### crawlo/middleware/cloudflare_bypass.py (402 行)
- 结论：**保留，但改为可选（不再默认启用）+ 修复**。默认栈里每个请求都要做一次 `urlparse` 和 cookie 注入检查；每个 403/503 响应都会把整个 body 解码并跑 17 个正则。
- 问题：
  1. 绕过副本 `retry_times==0` 时会被 Manager 入队，然后**被去重吞掉**（bug B2，[已验证] dont_filter=False，指纹相同）。
  2. 签名模式里包含 `cloudflare`、`enable JavaScript`、`<title>Access denied</title>`，任何 403 页面都可能误判 [疑似]。
  3. 前面已有 `cf-ray` 响应头判定（`:207`），任何经过 CF 代理的站点返回普通 403/503（例如真正的 503 维护页）都会被判成挑战页，并升级到浏览器。
  4. `max_retries` 判定公式 `chain_index >= len-1 and bypass_count >= max_retries`：链长为 1 时，只要 count ≥ 2 就停止，语义还可以；但 `_handle_escalation` 完全不检查 `max_retries`。
  5. `process_exception` 用 `'403' in str(exc)` 做字符串匹配。
  6. `_detect_cloudflare_type` 和 `_init_logged` 是死代码或噪音（`_detect_cloudflare_type` 零调用，grep 确认）。
  7. cookie 缓存只从 `Set-Cookie` 头里取，浏览器下载器返回的 cookie 不一定出现在头里 [疑似]。
  8. 进程内状态（`_cloudflare_domains` 永不过期），分布式下不共享。
- | 全部方法 | 86-402 | 类公开 | 见上 | 只用 `cf-mitigated: challenge` 头或 `cf_chl_opt`/`challenge-platform` 这类强特征判定；副本加 `dont_filter=True`；域名标记加 TTL |

### crawlo/middleware/offsite.py (123 行)
- 结论：**保留 + 修复语义**。
- 问题：① 被过滤的请求最终变成引擎 ERROR 日志 + errback（见 Manager 部分，[已验证]）；② 每个被过滤请求都打 INFO（`:108`）并按 hostname 建一个 stats 键，键的数量没有上限；③ `create_instance` 在 Manager 构建时读 `crawler.spider.allowed_domains`，此时 spider 已经创建（MiddlewareManager 在 downloader.open 时构建），正常；④ `process_exception` 两个分支都返回 None，是死代码；⑤ 只在**下载前**过滤，请求已经入队、计入去重、占了队列。更好的做法是在调度入队前过滤，和 Spider `_is_allowed_domain`（`spider/spider.py:356-378`，同样逻辑的第二份实现）合并。
- 方案：抽一个 `utils/url.py: host_matches(host, domains)`；入队前过滤（调度层），中间件保留但改为 DEBUG 日志。

### crawlo/middleware/proxy.py (353 行)
- 结论：**保留，改造**。
- 问题：
  1. 动态 API 模式每次调用都 `aiohttp.ClientSession(TCPConnector(force_close=True))`（`:176-179`），`PROXY_API_TTL=0` 时等于每个请求新建一个会话。默认值应改为 >0，并复用会话。
  2. 降级副本写的是 `meta['dont_filter']=True`（`:351`），但调度器只读 `request.dont_filter` 属性（`task_scheduler.py:368`；全仓 grep `meta['dont_filter']` 只有这一处），**注释声称的 B1 修复实际无效** [已验证读码]。在 `retry_times==0` 时（没有启用 Retry，或者 Retry 已经把这个异常放过去）副本会被去重吞掉。
  3. 异常链降序执行，Retry(600) 排在 Proxy(250) 之前，所以 RetryMiddleware 只要接管就轮不到 ProxyMiddleware 做失败计数。代理失败只会在重试耗尽后才记一次，`PROXY_MAX_FAILED_ATTEMPTS=3` 实际需要约 3×(MAX_RETRY_TIMES+1) 次失败才会拉黑 [已验证读码]。
  4. 只有一个代理 API URL，单飞实现正确。
  5. 同时 import 了 aiohttp，代理中间件因此依赖 aiohttp。
- 方案：Retry 只决定"是否重试"，ProxyMiddleware 在 `process_exception`/`process_response` 里只做归因，不接管（返回 None）；把"换代理"作为 meta 提示（`meta['proxy_rotate']=True`）。

### crawlo/middleware/request_ignore.py (85 行)
- 结论：**合并到 Manager 的 IgnoreRequest 处理（直接计数，不再走事件）**。`create_instance` 每次被调用都会 subscribe 一次，**下载器有几个 Manager 就重复计数几次**（bug B5，[已验证] 2 个 Manager 时 `request_ignore_count=2`）。`process_exception` 永远返回 None，是死代码。`request_ignore_count/reason/{msg}` 和 `/domain/{netloc}` 的统计键数量没有上限。
- | `__init__/create_instance/request_ignore/process_exception` | 18-85 | 类公开 | 见上 | 类保留空壳（弃用期），计数改由 Manager 完成 |

### crawlo/middleware/file_middleware.py (296 行)
- 结论：**移到 pipelines（或 `contrib`），1.8 弃用这个中间件**。在 `process_response` 里同步写文件不是中间件该做的事。
- 问题 [已验证]：
  1. `response.headers.get('Content-Type', b'').decode('utf-8')`（`:123,150,174,193`）在所有内置下载器上都会抛 `AttributeError`，因为下载器返回的是 `dict(resp.headers)`，值是 str（`aiohttp_downloader.py:465`、`httpx_downloader.py:399`、`cffi_downloader.py:323`）。异常被 `except Exception` 吞掉后返回 None，结果**只要响应带 Content-Type 头，附件就永远不会落盘**。
  2. `_handle_duplicate_filename` 存在检查与写入之间的竞争（TOCTOU）。
  3. 模块顶层 import `aiofiles`，这是一个可选依赖。
  4. tests 零覆盖（grep `file_middleware` tests=0）。
  5. `__init__` 里 `os.makedirs` 有副作用。

### crawlo/middleware/priority.py (134 行)
- 结论：**保留，修正注释和数值**。
- 问题：
  1. `BUILTIN_MIDDLEWARE_PRIORITIES` 的注释写"请求预处理阶段（数值越小越先执行）"、"响应处理阶段（数值越大越先执行）"（`:97,106`），**与实际执行顺序以及同文件顶部的规则说明（`:8-12`）正好相反**。
  2. `CUSTOM_REQUEST=450 / CUSTOM_RESPONSE=550` 这两个名字没有意义：中间件的位置是同时作用于两条链的，450 在请求链上比 500 更晚执行。
  3. `to_dict()` 升序返回，无害。
  4. "与 default_settings.py 保持一致"的说法不成立：这里包含 Proxy(250) 和 File(550)，默认栈里没有。

### 文档一致性（排序/优先级）
- `docs/concepts/middleware-chain.md:84-100`：列出 `UserAgentMiddleware/ThrottleMiddleware/CloudflareMiddleware`（都不存在），配置键写成 `DOWNLOADER_MIDDLEWARES`（实际是 `MIDDLEWARES`），并有"Spider 中间件"一节（`:60-78`，框架没有 spider middleware）。
- 同一文件 `:199,216` 的伪代码写的是"请求按升序、响应按降序"，与 `:108-109` 和实际实现**相反**；伪代码还说"process_request 返回 Request 会重新调度"，实际实现返回 Request 后会走 `_handle_request_result`，可能递归也可能入队。
- `docs/concepts/middleware-reference.md:122-184` 描述了不存在的 `PriorityMiddleware`。
- 结论：代码语义（请求降序、响应升序、异常降序）与 Scrapy 一致，**以代码为准重写这两份文档**。

### crawlo/http/request.py (720 行)
- 职责：请求对象。
- 结论：**保留（frozen），修内部实现**。
- 构造成本 [已验证 v05.py]：无 meta 约 1.9µs，带小 meta 约 3.5µs，`copy()` 约 3.8µs，不是热点瓶颈。真正的问题在**正确性**。
- 

| 符号 | 行 | 公开 | 问题 | 方案 |
|---|---|---|---|---|
| `RequestPriority` | 24-57 | 是 | 用户值和内部存储值符号相反，同时暴露 `request.priority`（取反后的值）作为公开可写属性，造成两套标度：`RetryMiddleware` 必须写 `request.priority - retry_priority`（`retry.py:174`），用户 `request.priority = RequestPriority.HIGH`（docstring `:33` 示例）**会得到相反的效果**（直接写入内部值 100，即低优先级）[已验证读码] | 1.8：内部改名为 `_queue_priority`，`priority` 改为 property，getter/setter 都用用户标度；用开关 `REQUEST_PRIORITY_LEGACY_SIGN` 保留旧行为；队列只读 `_queue_priority` |
| `__slots__` | 67-91 | 否 | 缺 `__weakref__`；有 `use_dynamic_loader` 槽，但路由实际读的是 meta（`hybrid_downloader.py:174`），**这个属性在路由时被忽略**：`Request(url, use_dynamic_loader=True)` 不会走动态下载器 [已验证读码：构造时没有写 meta] | 构造时同步写 `meta['use_dynamic_loader']`，或让路由读属性 |
| `__init__` | 93-224 | 是 | ① meta 每次都深拷贝，并递归剥离 logger（`_safe_deepcopy_meta`）；② 把 `_callback_info` 写进用户 meta（`:162-168`），污染 meta，参与 `DUPEFILTER_INCLUDE_META` 时会变成指纹的一部分，还会被 to_dict 序列化；③ `timeout = meta.get('download_timeout', timeout)` 有两个来源；④ json_body 会把 GET 静默改成 POST；⑤ `_set_url` 拒绝 `file://`/`data:`，**并要求 http(s)**，所以 ftp 不支持，这是有意为之；⑥ params 用 `dict(parse_qsl)`，会丢失重复键（`a=1&a=2` 变成 `a=2`）（`:245`）[已验证读码] | meta 默认改为浅拷贝（Scrapy 同款），用开关 `REQUEST_META_DEEPCOPY=True` 保留旧行为；`_callback_info` 改为在序列化时计算；params 用 `parse_qsl` 列表合并 |
| `_add_params_to_url` | 226-268 | 否 | 见⑥ | `w3lib.url.add_or_replace_parameters` |
| `_safe_deepcopy_meta` | 270-328 | 否 | 每个请求都递归遍历一遍再 deepcopy，嵌套超过 50 层就抛错；列表里的 `None` 元素会被删掉（`:306`，原意是删 logger，副作用是 `[None, 1]` 变成 `[1]`）[已验证读码] | 见上 |
| `copy` | 330-362 | 是 | **`body=None` 导致 raw body 丢失（bug B1）**：原请求只用 `body=` 构造时，副本没有 body。重试、CF、代理副本因此都会把 POST 变成空 body；meta 被深拷贝两次（`deepcopy` 后又进 `_safe_deepcopy_meta`）；`_callback_info` 会被重新生成；URL 用 `_original_url` 重建，丢弃了 `escape_ajax` 之外的任何后续修改（没有 URL setter，所以影响不大） | 改为 `replace(**kwargs)` 风格（Scrapy）：在 json_body/form_data 为 None 时传原 body；meta 只拷贝一次 |
| `__copy__` | 364-376 | 否 | 浅拷贝共享 meta/headers 引用，已有文档说明 | 无问题 |
| `to_dict` | 378-411 | 是 | ① 把 bytes body 用 `utf-8 errors=replace` 解码，**二进制 body 损坏**（[已验证] `b'\xff\xfe\x00'` 变成 `b'\xef\xbf\xbd...'`）；② callback/errback 不在字典里，只能靠 meta 里的 `_callback_info`（只有方法名），**errback 在 redis 队列中丢失**（`request_serializer.py:86-91` 只恢复 callback）；③ 与 `utils/request/request.py: request_to_dict`（checkpoint 用，保存 `_errback` 路径）是两套格式 | 统一一套：body 用 base64（或保留 bytes，由 msgpack 处理），callback/errback 存方法名；`request_to_dict` 委托给 `Request.to_dict` |
| `from_dict` | 413-456 | 是 | 依赖上面的格式；同时传入 body 和 json_body 时 json 优先，可以接受 | 见上 |
| `get/post` | 458-490 | 是 | 无问题 | — |
| `set_meta/add_header(s)/set_proxy/set_timeout/add_flag/remove_flag` | 492-585 | 是 | 无问题（链式调用 API 面偏大，但已 frozen）| — |
| `set_dynamic_loader` | 587-601 | 是 | `options` 参数被忽略 | 写进 meta 或弃用该参数 |
| `set_protocol_loader` | 603-613 | 是 | 无问题 | — |
| `_set_url` | 615-645 | 否 | 每次构造都跑 `safe_url_string` + `escape_ajax`（Google 已在 2015 年弃用 AJAX 爬取方案，`_escaped_fragment_` 改写会改变 URL）| `escape_ajax` 改为可选（`AJAXCRAWL_ENABLED`，默认关闭需要开关，因为会改变指纹）|
| `url/meta` property | 647-665 | 是 | 没有 `url` setter；Scrapy 是 `replace(url=)` | 无问题 |
| `__str__/__repr__/__lt__` | 667-683 | 是 | `__lt__` 只比较 priority，同优先级时 heapq 不稳定（队列层可能已加计数器）[疑似] | — |
| `escape_ajax` | 685-721 | 否 | 见上 | — |
- 调用方：crawlo 21 个文件、tests 35 个文件。

### crawlo/http/response.py (716 行)
- 结论：**保留（frozen），重写选择器路径**。
- 

| 符号 | 行 | 公开 | 问题 | 方案 |
|---|---|---|---|---|
| `_SELECTOR_EXECUTOR` / `_get_selector_executor` / `_shutdown_selector_executor` | 43-62 | 否 | [已验证 v05_sel.py] 走线程池的 xpath 约 114µs，直接调用约 96µs：每次多约 20µs，**仍然阻塞事件循环**（调用方在 `future.result` 上等待），没有带来任何并发；超时后返回空列表，**静默丢数据**，而线程里的任务还在继续跑；lxml 树被多个线程访问 | 删除线程池，直接调用 parsel；需要防护的话，在调用方用 `asyncio.to_thread` 包住整个回调，或者提供 `await response.axpath()` |
| `Response.__init__` | 81-133 | 是 | ① **eager 编码检测**：[已验证] 没有 charset 头时约 7.4µs，有头时约 0.9µs，代价不大，但应在首次访问 `.encoding/.text` 时再算；② 超过 100MB 抛 ValueError，此时下载已经完成，内存早已占用（应在下载器层按 `DOWNLOAD_MAXSIZE` 截断）；③ 4 个状态布尔字段是冗余的 | `encoding` 改为 cached_property |
| `from_text/from_json` | 135-180 | 是 | 无问题 | — |
| `_determine_encoding/text` | 184-232 | 否/是 | 无问题 | 懒计算 |
| `is_success/...` | 236-274 | 是 | 无问题 | 改为基于 `status` 直接计算 |
| `content_type/content_length` | 278-297 | 是 | `int(length)` 遇到非法头会抛错 | try/except |
| `json` | 301-320 | 是 | `default` 为 falsy（如 `0`）时仍可返回；`null` 结果不会被缓存 | 无大问题 |
| `urljoin` | 324-334 | 是 | 不考虑 `<base href>` | 可接受 |
| `_selector` | 338-348 | 否 | `Selector(self.text)` 没有传 `base_url`，对非 HTML 内容也一样 | `Selector(text=..., base_url=self.url)` |
| `xpath/css` | 350-411 | 是 | `css` 每次都 `HTMLTranslator()` 新建实例做翻译（约 65µs/次，[已验证] css 181µs vs xpath 114µs），没有用 parsel 内置的缓存翻译；翻译失败时把 CSS 当 XPath 执行 | `self._selector.css(query)` |
| `_is_xpath/_get_elements/_extract_text` | 415-455 | 否 | 以 `(` 或 `.//` 之外的形式（例如 `(//a)[1]`）开头的 XPath 会被当成 CSS | 判断加入 `(` |
| `get/getall/attr/attrs/get_outer/getall_outer` | 457-595 | 是 | `get()` 语义是"元素全部文本拼接"，与 parsel 的 `.get()`（返回 outer HTML）**同名但语义不同**；[已验证] `get()` 约 520µs，每个元素都要额外跑一次 `.//text()`；所有异常都被吞掉 | API frozen 不动，文档说明差异；实现上去掉逐元素 xpath |
| `re_findone/re_search/re_findall/re_css` | 599-667 | 是 | 每次调用都传 pattern 字符串（`helper` 里有没有缓存编译结果未核实）[疑似] | — |
| `get_cookies` | 671-679 | 是 | `headers.get("Set-Cookie")` 区分大小写，`dict(resp.headers)` 会把多个 Set-Cookie 合并或丢失（aiohttp 的 CIMultiDict 转 dict 后**只保留一个**）[疑似，需在下载器侧验证] | 下载器保留多值头 |
| `follow` | 683-703 | 是 | 不继承 meta/headers，可以接受 | — |
| `meta` | 705-713 | 是 | 无问题 | — |
| `__str__` | 715 | 是 | 没有 `__repr__` | 加上 |
- API 面：14 个便捷方法 + 4 个 re 方法 + 自适应方法，已 frozen，1.8 只能做内部收缩。建议把实现集中到一个 `_query(query, kind)` 中。

### crawlo/http/response_adaptive.py (320 行)
- 结论：**拆分**：存储和匹配移到 `utils/adaptive_selector`（已存在），Response 上只保留薄方法；类级全局状态改为按 crawler 注入。
- 问题 [已验证 v05.py]：
  1. `find_similar` 使用 `self.selector`（`:312`），而 Response 上**没有这个属性**，只有 `_selector`。所以只要有指纹，调用就必然抛 `AttributeError`（bug B6）。
  2. `_handle_adaptive_result` 调用 `_is_adaptive_enabled()` 时**不传 settings**，`ADAPTIVE_STORAGE_BACKEND/SQLITE_PATH/SIMILARITY_THRESHOLD/MAX_FINGERPRINT_ELEMENTS`（`default_settings.py:816-819`）**全部不生效**，固定使用 sqlite、cwd 下的 `adaptive_fingerprints.db`、阈值 0。
  3. `configure_adaptive` 不设置 `_adaptive_config_key`，第一次 adaptive 查询就会重建存储，**覆盖用户的手动配置**（[已验证] `configure_adaptive kept: False`）。
  4. 警告文案提到 `ADAPTIVE_SELECTOR_ENABLED`，该设置不存在。
  5. 只要 sqlite 能打开，adaptive 就"启用"，并在 cwd 创建 db 文件。
  6. 类级状态在多 crawler 之间共享；`atexit` 注册。
- | 全部 9 个方法 | 39-320 | `find_similar/configure_adaptive/cleanup_adaptive` 视为公开（通过 Response 暴露）| 见上 | Crawler 构建时调用 `Response.configure_adaptive(settings)`，或注入 `AdaptiveService` |

### crawlo/http/exceptions.py (80 行)
- 结论：**保留**。`RetryError` 零使用（grep 只有定义处）。`DownloadError` 被 retry 使用。建议新增 `HttpError(IgnoreRequestError)`（携带 response），供 ResponseFilter 使用。`IgnoreRequestError.__str__` 加了前缀，导致 `request_ignore.py:57` 改用 `.msg`，没有问题。
- `http.response -> http.exceptions`、`middleware.retry -> http.exceptions` 是 import-linter 豁免。原因是 http 不属于任何层（layers 列表里没有 `crawlo.http`）。**建议把 `crawlo.http` 放到 `items` 同层（queue|filters|items|http…）**，豁免可以直接删除。

### crawlo/http/__init__.py (21 行)
- 结论：保留，无问题。注意 `crawlo.http` 导入 response 时会带入 parsel、lxml、`crawlo.utils.encoding`，导入成本较重 [疑似]。

### crawlo/spider/spider.py (569 行)
- 结论：**保留（frozen），删掉死路径**。
- 

| 符号 | 行 | 公开 | 问题 | 方案 |
|---|---|---|---|---|
| `SpiderMeta.__new__` | 60-108 | 是 | ① 要求**每个**子类在自身 namespace 定义 `name`（`:72`），**无法定义不带 name 的中间基类**（[已验证] 抛 AttributeError），用户只能给基类起一个假名字，结果被注册成一个"爬虫"；② `except` 分支里调用的 `get_logger` 可能未绑定（`:106`，`from` 导入失败时会 NameError）；③ 类定义即注册到全局，带来测试污染和 import 副作用 | 允许 `name` 缺失或继承：缺失时不注册；或支持 `abstract = True` |
| `Spider.__init__` | 160-192 | 是 | `start_urls` 等在实例上设默认值，没问题；`**kwargs` 原样 setattr | 无问题 |
| `logger` | 194-206 | 是 | 无问题 | — |
| `create_instance` | 208-229 | 是 | **框架不使用它**：`Crawler._create_spider` 直接 `self._spider_cls()`（`crawler/_crawler.py:275`）。它设置的 `_pending_settings` 由 `apply_pending_settings` 消费，而后者全仓零调用（grep），**死路径** | 1.8 标记弃用；或者让 Crawler 统一走 `create_instance` |
| `apply_pending_settings` | 231-239 | 是 | 死代码 | 弃用 |
| `start_requests` | 241-296 | 是 | 调用 `_is_distributed_mode()` 只是为了打日志，并且日志内容（"单机模式，禁用请求去重"）与实际行为（`dont_filter=False`，总是去重）**矛盾**；每个请求都带 `meta={'spider_name'}`，增加一次深拷贝；`_is_allowed_domain` 与 Offsite 重复；`start_url`（单数）是隐式兼容；`batch_size` 只打日志，**没有任何批量效果** | 简化为 `for url in start_urls: yield Request(url, callback=self.parse)`；域名过滤交给 Offsite |
| `_get_batch_size` | 298-318 | 否 | 只影响日志，`SPIDER_BATCH_SIZE` 设置没有作用 | 删除 |
| `_is_distributed_mode` | 320-354 | 否 | 第 4 种"是否分布式"判定（其他几处在 core/cluster）[疑似] | 改为读 `crawler.is_distributed` |
| `_is_allowed_domain` | 356-378 | 否 | 与 offsite 重复 | 共用 `host_matches` |
| `parse` | 380-399 | 是 | 无问题 | — |
| `spider_opened/spider_closed` | 401-421 | 是 | 无问题 | — |
| `set_custom_setting` | 429-450 | 是 | **修改的是类属性 dict**（[已验证] `S.custom_settings` 被污染）；运行期调用 `crawler.settings.set`，此时组件已经构建完，新值不会生效 | 先 copy-on-write 拷贝成实例 dict；文档说明只在构造前有效 |
| `get_custom_setting` | 452-465 | 是 | 无问题 | — |
| `get_spider_info` | 467-494 | 是 | `hasattr(self,'logger')` 会触发 logger 创建 | 无大问题 |
| `make_request` | 496-514 | 是 | 用户在 kwargs 中传 `meta` 会抛 TypeError（重复关键字）[已验证读码] | 合并 meta |
| `create_spider_from_template` | 519-566 | 是 | 默认 parse 读 `response.title`，Response 上没有这个属性，永远得到 'N/A' | 改为 `response.css('title::text').get()` |
- custom_settings 处理路径（**3 条**）：`crawler/_process.py:353-359`（CrawlerProcess 合并，项目 < custom < crawl(settings)）、`project.py:29-55 merge_settings`（`crawlo/` 内无调用方，只有 tests 使用）、`Spider.create_instance` + `apply_pending_settings`（死代码）。结论：只保留 `_process` 一条；其余两条弃用。
- start_requests 变体：由 `core/engine_helpers.py:358-414 resolve_start_requests` 统一处理（同步/异步生成器、协程、列表、单值），这部分实现合理。

### crawlo/spider/registry.py (287 行)
- 结论：**简化**：代理 + ctx + fallback + 回调 + `_SPIDER_CONFLICTS` 构成三层间接，引入了 `spider.registry -> core.application` 这个 import-linter 豁免（向上依赖）。爬虫注册表本质上就是进程级"name→class"映射，**不需要放进 ApplicationContext**。
- 

| 符号 | 行 | 公开 | 问题 | 方案 |
|---|---|---|---|---|
| `_SPIDER_CONFLICTS` | 22 | 否 | 全局 | 保留 |
| `_SpiderRegistryProxy` 全部方法 | 24-161 | 否（`_DEFAULT_SPIDER_REGISTRY` 被 spider.py 重导出）| 每次访问都 import 并调用 `get_global_context`；`__eq__` 有定义但没有 `__hash__`（会被置为 None，无害）；重复的注释块 `:164-168` | 改成模块级普通 dict；ctx 需要的话由 ctx 引用这个 dict |
| `get_global_spider_registry` | 171-186 | 是 | **返回副本**，会创建 ctx | 保持副本语义；去掉 ctx |
| `get_spider_by_name` | 189-207 | 是 | 冲突时抛 Ambiguous；而 `SpiderResolver` **不走这里**，所以冲突检测对 CLI 和 Process 无效 [已验证读码：resolver 使用 `registry[name]`] | resolver 改为调用 `get_spider_by_name` |
| `get_all_spider_classes/get_spider_names/is_spider_registered/unregister_spider/register_spider/reset_spider_registry` | 210-286 | 是 | `register_spider` 不在 `spider/__init__.__all__` 中，但 api-surface 也没列（已在 exceptions 文案里引导用户使用）| 加进 `__all__` |

### crawlo/spider/loader.py (217 行)
- 结论：**合并到 resolver（单一发现路径），类名保留**。`SpiderLoader` 自己维护一份 `_spiders` dict，与全局注册表互不同步。`_discover_default_modules` 依赖 cwd 下的 `spiders/` 目录。`_load_spiders_from_package` 只扫描一层 `*.py`，不递归。
- `SpiderLoaderProtocol`（`:17-44`）：不在 api-surface 中，也不在 `__init__` 导出，`crawlo/`、tests、docs 里零引用（grep）。**删除（不需要弃用期）**。
- `ISpiderLoader`（interfaces.py）：Protocol 上用了 `@abstractmethod`，`SpiderLoader` 显式继承了 Protocol。可以保留，但没有第二个实现。
- 调用方：`SpiderLoader` 在 crawlo 内没有直接使用方（grep 只有 `spider/__init__`），tests 有 3 个文件。

### crawlo/spider/resolver.py (129 行)
- 结论：**修复后作为唯一解析入口**。
- **bug B7 [已验证 v05_res.py]**：`registry = get_global_spider_registry()` 得到的是**副本**（`registry.py:186`）。步骤 2 和 3 import 模块后触发的注册写入的是真正的注册表，但 `if spider_name in registry` 检查的是旧副本，所以**永远查不到**。最终报 "not found"，而注册表里其实已经有了。步骤 4 把结果写进副本，侥幸可用。实际使用中多数路径能工作，是因为 `process_utils.auto_discover` 提前导入过模块 [疑似]。
- | `resolve_spider_class/_import_modules/_auto_discover_spiders/_try_direct_import` | 18-129 | 类公开 | 见上 | 每一步之后重新调用 `get_spider_by_name` |

### crawlo/spider/discovery.py (85 行)
- 结论：**保留，并入 resolver 模块**。类级可变全局状态（`_discovery_errors` 列表无限增长）。`reset` 只是 `clear` 的别名。
- 调用方：`utils/concurrency/process_utils.py:151-250`、resolver。

### crawlo/spider/stats.py (92 行)
- 结论：**弃用（1.8）→ 2.0 删除**。`SpiderStatsTracker` 在 api-surface 中是 frozen，但 `crawlo/` 内零使用（grep：只有重导出）。tests 有 2 个文件，仅供 `api_signatures_baseline.json` 使用。功能与 StatsCollector 重复。

### crawlo/spider/interfaces.py (77 行) / exceptions.py (64 行) / __init__.py (62 行)
- interfaces：见 loader。exceptions：保留；`SpiderTypeError/SpiderCreationError` 的使用方未核实 [疑似]。`__init__`：保留；`loader` 和 `resolver` 在包 import 时就被导入，进而导入 `settings.setting_manager`，因此 `import crawlo.spider` 会拉起 settings 层，可以接受（层级更低）。

### crawlo/items/item.py (121 行)
- 结论：**保留，修复热路径**。
- 

| 符号 | 行 | 公开 | 问题 | 方案 |
|---|---|---|---|---|
| `Item.__init__` | 25-43 | 是 | 默认值直接引用 `Field.default`，**可变默认值在实例间共享**（bug B8，[已验证] `Field(default=[])` 被所有实例共用）| `copy.copy(default)` 或支持 `default_factory` |
| `__getitem__/__delitem__/__iter__/__len__` | 45-113 | 是 | 无问题 | — |
| `__setitem__` | 48-74 | 是 | 已经在 `_dynamic_fields` 里的动态字段，每次赋值仍会新建 `Field()`（`:50-54`，因为只检查了 `FIELDS`）；校验失败时重新包装异常，丢掉了原类型的自定义参数（`type(e)(detailed)`）| 先查 `_dynamic_fields` |
| `__setattr__` | 79-84 | 是 | 无问题 | — |
| `__getattr__` / `__getattribute__` | 86-102 | 是 | **每一次属性访问**（包括内部的 `self._values`）都要先查一次 `FIELDS`，`MutableMapping` 的方法都受影响 [已验证读码]，开销翻倍 | 去掉 `__getattribute__`，改成只在 `__getattr__` 中报错（字段名不会是真实属性，所以会落到 `__getattr__`）；需要注意，字段名与方法名冲突（例如 `copy`、`keys`）时行为会改变，作为内部实现调整处理 |
| `__repr__` | 104-107 | 是 | `pformat` 开销大，pipeline 日志里频繁调用 | — |
| `to_dict/copy` | 115-121 | 是 | 无问题 | — |
- `allow_dynamic=True` 是默认值，所以 Field 校验基本是"可选"的，可以接受。

### crawlo/items/fields.py (65 行)
- 结论：**保留**。`validate` 把空字符串替换为 default（`:40-44`，[已验证] `''` 变成 `'N/A'`），这种语义出人意料但已经是既有行为，写进文档。`default=None` 时无法表达"默认值就是 None"。可以加 `default_factory`。

### crawlo/items/base.py (50 行)
- 结论：**保留**。`ABCMeta` 基类没有用到任何 abstractmethod，只增加了 isinstance 开销，可以改为 `type`（需要确认没有用户依赖 `register`）[疑似]。只合并直接父类的 `FIELDS`，多继承时 MRO 顺序与 `bases` 顺序一致，可以接受。

### crawlo/items/exceptions.py (71 行) / __init__.py (23 行)
- 保留。`ItemValidationError` 在 `crawlo/` 内零 raise（Field 抛的是 ValueError/TypeError）[已验证 grep]，应让 `Field.validate` 抛 `ItemValidationError(ValueError)` 子类，以保持兼容。

## 跨文件问题

- **X1 每个下载器实例各建一个 MiddlewareManager** [已验证]：`DownloaderBase.open`（`downloader/__init__.py:143`）。默认的 HybridDownloader 会建一个，它的 protocol 子下载器 `open()`（`hybrid_downloader.py:96,249`）又建一个，浏览器子下载器懒加载时再建一个。只有 hybrid 那个真正被使用，其余的白白实例化了所有中间件：重复读配置，CF 打 init 日志，`FileMiddleware` 执行 `makedirs`，`RequestIgnoreMiddleware` **重复订阅导致计数翻倍**（脚本 v05_sub.py 实测 2 个 Manager 时计数为 2）。方案：Crawler 只建一个 Manager；子下载器只实现 `download()`。
- **X2 状态码策略散落在 4 处**：retry（`RETRY_HTTP_CODES/IGNORE_HTTP_CODES`）、filter（`ALLOWED/DENIED_RESPONSE_CODES`）、CF（`CHALLENGE_STATUS_CODES`）、proxy（`PROXY_BAN_STATUS_CODES`），再加上 `ResponseCodeMiddleware` 和 Manager 两处统计。
- **X3 重新调度语义有 4 种，彼此不一致**：Retry 递归、CF 入队（被去重）、Proxy 写 `meta['dont_filter']`（无效）、文档说"重新调度"。统一为"返回 Request ⇒ `dont_filter=True` 入队"（带 `retry_at` 延迟），老行为用开关保留。
- **X4 域名匹配实现 3 份**：`offsite.py:59-69`（regex）、`spider.py:356-378`、`loader.py:207-211`；再加上 `download_delay` 的通配逻辑（有 bug）。
- **X5 动态路由配置两套**：`DYNAMIC_RENDER_*` vs `HYBRID_DYNAMIC_*`，另有 `Request.use_dynamic_loader` 属性（被路由忽略）、`meta['use_dynamic_loader']`、`meta['dynamic_downloader_type']`（由 CF 设置）。
- **X6 序列化格式两套**：`Request.to_dict/from_dict`（队列使用，丢 errback，二进制 body 损坏）vs `utils/request/request.py: request_to_dict/request_from_dict`（checkpoint 使用，保留 `_errback` 路径）。
- **X7 import-linter 豁免**（本切片相关，pyproject `[tool.importlinter]`）：`middleware.interfaces -> crawler`（删除文件即可消除）、`middleware.middleware_manager -> crawlo`/`-> crawlo.project`（`common_call` 应移到 `utils`）、`middleware.retry -> http.exceptions` 和 `http.response -> http.exceptions`（把 http 放进分层即可消除）、`spider.registry -> core.application`（注册表去 ctx 化）、`spider.spider -> crawler` 和 `-> http.response`（只在 TYPE_CHECKING 下导入，可改为 `if TYPE_CHECKING`，已经是这样，可能是 linter 配置未区分 TYPE_CHECKING 导入）、`spider.loader -> spider.interfaces`（同包内部，奇怪）。
- **X8 日志噪音**：Offsite 被过滤时会产生 INFO + Manager ERROR + Engine ERROR（带堆栈）三条日志；Retry 每次打 INFO；Proxy 每次分配都打 INFO（`proxy.py:295`）。
- **X9 统计键数量没有上限**：`offsite_request_count/{host}`、`request_ignore_count/domain/{netloc}`、`request_ignore_count/reason/{msg}`、`download_error/{ExcName}`（这一项还算有界）。
- **X10 文档与代码不一致**：见"文档一致性"一节和 `priority.py` 的注释。

## 目标设计

1. **`MiddlewareManager`（单实例，由 Crawler 构建并注入下载器）**：
   - `download(request) -> Response | Rescheduled`，失败时抛异常。
   - 链顺序不变。
   - `process_response` 抛 `IgnoreRequestError`/`HttpError` 时：停止后续链，抛给 engine，engine 识别 `IgnoreRequestError` 后**只调用 errback**，不记 ERROR，计入 `request_ignore_count`。
   - 中间件返回 Request 时一律走 `engine.enqueue_request(req)`（强制 `dont_filter=True`），不在 Manager 内部递归或 sleep。
   - 开关：`MIDDLEWARE_RESPONSE_IGNORE_LEGACY=True`（1.8 默认，保持旧的吞掉行为并发 DeprecationWarning）、`RETRY_INLINE=True`（1.8 默认保留递归，可设为 False 改走延迟重排队）。
2. **延迟重排队**：调度器增加 `enqueue_request(req, not_before=ts)`（内存实现：小顶堆 + 定时器；Redis 实现：ZSET 的 score 存 ts）。Retry 和 per-domain 节流共用这个机制，**等待期间不占槽位**。
3. **per-domain limiter 下沉到调度出队**，代替 `DownloadDelayMiddleware`（中间件保留为 no-op，`DOWNLOAD_DELAY*` 设置迁移过去）。这样能满足 1.8"一个并发限制器"的目标。
4. **默认中间件栈瘦身**：`Offsite`、`DefaultHeader`、`Retry`、`ResponseFilter`（以及可选的 Proxy）。`RequestIgnore` 和 `ResponseCode` 的计数并入 Manager；`DynamicRender` 并入 Hybrid 路由；`CloudflareBypass` 改为按需启用（或在 Hybrid 存在浏览器下载器时才自动加入）；`File` 移到 pipeline。所有类名保留（弃用期内是空壳或薄封装，访问时发 DeprecationWarning）。
5. **Request**：`priority` 改成用户标度的 property，内部用 `_queue_priority`；meta 改为浅拷贝（开关保留深拷贝）；`copy()` 保留 body；`replace(**kw)`；`to_dict` 用统一格式（body 存 bytes，callback/errback 存方法名），`request_to_dict` 委托给它；`_callback_info` 不再写进 meta；`use_dynamic_loader` 属性和 meta 同步。
6. **Response**：去掉线程池（`xpath(timeout=)` 参数保留但忽略并警告）；`css` 直接调用 parsel；`encoding` 懒计算；adaptive 改为由 Crawler 注入配置（settings 生效），修复 `find_similar`。
7. **Spider**：注册表改为普通模块 dict + 冲突表（去掉 ctx 代理）；`SpiderResolver` 作为唯一解析入口，内部走 `get_spider_by_name`；`SpiderMeta` 允许不带 name 的抽象基类；custom_settings 只走 `_process._merge_settings` 一条路径；`create_instance/apply_pending_settings/SpiderStatsTracker` 进入弃用。
8. **分层**：把 `crawlo.http` 放进 `queue|filters|items|...` 这一层；`common_call` 移到 `crawlo.utils`；删除 `middleware/interfaces.py`。本切片相关的 7 条 import-linter 豁免可以清零。

## 工作项

| ID | 内容 | 文件 | 风险 | 工作量 | 兼容策略 | 验证 |
|---|---|---|---|---|---|---|
| W1 | `Request.copy()` 保留 raw body（B1） | http/request.py | 低 | S | 纯修复 | 单测：POST raw/dict body 的 copy 和重试 |
| W2 | 重新入队的 Request 强制 `dont_filter=True`；Proxy 改为设置属性（B2） | middleware_manager.py, proxy.py, cloudflare_bypass.py | 低 | S | 纯修复 | 集成测试：CF 503 后副本被调度 |
| W3 | 删除 `MAX_RETRY_DEPTH` 硬上限，或改为 `MAX_RETRY_TIMES+1`（B3） | middleware_manager.py | 低 | S | 纯修复 | MAX_RETRY_TIMES=7 的单测 |
| W4 | 删除 `except KeyError` 改写（B4） | middleware_manager.py | 低 | S | 纯修复 | 单测 |
| W5 | Crawler 只建一个 MiddlewareManager，子下载器不建（B5/X1） | downloader/__init__.py, hybrid_downloader.py, crawler | 中 | M | `DownloaderBase.middleware` 属性保留并指向共享实例 | 统计计数测试；hybrid 测试 |
| W6 | 修复 `find_similar`；adaptive 读取 settings；`configure_adaptive` 设置 key（B6） | http/response_adaptive.py | 低 | S | 纯修复 | 单测 |
| W7 | SpiderResolver 不再使用陈旧副本（B7） | spider/resolver.py | 低 | S | 纯修复 | v05_res.py 改写成测试 |
| W8 | Field 默认值拷贝 + `default_factory`；动态字段不重复创建（B8） | items/item.py, fields.py | 低 | S | 纯新增 | 单测 |
| W9 | IgnoreRequest/HttpError 语义：交给 errback、不调 callback、不记 ERROR；`RESPONSE_FILTER_LEGACY_PASSTHROUGH` 开关 + 弃用警告；支持 `handle_httpstatus_list` | middleware_manager.py, response_filter.py, http/exceptions.py, core/engine.py | 高（行为变化）| M | 默认保留旧行为，1.8 发警告，2.0 翻转 | arch 顺序契约测试 + 新增 404/503 路由测试 |
| W10 | 延迟重排队（`not_before`）+ `RETRY_INLINE` 开关 | core/scheduling, queue backends, retry.py, manager | 高 | L | 开关默认 True（旧行为）| 吞吐基准：重试期间槽位利用率 |
| W11 | per-domain limiter 下沉到调度层；DownloadDelay 改为薄封装；修复通配和并发预约 | download_delay.py, core/scheduling | 高 | L | 设置键不变 | 并发下间隔测试 |
| W12 | Retry：代理策略剥离、`reason` 判定修复、退避只由一处负责；重试异常改由下载器包装为 `DownloadError` | retry.py, proxy.py, downloaders | 中 | M | 设置键不变 | 单测 |
| W13 | Response 去掉线程池、css 直接用 parsel、encoding 懒计算 | http/response.py | 中 | M | `timeout` 参数保留 | 基准测试 + 现有 29 个测试文件 |
| W14 | Request priority 改为 property 统一标度 + `REQUEST_PRIORITY_LEGACY_SIGN` 开关 | request.py, retry.py, queue | 中 | M | 开关 | 队列顺序测试 |
| W15 | meta 改浅拷贝（开关 `REQUEST_META_DEEPCOPY`）、`_callback_info` 移出 meta、params 保留多值 | request.py, request_serializer.py | 中 | M | 开关 | 序列化往返测试 |
| W16 | 统一 to_dict 格式（bytes body、errback）；`request_to_dict` 委托 | request.py, utils/request/request.py, redis backends | 中 | M | `from_dict` 兼容读旧格式 | Redis 往返测试 |
| W17 | 默认栈瘦身：DynamicRender 并入 Hybrid、RequestIgnore/ResponseCode 并入 Manager、CF 改为按需、File 移到 pipeline（类保留并发弃用警告） | middleware/*, default_settings.py | 中 | M | 类保留，`MIDDLEWARES` 中出现时发警告 | e2e |
| W18 | 注册表去 ctx 化；`SpiderMeta` 允许抽象基类；custom_settings 收敛为一条路径；`create_instance/apply_pending_settings/SpiderStatsTracker` 弃用；修复 `set_custom_setting` | spider/* | 中 | M | 弃用警告 | tests/unit/test_spider_* |
| W19 | 删除 `middleware/interfaces.py`、`SpiderLoaderProtocol`；`common_call` 移到 utils；http 进入分层，清理豁免 | 多处, pyproject | 低 | S | 均不在 api-surface 中 | `lint-imports` |
| W20 | 重写 middleware-chain.md / middleware-reference.md / priority.py 注释 | docs, priority.py | 低 | S | — | 文档评审 |
| W21 | FileMiddleware 修复 str header（如果短期内不迁移） | file_middleware.py | 低 | S | 纯修复 | 新增测试（目前覆盖为 0）|

建议顺序：W1–W8（纯修复，可以放进 1.7.x）→ W19/W20 → W5 → W9/W12 → W13–W16 → W10/W11（与 core 切片的并发限制器合并设计）→ W17/W18。

## 发现的 bug

| ID | 位置 | 场景 | 复现 |
|---|---|---|---|
| B1 | `http/request.py:339-362`（`copy` 传入 `body=None`） | 用 `body=b'...'` 或 `body={...}` 构造的 POST，在重试、CF 副本、代理降级时发出的是**空 body** | **已复现**（v05.py：`b'raw-bytes' -> None`） |
| B2 | `middleware_manager.py:330-333` + `cloudflare_bypass.py:304-313` + `task_scheduler.py:368` | CF 挑战页触发绕过 → 副本 `dont_filter=False`、URL 相同 → 被调度器去重丢弃；原请求带 rescheduled 标记静默结束，**callback 和 errback 都不调用**，数据静默丢失 | **已复现**入队时 `dont_filter=False`（v05_mm.py）；去重环节读码确认 |
| B2b | `proxy.py:351` | 降级副本写入的是 `meta['dont_filter']`，调度器不读 meta → 同样被去重（在未启用 Retry 或 `retry_times==0` 时） | 读码确认 |
| B3 | `middleware_manager.py:47,307-313` | `MAX_RETRY_TIMES>5` 时第 6 次重试抛 `RuntimeError("Maximum retry depth")` 交给 errback，并已白白 sleep 31s | **已复现**（MAX_RETRY_TIMES=7） |
| B4 | `middleware_manager.py:272-273` | 任何中间件或下载器内部的 KeyError 都会被报告成 "get is not supported"，且跳过重试 | 读码确认 |
| B5 | `downloader/__init__.py:143` + `hybrid_downloader.py:96` + `request_ignore.py:40` | 默认 Hybrid 栈下 `request_ignore_count` 等事件计数翻倍 | **已复现**（v05_sub.py，2 个 Manager → 计数 2） |
| B6 | `response_adaptive.py:312` | `response.find_similar(id)` 在指纹存在时抛 `AttributeError: 'Response' object has no attribute 'selector'` | **已复现**（`hasattr(resp,'selector') == False`） |
| B6b | `response_adaptive.py:230,238,294`（不传 settings）；`:118-133`（不设置 key） | `ADAPTIVE_*` 设置全部无效；`configure_adaptive()` 在第一次 adaptive 查询时被覆盖 | **已复现**（`configure_adaptive kept: False`） |
| B7 | `spider/resolver.py:55-72` | `CrawlerProcess.crawl('name')` 依赖 spider_modules 导入时，检查的是陈旧副本，报 not found，而注册表里其实已有该爬虫 | **已复现**（v05_res.py） |
| B8 | `items/item.py:37-39` | `Field(default=[])` / `{}` 被所有 Item 实例共享，跨 Item 数据串扰 | **已复现** |
| B9 | `spider/spider.py:440-443` | `set_custom_setting` 修改的是类级 `custom_settings`，影响同类后续实例和其他 crawler | **已复现** |
| B10 | `response_filter` 链路（`middleware_manager.py:211-216`） | 404/410/重试耗尽的 503 进入 callback（已知问题，确认） | **已复现** |
| B11 | `file_middleware.py:123,150,174,193` | 下载器返回的 header 是 str，`.decode` 抛错后被吞，带 Content-Type 的附件永远不落盘 | 读码 + `str.decode` 实测 AttributeError；下载器 `dict(resp.headers)` 已确认 |
| B12 | `retry.py:109,143` | `reason="response code 503"`，`isdigit()` 永远为 False → HTTP 错误重试时总是清掉代理，`proxy_switch_threshold` 逻辑失效 | 读码确认 |
| B13 | `download_delay.py:118` | `'*.example.com'` 会匹配 `badexample.com` | 读码确认 |
| B14 | `download_delay.py:140-168` | 并发下同域名多个协程读到同一 `last_time`，同时放行，间隔失效 | 读码确认（未压测） |
| B15 | `dynamic_render_middleware.py:180,200` | URL 模式命中后把整个域名缓存为 dynamic，同域名其他 URL 也会走浏览器 | 读码确认 |
| B16 | `http/request.py:156` + docstring `:33` | `request.priority = RequestPriority.HIGH` 写入内部值后**反而变成低优先级** | 读码确认 |
| B17 | `http/request.py:116,179` vs `hybrid_downloader.py:174` | `Request(url, use_dynamic_loader=True)` 不会路由到动态下载器（只有 meta 生效） | 读码确认 |
| B18 | `http/request.py:394` | 二进制 body 经 `to_dict/from_dict`（Redis 队列）后损坏 | **已复现** |
| B19 | `utils/request/request_serializer.py:86-91` + `request.py:378-411` | Redis 队列中的请求丢失 errback | 读码确认 |
| B20 | `middleware_manager.py:229-230` | `process_exception` 返回 truthy 非 Request 值时，结果变成 "Downloader returned empty response" 的 RuntimeError 交给 errback | 读码确认 |
| B21 | `response.py:369-374` | xpath 超过 5s 时返回空列表，静默丢数据（大文档时可能发生） | 读码确认 |
| B22 | `spider/spider.py:350-352` | 单机模式下日志写"禁用请求去重"，而实际一直在去重 | 读码确认 |
| B23 | `spider/spider.py:509-514` | `make_request(url, meta={...})` 因重复的 meta 关键字抛 TypeError | 读码确认 |
