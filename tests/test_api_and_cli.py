"""ユースケース・FastAPI・CLI・エントリーポイントの結合テスト。"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from pathlib import Path

from fastapi.testclient import TestClient
import pytest

from backend.api.app import _background_monitor_loop, create_app
from backend.cli.main import cli_entry, run_cli
from backend.common.errors import ExternalApiError
from backend.entity.models import (
    AppConfig,
    DeviceStatusSnapshot,
    MonitoringRules,
    NotificationMessage,
    NotifierConfig,
    SwitchBotDeviceInfo,
    WatchedDevice,
)
from backend.main import serve_entry
from backend.repository.sqlite_store import SqliteMimamoriStore
from backend.repository.switchbot_client import SwitchBotClient
from backend.scenario.mimamori_usecase import MimamoriUseCase


def _make_config(tmp_path: Path, switchbot_token: str = "sb-tok", switchbot_secret: str = "sb-sec") -> AppConfig:
    """テスト用 AppConfig を生成する。"""
    return AppConfig(
        timezone="Asia/Tokyo",
        db_path=tmp_path / "mimamori.sqlite3",
        api_token="test-api-token",
        webhook_secret="test-hook-secret",
        switchbot_token=switchbot_token,
        switchbot_secret=switchbot_secret,
        watched_devices=(
            WatchedDevice(device_id="DEV1", label="冷蔵庫", role="activity"),
            WatchedDevice(device_id="HUB1", label="リビング", role="temperature"),
        ),
        temperature_poll_interval_minutes=15,
        check_interval_minutes=10,
        rules=MonitoringRules(alert_cooldown_minutes=180),
        notifiers=(NotifierConfig(plugin_type="log", enabled=True),),
    )


class _StubSwitchBotClient(SwitchBotClient):
    """SwitchBot API 応答を差し替えるテスト用スタブ。"""

    def __init__(self, fail_temp: bool = False, brightness: str | None = "bright", recorded_at: datetime | None = None) -> None:
        """ダミー認証情報で初期化する。"""
        super().__init__("tok", "sec")
        self._fail_temp = fail_temp
        self._brightness = brightness
        self._recorded_at = recorded_at

    def fetch_device_status(self, device_id: str, device_label: str) -> DeviceStatusSnapshot:
        """温湿度・明るさ・電池残量を返す（または例外を送出する）。"""
        if self._fail_temp:
            raise ExternalApiError("poll failed")
        is_hub = device_id == "HUB1"
        return DeviceStatusSnapshot(
            device_id=device_id,
            device_label=device_label,
            temperature_c=31.0 if is_hub else None,
            humidity_pct=55 if is_hub else None,
            brightness=None if is_hub else self._brightness,
            battery_pct=None if is_hub else 85,
            recorded_at_utc=self._recorded_at or datetime.now(tz=UTC),
        )


class _FailingNotifier:
    """送信時に必ず失敗するテスト用通知プラグイン。"""

    @property
    def plugin_name(self) -> str:
        """プラグイン名を返す。"""
        return "failing"

    def send(self, _message: NotificationMessage) -> None:
        """例外を送出する。"""
        raise RuntimeError("boom")


def test_usecase_poll_cooldown_and_notifier_failure(tmp_path: Path) -> None:
    """温湿度ポーリング・重複送信抑止・プラグイン失敗継続を検証する。"""
    cfg = _make_config(tmp_path)
    store = SqliteMimamoriStore(cfg.db_path)
    noon = datetime(2026, 12, 24, 3, 0, tzinfo=UTC)

    usecase = MimamoriUseCase(
        config=cfg,
        store=store,
        notifiers=[_FailingNotifier()],
        switchbot_client=_StubSwitchBotClient(brightness=None, recorded_at=noon),
    )
    first = usecase.run_monitoring_check(now_utc=noon)
    assert first.polled_temperatures == 1
    assert len(first.triggered_alerts) == 2
    assert "failing" in first.failed_notifiers

    # 当日送信済み（morning_missing）およびクールダウン内（high_temp）のため再送されない
    second = usecase.run_monitoring_check(now_utc=noon + timedelta(minutes=30), poll_temperatures=False)
    assert second.triggered_alerts == []

    # 明るさ変化の初回記録と、同値 2 回目のスキップを検証
    bright_uc = MimamoriUseCase(
        config=cfg,
        store=store,
        notifiers=[],
        switchbot_client=_StubSwitchBotClient(brightness="bright", recorded_at=noon),
    )
    bright_uc.run_monitoring_check(now_utc=noon + timedelta(minutes=35), poll_temperatures=True)
    bright_uc.run_monitoring_check(now_utc=noon + timedelta(minutes=40), poll_temperatures=True)
    assert len(store.list_sensor_events(noon - timedelta(hours=1))) == 1

    # 認証未設定・ポーリング失敗時は安全に 0 件で継続
    no_sb = MimamoriUseCase(config=_make_config(tmp_path, "", ""), store=store, notifiers=[], switchbot_client=None)
    assert no_sb.run_monitoring_check(now_utc=noon).polled_temperatures == 0
    no_cred = MimamoriUseCase(
        config=_make_config(tmp_path, "", ""),
        store=store,
        notifiers=[],
        switchbot_client=_StubSwitchBotClient(),
    )
    assert no_cred.run_monitoring_check(now_utc=noon).polled_temperatures == 0
    fail_sb = MimamoriUseCase(config=cfg, store=store, notifiers=[], switchbot_client=_StubSwitchBotClient(fail_temp=True))
    assert fail_sb.run_monitoring_check(now_utc=noon + timedelta(hours=4)).polled_temperatures == 0


def test_fastapi_endpoints_and_auth(tmp_path: Path) -> None:
    """全 HTTP エンドポイント・認証・静的アセット・lifespan を検証する。"""
    cfg = _make_config(tmp_path)
    app = create_app(cfg, enable_background_loop=True, switchbot_client=_StubSwitchBotClient())
    auth_header = {"Authorization": f"Bearer {cfg.api_token}"}

    with TestClient(app) as client:
        assert client.get("/api/health").json()["status"] == "ok"
        assert client.get("/api/status").status_code == 401
        assert client.get("/api/status", headers={"Authorization": "Bearer wrong"}).status_code == 401

        assert client.post("/api/webhook/switchbot/wrong", json={}).status_code == 401
        assert client.post(f"/api/webhook/switchbot/{cfg.webhook_secret}", json=["bad"]).status_code == 400

        hook_resp = client.post(
            f"/api/webhook/switchbot/{cfg.webhook_secret}",
            json={"context": {"deviceMac": "DEV1", "deviceType": "WoContact", "openState": "open"}},
        )
        assert hook_resp.status_code == 200
        assert hook_resp.json()["recorded_events"] == 1

        temp_hook_resp = client.post(
            f"/api/webhook/switchbot/{cfg.webhook_secret}",
            json={"context": {"deviceMac": "HUB1", "deviceType": "WoHub2", "temperature": 22.5, "humidity": 44}},
        )
        assert temp_hook_resp.status_code == 200
        assert temp_hook_resp.json()["recorded_temperatures"] == 1

        check_resp = client.post("/api/checks/run", headers=auth_header)
        assert check_resp.status_code == 200
        assert check_resp.json()["polled_temperatures"] == 1

        status_resp = client.get("/api/status", headers=auth_header)
        assert status_resp.status_code == 200
        assert status_resp.json()["today_event_count"] == 2
        assert len(status_resp.json()["device_statuses"]) == 1

        assert client.get("/api/events?hours=24&limit=10", headers=auth_header).json()["total_count"] == 2
        assert client.get("/api/temperatures?hours=24", headers=auth_header).json()["total_count"] == 2

        assert client.get("/").status_code == 200
        assert client.get("/static/app.js").status_code == 200
        assert client.get("/static/secret.txt").status_code == 400


def test_background_monitor_loop_handles_error(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """バックグラウンド監視ループの 1 サイクル実行と例外耐性を検証する。"""
    cfg = _make_config(tmp_path)
    usecase = MimamoriUseCase(config=cfg, store=SqliteMimamoriStore(cfg.db_path), notifiers=[])
    call_count = 0

    async def fake_sleep(_sec: float) -> None:
        """2 回目でキャンセルしてループを終了させる。"""
        nonlocal call_count
        call_count += 1
        if call_count > 1:
            raise asyncio.CancelledError

    def boom() -> None:
        """監視チェック例外を再現する。"""
        raise RuntimeError("transient error")

    monkeypatch.setattr("backend.api.app.asyncio.sleep", fake_sleep)
    monkeypatch.setattr(usecase, "run_monitoring_check", boom)

    with pytest.raises(asyncio.CancelledError):
        asyncio.run(_background_monitor_loop(usecase, 0.01))


def test_cli_and_serve_entry(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    """CLI 全サブコマンドと serve_entry の動作を検証する。"""
    cfg = _make_config(tmp_path)
    monkeypatch.setattr("backend.cli.main.load_app_config", lambda: cfg)
    monkeypatch.setattr("backend.main.load_app_config", lambda: cfg)

    served: list[tuple[str, int]] = []
    monkeypatch.setattr("backend.cli.main.uvicorn.run", lambda _app, host, port: served.append((host, port)))
    monkeypatch.setattr("backend.main.uvicorn.run", lambda _app, host, port: served.append((host, port)))

    assert run_cli(["serve", "--host", "127.0.0.1", "--port", "9999"]) == 0
    serve_entry()
    assert len(served) == 2

    monkeypatch.setattr("backend.cli.main.SwitchBotClient", lambda _tok, _sec: _StubSwitchBotClient())
    assert run_cli(["check"]) == 0
    assert "温湿度取得" in capsys.readouterr().out
    assert run_cli(["check", "--json", "--no-poll"]) == 0
    assert "polled_temperatures" in capsys.readouterr().out

    class StubSbMgmt:
        """CLI SwitchBot 管理コマンド用スタブ。"""

        def list_devices(self) -> list[SwitchBotDeviceInfo]:
            """ダミー機器一覧を返す。"""
            return [SwitchBotDeviceInfo("DEV1", "冷蔵庫", "Contact Sensor", "HUB1")]

        def setup_webhook(self, _url: str) -> None:
            """登録成功。"""

        def query_webhooks(self) -> list[str]:
            """登録済み URL を返す。"""
            return ["https://example.invalid/hook"]

        def delete_webhook(self, _url: str) -> None:
            """削除成功。"""

    monkeypatch.setattr("backend.cli.main.SwitchBotClient", lambda _tok, _sec: StubSbMgmt())
    assert run_cli(["devices"]) == 0
    assert "DEV1" in capsys.readouterr().out
    assert run_cli(["webhook-setup", "--url", "https://example.invalid/hook"]) == 0
    assert run_cli(["webhook-status"]) == 0
    assert run_cli(["webhook-delete", "--url", "https://example.invalid/hook"]) == 0

    class ErrorSbMgmt:
        """ドメインエラーを送出するスタブ。"""

        def list_devices(self) -> list[SwitchBotDeviceInfo]:
            """ExternalApiError を送出する。"""
            raise ExternalApiError("api failed")

    monkeypatch.setattr("backend.cli.main.SwitchBotClient", lambda _tok, _sec: ErrorSbMgmt())
    assert run_cli(["devices"]) == 1
    assert "E-3001" in capsys.readouterr().err

    monkeypatch.setattr("backend.cli.main.run_cli", lambda: 0)
    with pytest.raises(SystemExit) as exc_info:
        cli_entry()
    assert exc_info.value.code == 0
