#!/usr/bin/env python3
"""convert.py - convert a video into a format a given device or platform will play.

    python3 convert.py clip.mov                          # default preset: universal (plays almost anywhere)
    python3 convert.py clip.mov --to iphone              # pick a device / platform preset
    python3 convert.py raw/ --to youtube -o out/         # a whole folder
    python3 convert.py clip.mp4 --to shorts --fit crop   # vertical 9:16, crop instead of black bars
    python3 convert.py clip.mp4 --to whatsapp --max-size 16MB # squeeze under 16 MB
    python3 convert.py big.mov --max-size 3GB             # large files: cap the output at 3 GB
    python3 convert.py clip.mp4 --check                  # just say which presets it already plays on
    python3 convert.py --list                            # show every preset

Needs ffmpeg + ffprobe on PATH. Nothing is overwritten unless you pass --overwrite.

LARGE FILES (3 GB and up). ffmpeg streams the file, so memory use stays flat whatever the size.
Before each job the free disk space is checked against the expected output size; output is written
to a .tmp file and renamed only when complete, so a crash or Ctrl+C never leaves a half-written
video behind; progress shows percent done and time left.

HOW IT DECIDES. Every preset is a container + video codec + profile/level + a size box + an fps cap +
an audio codec. The source is probed first. If the source already fits the preset, the streams are
copied (no re-encode, no quality loss, seconds instead of minutes). Otherwise it re-encodes, never
upscaling, keeping the aspect ratio, and keeping even dimensions so every hardware decoder accepts it.
"""
import argparse, json, os, re, shutil, subprocess, sys, time

VIDEO_EXT = {".mp4", ".mov", ".m4v", ".mkv", ".avi", ".webm", ".flv", ".wmv", ".mpg", ".mpeg",
             ".ts", ".mts", ".m2ts", ".3gp", ".ogv"}

# box = longest side x shortest side; orientation follows the source unless canvas is set.
# canvas = exact output frame (W, H); the picture is padded or cropped into it.
PRESETS = {
    "universal": dict(desc="H.264/AAC MP4 at up to 1080p - plays on nearly every phone, TV, PC and browser",
                      ext="mp4", vcodec="h264", profile="high", level="4.1", box=(1920, 1080), fps=60,
                      crf=21, acodec="aac", abitrate="192k"),
    "youtube":   dict(desc="YouTube upload: high-quality H.264, up to 4K, fast-start MP4",
                      ext="mp4", vcodec="h264", profile="high", level="5.1", box=(3840, 2160), fps=60,
                      crf=18, acodec="aac", abitrate="384k"),
    "shorts":    dict(desc="YouTube Shorts / Instagram Reels / TikTok: vertical 1080x1920",
                      ext="mp4", vcodec="h264", profile="high", level="4.2", canvas=(1080, 1920), fps=60,
                      crf=19, acodec="aac", abitrate="256k"),
    "instagram": dict(desc="Instagram feed post: 1080x1350 (4:5), 30 fps",
                      ext="mp4", vcodec="h264", profile="high", level="4.1", canvas=(1080, 1350), fps=30,
                      crf=20, acodec="aac", abitrate="192k"),
    "iphone":    dict(desc="iPhone / iPad / Mac: HEVC (H.265) MP4 tagged hvc1, half the size of H.264",
                      ext="mp4", vcodec="hevc", box=(3840, 2160), fps=60, crf=23,
                      acodec="aac", abitrate="192k"),
    "android":   dict(desc="Android phones: H.264 MP4 up to 1080p, safe for older devices",
                      ext="mp4", vcodec="h264", profile="high", level="4.1", box=(1920, 1080), fps=60,
                      crf=22, acodec="aac", abitrate="160k"),
    "whatsapp":  dict(desc="WhatsApp / Telegram share: 720p H.264 baseline-safe, small file",
                      ext="mp4", vcodec="h264", profile="main", level="3.1", box=(1280, 720), fps=30,
                      crf=27, acodec="aac", abitrate="128k"),
    "tv":        dict(desc="Smart TV / USB stick / Chromecast / Fire TV: 1080p H.264 MP4",
                      ext="mp4", vcodec="h264", profile="high", level="4.1", box=(1920, 1080), fps=30,
                      crf=20, acodec="aac", abitrate="192k", portrait_ok=False),
    "web":       dict(desc="Web page <video>: VP9 + Opus WebM, small and royalty-free",
                      ext="webm", vcodec="vp9", box=(1920, 1080), fps=60, crf=32,
                      acodec="opus", abitrate="128k"),
    "old-phone": dict(desc="Very old / basic phones and feature phones: 480p H.264 baseline",
                      ext="mp4", vcodec="h264", profile="baseline", level="3.0", box=(854, 480), fps=30,
                      crf=26, acodec="aac", abitrate="96k"),
    "mp3":       dict(desc="Audio only: MP3 320k (podcasts, music players, voice-over reuse)",
                      ext="mp3", vcodec=None, acodec="mp3", abitrate="320k"),
    "m4a":       dict(desc="Audio only: AAC in M4A (iPhone / Apple Music friendly)",
                      ext="m4a", vcodec=None, acodec="aac", abitrate="256k"),
}

ENC_V = {"h264": "libx264", "hevc": "libx265", "vp9": "libvpx-vp9"}
ENC_A = {"aac": "aac", "opus": "libopus", "mp3": "libmp3lame"}
# ffprobe profile names for h264
H264_PROFILE_RANK = {"constrained baseline": 0, "baseline": 0, "main": 1, "high": 2}


def die(msg):
    print(f"error: {msg}", file=sys.stderr)
    sys.exit(1)


def probe(path):
    out = subprocess.run(["ffprobe", "-v", "error", "-print_format", "json", "-show_format",
                          "-show_streams", path], capture_output=True, text=True)
    if out.returncode != 0:
        raise RuntimeError(out.stderr.strip() or "ffprobe failed")
    d = json.loads(out.stdout)
    v = next((s for s in d["streams"] if s.get("codec_type") == "video"
              and not s.get("disposition", {}).get("attached_pic")), None)
    a = next((s for s in d["streams"] if s.get("codec_type") == "audio"), None)
    info = dict(duration=float(d["format"].get("duration") or 0),
                container=d["format"].get("format_name", ""), size=int(d["format"].get("size") or 0),
                video=None, audio=None)
    if v:
        w, h = int(v.get("width") or 0), int(v.get("height") or 0)
        rot = rotation(v)
        if rot in (90, 270):
            w, h = h, w
        num, _, den = (v.get("avg_frame_rate") or "0/1").partition("/")
        fps = float(num) / float(den) if den and float(den) else 0.0
        info["video"] = dict(codec=v.get("codec_name"), profile=(v.get("profile") or "").lower(),
                             level=v.get("level"), w=w, h=h, fps=fps, pix=v.get("pix_fmt"),
                             rotated=rot != 0, tag=v.get("codec_tag_string"))
    if a:
        info["audio"] = dict(codec=a.get("codec_name"), channels=a.get("channels"))
    return info


def rotation(stream):
    for sd in stream.get("side_data_list", []) or []:
        if "rotation" in sd:
            return int(abs(int(sd["rotation"]))) % 360
    r = (stream.get("tags") or {}).get("rotate")
    return int(r) % 360 if r else 0


def target_size(p, w, h):
    """Output (W, H) for a source of w x h, or None to leave it alone."""
    if "canvas" in p:
        return p["canvas"]
    big, small = p["box"]
    portrait = h > w and p.get("portrait_ok", True)
    bw, bh = (small, big) if portrait else (big, small)
    scale = min(1.0, bw / w, bh / h)
    return (int(w * scale) // 2 * 2, int(h * scale) // 2 * 2)


def why_not_compatible(p, info):
    """Reasons the source cannot be stream-copied into this preset. Empty list = copy is safe."""
    reasons, v, a = [], info["video"], info["audio"]
    if p["vcodec"] is None:
        if not a:
            return ["no audio stream"]
        if a["codec"] != p["acodec"]:
            reasons.append(f"audio is {a['codec']}, needs {p['acodec']}")
        return reasons
    if not v:
        return ["no video stream"]
    if v["codec"] != p["vcodec"]:
        reasons.append(f"video is {v['codec']}, needs {p['vcodec']}")
    if v["pix"] not in ("yuv420p", "yuvj420p"):
        reasons.append(f"pixel format {v['pix']} (10-bit/444 will not play on many devices)")
    if p["vcodec"] == "h264" and v["codec"] == "h264":
        if H264_PROFILE_RANK.get(v["profile"], 9) > H264_PROFILE_RANK[p["profile"]]:
            reasons.append(f"H.264 profile {v['profile']} > {p['profile']}")
        if v["level"] and v["level"] > int(float(p["level"]) * 10):
            reasons.append(f"H.264 level {v['level'] / 10} > {p['level']}")
    tw, th = target_size(p, v["w"], v["h"])
    if (tw, th) != (v["w"] // 2 * 2, v["h"] // 2 * 2) or v["w"] % 2 or v["h"] % 2:
        reasons.append(f"size {v['w']}x{v['h']} -> {tw}x{th}")
    if p.get("fps") and v["fps"] > p["fps"] + 0.5:
        reasons.append(f"{v['fps']:.0f} fps > {p['fps']} fps cap")
    if v["rotated"]:
        reasons.append("rotation flag (some TVs/players ignore it and show it sideways)")
    if a and a["codec"] != p["acodec"]:
        reasons.append(f"audio is {a['codec']}, needs {p['acodec']}")
    return reasons


def video_filter(p, info, fit):
    v = info["video"]
    tw, th = target_size(p, v["w"], v["h"])
    chain = []
    if "canvas" in p:
        if fit == "crop":
            chain += [f"scale={tw}:{th}:force_original_aspect_ratio=increase", f"crop={tw}:{th}"]
        elif fit == "blur":
            # blurred copy of the frame fills the bars - the usual look for horizontal clips in Shorts
            return (f"[0:v]split=2[bg][fg];"
                    f"[bg]scale={tw}:{th}:force_original_aspect_ratio=increase,crop={tw}:{th},boxblur=20:2[bgb];"
                    f"[fg]scale={tw}:{th}:force_original_aspect_ratio=decrease,scale=trunc(iw/2)*2:trunc(ih/2)*2[fgs];"
                    f"[bgb][fgs]overlay=(W-w)/2:(H-h)/2,setsar=1,format=yuv420p[vout]"), True
        else:
            chain += [f"scale={tw}:{th}:force_original_aspect_ratio=decrease",
                      f"pad={tw}:{th}:(ow-iw)/2:(oh-ih)/2:color=black"]
    else:
        chain.append(f"scale={tw}:{th}")
    chain += ["setsar=1", "format=yuv420p"]
    return ",".join(chain), False


def video_bitrate_for(max_mb, duration, abitrate):
    """kbit/s for video so the whole file lands under max_mb (4% container overhead)."""
    total_kbit = max_mb * 8 * 1024 * 0.96
    a_k = int(abitrate.rstrip("k"))
    v_k = int(total_kbit / max(duration, 0.1) - a_k)
    return v_k


MUXER = {"mp4": "mp4", "m4a": "ipod", "webm": "webm", "mp3": "mp3"}


def parse_size(text):
    """'3GB', '3g', '500MB', '1.5 GB', '700' (MB) -> megabytes."""
    m = re.fullmatch(r"\s*([\d.]+)\s*(gb|g|gib|mb|m|mib)?\s*", text, re.I)
    if not m:
        raise argparse.ArgumentTypeError(f"cannot read size '{text}' - use e.g. 3GB or 500MB")
    n, unit = float(m.group(1)), (m.group(2) or "mb").lower()
    return n * 1024 if unit.startswith("g") else n


def mb_label(mb):
    return f"{mb / 1024:g} GB" if mb >= 1024 else f"{mb:g} MB"


def clip_duration(info, args):
    dur = info["duration"]
    if args.trim:
        s, _, e = args.trim.partition("-")
        dur = min(tsec(e), dur) if e else dur
        dur -= tsec(s)
    return max(dur, 0.1)


def expected_bytes(info, args, copy):
    """Rough output size, used only for the free-space check."""
    share = clip_duration(info, args) / max(info["duration"], 0.1)
    if args.max_size:
        return args.max_size * 1024 * 1024
    # re-encoding to a device preset is almost always smaller than the source; budget the source size
    return info["size"] * min(share, 1.0) * (1.0 if copy else 1.1)


def build_cmd(src, dst, p, info, args):
    cmd = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-nostats", "-progress", "pipe:1",
           "-y" if args.overwrite else "-n", "-i", src]
    reasons = why_not_compatible(p, info)
    copy = not reasons and not args.force and not args.max_size and not args.trim
    if args.trim:
        start, _, end = args.trim.partition("-")
        cmd[-2:-2] = ["-ss", start] + (["-to", end] if end else [])

    if p["vcodec"] is None:                       # audio-only preset
        cmd += ["-vn", "-map", "0:a:0"]
        cmd += ["-c:a", "copy"] if copy else ["-c:a", ENC_A[p["acodec"]], "-b:a", p["abitrate"]]
        return cmd + [dst], copy, reasons

    cmd += ["-map_metadata", "0", "-map_chapters", "0"]
    if copy:
        cmd += ["-map", "0:v:0", "-map", "0:a:0?", "-c", "copy"]
        if p["vcodec"] == "hevc":
            cmd += ["-tag:v", "hvc1"]
    else:
        vf, complex_ = video_filter(p, info, args.fit)
        if complex_:
            cmd += ["-filter_complex", vf, "-map", "[vout]"]
        else:
            cmd += ["-map", "0:v:0", "-vf", vf]
        cmd += ["-map", "0:a:0?"]
        if p.get("fps") and info["video"]["fps"] > p["fps"] + 0.5:
            cmd += ["-r", str(p["fps"])]
        enc = ENC_V[p["vcodec"]]
        cmd += ["-c:v", enc]
        crf = str(args.crf if args.crf is not None else p["crf"])
        if args.max_size:
            dur = clip_duration(info, args)
            vk = video_bitrate_for(args.max_size, dur, p["abitrate"])
            if vk < 150:
                raise RuntimeError(f"{mb_label(args.max_size)} is too small for {dur:.0f}s of video "
                                   f"(would be {vk} kbit/s) - trim it or raise --max-size")
            rate = ["-b:v", f"{vk}k", "-maxrate", f"{int(vk * 1.2)}k", "-bufsize", f"{vk * 2}k"]
        else:
            rate = ["-crf", crf] + (["-b:v", "0"] if enc == "libvpx-vp9" else [])
        cmd += rate
        if enc == "libx264":
            cmd += ["-preset", args.speed, "-profile:v", p["profile"], "-level:v", p["level"]]
        elif enc == "libx265":
            cmd += ["-preset", args.speed, "-tag:v", "hvc1", "-x265-params", "log-level=error"]
        else:
            cmd += ["-deadline", "good", "-cpu-used", "2" if args.speed in ("slow", "slower") else "4",
                    "-row-mt", "1"]
        cmd += ["-c:a", ENC_A[p["acodec"]], "-b:a", p["abitrate"], "-ac", "2"]
        if p["acodec"] == "aac":
            cmd += ["-ar", "48000"]
    if p["ext"] in ("mp4", "m4a"):
        cmd += ["-movflags", "+faststart"]       # starts playing before it fully downloads
    # long/large files: sparse audio next to heavy video can overflow the default muxing queue
    cmd += ["-max_muxing_queue_size", "9999", "-f", MUXER[p["ext"]]]
    return cmd + [dst], copy, reasons


def run_with_progress(cmd, total, label):
    """Run ffmpeg, draw one progress line with % and time left. Returns (exit code, stderr text)."""
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    started, last_draw, tty = time.time(), 0.0, sys.stdout.isatty()
    for line in proc.stdout:
        key, _, val = line.strip().partition("=")
        if key != "out_time_us" or not val.isdigit():
            continue
        done = int(val) / 1e6
        now = time.time()
        if now - last_draw < (0.5 if tty else 30):
            continue
        last_draw = now
        pct = min(done / total, 1.0)
        elapsed = now - started
        left = elapsed / pct - elapsed if pct > 0.01 else None
        msg = (f"    {label} {pct * 100:5.1f}%  {clock(done)} / {clock(total)}"
               f"  {'~' + clock(left) + ' left' if left is not None else ''}")
        print(("\r" + msg.ljust(70)) if tty else msg, end="" if tty else "\n", flush=True)
    err = proc.stderr.read()
    code = proc.wait()
    if tty:
        print("\r" + " " * 72 + "\r", end="", flush=True)
    return code, err


def clock(sec):
    sec = int(sec or 0)
    return f"{sec // 3600}:{sec % 3600 // 60:02d}:{sec % 60:02d}"


def tsec(t):
    parts = [float(x) for x in t.split(":")]
    s = 0.0
    for x in parts:
        s = s * 60 + x
    return s


def human(n):
    for u in ("B", "KB", "MB", "GB"):
        if n < 1024:
            return f"{n:.1f} {u}"
        n /= 1024
    return f"{n:.1f} TB"


def describe(info):
    v, a = info["video"], info["audio"]
    parts = []
    if v:
        parts.append(f"{v['codec']} {v['profile'] or ''} {v['w']}x{v['h']} {v['fps']:.2f}fps {v['pix']}".replace("  ", " "))
    if a:
        parts.append(f"{a['codec']} {a['channels']}ch")
    parts.append(f"{info['duration']:.1f}s, {human(info['size'])}")
    return " | ".join(parts)


def gather(inputs):
    files = []
    for i in inputs:
        if os.path.isdir(i):
            for root, _, names in os.walk(i):
                files += [os.path.join(root, n) for n in sorted(names)
                          if os.path.splitext(n)[1].lower() in VIDEO_EXT]
        elif os.path.isfile(i):
            files.append(i)
        else:
            die(f"not found: {i}")
    return files


def main():
    ap = argparse.ArgumentParser(description="Convert videos into a format your device or platform plays.")
    ap.add_argument("inputs", nargs="*", help="video files or folders")
    ap.add_argument("--to", default="universal", help="preset (see --list); comma-separate for several")
    ap.add_argument("-o", "--out", help="output folder (default: next to each input)")
    ap.add_argument("--fit", choices=["pad", "crop", "blur"], default="pad",
                    help="for fixed-frame presets (shorts, instagram): black bars, crop, or blurred fill")
    ap.add_argument("--max-size", type=parse_size, metavar="SIZE",
                    help="cap the output size, e.g. 16MB, 700MB, 3GB (plain number = MB)")
    ap.add_argument("--ignore-space", action="store_true", help="skip the free-disk-space check")
    ap.add_argument("--trim", metavar="START-END", help="keep only this part, e.g. 0:05-1:30 or 12-")
    ap.add_argument("--crf", type=int, help="override quality (lower = better/bigger)")
    ap.add_argument("--speed", default="medium",
                    choices=["ultrafast", "veryfast", "fast", "medium", "slow", "slower"],
                    help="encoder speed; slower = smaller file at the same quality")
    ap.add_argument("--force", action="store_true", help="re-encode even if a copy would do")
    ap.add_argument("--overwrite", action="store_true", help="replace existing output files")
    ap.add_argument("--check", action="store_true", help="only report which presets each file already fits")
    ap.add_argument("--dry-run", action="store_true", help="print the ffmpeg commands, do not run them")
    ap.add_argument("--list", action="store_true", help="list presets and exit")
    args = ap.parse_args()

    if args.list:
        w = max(map(len, PRESETS))
        for k, p in PRESETS.items():
            print(f"  {k:<{w}}  {p['desc']}")
        return
    if not args.inputs:
        ap.error("give at least one video file or folder (or --list)")
    for tool in ("ffmpeg", "ffprobe"):
        if not shutil.which(tool):
            die(f"{tool} not found - install ffmpeg (apt install ffmpeg / brew install ffmpeg / winget install ffmpeg)")
    presets = [x.strip().lower() for x in args.to.split(",") if x.strip()]
    for k in presets:
        if k not in PRESETS:
            die(f"unknown preset '{k}'. Choose from: {', '.join(PRESETS)}")

    files = gather(args.inputs)
    if not files:
        die("no video files found")
    if args.out:
        os.makedirs(args.out, exist_ok=True)

    failed = 0
    for src in files:
        try:
            info = probe(src)
        except Exception as e:
            print(f"\n✗ {src}: cannot read ({e})")
            failed += 1
            continue
        print(f"\n▶ {src}\n  source: {describe(info)}")

        if args.check:
            for k, p in PRESETS.items():
                r = why_not_compatible(p, info)
                mark = "✓ plays as-is (remux at most)" if not r else "✗ " + "; ".join(r)
                print(f"  {k:<10} {mark}")
            continue

        for k in presets:
            p = PRESETS[k]
            base = os.path.splitext(os.path.basename(src))[0]
            folder = args.out or os.path.dirname(os.path.abspath(src))
            dst = os.path.join(folder, f"{base}.{k}.{p['ext']}")
            if os.path.abspath(dst) == os.path.abspath(src):
                dst = os.path.join(folder, f"{base}.{k}.converted.{p['ext']}")
            if os.path.exists(dst) and not args.overwrite and not args.dry_run:
                print(f"  [{k}] skip - {dst} exists (use --overwrite)")
                continue
            try:
                cmd, copy, reasons = build_cmd(src, dst, p, info, args)
            except RuntimeError as e:
                print(f"  [{k}] ✗ {e}")
                failed += 1
                continue
            how = "copy streams (already compatible)" if copy else "re-encode" + (
                f" - {'; '.join(reasons)}" if reasons else "")
            print(f"  [{k}] {how}")
            if args.dry_run:
                print("    " + " ".join(f"'{c}'" if (" " in c or ";" in c or "(" in c) else c for c in cmd))
                continue
            need = expected_bytes(info, args, copy) + 100 * 1024 * 1024
            free = shutil.disk_usage(folder).free
            if free < need and not args.ignore_space:
                print(f"  [{k}] ✗ not enough disk space in {folder}: {human(free)} free, "
                      f"about {human(need)} needed - free some space, use -o on another drive, "
                      f"or --ignore-space")
                failed += 1
                continue
            tmp = dst + ".tmp"
            cmd[-1] = tmp
            if os.path.exists(tmp):
                os.remove(tmp)                    # leftover from a killed run
            try:
                code, err = run_with_progress(cmd, clip_duration(info, args), f"[{k}]")
            except KeyboardInterrupt:
                if os.path.exists(tmp):
                    os.remove(tmp)
                print(f"\n  [{k}] stopped - partial file removed")
                sys.exit(130)
            if code != 0 or not os.path.exists(tmp):
                if os.path.exists(tmp):
                    os.remove(tmp)
                print(f"  [{k}] ✗ ffmpeg failed (exit {code})" + (f"\n    {err.strip()[-600:]}" if err.strip() else ""))
                failed += 1
                continue
            os.replace(tmp, dst)
            out = probe(dst)
            print(f"  [{k}] ✓ {dst}\n         {describe(out)}")
            if args.max_size and out["size"] > args.max_size * 1024 * 1024:
                print(f"  [{k}] ! {human(out['size'])} is over {mb_label(args.max_size)} - rerun with a lower --max-size")
            if out["size"] >= 4 * 1024 ** 3:
                print(f"  [{k}] ! over 4 GB: a USB stick formatted FAT32 cannot hold it - use exFAT/NTFS "
                      f"or add --max-size 3.9GB")
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
