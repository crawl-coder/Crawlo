<p align="center">
  <img src="assets/logo.svg" alt="Crawlo Logo" width="150"/>
</p>

<h1 align="center">Crawlo</h1>

<p align="center">
  <strong>A Modern High-Performance Python Async Web Scraping Framework</strong>
</p>

<p align="center">
  <a href="https://github.com/crawl-coder/Crawlo/actions/workflows/test.yml">
    <img src="https://github.com/crawl-coder/Crawlo/actions/workflows/test.yml/badge.svg?branch=master" alt="CI"/>
  </a>
  <a href="https://pypi.org/project/crawlo/">
    <img src="https://img.shields.io/pypi/v/crawlo.svg" alt="PyPI version"/>
  </a>
  <a href="https://pypi.org/project/crawlo/">
    <img src="https://img.shields.io/pypi/pyversions/crawlo.svg" alt="Python versions"/>
  </a>
</p>

<p align="center">
  <strong>Python 3.10+</strong> · <strong>Python 3.14 Compatible</strong>
</p>

<p align="center">
  <a href="README.md">中文</a> ·
  <a href="README.en.md">English</a>
</p>

<p align="center">
  <a href="#quick-start-en">Quick Start</a> ·
  <a href="#features-en">Key Features</a> ·
  <a href="#docs-en">Docs</a> ·
  <a href="#examples-en">Examples</a>
</p>

---

## <a id="quick-start-en"></a>✨ Quick Start (3 Steps)

### 1. Install
```bash
pip install crawlo
```

### 2. Create a Spider
```bash
crawlo startproject myproject
cd myproject
crawlo genspider example example.com
```

### 3. Run
```bash
crawlo run example
```

👉 **[5-Minute Quickstart Tutorial →](docs/getting-started/5min-quickstart.md)**

---

## <a id="features-en"></a>🚀 Key Features

### ⚡ High-Performance Async Architecture
- Built on asyncio + aiohttp/httpx/curl-cffi multi-protocol downloaders
- Smart concurrency control, connection pool reuse, auto throughput optimization
- HTTP/2 support, TLS fingerprint emulation (bypass JA3 detection)

### 🛡️ Robust Anti-Bot Capabilities
- **HybridDownloader**: 5-level detection priority, auto-switch protocol/browser engine
- **Cloudflare Auto-Bypass**: Detects challenge pages and auto-switches to stealth browser
- **4 Browser Downloaders**: Playwright / Camoufox / CloakBrowser / DrissionPage
- **BROWSER_* Unified Config Layer**: One set of params for all browser downloaders
- **Adaptive Selectors**: Auto-relocate elements when site structure changes (selector self-healing) — [Guide →](docs/guides/adaptive-selector.md)

### 🤖 AI Integration (MCP Server)
- Claude / Cursor directly invoke Crawlo scraping capabilities
- Three scraping modes: `basic` (1-3s) → `stealth` (3-10s) → `max-stealth` (10s+)
- Browser singleton pool: stealth/max-stealth modes reuse instances
- Structured error responses: distinguish `TIMEOUT` / `CONNECTION_ERROR` / `STEALTH_UNAVAILABLE`, with suggestions

### 📊 Concurrency & Capacity Control
- **Single limiter**: global / per-domain concurrency (`CONCURRENCY` / `CONCURRENCY_PER_DOMAIN`); `DOWNLOAD_DELAY` is queued per domain outside the concurrency slots
- **Capacity applies to seeds only**: hard limit `SCHEDULER_MAX_QUEUE_SIZE` + seed watermark `SEED_QUEUE_WATERMARK`; child requests from callbacks never block
- **Distributed global rate limit**: Redis token bucket shared by all workers — [Concurrency model →](docs/concepts/concurrency.md)

### 📬 Multi-Channel Notification
- **5 Channels**: DingTalk / Feishu / WeCom / Email / SMS
- **30+ Preset Templates**: task start/stop, anomaly alerts, progress updates, DB monitoring
- **Async Delivery**: `async_send_*` functions, `run_in_executor` wrapper to avoid blocking event loop
- Message dedup + rate limiting to prevent notification storms

### 🔄 Three Deployment Modes

| Mode | Config | Coordination | Use Case |
|------|-------|-------------|----------|
| **Memory Mode** | `RUN_MODE='standalone'` (default) | None (auto exit) | Dev/debug, quick validation |
| **Multi-Node** ⭐ | `RUN_MODE='auto'` (Redis ZSET queue) | Competing consumption, no ACK | Multi-machine, task loss acceptable |
| **Distributed** | `RUN_MODE='distributed'` (Redis Stream + consumer group) | ACK + heartbeat + failover + coordinated shutdown | Production, high reliability |

> All three modes share the same priority model — switch without modifying spider code.
> [Learn More →](docs/architecture-overview.md) · [Production Deployment →](docs/deployment.md)

---

## <a id="docs-en"></a>📚 Documentation

### 🎯 By Role

| You are? | Recommended Reading |
|----------|-------------------|
| **Beginner** | [5-Min Quickstart](docs/getting-started/5min-quickstart.md) → [Installation](docs/getting-started/installation.md) |
| **Developer** | [Configuration Guide](docs/guides/configuration/) → [Scheduling Guide](docs/guides/scheduling/) |
| **Ops** | [Deployment Modes](docs/architecture-overview.md) → [Checkpoint System](docs/concepts/checkpoint-guide.md) → **[Production Deployment](docs/deployment.md)** |

👉 **[Browse Complete Docs →](docs/index.md)**

---

## <a id="examples-en"></a>💡 Examples

Check out the [`examples/`](examples/) directory:
- **Basic** - Quick start
- **Advanced** - Complex scenarios
- **Production** - Ready for production

---

## 🤝 Contributing

Issues and Pull Requests are welcome! Please read the [contribution guide](CONTRIBUTING.md) (in Chinese) first, and report security issues privately as described in [SECURITY.md](SECURITY.md).

1. Fork the repository
2. Create your branch from `develop` (`git checkout -b feat/amazing-feature develop`)
3. Commit using [Conventional Commits](https://www.conventionalcommits.org/) (`git commit -m 'feat(engine): add amazing feature'`)
4. Push to the branch (`git push origin feat/amazing-feature`)
5. Open a Pull Request against `develop`

---

## 📄 License

Licensed under BSD 3-Clause - see the [LICENSE](LICENSE) file for details.

---

<p align="center">
  <strong>⭐ If this project helps you, please give us a Star!</strong>
</p>
