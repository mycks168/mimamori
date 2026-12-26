"""SwitchBot API v1.1 クライアントリポジトリ。"""

from __future__ import annotations

import base64
from datetime import UTC, datetime
import hashlib
import hmac
import time
import uuid

import httpx

from backend.common.errors import ConfigError, ExternalApiError
from backend.entity.models import DeviceStatusSnapshot, SwitchBotDeviceInfo, TemperatureReading

SWITCHBOT_API_BASE_URL = "https://api.switch-bot.com"
SWITCHBOT_TIMEOUT_SECONDS = 12.0
SWITCHBOT_SUCCESS_CODE = 100


def build_switchbot_auth_headers(token: str, secret: str) -> dict[str, str]:
    """SwitchBot API v1.1 用の HMAC-SHA256 署名ヘッダを生成する。"""
    if not token or not secret:
        raise ConfigError("SwitchBot のトークンまたはシークレットが設定されていません。")
    timestamp_ms = str(int(time.time() * 1000))
    nonce = str(uuid.uuid4())
    payload = f"{token}{timestamp_ms}{nonce}".encode()
    digest = hmac.new(secret.encode("utf-8"), msg=payload, digestmod=hashlib.sha256).digest()
    signature = base64.b64encode(digest).decode("utf-8")
    return {
        "Authorization": token,
        "sign": signature,
        "t": timestamp_ms,
        "nonce": nonce,
        "Content-Type": "application/json; charset=utf8",
    }


class SwitchBotClient:
    """SwitchBot API v1.1 経由で機器一覧・温湿度・Webhook 管理を行うクライアント。"""

    def __init__(
        self,
        token: str,
        secret: str,
        base_url: str = SWITCHBOT_API_BASE_URL,
        timeout_seconds: float = SWITCHBOT_TIMEOUT_SECONDS,
    ) -> None:
        """認証情報と接続先ベース URL を保持する。"""
        self._token = token
        self._secret = secret
        self._base_url = base_url.rstrip("/")
        self._timeout_seconds = timeout_seconds

    def _request_json(self, method: str, path: str, body: dict[str, object] | None = None) -> dict[str, object]:
        """SwitchBot API へリクエストを送り、body 辞書を返す。"""
        headers = build_switchbot_auth_headers(self._token, self._secret)
        url = f"{self._base_url}{path}"
        try:
            with httpx.Client(timeout=self._timeout_seconds) as client:
                response = client.request(method, url, headers=headers, json=body)
                response.raise_for_status()
                raw: object = response.json()
        except httpx.HTTPError as exc:
            raise ExternalApiError(f"SwitchBot API 呼び出しに失敗しました ({path}): {exc}") from exc

        if not isinstance(raw, dict):
            raise ExternalApiError(f"SwitchBot API の応答形式が不正です ({path})。")
        status_code = raw.get("statusCode")
        if status_code != SWITCHBOT_SUCCESS_CODE:
            raise ExternalApiError(
                f"SwitchBot API がエラーを返しました ({path}, statusCode={status_code}): {raw.get('message')}"
            )
        body_obj = raw.get("body")
        return body_obj if isinstance(body_obj, dict) else {}

    def list_devices(self) -> list[SwitchBotDeviceInfo]:
        """アカウント配下の物理デバイス一覧を取得する。"""
        body = self._request_json("GET", "/v1.1/devices")
        raw_list = body.get("deviceList")
        if not isinstance(raw_list, list):
            return []
        devices: list[SwitchBotDeviceInfo] = []
        for item in raw_list:
            if not isinstance(item, dict):
                continue
            devices.append(
                SwitchBotDeviceInfo(
                    device_id=str(item.get("deviceId") or "").upper(),
                    device_name=str(item.get("deviceName") or ""),
                    device_type=str(item.get("deviceType") or ""),
                    hub_device_id=str(item.get("hubDeviceId") or "").upper(),
                )
            )
        return devices

    def fetch_device_status(self, device_id: str, device_label: str) -> DeviceStatusSnapshot:
        """指定デバイスの温湿度・明るさ・電池残量を 1 回の API 呼び出しで取得する。"""
        body = self._request_json("GET", f"/v1.1/devices/{device_id}/status")
        raw_temp = body.get("temperature")
        temperature_c = float(raw_temp) if isinstance(raw_temp, (int, float)) and not isinstance(raw_temp, bool) else None
        raw_humidity = body.get("humidity")
        humidity_pct = int(raw_humidity) if isinstance(raw_humidity, (int, float)) and not isinstance(raw_humidity, bool) else None
        raw_brightness = body.get("brightness")
        brightness = raw_brightness.strip().lower() if isinstance(raw_brightness, str) and raw_brightness.strip() else None
        raw_battery = body.get("battery")
        battery_pct = int(raw_battery) if isinstance(raw_battery, (int, float)) and not isinstance(raw_battery, bool) else None
        return DeviceStatusSnapshot(
            device_id=device_id.upper(),
            device_label=device_label,
            temperature_c=temperature_c,
            humidity_pct=humidity_pct,
            brightness=brightness,
            battery_pct=battery_pct,
            recorded_at_utc=datetime.now(tz=UTC),
        )

    def fetch_temperature(self, device_id: str, device_label: str) -> TemperatureReading | None:
        """指定デバイスの最新温湿度を取得する（温度未対応機器の場合は None）。"""
        snapshot = self.fetch_device_status(device_id, device_label)
        if snapshot.temperature_c is None:
            return None
        return TemperatureReading(
            device_id=snapshot.device_id,
            device_label=snapshot.device_label,
            temperature_c=snapshot.temperature_c,
            humidity_pct=snapshot.humidity_pct,
            recorded_at_utc=snapshot.recorded_at_utc,
        )

    def setup_webhook(self, url: str) -> None:
        """SwitchBot クラウドへ Webhook 受信 URL を登録する。"""
        self._request_json(
            "POST",
            "/v1.1/webhook/setupWebhook",
            {"action": "setupWebhook", "url": url, "deviceList": "ALL"},
        )

    def query_webhooks(self) -> list[str]:
        """登録済み Webhook URL 一覧を取得する。"""
        body = self._request_json("POST", "/v1.1/webhook/queryWebhook", {"action": "queryUrl"})
        urls = body.get("urls")
        if not isinstance(urls, list):
            return []
        return [str(item) for item in urls]

    def delete_webhook(self, url: str) -> None:
        """登録済み Webhook URL を削除する。"""
        self._request_json("POST", "/v1.1/webhook/deleteWebhook", {"action": "deleteWebhook", "url": url})
