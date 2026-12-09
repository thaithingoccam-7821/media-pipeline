#!/usr/bin/env bash
# Download a video URL, remux to faststart mp4/mkv without re-encoding,
# split into <=1900MiB parts when needed.
# Usage: leech.sh <video_url> <output_basename> [headers_json]
# Produces: parts/part_000 ... and prints part count to parts/count
set -euo pipefail

URL="$1"
OUTBASE="${2:-video}"
HEADERS_JSON="${3:-}"

WORK="$(pwd)/leech_work"
PARTS="$(pwd)/parts"
rm -rf "$WORK" "$PARTS"
mkdir -p "$WORK" "$PARTS"

header_args=()
if [[ -n "$HEADERS_JSON" && "$HEADERS_JSON" != "{}" ]]; then
  while IFS= read -r line; do
    header_args+=(-H "$line")
  done < <(python3 -c "
import json, sys
for k, v in json.loads(sys.argv[1]).items():
    print(f'{k}: {v}')
" "$HEADERS_JSON")
fi

lower_url="${URL%%\?*}"
lower_url="${lower_url,,}"

if [[ "$lower_url" == *.m3u8 || "$lower_url" == *.m3u ]]; then
  echo "[leech] HLS input detected"
  hflags=()
  for h in "${header_args[@]:-}"; do
    [[ -n "$h" && "$h" != "-H" ]] && hflags+=(-headers "$h\r\n")
  done
  ffmpeg -hide_banner -loglevel warning -y \
    ${hflags[@]:-} \
    -i "$URL" \
    -map 0 -c copy -bsf:a aac_adtstoasc -movflags +faststart \
    "$WORK/video.mp4"
else
  echo "[leech] direct download"
  aria_args=(aria2c -x 16 -s 16 -k 8M --max-tries=5 --retry-wait=3
    --file-allocation=none --console-log-level=warn --summary-interval=30
    -d "$WORK" -o raw.bin)
  for ((i=0; i<${#header_args[@]}; i+=2)); do
    aria_args+=(--header="${header_args[i+1]}")
  done
  "${aria_args[@]}" "$URL" || {
    echo "[leech] aria2 failed, trying ffmpeg direct"
    ffmpeg -hide_banner -loglevel warning -y -i "$URL" -map 0 -c copy -movflags +faststart "$WORK/video.mp4" || \
      ffmpeg -hide_banner -loglevel warning -y -i "$URL" -map 0 -c copy -c:s mov_text -movflags +faststart "$WORK/video.mp4"
  }
  if [[ -f "$WORK/raw.bin" && ! -f "$WORK/video.mp4" ]]; then
    echo "[leech] remuxing with faststart"
    ffmpeg -hide_banner -loglevel warning -y -i "$WORK/raw.bin" -map 0 -c copy -movflags +faststart "$WORK/video.mp4" || \
    ffmpeg -hide_banner -loglevel warning -y -i "$WORK/raw.bin" -map 0 -c copy -c:s mov_text -movflags +faststart "$WORK/video.mp4" || \
    ffmpeg -hide_banner -loglevel warning -y -i "$WORK/raw.bin" -map 0:v -map 0:a -c copy -movflags +faststart "$WORK/video.mp4" || {
      echo "[leech] remux to mp4 failed, keeping original container"
      mv "$WORK/raw.bin" "$WORK/video.mp4"
    }
    rm -f "$WORK/raw.bin"
  fi
fi

[[ -f "$WORK/video.mp4" ]] || { echo "[leech] ERROR: no output file"; exit 1; }

SIZE=$(stat -c%s "$WORK/video.mp4")
echo "[leech] final size: $SIZE bytes"

LIMIT=$((1900 * 1024 * 1024))
if (( SIZE > LIMIT )); then
  echo "[leech] splitting into ${LIMIT}-byte parts"
  split -b "$LIMIT" -d -a 3 "$WORK/video.mp4" "$PARTS/part_"
  rm -f "$WORK/video.mp4"
else
  mv "$WORK/video.mp4" "$PARTS/part_000"
fi

COUNT=$(ls "$PARTS"/part_* | wc -l)
echo "$COUNT" > "$PARTS/count"
echo "[leech] parts: $COUNT"
ls -la "$PARTS"
