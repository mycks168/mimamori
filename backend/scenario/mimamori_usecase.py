"""見守りアプリの主要ユースケース（Webhook 受信・定期判定・状態照会）。"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

from backend.common.errors import ExternalApiError
from backend.common.logging import log_event
from backend.dto.models import (
    AlertResponse,
    CheckRunResponse,
    DeviceStatusResponse,
    EventsListResponse,
    SensorEventResponse,
    StatusResponse,
    TemperatureReadingResponse,
    TemperaturesListResponse,
    WebhookReceiveResponse,
)
from backend.entity.models import (
    AlertRecord,
    AppConfig,
    DeviceStatusSnapshot,
    NotificationMessage,
    NotificationPlugin,
    SensorEvent,
    TemperatureReading,
)
from backend.repository.sqlite_store import SqliteMimamoriStore
from backend.repository.switchbot_client import SwitchBotClient
from backend.service.monitoring import SECONDS_PER_HOUR, EvaluationInput, evaluate_monitoring_alerts
from backend.service.webhook_parser import parse_switchbot_webhook


def _to_event_response(event: SensorEvent) -> SensorEventResponse:
    """SensorEvent を API 応答 DTO へ変換する。"""
    return SensorEventResponse(
        device_id=event.device_id,
        device_label=event.device_label,
        device_type=event.device_type,
        event_kind=event.event_kind,
        detail=event.detail,
        recorded_at_utc=event.recorded_at_utc.astimezone(UTC).isoformat(),
    )


def _to_temperature_response(reading: TemperatureReading) -> TemperatureReadingResponse:
    """TemperatureReading を API 応答 DTO へ変換する。"""
    return TemperatureReadingResponse(
        device_id=reading.device_id,
        device_label=reading.device_label,
        temperature_c=reading.temperature_c,
        humidity_pct=reading.humidity_pct,
        recorded_at_utc=reading.recorded_at_utc.astimezone(UTC).isoformat(),
    )


BRIGHTNESS_LABELS: dict[str, str] = {
    "bright": "明るくなりました",
    "dim": "暗くなりました",
}


def _to_device_status_response(status: DeviceStatusSnapshot) -> DeviceStatusResponse:
    """DeviceStatusSnapshot を API 応答 DTO へ変換する。"""
    return DeviceStatusResponse(
        device_id=status.device_id,
        device_label=status.device_label,
        brightness=status.brightness,
        battery_pct=status.battery_pct,
        updated_at_utc=status.recorded_at_utc.astimezone(UTC).isoformat(),
    )


def _to_alert_response(record: AlertRecord) -> AlertResponse:
    """AlertRecord を API 応答 DTO へ変換する。"""
    return AlertResponse(
        alert_key=record.alert_key,
        alert_kind=record.alert_kind,
        severity=record.severity,
        title=record.title,
        message=record.message,
        sent_at_utc=record.sent_at_utc.astimezone(UTC).isoformat(),
    )


def _start_of_local_day_utc(now_utc: datetime, timezone: str) -> datetime:
    """指定タイムゾーンにおける当日 00:00:00 の UTC 時刻を返す。"""
    local_now = now_utc.astimezone(ZoneInfo(timezone))
    local_midnight = local_now.replace(hour=0, minute=0, second=0, microsecond=0)
    return local_midnight.astimezone(UTC)


class MimamoriUseCase:
    """見守りシステムのシナリオ統合クラス。"""

    def __init__(
        self,
        config: AppConfig,
        store: SqliteMimamoriStore,
        notifiers: list[NotificationPlugin],
        switchbot_client: SwitchBotClient | None = None,
    ) -> None:
        """設定・永続化ストア・通知プラグイン・SwitchBot クライアントを受け取る。"""
        self._config = config
        self._store = store
        self._notifiers = notifiers
        self._switchbot = switchbot_client

    def handle_switchbot_webhook(
        self,
        payload: dict[str, object],
        now_utc: datetime | None = None,
    ) -> WebhookReceiveResponse:
        """SwitchBot Webhook イベントを解析し、監視対象であれば SQLite へ保存する。"""
        parsed = parse_switchbot_webhook(payload, self._config.watched_devices, now_utc=now_utc)
        for event in parsed.events:
            self._store.add_sensor_event(event)
        for reading in parsed.temperatures:
            self._store.add_temperature_reading(reading)
        return WebhookReceiveResponse(
            status="ok",
            recorded_events=len(parsed.events),
            recorded_temperatures=len(parsed.temperatures),
        )

    def _record_brightness_change(self, snapshot: DeviceStatusSnapshot) -> None:
        """明るさが前回記録値から変化した場合のみタイムラインイベントを記録する。"""
        if snapshot.brightness is None:
            return
        previous = self._store.get_device_status(snapshot.device_id)
        if previous is not None and previous.brightness == snapshot.brightness:
            return
        detail = BRIGHTNESS_LABELS.get(snapshot.brightness, f"明るさ: {snapshot.brightness}")
        self._store.add_sensor_event(
            SensorEvent(
                device_id=snapshot.device_id,
                device_label=snapshot.device_label,
                device_type="StatusPoll",
                event_kind="brightness",
                detail=detail,
                recorded_at_utc=snapshot.recorded_at_utc,
            )
        )

    def _poll_device_statuses(self) -> int:
        """監視対象デバイスの温湿度・明るさ・電池残量を取得して記録する。"""
        if self._switchbot is None:
            return 0
        if not self._config.switchbot_token or not self._config.switchbot_secret:
            return 0
        polled_temps = 0
        for device in self._config.watched_devices:
            try:
                snapshot = self._switchbot.fetch_device_status(device.device_id, device.label)
            except ExternalApiError as exc:
                log_event("WARNING", "device_status_poll_failed", {"device_id": device.device_id, "detail": exc.detail})
                continue
            if snapshot.temperature_c is not None and device.role in ("temperature", "both"):
                self._store.add_temperature_reading(
                    TemperatureReading(
                        device_id=snapshot.device_id,
                        device_label=snapshot.device_label,
                        temperature_c=snapshot.temperature_c,
                        humidity_pct=snapshot.humidity_pct,
                        recorded_at_utc=snapshot.recorded_at_utc,
                    )
                )
                polled_temps += 1
            if snapshot.brightness is not None or snapshot.battery_pct is not None:
                self._record_brightness_change(snapshot)
                self._store.upsert_device_status(snapshot)
        return polled_temps

    def _should_send_alert(self, message: NotificationMessage, now_utc: datetime) -> bool:
        """クールダウン期間内または当日送信済みでないかを判定する。"""
        latest = self._store.get_latest_alert_by_key(message.alert_key)
        if latest is None:
            return True
        if message.alert_kind in ("daily_summary", "morning_missing"):
            return False
        cooldown = timedelta(minutes=self._config.rules.alert_cooldown_minutes)
        return (now_utc - latest.sent_at_utc) >= cooldown

    def _dispatch_message(self, message: NotificationMessage) -> list[str]:
        """全通知プラグインへ送信し、失敗したプラグイン名一覧を返す。"""
        failed: list[str] = []
        for plugin in self._notifiers:
            try:
                plugin.send(message)
            except Exception as exc:
                failed.append(plugin.plugin_name)
                log_event(
                    "ERROR",
                    "notifier_failed",
                    {"plugin": plugin.plugin_name, "alert_key": message.alert_key, "detail": str(exc)},
                )
        return failed

    def run_monitoring_check(
        self,
        now_utc: datetime | None = None,
        poll_temperatures: bool = True,
    ) -> CheckRunResponse:
        """温湿度取得・見守り異常判定・通知送信を 1 サイクル実行する。"""
        current_utc = now_utc or datetime.now(tz=UTC)
        polled_count = self._poll_device_statuses() if poll_temperatures else 0
        day_start_utc = _start_of_local_day_utc(current_utc, self._config.timezone)

        evaluation_input = EvaluationInput(
            now_utc=current_utc,
            timezone=self._config.timezone,
            rules=self._config.rules,
            latest_activity=self._store.get_latest_activity_event(),
            today_events=tuple(self._store.list_sensor_events(day_start_utc, limit=500)),
            latest_temperature=self._store.get_latest_temperature_reading(),
            today_temperatures=tuple(self._store.list_temperature_readings(day_start_utc)),
            device_statuses=tuple(self._store.list_device_statuses()),
        )
        candidates = evaluate_monitoring_alerts(evaluation_input)

        triggered: list[AlertResponse] = []
        failed_notifiers: list[str] = []
        for message in candidates:
            if not self._should_send_alert(message, current_utc):
                continue
            failed_notifiers.extend(self._dispatch_message(message))
            record = AlertRecord(
                alert_key=message.alert_key,
                alert_kind=message.alert_kind,
                severity=message.severity,
                title=message.title,
                message=message.body,
                sent_at_utc=current_utc,
            )
            self._store.add_alert_record(record)
            triggered.append(_to_alert_response(record))

        return CheckRunResponse(
            polled_temperatures=polled_count,
            triggered_alerts=triggered,
            failed_notifiers=failed_notifiers,
        )

    def get_status(self, now_utc: datetime | None = None) -> StatusResponse:
        """現在の見守り状態サマリーを返す。"""
        current_utc = now_utc or datetime.now(tz=UTC)
        day_start_utc = _start_of_local_day_utc(current_utc, self._config.timezone)
        latest_activity = self._store.get_latest_activity_event()
        today_events = self._store.list_sensor_events(day_start_utc, limit=500)
        latest_temp = self._store.get_latest_temperature_reading()
        recent_alerts = self._store.list_recent_alerts(limit=10)

        hours_since: float | None = None
        if latest_activity is not None:
            hours_since = round((current_utc - latest_activity.recorded_at_utc).total_seconds() / SECONDS_PER_HOUR, 2)

        is_warning = hours_since is not None and hours_since >= self._config.rules.inactivity_hours
        return StatusResponse(
            status="warning" if is_warning else "ok",
            timezone=self._config.timezone,
            last_activity_at_utc=latest_activity.recorded_at_utc.astimezone(UTC).isoformat() if latest_activity else None,
            last_activity_label=f"{latest_activity.device_label} ({latest_activity.detail})" if latest_activity else None,
            hours_since_last_activity=hours_since,
            today_event_count=len(today_events),
            latest_temperature=_to_temperature_response(latest_temp) if latest_temp else None,
            device_statuses=[_to_device_status_response(item) for item in self._store.list_device_statuses()],
            recent_alerts=[_to_alert_response(item) for item in recent_alerts],
        )

    def get_events(self, hours: int = 24, limit: int = 100, now_utc: datetime | None = None) -> EventsListResponse:
        """直近 N 時間の活動イベント一覧を返す。"""
        since_utc = (now_utc or datetime.now(tz=UTC)) - timedelta(hours=hours)
        items = [_to_event_response(event) for event in self._store.list_sensor_events(since_utc, limit=limit)]
        return EventsListResponse(total_count=len(items), items=items)

    def get_temperatures(self, hours: int = 24, now_utc: datetime | None = None) -> TemperaturesListResponse:
        """直近 N 時間の温湿度履歴を返す。"""
        since_utc = (now_utc or datetime.now(tz=UTC)) - timedelta(hours=hours)
        items = [_to_temperature_response(reading) for reading in self._store.list_temperature_readings(since_utc)]
        return TemperaturesListResponse(total_count=len(items), items=items)
