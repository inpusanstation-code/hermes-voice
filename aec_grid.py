"""EchoCanceller with the measured 0.72 s TV->phone delay (beyond WebRTC's 500 ms hint limit)."""
import numpy as np

import hermes_voice as hv

SR = hv.ENGINE_RATE
ours = hv.synthesize("안녕하세요. 수영구 근처 돼지국밥 맛집을 찾아봤어요. 첫 번째는 식복돼지국밥이고 평점은 4.5점이에요.",
                     ("supertonic", "F1"))
user = hv.synthesize("그만해 멈추라고", ("supertonic", "M1"))
to16 = lambda x: np.interp(np.linspace(0, len(x) - 1, int(len(x) * SR / hv.TTS_RATE)), np.arange(len(x)),
                           x.astype(np.float32))
o16, u16 = to16(ours), to16(user)
n = len(o16) + SR
d = int(0.72 * SR)
echo = np.zeros(n); echo[d:d + len(o16)] = 0.4 * o16[: n - d]
u0 = int(3.0 * SR); voice = np.zeros(n); voice[u0:u0 + len(u16)] = 0.5 * u16[: n - u0]
mic = np.clip(echo + voice + np.random.default_rng(0).normal(0, 80, n), -32768, 32767).astype(np.int16)
step = hv.TTS_RATE // 10
rms = lambda x: float(np.sqrt(np.mean(np.asarray(x, float) ** 2)))
seg = slice(int(1.5 * SR), u0); usr = slice(u0, u0 + len(u16))
for hint in (0, 150, 300, 500):
    for lag in (0.0, 0.22, 0.42, 0.57, 0.72):
        hv.EchoCanceller.HINT_MS = hint
        ec = hv.EchoCanceller(720); ec.lag = lag
        out, ri, F = np.zeros(n), 0, hv.FRAME
        for i in range(0, n - F, F):
            while ri < len(ours) and ri / hv.TTS_RATE <= (i + F) / SR:
                ec.feed_playback(ours[ri:ri + step]); ri += step
            out[i:i + F] = ec.process(mic[i:i + F])[0]
        print(f"hint {hint:3} lag {lag:.2f}: echo {rms(mic[seg]):.0f}->{rms(out[seg]):.0f} | user kept {rms(out[usr]):.0f}/{rms(voice[usr]):.0f}")
