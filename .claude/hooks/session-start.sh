#!/bin/bash
# Copy the channel's voice profile to where the yt-* skills read it.
# The repo copy (youtube/voice.md) is the source of truth; cloud sessions start
# with an empty home folder, so it is copied in at every session start.
set -euo pipefail

# Cloud sessions only: on your own computer, ~/.claude/youtube/voice.md is yours to manage.
if [ "${CLAUDE_CODE_REMOTE:-}" != "true" ]; then
  exit 0
fi

src="${CLAUDE_PROJECT_DIR:-.}/youtube/voice.md"
dest="$HOME/.claude/youtube/voice.md"

if [ -f "$src" ]; then
  mkdir -p "$(dirname "$dest")"
  cp "$src" "$dest"
fi
