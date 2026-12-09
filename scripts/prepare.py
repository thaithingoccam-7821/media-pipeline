#!/usr/bin/env python3
"""Build caption + final part filenames matching the TeleHub channel format.

Usage: prepare.py --title ... --year ... --quality ... [--imdb-id ...] [--tmdb-id ...]
         [--media-type movie|series] [--season N] [--episode N] [--episode-title ...]

Reads parts/count + parts/part_* and renames them to final names in parts/final/.
Writes caption.txt and meta.json in cwd.
"""
import argparse
import json
import os
import re
import shutil
import sys


def safe_name(title, year, quality, ext, season=None, episode=None):
    base = re.sub(r"[^\w\s.-]+", " ", title or "video", flags=re.UNICODE)
    base = re.sub(r"[\s_.-]+", ".", base).strip(".") or "video"
    parts = [base]
    if year:
        parts.append(str(year))
    if season is not None and episode is not None:
        parts.append(f"S{int(season):02d}E{int(episode):02d}")
    if quality:
        parts.append(re.sub(r"[^\w.-]+", "", quality))
    return ".".join(parts) + ext


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--title", required=True)
    ap.add_argument("--year", default="")
    ap.add_argument("--quality", default="")
    ap.add_argument("--imdb-id", default="")
    ap.add_argument("--tmdb-id", default="")
    ap.add_argument("--media-type", default="movie")
    ap.add_argument("--season", default="")
    ap.add_argument("--episode", default="")
    ap.add_argument("--episode-title", default="")
    ap.add_argument("--ext", default=".mp4")
    args = ap.parse_args()

    season = int(args.season) if args.season.strip().isdigit() else None
    episode = int(args.episode) if args.episode.strip().isdigit() else None

    filename = safe_name(args.title, args.year or None, args.quality, args.ext, season, episode)

    lines = [filename]
    if args.media_type == "series" and season and episode:
        ep = f"S{season:02d}E{episode:02d}"
        if args.episode_title:
            ep += f" · {args.episode_title}"
        lines.append(ep)
    ids = []
    if args.imdb_id:
        ids.append(f"imdb={args.imdb_id}")
    if args.tmdb_id:
        ids.append(f"tmdb={args.tmdb_id}")
    if ids:
        lines.append(" ".join(ids))
    caption = "\n".join(lines)

    with open("caption.txt", "w", encoding="utf-8") as f:
        f.write(caption)

    count = int(open("parts/count").read().strip())
    os.makedirs("parts/final", exist_ok=True)
    final_parts = []
    if count == 1:
        dst = os.path.join("parts/final", filename)
        shutil.move("parts/part_000", dst)
        final_parts.append(dst)
    else:
        for i in range(1, count + 1):
            src = f"parts/part_{i-1:03d}"
            dst = os.path.join("parts/final", f"{filename}.{i:03d}")
            shutil.move(src, dst)
            final_parts.append(dst)

    meta = {
        "filename": filename,
        "parts": [os.path.basename(p) for p in final_parts],
        "total_size": sum(os.path.getsize(p) for p in final_parts),
    }
    with open("meta.json", "w", encoding="utf-8") as f:
        json.dump(meta, f)
    print(json.dumps(meta))
    return 0


if __name__ == "__main__":
    sys.exit(main())
