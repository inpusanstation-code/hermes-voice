#!/usr/bin/env bash
# Dual boot: use the Windows install's learned voice data in place (one copy, both systems learn into it).
#   speaker_profile.json  enrolled voice + learned TV/background + the app's own voice (TV filtering)
#   learned/              self_improve.py's ASR fixes and test set
#   ~/.cache/speaker-id   the WeSpeaker model the speaker check needs (without it TV speech is never filtered)
# Both files are rewritten in place (no rename over the link), so the links stay. Re-run safely.
set -euo pipefail
APP="$(cd "$(dirname "$0")/.." && pwd)"
WIN_APP="${WIN_APP:-/mnt/windows/Users/incho/Documents/Default Project/hermes-voice}"
WIN_CACHE="${WIN_CACHE:-/mnt/windows/Users/incho/.cache/speaker-id}"
link() {  # link <target> <link path>
  [ -e "$1" ] || { echo "skip (missing on Windows): $1"; return; }
  if [ -e "$2" ] && [ ! -L "$2" ]; then mv "$2" "$2.linux-bak-$(date +%Y%m%d%H%M)"; fi
  ln -sfn "$1" "$2"; echo "linked $2 -> $1"
}
link "$WIN_APP/speaker_profile.json" "$APP/speaker_profile.json"
link "$WIN_APP/learned" "$APP/learned"
mkdir -p ~/.cache
link "$WIN_CACHE" ~/.cache/speaker-id
