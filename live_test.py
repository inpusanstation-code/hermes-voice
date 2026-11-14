"""Live test against the running tray app: press F8, then speak a question into the virtual cable.

  .venv\\Scripts\\python.exe live_test.py "질문"
Plays synthetic Korean speech into "CABLE Input", i.e. the same path the phone microphone uses.
"""
import asyncio
import subprocess
import sys
import time

import edge_tts
import numpy as np
import sounddevice as sd
from pynput.keyboard import Controller, Key

FFMPEG = r"C:\Users\incho\AppData\Local\hermes\tools\ffmpeg-9.0.1-win32-x64\bin\ffmpeg.exe"
question = sys.argv[1] if len(sys.argv) > 1 else "지금 컴퓨터 메모리 사용량이 어느 정도야?"

dev = next(i for i, d in enumerate(sd.query_devices())
           if d["name"].startswith("CABLE Input") and d["max_output_channels"] > 0)
rate = int(sd.query_devices(dev)["default_samplerate"])


def speech(text: str) -> np.ndarray:
    async def mp3():
        out = b""
        async for c in edge_tts.Communicate(text, "ko-KR-InJoonNeural").stream():
            if c["type"] == "audio":
                out += c["data"]
        return out
    pcm = subprocess.run([FFMPEG, "-loglevel", "error", "-i", "pipe:0", "-f", "s16le", "-ac", "1",
                          "-ar", str(rate), "pipe:1"], input=asyncio.run(mp3()), capture_output=True).stdout
    return np.frombuffer(pcm, np.int16)


audio = speech(question) if question else None       # "" = press F8 and stay silent
kb = Controller()
kb.press(Key.f8)
kb.release(Key.f8)
time.sleep(4.0)                      # start beep + spoken greeting + echo guard
if audio is not None:
    sd.play(audio, rate, device=dev, blocking=True)
print(f"pressed F8 and spoke {len(audio) / rate:.1f}s: {question}")
