"""Live: casual talk must not trigger tools; an explicit request must. (nothing is played)"""
import sys
import uuid

import hermes_voice as hv

sys.stdout.reconfigure(encoding="utf-8")
app = hv.HermesVoice()
app.play = lambda pcm: True
fillers = set(hv.CONFIG["fillers_first"] + hv.CONFIG["fillers_more"] + hv.CONFIG["fillers_long"])
sid = f"voice-{uuid.uuid4().hex[:16]}"
for text in ["심심한 것 같아서 불러봤어요", "킥볼 찍으면 잡을 것 같은데", "메모장 열려 있어?"]:
    spoken = []
    hv.cached_speech = lambda s: (spoken.append(s), b"")[1]
    tools = []
    orig = app.stream_reply

    def spy(t, s, _orig=orig):
        for kind, payload in _orig(t, s):
            if kind == "tool":
                tools.append(payload.get("tool") or payload.get("name"))
            yield kind, payload
    app.stream_reply = spy
    app.run_turn(text, sid)
    app.stream_reply = orig
    print(f"{text!r}\n   tools: {tools or '없음'}\n   said: {' '.join(s for s in spoken if s not in fillers)}")
