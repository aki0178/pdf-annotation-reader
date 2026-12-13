#!/bin/bash
set -e
cd "$(dirname "$0")"

# tomllib を使うため Python 3.11 以上が必要（推奨は 3.12）。
# macOS 標準の python3 (3.9) へ黙って落ちると起動時に落ちるので、ここで止める。
version_ok() {
  "$1" -c 'import sys; raise SystemExit(0 if sys.version_info >= (3, 11) else 1)' >/dev/null 2>&1
}

PYTHON=""
for candidate in python3.12 python3.11 python3; do
  if command -v "$candidate" >/dev/null 2>&1 && version_ok "$candidate"; then
    PYTHON="$candidate"
    break
  fi
done

if [ -z "$PYTHON" ]; then
  echo "Python 3.11 以上（推奨 3.12）が見つかりませんでした。"
  echo "今見つかる python3: $(command -v python3 || echo なし) $(python3 --version 2>/dev/null || true)"
  echo ""
  echo "https://www.python.org/downloads/macos/ から Python 3.12 の"
  echo "macOS 64-bit universal2 installer を入れて、もう一度このファイルを開いてください。"
  echo ""
  read -r -p "Enterキーで閉じます: " _
  exit 1
fi

echo "Using $($PYTHON --version)"

# 古い Python で作られた .venv が残っていたら退避して作り直す。
if [ -x .venv/bin/python ] && ! version_ok .venv/bin/python; then
  backup=".venv-old-$(date +%Y%m%d%H%M%S)"
  echo "古い .venv を $backup へ退避して作り直します。"
  mv .venv "$backup"
fi

if [ ! -d .venv ]; then
  "$PYTHON" -m venv .venv
fi

source .venv/bin/activate

# 依存が揃っていれば毎回の pip install を省く。
if ! python -c 'import PySide6, fitz, pikepdf, fontTools' >/dev/null 2>&1; then
  python -m pip install --upgrade pip
  python -m pip install -r requirements.txt
fi

if [ ! -f samples/sample-drawing.pdf ]; then
  python scripts/make_sample.py
fi
PYTHONPATH=src python -m pdf_annotation_reader samples/sample-drawing.pdf
