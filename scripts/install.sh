#!/bin/bash
# Install the latest Crewloom release on macOS.
#
# One-line use:
#   curl -fsSL https://raw.githubusercontent.com/ahuili/crewloom/main/scripts/install.sh | bash
#
# Supported test and local-install overrides:
#   CREWLOOM_ZIP=/path/to/Crewloom-Mac-arm64.zip
#   CREWLOOM_DEST=/path/to/Applications
#   CREWLOOM_NO_OPEN=1
#   CREWLOOM_VERSION=0.1.0
set -euo pipefail

OWNER="${CREWLOOM_OWNER:-ahuili}"
REPO="${CREWLOOM_REPO:-crewloom}"
DEST="${CREWLOOM_DEST:-/Applications}"
ZIP="${CREWLOOM_ZIP:-}"
VERSION="${CREWLOOM_VERSION:-}"
NO_OPEN="${CREWLOOM_NO_OPEN:-}"
APP_NAME="Crewloom.app"

[[ "$(uname -s)" == "Darwin" ]] || { echo "Crewloom 只支持 macOS。" >&2; exit 1; }
major="$(sw_vers -productVersion | cut -d. -f1)"
(( major >= 14 )) || { echo "Crewloom 需要 macOS 14 (Sonoma) 或更新版本。" >&2; exit 1; }
[[ "$(uname -m)" == "arm64" ]] || { echo "当前安装包只支持 Apple Silicon Mac。" >&2; exit 1; }

tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT

if [[ -n "$ZIP" ]]; then
  [[ -f "$ZIP" ]] || { echo "找不到 ZIP：$ZIP" >&2; exit 1; }
  cp "$ZIP" "$tmp/app.zip"
  version_label="本地包"
else
  if [[ -z "$VERSION" ]]; then
    echo "▸ 查找最新 Crewloom 版本…"
    tag="$(curl -fsSL "https://api.github.com/repos/$OWNER/$REPO/releases/latest" | sed -n 's/.*"tag_name"[[:space:]]*:[[:space:]]*"\(v[^"]*\)".*/\1/p' | head -1)"
    [[ -n "$tag" ]] || { echo "没有找到 Crewloom Release。" >&2; exit 1; }
    VERSION="${tag#v}"
  else
    VERSION="${VERSION#v}"
    tag="v$VERSION"
  fi
  version_label="$VERSION"
  base="https://github.com/$OWNER/$REPO/releases/download/$tag"
  echo "▸ 下载 Crewloom ${version_label}…"
  curl -fL --progress-bar "$base/Crewloom-Mac-arm64.zip" -o "$tmp/app.zip"
  echo "▸ 校验下载包…"
  if curl -fLsS "$base/SHA256SUMS" -o "$tmp/SHA256SUMS"; then
    expected="$(sed -n 's/^\([0-9a-fA-F]\{64\}\)[[:space:]].*Crewloom-Mac-arm64\.zip$/\1/p' "$tmp/SHA256SUMS" | head -1)"
    actual="$(shasum -a 256 "$tmp/app.zip" | awk '{print $1}')"
    expected_lc="$(printf '%s' "$expected" | tr '[:upper:]' '[:lower:]')"
    actual_lc="$(printf '%s' "$actual" | tr '[:upper:]' '[:lower:]')"
    [[ -n "$expected_lc" && "$actual_lc" == "$expected_lc" ]] || { echo "下载包 SHA-256 校验失败。" >&2; exit 1; }
  else
    echo "⚠️ 当前 Release 没有 SHA256SUMS，跳过摘要校验。" >&2
  fi
fi

mkdir "$tmp/unpacked"
ditto -x -k "$tmp/app.zip" "$tmp/unpacked"
src="$tmp/unpacked/$APP_NAME"
[[ -d "$src" ]] || { echo "ZIP 里没有 $APP_NAME。" >&2; exit 1; }
bundle_id="$(/usr/libexec/PlistBuddy -c 'Print :CFBundleIdentifier' "$src/Contents/Info.plist" 2>/dev/null || true)"
[[ "$bundle_id" == "app.crewloom.desktop" ]] || { echo "安装包 Bundle ID 异常：$bundle_id" >&2; exit 1; }
codesign --verify --deep --strict "$src" >/dev/null 2>&1 || { echo "安装包代码签名校验失败。" >&2; exit 1; }

if [[ ! -d "$DEST" ]]; then
  parent="$(dirname "$DEST")"
  if [[ -d "$parent" && -w "$parent" ]]; then
    mkdir -p "$DEST"
  else
    DEST="$HOME/Applications"
  fi
fi
if [[ ! -w "$DEST" ]]; then
  DEST="$HOME/Applications"
fi
mkdir -p "$DEST"
target="$DEST/$APP_NAME"
staged="$DEST/.Crewloom.app.new.$$"
backup="$DEST/.Crewloom.app.old.$$"
trap 'rm -rf "$tmp" "$staged"' EXIT

rm -rf "$staged" "$backup"
ditto "$src" "$staged"
xattr -dr com.apple.quarantine "$staged" 2>/dev/null || true

if pgrep -f "$target/Contents/MacOS/Crewloom" >/dev/null 2>&1; then
  echo "▸ 退出正在运行的 Crewloom…"
  pkill -f "$target/Contents/MacOS/Crewloom" || true
  for _ in $(seq 1 30); do
    pgrep -f "$target/Contents/MacOS/Crewloom" >/dev/null 2>&1 || break
    sleep 0.2
  done
fi

if [[ -d "$target" ]]; then
  mv "$target" "$backup"
fi
if mv "$staged" "$target"; then
  rm -rf "$backup"
else
  if [[ -d "$backup" && ! -e "$target" ]]; then
    mv "$backup" "$target" || true
  fi
  echo "安装替换失败，已保留原应用。" >&2
  exit 1
fi
echo "✓ 已安装 Crewloom $version_label 到 $target"

if [[ -z "$NO_OPEN" ]]; then
  open "$target"
fi
