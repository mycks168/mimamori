"""SwitchBot API クライアントと通知プラグインの単体テスト。"""

from __future__ import annotations

from datetime import UTC, datetime
from email.message import EmailMessage

import httpx
import pytest

from backend.common.errors import ConfigError, ExternalApiError
from backend.entity.models import NotificationMessage, NotifierConfig
from backend.repository.notifiers import (
    LogNotifier,
    SmtpNotifier,
    WebhookNotifier,
    build_notifiers,
)
from backend.repository.switchbot_client import SwitchBotClient, build_switchbot_auth_headers


def _sample_message() -> NotificationMessage:
    """テスト用の標準通知メッセージを返す。"""
    return NotificationMessage(
        alert_key="inactivity",
        alert_kind="inactivity",
        severity="warning",
        title="テスト通知",
        body="本文です",
        created_at_utc=datetime(2026, 12, 24, 5, 0, tzinfo=UTC),
    )


class _StubHttpResponse:
    """httpx.Response 代替スタブ。"""

    def __init__(self, payload: object = None) -> None:
        """返却ペイロードを保持する。"""
        self._payload = payload

    def raise_for_status(self) -> None:
        """成功レスポンスとして何もしない。"""

    def json(self) -> object:
        """ペイロードを返す。"""
        return self._payload


class _SequenceHttpClient:
    """事前登録したペイロードを順番に返す httpx.Client スタブ。"""

    queue: list[object] = []

    def __init__(self, timeout: float) -> None:
        """タイムアウト値を受け取る。"""
        self.timeout = timeout

    def __enter__(self) -> _SequenceHttpClient:
        """コンテキスト開始。"""
        return self

    def __exit__(self, *args: object) -> None:
        """コンテキスト終了。"""

    def request(self, _method: str, _url: str, headers: dict[str, str], json: object) -> _StubHttpResponse:
        """キュー先頭のペイロードを返す。"""
        assert "sign" in headers
        _ = json
        return _StubHttpResponse(self.queue.pop(0))


class _ErrorHttpClient:
    """常に ConnectError を送出する httpx.Client スタブ。"""

    def __init__(self, timeout: float) -> None:
        """タイムアウト値を受け取る。"""
        self.timeout = timeout

    def __enter__(self) -> _ErrorHttpClient:
        """コンテキスト開始。"""
        return self

    def __exit__(self, *args: object) -> None:
        """コンテキスト終了。"""

    def request(self, *_args: object, **_kwargs: object) -> object:
        """通信エラーを送出する。"""
        raise httpx.ConnectError("network down")


class _WebhookStubClient:
    """Webhook POST 送信を記録する httpx.Client スタブ。"""

    posted: list[dict[str, str]] = []

    def __init__(self, timeout: float) -> None:
        """タイムアウト値を受け取る。"""
        self.timeout = timeout

    def __enter__(self) -> _WebhookStubClient:
        """コンテキスト開始。"""
        return self

    def __exit__(self, *args: object) -> None:
        """コンテキスト終了。"""

    def post(self, url: str, json: dict[str, str]) -> _StubHttpResponse:
        """送信ペイロードを記録し、fail URL では例外を送出する。"""
        if "fail" in url:
            raise httpx.ConnectError("timeout")
        self.posted.append(json)
        return _StubHttpResponse()


class _FakeSmtpServer:
    """smtplib.SMTP 代替スタブ。"""

    sent_mails: list[EmailMessage] = []

    def __init__(self, host: str, port: int, timeout: float) -> None:
        """fail ホスト時は接続エラーを送出する。"""
        _ = (port, timeout)
        if host == "fail.invalid":
            raise OSError("smtp unreachable")

    def __enter__(self) -> _FakeSmtpServer:
        """コンテキスト開始。"""
        return self

    def __exit__(self, *args: object) -> None:
        """コンテキスト終了。"""

    def starttls(self) -> None:
        """TLS 開始。"""

    def login(self, _user: str, _pw: str) -> None:
        """ログイン成功。"""

    def send_message(self, mail: EmailMessage) -> None:
        """送信メールを記録する。"""
        self.sent_mails.append(mail)


def test_build_switchbot_auth_headers() -> None:
    """HMAC-SHA256 署名ヘッダ生成と未設定エラーを検証する。"""
    headers = build_switchbot_auth_headers("tok", "sec")
    assert headers["Authorization"] == "tok"
    assert headers["sign"]
    with pytest.raises(ConfigError):
        build_switchbot_auth_headers("", "sec")


def test_switchbot_client_operations(monkeypatch: pytest.MonkeyPatch) -> None:
    """SwitchBot API の一覧・温湿度・Webhook 管理を検証する。"""
    _SequenceHttpClient.queue = [
        {
            "statusCode": 100,
            "body": {
                "deviceList": [
                    {"deviceId": "dev1", "deviceName": "冷蔵庫", "deviceType": "Contact Sensor", "hubDeviceId": "hub1"},
                    "ignored_non_dict",
                ]
            },
        },
        {"statusCode": 100, "body": {}},
        {"statusCode": 100, "body": {"temperature": 24.2, "humidity": 52}},
        {"statusCode": 100, "body": {"openState": "open"}},
        {"statusCode": 100, "body": {}},
        {"statusCode": 100, "body": {"urls": ["https://example.invalid/hook"]}},
        {"statusCode": 100, "body": {}},
        {"statusCode": 100, "body": {}},
    ]
    monkeypatch.setattr(httpx, "Client", _SequenceHttpClient)
    client = SwitchBotClient("tok", "sec")

    devices = client.list_devices()
    assert len(devices) == 1
    assert devices[0].device_id == "DEV1"
    assert client.list_devices() == []

    reading = client.fetch_temperature("hub1", "リビング")
    assert reading is not None
    assert reading.temperature_c == 24.2
    assert reading.humidity_pct == 52
    assert client.fetch_temperature("dev1", "冷蔵庫") is None

    client.setup_webhook("https://example.invalid/hook")
    assert client.query_webhooks() == ["https://example.invalid/hook"]
    assert client.query_webhooks() == []
    client.delete_webhook("https://example.invalid/hook")


def test_switchbot_client_error_cases(monkeypatch: pytest.MonkeyPatch) -> None:
    """SwitchBot API の HTTP 例外・不正 JSON・エラーコード応答を検証する。"""
    client = SwitchBotClient("tok", "sec")

    monkeypatch.setattr(httpx, "Client", _ErrorHttpClient)
    with pytest.raises(ExternalApiError):
        client.list_devices()

    _SequenceHttpClient.queue = [["not_dict"], {"statusCode": 190, "message": "failed"}]
    monkeypatch.setattr(httpx, "Client", _SequenceHttpClient)
    with pytest.raises(ExternalApiError):
        client.list_devices()
    with pytest.raises(ExternalApiError):
        client.list_devices()


def test_log_and_webhook_notifiers(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    """LogNotifier と WebhookNotifier の正常系・異常系を検証する。"""
    msg = _sample_message()
    log_notifier = LogNotifier()
    assert log_notifier.plugin_name == "log"
    log_notifier.send(msg)
    assert "mimamori_notification" in capsys.readouterr().err

    with pytest.raises(ConfigError):
        WebhookNotifier(NotifierConfig(plugin_type="webhook", url=""))

    _WebhookStubClient.posted = []
    monkeypatch.setattr(httpx, "Client", _WebhookStubClient)
    slack_notifier = WebhookNotifier(NotifierConfig(plugin_type="webhook", url="https://ok.invalid", payload_format="slack"))
    assert slack_notifier.plugin_name == "webhook(slack)"
    slack_notifier.send(msg)
    assert "text" in _WebhookStubClient.posted[0]

    json_notifier = WebhookNotifier(NotifierConfig(plugin_type="webhook", url="https://ok.invalid", payload_format="json"))
    json_notifier.send(msg)
    assert _WebhookStubClient.posted[1]["alert_key"] == "inactivity"

    fail_notifier = WebhookNotifier(NotifierConfig(plugin_type="webhook", url="https://fail.invalid"))
    with pytest.raises(ExternalApiError):
        fail_notifier.send(msg)


def test_smtp_notifier_and_plugin_registry(monkeypatch: pytest.MonkeyPatch) -> None:
    """SmtpNotifier とカスタムプラグイン登録・未対応種別エラーを検証する。"""
    msg = _sample_message()
    with pytest.raises(ConfigError):
        SmtpNotifier(NotifierConfig(plugin_type="smtp"))

    _FakeSmtpServer.sent_mails = []
    monkeypatch.setattr("backend.repository.notifiers.smtplib.SMTP", _FakeSmtpServer)
    smtp_cfg = NotifierConfig(
        plugin_type="smtp",
        host="smtp.example.invalid",
        use_tls=True,
        username="user",
        password="pw",
        from_address="from@example.invalid",
        to_addresses=("to@example.invalid",),
    )
    smtp_notifier = SmtpNotifier(smtp_cfg)
    assert smtp_notifier.plugin_name == "smtp(smtp.example.invalid)"
    smtp_notifier.send(msg)
    assert len(_FakeSmtpServer.sent_mails) == 1

    fail_smtp = SmtpNotifier(
        NotifierConfig(
            plugin_type="smtp",
            host="fail.invalid",
            from_address="from@example.invalid",
            to_addresses=("to@example.invalid",),
        )
    )
    with pytest.raises(ExternalApiError):
        fail_smtp.send(msg)

    plugins = build_notifiers(
        (
            NotifierConfig(plugin_type="log", enabled=False),
            NotifierConfig(plugin_type="custom", enabled=True),
        ),
        extra_factories={"custom": lambda _cfg: LogNotifier()},
    )
    assert len(plugins) == 1

    with pytest.raises(ConfigError):
        build_notifiers((NotifierConfig(plugin_type="unknown", enabled=True),))
