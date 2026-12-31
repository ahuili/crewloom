#!/bin/bash
# Verify install.sh in a temporary destination without touching /Applications.
set -euo pipefail

cd "$(dirname "$0")/.."
ZIP="${CREWLOOM_ZIP:-output/Crewloom-Mac-arm64.zip}"
[[ -f "$ZIP" ]] || { echo "先构建 $ZIP" >&2; exit 1; }

tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT
dest="$tmp/Applications"

sh -n scripts/install.sh
CREWLOOM_ZIP="$ZIP" CREWLOOM_DEST="$dest" CREWLOOM_NO_OPEN=1 scripts/install.sh
[[ -d "$dest/Crewloom.app" ]]

touch "$dest/Crewloom.app/Contents/old-marker"
CREWLOOM_ZIP="$ZIP" CREWLOOM_DEST="$dest" CREWLOOM_NO_OPEN=1 scripts/install.sh
[[ ! -e "$dest/Crewloom.app/Contents/old-marker" ]]
codesign --verify --deep --strict "$dest/Crewloom.app"
bundle_id="$(/usr/libexec/PlistBuddy -c 'Print :CFBundleIdentifier' "$dest/Crewloom.app/Contents/Info.plist")"
[[ "$bundle_id" == "app.crewloom.desktop" ]]

if [[ "$(uname -s)" == "Darwin" ]]; then
  CREWLOOM_ZIP="$ZIP" CREWLOOM_DEST="$tmp/Applications-2" CREWLOOM_NO_OPEN=1 scripts/install.sh >/dev/null
  [[ -d "$tmp/Applications-2/Crewloom.app" ]]
fi
echo "✓ install.sh temporary install and replacement checks passed"
