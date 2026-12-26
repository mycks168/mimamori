"""ドメインエンティティおよび設定・通知モデル定義。"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Literal, Protocol

DeviceRole = Literal["activity", "temperature", "both"]
EventKind = Literal["open", "close", "motion", "clear", "brightness", "telemetry"]
AlertKind = Literal["inactivity", "morning_missing", "high_temp", "low_temp", "low_battery", "daily_summary"]
AlertSeverity = Literal["info", "warning", "critical"]
WebhookPayloadFormat = Literal["slack", "json"]


@dataclass(frozen=True)
class WatchedDevice:
    """監視対象として登録された SwitchBot デバイス設定。"""

    device_id: str
    label: str
    role: DeviceRole = "both"


@dataclass(frozen=True)
class MonitoringRules:
    """見守り異常検知・日次サマリーの判定ルール。"""

    active_start_hour: int = 6
    active_end_hour: int = 22
    inactivity_hours: int = 8
    morning_deadline_hour: int | None = 10
    max_temperature_c: float | None = 29.0
    min_temperature_c: float | None = 10.0
    min_battery_pct: int | None = 20
    daily_summary_hour: int | None = 21
    alert_cooldown_minutes: int = 180


@dataclass(frozen=True)
class NotifierConfig:
    """通知プラグイン 1 件分の設定。"""

    plugin_type: str
    enabled: bool = True
    url: str = ""
    payload_format: WebhookPayloadFormat = "slack"
    timeout_seconds: float = 10.0
    host: str = ""
    port: int = 587
    use_tls: bool = True
    username: str = ""
    password: str = ""
    from_address: str = ""
    to_addresses: tuple[str, ...] = ()


@dataclass(frozen=True)
class AppConfig:
    """アプリケーション全体の設定と認証情報。"""

    timezone: str
    db_path: Path
    api_token: str
    webhook_secret: str
    switchbot_token: str
    switchbot_secret: str
    watched_devices: tuple[WatchedDevice, ...]
    temperature_poll_interval_minutes: int
    check_interval_minutes: int
    rules: MonitoringRules
    notifiers: tuple[NotifierConfig, ...]


@dataclass(frozen=True)
class SensorEvent:
    """センサー活動イベント（開閉・人感等）。"""

    device_id: str
    device_label: str
    device_type: str
    event_kind: EventKind
    detail: str
    recorded_at_utc: datetime


@dataclass(frozen=True)
class TemperatureReading:
    """室温・湿度測定値。"""

    device_id: str
    device_label: str
    temperature_c: float
    humidity_pct: int | None
    recorded_at_utc: datetime


@dataclass(frozen=True)
class DeviceStatusSnapshot:
    """SwitchBot API ポーリングで取得したデバイスの最新状態（温湿度・明るさ・電池残量）。"""

    device_id: str
    device_label: str
    temperature_c: float | None
    humidity_pct: int | None
    brightness: str | None
    battery_pct: int | None
    recorded_at_utc: datetime


@dataclass(frozen=True)
class AlertRecord:
    """送信済みアラート・サマリーの記録。"""

    alert_key: str
    alert_kind: AlertKind
    severity: AlertSeverity
    title: str
    message: str
    sent_at_utc: datetime


@dataclass(frozen=True)
class NotificationMessage:
    """通知プラグインへ渡す標準メッセージ。"""

    alert_key: str
    alert_kind: AlertKind
    severity: AlertSeverity
    title: str
    body: str
    created_at_utc: datetime


@dataclass(frozen=True)
class SwitchBotDeviceInfo:
    """SwitchBot API から取得したデバイス概要。"""

    device_id: str
    device_name: str
    device_type: str
    hub_device_id: str


class NotificationPlugin(Protocol):
    """差し替え可能な通知プラグインの共通インタフェース。"""

    @property
    def plugin_name(self) -> str:
        """プラグイン識別名を返す。"""
        ...

    def send(self, message: NotificationMessage) -> None:
        """通知メッセージを送信する。"""
        ...
