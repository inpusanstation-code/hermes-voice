"""SpeakerID.check() (the live decision, windows included) on labelled recent recordings; profile untouched."""
import sys
import time
import wave
from pathlib import Path

import numpy as np

import hermes_voice as hv

sys.stdout.reconfigure(encoding="utf-8")
hv.SpeakerID.save = lambda self: None
sp = hv.SpeakerID()
bg0 = list(sp.bg)
USER = {"231522", "231559", "231646", "231916", "231935", "231951", "232044", "232101", "232117", "232359",
        "232421", "232543", "233201", "233303", "233316", "233340", "233356", "233427"}
OTHER = {"232017", "232142", "232214", "232238", "232255", "232324", "232435", "233234", "233248", "233307",
         "233330"}
errors = n = 0
for f in sorted(Path("logs/utterances").glob("*.wav"), key=lambda p: p.stat().st_mtime):
    tag = f.name[:6]
    if tag not in USER | OTHER:
        continue
    with wave.open(str(f)) as w:
        a = np.frombuffer(w.readframes(w.getnframes()), np.int16)
    sp.bg = list(bg0)                                   # judge each against the same profile
    t = time.time()
    ok, su, sb = sp.check(a)
    want = tag in USER
    n += 1
    errors += ok != want
    print(f"{'  ' if ok == want else 'XX'} {'you  ' if want else 'other'} -> {'accept' if ok else 'reject'} "
          f"{su:.2f}/{sb:.2f} {time.time() - t:4.1f}s {len(a) / 16000:4.1f}s  {f.name[7:50]}")
print(f"errors {errors}/{n}")
