# 自适应选择器 (Adaptive Selector)

> 基于元素指纹 + 多维度加权相似度匹配的 CSS/XPath 自愈机制

## 概述

网站改版是爬虫最常见的痛点。自适应选择器通过**元素指纹记忆 + 多维度相似度匹配**，让选择器在页面 HTML 发生变化（class 名称、标签类型、DOM 层级、文本内容等）时自动恢复。

### 核心原理

```
首次抓取: 选择器命中 → 提取元素指纹 → 保存到 SQLite/Redis
网站改版: 选择器失效 → 加载保存的指纹 → 遍历页面匹配 → 返回最相似元素
```

### 适用场景

| 改版类型 | 示例 | 是否生效 |
|---|---|---|
| class 名称变化 | `.product` → `.item-card` | ✅ |
| DOM 层级调整 | `<div><p>` → `<section><p>` | ✅ |
| 属性新增/变化 | `class="btn"` → `class="btn primary"` | ✅ |
| 文本微调 | `"Price: $10"` → `"Price: $12"` | ✅ |
| 标签类型变化 | `<h3>` → `<h2>` | ⚠️ 需重新抓取指纹 |
| 相邻结构元素 | 找到第一个商品后自动定位其余 | ✅ [find_similar()](#find_similar--相邻结构元素查找) |

> 标签类型变化受同标签预过滤策略影响，详见[算法设计](#算法设计)。

## 快速开始

### 基本用法

```python
class MySpider(Spider):
    name = 'products'

    def parse(self, response):
        # 自适应模式：首次命中时保存指纹，失效时自动匹配恢复。
        # 每个字段在 response 上单独查询并使用不同的 identifier，选中元素节点（不要带 ::text / /text()）
        titles = response.css('.product-list li h2 a', adaptive=True, identifier='title')
        prices = response.css('.product-list li .price', adaptive=True, identifier='price')

        for title, price in zip(titles, prices):
            # 拿到元素后再用普通子选择器取文本
            yield {'title': title.css('::text').get(), 'price': price.css('::text').get()}
```

!!! warning "只有 `response.css()` / `response.xpath()` 支持 `adaptive`"

    `adaptive` / `identifier` / `percentage` 是 `Response` 上的参数。`response.css(...)` 返回的元素是普通的
    parsel `Selector`，在它上面继续调用 `.css(..., adaptive=True)` 会抛 `TypeError`，
    `.xpath(..., adaptive=True)` 则会把这些参数当作 XPath 变量忽略掉，**都没有自适应效果**。
    需要改版后仍能找到的字段，请像上例一样直接在 `response` 上查询；子选择器只用于从已定位的元素中取文本或属性。

### 参数说明

| 参数 | 默认值 | 说明 |
|---|---|---|
| `adaptive` | `False` | 启用自适应追踪 |
| `identifier` | query 字符串 | 指纹标识符，同页面复用的选择器应使用不同 identifier |
| `percentage` | `50.0` | 改版匹配时的最低相似度阈值（0-100）。实际生效值为 `max(全局阈值, percentage)` |

### find_similar() — 相邻结构元素查找

定位一个元素后，自动找到同一列表中所有结构相似的相邻元素：

```python
# 1. 先定位第一个商品
response.css('.product-item', adaptive=True, identifier='product')

# 2. 查找其余同类商品（排除自身，基于 DOM 层级 + 属性相似度）
all_products = response.find_similar('product', threshold=50)

# 3. 比较时忽略易变的 href/src 属性
all_links = response.find_similar('nav_link', threshold=60, ignore_attributes={'href', 'src'})
```

| 参数 | 默认值 | 说明 |
|---|---|---|
| `identifier` | — | 指纹标识符（与 adaptive=True 中使用的一致） |
| `threshold` | `50.0` | 最低相似度百分比 |
| `ignore_attributes` | `None` | 比较时跳过的属性集合，如 `{'href', 'src'}` |

### ignore_attributes — 比较时跳过易变属性

网站改版时 `href`、`src` 等 URL 属性通常会变，跳过它们可提高匹配精度：

```python
from crawlo.utils.adaptive_selector.similarity_matcher import SimilarityMatcher

matcher = SimilarityMatcher(ignore_attributes={'href', 'src'})
```

### 配置

```python
# settings.py — 无需额外配置即可使用（默认 SQLite 存储）
# 高级配置（可选）：
ADAPTIVE_STORAGE_BACKEND = 'sqlite' # 'sqlite'（单机）或 'redis'（分布式）
ADAPTIVE_SQLITE_PATH = '' # 默认空 = ~/.crawlo/adaptive/<PROJECT_NAME>.db
ADAPTIVE_SIMILARITY_THRESHOLD = 30.0 # 全局最低相似度阈值（0-100，与查询 percentage 取大值）
ADAPTIVE_MAX_FINGERPRINT_ELEMENTS = 10 # 每个选择器最多保存的元素指纹数
```

> 1.8 起 `ADAPTIVE_SQLITE_PATH` 默认为空，指纹库位于 `~/.crawlo/adaptive/<PROJECT_NAME>.db`；若当前工作目录已有 1.8 之前默认写入的 `adaptive_fingerprints.db`，则继续使用该文件。

### 手动配置（不使用 settings）

仅适用于脱离 crawler 独立使用 `Response` 的场景（如脚本 / 单元测试）。在 crawler 中运行时，框架会按 settings 为每个 crawler 绑定 `AdaptiveSelectorService`，读写都走该服务，类级的手动配置不生效——请改用上面的 `ADAPTIVE_*` 配置。

```python
from crawlo.http import Response

Response.configure_adaptive(
    backend='sqlite', # 或 'redis'
    storage_file='my_fingerprints.db', # SQLite 路径
    threshold=30.0, # 相似度阈值
)
```

## 算法设计

### 1. 元素指纹（7 维度）

从 lxml 元素中提取结构特征，排除框架动态属性：

| 维度 | 权重 | 说明 |
|---|---|---|
| `text` | 2.0 | 元素文本内容（通常最稳定） |
| `important_attrs` | 2.0 | 关键属性：class/id/href/src |
| `attributes` | 1.5 | 属性键值集合（Jaccard 比较，**序无关**） |
| `tag` | 1.0 | 标签名（精确匹配） |
| `path` | 1.0 | DOM 层级路径（如 `html > body > div > p`） |
| `parent` | 1.0 | 父节点信息（标签/属性/文本） |
| `siblings` | 0.5 | 兄弟节点标签名（变化多，权重低） |

### 2. 多维度加权相似度

```
总分 = Σ(维度分数 × 权重) / Σ权重 × 100

各维度分数:
 tag: 精确匹配 → 1 或 0
 text: SequenceMatcher 模糊匹配 → 0.0~1.0
 attrs: key 用 Jaccard(交集/并集) + value 用 SequenceMatcher → 0.0~1.0
 path: SequenceMatcher 比较标签路径元组
 parent: SequenceMatcher 比较父标签名/属性/文本
 siblings: SequenceMatcher 比较兄弟元组
```

### 3. 性能优化

- **同标签预过滤**：只扫描与目标标签相同的元素（`xpath('.//tag')`）
- **扫描上限**：单次匹配最多扫描 `MAX_SCAN_ELEMENTS = 5000` 个元素
- **LRU 缓存**：内存缓存 128 条指纹，避免频繁磁盘 I/O
- **指纹保存上限**：每个选择器最多保存 `ADAPTIVE_MAX_FINGERPRINT_ELEMENTS`（默认 10）个元素的指纹；结果超过上限时只保存前 N 个元素的指纹

### 4. 指纹锁定

指纹仅在**首次选择器命中时保存**，后续命中不覆盖。确保网站渐进改版时始终用原始指纹作为恢复基准。

### 5. 存储 Key 隔离

存储 key 为 `domain + identifier + @path_hash`，同域名不同页面的相同 identifier 不会冲突。

### 6. 双阈值机制

匹配时同时受两个阈值约束，取**较大值**作为实际阈值：

```
effective_threshold = max(ADAPTIVE_SIMILARITY_THRESHOLD, percentage)
```

举例：
- `ADAPTIVE_SIMILARITY_THRESHOLD=30` + `percentage=50` → 实际阈值 50
- `ADAPTIVE_SIMILARITY_THRESHOLD=70` + `percentage=20` → 实际阈值 70

全局阈值确保低 `percentage` 请求不会意外接受低分匹配；查询阈值控制单次匹配的精细度。

## 存储后端

### SQLite（默认，单机）

```python
ADAPTIVE_STORAGE_BACKEND = 'sqlite'
ADAPTIVE_SQLITE_PATH = '' # 默认 ~/.crawlo/adaptive/<PROJECT_NAME>.db；也可写绝对/相对路径
```

- WAL 模式，支持并发
- 文件零配置，开箱即用
- `INSERT OR REPLACE` 语义，同 key 覆盖
- 支持上下文管理器（`with SqliteStorage(...) as s:`），自动关闭连接

### Redis（分布式）

```python
ADAPTIVE_STORAGE_BACKEND = 'redis'
# 复用项目已有的 Redis 配置
```

- Hash 结构：`crawlo:adaptive:{domain}` → field `sha256(identifier@path_hash)[:32]` → 指纹 JSON；同一 hash 中另存 `{field}__selector` 记录原始 identifier
- 多 Worker 共享指纹，一台抓取保存，所有 Worker 受益

## 独立使用核心类

```python
from crawlo.utils.adaptive_selector.element_fingerprint import ElementFingerprint
from crawlo.utils.adaptive_selector.similarity_matcher import SimilarityMatcher
from crawlo.utils.adaptive_selector.storage import FingerprintStorage
from lxml.html import fromstring

url = 'https://example.com/products'
old_html = '<html><body><div class="product">iPhone 15</div></body></html>'
new_html = '<html><body><section><div class="item-card">iPhone 15</div></section></body></html>'

# 1. 保存指纹
element = fromstring(old_html).xpath('//div[@class="product"]')[0]
fp = ElementFingerprint.from_element(element)

storage = FingerprintStorage(backend='sqlite', storage_file='my_fingerprints.db')
storage.save(url, 'product_list', fp)

# 2. 改版后恢复（find_best_matches 的第二个参数是 lxml 根元素）
matcher = SimilarityMatcher(threshold=30)
data = storage.retrieve(url, 'product_list')
if data:
    target = ElementFingerprint.from_dict(data)
    matches = matcher.find_best_matches(target, fromstring(new_html))
storage.close()
```

## 调试

设置日志级别为 `DEBUG` 可查看匹配详情：

```python
LOG_LEVEL = 'DEBUG'
```

输出示例：
```
[SimilarityMatcher] DEBUG: Best match score: 87.5% (3 element(s))
[SimilarityMatcher] DEBUG: 87.5% -> 3 element(s)
[SimilarityMatcher] DEBUG: 72.3% -> 1 element(s)
[SimilarityMatcher] DEBUG: 45.1% -> 2 element(s)
```

## 限制与建议

| 限制 | 说明 | 建议 |
|---|---|---|
| 标签变化 | 同标签预过滤会跳过不同标签的元素 | 标签变化后手动删除指纹或重命名 identifier |
| 文本大幅变化 | 文本权重最高(2.0)，完全改版后可能低于阈值 | 降低 `percentage` 或使用更稳定的属性做 identifier |
| 跨域不共享 | 指纹按域名分区存储 | 多域名网站为每个域名使用不同的 identifier |
| 指纹不自动刷新 | 首次保存后锁定不覆盖 | 换一个 identifier，或删除指纹库后重新建立：SQLite 删除 `ADAPTIVE_SQLITE_PATH` 指向的文件（默认 `~/.crawlo/adaptive/<PROJECT_NAME>.db`），Redis 删除 `crawlo:adaptive:{domain}` 键（`Response.cleanup_adaptive()` 只关闭存储连接，不删除指纹） |
| URL 属性干扰 | `href`/`src` 变化降低匹配精度 | 使用 `ignore_attributes={'href', 'src'}` |

## 示例项目

完整示例见 `examples/ofweek_standalone/ofweek_standalone/spiders/of_week_adaptive.py`。
