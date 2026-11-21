#!/usr/bin/env bash
# Strata (the 35B teacher / local model) on Linux, using the model the Windows install already downloaded:
#   C:\Users\incho\AppData\Local\Strata\Strata-data\models\qwen36-UD-Q4_K_XL\Qwen3.6-35B-A3B-UD-Q4_K_XL.gguf (22.8 GB)
# Downloads only Strata Control + the CUDA 13 engine for Linux from the official release feed (~675 MB), checks
# their SHA-256 against the feed, and installs:
#   ~/Applications/strata/control                                   Strata Control (own Python)
#   ~/.local/share/strata/components/engine/<ver>-linux-x86_64-cuda-cuda13   the engine (Strata finds it there)
#   ~/Applications/strata/strata-qwen36-linux.json                 run config -> the Windows model + tokenizer
#   ~/.config/systemd/user/strata.service                          started/stopped by linux/strata_ctl.sh
# Context 49152 (not Windows' 53248): the voice app's speech model keeps 1.2 GB of the GPU. Safe to run again.
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
W=${WIN_HOME_ON_LINUX:-/mnt/windows/Users/incho}/AppData/Local/Strata/Strata-data
MODEL="$W/models/qwen36-UD-Q4_K_XL/Qwen3.6-35B-A3B-UD-Q4_K_XL.gguf"
[ -f "$MODEL" ] || { echo "model not found: $MODEL (is the Windows partition mounted?)"; exit 1; }
D=~/Applications/strata
COMP=~/.local/share/strata/components/engine
FEED=https://github.com/Niko1221/Strata/releases/latest/download
TMP=$(mktemp -d); trap 'rm -rf "$TMP"' EXIT
curl -sSfL "$FEED/strata-feed.json" -o "$TMP/feed.json"
# "<section> <url> <sha256> <version>" for Linux Control and the CUDA 13 engine
mapfile -t PKGS < <(python3 - "$TMP/feed.json" <<'PY'
import json, sys
d = json.load(open(sys.argv[1]))
for sec, ok in (("control", lambda p: True), ("engine", lambda p: p.get("variant") == "cuda13")):
    p = next(p for p in d[sec]["packages"] if p.get("platform") == "linux-x86_64" and ok(p))
    print(sec, p["url"], p["sha256"], p.get("version") or d[sec].get("version"))
PY
)
for line in "${PKGS[@]}"; do
  read -r sec url sha ver <<<"$line"
  if [ "$sec" = control ] && [ "$(cat "$D/control/VERSION" 2>/dev/null)" = "$ver" ]; then echo "control $ver installed"; continue; fi
  if [ "$sec" = engine ] && [ -x "$COMP/$ver-linux-x86_64-cuda-cuda13/strata" ]; then echo "engine $ver installed"; continue; fi
  echo "downloading $url"
  curl -sSfL "$FEED/$url" -o "$TMP/$url"
  echo "$sha  $TMP/$url" | sha256sum -c --quiet
  if tar tzf "$TMP/$url" | grep -qE '^/|(^|/)\.\./'; then echo "unsafe paths in $url"; exit 1; fi
  if [ "$sec" = control ]; then
    rm -rf "$D/control"; mkdir -p "$D/control"; tar xzf "$TMP/$url" -C "$D/control"
  else
    mkdir -p "$COMP/$ver-linux-x86_64-cuda-cuda13"; tar xzf "$TMP/$url" -C "$COMP/$ver-linux-x86_64-cuda-cuda13"
  fi
done
cat > "$D/strata-qwen36-linux.json" <<EOF
{
 "exe": "component:strata-engine",
 "args": ["--native", "$MODEL", "--max-context", "49152", "--prefill", "auto", "--mtp", "2"],
 "cwd": "$D/control",
 "tokenizer": "$W/packs/qwen36-ud-q4_k_xl/tokenizer",
 "model_name": "qwen3.6-35b-a3b-ud-q4_k_xl",
 "arch": "qwen35moe",
 "log": "$D/strata-qwen36-linux.log",
 "lib_dirs": [],
 "port": 8080,
 "gpu": 0,
 "gpus_asked": true
}
EOF
mkdir -p ~/.config/systemd/user
cp "$HERE/systemd/strata.service" ~/.config/systemd/user/
systemctl --user daemon-reload
echo "done. on/off: bash $HERE/strata_ctl.sh on|off|status"
