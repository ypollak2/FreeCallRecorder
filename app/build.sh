#!/bin/bash
# Build FreeCallRecorder.app (menu bar front end) into ~/Applications. No Xcode required.
set -euo pipefail
cd "$(dirname "$0")"
APP="${1:-$HOME/Applications/FreeCallRecorder.app}"

rm -rf "$APP"
mkdir -p "$APP/Contents/MacOS" "$APP/Contents/Resources"
swiftc -O CallRecBar.swift -o "$APP/Contents/MacOS/FreeCallRecorder"
# interface strings in every supported language; the app falls back to ~/bin's copy
cp ../bin/callrec-strings.json "$APP/Contents/Resources/"

cat > "$APP/Contents/Info.plist" <<'PLIST'
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>CFBundleName</key><string>FreeCallRecorder</string>
  <key>CFBundleExecutable</key><string>FreeCallRecorder</string>
  <key>CFBundleIdentifier</key><string>org.freecallrecorder.app</string>
  <key>CFBundleVersion</key><string>1.0</string>
  <key>CFBundlePackageType</key><string>APPL</string>
  <key>LSMinimumSystemVersion</key><string>13.0</string>
  <key>LSUIElement</key><true/>
  <key>NSMicrophoneUsageDescription</key>
  <string>FreeCallRecorder records your calls locally so they can be transcribed on this machine.</string>
</dict></plist>
PLIST

# Stable ad-hoc identity, so macOS keeps the microphone grant across rebuilds.
codesign --force --sign - --identifier org.freecallrecorder.app "$APP"
echo "built → $APP"
