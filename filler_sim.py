"""Simulate a slow Hermes turn and print which progress lines would be spoken when (no audio/network)."""
import time

import numpy as np

import hermes_voice as hv

print("== tool -> line")
for ev in [{"tool": "terminal", "label": '"…python.exe" "…/korea_map_helper.py" --search "수영구 맛집"'},
           {"tool": "web_search", "label": "광안리 맛집"}, {"tool": "terminal", "label": "escalate.py wait --job x"},
           {"tool": "terminal", "label": "escalate.py start --backend claude"}, {"tool": "skill_view", "label": "x"},
           {"tool": "terminal", "label": "pc_helper.ps1 -Mode sysinfo"}, {"tool": "terminal", "label": "dir"}]:
    print(f"  {ev['tool']:10} {ev['label'][:40]:40} -> {hv.tool_filler(ev)}")

app = hv.HermesVoice()
t0 = time.time()
spoken = []


def fake_play(pcm):                       # pretend playback takes the clip's real duration
    spoken_at = time.time() - t0
    with app.play_lock:
        time.sleep(len(pcm) / hv.TTS_RATE)
    spoken.append(round(spoken_at, 1))
    return True


app.play = fake_play
hv.cached_speech = lambda text: np.zeros(int(hv.TTS_RATE * min(2.5, 0.12 * len(text))), np.int16)


def fake_stream(text, session_id):        # 8 s thinking, map tool, 15 s more work, then the answer
    time.sleep(8)
    yield "tool", {"tool": "terminal", "label": "korea_map_helper.py --search 맛집", "status": "running"}
    time.sleep(15)
    for piece in ["첫 번째는 동경밥상이고 평점은 4.", "5점이에요. 두 번째는 고옥이에요."]:
        yield "text", piece
        time.sleep(0.5)


app.stream_reply = fake_stream
orig_info = hv.log.info
lines = []
hv.log.info = lambda msg, *a: (lines.append((round(time.time() - t0, 1), msg % a)) if msg.startswith("filler") else None,
                               orig_info(msg, *a))
app.run_turn("수영구 맛집 추천해줘", "voice-sim")
print("== timeline (s)")
for at, line in lines:
    print(f"  {at:5}  {line}")
print("  answer audio played at:", spoken[-2:])
