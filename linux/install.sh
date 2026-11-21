#!/usr/bin/env bash
# Hermes Voice - Linux setup: system packages, the app's venv, desktop autostart and a launcher.
#   bash linux/install.sh            (asks for sudo only for the system packages)
#   bash linux/install.sh --no-apt   (skip system packages)
set -euo pipefail
APP_DIR="$(cd "$(dirname "$0")/.." && pwd)"
cd "$APP_DIR"

if [[ "${1:-}" != "--no-apt" ]]; then
  if command -v apt-get >/dev/null; then
    sudo apt-get install -y python3-venv python3-tk libportaudio2 ffmpeg playerctl pulseaudio-utils \
      xdotool wmctrl xdg-utils gir1.2-ayatanaappindicator3-0.1 python3-gi
  elif command -v dnf >/dev/null; then
    sudo dnf install -y python3-tkinter portaudio ffmpeg playerctl pulseaudio-utils xdotool wmctrl xdg-utils \
      libayatana-appindicator-gtk3 python3-gobject
  elif command -v pacman >/dev/null; then
    sudo pacman -S --needed python tk portaudio ffmpeg playerctl libpulse xdotool wmctrl xdg-utils \
      libayatana-appindicator python-gobject
  else
    echo "Unknown package manager: install tk, portaudio, ffmpeg, playerctl, xdotool, wmctrl yourself." >&2
  fi
fi

# --system-site-packages: the tray icon can use the distro's PyGObject (AppIndicator, needed on GNOME)
python3 -m venv --system-site-packages .venv
.venv/bin/pip install --upgrade pip
.venv/bin/pip install -r requirements-linux.txt

# Hermes_Workspace: notes + the PC helper Hermes calls (same place as on Windows: ~/Documents/Hermes_Workspace)
WS="${HERMES_WORKSPACE:-$HOME/Documents/Hermes_Workspace}"
mkdir -p "$WS"
cp hermes_workspace/pc_helper_linux.py hermes_workspace/list_installed.py "$WS/"

# start with the desktop session + an app-menu launcher
mkdir -p "$HOME/.config/autostart" "$HOME/.local/share/applications"
sed "s#@APP_DIR@#$APP_DIR#g" linux/hermes-voice.desktop > "$HOME/.config/autostart/hermes-voice.desktop"
sed "s#@APP_DIR@#$APP_DIR#g" linux/hermes-voice.desktop > "$HOME/.local/share/applications/hermes-voice.desktop"

echo
echo "Done. Start now:  $APP_DIR/.venv/bin/python $APP_DIR/hermes_voice.py"
echo "Wayland: F8 cannot be grabbed globally - bind this to a key in your desktop's keyboard settings:"
echo "  $APP_DIR/.venv/bin/python $APP_DIR/hermes_voice.py --toggle"
