"""設定読み込みと SQLite ストアの単体テスト。"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from backend.common.errors import ConfigError
from backend.entity.models import AlertRecord, DeviceStatusSnapshot, SensorEvent, TemperatureReading
from backend.repository.config import load_app_config
from backend.repository.sqlite_store import SqliteMimamoriStore, _parse_iso_utc


def test_load_app_config_defaults_and_secret_generation(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """設定ファイル未存在時に既定値と権限600の秘密トークンが自動生成されることを検証する。"""
    monkeypatch.delenv("MIMAMORI_API_TOKEN", raising=False)
    monkeypatch.delenv("MIMAMORI_WEBHOOK_SECRET", raising=False)
    monkeypatch.delenv("SWITCHBOT_TOKEN", raising=False)
    monkeypatch.delenv("SWITCHBOT_SECRET", raising=False)
    monkeypatch.setenv("MIMAMORI_CONFIG_PATH", str(tmp_path / "config.yaml"))
    monkeypatch.setenv("MIMAMORI_DB_PATH", str(tmp_path / "mimamori.sqlite3"))

    first = load_app_config(config_dir=tmp_path)
    second = load_app_config(config_dir=tmp_path)

    assert first.api_token == second.api_token
    assert first.webhook_secret == second.webhook_secret
    assert (tmp_path / "api_token").stat().st_mode & 0o777 == 0o600
    assert first.timezone == "Asia/Tokyo"
    assert first.notifiers[0].plugin_type == "log"


def test_load_app_config_yaml_and_env_override(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """YAML 設定と環境変数・パスワードファイル読み込みを検証する。"""
    pass_file = tmp_path / "smtp_pass"
    pass_file.write_text("secret-pass\n", encoding="utf-8")
    cfg_file = tmp_path / "config.yaml"
    cfg_file.write_text(
        f"""
timezone: UTC
temperature_poll_interval_minutes: 20
check_interval_minutes: 5
watched_devices:
  - device_id: "aa11bb22"
    label: "冷蔵庫"
    role: "activity"
rules:
  active_start_hour: 7
  active_end_hour: 21
  inactivity_hours: 6
  morning_deadline_hour: null
  max_temperature_c: 30
  min_temperature_c: null
  daily_summary_hour: 20
  alert_cooldown_minutes: 120
notifiers:
  - type: webhook
    enabled: true
    url: "https://example.invalid/hook"
    payload_format: "json"
    timeout_seconds: 5
  - type: smtp
    enabled: false
    host: "smtp.example.invalid"
    port: 587
    use_tls: true
    username: "user"
    password_file: "{pass_file}"
    from_address: "from@example.invalid"
    to_addresses: ["to@example.invalid"]
""",
        encoding="utf-8",
    )
    monkeypatch.setenv("MIMAMORI_CONFIG_PATH", str(cfg_file))
    monkeypatch.setenv("MIMAMORI_DB_PATH", str(tmp_path / "db.sqlite3"))
    monkeypatch.setenv("MIMAMORI_API_TOKEN", "env-api-token")
    monkeypatch.setenv("MIMAMORI_WEBHOOK_SECRET", "env-hook-secret")
    monkeypatch.setenv("SWITCHBOT_TOKEN", "sb-token")
    monkeypatch.setenv("SWITCHBOT_SECRET", "sb-secret")

    cfg = load_app_config(config_dir=tmp_path)
    assert cfg.api_token == "env-api-token"
    assert cfg.webhook_secret == "env-hook-secret"
    assert cfg.switchbot_token == "sb-token"
    assert cfg.watched_devices[0].device_id == "AA11BB22"
    assert cfg.rules.morning_deadline_hour is None
    assert cfg.rules.max_temperature_c == 30.0
    assert cfg.rules.min_temperature_c is None
    assert cfg.notifiers[1].password == "secret-pass"
    assert cfg.notifiers[1].to_addresses == ("to@example.invalid",)


@pytest.mark.parametrize(
    "yaml_text",
    [
        "a: [unclosed",
        "- list_root",
        "watched_devices: not_a_list",
        "watched_devices:\n  - label: missing_id",
        "watched_devices:\n  - device_id: AA\n    role: invalid_role",
        "rules:\n  active_start_hour: true",
        "rules:\n  morning_deadline_hour: 'bad'",
        "rules:\n  max_temperature_c: 'bad'",
        "notifiers: not_a_list",
        "notifiers:\n  - enabled: true",
        "notifiers:\n  - type: webhook\n    payload_format: xml",
    ],
)
def test_load_app_config_validation_errors(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, yaml_text: str) -> None:
    """不正な YAML 設定で ConfigError が送出されることを検証する。"""
    cfg_file = tmp_path / "config.yaml"
    cfg_file.write_text(yaml_text, encoding="utf-8")
    monkeypatch.setenv("MIMAMORI_CONFIG_PATH", str(cfg_file))
    monkeypatch.setenv("MIMAMORI_DB_PATH", str(tmp_path / "db.sqlite3"))
    monkeypatch.setenv("MIMAMORI_API_TOKEN", "tok")
    monkeypatch.setenv("MIMAMORI_WEBHOOK_SECRET", "sec")

    with pytest.raises(ConfigError):
        load_app_config(config_dir=tmp_path)


def test_sqlite_store_crud_and_queries(tmp_path: Path) -> None:
    """SQLite ストアのイベント・温湿度・アラート保存と検索を検証する。"""
    store = SqliteMimamoriStore(tmp_path / "mimamori.sqlite3")
    assert store.get_latest_activity_event() is None
    assert store.get_latest_temperature_reading() is None
    assert store.get_latest_alert_by_key("inactivity") is None

    naive_dt = _parse_iso_utc("2026-12-24T01:00:00")
    assert naive_dt.tzinfo == UTC

    now = datetime(2026, 12, 24, 5, 0, tzinfo=UTC)
    store.add_sensor_event(
        SensorEvent(
            device_id="DEV1",
            device_label="冷蔵庫",
            device_type="WoContact",
            event_kind="open",
            detail="開きました",
            recorded_at_utc=now,
        )
    )
    store.add_temperature_reading(
        TemperatureReading(
            device_id="HUB1",
            device_label="リビング",
            temperature_c=23.5,
            humidity_pct=48,
            recorded_at_utc=now,
        )
    )
    store.add_alert_record(
        AlertRecord(
            alert_key="inactivity",
            alert_kind="inactivity",
            severity="warning",
            title="無反応",
            message="8時間経過",
            sent_at_utc=now,
        )
    )

    latest_event = store.get_latest_activity_event()
    assert latest_event is not None
    assert latest_event.device_id == "DEV1"
    assert len(store.list_sensor_events(now - timedelta(hours=1))) == 1

    latest_temp = store.get_latest_temperature_reading()
    assert latest_temp is not None
    assert latest_temp.temperature_c == 23.5
    assert len(store.list_temperature_readings(now - timedelta(hours=1))) == 1

    latest_alert = store.get_latest_alert_by_key("inactivity")
    assert latest_alert is not None
    assert latest_alert.title == "無反応"
    assert len(store.list_recent_alerts()) == 1

    assert store.get_device_status("DEV1") is None
    store.upsert_device_status(
        DeviceStatusSnapshot(
            device_id="DEV1",
            device_label="冷蔵庫",
            temperature_c=None,
            humidity_pct=None,
            brightness="bright",
            battery_pct=95,
            recorded_at_utc=now,
        )
    )
    saved_status = store.get_device_status("DEV1")
    assert saved_status is not None
    assert saved_status.brightness == "bright"
    assert saved_status.battery_pct == 95
    assert len(store.list_device_statuses()) == 1
