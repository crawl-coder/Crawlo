# 参与贡献 Crawlo

感谢你愿意改进 Crawlo！本文说明分支、版本、提交与发布规范。提交 Issue / PR 前请先读一遍。

## 行为准则

参与本项目即表示同意遵守 [行为准则](CODE_OF_CONDUCT.md)。安全问题请按 [SECURITY.md](SECURITY.md) 私下报告，不要公开提 Issue。

## 分支模型

| 分支 | 用途 | 合入方式 |
|---|---|---|
| `master` | 已发布的稳定代码，每个提交都可发布；正式版 tag 打在这里（或维护分支 `release/x.y`） | 只接受来自 `develop` 或 `release/x.y` 的 PR |
| `develop` | 下一个次版本的开发主线 | 功能 / 修复分支的 PR |
| `release/x.y` | 已发布次版本的维护线（如 `release/1.7`），只接收 bug 与安全修复 | 修复 PR，再按需同步到 `develop` |
| `feat/*`、`fix/*`、`docs/*`… | 单个改动的工作分支，从 `develop`（或维护线）切出 | 提 PR 回到来源分支 |

### 维护分支修复同步到 `develop`

- 1.7.x 的修复先经 PR 合入 `release/1.7`，提交信息带缺陷 ID（如 `fix(QUE-B9): ...`）。
- 再同步到 `develop`：`git cherry-pick -x <hash>`（全量格式化后可能冲突，加 `-X ignore-all-space` 后执行 `ruff format`）。1.8 中已重写的模块可用同一缺陷 ID 另行提交等价修复。
- 只适用于 1.7 的修复，在原提交信息中加一行 `No-Backport: <原因>`。
- `.github/workflows/backport-check.yml` 在指向 `develop` 的 PR、`release/**` 推送和每周定时任务中运行 `scripts/check_backports.py`，发现漏合即失败。

## 版本规则

遵循 [语义化版本 2.0.0](https://semver.org/lang/zh-CN/) 与 [PEP 440](https://peps.python.org/pep-0440/)：

- **补丁版本**（1.7.x）：只修 bug，不改公开 API 与配置项默认行为。
- **次版本**（1.x.0）：新增功能、内部重构、弃用旧接口；**不移除**公开 API。
- **主版本**（x.0.0）：移除已弃用接口、调整默认行为、提高依赖或 Python 下限。
- **预发布**：`1.8.0a1` → `1.8.0b1` → `1.8.0rc1` → `1.8.0`。beta 起冻结公开 API，rc 只修 bug。

公开 API 的范围以 [`docs/reference/api-surface.md`](docs/reference/api-surface.md) 为准；以下划线开头的名字不受兼容承诺约束。

**弃用流程**（公开符号与配置项同样适用，完整规则见 [`docs/reference/DEPRECATION.md`](docs/reference/DEPRECATION.md)）：

1. 旧接口继续可用并发出 `DeprecationWarning`，在 DEPRECATION.md 登记替代方案与计划移除版本；
2. 次版本与补丁版本永不移除公开符号或配置项，只在下一个主版本移除，且距宣布弃用至少隔一个次版本发布；
3. 安全问题可以例外地改变默认行为，但必须提供迁移路径并在发布说明中单列。

## 开发环境

需要 Python 3.10+，推荐用 [uv](https://docs.astral.sh/uv/)：

```bash
uv venv -p 3.12 .venv
source .venv/bin/activate
uv pip install -e ".[monitoring,mcp,sqlite]" -r requirements-ci.txt
uv pip install ruff mypy bandit import-linter
```

## 提交前自检

与 CI 门禁（`.github/workflows/test.yml`）一致：

```bash
python -m pytest tests/unit tests/arch tests/downloader tests/cli tests/legacy tests/examples_smoke \
    -m "not browser" -q                                      # 单元 / 架构 / 下载器 / CLI / 旧引擎 / 示例冒烟
ruff check crawlo --select F,E4,E7,E9                        # 静态检查
ruff format --check crawlo tests scripts examples           # 格式检查
lint-imports                                                 # 分层架构约束
bandit -q -r crawlo -s B608,B105                             # 安全扫描
python scripts/release_check.py --dry-run                    # 版本 / CHANGELOG / 发布说明一致性
```

CI 另对核心包跑增量 mypy（具体模块清单见 `test.yml` 的 "Mypy incremental" 步骤）。

集成测试需要本地 Redis：`python -m pytest tests/integration -m "not browser and not realsite"`。

## 提交信息

使用 [Conventional Commits](https://www.conventionalcommits.org/zh-hans/)：

```
<type>(<scope>): <简要说明>

<为什么改、改了什么、如何验证>
```

- `type`：`feat` / `fix` / `perf` / `refactor` / `docs` / `test` / `ci` / `chore` / `deps`
- `scope`：受影响的模块，如 `engine`、`queue`、`downloader`
- 破坏性变更：`type` 后加 `!`，并在正文写 `BREAKING CHANGE: ...`
- 不使用内部编号（如 `P0-A2`、`Phase 4`）作为唯一说明，外部贡献者需要能读懂

## 架构与方法设计约定

1.8 起按 [1.8 重构开发方案 3.14 节](docs/roadmap/v1.8.md) 执行，评审时逐条检查：

- **分层**：只能依赖下层；同层兄弟包互不导入；`utils` 不感知配置、请求对象和爬虫领域；`http` 只放数据模型与纯计算。
- **不做服务定位**：框架内部组件通过构造参数拿到显式依赖（配置对象、统计、入队端口、事件总线），不通过 `crawler.engine`、`crawler._*`、`engine._*` 反查（架构测试守护）。
- **调用与事件分开**：必须发生的副作用走直接调用；事件只用于观察，订阅者出错不影响流程。
- **方法**：IO 方法 `async`、纯计算同步；完整类型标注，可选参数 keyword-only；失败抛带类型的异常，不用 `None` 表示错误；`except Exception` 只在边界处出现且必须记录并计数；构造函数不做 IO、不启动任务；配置在构造时一次性读入。
- **状态**：每份可变状态只有一个拥有者；组件之间不读写对方的 `_` 私有属性。

## Pull Request 要求

- 一个 PR 只做一件事；修 bug 必须附带修复前会失败的回归测试。
- 在 `CHANGELOG.md` 的 `## [Unreleased]` 下补充条目（Added / Changed / Fixed / Deprecated / Removed / Security）。
- 改动公开 API 时同步更新 `docs/reference/api-surface.md`；弃用时登记 `DEPRECATION.md`。
- 测试只断言行为，不断言私有实现或源码文本。
- CI 全绿后由维护者合并。

## 发布流程（维护者）

1. 在 `develop` 上：更新 `crawlo/__version__.py`，把 `[Unreleased]` 改为 `## [x.y.z] - YYYY-MM-DD`，补 `docs/releases/vx.y.z.md`，`python scripts/release_check.py --dry-run` 通过。
2. 提 PR：`develop` → `master`（补丁版本则 `release/x.y` → `master`），CI 通过后合并。
3. 在 `master` 的合并提交上打 tag 并推送：`git tag -a vx.y.z -m "vx.y.z" && git push origin vx.y.z`。
4. `.github/workflows/release.yml` 自动完成：校验 tag 与版本号一致 → 全量测试 → 构建 → 发布到 PyPI → 创建 GitHub Release。
5. 次版本发布后，从该 tag 切出维护分支 `release/x.y`。
6. 预发布版本（`x.y.zaN` / `bN` / `rcN`）不合入 `master`：在 `develop` 上完成第 1 步后直接打 tag 推送，流水线允许预发布 tag 位于 `develop`；预发布**不发布到 PyPI**（`publish-pypi` 跳过），只创建标记为 pre-release 的 GitHub Release，用户从 Git tag 安装。
