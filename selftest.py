"""Headless self-test of the voice pipeline (no microphone, speaker muted).

  .venv\\Scripts\\python.exe selftest.py [question]

1. VAD: feeds a recorded voice clip + silence through the capture logic, checks the endpoint.
2. ASR: transcribes that clip via hex.
3. Turn: sends a question to Hermes over the gateway API and synthesizes each spoken sentence.
"""
import glob
import os
import subprocess
import sys
import threading
import time

import numpy as np

import hermes_voice as hv

app = hv.HermesVoice()
played = []
app.play = lambda pcm: played.append(len(pcm) / hv.TTS_RATE) or True     # mute

# 1) VAD endpointing on a real clip (Discord voice note cached by Hermes)
clip = max(glob.glob(str(hv.HERMES_HOME / "cache" / "audio" / "*.ogg")), key=os.path.getmtime)
pcm = np.frombuffer(subprocess.run([hv.FFMPEG, "-loglevel", "error", "-i", clip, "-f", "s16le", "-ac", "1",
                                    "-ar", "16000", "pipe:1"], capture_output=True, check=True).stdout, np.int16)
signal = np.concatenate([np.zeros(8000, np.int16), pcm, np.zeros(16000 * 3, np.int16)])
result = {}


def feeder():
    time.sleep(0.2)
    for i in range(0, len(signal) - hv.FRAME, hv.FRAME):
        app.on_frame(signal[i:i + hv.FRAME])
        time.sleep(0.002)


threading.Thread(target=feeder, daemon=True).start()
audio = app.listen_once(timeout=5)
print(f"1) VAD: captured {0 if audio is None else len(audio) / 16000:.1f}s of {len(pcm) / 16000:.1f}s clip")

# 2) ASR
t = time.time()
print(f"2) ASR [{time.time() - t:.1f}s]: {hv.transcribe(audio) if audio is not None else '(none)'}"
      .replace(f"[{0.0:.1f}s]", ""))

# 3) Hermes turn over the API, TTS per sentence (muted)
question = sys.argv[1] if len(sys.argv) > 1 else "지금 몇 시인지 한 문장으로 알려줘."
t = time.time()
app.run_turn(question, f"voice-selftest-{int(t)}")
print(f"3) turn: {time.time() - t:.1f}s, {len(played)} sentence(s) synthesized, "
      f"{sum(played):.1f}s of speech")
while not app.ui_q.empty():
    kind, a, b = app.ui_q.get()
    if kind == "line":
        print(f"   {a}: {b}")
