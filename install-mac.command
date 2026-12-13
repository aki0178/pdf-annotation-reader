#!/bin/bash
set -e
cd "$(dirname "$0")"

APP_HOME="$HOME/Library/Application Support/PDFAnnotationReader"
APP_DIR="$APP_HOME/app"
LAUNCHER="$HOME/Applications/PDF注釈リーダー.command"

mkdir -p "$APP_HOME" "$HOME/Applications" "$APP_DIR"
rsync -a --delete \
  --exclude '.venv/' \
  --exclude 'config/user.toml' \
  ./ "$APP_DIR/"
if [ ! -f "$APP_DIR/config/user.toml" ]; then
  cp config/user.toml "$APP_DIR/config/user.toml"
fi
cp launcher-mac.command "$LAUNCHER"
chmod +x "$LAUNCHER" "$APP_DIR/run-mac.command" "$APP_DIR/launcher-mac.command" "$APP_DIR/install-mac.command"
xattr -dr com.apple.quarantine "$APP_HOME" "$LAUNCHER" 2>/dev/null || true

echo "インストールしました。"
echo "今後は ~/Applications/PDF注釈リーダー.command をダブルクリックしてください。"
echo "新しい pdf-annotation-reader.zip をダウンロードしておけば、起動時に自動で取り込みます。"
echo ""
read -r -p "Enterキーで閉じます: " _
