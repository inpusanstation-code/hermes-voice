"""Speech recognition check (Linux, faster-whisper): does a setting hear the user's words better, without
inventing words or getting slower?

  .venv/bin/python asr_eval.py            # all settings below on both sets
  .venv/bin/python asr_eval.py --real     # also print the user's real saved clips side by side

Sets
  synth : sentences with a known answer, spoken by the app's own TTS voice and mixed with real TV noise recorded by
          the phone mic (logs/utterances/*wake-tv*.wav) at 10 dB and 5 dB. Half use words the user says often
          (미국 증시, 앤트로픽, 위폴 …), half do not (to catch a hint list that makes it insert words nobody said).
  real  : the user's saved request clips (logs/utterances, not TV/wake): no answer key, printed side by side.
Score: character error rate (spaces and punctuation ignored), and seconds per clip.
"""
from __future__ import annotations

import glob
import os
import re
import sys
import tempfile
import time
import wave

import numpy as np

import hermes_voice as hv
import platform_compat as pc

HOT = [("미국 증시 브리핑 좀 해 줘", True), ("앤트로픽 상장 소식 좀 더 자세히 얘기해 봐", True),
       ("나스닥이랑 S&P 오늘 얼마나 떨어졌어", True), ("위폴 최신 영상 틀어 줘", True),
       ("슈카월드 유튜브 채널 들어가 줘", True), ("림월드 실행해 봐", True), ("데이브 더 다이버 용량 얼마야", True),
       ("스트라타 켜 줘", True), ("수영구 돼지국밥 맛집 추천해 줘", True), ("광안리 근처 횟집 찾아 줘", True),
       ("엔비디아 주가 어떻게 됐어", True), ("코스피 지금 몇이야", True), ("클로드 오퍼스한테 넘겨", True),
       ("오마치 리눅스 업데이트 뭐 나왔어", True), ("헤르메스 지금 무슨 모델이야", True),
       ("오늘 저녁 뭐 먹을까", False), ("내일 아침 일곱 시에 깨워 줘", False), ("지금 몇 시야", False),
       ("메모장 열어 줘", False), ("컴퓨터 상태 어때", False), ("그만 됐어 고마워", False),
       ("요즘 볼 만한 영화 있어", False), ("세탁기 다 됐는지 봐 줘", False), ("오늘 기분이 좀 별로야", False)]
HOTWORDS = ("미국 증시 앤트로픽 나스닥 코스피 코스닥 엔비디아 위폴 슈카월드 림월드 데이브 더 다이버 스트라타 헤르메스 "
            "오마치 수영구 광안리 돼지국밥 클로드 오퍼스 소네트 하이쿠 브리핑")
SETTINGS = {"before (beam 1)": {"linux_asr_beam": 1, "linux_asr_hotwords": ""}, "beam 5": {"linux_asr_beam": 5, "linux_asr_hotwords": ""},
            "hints": {"linux_asr_hotwords": HOTWORDS, "linux_asr_beam": 1},
            "hints + beam 5": {"linux_asr_hotwords": HOTWORDS, "linux_asr_beam": 5}}
# the clips are made once and kept: the TTS voice comes out a little different every time, and so did the scores
OUT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "logs", "asr_eval_clips")


def norm(s: str) -> str:
    return re.sub(r"[\s.,!?~'\"·]", "", s or "").lower()


def cer(ref: str, hyp: str) -> float:
    a, b = norm(ref), norm(hyp)
    d = list(range(len(b) + 1))
    for i, x in enumerate(a, 1):
        prev, d[0] = d[0], i
        for j, y in enumerate(b, 1):
            prev, d[j] = d[j], min(d[j] + 1, d[j - 1] + 1, prev + (x != y))
    return d[len(b)] / max(1, len(a))


def write16k(path: str, x: np.ndarray) -> None:
    x = np.clip(x, -32768, 32767).astype(np.int16)
    with wave.open(path, "wb") as w:
        w.setnchannels(1), w.setsampwidth(2), w.setframerate(16000), w.writeframes(x.tobytes())


def to16k(pcm: np.ndarray, rate: int) -> np.ndarray:
    x = pcm.astype(np.float32)
    n = int(len(x) * 16000 / rate)
    return np.interp(np.linspace(0, len(x) - 1, n), np.arange(len(x)), x)


def noise_bed() -> np.ndarray:
    """Real TV noise from the phone mic. Saved once next to the app (asr_eval_noise.npy) so later runs use the same
    noise: new TV clips keep arriving in logs/utterances, and a different bed moved the numbers (2.8% -> 3.7%)."""
    keep = os.path.join(os.path.dirname(os.path.abspath(__file__)), "logs", "asr_eval_noise.npy")
    if os.path.exists(keep):
        return np.load(keep)
    parts = []
    for f in sorted(glob.glob("logs/utterances/*wake-tv*.wav"))[:12]:
        with wave.open(f) as w:
            x = np.frombuffer(w.readframes(w.getnframes()), np.int16).astype(np.float32)
            parts.append(to16k(x, w.getframerate()) if w.getframerate() != 16000 else x)
    bed = np.concatenate(parts) if parts else np.zeros(16000 * 30, np.float32)
    np.save(keep, bed.astype(np.float32))
    return bed


def make_synth() -> list[tuple[str, bool, str, str]]:
    os.makedirs(OUT, exist_ok=True)
    bed, out, rng = noise_bed(), [], np.random.default_rng(0)
    for k, (text, hot) in enumerate(HOT):
        paths = [os.path.join(OUT, f"s{k:02d}-{snr}db.wav") for snr in (10, 5)]
        if all(os.path.exists(p) for p in paths):
            out += [(text, hot, f"{snr}dB", p) for snr, p in zip((10, 5), paths)]
            continue
        clean = to16k(hv.cached_speech(text), hv.TTS_RATE)
        clean = np.concatenate([np.zeros(4000), clean, np.zeros(4000)])
        for snr in (10, 5):
            start = int(rng.integers(0, max(1, len(bed) - len(clean))))
            nz = bed[start:start + len(clean)]
            nz = np.pad(nz, (0, len(clean) - len(nz)))
            gain = np.sqrt(np.mean(clean ** 2) / max(1e-6, np.mean(nz ** 2)) / 10 ** (snr / 10))
            path = os.path.join(OUT, f"s{k:02d}-{snr}db.wav")
            write16k(path, clean + gain * nz)
            out.append((text, hot, f"{snr}dB", path))
    return out


def run(path: str, cfg: dict) -> tuple[str, float]:
    t = time.perf_counter()
    try:
        text = pc.linux_transcribe(path, hv.CONFIG.get("asr_model", ""), cfg)
    except RuntimeError:
        text = ""
    return text, time.perf_counter() - t


def main() -> None:
    base = dict(hv.CONFIG)
    synth = make_synth()
    real = [f for f in sorted(glob.glob("logs/utterances/*.wav")) if not re.search(r"-(wake|over)-|tv", f)]
    run(synth[0][3], base)                                    # load the model before timing
    rows = {}
    for name, extra in SETTINGS.items():
        cfg = {**base, **extra}
        res = [(t, hot, snr, *run(p, cfg)) for t, hot, snr, p in synth]
        rows[name] = res
        hot_c = np.mean([cer(t, h) for t, hot, _, h, _ in res if hot])
        cold_c = np.mean([cer(t, h) for t, hot, _, h, _ in res if not hot])
        n5 = np.mean([cer(t, h) for t, _, snr, h, _ in res if snr == "5dB"])
        sec = np.mean([s for *_, s in res])
        print(f"{name:16s} error: often-said words {hot_c:5.1%}  other {cold_c:5.1%}  (5 dB noise {n5:5.1%})  "
              f"{sec:.2f}s/clip", flush=True)
    print("\nsentences any setting got wrong (before -> hints + beam 5):")
    for i, (t, hot, snr, h0, _) in enumerate(rows["before (beam 1)"]):
        h3 = rows["hints + beam 5"][i][3]
        if cer(t, h0) > 0.1 or cer(t, h3) > 0.1:
            print(f"  [{snr}] {t}\n   before: {h0}\n    hints: {h3}")
    if "--real" in sys.argv:
        print("\nreal clips (before | hints + beam 5):")
        for f in real:
            a, _ = run(f, {**base, **SETTINGS["before (beam 1)"]})
            b, _ = run(f, {**base, **SETTINGS["hints + beam 5"]})
            print(f"  {os.path.basename(f)[7:45]:38s} | {a} | {b}")


if __name__ == "__main__":
    main()
