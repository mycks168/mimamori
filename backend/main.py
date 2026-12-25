"""mimamori サーバ起動用エントリーポイント。"""

from __future__ import annotations

import os

import uvicorn

from backend.api.app import create_app
from backend.repository.config import load_app_config

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8790


def serve_entry() -> None:
    """環境変数または既定ホスト・ポートで FastAPI サーバを起動する。"""
    host = os.environ.get("MIMAMORI_HOST", DEFAULT_HOST)
    port = int(os.environ.get("MIMAMORI_PORT", str(DEFAULT_PORT)))
    config = load_app_config()
    uvicorn.run(create_app(config), host=host, port=port)
