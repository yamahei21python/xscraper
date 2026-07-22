#!/bin/bash
# xscraper launchd インストールスクリプト
# 使用: bash scripts/install_launchd.sh

set -euo pipefail

PROJECT_DIR="$(cd "$(dirname "$0")/.." && pwd)"
PLIST_SRC="$PROJECT_DIR/scripts/com.xscraper.fetch-all.plist"
PLIST_DEST="$HOME/Library/LaunchAgents/com.xscraper.fetch-all.plist"

# logs ディレクトリ作成
mkdir -p "$PROJECT_DIR/logs"

# plist の {{ PROJECT_DIR }} を実パスに置換
sed "s|{{ PROJECT_DIR }}|$PROJECT_DIR|g" "$PLIST_SRC" > "$PLIST_DEST"

# 権限設定
chmod 644 "$PLIST_DEST"

# 既存ジョブがあればアンロード
if launchctl list | grep -q com.xscraper.fetch-all; then
    launchctl unload "$PLIST_DEST" 2>/dev/null || true
fi

# ロード（次回ログイン時に自動起動）
launchctl load "$PLIST_DEST"
launchctl enable gui/$(id -u)/com.xscraper.fetch-all

echo "✅ インストール完了: $PLIST_DEST"
echo "📅 毎日 JST 23:00 に --fetch-all を実行"
echo ""
echo "手動テスト: launchctl start com.xscraper.fetch-all"
echo "ステータス:  launchctl list com.xscraper.fetch-all"
echo "アンインストール: launchctl unload $PLIST_DEST && rm $PLIST_DEST"
