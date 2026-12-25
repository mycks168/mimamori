"""ドメイン例外とエラーコード定義。"""

from __future__ import annotations


class MimamoriError(Exception):
    """mimamori アプリケーション共通のドメイン例外。"""

    def __init__(self, error_code: str, detail: str, status_code: int = 500) -> None:
        """エラーコード・詳細メッセージ・HTTP ステータスを保持する。"""
        super().__init__(detail)
        self.error_code = error_code
        self.detail = detail
        self.status_code = status_code


class ValidationError(MimamoriError):
    """入力バリデーション不正エラー。"""

    def __init__(self, detail: str) -> None:
        """HTTP 400 相当のバリデーションエラーを生成する。"""
        super().__init__(error_code="E-1001", detail=detail, status_code=400)


class ConfigError(MimamoriError):
    """設定または認証情報の不備エラー。"""

    def __init__(self, detail: str) -> None:
        """HTTP 503 相当の設定エラーを生成する。"""
        super().__init__(error_code="E-2001", detail=detail, status_code=503)


class ExternalApiError(MimamoriError):
    """外部 API・通知送信エラー。"""

    def __init__(self, detail: str) -> None:
        """HTTP 502 相当の外部連携エラーを生成する。"""
        super().__init__(error_code="E-3001", detail=detail, status_code=502)


class AuthError(MimamoriError):
    """認証トークン不正エラー。"""

    def __init__(self, detail: str = "認証トークンが一致しません。") -> None:
        """HTTP 401 相当の認証エラーを生成する。"""
        super().__init__(error_code="E-4001", detail=detail, status_code=401)
