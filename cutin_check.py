"""Cut-in bookkeeping without a speaker: play a real TTS sentence into a fake output, pause it partway as the
user would by talking (hold), then interrupt. Checks the heard / not-heard split and the note Hermes gets."""
import threading
import time

import numpy as np

import hermes_voice as hv


class FakeOut:                       # sounddevice.OutputStream stand-in: takes as long as the audio
    def __init__(self, *a, **k): pass
    def __enter__(self): return self
    def __exit__(self, *a): return False
    def write(self, chunk): time.sleep(len(chunk) / hv.TTS_RATE)


hv.sd.OutputStream = FakeOut
app = hv.HermesVoice()
s = "나스닥이 5.3% 떨어졌고 엔비디아와 마이크론 같은 반도체주가 14% 가까이 빠지면서 시장 전체가 흔들렸어요."
pcm = hv.cached_speech(s)
dur = len(pcm) / hv.TTS_RATE
app.turn_ctx = {"request": "미국 증시 브리핑", "said": [s], "started": 1, "queued": [s, "다음 문장이에요."]}
at = dur * 0.6                       # the user starts talking 60% into the sentence


def user():
    time.sleep(at)
    app.hold.set()                   # playback pauses while the user talks
    time.sleep(0.3)
    print("while paused  ->", app.heard_so_far(app.turn_ctx))
    app.interrupt.set()              # judged an interruption


threading.Thread(target=user, daemon=True).start()
ok = app.play(pcm)
heard, rest = hv.cut_heard(s, app.play_frac)
print(f"sentence {dur:.1f}s, cut at {at:.1f}s -> play_frac {app.play_frac:.2f}, play returned {ok}")
print("heard   :", heard)
print("unheard :", rest)
assert not ok and 0.3 < app.play_frac < 0.65 and heard and rest, "cut point not recorded"
print("ok")
