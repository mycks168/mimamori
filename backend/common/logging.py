"""構造化 JSON ログ出力ユーティリティ。"""

from __future__ import annotations

from datetime import UTC, datetime
import json
import sys


def log_event(level: str, event: str, fields: dict[str, str | int | float | bool | None] | None = None) -> None:
    """標準エラー出力へ 1 行 1 イベントの JSON ログを出力する。"""
    payload: dict[str, str | int | float | bool | None] = {
        "timestamp": datetime.now(tz=UTC).isoformat(),
        "level": level,
        "event": event,
    }
    if fields:
        payload.update(fields)
    sys.stderr.write(json.dumps(payload, ensure_ascii=False) + "\n")
    sys.stderr.flush()
