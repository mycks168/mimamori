"""Webhook パーサーと見守り判定ロジックの単体テスト。"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from backend.entity.models import DeviceStatusSnapshot, MonitoringRules, SensorEvent, TemperatureReading, WatchedDevice
from backend.service.monitoring import EvaluationInput, evaluate_monitoring_alerts
from backend.service.webhook_parser import parse_switchbot_webhook


def test_parse_switchbot_webhook_all_cases() -> None:
    """開閉・人感・温湿度・監視対象フィルタ・不正ペイロードの解析を検証する。"""
    now = datetime(2026, 12, 24, 5, 0, tzinfo=UTC)
    assert parse_switchbot_webhook({}, (), now_utc=now).events == ()
    assert parse_switchbot_webhook({"context": {}}, (), now_utc=now).events == ()

    watched = (
        WatchedDevice(device_id="AA11", label="冷蔵庫", role="activity"),
        WatchedDevice(device_id="BB22", label="リビングハブ", role="temperature"),
    )
    ignored = parse_switchbot_webhook({"context": {"deviceMac": "ZZ99", "openState": "open"}}, watched, now_utc=now)
    assert ignored.events == ()

    contact_payload: dict[str, object] = {
        "context": {
            "deviceMac": "aa11",
            "deviceType": "WoContact",
            "openState": "open",
            "detectionState": "DETECTED",
            "timeOfSample": 1700000000000,
        }
    }
    parsed_contact = parse_switchbot_webhook(contact_payload, watched, now_utc=now)
    assert len(parsed_contact.events) == 2
    assert parsed_contact.events[0].event_kind == "open"
    assert parsed_contact.events[1].event_kind == "motion"

    clear_payload: dict[str, object] = {
        "context": {
            "deviceMac": "aa11",
            "openState": "close",
            "detectionState": "NOT_DETECTED",
        }
    }
    parsed_clear = parse_switchbot_webhook(clear_payload, watched, now_utc=now)
    assert [item.event_kind for item in parsed_clear.events] == ["close", "clear"]

    temp_payload: dict[str, object] = {
        "context": {
            "deviceMac": "bb22",
            "temperature": 25.4,
            "humidity": 45,
        }
    }
    parsed_temp = parse_switchbot_webhook(temp_payload, watched, now_utc=now)
    assert len(parsed_temp.temperatures) == 1
    assert parsed_temp.temperatures[0].temperature_c == 25.4

    no_temp = parse_switchbot_webhook({"context": {"deviceMac": "bb22"}}, watched, now_utc=now)
    assert no_temp.temperatures == ()

    unfiltered = parse_switchbot_webhook({"context": {"deviceMac": "cc33", "openState": "timeOutNotClose"}}, (), now_utc=now)
    assert unfiltered.events[0].device_label == "CC33"


def test_evaluate_monitoring_alerts_all_rules() -> None:
    """無反応・朝の未活動・高温・低温・日次サマリー・正常時の判定を検証する。"""
    # JST 12:00 (UTC 03:00)
    noon_utc = datetime(2026, 12, 24, 3, 0, tzinfo=UTC)
    old_event = SensorEvent(
        device_id="AA11",
        device_label="冷蔵庫",
        device_type="WoContact",
        event_kind="open",
        detail="開きました",
        recorded_at_utc=noon_utc - timedelta(hours=9),
    )
    hot_temp = TemperatureReading(
        device_id="BB22",
        device_label="リビング",
        temperature_c=30.5,
        humidity_pct=60,
        recorded_at_utc=noon_utc,
    )
    alerts = evaluate_monitoring_alerts(
        EvaluationInput(
            now_utc=noon_utc,
            timezone="Asia/Tokyo",
            rules=MonitoringRules(),
            latest_activity=old_event,
            today_events=(),
            latest_temperature=hot_temp,
            today_temperatures=(hot_temp,),
        )
    )
    assert {item.alert_kind for item in alerts} == {"inactivity", "morning_missing", "high_temp"}

    # 低温 + 活動あり + 夜21:00（日次サマリー）
    night_utc = datetime(2026, 12, 24, 12, 0, tzinfo=UTC)
    recent_event = SensorEvent(
        device_id="AA11",
        device_label="冷蔵庫",
        device_type="WoContact",
        event_kind="open",
        detail="開きました",
        recorded_at_utc=night_utc - timedelta(hours=1),
    )
    cold_temp = TemperatureReading(
        device_id="BB22",
        device_label="リビング",
        temperature_c=8.0,
        humidity_pct=None,
        recorded_at_utc=night_utc,
    )
    night_alerts = evaluate_monitoring_alerts(
        EvaluationInput(
            now_utc=night_utc,
            timezone="Asia/Tokyo",
            rules=MonitoringRules(morning_deadline_hour=None),
            latest_activity=recent_event,
            today_events=(recent_event,),
            latest_temperature=cold_temp,
            today_temperatures=(cold_temp,),
        )
    )
    assert {item.alert_kind for item in night_alerts} == {"low_temp", "daily_summary"}

    # 深夜帯・データなし・サマリー無効時は通知ゼロ
    midnight_utc = datetime(2026, 12, 24, 15, 0, tzinfo=UTC)
    quiet_alerts = evaluate_monitoring_alerts(
        EvaluationInput(
            now_utc=midnight_utc,
            timezone="Asia/Tokyo",
            rules=MonitoringRules(daily_summary_hour=None),
            latest_activity=None,
            today_events=(),
            latest_temperature=None,
            today_temperatures=(),
        )
    )
    assert quiet_alerts == []

    # 日中・最新イベントなし・室温正常・日次サマリー室温データなし
    normal_temp = TemperatureReading(
        device_id="BB22",
        device_label="リビング",
        temperature_c=22.0,
        humidity_pct=50,
        recorded_at_utc=night_utc,
    )
    summary_only = evaluate_monitoring_alerts(
        EvaluationInput(
            now_utc=night_utc,
            timezone="Asia/Tokyo",
            rules=MonitoringRules(morning_deadline_hour=10),
            latest_activity=None,
            today_events=(recent_event,),
            latest_temperature=normal_temp,
            today_temperatures=(),
        )
    )
    assert [item.alert_kind for item in summary_only] == ["daily_summary"]
    assert "室温データなし" in summary_only[0].body

    # 低電池アラート（しきい値以下のみ発火、None / 正常残量はスキップ、ルール無効時は発火なし）
    statuses = (
        DeviceStatusSnapshot("D1", "冷蔵庫", None, None, "bright", 15, night_utc),
        DeviceStatusSnapshot("D2", "トイレ", None, None, "dim", 80, night_utc),
        DeviceStatusSnapshot("D3", "ハブ", None, None, None, None, night_utc),
    )
    battery_alerts = evaluate_monitoring_alerts(
        EvaluationInput(
            now_utc=night_utc,
            timezone="Asia/Tokyo",
            rules=MonitoringRules(daily_summary_hour=None, min_battery_pct=20),
            latest_activity=recent_event,
            today_events=(recent_event,),
            latest_temperature=normal_temp,
            today_temperatures=(),
            device_statuses=statuses,
        )
    )
    assert [item.alert_key for item in battery_alerts] == ["low_battery:D1"]

    disabled_battery = evaluate_monitoring_alerts(
        EvaluationInput(
            now_utc=night_utc,
            timezone="Asia/Tokyo",
            rules=MonitoringRules(daily_summary_hour=None, min_battery_pct=None),
            latest_activity=recent_event,
            today_events=(recent_event,),
            latest_temperature=normal_temp,
            today_temperatures=(),
            device_statuses=statuses,
        )
    )
    assert disabled_battery == []
