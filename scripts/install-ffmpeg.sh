#!/usr/bin/env bash
# Install a static ffmpeg build (BtbN, GPL: x264, zimg/zscale, libvmaf) into /tmp/ffmpeg and put it on PATH.
# Picks the newest stable "nX.Y" release asset (names change over time, so it is resolved via the API).
set -euo pipefail
api="https://api.github.com/repos/BtbN/FFmpeg-Builds/releases/latest"
url=$(curl -fsSL -H "Authorization: Bearer ${GITHUB_TOKEN:-}" "$api" 2>/dev/null || curl -fsSL "$api") 
url=$(echo "$url" | jq -r '[.assets[] | select(.name | test("^ffmpeg-n[0-9.]+-latest-linux64-gpl-[0-9.]+\\.tar\\.xz$"))] | sort_by(.name) | .[0].browser_download_url')
[[ -n "$url" && "$url" != "null" ]] || url="https://github.com/BtbN/FFmpeg-Builds/releases/download/latest/ffmpeg-master-latest-linux64-gpl.tar.xz"
echo "[ffmpeg] $url"
curl -fsSL -o /tmp/ffmpeg.tar.xz "$url"
mkdir -p /tmp/ffmpeg && tar -xf /tmp/ffmpeg.tar.xz -C /tmp/ffmpeg --strip-components=1
[[ -n "${GITHUB_PATH:-}" ]] && echo "/tmp/ffmpeg/bin" >> "$GITHUB_PATH"
/tmp/ffmpeg/bin/ffmpeg -hide_banner -version | head -1
/tmp/ffmpeg/bin/ffmpeg -hide_banner -filters | grep -E " (zscale|libvmaf|tonemap) "
