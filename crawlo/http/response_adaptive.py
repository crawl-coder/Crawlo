#!/usr/bin/python
# -*- coding: UTF-8 -*-
"""
Response 自适应选择器 Mixin
==========================
将自适应选择器相关功能从 Response 中提取为独立 Mixin，
保持与 ClusterMixin 一致的设计模式。

包含：
- 类级别存储/匹配器缓存
- _is_adaptive_enabled / _cleanup_adaptive / configure_adaptive
- find_similar / _save / _retrieve / _relocate
"""

import atexit
from typing import TYPE_CHECKING, Any, Optional

from lxml.html import HtmlElement
from parsel import Selector, SelectorList

from crawlo.http.adaptive_service import current_adaptive_service, resolve_sqlite_path
from crawlo.logging import get_logger


class ResponseAdaptiveMixin:
    """Response 自适应选择器功能 Mixin"""

    # 类级别缓存（按配置 key 隔离不同 crawler 的存储/匹配器）
    _adaptive_storage = None
    _adaptive_matcher = None
    _adaptive_config_key = None
    _adaptive_enabled_global = None
    _adaptive_initialized = False
    _cleanup_registered = False
    _adaptive_max_fingerprint_elements = 10
    # 由 Crawler 启动时注入的 settings（未显式传 settings 时使用，MW-B6b）
    _adaptive_settings = None
    # configure_adaptive() 手动配置后为 True，此时不再被 settings 覆盖
    _adaptive_manual = False

    if TYPE_CHECKING:
        # 宿主类 Response 提供的成员（仅供类型检查，运行时不定义）
        url: str

        @property
        def _selector(self) -> Selector: ...

    # ========================================================================
    # 初始化 / 配置 / 清理
    # ========================================================================

    @classmethod
    def _is_adaptive_enabled(cls, settings=None) -> bool:
        """检查自适应选择器是否可用（延迟初始化，支持按 settings 隔离不同 crawler 配置）

        第一次调用时从 settings 或默认配置读取并初始化存储/匹配器。
        不同配置的 crawler 会重新初始化各自的存储实例。

        Args:
            settings: 可选 settings 对象（dict 或 Settings 实例）
        """
        if settings is None:
            # configure_adaptive() 的手动配置优先，不被重新初始化覆盖
            if cls._adaptive_manual and cls._adaptive_storage is not None:
                return True
            settings = cls._adaptive_settings
            # 仍无 settings 且已有存储（先前按 settings 初始化）时沿用现有配置，
            # 不再回退到默认值把存储路径/阈值覆盖掉
            if settings is None and cls._adaptive_storage is not None:
                return True

        def _get(key, default):
            if settings is None:
                return default
            if hasattr(settings, 'get'):
                return settings.get(key, default)
            return settings.get(key, default) if isinstance(settings, dict) else default

        backend = _get('ADAPTIVE_STORAGE_BACKEND', 'sqlite')
        sqlite_path = resolve_sqlite_path(settings)
        threshold = float(_get('ADAPTIVE_SIMILARITY_THRESHOLD', 30.0))
        max_elements = int(_get('ADAPTIVE_MAX_FINGERPRINT_ELEMENTS', 10))
        redis_host = _get('REDIS_HOST', '127.0.0.1')
        redis_port = int(_get('REDIS_PORT', 6379))
        redis_password = _get('REDIS_PASSWORD', '')
        redis_db = int(_get('REDIS_DB', 0))

        config_key = (backend, sqlite_path, threshold)
        if cls._adaptive_config_key == config_key:
            if cls._adaptive_storage is not None:
                cls._adaptive_max_fingerprint_elements = max_elements
                return True
            if cls._adaptive_enabled_global is False:
                # 同一配置已初始化失败过：不在每次查询时重试/刷屏
                return False

        try:
            from crawlo.utils.adaptive_selector import (
                FingerprintStorage,
                SimilarityMatcher,
            )

            # 配置变化时先关闭旧存储，避免 sqlite/redis 连接泄漏（HTTP-06）
            cls._close_adaptive_storage()
            cls._adaptive_storage = FingerprintStorage(
                backend=backend,
                storage_file=sqlite_path,
                redis_url=_redis_url_of(settings),
                redis_host=redis_host,
                redis_port=redis_port,
                redis_password=redis_password,
                redis_db=redis_db,
            )
            cls._adaptive_matcher = SimilarityMatcher(threshold=threshold)
            cls._adaptive_max_fingerprint_elements = max_elements
            cls._adaptive_config_key = config_key
            cls._adaptive_manual = False
            cls._adaptive_enabled_global = True
            cls._adaptive_initialized = True

            if not cls._cleanup_registered:
                atexit.register(cls._cleanup_adaptive)
                cls._cleanup_registered = True

            return True
        except Exception as e:
            get_logger('Response').warning(
                f"Adaptive selector storage init failed (backend={backend}): {e}"
            )
            cls._adaptive_config_key = config_key
            cls._adaptive_enabled_global = False
            cls._adaptive_initialized = True
            return False

    @classmethod
    def _close_adaptive_storage(cls) -> None:
        storage = cls._adaptive_storage
        cls._adaptive_storage = None
        if storage is not None and hasattr(storage, 'close'):
            try:
                storage.close()
            except Exception as e:
                get_logger('Response').debug(f"Failed to close adaptive storage: {e}")

    @classmethod
    def _cleanup_adaptive(cls):
        """清理自适应选择器资源（防止内存泄漏）"""
        try:
            if cls._adaptive_storage:
                if hasattr(cls._adaptive_storage, 'close'):
                    cls._adaptive_storage.close()
                cls._adaptive_storage = None

            cls._adaptive_matcher = None
            cls._adaptive_config_key = None
            cls._adaptive_manual = False
            cls._adaptive_max_fingerprint_elements = 10
            cls._adaptive_enabled_global = None
            cls._adaptive_initialized = False

            get_logger('Response').debug("Adaptive selector resources cleaned up")
        except Exception as e:
            get_logger('Response').warning(f"Failed to cleanup adaptive selector: {e}")

    @classmethod
    def cleanup_adaptive(cls):
        """公开方法：手动清理自适应选择器资源（供爬虫关闭时调用）"""
        cls._cleanup_adaptive()

    @classmethod
    def configure_adaptive(
        cls,
        backend: str = 'sqlite',
        storage_file: str = 'adaptive_fingerprints.db',
        threshold: float = 0.0,
        **kwargs,
    ) -> None:
        """手动配置自适应选择器（不依赖 settings，方便独立使用）

        Args:
            backend: 存储后端 'sqlite' 或 'redis'
            storage_file: SQLite 文件路径
            threshold: 最低相似度阈值
        """
        from crawlo.utils.adaptive_selector import FingerprintStorage, SimilarityMatcher

        storage = FingerprintStorage(
            backend=backend, storage_file=storage_file, **kwargs
        )
        cls._close_adaptive_storage()
        cls._adaptive_enabled_global = True
        cls._adaptive_storage = storage
        cls._adaptive_matcher = SimilarityMatcher(threshold=threshold)
        cls._adaptive_config_key = None
        cls._adaptive_manual = True

    # ========================================================================
    # 指纹保存 / 检索 / 重定位
    # ========================================================================

    def _adaptive_available(self) -> bool:
        """本 crawler 绑定了服务时看服务（HTTP-06），否则沿用类级配置"""
        service = current_adaptive_service.get()
        if service is not None:
            return service.enabled
        return self._is_adaptive_enabled()

    def _adaptive_max_elements(self) -> int:
        service = current_adaptive_service.get()
        if service is not None:
            return service.max_elements
        return self.__class__._adaptive_max_fingerprint_elements

    def _save_element_fingerprint(self, selector_item, identifier: str) -> None:
        """保存元素的指纹到存储（仅首次保存，已有指纹不覆盖）

        设计意图：保留首次抓取时的"原始"指纹作为恢复基准。
        网站渐进改版时（class→tag→结构），始终用原始指纹匹配，
        避免被中间状态的指纹污染。

        Args:
            selector_item: parsel Selector 对象
            identifier: 指纹标识符
        """
        service = current_adaptive_service.get()
        if service is not None:
            root = (
                selector_item.root if hasattr(selector_item, 'root') else selector_item
            )
            if isinstance(root, HtmlElement):
                try:
                    service.save_fingerprint(self.url, identifier, root)
                except Exception as e:
                    get_logger('Response').debug(f"Failed to save fingerprint: {e}")
            return
        if self.__class__._adaptive_storage is None:
            return

        try:
            existing = self.__class__._adaptive_storage.retrieve(self.url, identifier)
            if existing is not None:
                return

            root = (
                selector_item.root if hasattr(selector_item, 'root') else selector_item
            )
            if isinstance(root, HtmlElement):
                from crawlo.utils.adaptive_selector import ElementFingerprint

                fp = ElementFingerprint.from_element(root)
                self.__class__._adaptive_storage.save(self.url, identifier, fp)
        except Exception as e:
            get_logger('Response').debug(f"Failed to save fingerprint: {e}")

    def _retrieve_element_fingerprint(self, identifier: str):
        """从存储加载元素指纹

        Args:
            identifier: 指纹标识符

        Returns:
            指纹字典或 None
        """
        service = current_adaptive_service.get()
        if service is not None:
            return service.retrieve(self.url, identifier)
        if self.__class__._adaptive_storage is None:
            return None

        try:
            return self.__class__._adaptive_storage.retrieve(self.url, identifier)
        except Exception:
            return None

    def _adaptive_relocate(self, element_data, percentage: float = 0.0):
        """自适应重新定位元素：遍历页面元素，找到最匹配的

        Args:
            element_data: 保存的元素指纹字典
            percentage: 最低匹配百分比

        Returns:
            List[lxml.html.HtmlElement]: 匹配的元素列表
        """
        service = current_adaptive_service.get()
        matcher = (
            service.matcher if service is not None else self.__class__._adaptive_matcher
        )
        if matcher is None:
            return []

        try:
            from crawlo.utils.adaptive_selector import ElementFingerprint

            target_fp = ElementFingerprint.from_dict(element_data)
            root = self._selector.root
            if not isinstance(root, HtmlElement):
                return []

            return matcher.find_best_matches(target_fp, root, percentage=percentage)
        except Exception as e:
            get_logger('Response').debug(f"Adaptive relocate failed: {e}")
            return []

    # ========================================================================
    # 自适应选择器执行流程（xpath/css 中调用）
    # ========================================================================

    def _handle_adaptive_result(
        self,
        result: SelectorList,
        query: str,
        adaptive: bool,
        identifier: str,
        percentage: float,
    ) -> SelectorList:
        """统一处理 xpath/css 的自适应结果（保存 or 恢复）

        Args:
            result: xpath/css 查询结果
            query: 原始查询字符串
            adaptive: 是否启用自适应
            identifier: 指纹标识符
            percentage: 最低匹配百分比

        Returns:
            SelectorList: 处理后的结果
        """
        if result:
            if adaptive and self._adaptive_available():
                max_elems = self._adaptive_max_elements()
                base_id = identifier or query
                for i, elem in enumerate(result[:max_elems]):
                    idx_id = f'{base_id}_{i}' if len(result) > 1 else base_id
                    self._save_element_fingerprint(elem, idx_id)
            return result

        if adaptive and self._adaptive_available():
            max_elems = self._adaptive_max_elements()
            base_id = identifier or query
            saved_elements = []
            for i in range(max_elems):
                if i == 0:
                    # 单结果保存为 base_id，多结果保存为 base_id_0..n，两种都查
                    element_data = self._retrieve_element_fingerprint(
                        base_id
                    ) or self._retrieve_element_fingerprint(f'{base_id}_0')
                else:
                    element_data = self._retrieve_element_fingerprint(f'{base_id}_{i}')
                if not element_data:
                    if i == 0:
                        continue
                    else:
                        break
                matched = self._adaptive_relocate(element_data, percentage)
                if matched:
                    saved_elements.extend(matched)
            if saved_elements:
                get_logger('Response').info(
                    f"Adaptive matched {len(saved_elements)} element(s) "
                    f"for selector '{query}'"
                )
                return SelectorList(
                    [Selector(root=el, type='html') for el in saved_elements]
                )
        elif adaptive:
            get_logger('Response').warning(
                "Adaptive selector unavailable (fingerprint storage could not be "
                f"initialized); returning plain result for selector '{query}'"
            )

        return result

    def find_similar(
        self,
        identifier: str,
        threshold: float = 50.0,
        ignore_attributes: Optional[Any] = None,
    ) -> SelectorList:
        """Find structurally similar elements based on a saved fingerprint.

        After locating a reference element with adaptive=True, this method finds
        all structurally similar sibling elements (e.g., other products in the same
        list). Uses DOM hierarchy (same parent/grandparent + depth) + attribute/text
        similarity for matching.

        Example:
            response.css('.product-item', adaptive=True, identifier='product')
            all_products = response.find_similar('product', threshold=60)

        Args:
            identifier: Fingerprint identifier (same as used in xpath/css adaptive call)
            threshold: Minimum similarity percentage (0-100, default 50)
            ignore_attributes: Attribute names to skip in comparison (e.g., {'href', 'src'})

        Returns:
            SelectorList of similar elements (excluding the reference element itself)
        """
        service = current_adaptive_service.get()
        if service is not None:
            if not service.enabled:
                return SelectorList([])
        elif (
            not self._is_adaptive_enabled() or self.__class__._adaptive_storage is None
        ):
            return SelectorList([])

        # 多结果命中时指纹保存为 identifier_0..n，以第一个作为参照
        element_data = self._retrieve_element_fingerprint(
            identifier
        ) or self._retrieve_element_fingerprint(f'{identifier}_0')
        if not element_data:
            get_logger('Response').warning(
                f"find_similar: no fingerprint found for identifier '{identifier}'"
            )
            return SelectorList([])

        from crawlo.utils.adaptive_selector import ElementFingerprint, SimilarityMatcher

        target_fp = ElementFingerprint.from_dict(element_data)
        matcher = SimilarityMatcher(
            threshold=threshold,
            ignore_attributes=ignore_attributes or set(),
        )

        page_root = self._selector.root
        if not isinstance(page_root, HtmlElement):
            return SelectorList([])
        results = matcher.find_similar_elements(target_fp, page_root, threshold)

        if results:
            get_logger('Response').debug(
                f"find_similar: found {len(results)} similar elements for '{identifier}'"
            )

        return SelectorList([Selector(root=el, type='html') for el in results])


def _redis_url_of(settings) -> str:
    """REDIS_URL 优先、未设置时由分项拼出（与队列 / 去重同一来源，SET-09）；无法解析时交给分项"""
    if settings is None:
        return ''
    try:
        from crawlo.utils.redis.config import redis_url_from_settings

        return redis_url_from_settings(settings)
    except Exception:
        return ''
