# mimamori 基本設計書

## 1. システム構成

```mermaid
flowchart LR
    Sensor["SwitchBot センサー群\n(開閉・人感・温湿度)"] -->|Bluetooth| Hub["SwitchBot ハブ\n(Wi-Fi)"]
    Hub -->|HTTPS| Cloud["SwitchBot クラウド"]
    Cloud -->|Webhook POST| API["mimamori API\n(FastAPI)"]
    API -->|API v1.1 ポーリング| Cloud
    API --> DB[("SQLite")]
    API --> Notify["通知プラグイン群\n(Webhook / SMTP / Log)"]
    User["見守り者ブラウザ / CLI"] -->|HTTPS + Bearer| API
```

### レイヤ構成（一方向依存）

`api / cli` → `scenario` → `service` → `repository` → `entity`

- `entity` / `dto` は業務ロジック・外部ライブラリに依存しない。
- 通知プラグインは下位の `NotificationPlugin` Protocol に準拠し、`repository/notifiers.py` で実装する。

## 2. 設定・認証情報

設定および認証情報は `$HOME/.config/mimamori/` に配置し、環境変数で上書き可能とする。

| ファイル名 | 環境変数 | 用途 |
|---|---|---|
| `config.yaml` | `MIMAMORI_CONFIG_PATH` | 監視対象・しきい値・通知プラグイン設定 |
| `api_token` | `MIMAMORI_API_TOKEN` | REST API 用 Bearer トークン（未存在時は自動生成・権限 600） |
| `webhook_secret` | `MIMAMORI_WEBHOOK_SECRET` | SwitchBot Webhook パス認証用秘密文字列（未存在時は自動生成・権限 600） |
| `switchbot_token` | `SWITCHBOT_TOKEN` | SwitchBot API v1.1 トークン |
| `switchbot_secret` | `SWITCHBOT_SECRET` | SwitchBot API v1.1 クライアントシークレット |

### `config.yaml` スキーマ

```yaml
timezone: Asia/Tokyo
watched_devices:
  - device_id: "AABBCCDDEEFF"
    label: "冷蔵庫"
    role: "activity"        # activity | temperature | both
temperature_poll_interval_minutes: 15
check_interval_minutes: 10
rules:
  active_start_hour: 6      # 活動時間帯の開始時 (0-23)
  active_end_hour: 22       # 活動時間帯の終了時 (1-24)
  inactivity_hours: 8       # 活動時間帯の無反応しきい値（時間）
  morning_deadline_hour: 10 # 当日初反応の期限時刻 (0-23、null で無効)
  max_temperature_c: 29.0   # 高温アラートしきい値（null で無効）
  min_temperature_c: 10.0   # 低温アラートしきい値（null で無効）
  min_battery_pct: 20       # 低電池アラートしきい値（%、null で無効）
  daily_summary_hour: 21    # 日次サマリー送信時刻 (0-23、null で無効)
  alert_cooldown_minutes: 180
notifiers:
  - type: log
    enabled: true
  - type: webhook
    enabled: false
    url: ""
    payload_format: "slack" # slack | json
    timeout_seconds: 10
  - type: smtp
    enabled: false
    host: ""
    port: 587
    use_tls: true
    username: ""
    password_file: ""
    from_address: ""
    to_addresses: []
    timeout_seconds: 10
```

- `watched_devices` が空の場合、受信したすべてのセンサーイベントを監視対象として記録する。

## 3. データベース設計（SQLite）

既定パス: `$HOME/.local/share/mimamori/mimamori.sqlite3`（環境変数 `MIMAMORI_DB_PATH` で変更可能）

| テーブル名 | 主なカラム | 用途 |
|---|---|---|
| `sensor_events` | `id`, `device_id`, `device_label`, `device_type`, `event_kind`, `detail`, `recorded_at_utc` | 開閉・人感などの活動イベント履歴 |
| `temperature_readings` | `id`, `device_id`, `device_label`, `temperature_c`, `humidity_pct`, `recorded_at_utc` | 室温・湿度履歴 |
| `device_statuses` | `device_id`, `device_label`, `brightness`, `battery_pct`, `updated_at_utc` | 各センサーの最新明るさ・電池残量（変化検知と画面表示に使用） |
| `alert_history` | `id`, `alert_key`, `alert_kind`, `severity`, `title`, `message`, `sent_at_utc` | 送信済みアラート・日次サマリー履歴（重複送信抑止に使用） |

## 4. 外部 API 仕様

エラー応答はすべて `{"error_code": "E-xxxx", "detail": "<日本語メッセージ>"}` で統一する。

| メソッド・パス | 認証 | 概要 |
|---|---|---|
| `GET /api/health` | 不要 | 稼働確認（DB 接続状態と監視対象数を返却） |
| `POST /api/webhook/switchbot/{webhook_secret}` | パス秘密文字列（定数時間比較） | SwitchBot Webhook イベントを受信・記録 |
| `GET /api/status` | Bearer 必須 | 現在の安否サマリー（最終活動時刻・経過時間・最新温湿度・当日回数） |
| `GET /api/events?hours=24&limit=100` | Bearer 必須 | 活動イベント一覧（新しい順） |
| `GET /api/temperatures?hours=24` | Bearer 必須 | 室温・湿度履歴（時系列昇順） |
| `POST /api/checks/run` | Bearer 必須 | 温湿度取得・見守り判定・通知を即時実行 |
| `GET /` | 不要 | 見守り Web ダッシュボード HTML（`Cache-Control: no-store`） |
| `GET /static/{filename}` | 不要 | 静的ファイル配信（`app.js`, `style.css` のみ許可） |

## 5. 見守り判定ルール

1. **無反応検知（`inactivity`）**: 現在時刻が活動時間帯（`active_start_hour`〜`active_end_hour`）内であり、全活動対象センサーの最終反応から `inactivity_hours` 時間以上経過している場合に警告通知。
2. **朝の未活動検知（`morning_missing`）**: 現在時刻が `morning_deadline_hour` 以降かつ `active_end_hour` 未満であり、当日の活動イベントが 0 件の場合に警告通知。
3. **室温異常検知（`high_temp` / `low_temp`）**: 最新の室温測定値が `max_temperature_c` 以上または `min_temperature_c` 以下の場合に警告通知。
4. **低電池検知（`low_battery`）**: センサーの電池残量が `min_battery_pct`（既定 20%）以下の場合に警告通知。
5. **日次サマリー（`daily_summary`）**: 当日の `daily_summary_hour` 時以降で当日未送信の場合、当日の活動件数・最終活動時刻・最高/最低室温を通知。
6. **重複通知抑止**: `alert_key` ごとに `alert_cooldown_minutes` 以内の再通知を抑止する（日次サマリーは日付キーにより 1 日 1 回のみ送信）。

## 6. 通知プラグインインタフェース

```python
class NotificationPlugin(Protocol):
    @property
    def plugin_name(self) -> str: ...
    def send(self, message: NotificationMessage) -> None: ...
```

- 複数プラグインが有効な場合、1つのプラグインで送信失敗しても他のプラグインへの送信を継続し、失敗内容は構造化ログへ記録する。
- `register_notifier_factory(plugin_type, factory)` により外部から独自プラグインを登録可能とする。

## 7. CLI 仕様

| コマンド | 概要 |
|---|---|
| `mimamori serve [--host] [--port]` | Web ダッシュボード・API サーバを起動（バックグラウンド定期チェック有効） |
| `mimamori check` | 1 回分の温湿度取得・見守り判定・通知を実行 |
| `mimamori devices` | SwitchBot API v1.1 から機器一覧を取得して表示 |
| `mimamori webhook-setup --url <URL>` | SwitchBot クラウドへ Webhook URL を登録 |
| `mimamori webhook-status` | 登録済み Webhook URL の一覧を表示 |
| `mimamori webhook-delete --url <URL>` | 登録済み Webhook URL を削除 |
