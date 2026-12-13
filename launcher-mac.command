#!/bin/bash
set -e

APP_HOME="$HOME/Library/Application Support/PDFAnnotationReader"
APP_DIR="$APP_HOME/app"
DOWNLOAD_ZIP="$HOME/Downloads/pdf-annotation-reader.zip"
MARKER="$APP_HOME/installed-zip-mtime"
mkdir -p "$APP_HOME"

install_zip() {
  local zip_path="$1"
  local tmp_dir
  tmp_dir="$(mktemp -d)"
  unzip -q "$zip_path" -d "$tmp_dir"
  local src_dir="$tmp_dir/pdf-annotation-reader"
  if [ ! -d "$src_dir" ]; then
    echo "ZIPの中に pdf-annotation-reader フォルダがありません。"
    rm -rf "$tmp_dir"
    exit 1
  fi

  mkdir -p "$APP_DIR"
  # 仮想環境とユーザー設定は残して、プログラム本体だけ差し替える。
  rsync -a --delete \
    --exclude '.venv/' \
    --exclude 'config/user.toml' \
    "$src_dir/" "$APP_DIR/"
  if [ ! -f "$APP_DIR/config/user.toml" ] && [ -f "$src_dir/config/user.toml" ]; then
    cp "$src_dir/config/user.toml" "$APP_DIR/config/user.toml"
  fi
  chmod +x "$APP_DIR"/*.command 2>/dev/null || true
  xattr -dr com.apple.quarantine "$APP_DIR" 2>/dev/null || true
  rm -rf "$tmp_dir"
  echo "PDF注釈リーダーを更新しました: $(cat "$APP_DIR/VERSION.txt" 2>/dev/null || echo unknown)"
}

# 更新URLが設定されていれば、起動時に自動ダウンロードする。
UPDATE_URL=""
if [ -f "$APP_DIR/config/update_url.txt" ]; then
  UPDATE_URL="$(head -n 1 "$APP_DIR/config/update_url.txt" | tr -d '\r\n')"
fi
if [ -n "$UPDATE_URL" ]; then
  tmp_zip="$(mktemp -t pdf-annotation-reader).zip"
  if curl -fsSL "$UPDATE_URL" -o "$tmp_zip"; then
    install_zip "$tmp_zip"
  else
    echo "更新のダウンロードに失敗しました。現在の版で起動します。"
  fi
  rm -f "$tmp_zip"
elif [ -f "$DOWNLOAD_ZIP" ]; then
  zip_mtime="$(stat -f %m "$DOWNLOAD_ZIP")"
  installed_mtime="$(cat "$MARKER" 2>/dev/null || echo 0)"
  if [ "$zip_mtime" != "$installed_mtime" ]; then
    install_zip "$DOWNLOAD_ZIP"
    echo "$zip_mtime" > "$MARKER"
  fi
fi

if [ ! -f "$APP_DIR/run-mac.command" ]; then
  echo "アプリ本体がまだ入っていません。"
  echo "pdf-annotation-reader.zip をダウンロードして、もう一度起動してください。"
  read -r -p "Enterキーで閉じます: " _
  exit 1
fi

cd "$APP_DIR"
if [ "${PDF_READER_LAUNCH:-1}" = "0" ]; then
  echo "更新確認のみ完了: $(cat VERSION.txt)"
  exit 0
fi
exec bash run-mac.command
