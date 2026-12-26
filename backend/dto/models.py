"""API レスポンス DTO 定義。"""

from __future__ import annotations

from pydantic import BaseModel


class HealthResponse(BaseModel):
    """ヘルスチェック応答。"""

    status: str
    watched_device_count: int


class WebhookReceiveResponse(BaseModel):
    """Webhook 受信応答。"""

    status: str
    recorded_events: int
    recorded_temperatures: int


class SensorEventResponse(BaseModel):
    """センサーイベント 1 件の応答モデル。"""

    device_id: str
    device_label: str
    device_type: str
    event_kind: str
    detail: str
    recorded_at_utc: str


class TemperatureReadingResponse(BaseModel):
    """温湿度測定値 1 件の応答モデル。"""

    device_id: str
    device_label: str
    temperature_c: float
    humidity_pct: int | None
    recorded_at_utc: str


class DeviceStatusResponse(BaseModel):
    """センサー最新状態（明るさ・電池残量）の応答モデル。"""

    device_id: str
    device_label: str
    brightness: str | None
    battery_pct: int | None
    updated_at_utc: str


class AlertResponse(BaseModel):
    """アラート履歴 1 件の応答モデル。"""

    alert_key: str
    alert_kind: str
    severity: str
    title: str
    message: str
    sent_at_utc: str


class StatusResponse(BaseModel):
    """見守り現在状態サマリー応答。"""

    status: str
    timezone: str
    last_activity_at_utc: str | None
    last_activity_label: str | None
    hours_since_last_activity: float | None
    today_event_count: int
    latest_temperature: TemperatureReadingResponse | None
    device_statuses: list[DeviceStatusResponse]
    recent_alerts: list[AlertResponse]


class EventsListResponse(BaseModel):
    """センサーイベント一覧応答。"""

    total_count: int
    items: list[SensorEventResponse]


class TemperaturesListResponse(BaseModel):
    """温湿度履歴一覧応答。"""

    total_count: int
    items: list[TemperatureReadingResponse]


class CheckRunResponse(BaseModel):
    """手動チェック実行結果応答。"""

    polled_temperatures: int
    triggered_alerts: list[AlertResponse]
    failed_notifiers: list[str]
