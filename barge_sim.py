"""Simulate echo-path measurement and a reply right after playback (no audio devices)."""
import threading
import time

import numpy as np

import hermes_voice as hv
hv.CONFIG.update(voice_barge=True, duplex_input=False)   # these sims exercise the legacy barge-in path

app = hv.HermesVoice()
app.noise_floor = 120.0
rng = np.random.default_rng(1)

print("== echo path: playback envelope -> mic delayed 0.60 s at 10 % (+ noise, a user 'mm' in between)")
now = time.time()
t = np.arange(0, 20, 0.1)                                     # 20 s of speech-like playback envelope
env = np.clip(3000 + 2500 * np.sin(t * 2.3) * np.sin(t * 0.7) + rng.normal(0, 600, t.size), 200, None)
app.played = [(now - 22 + ti, float(e)) for ti, e in zip(t, env)]
for k in range(275):                                          # mic frames every 80 ms over the same 22 s
    tm = now - 22 + k * 0.08
    ref = np.interp(tm - 0.60, [p[0] for p in app.played], [p[1] for p in app.played], left=0, right=0)
    mic = 0.10 * ref + rng.normal(120, 30) + (1500 if 9.0 < k * 0.08 < 9.6 else 0)
    app.mic_env.append((tm, float(mic)))
app.measure_echo_path()
print(f"  measured delay {app.echo_delay} s, gain {app.echo_gain:.3f}")

print("== reply right after playback ends")
app.played = [(time.time() - 3 + i * 0.1, 4000.0) for i in range(30)]   # we spoke until just now
result = {}
th = threading.Thread(target=lambda: result.update(audio=app.listen_once(timeout=5)))
th.start()
time.sleep(0.05)
for _ in range(25):
    app.on_frame((rng.standard_normal(hv.FRAME) * 900).astype(np.int16))
for _ in range(20):
    app.on_frame((rng.standard_normal(hv.FRAME) * 60).astype(np.int16))
th.join(3)
a = result.get("audio")
print(f"  captured {0 if a is None else round(len(a) / 16000, 2)} s")
