#!/usr/bin/env python3
"""Upload video parts to a Telegram channel using pyrofork.

Usage:
  python3 upload.py --channel CHANNEL_ID --caption-file caption.txt part1 part2 ...

Env:
  TG_API_ID, TG_API_HASH, TG_SESSION_STRING (pyrofork session string)
"""
import argparse
import asyncio
import os
import sys

from pyrogram import Client


def human(n: float) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.1f}{unit}"
        n /= 1024
    return f"{n:.1f}GB"


async def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--channel", required=True)
    ap.add_argument("--caption-file", required=True)
    ap.add_argument("parts", nargs="+")
    args = ap.parse_args()

    api_id = int(os.environ["TG_API_ID"])
    api_hash = os.environ["TG_API_HASH"]
    bot_token = os.environ.get("TG_BOT_TOKEN", "").strip()
    session = os.environ.get("TG_SESSION_STRING", "").strip()
    caption = open(args.caption_file, encoding="utf-8").read().strip()
    channel = int(args.channel)

    results = []
    client_kwargs = dict(api_id=api_id, api_hash=api_hash, in_memory=True, no_updates=True)
    if bot_token:
        client_kwargs["bot_token"] = bot_token
    else:
        client_kwargs["session_string"] = session
    async with Client("leech-runner", **client_kwargs) as app:
        for path in args.parts:
            size = os.path.getsize(path)
            name = os.path.basename(path)
            print(f"[upload] start {name} ({human(size)})", flush=True)
            last_log = [0.0]

            def progress(cur: int, total: int) -> None:
                import time
                now = time.time()
                if now - last_log[0] >= 20:
                    last_log[0] = now
                    print(f"[upload] {name}: {human(cur)}/{human(total)}", flush=True)

            msg = await app.send_document(
                channel,
                path,
                caption=caption,
                file_name=name,
                force_document=True,
                progress=progress,
            )
            print(f"[upload] done {name} -> message_id={msg.id}", flush=True)
            results.append({
                "part": name,
                "message_id": msg.id,
                "size": size,
            })

    import json
    with open(os.environ.get("PARTS_JSON", "parts.json"), "w", encoding="utf-8") as f:
        json.dump(results, f)
    print("[upload] all parts uploaded", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
