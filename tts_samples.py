"""Render a short self-introduction for every named voice into samples\\<이름>.wav.

  .venv\\Scripts\\python.exe tts_samples.py
In the app you can hear the same tour by saying "목소리 들려줘" and pick one with "<이름> 목소리로 바꿔줘".
"""
import wave
from pathlib import Path

import hermes_voice as hv

OUT = Path(__file__).parent / "samples"
OUT.mkdir(exist_ok=True)
for old in OUT.glob("*.*"):
    old.unlink()

for name, voice in hv.VOICES.items():
    text = (f"안녕하세요, 저는 {name}{'이에요' if hv.has_batchim(name) else '예요'}. "
            f"메모리는 18GB 쓰고 있고, 오늘 오후 3시에 일정이 하나 있어요.")
    pcm = hv.synthesize(text, voice)
    with wave.open(str(OUT / f"{name}.wav"), "wb") as w:
        w.setnchannels(1), w.setsampwidth(2), w.setframerate(hv.TTS_RATE)
        w.writeframes(pcm.tobytes())
    print(f"{name} ({voice[0]} {voice[1]})")
print("saved to", OUT)
