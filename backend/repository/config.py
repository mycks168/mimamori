"""設定ファイルおよび認証情報の読み込みリポジトリ。"""

from __future__ import annotations

import os
from pathlib import Path
import secrets
from typing import cast
import yaml

from backend.common.errors import ConfigError
from backend.entity.models import (
    AppConfig,
    DeviceRole,
    MonitoringRules,
    NotifierConfig,
    WatchedDevice,
    WebhookPayloadFormat,
)

DEFAULT_CONFIG_DIR = Path.home() / ".config" / "mimamori"
DEFAULT_DB_PATH = Path.home() / ".local" / "share" / "mimamori" / "mimamori.sqlite3"
DEFAULT_TIMEZONE = "Asia/Tokyo"
DEFAULT_TEMP_POLL_MINUTES = 15
DEFAULT_CHECK_MINUTES = 10
SECRET_FILE_MODE = 0o600
VALID_ROLES = ("activity", "temperature", "both")
VALID_WEBHOOK_FORMATS = ("slack", "json")


def _read_secret_file(secret_path: Path) -> str:
    """秘密ファイルから 1 行の文字列を読み込む（未存在時は空文字）。"""
    if not secret_path.is_file():
        return ""
    return secret_path.read_text(encoding="utf-8").strip()


def _ensure_generated_secret(env_key: str, secret_path: Path) -> str:
    """環境変数または秘密ファイルからトークンを取得し、未設定なら権限 600 で自動生成する。"""
    env_value = os.environ.get(env_key, "").strip()
    if env_value:
        return env_value
    existing = _read_secret_file(secret_path)
    if existing:
        return existing
    secret_path.parent.mkdir(parents=True, exist_ok=True)
    generated = secrets.token_urlsafe(32)
    secret_path.write_text(generated + "\n", encoding="utf-8")
    secret_path.chmod(SECRET_FILE_MODE)
    return generated


def _resolve_optional_secret(env_key: str, secret_path: Path) -> str:
    """環境変数または秘密ファイルから任意の認証値を取得する。"""
    env_value = os.environ.get(env_key, "").strip()
    if env_value:
        return env_value
    return _read_secret_file(secret_path)


def _as_mapping(raw: object, section_name: str) -> dict[str, object]:
    """YAML のマッピング要素を厳格に検証して辞書へ変換する。"""
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        raise ConfigError(f"設定項目 '{section_name}' はマッピング形式で指定してください。")
    return {str(key): value for key, value in raw.items()}


def _parse_int(raw: object, default: int, field_name: str) -> int:
    """整数設定値を検証して返す。"""
    if raw is None:
        return default
    if isinstance(raw, bool) or not isinstance(raw, int):
        raise ConfigError(f"設定項目 '{field_name}' は整数で指定してください。")
    return raw


def _parse_optional_int(raw: object, default: int | None, field_name: str) -> int | None:
    """任意整数設定値を検証して返す。"""
    if raw is None:
        return default
    if isinstance(raw, bool) or not isinstance(raw, int):
        raise ConfigError(f"設定項目 '{field_name}' は整数または null で指定してください。")
    return raw


def _parse_optional_float(raw: object, default: float | None, field_name: str) -> float | None:
    """任意浮動小数点設定値を検証して返す。"""
    if raw is None:
        return default
    if isinstance(raw, bool) or not isinstance(raw, (int, float)):
        raise ConfigError(f"設定項目 '{field_name}' は数値または null で指定してください。")
    return float(raw)


def _parse_watched_devices(raw: object) -> tuple[WatchedDevice, ...]:
    """監視対象デバイス一覧をパースする。"""
    if raw is None:
        return ()
    if not isinstance(raw, list):
        raise ConfigError("設定項目 'watched_devices' はリスト形式で指定してください。")
    devices: list[WatchedDevice] = []
    for item in raw:
        mapping = _as_mapping(item, "watched_devices[]")
        device_id = str(mapping.get("device_id") or "").strip().upper()
        if not device_id:
            raise ConfigError("watched_devices の各要素には device_id が必須です。")
        label = str(mapping.get("label") or device_id).strip()
        role_raw = str(mapping.get("role") or "both").strip().lower()
        if role_raw not in VALID_ROLES:
            raise ConfigError(f"watched_devices[{device_id}].role が不正です: {role_raw}")
        devices.append(
            WatchedDevice(
                device_id=device_id,
                label=label,
                role=cast(DeviceRole, role_raw),
            )
        )
    return tuple(devices)


def _parse_rules(raw: object) -> MonitoringRules:
    """見守り判定ルール設定をパースする。"""
    mapping = _as_mapping(raw, "rules")
    defaults = MonitoringRules()
    return MonitoringRules(
        active_start_hour=_parse_int(mapping.get("active_start_hour"), defaults.active_start_hour, "rules.active_start_hour"),
        active_end_hour=_parse_int(mapping.get("active_end_hour"), defaults.active_end_hour, "rules.active_end_hour"),
        inactivity_hours=_parse_int(mapping.get("inactivity_hours"), defaults.inactivity_hours, "rules.inactivity_hours"),
        morning_deadline_hour=_parse_optional_int(
            mapping.get("morning_deadline_hour") if "morning_deadline_hour" in mapping else defaults.morning_deadline_hour,
            None,
            "rules.morning_deadline_hour",
        ),
        max_temperature_c=_parse_optional_float(
            mapping.get("max_temperature_c") if "max_temperature_c" in mapping else defaults.max_temperature_c,
            None,
            "rules.max_temperature_c",
        ),
        min_temperature_c=_parse_optional_float(
            mapping.get("min_temperature_c") if "min_temperature_c" in mapping else defaults.min_temperature_c,
            None,
            "rules.min_temperature_c",
        ),
        min_battery_pct=_parse_optional_int(
            mapping.get("min_battery_pct") if "min_battery_pct" in mapping else defaults.min_battery_pct,
            None,
            "rules.min_battery_pct",
        ),
        daily_summary_hour=_parse_optional_int(
            mapping.get("daily_summary_hour") if "daily_summary_hour" in mapping else defaults.daily_summary_hour,
            None,
            "rules.daily_summary_hour",
        ),
        alert_cooldown_minutes=_parse_int(
            mapping.get("alert_cooldown_minutes"),
            defaults.alert_cooldown_minutes,
            "rules.alert_cooldown_minutes",
        ),
    )


def _parse_single_notifier(raw: object) -> NotifierConfig:
    """通知プラグイン設定 1 件をパースする。"""
    mapping = _as_mapping(raw, "notifiers[]")
    plugin_type = str(mapping.get("type") or "").strip().lower()
    if not plugin_type:
        raise ConfigError("notifiers の各要素には type が必須です。")
    payload_format_raw = str(mapping.get("payload_format") or "slack").strip().lower()
    if payload_format_raw not in VALID_WEBHOOK_FORMATS:
        raise ConfigError(f"notifiers.payload_format が不正です: {payload_format_raw}")
    password_file_raw = str(mapping.get("password_file") or "").strip()
    password_value = _read_secret_file(Path(password_file_raw).expanduser()) if password_file_raw else ""
    to_raw = mapping.get("to_addresses")
    to_addresses = tuple(str(addr).strip() for addr in to_raw if str(addr).strip()) if isinstance(to_raw, list) else ()
    timeout_raw = _parse_optional_float(mapping.get("timeout_seconds"), 10.0, "notifiers.timeout_seconds")
    return NotifierConfig(
        plugin_type=plugin_type,
        enabled=bool(mapping.get("enabled", True)),
        url=str(mapping.get("url") or "").strip(),
        payload_format=cast(WebhookPayloadFormat, payload_format_raw),
        timeout_seconds=timeout_raw if timeout_raw is not None else 10.0,
        host=str(mapping.get("host") or "").strip(),
        port=_parse_int(mapping.get("port"), 587, "notifiers.port"),
        use_tls=bool(mapping.get("use_tls", True)),
        username=str(mapping.get("username") or "").strip(),
        password=password_value,
        from_address=str(mapping.get("from_address") or "").strip(),
        to_addresses=to_addresses,
    )


def _parse_notifiers(raw: object) -> tuple[NotifierConfig, ...]:
    """通知プラグイン設定一覧をパースする（未指定時は log のみ有効）。"""
    if raw is None:
        return (NotifierConfig(plugin_type="log", enabled=True),)
    if not isinstance(raw, list):
        raise ConfigError("設定項目 'notifiers' はリスト形式で指定してください。")
    return tuple(_parse_single_notifier(item) for item in raw)


def _load_yaml_file(config_path: Path) -> dict[str, object]:
    """YAML 設定ファイルを読み込む（未存在時は空辞書）。"""
    if not config_path.is_file():
        return {}
    try:
        loaded: object = yaml.safe_load(config_path.read_text(encoding="utf-8"))
    except yaml.YAMLError as exc:
        raise ConfigError(f"設定ファイル {config_path} の YAML 解析に失敗しました: {exc}") from exc
    return _as_mapping(loaded, str(config_path))


def load_app_config(config_dir: Path | None = None) -> AppConfig:
    """環境変数と設定ディレクトリからアプリケーション設定を構築する。"""
    base_dir = config_dir or Path(os.environ.get("MIMAMORI_CONFIG_DIR", str(DEFAULT_CONFIG_DIR))).expanduser()
    config_path = Path(os.environ.get("MIMAMORI_CONFIG_PATH", str(base_dir / "config.yaml"))).expanduser()
    db_path = Path(os.environ.get("MIMAMORI_DB_PATH", str(DEFAULT_DB_PATH))).expanduser()
    raw_config = _load_yaml_file(config_path)

    return AppConfig(
        timezone=str(raw_config.get("timezone") or DEFAULT_TIMEZONE).strip(),
        db_path=db_path,
        api_token=_ensure_generated_secret("MIMAMORI_API_TOKEN", base_dir / "api_token"),
        webhook_secret=_ensure_generated_secret("MIMAMORI_WEBHOOK_SECRET", base_dir / "webhook_secret"),
        switchbot_token=_resolve_optional_secret("SWITCHBOT_TOKEN", base_dir / "switchbot_token"),
        switchbot_secret=_resolve_optional_secret("SWITCHBOT_SECRET", base_dir / "switchbot_secret"),
        watched_devices=_parse_watched_devices(raw_config.get("watched_devices")),
        temperature_poll_interval_minutes=_parse_int(
            raw_config.get("temperature_poll_interval_minutes"),
            DEFAULT_TEMP_POLL_MINUTES,
            "temperature_poll_interval_minutes",
        ),
        check_interval_minutes=_parse_int(
            raw_config.get("check_interval_minutes"),
            DEFAULT_CHECK_MINUTES,
            "check_interval_minutes",
        ),
        rules=_parse_rules(raw_config.get("rules")),
        notifiers=_parse_notifiers(raw_config.get("notifiers")),
    )
