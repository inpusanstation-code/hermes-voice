"""Rebuild the speaker profile from the enrollment recordings only, then re-score recent phrases.
--write saves it as the live profile (user = enrollment only; background = rejected/other-voice phrases)."""
import sys
import wave
from pathlib import Path

import numpy as np

import hermes_voice as hv

sys.stdout.reconfigure(encoding="utf-8")


def load(p: Path) -> np.ndarray:
    with wave.open(str(p)) as w:
        return np.frombuffer(w.readframes(w.getnframes()), np.int16)


files = sorted(Path("logs/utterances").glob("*.wav"), key=lambda p: p.stat().st_mtime)
enroll = [f for f in files if "-enroll-" in f.name]
sp = hv.SpeakerID()
sp.user = [sp.embed(load(f)) for f in enroll]
sp.bg = []
for f in files:
    if "other-voice" in f.name:
        e = sp.embed(load(f))
        if e is not None and sp._sim(e, sp.user) < 0.8:      # only clearly-not-the-user samples
            sp.bg.append(e)
print(f"enrollment phrases: {len(sp.user)}, background samples: {len(sp.bg)}")
for f in files:
    if f.name[:4] < "2315" or "-enroll-" in f.name:
        continue
    e = sp.embed(load(f))
    if e is None:
        continue
    su, sb = sp._sim(e, sp.user), sp._sim(e, sp.bg)
    ok = su >= hv.CONFIG["speaker_accept_sim"] or \
        (su >= hv.CONFIG["speaker_min_sim"] and su >= sb + hv.CONFIG["speaker_margin"])
    print(f"{'ACCEPT' if ok else 'reject'} user {su:.2f} bg {sb:.2f}  {f.name[:62]}")
if "--write" in sys.argv:
    sp.save()
    print("saved", sp.PROFILE)
