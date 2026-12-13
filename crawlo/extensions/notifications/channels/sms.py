# -*- coding: utf-8 -*-
"""
===================================
短信通知渠道
===================================

处理发送短信通知消息。

1.8 起弃用（方案 5.4，b1 核对补警告）：从未集成任何短信服务商，``send()`` 总是返回失败；
``SmsChannel.send()`` 与 ``get_sms_channel()`` 发出 DeprecationWarning，计划 2.0 删除。
框架内部（通知器注册、配置加载）经 ``_sms_channel()`` 取实例，不触发警告。
"""

import warnings

from crawlo.logging import get_logger
from crawlo.utils.app_state import notification_state
from crawlo.extensions.notifications.channels.base import NotificationChannel
from crawlo.extensions.notifications.core.models import (
    NotificationMessage,
    NotificationResponse,
    ChannelType,
)


logger = get_logger(__name__)


class SmsChannel(NotificationChannel):
    """
    短信通知渠道

    支持发送短信通知消息。
    注意：当前尚未集成任何短信服务商API（如阿里云、腾讯云等），send() 总是返回失败响应。
    """

    def __init__(self):
        # 初始化配置为 None，通过 set_config() 或配置加载器设置
        self.provider = 'aliyun'  # 默认使用阿里云
        self.access_key_id = None
        self.access_key_secret = None
        self.sign_name = None

    @property
    def channel_type(self) -> ChannelType:
        return ChannelType.SMS

    def set_config(
        self, provider: str, access_key_id: str, access_key_secret: str, sign_name: str
    ):
        """
        设置短信服务配置

        Args:
            provider: 短信服务商 ('aliyun', 'tencent', etc.)
            access_key_id: 访问密钥ID
            access_key_secret: 访问密钥Secret
            sign_name: 短信签名
        """
        self.provider = provider
        self.access_key_id = access_key_id
        self.access_key_secret = access_key_secret
        self.sign_name = sign_name

    def send(self, message: NotificationMessage) -> NotificationResponse:
        """
        发送短信通知

        Args:
            message: 通知消息

        Returns:
            通知响应
        """
        warnings.warn(
            "SmsChannel 已弃用（计划 2.0 删除）：尚未集成任何短信服务商，发送总是失败；"
            "请改用 dingtalk / feishu / wecom / email 渠道",
            DeprecationWarning,
            stacklevel=2,
        )
        if not all([self.access_key_id, self.access_key_secret, self.sign_name]):
            error_msg = "短信服务配置不完整"
            logger.error(f"[SMS] {error_msg}")
            return NotificationResponse.error_response(error_msg)

        if not message.recipients:
            error_msg = "未指定短信接收号码"
            logger.error(f"[SMS] {error_msg}")
            return NotificationResponse.error_response(error_msg)

        # 尚未集成任何短信服务商 API：如实返回失败，而不是假装发送成功
        error_msg = (
            f"短信发送未实现：尚未集成短信服务商 '{self.provider}' 的 API，消息未发送"
        )
        logger.error(f"[SMS] {error_msg}")
        return NotificationResponse.error_response(error_msg)


def get_sms_channel() -> SmsChannel:
    """获取短信通知渠道实例（实例存于 NotificationContext）。

    .. deprecated:: 1.8
        短信渠道从未实现，计划 2.0 删除。
    """
    warnings.warn(
        "get_sms_channel() 已弃用（计划 2.0 删除）：短信渠道从未实现，发送总是失败；"
        "请改用 dingtalk / feishu / wecom / email 渠道",
        DeprecationWarning,
        stacklevel=2,
    )
    return _sms_channel()


def _sms_channel() -> SmsChannel:
    """框架内部取短信渠道单例（不告警）。"""
    nctx = notification_state()
    if nctx.sms_channel is None:
        inst = SmsChannel()
        nctx.sms_channel = inst
    return nctx.sms_channel
