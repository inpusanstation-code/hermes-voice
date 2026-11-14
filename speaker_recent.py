"""Score every recent recording against the saved speaker profile (accepted and rejected alike)."""
import sys
import wave
from pathlib import Path

import numpy as np

import hermes_voice as hv

sys.stdout.reconfigure(encoding="utf-8")
sp = hv.SpeakerID()
print(f"profile: {len(sp.user)} user, {len(sp.bg)} background | min_sim {hv.CONFIG['speaker_min_sim']}")
files = sorted(Path("logs/utterances").glob("*.wav"), key=lambda p: p.stat().st_mtime)
for f in files:
    if f.name[:4] < sys.argv[1] if len(sys.argv) > 1 else False:
        continue
    with wave.open(str(f)) as w:
        a = np.frombuffer(w.readframes(w.getnframes()), np.int16)
    e = sp.embed(a)
    if e is None:
        print(f"{f.name[:60]:60} (too short)")
        continue
    su, sb = sp._sim(e, sp.user), sp._sim(e, sp.bg)
    ok = su >= hv.CONFIG["speaker_min_sim"] and su >= sb + hv.CONFIG["speaker_margin"]
    print(f"{'ACCEPT' if ok else 'reject'} user {su:.2f} bg {sb:.2f} {len(a) / 16000:5.1f}s  {f.name[:60]}")
