# -*- coding: utf-8 -*-
"""
===================================
邮件通知渠道
===================================

处理发送邮件通知消息。
"""

import smtplib
from email.mime.text import MIMEText
from email.mime.multipart import MIMEMultipart
from email.header import Header

from crawlo.logging import get_logger
from crawlo.extensions.notifications.channels.base import NotificationChannel
from crawlo.extensions.notifications.core.models import (
    NotificationMessage,
    NotificationResponse,
    ChannelType,
)


logger = get_logger(__name__)


class EmailChannel(NotificationChannel):
    """
    邮件通知渠道

    支持发送邮件通知消息。

    配置要求：
    - SMTP_HOST: SMTP 服务器地址
    - SMTP_PORT: SMTP 服务器端口
    - SMTP_USER: SMTP 用户名
    - SMTP_PASSWORD: SMTP 密码或授权码
    - SENDER_EMAIL: 发送方邮箱地址
    """

    def __init__(self):
        # 初始化配置为 None，通过 set_config() 或配置加载器设置
        self.smtp_host = None
        self.smtp_port = 587
        self.smtp_user = None
        self.smtp_password = None
        self.sender_email = None
        # 由配置加载器写入（EMAIL_TO / EMAIL_USE_TLS）
        self._to_addrs = []
        self._use_tls = True
        self.timeout = 30

    @property
    def channel_type(self) -> ChannelType:
        return ChannelType.EMAIL

    def set_config(
        self,
        smtp_host: str,
        smtp_port: int,
        smtp_user: str,
        smtp_password: str,
        sender_email: str,
    ):
        """
        设置邮件服务器配置

        Args:
            smtp_host: SMTP 服务器地址
            smtp_port: SMTP 服务器端口
            smtp_user: SMTP 用户名
            smtp_password: SMTP 密码或授权码
            sender_email: 发送方邮箱地址
        """
        self.smtp_host = smtp_host
        self.smtp_port = smtp_port
        self.smtp_user = smtp_user
        self.smtp_password = smtp_password
        self.sender_email = sender_email

    def send(self, message: NotificationMessage) -> NotificationResponse:
        """
        发送邮件通知

        Args:
            message: 通知消息

        Returns:
            通知响应
        """
        if not all(
            [self.smtp_host, self.smtp_user, self.smtp_password, self.sender_email]
        ):
            error_msg = "邮件服务器配置不完整"
            logger.error(f"[Email] {error_msg}")
            return NotificationResponse.error_response(error_msg)

        try:
            # 准备邮件内容
            recipients = message.recipients or self._to_addrs or []
            if isinstance(recipients, str):
                recipients = [recipients]
            if not recipients:
                error_msg = "未指定邮件收件人（请配置 EMAIL_TO 或传入 recipients）"
                logger.error(f"[Email] {error_msg}")
                return NotificationResponse.error_response(error_msg)
            subject = f"[{message.notification_type.value.upper()}] {message.title}"
            content = message.content

            # 创建邮件对象
            msg = MIMEMultipart()
            msg['From'] = self.sender_email
            msg['To'] = ", ".join(recipients)
            msg['Subject'] = Header(subject, 'utf-8')

            # 添加邮件正文
            msg.attach(MIMEText(content, 'plain', 'utf-8'))

            # 使用上下文管理器确保连接正确关闭
            # 465 端口为隐式 TLS（SMTPS）；其余端口按 EMAIL_USE_TLS 决定是否 STARTTLS
            if int(self.smtp_port) == 465:
                smtp_cm = smtplib.SMTP_SSL(
                    self.smtp_host, self.smtp_port, timeout=self.timeout
                )
            else:
                smtp_cm = smtplib.SMTP(
                    self.smtp_host, self.smtp_port, timeout=self.timeout
                )
            with smtp_cm as server:
                if self._use_tls and int(self.smtp_port) != 465:
                    server.starttls()  # 启用TLS加密
                server.login(self.smtp_user, self.smtp_password)

                text = msg.as_string()
                server.sendmail(self.sender_email, recipients, text)

            logger.info(f"[Email] 邮件发送成功: {subject}, 收件人: {recipients}")
            return NotificationResponse.success_response(
                message="邮件发送成功", sent_count=len(recipients)
            )

        except Exception as e:
            error_msg = f"邮件发送异常: {str(e)}"
            logger.error(f"[Email] {error_msg}")
            logger.exception(e)
            return NotificationResponse.error_response(error_msg)


def _resolve_notification_context():
    """优先从容器拿 NotificationContext，否则 fallback ctx.notifications。"""
    try:
        from crawlo.core.application import default_container
        from crawlo.core.application import NotificationContext

        if default_container.is_registered(NotificationContext):
            return default_container.resolve(NotificationContext)
    except Exception as e:
        logger.debug("Suppressed exception: %s", e)
    from crawlo.core.application import get_global_context

    return get_global_context().notifications


def get_email_channel() -> EmailChannel:
    """获取邮件通知渠道实例（DI 容器优先 + NotificationContext fallback）。"""
    try:
        from crawlo.core.application import default_container

        if default_container.is_registered(EmailChannel):
            return default_container.resolve(EmailChannel)
    except Exception as e:
        logger.debug("Suppressed exception: %s", e)
    nctx = _resolve_notification_context()
    if nctx.email_channel is None:
        inst = EmailChannel()
        nctx.email_channel = inst
        try:
            from crawlo.core.application import default_container

            default_container.register_instance(EmailChannel, inst)
        except Exception as e:
            logger.debug("Suppressed exception: %s", e)
    return nctx.email_channel
