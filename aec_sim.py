"""Does WebRTC AEC3 (livekit APM) remove our own voice from the mic? Offline test with real TTS audio.

mic = 0.3 * our TTS delayed 500 ms (the TV -> phone echo) + the user's voice (another TTS voice) + noise.
Reports echo level before/after, and how much of the user's voice survives.
"""
import numpy as np
from livekit import rtc

import hermes_voice as hv

SR, F = 16000, 160                                   # APM works on 10 ms frames


def to16k(pcm: np.ndarray) -> np.ndarray:
    x = pcm.astype(np.float32)
    n = int(len(x) * SR / hv.TTS_RATE)
    return np.interp(np.linspace(0, len(x) - 1, n), np.arange(len(x)), x)


ours = to16k(hv.synthesize("안녕하세요. 수영구 근처 돼지국밥 맛집을 찾아봤어요. 첫 번째는 식복돼지국밥이고 평점은 4.5점이에요.",
                           ("supertonic", "F1")))
user = to16k(hv.synthesize("아니 그거 말고 광안리 쪽으로 찾아줘", ("supertonic", "M1")))
n = len(ours) + SR
ref = np.zeros(n); ref[:len(ours)] = ours
echo = np.zeros(n); d = int(0.5 * SR); echo[d:d + len(ours)] = 0.3 * ours[: n - d]
u0 = int(2.5 * SR); voice = np.zeros(n); voice[u0:u0 + len(user)] = 0.5 * user[: n - u0]
rng = np.random.default_rng(0)
mic = np.clip(echo + voice + rng.normal(0, 80, n), -32768, 32767)

apm = rtc.AudioProcessingModule(echo_cancellation=True, noise_suppression=True, high_pass_filter=True)
apm.set_stream_delay_ms(500)
out = np.zeros(n)
for i in range(0, n - F, F):
    rf = rtc.AudioFrame(ref[i:i + F].astype(np.int16).tobytes(), SR, 1, F)
    apm.process_reverse_stream(rf)
    mf = rtc.AudioFrame(mic[i:i + F].astype(np.int16).tobytes(), SR, 1, F)
    apm.process_stream(mf)
    out[i:i + F] = np.frombuffer(bytes(mf.data), dtype=np.int16)


def rms(x):
    return float(np.sqrt(np.mean(x ** 2))) if len(x) else 0.0


echo_only = slice(int(1.0 * SR), u0)                  # after AEC warm-up, before the user talks
user_part = slice(u0, u0 + len(user))
print(f"echo-only segment : mic rms {rms(mic[echo_only]):.0f} -> after AEC {rms(out[echo_only]):.0f}")
print(f"user talking      : mic rms {rms(mic[user_part]):.0f} -> after AEC {rms(out[user_part]):.0f} "
      f"(user alone {rms(voice[user_part]):.0f})")
