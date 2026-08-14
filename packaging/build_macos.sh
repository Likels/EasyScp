#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

if ! python3 -m PyInstaller --version >/dev/null 2>&1; then
  echo "PyInstaller is missing. Installing it..."
  python3 -m pip install pyinstaller
fi

python3 scripts/prepare_scrcpy.py --force

rm -rf build dist
python3 -m PyInstaller \
  --noconfirm \
  --clean \
  --onefile \
  --windowed \
  --name AndroidMirror \
  --add-data "tools:tools" \
  app.py

VERSION="$(git describe --tags --always --dirty 2>/dev/null || echo dev)"
ARCH="$(python3 -c 'import platform; print("arm64" if platform.machine().lower() in ("arm64", "aarch64") else "x86_64")')"
mkdir -p release

APP_BUNDLE="dist/AndroidMirror.app"
DMG="release/AndroidMirror-macos-${ARCH}-${VERSION}.dmg"
hdiutil create -volname "Android Mirror" -srcfolder "$APP_BUNDLE" -ov -format UDZO "$DMG"

echo ""
echo "macOS installer image: $DMG"
