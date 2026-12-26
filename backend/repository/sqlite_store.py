"""SQLite による見守りイベント・温湿度・アラート履歴リポジトリ。"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
import sqlite3
from typing import cast

from backend.entity.models import (
    AlertKind,
    AlertRecord,
    AlertSeverity,
    DeviceStatusSnapshot,
    EventKind,
    SensorEvent,
    TemperatureReading,
)

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS sensor_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    device_id TEXT NOT NULL,
    device_label TEXT NOT NULL,
    device_type TEXT NOT NULL,
    event_kind TEXT NOT NULL,
    detail TEXT NOT NULL,
    recorded_at_utc TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_sensor_events_time ON sensor_events (recorded_at_utc);

CREATE TABLE IF NOT EXISTS temperature_readings (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    device_id TEXT NOT NULL,
    device_label TEXT NOT NULL,
    temperature_c REAL NOT NULL,
    humidity_pct INTEGER,
    recorded_at_utc TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_temperature_readings_time ON temperature_readings (recorded_at_utc);

CREATE TABLE IF NOT EXISTS device_statuses (
    device_id TEXT PRIMARY KEY,
    device_label TEXT NOT NULL,
    brightness TEXT,
    battery_pct INTEGER,
    updated_at_utc TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS alert_history (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    alert_key TEXT NOT NULL,
    alert_kind TEXT NOT NULL,
    severity TEXT NOT NULL,
    title TEXT NOT NULL,
    message TEXT NOT NULL,
    sent_at_utc TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_alert_history_key_time ON alert_history (alert_key, sent_at_utc);
"""


def _parse_iso_utc(raw: str) -> datetime:
    """ISO 8601 文字列を UTC タイムゾーン付き datetime へ復元する。"""
    parsed = datetime.fromisoformat(raw)
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC)


def _row_to_event(row: sqlite3.Row) -> SensorEvent:
    """SQLite 行を SensorEvent エンティティへ変換する。"""
    return SensorEvent(
        device_id=str(row["device_id"]),
        device_label=str(row["device_label"]),
        device_type=str(row["device_type"]),
        event_kind=cast(EventKind, str(row["event_kind"])),
        detail=str(row["detail"]),
        recorded_at_utc=_parse_iso_utc(str(row["recorded_at_utc"])),
    )


def _row_to_temperature(row: sqlite3.Row) -> TemperatureReading:
    """SQLite 行を TemperatureReading エンティティへ変換する。"""
    return TemperatureReading(
        device_id=str(row["device_id"]),
        device_label=str(row["device_label"]),
        temperature_c=float(row["temperature_c"]),
        humidity_pct=int(row["humidity_pct"]) if row["humidity_pct"] is not None else None,
        recorded_at_utc=_parse_iso_utc(str(row["recorded_at_utc"])),
    )


def _row_to_alert(row: sqlite3.Row) -> AlertRecord:
    """SQLite 行を AlertRecord エンティティへ変換する。"""
    return AlertRecord(
        alert_key=str(row["alert_key"]),
        alert_kind=cast(AlertKind, str(row["alert_kind"])),
        severity=cast(AlertSeverity, str(row["severity"])),
        title=str(row["title"]),
        message=str(row["message"]),
        sent_at_utc=_parse_iso_utc(str(row["sent_at_utc"])),
    )


def _row_to_device_status(row: sqlite3.Row) -> DeviceStatusSnapshot:
    """SQLite 行を DeviceStatusSnapshot エンティティへ変換する。"""
    return DeviceStatusSnapshot(
        device_id=str(row["device_id"]),
        device_label=str(row["device_label"]),
        temperature_c=None,
        humidity_pct=None,
        brightness=str(row["brightness"]) if row["brightness"] is not None else None,
        battery_pct=int(row["battery_pct"]) if row["battery_pct"] is not None else None,
        recorded_at_utc=_parse_iso_utc(str(row["updated_at_utc"])),
    )


class SqliteMimamoriStore:
    """見守りデータを SQLite 単一ファイルへ永続化するリポジトリ。"""

    def __init__(self, db_path: Path) -> None:
        """DB パスを設定し、必要なテーブルを初期化する。"""
        self._db_path = db_path
        self._db_path.parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as conn:
            conn.executescript(SCHEMA_SQL)

    def _connect(self) -> sqlite3.Connection:
        """SQLite コネクションを開く。"""
        conn = sqlite3.connect(self._db_path)
        conn.row_factory = sqlite3.Row
        return conn

    def add_sensor_event(self, event: SensorEvent) -> None:
        """センサー活動イベントを 1 件記録する。"""
        with self._connect() as conn:
            conn.execute(
                "INSERT INTO sensor_events (device_id, device_label, device_type, event_kind, detail, recorded_at_utc) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (
                    event.device_id,
                    event.device_label,
                    event.device_type,
                    event.event_kind,
                    event.detail,
                    event.recorded_at_utc.astimezone(UTC).isoformat(),
                ),
            )

    def add_temperature_reading(self, reading: TemperatureReading) -> None:
        """温湿度測定値を 1 件記録する。"""
        with self._connect() as conn:
            conn.execute(
                "INSERT INTO temperature_readings (device_id, device_label, temperature_c, humidity_pct, recorded_at_utc) "
                "VALUES (?, ?, ?, ?, ?)",
                (
                    reading.device_id,
                    reading.device_label,
                    reading.temperature_c,
                    reading.humidity_pct,
                    reading.recorded_at_utc.astimezone(UTC).isoformat(),
                ),
            )

    def add_alert_record(self, record: AlertRecord) -> None:
        """送信済みアラート・サマリー履歴を 1 件記録する。"""
        with self._connect() as conn:
            conn.execute(
                "INSERT INTO alert_history (alert_key, alert_kind, severity, title, message, sent_at_utc) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (
                    record.alert_key,
                    record.alert_kind,
                    record.severity,
                    record.title,
                    record.message,
                    record.sent_at_utc.astimezone(UTC).isoformat(),
                ),
            )

    def list_sensor_events(self, since_utc: datetime, limit: int = 100) -> list[SensorEvent]:
        """指定時刻以降のセンサーイベントを新しい順で返す。"""
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT device_id, device_label, device_type, event_kind, detail, recorded_at_utc "
                "FROM sensor_events WHERE recorded_at_utc >= ? ORDER BY recorded_at_utc DESC LIMIT ?",
                (since_utc.astimezone(UTC).isoformat(), limit),
            ).fetchall()
        return [_row_to_event(row) for row in rows]

    def get_latest_activity_event(self) -> SensorEvent | None:
        """最新のセンサー活動イベントを 1 件返す（未記録時は None）。"""
        with self._connect() as conn:
            row = conn.execute(
                "SELECT device_id, device_label, device_type, event_kind, detail, recorded_at_utc "
                "FROM sensor_events ORDER BY recorded_at_utc DESC LIMIT 1"
            ).fetchone()
        return _row_to_event(row) if row is not None else None

    def list_temperature_readings(self, since_utc: datetime) -> list[TemperatureReading]:
        """指定時刻以降の温湿度履歴を時系列昇順で返す。"""
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT device_id, device_label, temperature_c, humidity_pct, recorded_at_utc "
                "FROM temperature_readings WHERE recorded_at_utc >= ? ORDER BY recorded_at_utc ASC",
                (since_utc.astimezone(UTC).isoformat(),),
            ).fetchall()
        return [_row_to_temperature(row) for row in rows]

    def get_latest_temperature_reading(self) -> TemperatureReading | None:
        """最新の温湿度測定値を 1 件返す（未記録時は None）。"""
        with self._connect() as conn:
            row = conn.execute(
                "SELECT device_id, device_label, temperature_c, humidity_pct, recorded_at_utc "
                "FROM temperature_readings ORDER BY recorded_at_utc DESC LIMIT 1"
            ).fetchone()
        return _row_to_temperature(row) if row is not None else None

    def get_latest_alert_by_key(self, alert_key: str) -> AlertRecord | None:
        """指定キーの最新アラート送信記録を返す（未送信時は None）。"""
        with self._connect() as conn:
            row = conn.execute(
                "SELECT alert_key, alert_kind, severity, title, message, sent_at_utc "
                "FROM alert_history WHERE alert_key = ? ORDER BY sent_at_utc DESC LIMIT 1",
                (alert_key,),
            ).fetchone()
        return _row_to_alert(row) if row is not None else None

    def list_recent_alerts(self, limit: int = 20) -> list[AlertRecord]:
        """直近のアラート送信履歴を新しい順で返す。"""
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT alert_key, alert_kind, severity, title, message, sent_at_utc "
                "FROM alert_history ORDER BY sent_at_utc DESC LIMIT ?",
                (limit,),
            ).fetchall()
        return [_row_to_alert(row) for row in rows]

    def upsert_device_status(self, snapshot: DeviceStatusSnapshot) -> None:
        """デバイスの最新明るさ・電池残量を保存（既存時は上書き）する。"""
        with self._connect() as conn:
            conn.execute(
                "INSERT INTO device_statuses (device_id, device_label, brightness, battery_pct, updated_at_utc) "
                "VALUES (?, ?, ?, ?, ?) "
                "ON CONFLICT(device_id) DO UPDATE SET "
                "device_label = excluded.device_label, "
                "brightness = excluded.brightness, "
                "battery_pct = excluded.battery_pct, "
                "updated_at_utc = excluded.updated_at_utc",
                (
                    snapshot.device_id,
                    snapshot.device_label,
                    snapshot.brightness,
                    snapshot.battery_pct,
                    snapshot.recorded_at_utc.astimezone(UTC).isoformat(),
                ),
            )

    def get_device_status(self, device_id: str) -> DeviceStatusSnapshot | None:
        """指定デバイスの保存済み最新状態を返す（未記録時は None）。"""
        with self._connect() as conn:
            row = conn.execute(
                "SELECT device_id, device_label, brightness, battery_pct, updated_at_utc "
                "FROM device_statuses WHERE device_id = ?",
                (device_id,),
            ).fetchone()
        return _row_to_device_status(row) if row is not None else None

    def list_device_statuses(self) -> list[DeviceStatusSnapshot]:
        """全デバイスの保存済み最新状態をラベル順で返す。"""
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT device_id, device_label, brightness, battery_pct, updated_at_utc "
                "FROM device_statuses ORDER BY device_label ASC"
            ).fetchall()
        return [_row_to_device_status(row) for row in rows]
