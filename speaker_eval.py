"""Offline check of SpeakerID on real saved phrases (snapshot): enroll on 3 user phrases (leave one out),
seed the background from the folder the way enrollment does, then classify every other phrase."""
import sys
import wave
from pathlib import Path

import numpy as np

import hermes_voice as hv

sys.stdout.reconfigure(encoding="utf-8")
hv.SpeakerID.save = lambda self: None                            # never touch the real profile
SNAP = Path("logs/utterances-snapshot-2300")


def load(p: Path) -> np.ndarray:
    with wave.open(str(p)) as w:
        return np.frombuffer(w.readframes(w.getnframes()), np.int16)


files = sorted(SNAP.glob("*.wav"))
USER = ["225244", "225336", "225346", "225434"]                  # 메모장 requests (one voice cluster)
SYNTH = ["224140"]                                               # my simulation's noise, not real audio
errors = total = 0
for hold in USER:
    sp = hv.SpeakerID()
    sp.user, sp.bg = [], []
    for f in files:
        if f.name[:6] in USER and f.name[:6] != hold:
            sp.enroll(load(f))
    # seed background exactly like enrollment, but never with the held-out phrase
    tmp = Path("logs/_seed_tmp")
    tmp.mkdir(exist_ok=True)
    for old in tmp.glob("*.wav"):
        old.unlink()
    for f in files:
        if f.name[:6] not in USER and f.name[:6] not in SYNTH:
            (tmp / f.name).write_bytes(f.read_bytes())
    seeded = sp.seed_background(tmp)
    hv.CONFIG["speaker_id_enabled"] = True
    print(f"hold-out {hold}: enrolled {len(sp.user)}, background seeded {seeded}")
    for f in files:
        tag = f.name[:6]
        if tag in SYNTH or (tag in USER and tag != hold):
            continue
        ok, su, sb = sp.check(load(f))
        want = tag in USER
        total += 1
        errors += ok != want
        print(f"   {'  ' if ok == want else 'XX'} {'USER' if want else 'other'} -> {'accept' if ok else 'reject'}"
              f"  user {su:.2f} bg {sb:.2f}  {f.name[7:45]}")
print(f"errors {errors}/{total}")
