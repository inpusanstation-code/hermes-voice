"""Rejected right-after-playback phrases: transcript + whole / start-trimmed / best 2-s window similarity."""
import sys
import wave
from pathlib import Path

import numpy as np

import hermes_voice as hv

sys.stdout.reconfigure(encoding="utf-8")
sp = hv.SpeakerID()
print(f"profile {len(sp.user)} user / {len(sp.bg)} bg")
SR = 16000
for f in sorted(Path("logs/utterances").glob("*.wav"), key=lambda p: p.stat().st_mtime):
    if f.name[:4] < "2331":
        continue
    with wave.open(str(f)) as w:
        a = np.frombuffer(w.readframes(w.getnframes()), np.int16)

    def score(x):
        e = sp.embed(x)
        return (sp._sim(e, sp.user), sp._sim(e, sp.bg)) if e is not None else (0, 0)
    whole = score(a)
    trimmed = score(a[int(1.0 * SR):])
    wins = [score(a[i:i + 2 * SR]) for i in range(0, max(1, len(a) - 2 * SR + 1), SR)]
    best = max(wins, key=lambda s: s[0] - s[1])
    text = hv.transcribe(a) if "other-voice" in f.name else ""
    print(f"{f.name[:44]:44} {len(a) / SR:4.1f}s whole {whole[0]:.2f}/{whole[1]:.2f}  "
          f"trim1s {trimmed[0]:.2f}/{trimmed[1]:.2f}  best2s {best[0]:.2f}/{best[1]:.2f}  {text}")
