#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")/.."
swift build -c release
BIN_DIR="$(swift build -c release --show-bin-path)"
APP="$PWD/dist/LifeLog.app"
mkdir -p "$APP/Contents/MacOS"
cp "$BIN_DIR/LifeLogBar" "$APP/Contents/MacOS/"
cp Info.plist "$APP/Contents/Info.plist"
for BROWSER in Chromium Firefox; do
  DEST="$APP/Contents/Resources/BrowserCompanion/$BROWSER"
  mkdir -p "$DEST"
  cp BrowserCompanion/background.js BrowserCompanion/content.js BrowserCompanion/options.js BrowserCompanion/options.html "$DEST/"
  if [ "$BROWSER" = Firefox ]; then
    cp BrowserCompanion/manifest.firefox.json "$DEST/manifest.json"
  else
    cp BrowserCompanion/manifest.json "$DEST/manifest.json"
  fi
done
codesign --force --options runtime --sign "${LIFELOG_SIGNING_IDENTITY:--}" "$APP"
printf 'Built %s\n' "$APP"
