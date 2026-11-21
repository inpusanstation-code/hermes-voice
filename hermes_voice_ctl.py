"""Fast remote control for a running Hermes Voice (Linux): bind this to a key. Standard library only, so a key
press costs ~50 ms instead of the ~0.5 s it takes `hermes_voice.py --toggle` to import the whole app.

  python3 hermes_voice_ctl.py toggle     start / stop talking (= F8)
  python3 hermes_voice_ctl.py quit       quit the app
"""
import sys

import platform_compat as pc

word = sys.argv[1] if len(sys.argv) > 1 else "toggle"
if not pc.send_command(word):
    print("Hermes Voice is not running.", file=sys.stderr)
    sys.exit(1)
