#!/usr/bin/env python3
"""Upload video parts to a Telegram channel using pyrofork, multi-bot rotation.

Usage:
  python3 upload.py --channel CHANNEL_ID --caption-file caption.txt part1 part2 ...

Env:
  TG_API_ID, TG_API_HASH
  TG_BOT_TOKEN (bot 1) + optional TG_BOT_TOKEN_2..TG_BOT_TOKEN_4, or TG_BOT_TOKENS comma-separated.
  TG_SESSION_STRING fallback when no bot token at all.
"""
import argparse
import asyncio
import os
import urllib.request
import re
import sys

from pyrogram import Client


def human(n: float) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.1f}{unit}"
        n /= 1024
    return f"{n:.1f}GB"


def fetch_bot_sessions() -> dict:
    """Lay pyrogram session strings tu hub — tranh ImportBotAuthorization flood-wait."""
    try:
        hub = os.environ.get("HUB_BASE_URL", "https://telecolehub.duckdns.org").rstrip("/")
        key = os.environ.get("VPS_API_KEY", "").strip()
        if not key:
            return {}
        req = urllib.request.Request(f"{hub}/pool/bot-sessions?api_key={key}")
        with urllib.request.urlopen(req, timeout=20) as resp:
            import json as _j
            return (_j.loads(resp.read().decode()) or {}).get("sessions") or {}
    except Exception as e:
        print(f"[upload] bot sessions fetch failed: {str(e)[:80]}", flush=True)
        return {}


def collect_tokens() -> list:
    tokens = []
    blob = os.environ.get("TG_BOT_TOKENS", "").strip()
    if blob:
        tokens.extend(t.strip() for t in blob.split(",") if t.strip())
    first = os.environ.get("TG_BOT_TOKEN", "").strip()
    if first and first not in tokens:
        tokens.insert(0, first)
    numbered = []
    for key, val in os.environ.items():
        m = re.fullmatch(r"TG_BOT_TOKEN_(\d+)", key)
        if m and val.strip():
            numbered.append((int(m.group(1)), val.strip()))
    for _i, t in sorted(numbered):
        if t not in tokens:
            tokens.append(t)
    return tokens


UPLOAD_TOTAL = {"bytes": 0, "done_bytes": 0, "base": 0}


def report_upload_progress(cur_extra: int = 0) -> None:
    if not os.environ.get("PROGRESS_URL") or not os.environ.get("JOB_ID"):
        return
    total = UPLOAD_TOTAL["bytes"]
    if total <= 0:
        return
    frac = min(0.99, (UPLOAD_TOTAL["done_bytes"] + cur_extra) / total)
    pct = 70 + int(28 * frac)
    os.system(f"python3 scripts/progress.py {pct} uploading >/dev/null 2>&1 &")


async def upload_part(app: Client, channel: int, path: str, caption: str, bot_idx: int) -> dict:
    size = os.path.getsize(path)
    name = os.path.basename(path)
    print(f"[upload] start {name} ({human(size)}) bot{bot_idx + 1}", flush=True)
    import time
    last_log = [0.0]
    part_base = [0]

    def progress(cur: int, total: int) -> None:
        now = time.time()
        if now - last_log[0] >= 20:
            last_log[0] = now
            print(f"[upload] {name}: {human(cur)}/{human(total)}", flush=True)
            report_upload_progress(cur)
        if cur >= total:
            UPLOAD_TOTAL["done_bytes"] += total - part_base[0]
            part_base[0] = total
            report_upload_progress(0)

    msg = await app.send_document(
        channel,
        path,
        caption=caption,
        file_name=name,
        force_document=True,
        progress=progress,
    )
    print(f"[upload] done {name} -> message_id={msg.id} (bot{bot_idx + 1})", flush=True)
    return {"part": name, "message_id": msg.id, "size": size}


async def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--channel", required=True)
    ap.add_argument("--caption-file", required=True)
    ap.add_argument("parts", nargs="+")
    args = ap.parse_args()

    api_id = int(os.environ["TG_API_ID"])
    api_hash = os.environ["TG_API_HASH"]
    tokens = collect_tokens()
    session = os.environ.get("TG_SESSION_STRING", "").strip()
    caption = open(args.caption_file, encoding="utf-8").read().strip()
    channel = int(args.channel)

    if not tokens and not session:
        print("[upload] FATAL: no bot token or session string", flush=True)
        return 2

    # one client per bot (or single session client)
    # only use as many bots as there are parts — fewer simultaneous authorizations per job.
    # rotate the starting bot by job content so concurrent jobs spread across the pool.
    use_tokens = tokens
    if tokens and len(tokens) > len(args.parts):
        offset = hash(args.parts[0]) % len(tokens)
        use_tokens = [tokens[(offset + i) % len(tokens)] for i in range(len(args.parts))]
    sessions_map = fetch_bot_sessions()
    clients = []
    if use_tokens:
        for i, tok in enumerate(use_tokens):
            # token list la 1-indexed theo thu tu pool — session key tuong ung index goc
            tok_idx = tokens.index(tok) + 1
            sess = sessions_map.get(str(tok_idx), "")
            if sess:
                clients.append(Client(f"leech-bot{i + 1}", api_id=api_id, api_hash=api_hash, session_string=sess,
                                      in_memory=True, no_updates=True, sleep_threshold=900))
            else:
                clients.append(Client(f"leech-bot{i + 1}", api_id=api_id, api_hash=api_hash, bot_token=tok,
                                      in_memory=True, no_updates=True, sleep_threshold=900))
    else:
        clients.append(Client("leech-runner", api_id=api_id, api_hash=api_hash, session_string=session,
                              in_memory=True, no_updates=True, sleep_threshold=900))

    print(f"[upload] {len(clients)} uploader(s) for {len(args.parts)} part(s)", flush=True)
    results = [None] * len(args.parts)
    UPLOAD_TOTAL["bytes"] = sum(os.path.getsize(p) for p in args.parts)
    report_upload_progress(0)

    async def worker(idx: int, path: str):
        # primary bot round-robin; on failure try each other bot once
        order = [clients[(idx + off) % len(clients)] for off in range(len(clients))]
        last_err = None
        for app in order:
            bot_idx = clients.index(app)
            try:
                results[idx] = await upload_part(app, channel, path, caption, bot_idx)
                return
            except Exception as e:
                last_err = e
                print(f"[upload] {os.path.basename(path)} failed on bot{bot_idx + 1}: {str(e)[:120]} — trying next", flush=True)
                await asyncio.sleep(5)
        raise last_err or RuntimeError("upload failed on all bots")

    # connect clients; drop bots that fail authorization instead of dying
    live = []
    for c in clients:
        try:
            await c.start()
            live.append(c)
        except Exception as e:
            print(f"[upload] a bot failed to authorize: {str(e)[:100]} — skipping it", flush=True)
    clients[:] = live
    if not clients:
        print("[upload] FATAL: no bot could authorize", flush=True)
        return 3
    try:
        # concurrent upload, bounded by number of bots * 2 (each bot can handle 2 parallel parts)
        sem = asyncio.Semaphore(max(2, len(clients) * 2))

        async def bounded(idx, path):
            async with sem:
                await worker(idx, path)

        await asyncio.gather(*(bounded(i, p) for i, p in enumerate(args.parts)))
    finally:
        for c in clients:
            try:
                await c.stop()
            except Exception:
                pass

    import json
    with open(os.environ.get("PARTS_JSON", "parts.json"), "w", encoding="utf-8") as f:
        json.dump(results, f)
    print("[upload] all parts uploaded", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
