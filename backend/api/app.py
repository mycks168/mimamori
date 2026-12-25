"""FastAPI アプリケーション構築および REST API / Web UI ルート定義。"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress
import json
from pathlib import Path
import time

from fastapi import Depends, FastAPI, Header, Query, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse

from backend.api.auth import verify_bearer_header, verify_webhook_secret
from backend.common.errors import MimamoriError, ValidationError
from backend.common.logging import log_event
from backend.dto.models import (
    CheckRunResponse,
    EventsListResponse,
    HealthResponse,
    StatusResponse,
    TemperaturesListResponse,
    WebhookReceiveResponse,
)
from backend.entity.models import AppConfig
from backend.repository.notifiers import build_notifiers
from backend.repository.sqlite_store import SqliteMimamoriStore
from backend.repository.switchbot_client import SwitchBotClient
from backend.scenario.mimamori_usecase import MimamoriUseCase

FRONTEND_DIR = Path(__file__).resolve().parents[2] / "frontend"
ALLOWED_STATIC_FILES = frozenset({"app.js", "style.css"})
MIN_HOURS = 1
MAX_HOURS = 168
MIN_LIMIT = 1
MAX_LIMIT = 500


async def _background_monitor_loop(usecase: MimamoriUseCase, interval_seconds: float) -> None:
    """バックグラウンドで定期的に温湿度取得と見守り判定を実行する。"""
    while True:
        await asyncio.sleep(interval_seconds)
        try:
            await asyncio.to_thread(usecase.run_monitoring_check)
        except Exception as exc:
            log_event("ERROR", "background_check_failed", {"detail": str(exc)})


def _render_dashboard_html(api_token: str) -> str:
    """Web ダッシュボード HTML に起動時 Bearer トークンとアセット版数を埋め込む。"""
    template = (FRONTEND_DIR / "index.html").read_text(encoding="utf-8")
    config_json = json.dumps({"apiToken": api_token}, ensure_ascii=False)
    asset_version = str(int(time.time()))
    return template.replace("__MIMAMORI_CONFIG__", config_json).replace("__ASSET_VERSION__", asset_version)


def _register_api_routes(app: FastAPI, config: AppConfig, usecase: MimamoriUseCase) -> None:
    """JSON REST API および Webhook エンドポイントを登録する。"""

    def require_auth(authorization: str | None = Header(default=None)) -> None:
        """保護対象エンドポイントの Bearer 認証を検証する。"""
        verify_bearer_header(authorization, config.api_token)

    @app.get("/api/health", response_model=HealthResponse)
    def get_health() -> HealthResponse:
        """稼働確認エンドポイント。"""
        return HealthResponse(status="ok", watched_device_count=len(config.watched_devices))

    @app.post("/api/webhook/switchbot/{webhook_secret}", response_model=WebhookReceiveResponse)
    async def receive_switchbot_webhook(webhook_secret: str, request: Request) -> WebhookReceiveResponse:
        """SwitchBot Webhook イベントを受信して記録する。"""
        verify_webhook_secret(webhook_secret, config.webhook_secret)
        raw: object = await request.json()
        if not isinstance(raw, dict):
            raise ValidationError("Webhook ボディは JSON オブジェクトで指定してください。")
        payload = {str(key): value for key, value in raw.items()}
        return usecase.handle_switchbot_webhook(payload)

    @app.get("/api/status", response_model=StatusResponse, dependencies=[Depends(require_auth)])
    def get_status() -> StatusResponse:
        """現在の見守り状態サマリーを返す。"""
        return usecase.get_status()

    @app.get("/api/events", response_model=EventsListResponse, dependencies=[Depends(require_auth)])
    def get_events(
        hours: int = Query(default=24, ge=MIN_HOURS, le=MAX_HOURS),
        limit: int = Query(default=100, ge=MIN_LIMIT, le=MAX_LIMIT),
    ) -> EventsListResponse:
        """直近の活動イベント一覧を返す。"""
        return usecase.get_events(hours=hours, limit=limit)

    @app.get("/api/temperatures", response_model=TemperaturesListResponse, dependencies=[Depends(require_auth)])
    def get_temperatures(hours: int = Query(default=24, ge=MIN_HOURS, le=MAX_HOURS)) -> TemperaturesListResponse:
        """直近の温湿度履歴を返す。"""
        return usecase.get_temperatures(hours=hours)

    @app.post("/api/checks/run", response_model=CheckRunResponse, dependencies=[Depends(require_auth)])
    def post_run_check() -> CheckRunResponse:
        """温湿度取得と見守り判定を手動で即時実行する。"""
        return usecase.run_monitoring_check()


def _register_web_routes(app: FastAPI, config: AppConfig) -> None:
    """Web ダッシュボード HTML および静的アセット配信ルートを登録する。"""

    @app.get("/", response_class=HTMLResponse)
    def get_index() -> HTMLResponse:
        """見守り Web ダッシュボード HTML を返す。"""
        return HTMLResponse(content=_render_dashboard_html(config.api_token), headers={"Cache-Control": "no-store"})

    @app.get("/static/{filename}")
    def get_static_file(filename: str) -> FileResponse:
        """許可リスト内の静的アセットを配信する。"""
        if filename not in ALLOWED_STATIC_FILES:
            raise ValidationError(f"未許可の静的ファイルです: {filename}")
        return FileResponse(FRONTEND_DIR / filename)


def create_app(
    config: AppConfig,
    enable_background_loop: bool = True,
    switchbot_client: SwitchBotClient | None = None,
) -> FastAPI:
    """依存関係を組み立てて FastAPI アプリケーションを生成する。"""
    store = SqliteMimamoriStore(config.db_path)
    notifiers = build_notifiers(config.notifiers)
    client = switchbot_client or SwitchBotClient(config.switchbot_token, config.switchbot_secret)
    usecase = MimamoriUseCase(config=config, store=store, notifiers=notifiers, switchbot_client=client)

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        """起動時にバックグラウンド定期監視タスクを開始し、終了時に安全停止する。"""
        task: asyncio.Task[None] | None = None
        if enable_background_loop and config.check_interval_minutes > 0:
            task = asyncio.create_task(_background_monitor_loop(usecase, config.check_interval_minutes * 60.0))
        try:
            yield
        finally:
            if task is not None:
                task.cancel()
                with suppress(asyncio.CancelledError):
                    await task

    app = FastAPI(title="mimamori", version="0.1.0", lifespan=lifespan)

    @app.exception_handler(MimamoriError)
    async def handle_domain_error(_request: Request, exc: MimamoriError) -> JSONResponse:
        """ドメイン例外を統一エラー JSON レスポンスへ変換する。"""
        log_event("ERROR", "domain_error", {"error_code": exc.error_code, "detail": exc.detail})
        return JSONResponse(status_code=exc.status_code, content={"error_code": exc.error_code, "detail": exc.detail})

    _register_api_routes(app, config, usecase)
    _register_web_routes(app, config)
    return app
