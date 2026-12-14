#!/usr/bin/env bash
set -euxo pipefail
trap 'echo "::error::release.sh failed at line $LINENO: $BASH_COMMAND"' ERR

cd "$(dirname "$0")/.."

PYTHON="python3"
if [[ -x .venv/bin/python ]]; then
  PYTHON=".venv/bin/python"
elif ! python3 -c 'import fitz, pikepdf, fontTools' >/dev/null 2>&1; then
  python3 -m venv .venv-release
  PYTHON=".venv-release/bin/python"
  "$PYTHON" -m pip install --upgrade pip
  "$PYTHON" -m pip install "PyMuPDF==1.26.*" "pikepdf==9.3.0" fonttools
fi
PYTHONPATH=src "$PYTHON" -m unittest discover -s tests -v

rm -rf dist
mkdir -p dist/pdf-annotation-reader
rsync -a \
  --exclude '.git/' \
  --exclude '.github/' \
  --exclude '.venv/' \
  --exclude '.venv-release/' \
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
