"""mimamori CLI エントリーポイント。"""

from __future__ import annotations

import argparse
import json
import sys

import uvicorn

from backend.api.app import create_app
from backend.common.errors import MimamoriError
from backend.repository.config import load_app_config
from backend.repository.notifiers import build_notifiers
from backend.repository.sqlite_store import SqliteMimamoriStore
from backend.repository.switchbot_client import SwitchBotClient
from backend.scenario.mimamori_usecase import MimamoriUseCase

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8790


def build_parser() -> argparse.ArgumentParser:
    """CLI サブコマンドパーサーを構築する。"""
    parser = argparse.ArgumentParser(prog="mimamori", description="SwitchBot センサー見守りツール")
    sub = parser.add_subparsers(dest="command", required=True)

    serve_cmd = sub.add_parser("serve", help="API および Web ダッシュボードサーバを起動する")
    serve_cmd.add_argument("--host", default=DEFAULT_HOST)
    serve_cmd.add_argument("--port", type=int, default=DEFAULT_PORT)

    check_cmd = sub.add_parser("check", help="1回分の温湿度取得・異常判定・通知を実行する")
    check_cmd.add_argument("--no-poll", action="store_true", help="温湿度ポーリングを省略する")
    check_cmd.add_argument("--json", action="store_true", dest="as_json")

    sub.add_parser("devices", help="SwitchBot アカウント配下の機器一覧を表示する")

    setup_cmd = sub.add_parser("webhook-setup", help="SwitchBot Webhook URL を登録する")
    setup_cmd.add_argument("--url", required=True)

    sub.add_parser("webhook-status", help="登録済み SwitchBot Webhook URL を表示する")

    delete_cmd = sub.add_parser("webhook-delete", help="登録済み SwitchBot Webhook URL を削除する")
    delete_cmd.add_argument("--url", required=True)
    return parser


def _run_check_command(args: argparse.Namespace) -> int:
    """check サブコマンドを実行する。"""
    config = load_app_config()
    store = SqliteMimamoriStore(config.db_path)
    notifiers = build_notifiers(config.notifiers)
    client = SwitchBotClient(config.switchbot_token, config.switchbot_secret)
    usecase = MimamoriUseCase(config=config, store=store, notifiers=notifiers, switchbot_client=client)
    result = usecase.run_monitoring_check(poll_temperatures=not args.no_poll)
    if args.as_json:
        print(json.dumps(result.model_dump(), ensure_ascii=False, indent=2))
        return 0
    print(f"温湿度取得: {result.polled_temperatures}件 / 通知発火: {len(result.triggered_alerts)}件")
    for alert in result.triggered_alerts:
        print(f"- [{alert.severity}] {alert.title}: {alert.message}")
    return 0


def _run_switchbot_command(args: argparse.Namespace) -> int:
    """SwitchBot API 操作サブコマンドを実行する。"""
    config = load_app_config()
    client = SwitchBotClient(config.switchbot_token, config.switchbot_secret)
    if args.command == "devices":
        devices = client.list_devices()
        for item in devices:
            print(f"{item.device_id}\t{item.device_type}\t{item.device_name}")
        return 0
    if args.command == "webhook-setup":
        client.setup_webhook(args.url)
        print(f"Webhook を登録しました: {args.url}")
        return 0
    if args.command == "webhook-status":
        urls = client.query_webhooks()
        print("\n".join(urls) if urls else "登録済みの Webhook はありません。")
        return 0
    client.delete_webhook(args.url)
    print(f"Webhook を削除しました: {args.url}")
    return 0


def run_cli(argv: list[str] | None = None) -> int:
    """CLI コマンドをディスパッチし、終了コードを返す。"""
    args = build_parser().parse_args(argv)
    try:
        if args.command == "serve":
            config = load_app_config()
            uvicorn.run(create_app(config), host=args.host, port=args.port)
            return 0
        if args.command == "check":
            return _run_check_command(args)
        return _run_switchbot_command(args)
    except MimamoriError as exc:
        print(f"[{exc.error_code}] {exc.detail}", file=sys.stderr)
        return 1


def cli_entry() -> None:
    """console_scripts 用エントリーポイント。"""
    sys.exit(run_cli())
