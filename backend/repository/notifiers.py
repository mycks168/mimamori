"""差し替え可能な通知プラグイン群とファクトリレジストリ。"""

from __future__ import annotations

from collections.abc import Callable
from email.message import EmailMessage
import smtplib

import httpx

from backend.common.errors import ConfigError, ExternalApiError
from backend.common.logging import log_event
from backend.entity.models import NotificationMessage, NotificationPlugin, NotifierConfig

NotifierFactory = Callable[[NotifierConfig], NotificationPlugin]


class LogNotifier:
    """構造化ログへ通知内容を出力する組み込みプラグイン。"""

    @property
    def plugin_name(self) -> str:
        """プラグイン識別名を返す。"""
        return "log"

    def send(self, message: NotificationMessage) -> None:
        """通知内容を標準エラーの構造化ログへ出力する。"""
        log_event(
            "INFO",
            "mimamori_notification",
            {
                "alert_key": message.alert_key,
                "alert_kind": message.alert_kind,
                "severity": message.severity,
                "title": message.title,
                "body": message.body,
            },
        )


class WebhookNotifier:
    """Slack Incoming Webhook 等の汎用 HTTP Webhook 通知プラグイン。"""

    def __init__(self, config: NotifierConfig) -> None:
        """送信先 URL・ペイロード形式・タイムアウトを検証して保持する。"""
        if not config.url:
            raise ConfigError("webhook 通知プラグインには url の指定が必要です。")
        self._url = config.url
        self._payload_format = config.payload_format
        self._timeout_seconds = config.timeout_seconds

    @property
    def plugin_name(self) -> str:
        """プラグイン識別名を返す。"""
        return f"webhook({self._payload_format})"

    def send(self, message: NotificationMessage) -> None:
        """設定された形式で Webhook エンドポイントへ POST 送信する。"""
        payload: dict[str, str]
        if self._payload_format == "slack":
            payload = {"text": f"[{message.severity.upper()}] {message.title}\n{message.body}"}
        else:
            payload = {
                "alert_key": message.alert_key,
                "alert_kind": message.alert_kind,
                "severity": message.severity,
                "title": message.title,
                "body": message.body,
                "created_at_utc": message.created_at_utc.isoformat(),
            }
        try:
            with httpx.Client(timeout=self._timeout_seconds) as client:
                response = client.post(self._url, json=payload)
                response.raise_for_status()
        except httpx.HTTPError as exc:
            raise ExternalApiError(f"Webhook 通知送信に失敗しました ({self._url}): {exc}") from exc


class SmtpNotifier:
    """SMTP 経由でメール通知を送信する組み込みプラグイン。"""

    def __init__(self, config: NotifierConfig) -> None:
        """SMTP 接続先と宛先設定を検証して保持する。"""
        if not config.host or not config.from_address or not config.to_addresses:
            raise ConfigError("smtp 通知プラグインには host / from_address / to_addresses が必要です。")
        self._config = config

    @property
    def plugin_name(self) -> str:
        """プラグイン識別名を返す。"""
        return f"smtp({self._config.host})"

    def send(self, message: NotificationMessage) -> None:
        """SMTP サーバへ接続して通知メールを送信する。"""
        mail = EmailMessage()
        mail["Subject"] = f"[mimamori:{message.severity}] {message.title}"
        mail["From"] = self._config.from_address
        mail["To"] = ", ".join(self._config.to_addresses)
        mail.set_content(message.body)
        try:
            with smtplib.SMTP(self._config.host, self._config.port, timeout=self._config.timeout_seconds) as server:
                if self._config.use_tls:
                    server.starttls()
                if self._config.username:
                    server.login(self._config.username, self._config.password)
                server.send_message(mail)
        except OSError as exc:
            raise ExternalApiError(f"SMTP 通知送信に失敗しました ({self._config.host}): {exc}") from exc


def _create_builtin_registry() -> dict[str, NotifierFactory]:
    """組み込み通知プラグインのファクトリ辞書を返す。"""
    return {
        "log": lambda _cfg: LogNotifier(),
        "webhook": WebhookNotifier,
        "smtp": SmtpNotifier,
    }


def build_notifiers(
    configs: tuple[NotifierConfig, ...],
    extra_factories: dict[str, NotifierFactory] | None = None,
) -> list[NotificationPlugin]:
    """有効な通知設定からプラグインインスタンス一覧を構築する。"""
    registry = _create_builtin_registry()
    if extra_factories:
        registry.update(extra_factories)
    plugins: list[NotificationPlugin] = []
    for cfg in configs:
        if not cfg.enabled:
            continue
        factory = registry.get(cfg.plugin_type)
        if factory is None:
            raise ConfigError(f"未対応の通知プラグイン種別です: {cfg.plugin_type}")
        plugins.append(factory(cfg))
    return plugins
