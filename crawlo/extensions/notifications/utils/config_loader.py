# -*- coding: utf-8 -*-
"""
===================================
通知系统配置加载器
===================================

从框架配置中加载通知系统相关配置并应用到各渠道。

配置来源（STAB-10）：

- 在 crawler 中发送（爬虫回调、扩展、内置告警）时，取该 crawler 的 settings（含
  ``custom_settings``），按其配置新建渠道实例发送，不改动进程级单例渠道，同进程多个爬虫互不影响；
- 不在 crawler 中发送时，取项目 settings（``crawlo.project.get_settings()``）写入进程级单例渠道；
- 两种情况下，已用代码 ``set_config`` 配置的渠道都优先于 settings，且只影响该渠道。
"""

import weakref
from collections.abc import Mapping
from typing import Any, Callable, Dict, Optional

from crawlo.logging import get_logger
from crawlo.utils.app_state import notification_state
from crawlo.extensions.notifications.core.notifier import get_notifier
from crawlo.extensions.notifications.channels.base import NotificationChannel
from crawlo.extensions.notifications.channels.dingtalk import (
    DingTalkChannel,
    get_dingtalk_channel,
)
from crawlo.extensions.notifications.channels.feishu import (
    FeishuChannel,
    get_feishu_channel,
)
from crawlo.extensions.notifications.channels.wecom import (
    WeComChannel,
    get_wecom_channel,
)
from crawlo.extensions.notifications.channels.email import (
    EmailChannel,
    get_email_channel,
)
from crawlo.extensions.notifications.channels.sms import SmsChannel, _sms_channel

logger = get_logger(__name__)

#: 渠道名 → 进程级单例取值函数
_SINGLETONS: Dict[str, Callable[[], NotificationChannel]] = {
    'dingtalk': get_dingtalk_channel,
    'feishu': get_feishu_channel,
    'wecom': get_wecom_channel,
    'email': get_email_channel,
    'sms': _sms_channel,
}

#: 渠道名 → 渠道类（按 crawler 配置新建实例）
_CHANNEL_CLASSES: Dict[str, Callable[[], NotificationChannel]] = {
    'dingtalk': DingTalkChannel,
    'feishu': FeishuChannel,
    'wecom': WeComChannel,
    'email': EmailChannel,
    'sms': SmsChannel,
}

#: 由配置加载器从 settings 写入的单例渠道 → 写入后的属性快照。
#: 单例已配置、但不在这里（或属性已被改过）即视为用户代码配置，优先于 settings（STAB-10）
_settings_loaded: 'weakref.WeakKeyDictionary[Any, Dict[str, Any]]' = (
    weakref.WeakKeyDictionary()
)


def _is_configured(name: str, channel: Any) -> bool:
    if name == 'email':
        return bool(getattr(channel, 'smtp_host', None))
    if name == 'sms':
        return bool(getattr(channel, 'access_key_id', None))
    return bool(getattr(channel, 'webhook_url', None))


def _code_configured(name: str, channel: Any) -> bool:
    """单例渠道是否由用户代码配置（而非配置加载器从 settings 写入）"""
    if not _is_configured(name, channel):
        return False
    snapshot = _settings_loaded.get(channel)
    return snapshot is None or snapshot != vars(channel)


def _configure_channel(name: str, channel: Any, settings: Mapping) -> bool:
    """按 settings 配置一个渠道实例；settings 未配置该渠道时不改动并返回 False"""
    if name == 'dingtalk':
        if not settings.get('DINGTALK_WEBHOOK'):
            return False
        channel.set_config(
            webhook_url=settings['DINGTALK_WEBHOOK'],
            secret=settings.get('DINGTALK_SECRET'),
            keywords=settings.get('DINGTALK_KEYWORDS', []),
            at_mobiles=settings.get('DINGTALK_AT_MOBILES', []),
            at_userids=settings.get('DINGTALK_AT_USERIDS', []),
            is_at_all=settings.get('DINGTALK_IS_AT_ALL', False),
        )
    elif name == 'feishu':
        if not settings.get('FEISHU_WEBHOOK'):
            return False
        channel.set_config(
            webhook_url=settings['FEISHU_WEBHOOK'],
            secret=settings.get('FEISHU_SECRET'),
            at_users=settings.get('FEISHU_AT_USERS', []),
            at_mobile=settings.get('FEISHU_AT_MOBILE', []),
            is_at_all=settings.get('FEISHU_IS_AT_ALL', False),
        )
    elif name == 'wecom':
        if not settings.get('WECOM_WEBHOOK'):
            return False
        channel.set_config(
            webhook_url=settings['WECOM_WEBHOOK'],
            secret=settings.get('WECOM_SECRET'),
            agent_id=settings.get('WECOM_AGENT_ID'),
            at_users=settings.get('WECOM_AT_USERS', []),
            at_mobile=settings.get('WECOM_AT_MOBILE', []),
            is_at_all=settings.get('WECOM_IS_AT_ALL', False),
        )
    elif name == 'email':
        if not (settings.get('EMAIL_HOST') and settings.get('EMAIL_USERNAME')):
            return False
        channel.set_config(
            smtp_host=settings.get('EMAIL_HOST'),
            smtp_port=settings.get('EMAIL_PORT', 587),
            smtp_user=settings.get('EMAIL_USERNAME'),
            smtp_password=settings.get('EMAIL_PASSWORD', ''),
            sender_email=settings.get('EMAIL_FROM', settings.get('EMAIL_USERNAME')),
        )
        # 扩展属性：接收人列表
        channel._to_addrs = settings.get('EMAIL_TO', [])
        channel._use_tls = settings.get('EMAIL_USE_TLS', True)
    elif name == 'sms':
        if not (settings.get('SMS_PROVIDER') and settings.get('SMS_ACCESS_KEY_ID')):
            return False
        channel.set_config(
            provider=settings.get('SMS_PROVIDER'),
            access_key_id=settings.get('SMS_ACCESS_KEY_ID'),
            access_key_secret=settings.get('SMS_ACCESS_KEY_SECRET', ''),
            sign_name=settings.get('SMS_SIGN_NAME', ''),
        )
        # 扩展属性
        channel._template_code = settings.get('SMS_TEMPLATE_CODE', '')
        channel._phone_numbers = settings.get('SMS_PHONE_NUMBERS', [])
    else:
        return False
    return True


def _load_singletons(settings: Mapping, keep_code_configured: bool) -> None:
    """把 settings 中的渠道配置写入进程级单例渠道"""
    for name, getter in _SINGLETONS.items():
        channel = getter()
        if keep_code_configured and _code_configured(name, channel):
            logger.debug(f"[ConfigLoader] {name} 渠道已由代码配置，不从 settings 加载")
            continue
        if _configure_channel(name, channel, settings):
            _settings_loaded[channel] = dict(vars(channel))


def ensure_config_loaded():
    """
    确保配置已加载，如果未加载则立即加载（统一走 notification_state()）。

    按渠道判断：已由代码配置（``set_config``）的渠道保留代码配置，其余渠道从项目 settings
    加载（此前钉钉已用代码配置时整体跳过，飞书 / 企业微信等不再加载，STAB-10）。
    """
    notif_ctx = notification_state()

    if notif_ctx.bot_config_loaded:
        logger.debug("[ConfigLoader] 配置已加载，跳过")
        return

    logger.debug("[ConfigLoader] 开始加载配置")
    try:
        settings_dict = _project_settings_dict()
        if settings_dict:
            get_notifier()
            _load_singletons(settings_dict, keep_code_configured=True)
        else:
            logger.warning(
                "[ConfigLoader] 未找到有效的 settings 模块，通知系统将使用默认配置"
            )
    except Exception as e:
        logger.error(f"[ConfigLoader] 应用 settings 配置失败: {e}")
        logger.exception(e)
    notif_ctx.bot_config_loaded = True


def _bound_crawler_settings() -> Optional[Any]:
    """当前 crawler 绑定的 settings（含 custom_settings）；不在 crawler 中时为 None"""
    from crawlo.utils import alerting

    return alerting._crawler_settings.get()


def _resolve_channel(name: str, settings: Any) -> Optional[NotificationChannel]:
    """按 crawler 的 settings 取发送用的渠道实例（STAB-10）

    - 单例渠道已由代码配置：用单例（代码配置优先，与项目级行为一致）；
    - 否则按该 crawler 的 settings 新建并配置一个渠道实例（不改动进程级单例，同进程
      多个爬虫互不影响）；settings 未配置该渠道时返回未配置的实例，发送时报"未配置"；
    - 通知器中该渠道已被替换为用户自己的实现，或渠道名未知：返回 None，按原路径分发。
    """
    getter = _SINGLETONS.get(name)
    if getter is None:
        return None
    singleton = getter()
    if get_notifier().get_channel(name) is not singleton:
        return None
    if _code_configured(name, singleton):
        return singleton
    channel = _CHANNEL_CLASSES[name]()
    if not isinstance(settings, Mapping):
        settings = _settings_to_dict(settings)
    _configure_channel(name, channel, settings)
    return channel


def load_notification_config(settings: Optional[Any] = None):
    """
    从框架配置加载通知系统配置

    Args:
        settings: 框架配置（dict / SettingManager / settings 模块），
            如果为None则尝试从全局配置获取
    """
    try:
        # 如果没有传入settings，尝试从框架获取
        if settings is None:
            try:
                from crawlo.core.config import CrawloConfig

                config = CrawloConfig.from_env()
                settings = config.to_dict()
            except Exception:
                logger.warning("[ConfigLoader] 无法导入框架配置，使用默认配置")
                settings = {}
        elif not isinstance(settings, Mapping):
            # settings 模块等非映射对象
            settings = _settings_to_dict(settings)

        # 获取通知器实例
        get_notifier()

        # 加载各渠道配置（静默加载，不输出日志；显式调用时覆盖各渠道已有配置）
        _load_singletons(settings, keep_code_configured=False)

    except Exception as e:
        logger.error(f"[ConfigLoader] 配置加载失败: {e}")
        logger.exception(e)


def _get_settings_module_from_cfg():
    """
    从 crawlo.cfg 文件中读取 settings 模块路径

    Returns:
        settings 模块路径，如果未找到则返回 None
    """
    import os

    from crawlo.settings import loader

    settings_path = loader.settings_module_from_env()
    if not settings_path:
        root = loader.find_project_root()
        if root:
            settings_path = loader.read_crawlo_cfg(
                os.path.join(root, loader.CFG_FILENAME)
            )

    if settings_path:
        logger.debug(
            f"[ConfigLoader] 从 crawlo.cfg 读取到 settings 路径: {settings_path}"
        )

    return settings_path


def _settings_to_dict(settings: Any) -> Dict[str, Any]:
    """把 SettingManager / 映射 / settings 模块统一转成 ``{大写键: 值}``

    SettingManager 的配置存放在实例的映射里（``dir()`` 只能看到类常量），
    必须按映射接口取值；settings 模块则按模块属性取值。
    """
    if isinstance(settings, Mapping):
        items = settings.items()
    else:
        items = ((attr, getattr(settings, attr)) for attr in dir(settings))
    return {
        key: value for key, value in items if isinstance(key, str) and key.isupper()
    }


def _project_settings_dict() -> Dict[str, Any]:
    """项目 settings 转成 ``{大写键: 值}``

    加载顺序：
    1. 首先尝试从 crawlo.project.get_settings() 获取配置
    2. 如果失败，尝试从 crawlo.cfg 读取 settings 路径
    3. 最后尝试常见的 settings 模块路径
    """
    import importlib

    settings_dict: Dict[str, Any] = {}

    # 优先使用框架统一的配置获取方式
    try:
        from crawlo.project import get_settings

        settings = get_settings()
        if settings:
            settings_dict = _settings_to_dict(settings)
            logger.debug("[ConfigLoader] 成功从 crawlo.project.get_settings() 加载配置")
    except (ImportError, Exception) as e:
        logger.debug(f"[ConfigLoader] 无法从 crawlo.project 获取配置: {e}")

    # 如果未获取到配置，尝试其他方式
    if not settings_dict:
        # 尝试从 crawlo.cfg 读取 settings 路径
        settings_paths = []
        cfg_settings = _get_settings_module_from_cfg()
        if cfg_settings:
            settings_paths.append(cfg_settings)

        # 如果没有找到配置，尝试通用的 'settings' 作为备选
        if not settings_paths:
            settings_paths.append('settings')

        for settings_path in settings_paths:
            try:
                settings_module = importlib.import_module(settings_path)
                settings_dict = _settings_to_dict(settings_module)
                logger.debug(f"[ConfigLoader] 成功从 {settings_path} 加载配置")
                break
            except ImportError:
                continue
    return settings_dict


def apply_settings_config():
    """
    应用 settings.py 中的配置到通知系统
    这是一个便捷函数，用于直接从 settings 模块加载配置（覆盖各渠道已有配置）

    加载顺序见 ``_project_settings_dict``。
    """
    try:
        settings_dict = _project_settings_dict()
        if settings_dict:
            load_notification_config(settings_dict)
        else:
            logger.warning(
                "[ConfigLoader] 未找到有效的 settings 模块，通知系统将使用默认配置"
            )

    except Exception as e:
        logger.error(f"[ConfigLoader] 应用 settings 配置失败: {e}")
        logger.exception(e)
