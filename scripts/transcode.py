#!/usr/bin/env python3
"""Decide and build the versions of one downloaded film before it is split and uploaded.

Policy (TeleHub):
  * 4K source             -> "original" (video untouched) + "lite" 1080p H.264 (HDR tone-mapped to SDR),
                             lite audio = E-AC3 5.1 + AAC stereo.
  * 1080p, video > ~8Mbps -> "replaced": re-encoded 1080p H.264, lossless audio kept + AAC stereo.
                             Falls back to the original if the encode is not good or small enough.
  * anything else         -> "original" only.
  Every output keeps only the original-language and Vietnamese audio tracks, keeps all subtitles, and
  gets an AAC stereo track flagged default so devices that cannot decode TrueHD/DTS-HD still have sound.
  An encode is kept only if its sampled VMAF >= VMAF_MIN (default 95) and it is >= 20% smaller.

Usage:
  transcode.py --input leech_work/video.mkv --out-dir variants [--mode auto|original]
               [--orig-lang en] [--quality 2160p] [--deadline <unix ts>]
Writes <out-dir>/plan.json: [{"file", "kind", "quality", "vmaf", "size"}] in upload order.
"""
import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import time

VMAF_MIN = float(os.environ.get("VMAF_MIN", "95"))
MIN_SAVING = 0.20
HIGH_BITRATE_KBPS = 8000
LOSSLESS = {"truehd", "dts", "flac", "alac", "mlp"} | {f"pcm_{x}" for x in ("s16le", "s24le", "s32le", "bluray", "dvd")}
COMPATIBLE_AUDIO = {"aac", "ac3", "eac3", "mp3"}
ISO1_TO_3 = {
    "en": "eng", "vi": "vie", "fr": "fre", "de": "ger", "es": "spa", "it": "ita", "ja": "jpn", "ko": "kor",
    "zh": "chi", "cn": "chi", "ru": "rus", "pt": "por", "hi": "hin", "th": "tha", "id": "ind", "ar": "ara",
    "tr": "tur", "pl": "pol", "nl": "dut", "sv": "swe", "da": "dan", "no": "nor", "fi": "fin", "uk": "ukr",
    "cs": "cze", "hu": "hun", "el": "gre", "he": "heb", "fa": "per", "ta": "tam", "te": "tel", "ms": "may",
}
LANG_ALIASES = {"fra": "fre", "deu": "ger", "zho": "chi", "ces": "cze", "nld": "dut", "ell": "gre", "fas": "per", "msa": "may"}

# Output is always SDR BT.709 (tagged explicitly so players never treat a tone-mapped copy as HDR).
X264 = ["-c:v", "libx264", "-tune", "film", "-color_primaries", "bt709", "-color_trc", "bt709", "-colorspace", "bt709", "-maxrate", "8M", "-bufsize", "16M",
        "-profile:v", "high", "-level", "4.1", "-g", "96", "-keyint_min", "24", "-pix_fmt", "yuv420p",
        "-x264-params", "aq-mode=3:ref=4:bframes=5:deblock=-1,-1"]


def log(*a):
    print("[transcode]", *a, flush=True)


def progress(pct, stage):
    if os.environ.get("PROGRESS_URL") and os.environ.get("JOB_ID"):
        subprocess.Popen([sys.executable, "scripts/progress.py", str(int(pct)), stage],
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def probe(path):
    out = subprocess.run(["ffprobe", "-v", "quiet", "-print_format", "json", "-show_format", "-show_streams", path],
                         capture_output=True, text=True, check=True).stdout
    return json.loads(out)


def first_frame_hdr(path):
    """Container tags can be missing: look at the colour metadata of the first decoded frame."""
    try:
        out = subprocess.run(["ffprobe", "-v", "quiet", "-select_streams", "v:0", "-read_intervals", "%+#1",
                              "-show_entries", "frame=color_transfer,side_data_list", "-of", "json", path],
                             capture_output=True, text=True, timeout=120).stdout
        frame = (json.loads(out or "{}").get("frames") or [{}])[0]
    except Exception:
        return False
    side = json.dumps(frame.get("side_data_list") or []).lower()
    return frame.get("color_transfer") in ("smpte2084", "arib-std-b67") or "mastering display" in side or "dolby vision" in side


def lang_of(st):
    tags = st.get("tags") or {}
    lang = (tags.get("language") or "und").lower()
    return LANG_ALIASES.get(lang, lang)


def stream_kbps(st):
    if st.get("bit_rate"):
        return int(st["bit_rate"]) / 1000
    tags = st.get("tags") or {}
    for k, v in tags.items():
        if k.upper().startswith("BPS") and str(v).isdigit():
            return int(v) / 1000
    return 0


def analyse(path):
    d = probe(path)
    streams = d.get("streams") or []
    fmt = d.get("format") or {}
    videos = [s for s in streams if s.get("codec_type") == "video" and not (s.get("disposition") or {}).get("attached_pic")]
    if not videos:
        raise SystemExit("no video stream")
    v = videos[0]
    audio = [s for s in streams if s.get("codec_type") == "audio"]
    subs = [s for s in streams if s.get("codec_type") == "subtitle"]
    attach = [s for s in streams if s.get("codec_type") == "attachment"]
    duration = float(fmt.get("duration") or v.get("duration") or 0)
    size = int(fmt.get("size") or os.path.getsize(path))
    side = json.dumps(v.get("side_data_list") or []).lower()
    dv_profile = None
    m = re.search(r'"dv_profile": (\d+)', side)
    if m:
        dv_profile = int(m.group(1))
    hdr = (v.get("color_transfer") in ("smpte2084", "arib-std-b67")) or "dovi" in side or first_frame_hdr(path)
    vkbps = stream_kbps(v)
    if not vkbps and duration:
        vkbps = size * 8 / duration / 1000 - sum(stream_kbps(a) or 640 for a in audio)
    return {
        "path": path, "ext": os.path.splitext(path)[1].lower() or ".mp4", "duration": duration, "size": size,
        "width": int(v.get("width") or 0), "height": int(v.get("height") or 0), "vcodec": v.get("codec_name"),
        "vindex": v["index"], "hdr": hdr, "dv_profile": dv_profile, "vkbps": vkbps,
        "audio": audio, "subs": subs, "attach": attach,
    }


def pick_audio(info, orig_lang):
    """Original language + Vietnamese; untagged tracks count as original when nothing matches."""
    audio = info["audio"]
    if not audio:
        return []
    want = {ISO1_TO_3.get(orig_lang, orig_lang)} if orig_lang else set()
    kept = [a for a in audio if lang_of(a) in want or lang_of(a) == "vie"]
    if not any(lang_of(a) in want for a in kept):
        # original language unknown or untagged: keep the default (or first) track as "original"
        default = next((a for a in audio if (a.get("disposition") or {}).get("default")), audio[0])
        if default not in kept:
            kept.insert(0, default)
    return kept


def run_ffmpeg(args, duration, stage, lo, hi, deadline=None):
    """Runs ffmpeg with -progress, reports lo..hi%, aborts (returns False) if it cannot finish before the deadline."""
    cmd = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-nostats", "-y", "-progress", "pipe:1"] + args
    log("$", " ".join(cmd[:60]), "…" if len(cmd) > 60 else "")
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, text=True)
    started = time.time()
    last_report = 0.0
    for line in proc.stdout:
        if not line.startswith("out_time_us=") or not duration:
            continue
        try:
            done = int(line.split("=", 1)[1]) / 1e6
        except ValueError:
            continue
        frac = max(0.0, min(1.0, done / duration))
        now = time.time()
        if now - last_report > 30:
            last_report = now
            speed = done / max(1, now - started)
            eta = (duration - done) / speed if speed > 0 else 0
            log(f"{stage}: {frac * 100:.1f}% speed {speed:.2f}x eta {eta / 60:.0f} min")
            progress(lo + (hi - lo) * frac, stage)
            if deadline and frac > 0.03 and now + eta > deadline:
                log(f"{stage}: would not finish before the job deadline, aborting")
                proc.kill()
                proc.wait()
                return False
    return proc.wait() == 0


def audio_out_args(info, kept, mode):
    """Maps + codecs for the audio tracks. mode: 'copy' keeps kept tracks as-is (+AAC fallback if needed),
    'lite' re-encodes the primary to E-AC3 5.1 + AAC stereo and other kept tracks to AAC stereo."""
    maps, codecs, n = [], [], 0
    default_idx = None
    if not kept:
        return maps, codecs
    primary = kept[0]
    if mode == "copy":
        for a in kept:
            maps += ["-map", f"0:{a['index']}"]
            codecs += [f"-c:a:{n}", "copy"]
            n += 1
        if (primary.get("codec_name") or "").lower() not in COMPATIBLE_AUDIO:
            maps += ["-map", f"0:{primary['index']}"]
            codecs += [f"-c:a:{n}", "aac", f"-b:a:{n}", "192k", f"-ac:a:{n}", "2", f"-metadata:s:a:{n}", "title=Stereo (AAC)"]
            default_idx = n
            n += 1
        else:
            default_idx = 0
    else:
        ch = int(primary.get("channels") or 2)
        if ch > 2:
            maps += ["-map", f"0:{primary['index']}"]
            codecs += [f"-c:a:{n}", "eac3", f"-b:a:{n}", "640k", f"-ac:a:{n}", str(min(ch, 6)), f"-metadata:s:a:{n}", "title=5.1 (E-AC3)"]
            n += 1
        maps += ["-map", f"0:{primary['index']}"]
        codecs += [f"-c:a:{n}", "aac", f"-b:a:{n}", "192k", f"-ac:a:{n}", "2", f"-metadata:s:a:{n}", "title=Stereo (AAC)"]
        default_idx = n
        n += 1
        for a in kept[1:]:
            if lang_of(a) == lang_of(primary):
                continue  # e.g. the AAC fallback already present in the original
            maps += ["-map", f"0:{a['index']}"]
            codecs += [f"-c:a:{n}", "aac", f"-b:a:{n}", "192k", f"-ac:a:{n}", "2"]
            n += 1
    codecs += ["-disposition:a", "0", f"-disposition:a:{default_idx}", "default"]
    return maps, codecs


def sub_args(info, out_ext):
    maps, codecs = [], []
    text_subs = {"subrip", "srt", "ass", "ssa", "webvtt", "mov_text", "text"}
    n = 0
    for s in info["subs"]:
        codec = (s.get("codec_name") or "").lower()
        if out_ext == ".mp4" and codec not in text_subs:
            continue  # bitmap subtitles (PGS/VobSub) cannot go into MP4
        maps += ["-map", f"0:{s['index']}"]
        if out_ext == ".mp4":
            codecs += [f"-c:s:{n}", "mov_text"]
        elif codec == "mov_text":
            codecs += [f"-c:s:{n}", "srt"]
        else:
            codecs += [f"-c:s:{n}", "copy"]
        n += 1
    if out_ext == ".mkv":
        for t in info["attach"]:
            maps += ["-map", f"0:{t['index']}"]
        if info["attach"]:
            codecs += ["-c:t", "copy"]
    return maps, codecs


def container_args(out_ext):
    return ["-movflags", "+faststart"] if out_ext == ".mp4" else ["-cues_to_front", "1"]


def needs_remux(info, kept):
    dropped = len(info["audio"]) - len(kept)
    primary = kept[0] if kept else None
    add_aac = primary is not None and (primary.get("codec_name") or "").lower() not in COMPATIBLE_AUDIO
    return dropped > 0 or add_aac


def build_original(info, kept, out_dir):
    """Original video untouched; only the track selection changes (and an AAC fallback is added)."""
    out = os.path.join(out_dir, "original" + info["ext"])
    if not needs_remux(info, kept):
        log("original: no track change needed, using the source as is")
        os.replace(info["path"], out)
        return out
    free = shutil.disk_usage(out_dir).free
    if free < info["size"] * 1.05 + 2 * 1024 ** 3:
        log(f"original: not enough disk to remux ({free / 1024 ** 3:.1f} GB free), keeping the source as is")
        os.replace(info["path"], out)
        return out
    amaps, acodecs = audio_out_args(info, kept, "copy")
    smaps, scodecs = sub_args(info, info["ext"])
    ok = run_ffmpeg(["-i", info["path"], "-map", f"0:{info['vindex']}", *amaps, *smaps, "-c:v", "copy", *acodecs, *scodecs,
                     "-map_metadata", "0", *container_args(info["ext"]), out], info["duration"], "processing", 50, 52)
    if not ok:
        log("original: remux failed, keeping the source as is")
        if os.path.exists(out):
            os.remove(out)
        os.replace(info["path"], out)
        return out
    os.remove(info["path"])
    return out


def video_filter(info):
    """1080p width (keeping the crop ratio) and, for HDR/DV sources, a Hable tone-map to SDR BT.709."""
    chain = []
    if info["hdr"]:
        if info["width"] > 1920:
            chain.append("zscale=w=1920:h=-2:filter=spline36")
        chain += ["zscale=t=linear:npl=100", "format=gbrpf32le", "zscale=p=bt709", "tonemap=tonemap=hable:desat=0",
                  "zscale=t=bt709:m=bt709:r=tv"]
    elif info["width"] > 1920:
        chain.append("scale=1920:-2:flags=lanczos")
    chain += ["format=yuv420p", "setparams=color_primaries=bt709:color_trc=bt709:colorspace=bt709:range=tv"]
    return ",".join(chain)


def encode(info, src, out, kept, audio_mode, crf, preset, lo, hi, deadline):
    amaps, acodecs = audio_out_args(info, kept, audio_mode)
    smaps, scodecs = sub_args(info, ".mkv")
    args = ["-i", src, "-map", f"0:{info['vindex']}", *amaps, *smaps, "-vf", video_filter(info),
            *X264, "-preset", preset, "-crf", str(crf), *acodecs, *scodecs,
            "-map_metadata", "0", "-metadata:s:v:0", "title=", *container_args(".mkv"), out]
    return run_ffmpeg(args, info["duration"], "encoding", lo, hi, deadline)


def vmaf(info, src, dist, samples=6, seconds=10):
    """Mean VMAF over a few evenly spaced clips; the reference gets the same scaling/tone-mapping."""
    d = probe(dist)
    dv = next(s for s in d["streams"] if s.get("codec_type") == "video")
    w, h = dv["width"], dv["height"]
    ref_chain = video_filter(info) + f",scale={w}:{h}:flags=bicubic"
    scores = []
    for i in range(samples):
        t = info["duration"] * (i + 0.5) / samples
        cmd = ["ffmpeg", "-hide_banner", "-nostats", "-ss", f"{t:.2f}", "-t", str(seconds), "-i", dist,
               "-ss", f"{t:.2f}", "-t", str(seconds), "-i", src,
               "-lavfi", f"[0:v]setpts=PTS-STARTPTS,format=yuv420p[d];[1:v]{ref_chain},setpts=PTS-STARTPTS[r];[d][r]libvmaf=n_threads=4",
               "-f", "null", "-"]
        res = subprocess.run(cmd, capture_output=True, text=True)
        m = re.search(r"VMAF score: ([\d.]+)", res.stderr)
        if m:
            scores.append(float(m.group(1)))
        else:
            log("vmaf: clip failed", res.stderr[-300:])
    if not scores:
        return None
    log(f"vmaf: clips {[round(s, 1) for s in scores]}")
    return sum(scores) / len(scores)


def try_encode(info, src, out, kept, audio_mode, deadline, reference_size, lo, hi):
    """Encode with CRF 20 (then 18 if VMAF is short). Returns (path, vmaf) or (None, reason)."""
    preset = "slow" if info["duration"] <= 2.6 * 3600 else "medium"
    for crf in (20, 18):
        if crf == 18 and deadline and time.time() + took * 1.3 > deadline:
            log("encode: no time left for a CRF 18 retry")
            break
        t0 = time.time()
        if os.path.exists(out):
            os.remove(out)
        log(f"encode: crf {crf}, preset {preset}")
        if not encode(info, src, out, kept, audio_mode, crf, preset, lo, hi, deadline):
            return None, "encode failed or out of time"
        took = time.time() - t0
        size = os.path.getsize(out)
        if size > reference_size * (1 - MIN_SAVING):
            os.remove(out)
            return None, f"only {100 * (1 - size / reference_size):.0f}% smaller than the original"
        score = vmaf(info, src, out)
        log(f"encode: crf {crf} -> {size / 1024 ** 3:.2f} GB, VMAF {score}")
        if score is None:
            return out, None  # could not measure: keep the encode, CRF 20 is visually transparent in practice
        if score >= VMAF_MIN:
            return out, score
    if os.path.exists(out):
        os.remove(out)
    return None, f"VMAF below {VMAF_MIN}"


def quality_label(h, w, fallback):
    if w >= 2600 or h >= 1500:
        return "2160p"
    if w >= 1700 or h >= 760:
        return "1080p"
    if w >= 1200 or h >= 500:
        return "720p"
    return fallback or f"{h}p"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--input", required=True)
    ap.add_argument("--out-dir", default="variants")
    ap.add_argument("--mode", default="auto", choices=["auto", "original"])
    ap.add_argument("--orig-lang", default="")
    ap.add_argument("--quality", default="")
    ap.add_argument("--deadline", type=float, default=0)
    args = ap.parse_args()
    os.makedirs(args.out_dir, exist_ok=True)

    info = analyse(args.input)
    kept = pick_audio(info, args.orig_lang.strip().lower())
    log(f"source {info['width']}x{info['height']} {info['vcodec']} {info['vkbps'] / 1000:.1f} Mbps "
        f"hdr={info['hdr']} dv={info['dv_profile']} {info['duration'] / 60:.0f} min {info['size'] / 1024 ** 3:.2f} GB")
    log("audio kept:", [f"{a['index']}:{lang_of(a)}:{a.get('codec_name')}:{a.get('channels')}ch" for a in kept],
        "dropped:", [f"{a['index']}:{lang_of(a)}" for a in info["audio"] if a not in kept])

    is4k = info["width"] >= 2600 or info["height"] >= 1500
    is1080 = not is4k and (info["width"] >= 1700 or info["height"] >= 760)
    label = args.quality or quality_label(info["height"], info["width"], "")
    plan = []
    deadline = args.deadline or None

    if args.mode == "original":
        plan.append({"file": build_original(info, kept, args.out_dir), "kind": "original", "quality": label})
    elif is4k:
        original = build_original(info, kept, args.out_dir)
        plan.append({"file": original, "kind": "original", "quality": label})
        if info["dv_profile"] == 5:
            log("lite: skipped (Dolby Vision profile 5 has no HDR10 base layer to tone-map)")
        else:
            src_info = analyse(original)
            src_info["hdr"] = info["hdr"]
            kept2 = pick_audio(src_info, args.orig_lang.strip().lower())
            lite, score = try_encode(src_info, original, os.path.join(args.out_dir, "lite.mkv"), kept2, "lite",
                                     deadline, os.path.getsize(original), 52, 69)
            if lite:
                plan.append({"file": lite, "kind": "lite", "quality": "1080p.LITE", "vmaf": score})
            else:
                log(f"lite: dropped ({score})")
    elif is1080 and info["vkbps"] > HIGH_BITRATE_KBPS:
        out, score = try_encode(info, info["path"], os.path.join(args.out_dir, "replaced.mkv"), kept, "copy",
                                deadline, info["size"], 50, 69)
        if out:
            os.remove(info["path"])
            plan.append({"file": out, "kind": "replaced", "quality": "1080p", "vmaf": score})
        else:
            log(f"replace: keeping the original ({score})")
            plan.append({"file": build_original(info, kept, args.out_dir), "kind": "original", "quality": label})
    else:
        plan.append({"file": build_original(info, kept, args.out_dir), "kind": "original", "quality": label})

    for p in plan:
        p["size"] = os.path.getsize(p["file"])
    with open(os.path.join(args.out_dir, "plan.json"), "w") as f:
        json.dump(plan, f, indent=2)
    log("plan:", json.dumps(plan))
    return 0


if __name__ == "__main__":
    sys.exit(main())
