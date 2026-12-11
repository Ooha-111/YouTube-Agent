---
name: yt-convert
description: >-
  Convert a video into a format a device or platform will actually play -
  iPhone, Android, smart TV, WhatsApp, YouTube upload, Shorts/Reels vertical,
  web, or audio-only. Use for "convert this video", "it won't play on my TV",
  "make it work on my phone", "change the format", "make it vertical",
  "make it smaller for WhatsApp", "extract the audio", or a file that has the
  wrong codec, size or orientation.
---

# yt-convert

One command, one preset per device. Wraps ffmpeg; needs `ffmpeg` and `ffprobe` on PATH.

```bash
python3 convert.py --list                              # every preset
python3 convert.py clip.mov --check                    # which devices it already plays on, and why not
python3 convert.py clip.mov                            # universal H.264/AAC MP4 - plays nearly anywhere
python3 convert.py clip.mov --to iphone
python3 convert.py clip.mov --to tv,whatsapp,mp3       # several at once
python3 convert.py raw/ --to youtube -o converted/     # a whole folder
python3 convert.py clip.mp4 --to shorts --fit blur     # vertical 9:16 with a blurred fill, not black bars
python3 convert.py clip.mp4 --to whatsapp --max-size 16MB
python3 convert.py big.mov --to youtube --max-size 3GB  # cap the output size (MB or GB)
python3 convert.py clip.mp4 --to shorts --trim 0:42-1:35
python3 convert.py clip.mp4 --to web --dry-run         # print the ffmpeg command only
```

Outputs are written as `name.<preset>.<ext>` next to the source (or in `-o`). Existing files are
skipped unless `--overwrite`.

## Presets

| preset | for | output |
|---|---|---|
| `universal` | anything - the safe default | H.264 High 4.1, AAC, MP4, ≤1080p |
| `youtube` | uploading to YouTube | H.264 High 5.1, CRF 18, AAC 384k, ≤4K |
| `shorts` | Shorts / Reels / TikTok | exactly 1080x1920, `--fit pad\|crop\|blur` |
| `instagram` | Instagram feed | exactly 1080x1350 (4:5), 30 fps |
| `iphone` | iPhone / iPad / Mac | HEVC tagged `hvc1` (so Apple players open it), AAC |
| `android` | Android phones | H.264 High 4.1, ≤1080p |
| `whatsapp` | WhatsApp / Telegram | H.264 Main 3.1, 720p, 30 fps, small |
| `tv` | smart TV, USB stick, Chromecast, Fire TV | H.264 High 4.1, 1080p, 30 fps, landscape box |
| `web` | `<video>` on a website | VP9 + Opus WebM |
| `old-phone` | very old / basic phones | H.264 Baseline 3.0, 480p |
| `mp3` / `m4a` | audio only | MP3 320k / AAC 256k |

## How it decides

The source is probed first. If it already fits the preset (codec, profile, level, 8-bit 4:2:0,
size, fps, no rotation flag, audio codec), the streams are **copied** - no quality loss, done in
seconds. Otherwise it re-encodes and prints the reasons, e.g. `pixel format yuv420p10le` - which is
the usual answer to "my phone's 4K HDR clip won't play on the TV".

It never upscales, keeps the aspect ratio, keeps dimensions even, follows portrait/landscape of the
source (except `tv`, which fits portrait clips into a landscape frame), bakes in phone rotation, caps
frame rate, and writes MP4s with `+faststart` so they play before they finish downloading.

`--max-size` (e.g. `16MB`, `700MB`, `3GB`; a plain number means MB) switches from quality mode to a bitrate computed from the duration. If the size is
impossible for the length (under ~150 kbit/s of video), it refuses and says so instead of producing
mush - trim it first.

## Large files (3 GB and up)

Single videos of 3 GB and more are supported and were tested with a 3.2 GB, 4-minute 1080p file.
- ffmpeg reads the file as a stream, so memory stays flat (about 600 MB peak for a 1080p H.264
  encode, the same for a 30 MB clip as for a 3 GB one).
- Free disk space is checked before each job; if the output will not fit it stops and says how much
  is needed. Use `-o` to write to another drive, or `--ignore-space` to skip the check.
- Output goes to `name.preset.ext.tmp` and is renamed only when complete. Ctrl+C or a crash never
  leaves a broken half-file that looks finished.
- Progress prints percent done and time left. Expect re-encoding to take roughly as long as the video
  plays, or longer, for 1080p on a laptop; `--speed veryfast` is about 2-3x faster for a slightly bigger
  file. When the file already fits the device, it is copied instead, which takes seconds to a few minutes.
- Outputs of 4 GB or more get a warning: a FAT32 USB stick (common for TVs) cannot hold them. Add
  `--max-size 3.9GB` or format the stick exFAT.

## What it will not do

It does not edit - no cuts beyond `--trim`, no captions, no colour. HDR sources are converted to 8-bit
without tone-mapping, so very bright HDR footage can look flatter than on the phone that shot it.
Check one output on the real device before converting a whole folder.
