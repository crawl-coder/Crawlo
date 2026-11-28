## 改动说明

<!-- 为什么改、改了什么。关联 Issue：Fixes #123 -->

## 改动类型

- [ ] Bug 修复（不改变公开 API）
- [ ] 新功能（向后兼容）
- [ ] 重构 / 性能（行为不变）
- [ ] 破坏性变更（需在下一个主版本发布）
- [ ] 文档 / 测试 / CI

## 检查清单

- [ ] 目标分支正确：功能与修复 → `develop`；1.7.x 维护修复 → `release/1.7`
- [ ] 修 bug 时附带了修复前会失败的回归测试
- [ ] 本地通过 `pytest tests/unit tests/arch -m "not browser"`、`ruff`、`lint-imports`
- [ ] 已在 `CHANGELOG.md` 的 `[Unreleased]` 下补充条目
- [ ] 公开 API 变更已更新 `docs/reference/api-surface.md`；弃用已登记 `DEPRECATION.md`
