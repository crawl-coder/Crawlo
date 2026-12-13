# 下载器能力表

<!-- 本文件由 scripts/gen_downloader_doc.py 根据各下载器类的 capabilities 声明生成，请勿手工编辑 -->

内置下载器及其声明的能力（`DownloaderBase.capabilities`）。`DOWNLOAD_HTTP2=True` 或
`meta['http2']=True` 时，`HybridDownloader` 把协议请求路由到声明了 `http2` 的下载器；
非 Hybrid 的下载器不支持 HTTP/2 时启动报错。选型建议见[下载器选择与使用指南](../guides/downloader-guide.md)。

| 下载器 | 短名称 | 类别 | HTTP/2 | TLS 指纹 | JavaScript | 安装 |
|---|---|---|---|---|---|---|
| `AioHttpDownloader` | `aiohttp` | 协议 | — | — | — | 随 crawlo 安装 |
| `HttpXDownloader` | `httpx` | 协议 | ✓\* | — | — | 随 crawlo 安装 |
| `CurlCffiDownloader` | `curl_cffi` / `cffi` | 协议 | ✓ | ✓ | — | 随 crawlo 安装 |
| `DrissionPageDownloader` | `drissionpage` | 浏览器 | ✓ | — | ✓ | `pip install "crawlo[render]"` |
| `PlaywrightDownloader` | `playwright` | 浏览器 | ✓ | — | ✓ | `pip install "crawlo[render]"` |
| `CloakBrowserDownloader` | `cloakbrowser` | 浏览器 | ✓ | — | ✓ | `pip install "crawlo[stealth]"` |
| `CamoufoxDownloader` | `camoufox` | 浏览器 | ✓ | — | ✓ | `pip install "crawlo[render]"` |

`HybridDownloader`（短名称 `hybrid`，默认下载器）本身不声明能力：它按路由规则把请求交给上表中的协议 / 动态下载器，HTTP/2 请求交给声明了 `http2` 的协议下载器。

能力说明：

- **HTTP/2**（`http2`）：支持 HTTP/2；`DOWNLOAD_HTTP2` / `meta["http2"]` 据此路由
- **TLS 指纹**（`tls_fingerprint`）：模拟浏览器 TLS 指纹
- **JavaScript**（`javascript`）：执行页面脚本（浏览器下载器）
- **✓\***：该能力取决于运行时是否装有相应的包（`HttpXDownloader` 的 HTTP/2 需要 `h2`，crawlo 默认依赖 `httpx[http2]` 已包含；手动卸载 `h2` 后不再声明 HTTP/2）。
