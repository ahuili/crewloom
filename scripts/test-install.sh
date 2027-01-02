#!/bin/bash
# Verify install.sh in a temporary destination without touching /Applications.
set -euo pipefail

cd "$(dirname "$0")/.."
ZIP="${CREWLOOM_ZIP:-output/Crewloom-Mac-arm64.zip}"
[[ -f "$ZIP" ]] || { echo "先构建 $ZIP" >&2; exit 1; }

tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT
dest="$tmp/Applications"

bash -n scripts/install.sh
CREWLOOM_ZIP="$ZIP" CREWLOOM_DEST="$dest" CREWLOOM_NO_OPEN=1 scripts/install.sh
[[ -d "$dest/Crewloom.app" ]]

touch "$dest/Crewloom.app/Contents/old-marker"
CREWLOOM_ZIP="$ZIP" CREWLOOM_DEST="$dest" CREWLOOM_NO_OPEN=1 scripts/install.sh
[[ ! -e "$dest/Crewloom.app/Contents/old-marker" ]]
codesign --verify --deep --strict "$dest/Crewloom.app"
bundle_id="$(/usr/libexec/PlistBuddy -c 'Print :CFBundleIdentifier' "$dest/Crewloom.app/Contents/Info.plist")"
[[ "$bundle_id" == "app.crewloom.desktop" ]]

# Verify an invalid bundle is rejected before touching the existing installed app.
touch "$dest/Crewloom.app/Contents/keep-me"
mkdir -p "$tmp/bad/Crewloom.app/Contents"
cat >"$tmp/bad/Crewloom.app/Contents/Info.plist" <<'PLIST'
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict><key>CFBundleIdentifier</key><string>com.example.invalid</string></dict></plist>
PLIST
(cd "$tmp/bad" && ditto -c -k --keepParent Crewloom.app "$tmp/bad.zip")
if CREWLOOM_ZIP="$tmp/bad.zip" CREWLOOM_DEST="$dest" CREWLOOM_NO_OPEN=1 scripts/install.sh >/dev/null 2>&1; then
  echo "invalid bundle unexpectedly succeeded" >&2
  exit 1
fi
[[ -e "$dest/Crewloom.app/Contents/keep-me" ]]
rm -f "$dest/Crewloom.app/Contents/keep-me"

if [[ "$(uname -s)" == "Darwin" ]]; then
  CREWLOOM_ZIP="$ZIP" CREWLOOM_DEST="$tmp/Applications-2" CREWLOOM_NO_OPEN=1 scripts/install.sh >/dev/null
  [[ -d "$tmp/Applications-2/Crewloom.app" ]]
fi
echo "✓ install.sh temporary install and replacement checks passed"
