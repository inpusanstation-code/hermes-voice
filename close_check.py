"""Live: open YouTube, then '유튜브 닫아줘' through run_turn must close that tab. Nothing is played."""
import subprocess
import sys
import time
import uuid

import hermes_voice as hv

sys.stdout.reconfigure(encoding="utf-8")
PY = r"C:\Users\incho\AppData\Local\hermes\tools\python-3.14.7+20260901-win32-x64\python.exe"
LISTER = r"C:\Users\incho\Documents\Hermes_Workspace\list_installed.py"


def youtube_windows() -> int:
    out = subprocess.run(["powershell", "-NoProfile", "-Command",
                          "@(Get-Process firefox,chrome,msedge -EA 0 | ? { $_.MainWindowTitle -match 'YouTube' }).Count"],
                         capture_output=True, text=True).stdout.strip()
    return int(out or 0)


subprocess.run([PY, LISTER, "open", "유튜브"], capture_output=True)
for _ in range(15):
    time.sleep(1)
    if youtube_windows():
        break
print("YouTube windows after open:", youtube_windows())

app = hv.HermesVoice()
app.play = lambda pcm: True
spoken = []
hv.cached_speech = lambda s: (spoken.append(s), b"")[1]
ans = app.run_turn("유튜브 닫아줘", f"voice-{uuid.uuid4().hex[:16]}")
time.sleep(2)
fillers = set(hv.CONFIG["fillers_first"] + hv.CONFIG["fillers_more"] + hv.CONFIG["fillers_long"])
print("reply:", repr(ans), "| promised_only:", app.promised_only)
print("spoken:", [s for s in spoken if s not in fillers])
print("YouTube windows after '유튜브 닫아줘':", youtube_windows())
