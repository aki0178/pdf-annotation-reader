#!/usr/bin/env bash
set -euo pipefail

cd "$(dirname "$0")/.."

PYTHON="python3"
if [[ -x .venv/bin/python ]]; then
  PYTHON=".venv/bin/python"
fi
if ! "$PYTHON" -c 'import PySide6, fitz, pikepdf, fontTools' >/dev/null 2>&1; then
  "$PYTHON" -m pip install -r requirements.txt
fi
PYTHONPATH=src "$PYTHON" -m unittest discover -s tests -v

rm -rf dist
mkdir -p dist/pdf-annotation-reader
rsync -a \
  --exclude '.git/' \
  --exclude '.github/' \
  --exclude '.venv/' \
  --exclude '__pycache__/' \
  --exclude 'samples/*.pdf' \
  ./ dist/pdf-annotation-reader/
chmod +x dist/pdf-annotation-reader/*.command
(
  cd dist
  zip -qr pdf-annotation-reader.zip pdf-annotation-reader
)

if [[ "${1:-}" == "--build-only" ]]; then
  echo "Built dist/pdf-annotation-reader.zip"
  exit 0
fi

VERSION="$(cat VERSION.txt)"
if gh release view "v$VERSION" >/dev/null 2>&1; then
  echo "Version release v$VERSION already exists; keeping its asset unchanged."
else
  gh release create "v$VERSION" dist/pdf-annotation-reader.zip --title "PDF注釈リーダー $VERSION" --notes "Version $VERSION"
fi

if gh release view latest >/dev/null 2>&1; then
  gh release upload latest dist/pdf-annotation-reader.zip --clobber
  gh release edit latest --title "PDF注釈リーダー $VERSION" --notes "Version $VERSION"
else
  gh release create latest dist/pdf-annotation-reader.zip --title "PDF注釈リーダー $VERSION" --notes "Version $VERSION"
fi
