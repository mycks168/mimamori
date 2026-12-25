"""SwitchBot Webhook ペイロードをドメインモデルへ変換する純粋関数群。"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime

from backend.entity.models import SensorEvent, TemperatureReading, WatchedDevice

OPEN_STATE_MAP: dict[str, tuple[str, str]] = {
    "open": ("open", "開きました"),
    "close": ("close", "閉じました"),
    "timeOutNotClose": ("open", "開いたままになっています"),
}


@dataclass(frozen=True)
class ParsedWebhookResult:
    """Webhook 1 件のパース結果。"""

    events: tuple[SensorEvent, ...]
    temperatures: tuple[TemperatureReading, ...]


def _extract_timestamp_utc(context: dict[str, object], fallback_utc: datetime) -> datetime:
    """SwitchBot の timeOfSample（エポックミリ秒）を UTC datetime へ変換する。"""
    raw_ms = context.get("timeOfSample")
    if isinstance(raw_ms, (int, float)) and not isinstance(raw_ms, bool) and raw_ms > 0:
        return datetime.fromtimestamp(float(raw_ms) / 1000.0, tz=UTC)
    return fallback_utc


def _resolve_device_config(
    device_id: str,
    watched_devices: tuple[WatchedDevice, ...],
) -> WatchedDevice | None:
    """監視対象設定から対象デバイスを解決する（未設定時は全機器を監視対象とみなす）。"""
    if not watched_devices:
        return WatchedDevice(device_id=device_id, label=device_id, role="both")
    for item in watched_devices:
        if item.device_id.upper() == device_id:
            return item
    return None


def _parse_activity_events(
    context: dict[str, object],
    device: WatchedDevice,
    device_type: str,
    recorded_at_utc: datetime,
) -> list[SensorEvent]:
    """開閉・人感などの活動イベントを抽出する。"""
    events: list[SensorEvent] = []
    open_state = context.get("openState")
    if isinstance(open_state, str) and open_state in OPEN_STATE_MAP:
        kind, detail = OPEN_STATE_MAP[open_state]
        events.append(
            SensorEvent(
                device_id=device.device_id,
                device_label=device.label,
                device_type=device_type,
                event_kind="open" if kind == "open" else "close",
                detail=detail,
                recorded_at_utc=recorded_at_utc,
            )
        )

    detection_state = context.get("detectionState")
    if detection_state == "DETECTED":
        events.append(
            SensorEvent(
                device_id=device.device_id,
                device_label=device.label,
                device_type=device_type,
                event_kind="motion",
                detail="動きを検知しました",
                recorded_at_utc=recorded_at_utc,
            )
        )
    elif detection_state == "NOT_DETECTED":
        events.append(
            SensorEvent(
                device_id=device.device_id,
                device_label=device.label,
                device_type=device_type,
                event_kind="clear",
                detail="動きが止まりました",
                recorded_at_utc=recorded_at_utc,
            )
        )
    return events


def _parse_temperature_reading(
    context: dict[str, object],
    device: WatchedDevice,
    recorded_at_utc: datetime,
) -> TemperatureReading | None:
    """温湿度フィールドが含まれる場合に TemperatureReading を生成する。"""
    raw_temp = context.get("temperature")
    if not isinstance(raw_temp, (int, float)) or isinstance(raw_temp, bool):
        return None
    raw_humidity = context.get("humidity")
    humidity_pct = int(raw_humidity) if isinstance(raw_humidity, (int, float)) and not isinstance(raw_humidity, bool) else None
    return TemperatureReading(
        device_id=device.device_id,
        device_label=device.label,
        temperature_c=float(raw_temp),
        humidity_pct=humidity_pct,
        recorded_at_utc=recorded_at_utc,
    )


def parse_switchbot_webhook(
    payload: dict[str, object],
    watched_devices: tuple[WatchedDevice, ...],
    now_utc: datetime | None = None,
) -> ParsedWebhookResult:
    """SwitchBot Webhook JSON を活動イベントと温湿度データへ変換する。"""
    context_obj = payload.get("context")
    if not isinstance(context_obj, dict):
        return ParsedWebhookResult(events=(), temperatures=())
    context = {str(key): value for key, value in context_obj.items()}
    device_id = str(context.get("deviceMac") or "").strip().upper()
    if not device_id:
        return ParsedWebhookResult(events=(), temperatures=())

    device = _resolve_device_config(device_id, watched_devices)
    if device is None:
        return ParsedWebhookResult(events=(), temperatures=())

    device_type = str(context.get("deviceType") or "Unknown")
    recorded_at_utc = _extract_timestamp_utc(context, now_utc or datetime.now(tz=UTC))

    events: list[SensorEvent] = []
    if device.role in ("activity", "both"):
        events = _parse_activity_events(context, device, device_type, recorded_at_utc)

    temperatures: list[TemperatureReading] = []
    if device.role in ("temperature", "both"):
        reading = _parse_temperature_reading(context, device, recorded_at_utc)
        if reading is not None:
            temperatures.append(reading)

    return ParsedWebhookResult(events=tuple(events), temperatures=tuple(temperatures))
