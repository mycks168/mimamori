"""Bearer トークンおよび Webhook パス秘密文字列の認証ヘルパー。"""

from __future__ import annotations

import hmac

from backend.common.errors import AuthError

BEARER_PREFIX = "Bearer "


def verify_bearer_header(authorization: str | None, expected_token: str) -> None:
    """Authorization ヘッダの Bearer トークンを定数時間で検証する。"""
    if not authorization or not authorization.startswith(BEARER_PREFIX):
        raise AuthError("Authorization: Bearer トークンが必要です。")
    presented = authorization[len(BEARER_PREFIX) :].strip()
    if not presented or not hmac.compare_digest(presented, expected_token):
        raise AuthError("認証トークンが一致しません。")


def verify_webhook_secret(presented_secret: str, expected_secret: str) -> None:
    """Webhook URL パスの秘密文字列を定数時間で検証する。"""
    if not presented_secret or not hmac.compare_digest(presented_secret, expected_secret):
        raise AuthError("Webhook シークレットが一致しません。")
