"""Live: a request into the poisoned conversation must be caught (not spoken) and retried in a fresh one."""
import subprocess
import uuid

import hermes_voice as hv

app = hv.HermesVoice()
spoken = []
app.play = lambda pcm: True                                   # no speaker
hv.cached_speech = lambda s: (spoken.append(s), b"")[1]        # record what would have been said

before = subprocess.run(["powershell", "-NoProfile", "-Command", "@(Get-Process Notepad -EA 0).Count"],
                        capture_output=True, text=True).stdout.strip()
ans = app.run_turn("메모장 열어봐", "voice-afd60a994d0542e0")
print("poisoned session reply:", repr(ans), "| degenerate:", app.degenerate, "| spoken:", spoken)
if app.degenerate:
    app.degenerate = False
    spoken.clear()
    ans = app.run_turn("메모장 열어봐", f"voice-{uuid.uuid4().hex[:16]}")
    print("fresh session reply:", repr(ans), "| spoken:", spoken)
after = subprocess.run(["powershell", "-NoProfile", "-Command", "@(Get-Process Notepad -EA 0).Count"],
                       capture_output=True, text=True).stdout.strip()
print(f"Notepad processes: before {before}, after {after}")
