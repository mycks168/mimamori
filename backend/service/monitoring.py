"""見守り異常検知・日次サマリー生成の純粋判定サービス。"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from zoneinfo import ZoneInfo

from backend.entity.models import (
    DeviceStatusSnapshot,
    MonitoringRules,
    NotificationMessage,
    SensorEvent,
    TemperatureReading,
)

SECONDS_PER_HOUR = 3600.0


@dataclass(frozen=True)
class EvaluationInput:
    """見守り判定に必要なスナップショット入力。"""

    now_utc: datetime
    timezone: str
    rules: MonitoringRules
    latest_activity: SensorEvent | None
    today_events: tuple[SensorEvent, ...]
    latest_temperature: TemperatureReading | None
    today_temperatures: tuple[TemperatureReading, ...]
    device_statuses: tuple[DeviceStatusSnapshot, ...] = ()


def _evaluate_inactivity(data: EvaluationInput, local_now: datetime) -> NotificationMessage | None:
    """活動時間帯の長時間無反応を判定する。"""
    rules = data.rules
    if not (rules.active_start_hour <= local_now.hour < rules.active_end_hour):
        return None
    if data.latest_activity is None:
        return None
    elapsed_hours = (data.now_utc - data.latest_activity.recorded_at_utc).total_seconds() / SECONDS_PER_HOUR
    if elapsed_hours < rules.inactivity_hours:
        return None
    local_last = data.latest_activity.recorded_at_utc.astimezone(ZoneInfo(data.timezone))
    return NotificationMessage(
        alert_key="inactivity",
        alert_kind="inactivity",
        severity="warning",
        title=f"無反応アラート（{elapsed_hours:.1f}時間反応なし）",
        body=(
            f"最後の反応（{data.latest_activity.device_label} / {data.latest_activity.detail}）から "
            f"{elapsed_hours:.1f}時間経過しています（最終: {local_last.strftime('%m/%d %H:%M')}）。"
        ),
        created_at_utc=data.now_utc,
    )


def _evaluate_morning_missing(data: EvaluationInput, local_now: datetime) -> NotificationMessage | None:
    """朝の基準時刻までに当日活動が 0 件の状態を判定する。"""
    rules = data.rules
    if rules.morning_deadline_hour is None:
        return None
    if not (rules.morning_deadline_hour <= local_now.hour < rules.active_end_hour):
        return None
    if len(data.today_events) > 0:
        return None
    return NotificationMessage(
        alert_key=f"morning_missing:{local_now.strftime('%Y-%m-%d')}",
        alert_kind="morning_missing",
        severity="warning",
        title="朝の未活動アラート",
        body=f"{local_now.strftime('%H:%M')} 時点で本日のセンサー反応がまだ確認できていません。",
        created_at_utc=data.now_utc,
    )


def _evaluate_temperature(data: EvaluationInput) -> NotificationMessage | None:
    """最新室温の高温・低温異常を判定する。"""
    reading = data.latest_temperature
    if reading is None:
        return None
    rules = data.rules
    humidity_text = f" / 湿度 {reading.humidity_pct}%" if reading.humidity_pct is not None else ""
    if rules.max_temperature_c is not None and reading.temperature_c >= rules.max_temperature_c:
        return NotificationMessage(
            alert_key=f"high_temp:{reading.device_id}",
            alert_kind="high_temp",
            severity="warning",
            title=f"高温アラート（{reading.temperature_c:.1f}℃）",
            body=f"{reading.device_label} の室温が {reading.temperature_c:.1f}℃{humidity_text} です（上限 {rules.max_temperature_c:.1f}℃）。",
            created_at_utc=data.now_utc,
        )
    if rules.min_temperature_c is not None and reading.temperature_c <= rules.min_temperature_c:
        return NotificationMessage(
            alert_key=f"low_temp:{reading.device_id}",
            alert_kind="low_temp",
            severity="warning",
            title=f"低温アラート（{reading.temperature_c:.1f}℃）",
            body=f"{reading.device_label} の室温が {reading.temperature_c:.1f}℃{humidity_text} です（下限 {rules.min_temperature_c:.1f}℃）。",
            created_at_utc=data.now_utc,
        )
    return None


def _evaluate_daily_summary(data: EvaluationInput, local_now: datetime) -> NotificationMessage | None:
    """日次見守りサマリー通知を生成する。"""
    summary_hour = data.rules.daily_summary_hour
    if summary_hour is None or local_now.hour < summary_hour:
        return None
    event_count = len(data.today_events)
    if data.today_temperatures:
        temps = [item.temperature_c for item in data.today_temperatures]
        temp_summary = f"室温 {min(temps):.1f}℃〜{max(temps):.1f}℃"
    else:
        temp_summary = "室温データなし"
    return NotificationMessage(
        alert_key=f"daily_summary:{local_now.strftime('%Y-%m-%d')}",
        alert_kind="daily_summary",
        severity="info",
        title=f"本日の見守りレポート（{local_now.strftime('%m/%d')}）",
        body=f"本日のセンサー反応は {event_count} 件、{temp_summary} でした。",
        created_at_utc=data.now_utc,
    )


def _evaluate_low_battery(data: EvaluationInput) -> list[NotificationMessage]:
    """電池残量が下限以下のセンサーについて低電池アラートを生成する。"""
    threshold = data.rules.min_battery_pct
    if threshold is None:
        return []
    messages: list[NotificationMessage] = []
    for status in data.device_statuses:
        if status.battery_pct is None or status.battery_pct > threshold:
            continue
        messages.append(
            NotificationMessage(
                alert_key=f"low_battery:{status.device_id}",
                alert_kind="low_battery",
                severity="warning",
                title=f"電池低下アラート（{status.device_label} {status.battery_pct}%）",
                body=f"{status.device_label} の電池残量が {status.battery_pct}% です（しきい値 {threshold}%）。早めの電池交換をおすすめします。",
                created_at_utc=data.now_utc,
            )
        )
    return messages


def evaluate_monitoring_alerts(data: EvaluationInput) -> list[NotificationMessage]:
    """見守りスナップショットから発火すべき通知候補一覧を返す。"""
    local_now = data.now_utc.astimezone(ZoneInfo(data.timezone))
    candidates = [
        _evaluate_inactivity(data, local_now),
        _evaluate_morning_missing(data, local_now),
        _evaluate_temperature(data),
        _evaluate_daily_summary(data, local_now),
    ]
    results = [item for item in candidates if item is not None]
    results.extend(_evaluate_low_battery(data))
    return results
