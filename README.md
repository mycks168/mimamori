# mimamori

SwitchBot の開閉センサー・人感センサー・温湿度対応ハブ（または温湿度計）の反応をクラウド Webhook と API で集約し、長時間の無反応や室温異常を検知して通知する軽量見守りアプリです。

## 主な機能

- **センサーイベントの自動記録**: SwitchBot Webhook で開閉・人感イベントをリアルタイム記録し、対象デバイスの温湿度を定期取得します。
- **見守り判定**: 活動時間帯の無反応、朝の未活動、高温・低温、1日1回の安否サマリーを判定して通知します。
- **差し替え可能な通知プラグイン**: 汎用 Webhook（Slack 等対応）・SMTP メール・ログ出力を同梱し、複数同時利用や独自プラグイン追加ができます。
- **Web ダッシュボード**: ブラウザから最新の活動状況、イベントタイムライン、室温・湿度グラフを確認できます。

## 使い方

### 1. セットアップ

```bash
uv sync
```

### 2. 設定と認証情報の配置

設定ファイルおよび認証情報は `$HOME/.config/mimamori/` に配置します（秘密ファイルは権限 `600` 推奨）。

```bash
mkdir -p ~/.config/mimamori
cp config.yaml.example ~/.config/mimamori/config.yaml
chmod 600 ~/.config/mimamori/config.yaml
```

- `$HOME/.config/mimamori/config.yaml`: 監視対象デバイス・判定しきい値・通知プラグイン設定（`config.yaml.example` を参照）
- `$HOME/.config/mimamori/api_token`: REST API 用 Bearer トークン（未作成時は初回起動時に自動生成）
- `$HOME/.config/mimamori/webhook_secret`: SwitchBot Webhook 受信パス用の秘密文字列（未作成時は初回起動時に自動生成）
- `$HOME/.config/mimamori/switchbot_token`: SwitchBot アプリで取得したトークン
- `$HOME/.config/mimamori/switchbot_secret`: SwitchBot アプリで取得したクライアントシークレット

### 3. 機器 ID の確認と Webhook 登録

```bash
# SwitchBot アカウント配下の機器一覧（device_id / 種別）を確認
uv run mimamori devices

# Webhook 受信 URL を SwitchBot クラウドへ登録
uv run mimamori webhook-setup --url "https://<公開ホスト>/api/webhook/switchbot/<webhook_secret>"

# 登録状況の確認
uv run mimamori webhook-status
```

### 4. サーバ起動（手動 / systemd 常駐）

#### 手動起動（動作確認用）

```bash
uv run mimamori serve --host 127.0.0.1 --port 8790
```

ブラウザで `http://127.0.0.1:8790/` を開くと見守りダッシュボードが表示されます。

#### systemd での常駐起動（ユーザサービス）

```bash
mkdir -p ~/.config/systemd/user
cp deploy/mimamori.service.example ~/.config/systemd/user/mimamori.service
# ~/.config/systemd/user/mimamori.service 内の /path/to/mimamori を実パスへ書き換える

systemctl --user daemon-reload
systemctl --user enable --now mimamori.service
systemctl --user status mimamori.service

# ログアウト後も動かし続ける場合
sudo loginctl enable-linger "$USER"
```

ログ確認:

```bash
journalctl --user -u mimamori.service -f
```

### 5. 手動での判定実行

```bash
uv run mimamori check
```

## 利用上の注意

- SwitchBot Webhook の仕様上、同一アカウントに紐づく全機器のイベントが送信されます。`config.yaml` の `watched_devices` に監視対象デバイスの ID を指定すると、対象外の機器は無視されます。
- SwitchBot API の呼び出し回数には 1 日あたり 10,000 回の上限があります。開閉・人感イベントは Webhook 受信を前提とし、温湿度取得のみ定期実行してください。
