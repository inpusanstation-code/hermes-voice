"""Transcribe the phrases the speaker check rejected / enrolled, and score them against the saved profile."""
import sys
import wave
from pathlib import Path

import numpy as np

import hermes_voice as hv

sys.stdout.reconfigure(encoding="utf-8")
sp = hv.SpeakerID()
print(f"profile: {len(sp.user)} user phrases, {len(sp.bg)} background")
for f in sorted(Path("logs/utterances").glob("*.wav"), key=lambda p: p.stat().st_mtime)[-30:]:
    if not any(k in f.name for k in ("other-voice", "enroll")) and f.stat().st_mtime < Path("logs/utterances").stat().st_mtime - 3600:
        continue
    with wave.open(str(f)) as w:
        a = np.frombuffer(w.readframes(w.getnframes()), np.int16)
    e = sp.embed(a)
    su = sp._sim(e, sp.user) if e is not None else 0
    sb = sp._sim(e, sp.bg) if e is not None else 0
    text = hv.transcribe(a) if "other-voice" in f.name else ""
    print(f"{f.name[:48]:48} {len(a) / 16000:4.1f}s user {su:.2f} bg {sb:.2f}  {text}")
