"""
ApplicationContext ↔ DI Container 兼容桥（BOOT-03 起 DI 容器弃用）
==================================================================

断言：
1. 构造 ``ApplicationContext()`` 不再改写全局容器（[02 BUG-4]）。
2. 访问弃用的 ``default_container`` 发出 DeprecationWarning，并把**默认**上下文的
   RegistryContext / NotificationContext / RuntimeContext / ApplicationContext 同步进容器，
   旧的 ``default_container.resolve(RuntimeContext)`` 用法仍可用。
3. ``register_instance()`` 可追加组件并被解析；``cleanup()`` 清掉以 ``self.id`` 为 scope_id 的
   REQUEST 作用域 bucket。
4. ``reset_global_context()`` 后容器指向新的默认上下文，旧注册被清（[02 BUG-3]）。
"""

from __future__ import annotations

import pytest


def _legacy_container():
    from crawlo.core import application as app_mod

    with pytest.warns(DeprecationWarning, match="default_container"):
        return app_mod.default_container


@pytest.fixture(autouse=True)
def _restore_global_ctx():
    """每个测试前后恢复默认上下文与弃用容器状态，避免污染其他测试。"""
    from crawlo.core import application as app_mod

    original = app_mod.get_global_context(create_if_missing=False)
    used = app_mod._legacy_container_used
    app_mod._default_container.clear()
    app_mod._legacy_container_used = False
    app_mod.reset_global_context()
    yield
    app_mod._default_container.clear()
    app_mod._legacy_container_used = used
    if original is None:
        app_mod.reset_global_context()
    else:
        app_mod.set_global_context(original)


def test_constructing_context_does_not_touch_container():
    """[02 BUG-4]：构造任意 ApplicationContext 不再注册进全局容器。"""
    from crawlo.core import application as app_mod
    from crawlo.core.application import ApplicationContext

    ApplicationContext()
    assert app_mod._default_container.registered_types() == []


def test_legacy_container_access_binds_default_context():
    """访问 default_container：警告 + 默认上下文的 4 个核心类型可解析为同一引用。"""
    from crawlo.core.application import (
        ApplicationContext,
        NotificationContext,
        RegistryContext,
        RuntimeContext,
        get_global_context,
    )

    ctx = get_global_context()
    container = _legacy_container()

    assert container.resolve(ApplicationContext) is ctx
    assert container.resolve(RegistryContext) is ctx.registries
    assert container.resolve(NotificationContext) is ctx.notifications
    assert container.resolve(RuntimeContext) is ctx.runtime
    # 另行构造的上下文不会顶替默认上下文
    ApplicationContext()
    assert container.resolve(ApplicationContext) is ctx


def test_register_instance_for_lazy_component():
    """default_container.register_instance(cls, inst) 后，新类型可解析为同一引用。"""
    container = _legacy_container()

    class _FakeNotifier:
        def __init__(self, value: int) -> None:
            self.value = value

    inst = _FakeNotifier(777)
    container.register_instance(_FakeNotifier, inst)
    assert container.resolve(_FakeNotifier) is inst


@pytest.mark.asyncio
async def test_cleanup_unbinds_request_scope_bucket():
    """cleanup() 后，容器内以 self.id 为 scope_id 的 REQUEST 缓存被清。"""
    from crawlo.core.application import ApplicationContext

    container = _legacy_container()
    ctx = ApplicationContext()

    class _Worker:
        instances = 0

        def __init__(self) -> None:
            _Worker.instances += 1

    container.register_request_factory(_Worker, lambda: _Worker())
    w1 = container.resolve(_Worker, scope_id=ctx.id)

    await ctx.cleanup()

    # 清理后再 resolve 会构造新实例（旧 bucket 被清）
    w2 = container.resolve(_Worker, scope_id=ctx.id)
    assert w1 is not w2
    assert _Worker.instances == 2


def test_reset_rebinds_container_to_new_default_context():
    """[02 BUG-3]：reset_global_context() 后容器指向新默认上下文，旧注册被清。"""
    from crawlo.core import application as app_mod
    from crawlo.core.application import ApplicationContext

    container = _legacy_container()
    ctx_a = app_mod.get_global_context()

    class _Stale:
        pass

    container.register_instance(_Stale, _Stale())
    assert container.resolve(ApplicationContext) is ctx_a

    app_mod.reset_global_context()
    ctx_b = app_mod.get_global_context()
    assert ctx_b is not ctx_a
    assert container.resolve(ApplicationContext) is ctx_b
    assert not container.is_registered(_Stale)


def test_application_context_id_is_unique():
    """ApplicationContext.id 应唯一（uuid4 默认生成）。"""
    from crawlo.core.application import ApplicationContext

    ids = {ApplicationContext().id for _ in range(32)}
    assert len(ids) == 32


def test_bind_errors_do_not_break_container_access():
    """同步默认上下文抛异常时，default_container 仍可返回、ctx 仍可用（防御性）。"""
    from crawlo.core import application as app_mod
    from crawlo.core.application import ApplicationContext, RegistryContext

    real = app_mod._default_container
    old_register = real.register_instance

    def flaky_register(cls, instance):
        if cls is ApplicationContext:
            raise RuntimeError("fake binding failure")
        return old_register(cls, instance)

    real.register_instance = flaky_register  # type: ignore[assignment]
    try:
        container = _legacy_container()
        assert container is real
        ctx = app_mod.get_global_context()
        assert isinstance(ctx.registries, RegistryContext)
    finally:
        real.register_instance = old_register  # type: ignore[assignment]
