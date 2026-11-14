"""Which enrollment set separates the user from the TV better? Evaluate each on the labelled recordings."""
import sys
import wave
from collections import defaultdict
from pathlib import Path

import numpy as np

import hermes_voice as hv

sys.stdout.reconfigure(encoding="utf-8")
hv.SpeakerID.save = lambda self: None
from speaker_final_check import USER, OTHER  # noqa: E402  (labels; '232017' is really the user)

USER = set(USER) | {"232017"}
OTHER = set(OTHER) - {"232017"}


def load(p):
    with wave.open(str(p)) as w:
        return np.frombuffer(w.readframes(w.getnframes()), np.int16)


files = sorted(Path("logs/utterances").glob("*.wav"), key=lambda p: p.stat().st_mtime)
sets = defaultdict(list)
for f in files:
    if "-enroll-" in f.name:
        sets[f.name[:4]].append(f)                     # group enrollments by HHMM
live = hv.SpeakerID()
for key, group in sets.items():
    sp = hv.SpeakerID()
    sp.user = [sp.embed(load(f)) for f in group]
    sp.bg = list(live.bg)
    errs, mu, mo = 0, [], []
    for f in files:
        tag = f.name[:6]
        if tag not in USER | OTHER:
            continue
        ok, su, sb = sp.check(load(f))
        errs += ok != (tag in USER)
        (mu if tag in USER else mo).append(su)
    print(f"enrollment {key[:2]}:{key[2:]} ({len(group)} phrases): errors {errs}/{len(USER | OTHER)} | "
          f"you avg {np.mean(mu):.2f} min {min(mu):.2f} | TV avg {np.mean(mo):.2f} max {max(mo):.2f}")
